"""Versioned contracts: plan.json, scene_spec.json, catalogue_item.

Schemas live in propertyai/contracts/v1/*.schema.json and are shared with the
Electron admin app. This module converts the engine's internal dicts into the
contracts and validates them. Field-by-field differences from the internal
format are listed in propertyai/contracts/MIGRATION_NOTES.md.
"""
from __future__ import annotations

import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

PLAN_SCHEMA_VERSION = "1.0.0"
SCENE_SPEC_SCHEMA_VERSION = "1.0.0"
CATALOGUE_ITEM_SCHEMA_VERSION = "1.0.0"

ENGINE_DIR = Path(__file__).resolve().parents[1]
PROPERTYAI_DIR = ENGINE_DIR.parent
CONTRACTS_DIR = PROPERTYAI_DIR / "contracts" / "v1"
MATERIAL_MANIFEST = PROPERTYAI_DIR / "blender" / "materials" / "manifest.json"

DEFAULT_STOREY_HEIGHT_M = 2.8
SLAB_THICKNESS_M = 0.2
EYE_HEIGHT_M = 1.65


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
@lru_cache(maxsize=None)
def load_schema(name: str) -> Dict[str, Any]:
    path = CONTRACTS_DIR / f"{name}.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def validate_contract(name: str, document: Any) -> List[str]:
    """Return a list of problems ('' path: message); empty means valid.

    Uses jsonschema (Draft 2020-12). If jsonschema is not installed the
    document is refused rather than passed unchecked.
    """
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return ["jsonschema is not installed in this Python environment (pip install jsonschema)."]
    validator = Draft202012Validator(load_schema(name))
    problems = []
    for error in sorted(validator.iter_errors(document), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in error.absolute_path) or "(root)"
        problems.append(f"{where}: {error.message}")
    return problems


def require_valid(name: str, document: Any) -> None:
    from engine.errors import JobError

    problems = validate_contract(name, document)
    if problems:
        raise JobError("CONTRACT_INVALID", f"{name} breaks its schema: {problems[0]}", {"problems": problems[:10]})


# ---------------------------------------------------------------------------
# Material library
# ---------------------------------------------------------------------------
@lru_cache(maxsize=None)
def material_library() -> Dict[str, Any]:
    if MATERIAL_MANIFEST.is_file():
        return json.loads(MATERIAL_MANIFEST.read_text(encoding="utf-8"))
    return {"materials": [], "room_defaults": {}, "style_overrides": {}, "semantic_slots": {}}


def _styled(material_id: str, style: str) -> str:
    overrides = (material_library().get("style_overrides") or {}).get(style) or {}
    return overrides.get(material_id, material_id)


def _library_entry(material_id: str) -> Optional[Dict[str, Any]]:
    for item in material_library().get("materials") or []:
        if item["id"] == material_id:
            return item
    return None


def _material_block(material_id: str) -> Dict[str, Any]:
    entry = _library_entry(material_id) or {}
    block = {
        "library_id": material_id if entry else None,
        "base_color": list(entry.get("albedo_linear") or [0.5, 0.5, 0.5]),
        "roughness": float(entry.get("roughness", 0.6)),
        "metallic": float(entry.get("metallic", 0.0)),
    }
    transmission = (entry.get("params") or {}).get("transmission")
    if transmission is not None:
        block["transmission"] = float(transmission)
    return block


# ---------------------------------------------------------------------------
# plan.json
# ---------------------------------------------------------------------------
def _r(v: Any, nd: int = 4) -> float:
    return round(float(v), nd)


def _vec2(v: Iterable[Any]) -> List[float]:
    a = list(v)
    return [_r(a[0]), _r(a[1])]


