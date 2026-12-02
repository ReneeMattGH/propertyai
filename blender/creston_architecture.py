"""Architectural shell from scene_spec: thick walls with real (boolean-cut)
openings and 2.5 mm bevels, floor and ceiling slabs, skirting, ceiling trim,
door casings and linings, window reveals with sills, frames and glazing.

Every object carries custom properties used by the bake, the validator and
the quality gate:
  creston_kind    wall | floor | ceiling | skirting | cornice | door_frame |
                  window_frame | window_sill | glass | furniture
  creston_room    room id the object is lit/baked with (-1 = exterior)
  creston_level   level index
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import bmesh
import bpy
from mathutils import Matrix, Vector

from creston_template import log, plan_to_blender

BEVEL_M = 0.0025  # 2.5 mm, inside the 2-3 mm brief
SKIRTING_H, SKIRTING_D = 0.08, 0.012
CORNICE_H, CORNICE_D = 0.045, 0.03
CASING_W, CASING_D = 0.07, 0.015
LINING_T = 0.02
FRAME_W, FRAME_D = 0.055, 0.07
SILL_T, SILL_PROJ = 0.025, 0.035
EPS = 1e-4


# ----------------------------------------------------------------- helpers
def point_in_polygon(x: float, y: float, poly) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xin:
                inside = not inside
    return inside


def dist_to_polygon(x: float, y: float, poly) -> float:
    best = math.inf
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy or 1e-12
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L2))
        best = min(best, math.hypot(x - (ax + t * dx), y - (ay + t * dy)))
    return best


def polygon_area(poly) -> float:
    return abs(sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly)))) / 2


def new_object(name: str, bm: bmesh.types.BMesh, collection, **props) -> bpy.types.Object:
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    for k, v in props.items():
        obj[k] = v
    return obj


def add_box(bm: bmesh.types.BMesh, center: Vector, size: Vector, rot_z: float = 0.0, mat_index: int = 0) -> None:
    """Box in Blender space: size = (along x', along y', z) in the rotated frame."""
    m = Matrix.Translation(center) @ Matrix.Rotation(rot_z, 4, "Z") @ Matrix.Diagonal((*size, 1.0))
    ret = bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    for f in {f for v in ret["verts"] for f in v.link_faces}:
        f.material_index = mat_index


@dataclass
class Frame:
    """A wall's local frame in plan space."""

    origin: tuple[float, float]
    u: tuple[float, float]  # along the wall
    n: tuple[float, float]  # normal (interior side resolved per opening)

    @property
    def angle(self) -> float:
        # Blender rotation about Z for a box whose local +x runs along u.
        bu = plan_to_blender(self.u[0], self.u[1])
        return math.atan2(bu.y, bu.x)

    def at(self, t: float, s: float = 0.0) -> tuple[float, float]:
        return (self.origin[0] + self.u[0] * t + self.n[0] * s, self.origin[1] + self.u[1] * t + self.n[1] * s)


def wall_frame(wall: dict) -> tuple[Frame, float]:
    (x1, y1), (x2, y2) = wall["start"], wall["end"]
    L = math.hypot(x2 - x1, y2 - y1) or 1e-9
    u = ((x2 - x1) / L, (y2 - y1) / L)
    return Frame((x1, y1), u, (-u[1], u[0])), L


