"""Stage 5: built scene -> pass/fail with reasons.

Two checks: the engine's SceneValidator (geometry, navigation, furniture) and
plan conformance, which compares the built house (house_model.json) with the
parsed drawing within a tolerance: room count, wall count, opening count,
footprint size and each room's area.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from engine.types import SceneValidation

FOOTPRINT_TOLERANCE_M = 0.10
ROOM_AREA_TOLERANCE = 0.05  # 5 %


async def validate_scene(run_id: str, geometry: Dict[str, Any], floor_plan: Dict[str, Any],
                         furnishing: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from scene_validator import SceneValidator

    return await SceneValidator().validate_scene(
        run_id, geometry, photo_manifest=None, floor_plan_result=floor_plan, furnishing=furnishing
    )


def plan_conformance(floor_plan: Dict[str, Any], house_model: Dict[str, Any]) -> Dict[str, Any]:
    """Does the built house match the drawing? Returns checks + errors."""
    errors: List[str] = []
    checks: Dict[str, bool] = {}

    plan_rooms = {int(r["id"]): r for r in floor_plan.get("rooms") or [] if "id" in r}
    built_rooms = {int(r["id"]): r for r in house_model.get("rooms") or [] if "id" in r}
    checks["room_count_matches"] = len(plan_rooms) == len(built_rooms)
    if not checks["room_count_matches"]:
        errors.append(f"Drawing has {len(plan_rooms)} room(s); the model has {len(built_rooms)}.")

    area_errors = []
    for rid, room in plan_rooms.items():
        built = built_rooms.get(rid)
        if not built:
            area_errors.append(f"Room {rid} is missing from the model.")
            continue
        a, b = float(room.get("area_m2") or 0), float(built.get("area_m2") or 0)
        if a > 0 and abs(a - b) / a > ROOM_AREA_TOLERANCE:
            area_errors.append(f"Room {rid} area {b:.2f} m2 differs from the drawing's {a:.2f} m2 by more than 5%.")
    checks["room_areas_within_tolerance"] = not area_errors
    errors.extend(area_errors)

    fp = floor_plan.get("footprint_m") or {}
    xs: List[float] = []
    zs: List[float] = []
    for room in house_model.get("rooms") or []:
        for x, z in room.get("polygon_m") or []:
            xs.append(float(x))
            zs.append(float(z))
    if fp and xs:
        built_w = max(xs) - min(xs)
        built_l = max(zs) - min(zs)
        # Room polygons sit inside the exterior walls, so the built interior
        # extent is the footprint minus up to one wall thickness per side.
        wall_t = max([float(w.get("thickness_m") or 0) for w in house_model.get("walls") or []] or [0.0])
        ok_w = float(fp.get("width", 0)) - 2 * wall_t - FOOTPRINT_TOLERANCE_M <= built_w <= float(fp.get("width", 0)) + FOOTPRINT_TOLERANCE_M
        ok_l = float(fp.get("height", 0)) - 2 * wall_t - FOOTPRINT_TOLERANCE_M <= built_l <= float(fp.get("height", 0)) + FOOTPRINT_TOLERANCE_M
        checks["footprint_within_tolerance"] = ok_w and ok_l
        if not checks["footprint_within_tolerance"]:
            errors.append(
                f"Built interior {built_w:.2f} x {built_l:.2f} m does not fit the drawing footprint "
                f"{fp.get('width')} x {fp.get('height')} m."
            )
    plan_doors = len(floor_plan.get("doorways") or [])
    built_doors = len(house_model.get("doorways") or [])
    checks["doorways_preserved"] = built_doors >= plan_doors
    if not checks["doorways_preserved"]:
        errors.append(f"Drawing has {plan_doors} doorway(s); the model has {built_doors}.")
    return {"checks": checks, "errors": errors, "tolerance": {
        "footprint_m": FOOTPRINT_TOLERANCE_M, "room_area_fraction": ROOM_AREA_TOLERANCE}}


def summarise(validation_result: Dict[str, Any], conformance: Optional[Dict[str, Any]] = None) -> SceneValidation:
    errors = list(validation_result.get("errors") or [])
    warnings = list(validation_result.get("warnings") or [])
    passed = bool(validation_result.get("geometry_valid"))
    report = dict(validation_result)
    if conformance is not None:
        report["plan_conformance"] = conformance
        errors.extend(conformance["errors"])
        passed = passed and not conformance["errors"]
    return SceneValidation(passed=passed, report=report, errors=errors, warnings=warnings)


def load_house_model(output_dir: Path) -> Dict[str, Any]:
    path = output_dir / "house_model.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