def _sha256(path: Optional[Path]) -> Optional[str]:
    if not path or not Path(path).is_file():
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def plan_json_from_internal(
    *,
    project_id: str,
    run_id: str,
    floor_plan: Dict[str, Any],
    room_metadata: Dict[int, Dict[str, Any]],
    num_floors: int = 1,
    source_path: Optional[Path] = None,
    storey_height_m: float = DEFAULT_STOREY_HEIGHT_M,
) -> Dict[str, Any]:
    fp = floor_plan.get("footprint_m") or {}
    rooms = []
    for room in floor_plan.get("rooms") or []:
        rid = int(room["id"])
        md = room_metadata.get(rid) or room_metadata.get(str(rid)) or {}  # type: ignore[arg-type]
        poly = room.get("polygon_m") or []
        if len(poly) < 3:
            continue
        entry = {
            "id": rid,
            "level": 0,
            "type": str(md.get("room_type") or "unknown"),
            "name": str(md.get("name") or ""),
            "polygon": [_vec2(p) for p in poly],
            "area_m2": _r(room.get("area_m2") or 0.0, 3),
        }
        if md.get("source"):
            entry["type_source"] = str(md["source"])
        if room.get("center_m"):
            entry["center"] = _vec2(room["center_m"])
        rooms.append(entry)

    walls = []
    for wall in floor_plan.get("wall_segments") or []:
        if not wall.get("start_m") or not wall.get("end_m"):
            continue
        walls.append({
            "id": int(wall["id"]),
            "level": 0,
            "start": _vec2(wall["start_m"]),
            "end": _vec2(wall["end_m"]),
            "thickness_m": _r(wall.get("thickness_m") or 0.2, 3),
            "exterior": bool(wall.get("exterior")),
            "orientation": wall.get("orientation") if wall.get("orientation") in ("horizontal", "vertical") else "diagonal",
        })

    openings = []
    for door in floor_plan.get("doorways") or []:
        if not door.get("center_m"):
            continue
        kind = "opening" if door.get("kind") == "opening" else "door"
        openings.append({
            "id": f"door-{int(door['id'])}",
            "level": 0,
            "kind": kind,
            "center": _vec2(door["center_m"]),
            "width_m": _r(door.get("width_m") or 0.9, 3),
            "orientation": door.get("orientation") or "horizontal",
            "sill_m": 0.0,
            "head_m": _r(door.get("head_m") or 2.1, 3),
            "rooms": [int(r) for r in door.get("rooms") or [] if r is not None],
            "exterior": bool(door.get("exterior")),
        })
    for window in floor_plan.get("windows") or []:
        if not window.get("center_m"):
            continue
        room = window.get("room")
        openings.append({
            "id": f"window-{int(window['id'])}",
            "level": 0,
            "kind": "window",
            "center": _vec2(window["center_m"]),
            "width_m": _r(window.get("width_m") or 1.0, 3),
            "orientation": window.get("orientation") or "horizontal",
            "sill_m": _r(window.get("sill_m") if window.get("sill_m") is not None else 0.9, 3),
            "head_m": _r(window.get("head_m") if window.get("head_m") is not None else 2.1, 3),
            "rooms": [int(room)] if room is not None else [],
            "exterior": True,
        })

    doc: Dict[str, Any] = {
        "schema": "creston.plan",
        "schema_version": PLAN_SCHEMA_VERSION,
        "project_id": str(project_id),
        "run_id": str(run_id),
        "units": "m",
        "scale": {
            "pixels_per_meter": float(floor_plan.get("scale_pixels_per_meter") or 1.0),
            "source": str(floor_plan.get("scale_source") or "unknown"),
            "verified": bool(floor_plan.get("scale_verified", floor_plan.get("scale_resolved", False))),
        },
        "footprint_m": {"width": _r(fp.get("width") or 0.01, 3), "length": _r(fp.get("height") or 0.01, 3)},
        "levels": [
            {"index": i, "elevation_m": _r(i * storey_height_m, 3), "height_m": storey_height_m}
            for i in range(max(1, int(num_floors or 1)))
        ],
        "rooms": rooms,
        "walls": walls,
        "openings": openings,
        "warnings": [str(w) for w in floor_plan.get("warnings") or []][:50],
    }
    source: Dict[str, Any] = {}
    if source_path:
        source["file"] = Path(source_path).name
        digest = _sha256(source_path)
        if digest:
            source["sha256"] = digest
    if floor_plan.get("image_dimensions"):
        source["image_px"] = [float(v) for v in floor_plan["image_dimensions"][:2]]
    if source:
        doc["source"] = source
    return doc


# ---------------------------------------------------------------------------
# scene_spec.json
# ---------------------------------------------------------------------------
def _wall_for_opening(opening: Dict[str, Any], walls: List[Dict[str, Any]]) -> Optional[int]:
    """The collinear wall segment the opening is cut into.

    The parser splits walls at openings, so an opening usually sits in the gap
    between two collinear segments rather than on one. Pick the collinear
    segment (same line within half a wall thickness) whose run reaches nearest
    to the opening, allowing a gap of half the opening width plus 15 cm.
    """
    cx, cy = opening["center"]
    reach = opening["width_m"] / 2 + 0.15
    best, best_d = None, math.inf
    for wall in walls:
        (x1, y1), (x2, y2) = wall["start"], wall["end"]
        tol = wall["thickness_m"] / 2 + 0.06
        if opening["orientation"] == "horizontal" and abs(y1 - y2) < 1e-3 and abs(cy - y1) <= tol:
            lo, hi, c = min(x1, x2), max(x1, x2), cx
        elif opening["orientation"] == "vertical" and abs(x1 - x2) < 1e-3 and abs(cx - x1) <= tol:
            lo, hi, c = min(y1, y2), max(y1, y2), cy
        else:
            continue
        gap = 0.0 if lo <= c <= hi else min(abs(c - lo), abs(c - hi))
        if gap <= reach and gap < best_d:
            best, best_d = wall["id"], gap
    return best


