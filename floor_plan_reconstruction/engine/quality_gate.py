"""Visual quality gate, run before publish.

Reads a Blender build folder (validation.json, scene.glb, thumbnail.webp,
regression.png, viewer_metrics.json) and returns

    {"passed": bool, "checks": [QualityCheck...], "failed_checks": [ids]}

Every mandatory check must pass for the scene version to be published without
a written override (publish_scene_version enforces that in the database). The
result is also written into validation.json under "quality_gate", so the
reason for a block travels with the scene version.

`automated` says how a check is measured:
  full         measured directly on the built scene
  approximate  a reliable proxy (documented in VISUAL_QUALITY_REPORT.md)
"""
from __future__ import annotations

import json
import re
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

TIER_TEXTURE_MIN = {"draft": 512, "standard": 1024, "premium": 2048}
TIER_LIGHTMAP_MIN = {"draft": 512, "standard": 1024, "premium": 2048}
BUDGET = {
    "triangles": 1_500_000,
    "draw_calls_per_room": 300,
    "texture_memory_bytes": 512 * 1024 * 1024,
    "glb_bytes": {"draft": 60_000_000, "standard": 60_000_000, "premium": 120_000_000},
    "fps_integrated": 30.0,
    "fps_discrete": 55.0,  # 60 Hz vsync caps the measurement; 55+ is a held 60
}
BAKE = {"coverage_min": 0.12, "cv_min": 0.05, "residual_max": 0.45, "noise_max": 0.06, "banding_max": 0.25}
ALBEDO = (0.02 - 0.004, 0.90 + 0.004)  # 8-bit quantisation slack
REGRESSION = {"brightness_rel_max": 0.15, "chroma_max": 6.0}
INTEGRATED_GPU = re.compile(r"intel|uhd|iris|radeon\(tm\) graphics|vega \d+ graphics|apple m\d|mali|adreno", re.I)


def _check(cid: str, label: str, passed: bool, *, mandatory: bool = True, value: Any = None, threshold: Any = None,
           reason: str = "", automated: str = "full") -> Dict[str, Any]:
    return {"id": cid, "label": label, "passed": bool(passed), "mandatory": mandatory, "value": value,
            "threshold": threshold, "reason": reason if not passed else "", "automated": automated}


def read_glb_json(path: Path) -> tuple[dict, bytes]:
    blob = path.read_bytes()
    if blob[:4] != b"glTF":
        raise ValueError(f"{path} is not a GLB")
    jlen = struct.unpack("<I", blob[12:16])[0]
    doc = json.loads(blob[20:20 + jlen])
    bstart = 20 + jlen
    blen = struct.unpack("<I", blob[bstart:bstart + 4])[0] if len(blob) > bstart + 8 else 0
    return doc, blob[bstart + 8:bstart + 8 + blen]


def image_size(data: bytes, mime: str) -> tuple[int, int]:
    if mime == "image/png" and len(data) > 24:
        return struct.unpack(">II", data[16:24])
    if mime == "image/webp" and len(data) > 30:
        kind = data[12:16]
        if kind == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if kind == b"VP8L":
            b = struct.unpack("<I", data[21:25])[0]
            return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
        if kind == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    return 0, 0


def glb_stats(path: Path) -> Dict[str, Any]:
    doc, binary = read_glb_json(path)
    tris = 0
    for mesh in doc.get("meshes", []):
        for prim in mesh["primitives"]:
            acc = prim.get("indices", prim["attributes"].get("POSITION"))
            tris += doc["accessors"][acc]["count"] // 3
    textures = []
    for img in doc.get("images", []):
        bv = doc["bufferViews"][img["bufferView"]] if "bufferView" in img else None
        data = binary[bv.get("byteOffset", 0):bv.get("byteOffset", 0) + bv["byteLength"]] if bv else b""
        w, h = image_size(data, img.get("mimeType", ""))
        textures.append({"name": img.get("name", ""), "width": w, "height": h, "mime": img.get("mimeType")})
    draws = sum(len(doc["meshes"][n["mesh"]]["primitives"]) for n in doc.get("nodes", []) if "mesh" in n)
    return {
        "bytes": path.stat().st_size,
        "triangles": tris,
        "draw_calls_total": draws,
        "textures": textures,
        "texture_memory_bytes": int(sum(t["width"] * t["height"] * 4 * 4 / 3 for t in textures)),
        "extensions": doc.get("extensionsUsed", []),
        "extras": doc.get("extras", {}),
        "materials": [m.get("name", "") for m in doc.get("materials", [])],
    }


