"""Stage 4: compose the scene.

Runs the engine's repair loop (furnish -> build -> validate, with automatic
plan repairs) exactly as reconciled_pipeline does, including its single retry
that turns clearance-constrained unlabelled rooms into hallways. The result
is the repaired plan, furnishing, geometry and validation, plus the two
contract documents a renderer consumes: plan.json and scene_spec.json.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from engine import catalogue_resolver, geometry_builder, validator
from engine.contracts import plan_json_from_internal, scene_spec_from_internal
from engine.errors import JobError
from engine.types import (
    CatalogueRequest,
    ComposedScene,
    GeometryRequest,
    GeometryResult,
    PlanParseOutput,
)


async def compose(
    *,
    project_id: str,
    run_id: str,
    parsed: PlanParseOutput,
    style: str,
    num_floors: int,
    logs: List[str],
    lighting_preset: str = "daylight",
    material_pack: str = "creston-pbr-v1",
    quality_tier: str = "standard",
) -> ComposedScene:
    from repair_engine import SceneRepairEngine
    from room_types import apply_names

    room_metadata = parsed.room_metadata
    rooms = parsed.floor_plan.get("rooms") or []
    last_geometry: Dict[str, GeometryResult] = {}

    async def _furnish(plan, metadata, f_style, f_variant, allow_partial):
        res = await catalogue_resolver.resolve(
            CatalogueRequest(plan, metadata, f_style, f_variant, allow_partial)
        )
        return res.furnishing

    async def _build(plan, planned_furnishing, f_style):
        res = await geometry_builder.build(GeometryRequest(
            run_id=run_id, floor_plan=plan, room_metadata=room_metadata,
            furnishing=planned_furnishing, style=f_style, num_floors=num_floors,
            known_width_m=parsed.known_width_m, known_length_m=parsed.known_length_m,
        ))
        last_geometry["result"] = res
        return res.geometry

    async def _validate(geometry, plan, planned_furnishing):
        return await validator.validate_scene(run_id, geometry, plan, planned_furnishing)

    async def run_repairs() -> Dict[str, Any]:
        return await SceneRepairEngine().run(
            job_id=run_id, plan=parsed.floor_plan, room_metadata=room_metadata,
            style=style, variant=0, furnish=_furnish, build=_build, validate=_validate,
            log=lambda message: logs.append(message),
        )

    repair = await run_repairs()
    validation_result = repair.get("validation") or {}

    if not validation_result.get("geometry_valid"):
        errs = list(validation_result.get("errors") or [])
        only_unfurnished = bool(errs) and all("received no furniture" in str(e) for e in errs)
        unfurnished: List[int] = []
        if only_unfurnished:
            for e in errs:
                m = re.match(r"Room\s+(\d+)\s+is\s+a\s+", str(e))
                if m:
                    rid = int(m.group(1))
                    if rid in room_metadata and room_metadata[rid].get("source") != "user":
                        unfurnished.append(rid)
        if only_unfurnished and unfurnished:
            for rid in unfurnished:
                room_metadata[rid]["room_type"] = "hallway"
                room_metadata[rid]["name"] = ""
            apply_names(room_metadata, rooms)
            logs.append(
                f"Re-running furnishing after reassigning clearance-constrained unlabelled room(s) {unfurnished} to hallway."
            )
            repair = await run_repairs()
            validation_result = repair.get("validation") or {}

    if not validation_result.get("geometry_valid"):
        errs = validation_result.get("errors") or [repair.get("message") or "Geometry validation failed"]
        raise JobError(
            "GEOMETRY_INVALID",
            f"Generated 3D scene failed geometry validation: {'; '.join(map(str, errs))}",
            {"errors": [str(e) for e in errs][:20]},
        )

    final_plan = repair.get("plan") or parsed.floor_plan
    furnishing = repair.get("furnishing") or {}
    geometry = last_geometry["result"]
    geometry.geometry = repair.get("geometry") or geometry.geometry

    house_model = validator.load_house_model(geometry.output_dir)
    conformance = validator.plan_conformance(final_plan, house_model) if house_model else None
    summary = validator.summarise(validation_result, conformance)
    # Preserve existing behaviour: plan conformance is reported, and enforced
    # later by the Blender build (Phase 5), not by this legacy-equivalent path.
    summary.passed = bool(validation_result.get("geometry_valid"))

    plan_json = plan_json_from_internal(
        project_id=project_id, run_id=run_id, floor_plan=final_plan, room_metadata=room_metadata,
        num_floors=num_floors, source_path=parsed.selected_plan_path,
    )
    scene_spec = scene_spec_from_internal(
        plan_json=plan_json, furnishing=furnishing, house_model=house_model, style=style,
        lighting_preset=lighting_preset, material_pack=material_pack, quality_tier=quality_tier,
    )
    return ComposedScene(
        floor_plan=final_plan, room_metadata=room_metadata, furnishing=furnishing,
        geometry=geometry, validation=summary, scene_spec=scene_spec, plan_json=plan_json,
    )