def _practical_lights(room: Dict[str, Any], height_m: float) -> List[Dict[str, Any]]:
    """One ceiling light per ~16 m2, on a grid inside the room bounds."""
    xs = [p[0] for p in room["polygon"]]
    zs = [p[1] for p in room["polygon"]]
    w, d = max(xs) - min(xs), max(zs) - min(zs)
    nx = max(1, round(w / 4.0))
    nz = max(1, round(d / 4.0))
    lights = []
    for i in range(nx):
        for j in range(nz):
            lights.append({
                "kind": "ceiling",
                "position": [_r(min(xs) + w * (i + 0.5) / nx), _r(height_m - 0.05), _r(min(zs) + d * (j + 0.5) / nz)],
                "power_w": 40.0 if room["type"] in ("bathroom", "closet", "hallway") else 60.0,
                "color_k": 3000.0 if room["type"] in ("bedroom", "living_room", "dining_room") else 3500.0,
            })
    return lights


def scene_spec_from_internal(
    *,
    plan_json: Dict[str, Any],
    furnishing: Dict[str, Any],
    house_model: Optional[Dict[str, Any]] = None,
    style: str = "modern",
    lighting_preset: str = "daylight",
    material_pack: str = "creston-pbr-v1",
    quality_tier: str = "standard",
) -> Dict[str, Any]:
    lib = material_library()
    defaults = lib.get("room_defaults") or {}
    floor_defaults = defaults.get("floor") or {}
    wall_defaults = defaults.get("wall") or {}
    used: Dict[str, Dict[str, Any]] = {}

    def use(material_id: str) -> str:
        mid = _styled(material_id, style)
        used.setdefault(mid, _material_block(mid))
        return mid

    level0 = plan_json["levels"][0]
    height = float(level0["height_m"])
    walls = []
    for wall in plan_json["walls"]:
        walls.append({
            "id": f"wall-{wall['id']}",
            "level": wall["level"],
            "start": wall["start"],
            "end": wall["end"],
            "thickness_m": max(0.05, wall["thickness_m"]),
            "height_m": height,
            "exterior": wall["exterior"],
            "material": use(wall_defaults.get("default", "wall.plaster_warm_white")),
            **({"exterior_material": use(defaults.get("exterior_wall", "stone.concrete_polished"))} if wall["exterior"] else {}),
            "openings": [],
        })
    wall_index = {w["id"]: w for w in walls}

    openings = []
    for op in plan_json["openings"]:
        wid = _wall_for_opening(op, plan_json["walls"])
        entry = {
            "id": op["id"],
            "level": op["level"],
            "kind": op["kind"],
            "wall_id": f"wall-{wid}" if wid is not None else None,
            "center": op["center"],
            "width_m": op["width_m"],
            "orientation": op["orientation"],
            "sill_m": float(op.get("sill_m") or 0.0),
            "head_m": float(op.get("head_m") or 2.1),
            "rooms": op.get("rooms") or [],
            "exterior": bool(op.get("exterior")),
            "frame_material": use(defaults.get("window_frame" if op["kind"] == "window" else "door_frame", "wood.trim_painted")),
        }
        if op["kind"] == "window":
            entry["glass_material"] = use(defaults.get("glass", "glass.clear"))
        openings.append(entry)
        if entry["wall_id"] in wall_index:
            wall_index[entry["wall_id"]]["openings"].append(op["id"])

    rooms, slabs = [], []
    for room in plan_json["rooms"]:
        floor_mat = use(floor_defaults.get(room["type"], floor_defaults.get("unknown", "floor.oak_natural")))
        wall_mat = use(wall_defaults.get(room["type"], wall_defaults.get("default", "wall.plaster_warm_white")))
        ceiling_mat = use(defaults.get("ceiling", "ceiling.paint_flat_white"))
        spec_room = {
            "id": room["id"], "level": room["level"], "type": room["type"], "name": room["name"],
            "polygon": room["polygon"], "area_m2": room["area_m2"],
            "floor_material": floor_mat, "wall_material": wall_mat, "ceiling_material": ceiling_mat,
        }
        spec_room["practical_lights"] = _practical_lights(spec_room, height)
        rooms.append(spec_room)
        slabs.append({"id": f"floor-{room['id']}", "level": room["level"], "kind": "floor", "room_id": room["id"],
                      "polygon": room["polygon"], "thickness_m": SLAB_THICKNESS_M, "material": floor_mat})
        slabs.append({"id": f"ceiling-{room['id']}", "level": room["level"], "kind": "ceiling", "room_id": room["id"],
                      "polygon": room["polygon"], "thickness_m": SLAB_THICKNESS_M, "material": ceiling_mat})

    slots = lib.get("semantic_slots") or {}
    placements, refs = [], set()
    for item in furnishing.get("items") or []:
        if item.get("status") not in (None, "placed"):
            continue
        asset = str(item.get("asset_id") or item.get("model_id") or "")
        if not asset:
            continue
        refs.add(asset)
        pos = item.get("position") or [0, 0, 0]
        materials = {slot: use(slots[slot]) for slot in item.get("materials") or [] if slot in slots}
        placements.append({
            "id": str(item.get("id")),
            "catalogue_item_id": asset,
            "variant": str(item.get("material_style") or style),
            "room_id": item.get("room_id"),
            "level": 0,
            "position": [_r(pos[0]), _r(pos[1]), _r(pos[2])],
            "rotation_y_deg": _r(item.get("rotation_deg") or 0.0, 2),
            "scale": [_r(v, 4) for v in (item.get("scale") or [1, 1, 1])],
            "size_m": [_r(v, 4) for v in (item.get("size_m") or [0.1, 0.1, 0.1])],
            "materials": materials,
            "parent_id": item.get("parent_item_id"),
        })

    spawn_src = (house_model or {}).get("spawn") or {}
    spawn_pos = spawn_src.get("position")
    if not spawn_pos and rooms:
        spawn_pos = plan_json["rooms"][0].get("center") or rooms[0]["polygon"][0]
    spec = {
        "schema": "creston.scene_spec",
        "schema_version": SCENE_SPEC_SCHEMA_VERSION,
        "project_id": plan_json["project_id"],
        "run_id": plan_json["run_id"],
        "plan_schema_version": plan_json["schema_version"],
        "units": "m",
        "axes": "x-right,y-up,z-plan-down",
        "render": {"lighting_preset": lighting_preset, "material_pack": material_pack,
                   "quality_tier": quality_tier, "style": style},
        "levels": plan_json["levels"],
        "walls": walls,
        "slabs": slabs,
        "openings": openings,
        "rooms": rooms,
        "placements": placements,
        "materials": used,
        "catalogue_refs": sorted(refs),
        "spawn": {"room_id": spawn_src.get("room_id"), "position": _vec2(spawn_pos or [0, 0]), "eye_height_m": EYE_HEIGHT_M},
    }
    return spec