def _lab_means(img: np.ndarray) -> tuple[float, float, float]:
    """Mean CIE L*, a*, b* of an sRGB uint8 RGB image."""
    c = img.astype(np.float64) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
    xyz = c.reshape(-1, 3) @ m.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    L = 116 * f[:, 1] - 16
    a = 500 * (f[:, 0] - f[:, 1])
    b = 200 * (f[:, 1] - f[:, 2])
    return float(L.mean()), float(a.mean()), float(b.mean())


def _read_rgb(path: Path) -> Optional[np.ndarray]:
    try:
        import cv2  # engine dependency

        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        return None if img is None else img[:, :, ::-1]
    except Exception:
        return None


def compare_regression(current: Path, previous: Path, tile: tuple[int, int, int], views: List[dict]) -> Dict[str, Any]:
    cur, prev = _read_rgb(current), _read_rgb(previous)
    if cur is None or prev is None:
        return {"compared": False, "reason": "regression image unreadable"}
    tw, th, _cols = tile
    flagged, rows = [], []
    for v in views:
        cx, cy = v.get("tile", [0, 0])
        a = cur[cy * th:(cy + 1) * th, cx * tw:(cx + 1) * tw]
        b = prev[cy * th:(cy + 1) * th, cx * tw:(cx + 1) * tw]
        if a.size == 0 or b.size == 0 or a.shape != b.shape:
            rows.append({"view": v["id"], "compared": False})
            continue
        La, aa, ba = _lab_means(a)
        Lb, ab, bb = _lab_means(b)
        brightness = abs(La - Lb) / max(Lb, 1.0)
        chroma = float(np.hypot(aa - ab, ba - bb))
        row = {"view": v["id"], "brightness_shift": round(brightness, 4), "chroma_shift": round(chroma, 3)}
        rows.append(row)
        if brightness > REGRESSION["brightness_rel_max"] or chroma > REGRESSION["chroma_max"]:
            flagged.append(row)
    return {"compared": True, "views": rows, "flagged": flagged}


