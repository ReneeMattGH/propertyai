"""Stage 1: drawings -> parsed floor plan with verified scale and room types.

Behaviour is exactly reconciled_pipeline.run_reconciled_reconstruction's first
half: document ingestion, readability check, the optional UNet hint pass,
the scale gate (raises ScaleConfirmationError) and room-type inference. The
helpers are imported from reconciled_pipeline rather than copied so the two
cannot drift.
"""
from __future__ import annotations

import asyncio
import os
from typing import List, Optional

from engine.errors import JobError
from engine.types import PlanParseInput, PlanParseOutput, ProgressCallback


async def parse_plan(request: PlanParseInput, report: Optional[ProgressCallback] = None) -> PlanParseOutput:
    import cv2  # noqa: F401  (imported by the helpers; fail early if missing)

    from improved_floor_plan_parser import ImprovedFloorPlanParser, UNRESOLVED_SCALE_METHODS
    from reconciled_pipeline import (
        ScaleConfirmationError,
        _apply_text_room_hints,
        ingest_document_bundle,
    )
    from room_types import apply_names, infer_room_types, normalize_confirmed_types

    logs: List[str] = []

    def emit(stage: str, label: str, pct: float, msg: str) -> None:
        logs.append(f"{label} ({pct:.0f}%): {msg}")
        if report:
            report(stage, label, pct, msg)

    request.work_dir.mkdir(parents=True, exist_ok=True)
    emit("INGESTING_DOCUMENTS", "Ingesting PDFs & architectural package", 15.0,
         f"{len(request.document_paths)} source file(s)")
    selected_plan_path, manifest, hints = await asyncio.to_thread(
        ingest_document_bundle, list(request.document_paths), request.work_dir, logs
    )
    selected_hint = next((h for h in hints if h.raster_path == selected_plan_path), None)

    parser = ImprovedFloorPlanParser()
    emit("PARSING_FLOOR_PLAN", "Validating floor plan readability", 28.0, selected_plan_path.name)
    validation = await parser.validate_inputs(str(selected_plan_path))
    if validation.get("errors"):
        raise JobError("PARSE_FAILED", "; ".join(validation["errors"]))

    if os.environ.get("PROPERTYAI_ENABLE_UNET_HINTS", "0") == "1":
        # Same optional hint pass as reconciled_pipeline; never required.
        try:
            import cv2 as _cv2
            from multi_model.services.drawing_segmentation import ArchitecturalDrawingSegmentationService

            seg_svc = ArchitecturalDrawingSegmentationService()
            seg_svc.initialize()
            seg_svc.load("cpu")
            img_arr = _cv2.imread(str(selected_plan_path))
            if img_arr is not None:
                seg_res = seg_svc.execute(img_arr, source_doc=str(selected_plan_path))
                manifest["unet_segmentation_summary"] = {
                    "walls": len(seg_res.wall_polygons),
                    "doors": len(seg_res.door_polygons),
                    "windows": len(seg_res.window_polygons),
                }
            seg_svc.unload()
        except Exception as exc:  # pragma: no cover - optional path
            logs.append(f"Optional UNet hint pass skipped: {exc}")

    eff_width = request.known_width_m
    eff_length = request.known_length_m
    if (not eff_width or not eff_length) and selected_hint and len(selected_hint.dimension_pairs_m) == 1:
        pw_m, pl_m = selected_hint.dimension_pairs_m[0]
        if 3.0 <= pw_m <= 120.0 and 3.0 <= pl_m <= 120.0:
            raise ScaleConfirmationError(
                "The drawing states an overall dimension of "
                f"{pw_m:.2f} m x {pl_m:.2f} m. This is a proposal, not a verified "
                "measurement: confirm it in /ops to authorise geometry.",
                proposal={
                    "storey": 0,
                    "file": selected_hint.file_name,
                    "widthMeters": round(pw_m, 2),
                    "lengthMeters": round(pl_m, 2),
                    "source": "drawing_annotation",
                },
            )

    emit("DETECTING_ROOMS_OPENINGS", "Extracting walls, rooms, doors & windows", 42.0,
         "Running CV & sheet envelope analysis")
    floor_plan = await parser.parse_floor_plan(request.run_id, str(selected_plan_path), eff_width, eff_length)
    if floor_plan.get("status") != "completed":
        raise JobError("PARSE_FAILED", floor_plan.get("error") or "Floor plan parsing failed.")

    scale_resolved = floor_plan.get("scale_resolved")
    if scale_resolved is None:
        scale_resolved = floor_plan.get("scale_source") not in UNRESOLVED_SCALE_METHODS
    if not scale_resolved:
        raise ScaleConfirmationError(
            "Scale could not be verified automatically from this drawing. "
            "Open the project in /ops, enter outer Plan Width & Length (m), and re-approve.",
            proposal={
                "storey": 0,
                "file": selected_hint.file_name if selected_hint else None,
                "reason": str(floor_plan.get("scale_source") or "unresolved"),
            },
        )

    rooms = floor_plan.get("rooms") or []
    emit("INFERRING_ROOM_TYPES", "Assigning room semantics", 55.0, f"Detected {len(rooms)} room(s)")
    inferred = infer_room_types(
        rooms,
        doorways=floor_plan.get("doorways") or (),
        windows=floor_plan.get("windows") or (),
        footprint_m=floor_plan.get("footprint_m"),
    )
    raw = [
        {
            "room_id": item["room_id"],
            "room_type": item.get("suggested_type") or item.get("room_type") or "unknown",
            "name": item.get("name") or "",
        }
        for item in (inferred.get("rooms") or [])
    ]
    room_metadata = normalize_confirmed_types({"rooms": raw}, rooms, fallback=inferred.get("rooms"))
    _apply_text_room_hints(room_metadata, rooms, selected_plan_path, selected_hint, logs)
    apply_names(room_metadata, rooms)
    for md in room_metadata.values():
        md.setdefault("source", "reconciled_auto")

    return PlanParseOutput(
        selected_plan_path=selected_plan_path,
        floor_plan=floor_plan,
        room_metadata=room_metadata,
        document_manifest=manifest,
        known_width_m=eff_width,
        known_length_m=eff_length,
        logs=logs,
    )