# ---------------------------------------------------------------------------
# catalogue_item
# ---------------------------------------------------------------------------
def catalogue_item_from_spec(spec: Any) -> Dict[str, Any]:
    from furniture_assets import STYLES

    width, height, depth = (float(v) for v in spec.size)
    sku = "CL-%s-%s" % (spec.category[:3].upper(), spec.asset_id.upper().replace("_", "-"))
    return {
        "schema": "creston.catalogue_item",
        "schema_version": CATALOGUE_ITEM_SCHEMA_VERSION,
        "id": spec.asset_id,
        "sku": sku,
        "label": spec.label,
        "category": spec.category,
        "description": getattr(spec, "description", "") or "",
        "source": "procedural",
        "dimensions_m": {"width": round(width, 3), "height": round(height, 3), "depth": round(depth, 3)},
        "pivot": "bottom_center",
        "forward_axis": "+z",
        "collision": bool(spec.collision),
        "lods": [
            {"lod": 0, "max_triangles": 20000, "path": f"catalogue/{spec.asset_id}/0/model.glb", "sha256": None},
            {"lod": 1, "max_triangles": 5000, "path": f"catalogue/{spec.asset_id}/1/model.glb", "sha256": None},
        ],
        "glb_variants": [{"id": f"{spec.asset_id}:{style}", "style": style, "path": None, "sha256": None} for style in STYLES],
        "thumbnail": {"path": None},
        "price": {"amount_minor": None, "currency": None, "status": "unconfigured"},
    }