def run_quality_gate(output_dir: Path, previous_dir: Optional[Path] = None,
                     viewer_metrics: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out = Path(output_dir)
    v = json.loads((out / "validation.json").read_text(encoding="utf-8"))
    if viewer_metrics is None and (out / "viewer_metrics.json").is_file():
        viewer_metrics = json.loads((out / "viewer_metrics.json").read_text(encoding="utf-8"))
    tier = v.get("quality_tier", "standard")
    checks: List[Dict[str, Any]] = []
    add = checks.append

    units = v.get("units", {})
    add(_check("units", "Metric units at scale 1.0", units.get("system") == "METRIC" and units.get("scale_length") == 1.0,
               value=units, threshold={"system": "METRIC", "scale_length": 1.0}, reason="Scene is not metric at scale 1.0."))
    pc = v.get("plan_conformance", {})
    walls = [w for w in pc.get("detail", {}).get("walls", []) if not w.get("embedded")]
    add(_check("wall_thickness", "Walls built at the drawing's thickness", bool(pc.get("checks", {}).get("walls_built_at_thickness")),
               value=[w.get("measured_m") for w in walls][:40], threshold="spec thickness +/- 6 mm",
               reason="; ".join(e for e in pc.get("errors", []) if e.startswith("wall"))[:400]))
    add(_check("plan_conformance", "Rooms, openings and footprint match the plan", bool(pc.get("passed")),
               value=pc.get("checks"), reason="; ".join(pc.get("errors", []))[:400]))

    a = v.get("architecture", {})
    detail_ok = (a.get("door_frames") == a.get("doors") and a.get("window_frames") == a.get("windows") == a.get("window_sills")
                 and a.get("rooms_with_skirting") == a.get("rooms") and a.get("rooms_with_cornice") == a.get("rooms")
                 and 0.002 <= float(a.get("bevel_m", 0)) <= 0.003)
    add(_check("architectural_details", "Bevels, skirting, door frames, window reveals and sills, ceiling trim", detail_ok,
               value={k: a.get(k) for k in ("bevel_m", "doors", "door_frames", "windows", "window_frames", "window_sills",
                                             "rooms", "rooms_with_skirting", "rooms_with_cornice")},
               reason="A door, window or room is missing its trim, or bevels are outside 2-3 mm."))

    m = v.get("materials", {})
    mats = m.get("materials", {})
    full_maps = all(all(x.get("maps", {}).values()) for x in mats.values())
    add(_check("materials_everywhere", "PBR material on every visible surface", not m.get("untextured") and full_maps and bool(mats),
               value={"materials": len(mats), "untextured": m.get("untextured", [])},
               reason="Some surfaces have no material or lack albedo/roughness/normal/AO maps."))
    bad_albedo = [k for k, x in mats.items() if x.get("has_albedo") and not (ALBEDO[0] <= x.get("min", 0) and x.get("max", 1) <= ALBEDO[1])]
    add(_check("albedo_range", "No pure black or pure white albedo", not bad_albedo, value=bad_albedo, threshold=[0.02, 0.90],
               reason=f"Albedo outside 0.02-0.90 linear: {', '.join(bad_albedo)[:300]}"))
    need = TIER_TEXTURE_MIN.get(tier, 1024)
    small = [k for k, x in mats.items() if x.get("size") and min(x["size"]) < need]
    add(_check("texture_resolution", f"Material textures at least {need} px for the {tier} tier", not small, value=small[:20], threshold=need,
               reason=f"Textures below {need} px: {', '.join(small)[:300]}"))
    bad_cs = [k for k, x in mats.items() if x.get("colorspaces") and (x["colorspaces"].get("albedo") != "sRGB" or
              any(cs != "Non-Color" for kk, cs in x["colorspaces"].items() if kk != "albedo"))]
    add(_check("colour_space", "Albedo in sRGB, data maps linear", not bad_cs, value=bad_cs, reason=f"Wrong colour space: {', '.join(bad_cs)}"))

    glb_path = out / "scene.glb"
    stats = glb_stats(glb_path) if glb_path.is_file() else None
    bake = v.get("bake", {})
    rooms = bake.get("rooms", [])
    lm_extras = (stats or {}).get("extras", {}).get("crestionLightmaps") or ([] if not stats else [stats["extras"].get("crestionLightmap")] if stats["extras"].get("crestionLightmap") else [])
    lm_min = TIER_LIGHTMAP_MIN.get(tier, 1024)
    uniform = [r["room"] for r in rooms if r.get("coverage", 0) < BAKE["coverage_min"] or r.get("cv", 0) < BAKE["cv_min"]]
    add(_check("bake_present", "Baked lighting present in every room and not uniform", bool(lm_extras) and bool(rooms) and not uniform,
               value={"pages": len(lm_extras), "rooms": len(rooms), "uniform_or_empty": uniform},
               threshold={"coverage_min": BAKE["coverage_min"], "cv_min": BAKE["cv_min"]},
               reason="No lightmap in the GLB, or a room's lightmap is empty or flat."))
    add(_check("bake_resolution", f"Lightmap at least {lm_min} px per room", int(bake.get("tile_px", 0)) >= lm_min,
               value=bake.get("tile_px"), threshold=lm_min, reason=f"Lightmap tiles are {bake.get('tile_px')} px; the {tier} tier needs {lm_min}."))
    add(_check("bake_denoised", "Every bake denoised", bool(bake.get("denoised")), value=bake.get("denoiser"), reason="Bake was not denoised."))
    splotchy = [r["room"] for r in rooms if r.get("residual", 1) > BAKE["residual_max"] or r.get("noise", 1) > BAKE["noise_max"]]
    add(_check("bake_clean", "Lightmaps not splotchy (enough samples before denoising)", not splotchy,
               value=[{k: r.get(k) for k in ("room", "residual", "noise")} for r in rooms],
               threshold={"residual_max": BAKE["residual_max"], "noise_max": BAKE["noise_max"]},
               reason=f"Rooms {splotchy}: the denoiser had to invent too much; raise bake samples.", automated="approximate"))
    banded = [r["room"] for r in rooms if r.get("banding", 0) > BAKE["banding_max"]]
    add(_check("bake_banding", "Lightmaps not banded", not banded, value=[r.get("banding") for r in rooms], threshold=BAKE["banding_max"],
               reason=f"Rooms {banded} show 8-bit banding.", automated="approximate"))

    furn = v.get("furniture", [])
    scale_bad = [f["id"] for f in furn if not f.get("scale_ok")]
    contact_bad = [f["id"] for f in furn if not f.get("floor_contact_ok") or not f.get("pivot_ok")]
    clash = [f["id"] for f in furn if f.get("overlaps") or f.get("inside_room_ok") is False]
    add(_check("furniture_scale", "Furniture at catalogue scale", not scale_bad, value=scale_bad, threshold="6 % or 3 cm",
               reason=f"Wrong scale: {', '.join(scale_bad)[:300]}"))
    add(_check("furniture_contact", "Floor-level pivots, nothing floating", not contact_bad, value=contact_bad, threshold="5 mm",
               reason=f"Floating or unpivoted: {', '.join(contact_bad)[:300]}"))
    add(_check("furniture_clear", "Nothing intersecting walls or other furniture", not clash, value=clash,
               reason=f"Intersecting: {', '.join(clash)[:300]}", automated="approximate"))

    lighting = v.get("lighting", {})
    windows = a.get("windows", 0)
    rig_ok = (lighting.get("window_portals", 0) >= windows or v.get("preset") == "evening") and (lighting.get("sun") or v.get("preset") in ("overcast", "evening"))
    add(_check("lighting_rig", "HDRI, sun matched to the windows, portals and practicals", bool(rig_ok), value=lighting,
               reason="Lighting rig is incomplete for the preset."))
    render = (stats or {}).get("extras", {}).get("crestionRender", {})
    cam_ok = 1.6 <= float(render.get("eyeHeight", 0)) <= 1.7 and 60 <= float(render.get("fovDeg", 0)) <= 75 and render.get("toneMapping") == "ACESFilmic"
    add(_check("camera_and_tonemap", "Eye height 1.6-1.7 m, FOV 60-75 deg, ACES filmic, sRGB output", cam_ok,
               value={k: render.get(k) for k in ("eyeHeight", "fovDeg", "toneMapping", "exposure", "outputColorSpace")},
               reason="Render settings are missing from the GLB or out of range."))

    if stats:
        add(_check("glb_size", "GLB within the size budget", stats["bytes"] <= BUDGET["glb_bytes"].get(tier, 60_000_000), value=stats["bytes"],
                   threshold=BUDGET["glb_bytes"].get(tier), reason="GLB is too large to stream to clients."))
        add(_check("triangles", "Under 1.5 M triangles", stats["triangles"] <= BUDGET["triangles"], value=stats["triangles"], threshold=BUDGET["triangles"],
                   reason="Too many triangles."))
        add(_check("texture_memory", "Under 512 MB of texture memory", stats["texture_memory_bytes"] <= BUDGET["texture_memory_bytes"],
                   value=stats["texture_memory_bytes"], threshold=BUDGET["texture_memory_bytes"], reason="Textures exceed 512 MB on the GPU."))
        compressed = "EXT_meshopt_compression" in stats["extensions"] or "KHR_draco_mesh_compression" in stats["extensions"]
        add(_check("geometry_compressed", "Geometry compressed (Meshopt or Draco)", compressed, value=stats["extensions"],
                   reason="GLB geometry is not compressed."))
    else:
        add(_check("glb_present", "Final GLB present", False, reason="scene.glb is missing."))

    vm = viewer_metrics or {}
    if vm.get("ok"):
        draws = int(vm.get("maxDrawCalls", 0))
        add(_check("draw_calls", "Under 300 draw calls per room view", draws <= BUDGET["draw_calls_per_room"], value=draws,
                   threshold=BUDGET["draw_calls_per_room"], reason=f"{draws} draw calls in the busiest room view."))
        gpu = str(vm.get("gpu", ""))
        fps = vm.get("fps")
        if vm.get("softwareRenderer"):
            add(_check("viewer_performance", "Frame rate on real graphics hardware", False, value={"gpu": gpu, "fps": fps},
                       reason="Measured on a software renderer; re-run the build on a machine with a GPU.", automated="approximate"))
        else:
            integrated = bool(INTEGRATED_GPU.search(gpu))
            need_fps = BUDGET["fps_integrated"] if integrated else BUDGET["fps_discrete"]
            add(_check("viewer_performance", f"At least {int(round(need_fps if not integrated else 30))} FPS ({'integrated' if integrated else 'discrete'} GPU)",
                       fps is not None and fps >= need_fps, value={"gpu": gpu, "fps": fps, "frame_ms_p95": vm.get("frameMsP95")},
                       threshold=need_fps, reason=f"{fps} FPS on {gpu}.", automated="approximate"))
        thumb = out / "thumbnail.webp"
        img = _read_rgb(thumb) if thumb.is_file() else None
        add(_check("thumbnail", "Thumbnail rendered from the final baked scene", img is not None and float(img.std()) > 4.0,
                   value=str(thumb.name) if thumb.is_file() else None, reason="No thumbnail, or it is blank."))
    else:
        add(_check("draw_calls", "Under 300 draw calls per room view", False, reason="Viewer metrics missing: the viewer check did not run."))
        add(_check("viewer_performance", "Viewer frame rate", False, reason="Viewer metrics missing: the viewer check did not run."))
        add(_check("thumbnail", "Thumbnail rendered from the final baked scene", False, reason="No viewer render, so no thumbnail."))

    regression: Dict[str, Any] = {"compared": False, "reason": "first version"}
    reg_ok = True
    cur_reg = out / "regression.png"
    if previous_dir and (Path(previous_dir) / "regression.png").is_file() and cur_reg.is_file() and vm.get("views"):
        regression = compare_regression(cur_reg, Path(previous_dir) / "regression.png", tuple(vm.get("sheetTile", [480, 270, 3])), vm["views"])
        reg_ok = regression.get("compared", False) and not regression.get("flagged")
    elif not cur_reg.is_file():
        reg_ok = False
        regression = {"compared": False, "reason": "no regression render"}
    add(_check("visual_regression", "No brightness or colour shift against the previous version", reg_ok, value=regression,
               threshold=REGRESSION, reason=f"Shifted views: {[f['view'] for f in regression.get('flagged', [])]}" if regression.get("flagged") else regression.get("reason", "")))

    failed = [c["id"] for c in checks if c["mandatory"] and not c["passed"]]
    result = {"passed": not failed, "checks": checks, "failed_checks": failed, "tier": tier,
              "lighting_preset": v.get("preset"), "material_pack": v.get("material_pack"), "quality_tier": tier,
              "budgets": BUDGET, "glb": {k: stats[k] for k in ("bytes", "triangles", "draw_calls_total", "texture_memory_bytes", "extensions")} if stats else None,
              "regression": regression}
    v["quality_gate"] = result
    (out / "validation.json").write_text(json.dumps(v, indent=2, default=str), encoding="utf-8")
    return result
