"""Creston Blender build: scene_spec.json -> optimised, baked scene.glb.

    blender --factory-startup -b --python-exit-code 3 --python build_scene.py -- \
        --spec scene_spec.json --engine-glb scene.glb --out OUTDIR \
        [--preset daylight] [--material-pack creston-pbr-v1] [--tier standard] \
        [--expect-version 4.2.0] [--previous PREV_OUTDIR] [--no-preview]

Also runs with the bpy 4.2 wheel:  python build_scene.py --spec ... (same flags).

Steps
  1. template: metric units at scale 1.0, AgX, Cycles (creston_template)
  2. architecture from scene_spec: thick bevelled walls with real openings,
     slabs, skirting, cornices, door casings/linings, window frames, glazing
     and sills (creston_architecture)
  3. furniture from the engine GLB, one object per placement, catalogue
     materials, pivot at the floor-level footprint centre, floor contact checked
  4. PBR materials from materials/manifest.json (creston_materials)
  5. lighting preset: HDRI, sun matched to the window wall, portals, fill,
     practicals; per-room Cycles bake, denoised, measured (creston_bake)
  6. plan conformance: walls, thickness, openings, rooms, footprint vs the
     spec within tolerance; a mismatch fails the build (VALIDATION_MISMATCH)
  7. export GLB (WebP textures, two UV sets) + lightmaps + render extras,
     a Cycles preview from the spawn camera, validation.json

Prints `CRESTON_RESULT {json}` as its last line.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import struct
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Vector  # noqa: E402

import creston_architecture as arch  # noqa: E402
import creston_bake as bake  # noqa: E402
import creston_materials as mats  # noqa: E402
import creston_template as tpl  # noqa: E402
from creston_template import log  # noqa: E402

TOL = {
    "wall_thickness_m": 0.006,  # measured on the built mesh, bevels included
    "room_area_rel": 0.02,
    "footprint_m": 0.02,
    "furniture_dim_rel": 0.06,
    "furniture_dim_abs_m": 0.03,
    "floor_contact_m": 0.005,
    "snap_float_m": 0.05,
}
WALL_MOUNTED = {"art_frame", "wall_mirror", "towel_rail", "wall_shelf", "wall_cabinet"}


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--engine-glb", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--preset", default="daylight", choices=sorted(tpl.PRESETS))
    ap.add_argument("--material-pack", default="creston-pbr-v1")
    ap.add_argument("--tier", default="standard", choices=sorted(tpl.TIERS))
    ap.add_argument("--expect-version", default=None)
    ap.add_argument("--previous", default=None)
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--samples", type=int, default=0, help="override bake samples (testing)")
    return ap.parse_args(argv)


# ---------------------------------------------------------------- furniture
def import_furniture(spec: dict, engine_glb: str, lib: mats.Library) -> tuple[list, list]:
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(engine_glb))
    imported = [o for o in bpy.data.objects if o not in before]
    placements = {p["id"]: p for p in spec["placements"]}
    parts: dict[str, list] = {}
    for o in imported:
        m = re.match(r"^Furniture_(.+?)__", o.name)
        if o.type == "MESH" and m and m.group(1) in placements:
            parts.setdefault(m.group(1), []).append(o)
    for o in imported:
        if not any(o in v for v in parts.values()):
            bpy.data.objects.remove(o, do_unlink=True)
    out, checks = [], []
    level_z = {lv["index"]: float(lv["elevation_m"]) for lv in spec["levels"]}
    for pid, objs in parts.items():
        p = placements[pid]
        for o in objs:
            mw = o.matrix_world.copy()
            o.parent = None
            o.matrix_world = mw
        bpy.ops.object.select_all(action="DESELECT")
        for o in objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = objs[0]
        if len(objs) > 1:
            bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        obj.name = f"Item_{pid}"
        for attr in [a.name for a in obj.data.color_attributes]:
            obj.data.color_attributes.remove(obj.data.color_attributes[attr])
        # catalogue materials from the semantic names ("modern_wood" -> wood)
        overrides = p.get("materials") or {}
        for slot in obj.material_slots:
            src = slot.material.name if slot.material else "fabric"
            semantic = re.sub(r"\.\d+$", "", src).split("_", 1)[-1]
            if semantic == "light":
                slot.material = lib.emissive("lamp_shade_warm", 4.0)
            else:
                slot.material = lib.material(lib.resolve_semantic(semantic, overrides))
        # pivot: floor-level centre of the footprint
        mw = obj.matrix_world
        pts = np.array([(mw @ v.co)[:] for v in obj.data.vertices])
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        pivot = Vector(((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]))
        obj.data.transform(__import__("mathutils").Matrix.Translation(-pivot))
        obj.location = pivot
        obj["creston_kind"] = "furniture"
        obj["creston_room"] = int(p.get("room_id", -1) if p.get("room_id") is not None else -1)
        obj["creston_level"] = int(p.get("level", 0))
        obj["creston_placement"] = pid
        obj["creston_catalogue_item"] = p["catalogue_item_id"]
        z0 = level_z.get(int(p.get("level", 0)), 0.0)
        check = {"id": pid, "item": p["catalogue_item_id"], "room": obj["creston_room"]}
        # scale: footprint and height against the catalogue size
        want = p.get("size_m") or None
        if want:
            got_xy = sorted([hi[0] - lo[0], hi[1] - lo[1]])
            want_xy = sorted([float(want[0]), float(want[2])])
            errs = [abs(g - w) for g, w in zip(got_xy + [hi[2] - lo[2]], want_xy + [float(want[1])])]
            lim = [max(TOL["furniture_dim_abs_m"], TOL["furniture_dim_rel"] * w) for w in want_xy + [float(want[1])]]
            check["scale_ok"] = all(e <= l for e, l in zip(errs, lim))
            check["dims_m"] = [round(v, 3) for v in got_xy + [hi[2] - lo[2]]]
            check["expected_m"] = [round(v, 3) for v in want_xy + [float(want[1])]]
        else:
            check["scale_ok"] = True
        check["pivot_ok"] = True  # set above by construction; re-measured after export by the gate
        lift = lo[2] - z0
        mounted = p["catalogue_item_id"] in WALL_MOUNTED or p.get("parent_id")
        check["mount"] = "wall" if p["catalogue_item_id"] in WALL_MOUNTED else ("on_parent" if p.get("parent_id") else "floor")
        if not mounted:
            if TOL["floor_contact_m"] < abs(lift) <= TOL["snap_float_m"]:
                obj.location.z -= lift
                check["snapped_m"] = round(-lift, 4)
                lift = 0.0
            check["floor_gap_m"] = round(lift, 4)
            check["floor_contact_ok"] = abs(lift) <= TOL["floor_contact_m"]
        else:
            check["floor_contact_ok"] = True
        out.append(obj)
        checks.append(check)
    missing = sorted(set(placements) - set(parts))
    for pid in missing:
        checks.append({"id": pid, "item": placements[pid]["catalogue_item_id"], "missing": True, "scale_ok": False,
                       "floor_contact_ok": False, "pivot_ok": False})
    log(f"furniture: {len(out)} placements imported, {len(missing)} missing")
    return out, checks


def furniture_collisions(furniture: list, spec: dict, checks: list) -> None:
    """Wall-mounted items must touch a wall; floor items must stay inside their room and not overlap each other."""
    bpy.context.view_layer.update()  # matrix_world of the last-moved object is stale otherwise
    rooms = {r["id"]: r for r in spec["rooms"]}
    by_id = {c["id"]: c for c in checks}
    boxes = []
    for o in furniture:
        pts = np.array([(o.matrix_world @ v.co)[:] for v in o.data.vertices])
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        c = by_id[o["creston_placement"]]
        room = rooms.get(o["creston_room"])
        # plan coords: (x, -y)
        corners = [(lo[0] + 0.01, -(lo[1] + 0.01)), (hi[0] - 0.01, -(lo[1] + 0.01)), (lo[0] + 0.01, -(hi[1] - 0.01)), (hi[0] - 0.01, -(hi[1] - 0.01))]
        if room:
            inside = all(arch.point_in_polygon(x, y, room["polygon"]) or arch.dist_to_polygon(x, y, room["polygon"]) < 0.03 for x, y in corners)
            c["inside_room_ok"] = bool(inside)
            if c.get("mount") == "wall":
                gap = min(arch.dist_to_polygon(x, y, room["polygon"]) for x, y in corners)
                c["wall_gap_m"] = round(gap, 3)
                c["floor_contact_ok"] = gap <= 0.05
        boxes.append((o["creston_placement"], lo, hi, c))
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            if a[3].get("mount") != "floor" or b[3].get("mount") != "floor":
                continue
            if "rug" in (a[3]["item"], b[3]["item"]):
                continue
            ov = np.maximum(0, np.minimum(a[2], b[2]) - np.maximum(a[1], b[1]))
            vol = float(ov.prod())
            small = min(float(np.prod(a[2] - a[1])), float(np.prod(b[2] - b[1]))) or 1e-9
            if vol / small > 0.15:
                a[3].setdefault("overlaps", []).append(b[0])
                b[3].setdefault("overlaps", []).append(a[0])


# ---------------------------------------------------------------- validation
def ray(origin: Vector, direction: Vector, max_dist: float, skip_kinds=("glass", "window_frame", "door_frame", "furniture")):
    dg = bpy.context.evaluated_depsgraph_get()
    scene = bpy.context.scene
    o = origin.copy()
    travelled = 0.0
    for _ in range(12):
        hit, loc, normal, _idx, obj, _m = scene.ray_cast(dg, o, direction, distance=max_dist - travelled)
        if not hit:
            return None
        kind = obj.get("creston_kind") if obj else None
        if kind in skip_kinds:
            step = (loc - o).length + 1e-4
            travelled += step
            o = loc + direction * 1e-4
            continue
        return travelled + (loc - o).length, obj
    return None


def _embedded(w: dict, walls: list) -> bool:
    fr, L = arch.wall_frame(w)
    mid = fr.at(L / 2)
    for other in walls:
        if other is w or other["level"] != w["level"]:
            continue
        ofr, OL = arch.wall_frame(other)
        rel = (mid[0] - ofr.origin[0], mid[1] - ofr.origin[1])
        t = rel[0] * ofr.u[0] + rel[1] * ofr.u[1]
        s = rel[0] * ofr.n[0] + rel[1] * ofr.n[1]
        if -0.01 <= t <= OL + 0.01 and abs(s) <= float(other["thickness_m"]) / 2 + 0.01 and L <= float(other["thickness_m"]) + 0.05:
            return True
    return False


def plan_conformance(spec: dict, objects: list, builder) -> dict:
    checks: dict[str, bool] = {}
    errors: list[str] = []
    detail: dict = {"walls": [], "openings": [], "rooms": []}
    walls = spec["walls"]
    for w in walls:
        fr, L = arch.wall_frame(w)
        T = float(w["thickness_m"])
        z0 = builder.z0(w["level"])
        if _embedded(w, walls):
            # a stub entirely inside another wall (plan artefact): nothing to measure
            detail["walls"].append({"id": w["id"], "thickness_m": T, "measured_m": None, "embedded": True, "ok": True})
            continue
        # sample away from openings: try along the wall
        samples = [L * f for f in (0.5, 0.3, 0.7, 0.15, 0.85)]
        measured = None
        for t in samples:
            px, py = fr.at(t)
            if builder._in_opening(px, py, w["level"]):
                continue
            n3 = tpl.plan_to_blender(fr.n[0], fr.n[1], 0).normalized()
            start = tpl.plan_to_blender(px, py, z0 + 1.2) + n3 * (T / 2 + 0.3)
            a = ray(start, -n3, 1.0 + T)
            start2 = tpl.plan_to_blender(px, py, z0 + 1.2) - n3 * (T / 2 + 0.3)
            b = ray(start2, n3, 1.0 + T)
            if a and b:
                m = (T + 0.6) - a[0] - b[0]
                # T-junctions put a probe inside the joining wall; keep the
                # sample that measures this wall's own faces.
                if measured is None or abs(m - T) < abs(measured - T):
                    measured = m
        ok = measured is not None and abs(measured - T) <= TOL["wall_thickness_m"]
        detail["walls"].append({"id": w["id"], "thickness_m": T, "measured_m": None if measured is None else round(measured, 4), "ok": ok})
        if not ok:
            errors.append(f"wall {w['id']}: thickness {measured if measured is None else round(measured, 4)} m vs {T} m")
    checks["walls_built_at_thickness"] = all(d["ok"] for d in detail["walls"])

    for o in spec["openings"]:
        fr = builder._opening_frame(o)
        wall = builder.walls.get(o.get("wall_id"))
        T = float(wall["thickness_m"]) if wall else 0.21
        z0 = builder.z0(o["level"])
        zc = z0 + (float(o.get("sill_m", 0)) + float(o.get("head_m", 2.1))) / 2
        n3 = tpl.plan_to_blender(fr.n[0], fr.n[1], 0).normalized()
        start = tpl.plan_to_blender(o["center"][0], o["center"][1], zc) + n3 * (T / 2 + 0.05)
        hit = ray(start, -n3, T + 0.1)
        # below the sill / above the head there must be wall
        lintel = ray(tpl.plan_to_blender(o["center"][0], o["center"][1], z0 + float(o.get("head_m", 2.1)) + 0.1) + n3 * (T / 2 + 0.05), -n3, T + 0.1)
        ok = hit is None and lintel is not None
        if o["kind"] == "window" and float(o.get("sill_m", 0)) > 0.2:
            below = ray(tpl.plan_to_blender(o["center"][0], o["center"][1], z0 + float(o["sill_m"]) - 0.1) + n3 * (T / 2 + 0.05), -n3, T + 0.1)
            ok = ok and below is not None
        detail["openings"].append({"id": o["id"], "kind": o["kind"], "open": hit is None, "lintel": lintel is not None, "ok": ok})
        if not ok:
            errors.append(f"opening {o['id']} is not a real opening in its wall")
    checks["openings_are_real"] = all(d["ok"] for d in detail["openings"])

    floors = {o.get("creston_room"): o for o in objects if o.get("creston_kind") == "floor"}
    for r in spec["rooms"]:
        f = floors.get(r["id"])
        area = None
        if f:
            area = sum(p.area for p in f.data.polygons)
        want = arch.polygon_area(r["polygon"])
        ok = area is not None and abs(area - want) <= TOL["room_area_rel"] * want
        detail["rooms"].append({"id": r["id"], "area_m2": None if area is None else round(area, 3), "plan_area_m2": round(want, 3), "ok": ok})
        if not ok:
            errors.append(f"room {r['id']}: floor area {area} m2 vs plan {round(want, 3)} m2")
    checks["rooms_match_plan"] = all(d["ok"] for d in detail["rooms"])

    xs = [c for w in walls for c in (w["start"][0], w["end"][0])]
    ys = [c for w in walls for c in (w["start"][1], w["end"][1])]
    wall_objs = [o for o in objects if o.get("creston_kind") == "wall"]
    pts = np.array([(o.matrix_world @ v.co)[:] for o in wall_objs for v in o.data.vertices])
    built = (pts[:, 0].max() - pts[:, 0].min(), pts[:, 1].max() - pts[:, 1].min())
    want = (max(xs) - min(xs), max(ys) - min(ys))
    fp_ok = all(abs(b - w) <= TOL["footprint_m"] for b, w in zip(built, want))
    detail["footprint"] = {"built_m": [round(v, 3) for v in built], "plan_m": [round(v, 3) for v in want], "ok": fp_ok}
    checks["footprint_matches_plan"] = fp_ok
    if not fp_ok:
        errors.append(f"footprint {detail['footprint']['built_m']} vs plan {detail['footprint']['plan_m']}")
    return {"passed": not errors, "checks": checks, "errors": errors, "detail": detail, "tolerances": TOL}


def material_report(objects: list) -> dict:
    per_material = {}
    untextured = []
    for o in objects:
        for i, slot in enumerate(o.material_slots):
            m = slot.material
            if m is None:
                untextured.append(f"{o.name}[{i}]")
                continue
            if m.name in per_material:
                continue
            nodes = m.node_tree.nodes if m.use_nodes else {}
            maps = {k: bool(nodes.get(f"tex_{k}") and nodes.get(f"tex_{k}").image) for k in ("albedo", "roughness", "normal", "ao")}
            stats = mats.albedo_stats(m)
            per_material[m.name] = {"library_id": m.get("creston_library_id"), "maps": maps, **stats,
                                    "colorspaces": {k: nodes.get(f"tex_{k}").image.colorspace_settings.name for k in maps if maps[k]}}
            if not all(maps.values()):
                untextured.append(m.name)
    return {"materials": per_material, "untextured": untextured}


# ------------------------------------------------------------------- export
def export_glb(path: str, objects: list) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    for o in objects:
        o.select_set(True)
    bpy.ops.export_scene.gltf(
        filepath=path,
        export_format="GLB",
        use_selection=True,
        use_visible=True,
        export_apply=True,
        export_yup=True,
        export_texcoords=True,
        export_normals=True,
        export_tangents=False,
        export_vertex_color="NONE",
        export_attributes=False,
        export_extras=True,
        export_lights=False,
        export_cameras=False,
        export_animations=False,
        export_image_format="WEBP",
        export_image_quality=90,
        export_materials="EXPORT",
    )


def patch_glb(path: str, pages: list[tuple[bytes, float]], render_extras: dict) -> dict:
    blob = open(path, "rb").read()
    jlen = struct.unpack("<I", blob[12:16])[0]
    doc = json.loads(blob[20:20 + jlen])
    bstart = 20 + jlen
    blen = struct.unpack("<I", blob[bstart:bstart + 4])[0]
    binary = bytearray(blob[bstart + 8:bstart + 8 + blen])
    lightmaps = []
    for i, (png, scale) in enumerate(pages):
        while len(binary) % 4:
            binary.append(0)
        off = len(binary)
        binary.extend(png)
        doc.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": off, "byteLength": len(png)})
        doc.setdefault("images", []).append({"bufferView": len(doc["bufferViews"]) - 1, "mimeType": "image/png", "name": f"crestion_lightmap_{i}"})
        doc.setdefault("samplers", []).append({"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071})
        doc.setdefault("textures", []).append({"source": len(doc["images"]) - 1, "sampler": len(doc["samplers"]) - 1, "name": f"crestion_lightmap_{i}"})
        lightmaps.append({"version": 1, "texture": len(doc["textures"]) - 1, "texCoord": 1, "scale": scale,
                          "intensity": scale * math.pi, "preset": render_extras["preset"], "page": i})
    while len(binary) % 4:
        binary.append(0)
    doc["buffers"][0]["byteLength"] = len(binary)
    extras = doc.setdefault("extras", {})
    if lightmaps:
        extras["crestionLightmap"] = lightmaps[0]  # viewers that know one lightmap
        extras["crestionLightmaps"] = lightmaps
    for m in doc.get("materials", []):
        page = int((m.get("extras") or {}).get("creston_lightmap_page", 0))
        m.setdefault("extras", {})["crestionLightmapPage"] = page
    extras["crestionRender"] = render_extras
    enc = json.dumps(doc, separators=(",", ":")).encode()
    while len(enc) % 4:
        enc += b" "
    total = 12 + 8 + len(enc) + 8 + len(binary)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, total))
        fh.write(struct.pack("<II", len(enc), 0x4E4F534A))
        fh.write(enc)
        fh.write(struct.pack("<II", len(binary), 0x004E4942))
        fh.write(bytes(binary))
    return {"materials": len(doc.get("materials", [])), "meshes": len(doc.get("meshes", [])),
            "primitives": sum(len(m["primitives"]) for m in doc.get("meshes", [])), "images": len(doc.get("images", []))}


def three_pos(v: Vector) -> list[float]:
    return [round(v.x, 4), round(v.z, 4), round(-v.y, 4)]


# --------------------------------------------------------------------- main
def run(args) -> dict:
    started = time.time()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.chdir(out)
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    version = tpl.check_version(args.expect_version)
    tier = tpl.TIERS[args.tier]
    scene = tpl.reset_scene(args.tier)
    lib = mats.Library(tier["texture_px"])
    builder = arch.ArchitectureBuilder(spec, lib)
    shell = builder.build()
    furniture, furniture_checks = import_furniture(spec, args.engine_glb, lib)
    furniture_collisions(furniture, spec, furniture_checks)
    everything = shell + furniture
    for o in everything:
        mats.box_map_uvs(o, mats.slot_tiles(o))

    conformance = plan_conformance(spec, everything, builder)
    log(f"plan conformance: {'pass' if conformance['passed'] else 'FAIL'} {conformance['errors'][:3]}")

    rig = tpl.build_lighting(spec, args.preset, builder.windows_for_portals, builder.rooms_with_windows)
    rig_counts = {k: sum(1 for o in rig.objects if o.name.startswith(k + "_")) for k in ("Portal", "Practical", "Fill")}
    rig_counts["Sun"] = sum(1 for o in rig.objects if o.name == "Sun")
    bakeable = [o for o in everything if o.get("creston_kind") != "glass"]
    groups: dict[int, list] = {}
    for o in bakeable:
        groups.setdefault(int(o.get("creston_room", -1)), []).append(o)
    atlas = bake.assign_tiles(groups, tier["tile_px"])
    bake.build_lightmap_uvs(groups, atlas)
    bake.page_materials(groups, atlas)
    for o in [o for o in everything if o.get("creston_kind") == "glass"]:
        bake._set_active_layer(o, "lightmap")
        o.data.uv_layers.active = o.data.uv_layers["UVMap"]
    pages_px, pages_raw = bake.bake(groups, atlas, args.samples or tier["samples"])
    encoded = [bake.encode(p) for p in pages_px]
    lightmap_report = [
        bake.tile_metrics(pages_px[atlas["layout"][rid][0]], pages_raw[atlas["layout"][rid][0]], encoded[atlas["layout"][rid][0]][0], atlas, rid)
        for rid in sorted(groups)
    ]

    # views: spawn plus one fixed view per room (regression + thumbnail)
    views = []
    obstacles = []  # plan-space furniture footprints the camera must not stand in
    bpy.context.view_layer.update()
    for f in furniture:
        pts = np.array([(f.matrix_world @ v.co)[:] for v in f.data.vertices])
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        obstacles.append((lo[0] - 0.25, -hi[1] - 0.25, hi[0] + 0.25, -lo[1] + 0.25))
    spawn = spec.get("spawn") or {}
    if spawn.get("position") and spec["rooms"]:
        room0 = next((r for r in spec["rooms"] if r["id"] == spawn.get("room_id")), spec["rooms"][0])
        xs = [p[0] for p in room0["polygon"]]
        ys = [p[1] for p in room0["polygon"]]
        cam = tpl.make_camera("Cam_spawn", spawn["position"], ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2), builder.z0(room0["level"]))
        if (Vector(spawn["position"]) - Vector(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))).length < 0.5:
            cam = tpl.room_camera(spec, room0, "Cam_spawn", obstacles)
        views.append({"id": "spawn", "room": room0["id"], "camera": cam})
    for r in spec["rooms"]:
        views.append({"id": f"room-{r['id']}", "room": r["id"], "camera": tpl.room_camera(spec, r, f"Cam_room_{r['id']}", obstacles)})
    bpy.context.view_layer.update()
    view_extras = []
    for v in views:
        c = v["camera"]
        fwd = c.matrix_world.to_3x3() @ Vector((0, 0, -1))
        view_extras.append({"id": v["id"], "room": v["room"], "eye": three_pos(c.location), "target": three_pos(c.location + fwd * 3.0),
                            "fov_deg": tpl.CAMERA_FOV_DEG})

    preview = None
    if not args.no_preview and views:
        scene.camera = views[0]["camera"]
        scene.render.resolution_x, scene.render.resolution_y = 960, 540
        scene.cycles.samples = 64 if args.tier != "draft" else 24
        scene.cycles.use_denoising = True
        scene.render.image_settings.file_format = "WEBP"
        scene.render.image_settings.quality = 90
        scene.render.filepath = str(out / "preview_cycles.webp")
        t0 = time.time()
        bpy.ops.render.render(write_still=True)
        preview = str(out / "preview_cycles.webp")
        log(f"cycles preview in {time.time() - t0:.0f}s")

    # lights and cameras never leave Blender
    for o in list(bpy.data.objects):
        if o.type in ("LIGHT", "CAMERA"):
            bpy.data.objects.remove(o, do_unlink=True)

    glb = str(out / "scene.glb")
    export_glb(glb, everything)
    pngs = [(bake.png_bytes(rgb8, f"lm_{i}"), scale) for i, (rgb8, scale) in enumerate(encoded)]
    preset = tpl.PRESETS[args.preset]
    render_extras = {
        "version": 1, "preset": args.preset, "material_pack": args.material_pack, "quality_tier": args.tier,
        "toneMapping": "ACESFilmic", "exposure": round(2 ** (preset.exposure_ev - 2.7), 3),  # ACES in three.js matched to AgX in Cycles (villa spawn view, mean luminance)
        "exposureEv": preset.exposure_ev, "outputColorSpace": "srgb",
        "environment": preset.hdri.replace(".exr", ""), 
        "lightmapPrimary": True, "eyeHeight": tpl.EYE_HEIGHT_M, "fovDeg": tpl.CAMERA_FOV_DEG,
        "views": view_extras, "builder": f"blender {version}",
    }
    # The environment only stands in for the room's own surfaces in
    # reflections: scale it to the baked interior light (radiance of a ~0.6
    # albedo surface under the mean interior irradiance), not to the sky.
    interior = [r["mean"] for r in lightmap_report if r["room"] >= 0 and r.get("mean")]
    mean_e = float(np.median(interior)) if interior else 0.1
    render_extras["environmentIntensity"] = round(min(1.0, max(0.003, mean_e * 0.6 / math.pi / 0.7)), 4)
    glb_stats = patch_glb(glb, pngs, render_extras)

    triangles = sum(sum(len(p.vertices) - 2 for p in o.data.polygons) for o in everything)
    per_room_draws: dict[int, int] = {}
    for o in everything:
        per_room_draws[int(o.get("creston_room", -1))] = per_room_draws.get(int(o.get("creston_room", -1)), 0) + max(1, len(o.material_slots))
    details = builder.report | {
        "bevel_m": arch.BEVEL_M,
        "rooms_with_skirting": len({o["creston_room"] for o in shell if o.get("creston_kind") == "skirting"}),
        "rooms_with_cornice": len({o["creston_room"] for o in shell if o.get("creston_kind") == "cornice"}),
        "rooms": len(spec["rooms"]),
        "doors": sum(1 for o in spec["openings"] if o["kind"] != "window"),
        "windows": sum(1 for o in spec["openings"] if o["kind"] == "window"),
    }
    validation = {
        "schema": "creston.blender_validation",
        "schema_version": "1.0.0",
        "passed": conformance["passed"],
        "blender_version": version,
        "preset": args.preset,
        "material_pack": args.material_pack,
        "quality_tier": args.tier,
        "units": {"system": scene.unit_settings.system, "scale_length": scene.unit_settings.scale_length,
                  "view_transform": scene.view_settings.view_transform},
        "plan_conformance": conformance,
        "architecture": details,
        "furniture": furniture_checks,
        "materials": material_report(everything),
        "lighting": {"preset": args.preset, "hdri": preset.hdri, "sun_azimuth_deg": round(rig.sun_azimuth_deg, 1),
                     "window_portals": rig_counts["Portal"], "practicals": rig_counts["Practical"],
                     "fills": rig_counts["Fill"], "sun": rig_counts["Sun"] > 0},
        "bake": {"tile_px": atlas["tile_px"], "pages": atlas["sizes"], "samples": args.samples or tier["samples"],
                 "denoised": True, "denoiser": "OpenImageDenoise", "rooms": lightmap_report},
        "geometry": {"triangles": triangles, "objects": len(everything), "draw_calls_by_room": per_room_draws, **glb_stats},
        "views": view_extras,
        "seconds": round(time.time() - started, 1),
    }
    (out / "validation.json").write_text(json.dumps(validation, indent=2, default=_jsonable))
    outputs = {"scene.glb": glb, "validation.json": str(out / "validation.json")}
    if preview:
        outputs["preview_cycles.webp"] = preview
    result = {"passed": conformance["passed"], "outputs": outputs, "validation": {"plan_conformance": conformance},
              "seconds": validation["seconds"]}
    if not conformance["passed"]:
        result |= {"error_code": "VALIDATION_MISMATCH", "message": "; ".join(conformance["errors"][:5])}
    return result


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    args = parse_args(argv)
    try:
        result = run(args)
        code = 0 if result["passed"] else 4
    except Exception as exc:  # report as a structured result, never a bare traceback
        traceback.print_exc()
        msg = str(exc)
        code_name = "RENDERER_VERSION_MISMATCH" if msg.startswith("RENDERER_VERSION_MISMATCH") else "RENDERER_FAILED"
        result = {"passed": False, "error_code": code_name, "message": msg, "outputs": {}}
        code = 3
    print("CRESTON_RESULT " + json.dumps(result, default=_jsonable), flush=True)
    return code


def _jsonable(o):
    return o.item() if hasattr(o, "item") else str(o)


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # The bpy wheel can crash while tearing down; the result is already out.
    os._exit(rc)