# --------------------------------------------------------------- the build
class ArchitectureBuilder:
    def __init__(self, spec: dict, library, collection=None):
        self.spec = spec
        self.lib = library
        self.col = collection or bpy.context.scene.collection
        self.levels = {lv["index"]: lv for lv in spec["levels"]}
        self.rooms = spec["rooms"]
        self.walls = {w["id"]: w for w in spec["walls"]}
        self.objects: list[bpy.types.Object] = []
        self.windows_for_portals: list[dict] = []
        self.rooms_with_windows: set[int] = set()
        self.report: dict = {"walls": 0, "openings_cut": 0, "door_frames": 0, "window_frames": 0,
                             "window_sills": 0, "skirting_runs": 0, "cornice_runs": 0, "glass_panes": 0}

    # --- room lookups
    def room_at(self, x: float, y: float, level: int):
        for r in self.rooms:
            if r["level"] == level and point_in_polygon(x, y, r["polygon"]):
                return r
        return None

    def nearest_room(self, x: float, y: float, level: int):
        cands = [r for r in self.rooms if r["level"] == level] or self.rooms
        return min(cands, key=lambda r: dist_to_polygon(x, y, r["polygon"]))

    def z0(self, level: int) -> float:
        return float(self.levels.get(level, {"elevation_m": 0.0})["elevation_m"])

    def height(self, level: int) -> float:
        return float(self.levels.get(level, {"height_m": 2.8})["height_m"])

    # --- walls
    def build_walls(self) -> None:
        for level in sorted(self.levels):
            walls = [w for w in self.spec["walls"] if w["level"] == level]
            if not walls:
                continue
            z0 = self.z0(level)
            bm = bmesh.new()
            for w in walls:
                fr, L = wall_frame(w)
                h = float(w.get("height_m", self.height(level)))
                mid = fr.at(L / 2)
                add_box(bm, plan_to_blender(mid[0], mid[1], z0 + h / 2), Vector((L, float(w["thickness_m"]), h)), fr.angle)
            # scene_spec splits walls at openings; fill each gap so the
            # boolean below cuts a real opening with a lintel and a sill wall.
            for o in self.spec["openings"]:
                if o["level"] != level:
                    continue
                wall = self.walls.get(o.get("wall_id"))
                thick = float(wall["thickness_m"]) if wall else 0.21
                h = float(wall.get("height_m", self.height(level))) if wall else self.height(level)
                fr = self._opening_frame(o)
                add_box(bm, plan_to_blender(o["center"][0], o["center"][1], z0 + h / 2),
                        Vector((float(o["width_m"]) + 0.06, thick, h)), fr.angle)
            base = new_object(f"Walls_L{level}", bm, self.col)
            cutters = self._opening_cutters(level, walls)
            mod = base.modifiers.new("cut", "BOOLEAN")
            mod.operation = "DIFFERENCE"
            mod.solver = "EXACT"
            mod.use_self = True  # overlapping wall boxes are unioned
            mod.use_hole_tolerant = True
            if cutters:
                mod.operand_type = "COLLECTION"
                mod.collection = cutters
            self._apply_all(base)
            if cutters:
                for o in list(cutters.objects):
                    bpy.data.objects.remove(o)
                bpy.data.collections.remove(cutters)
            self._dissolve_coplanar(base)
            self._drop_hidden_faces(base, z0)
            self.report["walls"] += len(walls)
            self._assign_wall_materials(base, level, walls)
            for obj in self._split_by_room(base, level, "wall"):
                bev = obj.modifiers.new("bevel", "BEVEL")
                bev.width = BEVEL_M
                bev.segments = 2
                bev.limit_method = "ANGLE"
                bev.angle_limit = math.radians(40)
                bev.harden_normals = True
                bev.use_clamp_overlap = True
                self._apply_all(obj)
                obj["creston_bevel_m"] = BEVEL_M
                self.objects.append(obj)

    def _opening_cutters(self, level: int, walls: list[dict]):
        ops = [o for o in self.spec["openings"] if o["level"] == level]
        if not ops:
            return None
        coll = bpy.data.collections.new(f"Cutters_L{level}")
        z0 = self.z0(level)
        for o in ops:
            wall = self.walls.get(o.get("wall_id"))
            thick = float(wall["thickness_m"]) if wall else 0.25
            fr = self._opening_frame(o)
            sill = float(o.get("sill_m", 0.0))
            head = float(o.get("head_m", 2.1))
            bm = bmesh.new()
            c = fr.at(0.0)
            add_box(bm, plan_to_blender(c[0], c[1], z0 + (sill + head) / 2 - (0.02 if sill <= 0 else 0)),
                    Vector((float(o["width_m"]), thick + 0.2, head - sill + (0.04 if sill <= 0 else 0))), fr.angle)
            obj = new_object(f"cut_{o['id']}", bm, coll)
            obj.hide_render = True
            self.report["openings_cut"] += 1
        return coll

    def _opening_frame(self, o: dict) -> Frame:
        wall = self.walls.get(o.get("wall_id"))
        if wall:
            fr, _ = wall_frame(wall)
            u = fr.u
        else:
            u = (1.0, 0.0) if o.get("orientation") == "horizontal" else (0.0, 1.0)
        n = (-u[1], u[0])
        cx, cy = o["center"]
        # Interior side: towards a room (for an interior door either side works).
        probe = 0.3
        if not self.room_at(cx + n[0] * probe, cy + n[1] * probe, o["level"]) and self.room_at(cx - n[0] * probe, cy - n[1] * probe, o["level"]):
            n = (-n[0], -n[1])
            u = (-u[0], -u[1])
        return Frame((cx, cy), u, n)

    def _apply_all(self, obj) -> None:
        bpy.context.view_layer.objects.active = obj
        for m in list(obj.modifiers):
            with bpy.context.temp_override(object=obj, active_object=obj):
                bpy.ops.object.modifier_apply(modifier=m.name)

    def _dissolve_coplanar(self, obj) -> None:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-4)
        bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(1.0), verts=bm.verts, edges=bm.edges)
        bm.to_mesh(obj.data)
        bm.free()

    def _drop_hidden_faces(self, obj, z0: float) -> None:
        """Faces at floor level facing down are never visible."""
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        mw = obj.matrix_world
        dead = [f for f in bm.faces if f.normal.z < -0.99 and abs((mw @ f.calc_center_median()).z - z0) < 0.01]
        bmesh.ops.delete(bm, geom=dead, context="FACES")
        bm.to_mesh(obj.data)
        bm.free()

    def _assign_wall_materials(self, obj, level: int, walls: list[dict]) -> None:
        mats: list[str] = []

        def slot(mid: str) -> int:
            if mid not in mats:
                mats.append(mid)
                obj.data.materials.append(self.lib.material(mid))
            return mats.index(mid)

        ext_mat = next((w.get("exterior_material") for w in walls if w.get("exterior") and w.get("exterior_material")), None) or "stone.concrete_polished"
        default_int = next((w["material"] for w in walls), "wall.plaster_warm_white")
        rooms_attr = obj.data.attributes.new("creston_room", "INT", "FACE")
        values = []
        for poly in obj.data.polygons:
            c = obj.matrix_world @ poly.center
            n = poly.normal
            px, py = c.x + n.x * 0.06, -(c.y + n.y * 0.06)
            room = self.room_at(px, py, level) if abs(n.z) < 0.5 else None
            if room:
                poly.material_index = slot(room.get("wall_material") or default_int)
                values.append(int(room["id"]))
                continue
            near = self.nearest_room(c.x, -c.y, level)
            outside = abs(n.z) < 0.5 and dist_to_polygon(px, py, near["polygon"]) > 0.15 and not self._in_opening(px, py, level)
            poly.material_index = slot(ext_mat if outside else (near.get("wall_material") or default_int))
            values.append(-1 if outside else int(near["id"]))
        rooms_attr.data.foreach_set("value", values)

    def _in_opening(self, x: float, y: float, level: int) -> bool:
        """True when (x, y) lies inside an opening's hole (a reveal face's probe)."""
        for o in self.spec["openings"]:
            if o["level"] != level:
                continue
            wall = self.walls.get(o.get("wall_id"))
            half_t = (float(wall["thickness_m"]) if wall else 0.21) / 2
            fr = self._opening_frame(o)
            rel = (x - o["center"][0], y - o["center"][1])
            t = rel[0] * fr.u[0] + rel[1] * fr.u[1]
            s = rel[0] * fr.n[0] + rel[1] * fr.n[1]
            if abs(t) <= float(o["width_m"]) / 2 + 0.01 and abs(s) <= half_t + 0.01:
                return True
        return False

    def _split_by_room(self, obj, level: int, kind: str) -> list[bpy.types.Object]:
        values = [0] * len(obj.data.polygons)
        obj.data.attributes["creston_room"].data.foreach_get("value", values)
        out = []
        for rid in sorted(set(values)):
            bm = bmesh.new()
            bm.from_mesh(obj.data)
            layer = bm.faces.layers.int.get("creston_room")
            bmesh.ops.delete(bm, geom=[f for f in bm.faces if f[layer] != rid], context="FACES")
            if not bm.faces:
                bm.free()
                continue
            name = f"{kind.title()}_L{level}_{'ext' if rid < 0 else f'r{rid}'}"
            part = new_object(name, bm, self.col, creston_kind=kind, creston_room=rid, creston_level=level)
            for m in obj.data.materials:
                part.data.materials.append(m)
            out.append(part)
        bpy.data.objects.remove(obj)
        return out

    # --- slabs
    def build_slabs(self) -> None:
        for slab in self.spec["slabs"]:
            level = slab["level"]
            z0 = self.z0(level)
            h = self.height(level)
            t = float(slab["thickness_m"])
            poly = slab["polygon"]
            bm = bmesh.new()
            top = slab["kind"] == "floor"
            zf = z0 if top else z0 + h
            verts = [bm.verts.new(plan_to_blender(x, y, zf)) for x, y in poly]
            face = bm.faces.new(verts)
            bmesh.ops.recalc_face_normals(bm, faces=[face])
            want_up = top
            if (face.normal.z > 0) != want_up:
                face.normal_flip()
            ext = bmesh.ops.extrude_face_region(bm, geom=[face])
            moved = [v for v in ext["geom"] if isinstance(v, bmesh.types.BMVert)]
            bmesh.ops.translate(bm, verts=moved, vec=Vector((0, 0, -t if top else t)))
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            # Only the walkable/visible face is kept; the extruded sides and back sit inside walls or slabs.
            keep_up = top
            dead = [f for f in bm.faces if not ((f.normal.z > 0.99) if keep_up else (f.normal.z < -0.99)) or abs(f.calc_center_median().z - zf) > 1e-3]
            bmesh.ops.delete(bm, geom=dead, context="FACES")
            kind = "floor" if top else "ceiling"
            rid = slab.get("room_id", -1)
            obj = new_object(f"{kind.title()}_L{level}_r{rid}", bm, self.col, creston_kind=kind,
                             creston_room=int(rid if rid is not None else -1), creston_level=level,
                             creston_area_m2=polygon_area(poly), creston_slab_thickness_m=t)
            obj.data.materials.append(self.lib.material(slab["material"]))
            self.objects.append(obj)

    # --- trims
    def build_trims(self) -> None:
        trim = self.lib.material("wood.trim_painted")
        doors = [o for o in self.spec["openings"] if o["kind"] != "window"]
        for room in self.rooms:
            level = room["level"]
            z0 = self.z0(level)
            h = self.height(level)
            poly = room["polygon"]
            sk = bmesh.new()
            co = bmesh.new()
            n_sk = n_co = 0
            for i in range(len(poly)):
                a, b = poly[i], poly[(i + 1) % len(poly)]
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                if L < 0.05:
                    continue
                u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                n = (-u[1], u[0])
                mid = (a[0] + u[0] * L / 2, a[1] + u[1] * L / 2)
                if not point_in_polygon(mid[0] + n[0] * 0.05, mid[1] + n[1] * 0.05, poly):
                    n = (-n[0], -n[1])
                fr = Frame(a, u, n)
                # door gaps along this edge
                gaps = []
                for d in doors:
                    if d["level"] != level:
                        continue
                    rel = (d["center"][0] - a[0], d["center"][1] - a[1])
                    t = rel[0] * u[0] + rel[1] * u[1]
                    s = rel[0] * n[0] + rel[1] * n[1]
                    if -0.4 < s < 0.05 and -0.5 < t < L + 0.5:
                        half = float(d["width_m"]) / 2 + CASING_W
                        gaps.append((t - half, t + half))
                for t0, t1 in _subtract([(0.0, L)], gaps):
                    if t1 - t0 < 0.03:
                        continue
                    c = fr.at((t0 + t1) / 2, SKIRTING_D / 2 + 0.001)
                    add_box(sk, plan_to_blender(c[0], c[1], z0 + SKIRTING_H / 2 + 0.0005), Vector((t1 - t0, SKIRTING_D, SKIRTING_H)), fr.angle)
                    n_sk += 1
                c = fr.at(L / 2, CORNICE_D / 2 + 0.001)
                add_box(co, plan_to_blender(c[0], c[1], z0 + h - CORNICE_H / 2 - 0.0005), Vector((L, CORNICE_D, CORNICE_H)), fr.angle)
                n_co += 1
            for bm, kind, count in ((sk, "skirting", n_sk), (co, "cornice", n_co)):
                if not bm.faces:
                    bm.free()
                    continue
                obj = new_object(f"{kind.title()}_r{room['id']}", bm, self.col, creston_kind=kind,
                                 creston_room=int(room["id"]), creston_level=level, creston_runs=count)
                obj.data.materials.append(trim)
                self.objects.append(obj)
            self.report["skirting_runs"] += n_sk
            self.report["cornice_runs"] += n_co

    # --- doors and windows
    def build_openings(self) -> None:
        trim = self.lib.material("wood.trim_painted")
        frame_mat = self.lib.material("metal.black_powder")
        glass = self.lib.material("glass.clear")
        sill_in = self.lib.material("stone.quartz_white")
        sill_out = self.lib.material("stone.concrete_polished")
        for o in self.spec["openings"]:
            level = o["level"]
            z0 = self.z0(level)
            wall = self.walls.get(o.get("wall_id"))
            T = float(wall["thickness_m"]) if wall else 0.21
            fr = self._opening_frame(o)
            W = float(o["width_m"])
            sill = float(o.get("sill_m", 0.0))
            head = float(o.get("head_m", 2.1))
            near = self.room_at(*fr.at(0.0, T / 2 + 0.2), level) or self.nearest_room(*fr.at(0.0, 0.3), level)
            rid = int(near["id"]) if near else -1
            bm = bmesh.new()
            if o["kind"] != "window":
                # linings cover the reveal; casings on both faces
                for side in (-1, 1):
                    c = fr.at(side * (W / 2 - LINING_T / 2))
                    add_box(bm, plan_to_blender(c[0], c[1], z0 + head / 2), Vector((LINING_T, T + 0.002, head)), fr.angle)
                c = fr.at(0.0)
                add_box(bm, plan_to_blender(c[0], c[1], z0 + head - LINING_T / 2), Vector((W, T + 0.002, LINING_T)), fr.angle)
                for face in (-1, 1):
                    s = face * (T / 2 + CASING_D / 2 + 0.0005)
                    for side in (-1, 1):
                        c = fr.at(side * (W / 2 + CASING_W / 2 - LINING_T), s)
                        add_box(bm, plan_to_blender(c[0], c[1], z0 + (head + CASING_W) / 2), Vector((CASING_W, CASING_D, head + CASING_W)), fr.angle)
                    c = fr.at(0.0, s)
                    add_box(bm, plan_to_blender(c[0], c[1], z0 + head + CASING_W / 2 - LINING_T), Vector((W + 2 * CASING_W - 2 * LINING_T, CASING_D, CASING_W)), fr.angle)
                obj = new_object(f"DoorFrame_{o['id']}", bm, self.col, creston_kind="door_frame", creston_room=rid, creston_level=level)
                obj.data.materials.append(trim)
                self.objects.append(obj)
                self.report["door_frames"] += 1
                continue
            # window: frame in the wall's middle plane, glazing, inner board and outer ledge
            fz = z0 + sill
            fh = head - sill
            for side in (-1, 1):
                c = fr.at(side * (W / 2 - FRAME_W / 2))
                add_box(bm, plan_to_blender(c[0], c[1], fz + fh / 2), Vector((FRAME_W, FRAME_D, fh)), fr.angle)
            for zz in (fz + FRAME_W / 2, fz + fh - FRAME_W / 2):
                c = fr.at(0.0)
                add_box(bm, plan_to_blender(c[0], c[1], zz), Vector((W - 2 * FRAME_W, FRAME_D, FRAME_W)), fr.angle)
            if W > 1.2:
                c = fr.at(0.0)
                add_box(bm, plan_to_blender(c[0], c[1], fz + fh / 2), Vector((FRAME_W * 0.8, FRAME_D, fh - 2 * FRAME_W)), fr.angle)
            if o.get("exterior", True) and rid >= 0:
                self.rooms_with_windows.add(rid)
            frame = new_object(f"WindowFrame_{o['id']}", bm, self.col, creston_kind="window_frame", creston_room=rid, creston_level=level)
            frame.data.materials.append(frame_mat)
            self.objects.append(frame)
            self.report["window_frames"] += 1

            gbm = bmesh.new()
            c = fr.at(0.0)
            add_box(gbm, plan_to_blender(c[0], c[1], fz + fh / 2), Vector((W - 2 * FRAME_W, 0.008, fh - 2 * FRAME_W)), fr.angle)
            pane = new_object(f"Glass_{o['id']}", gbm, self.col, creston_kind="glass", creston_room=rid, creston_level=level)
            pane.data.materials.append(glass)
            self.objects.append(pane)
            self.report["glass_panes"] += 1

            sbm = bmesh.new()
            inner_depth = T / 2 - FRAME_D / 2 + SILL_PROJ
            c = fr.at(0.0, FRAME_D / 2 + inner_depth / 2)
            add_box(sbm, plan_to_blender(c[0], c[1], fz - SILL_T / 2), Vector((W + 0.06, inner_depth, SILL_T)), fr.angle)
            board = new_object(f"WindowSill_{o['id']}", sbm, self.col, creston_kind="window_sill", creston_room=rid, creston_level=level)
            board.data.materials.append(sill_in)
            self.objects.append(board)
            if o.get("exterior", True):
                lbm = bmesh.new()
                outer_depth = T / 2 - FRAME_D / 2 + 0.05
                c = fr.at(0.0, -(FRAME_D / 2 + outer_depth / 2))
                add_box(lbm, plan_to_blender(c[0], c[1], fz - 0.03), Vector((W + 0.08, outer_depth, 0.04)), fr.angle)
                ledge = new_object(f"WindowLedge_{o['id']}", lbm, self.col, creston_kind="window_sill", creston_room=-1, creston_level=level)
                ledge.data.materials.append(sill_out)
                self.objects.append(ledge)
                # portal on the outer face, emitting inwards (area lights emit along local -Z)
                oc = fr.at(0.0, -(T / 2 + 0.01))
                inward = plan_to_blender(fr.n[0], fr.n[1], 0.0)
                rot = (-inward).to_track_quat("Z", "Y").to_matrix().to_4x4()
                self.windows_for_portals.append({
                    "id": o["id"], "width": W, "height": fh,
                    "outer_matrix": Matrix.Translation(plan_to_blender(oc[0], oc[1], fz + fh / 2)) @ rot,
                })
            self.report["window_sills"] += 1

    def build(self) -> list[bpy.types.Object]:
        self.build_walls()
        self.build_slabs()
        self.build_trims()
        self.build_openings()
        log(f"architecture: {len(self.objects)} objects, {self.report}")
        return self.objects


def _subtract(intervals, gaps):
    out = list(intervals)
    for g0, g1 in gaps:
        nxt = []
        for a, b in out:
            if g1 <= a or g0 >= b:
                nxt.append((a, b))
                continue
            if g0 > a:
                nxt.append((a, g0))
            if g1 < b:
                nxt.append((g1, b))
        out = nxt
    return out
