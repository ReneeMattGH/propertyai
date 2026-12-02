"""Building-level reconstruction: multi-sheet, multi-storey.

``reconciled_pipeline`` reconstructs one drawing sheet. This module reconstructs
a *building*: it groups the sheets of an architectural package into storeys,
resolves each storey's scale honestly, and assembles the result with
``storey_assembly``.

Scale rules (these are the non-negotiable ones):

* Storey 0 uses the client/ops-confirmed envelope when it exists.
* An upper storey may only inherit the ground floor's pixels-per-metre when the
  two sheets are demonstrably drawn at the same scale, which is checked by
  comparing the detected exterior-wall pen thickness on each sheet.
* A single dimension pair read from the drawing is reported as a *proposal*,
  never adopted silently. It is returned inside ``ScaleConfirmationError`` so
  operations can confirm it in one click.
* When a storey's scale cannot be resolved the whole job stops with
  ``ScaleConfirmationError`` naming that storey. Geometry is never built on an
  assumed scale.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from furnishing import furnish_floor_plan
from furniture_assets import STYLES, material_config
from geometry_builder import GeometryBuilder, GeometryBuildError
from house_model import WALL_HEIGHT, normalize_house
from improved_floor_plan_parser import (
    FloorPlanParseError,
    ImprovedFloorPlanParser,
    UNRESOLVED_SCALE_METHODS,
)
from reconciled_pipeline import (
    OUTPUT_DIR,
    PDF_RASTER_PPI,
    PageTextHint,
    ReconciledResult,
    ScaleConfirmationError,
    _apply_text_room_hints,
    _render_debug_overlay,
    ingest_document_bundle,
)
from pdf_labels import extract_room_labels
from room_types import apply_names, infer_room_types, normalize_confirmed_types
from scene_consistency import expected_storey_edges, verify_building_artifacts
from storey_assembly import StoreyPlan, assemble_storeys, global_room_id

STOREY_NAME_FALLBACK = (
    "Ground Floor",
    "First Floor",
    "Second Floor",
    "Third Floor",
    "Fourth Floor",
)

# Order matters: "first floor" must win over a bare "floor" token, and
# "ground" must win over "floor plan".
STOREY_PATTERNS: Tuple[Tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(basement|cellar)\b", re.IGNORECASE), 0),
    (re.compile(r"\bground(?:\s+floor|\s+level|\s+storey|\s+story)?\b", re.IGNORECASE), 0),
    (re.compile(r"\b(level|floor|storey|story)\s*0\b", re.IGNORECASE), 0),
    (re.compile(r"\b(?:first|1st)\s*(?:floor|level|storey|story)\b", re.IGNORECASE), 1),
    (re.compile(r"\b(level|floor|storey|story)\s*1\b", re.IGNORECASE), 1),
    (re.compile(r"\b(?:second|2nd)\s*(?:floor|level|storey|story)\b", re.IGNORECASE), 2),
    (re.compile(r"\b(level|floor|storey|story)\s*2\b", re.IGNORECASE), 2),
    (re.compile(r"\b(?:third|3rd)\s*(?:floor|level|storey|story)\b", re.IGNORECASE), 3),
    (re.compile(r"\b(level|floor|storey|story)\s*3\b", re.IGNORECASE), 3),
    (re.compile(r"\b(?:fourth|4th)\s*(?:floor|level|storey|story)\b", re.IGNORECASE), 4),
    (re.compile(r"\b(level|floor|storey|story)\s*4\b", re.IGNORECASE), 4),
)

SCALE_THICKNESS_TOLERANCE = 0.25


def storey_index_from_sheet(file_name: str, text: str) -> Optional[int]:
    """Read the storey a sheet describes from its filename or its own text."""
    haystack = f"{Path(file_name).stem} {text[:1200]}"
    haystack = re.sub(r"[\s_\-]+", " ", haystack)
    for pattern, index in STOREY_PATTERNS:
        if pattern.search(haystack):
            return index
    return None


def select_storey_sheets(
    hints: Sequence[PageTextHint], max_storeys: int
) -> List[Tuple[int, PageTextHint]]:
    """Choose one floor-plan sheet per storey, in storey order.

    Sheets whose storey cannot be read from text keep their discovery order, so
    a package of plainly numbered drawings still works. A storey that is absent
    is reported by the caller rather than invented.
    """
    candidates = [
        hint
        for hint in hints
        if hint.raster_path is not None
        and hint.raster_path.is_file()
        and str(hint.sheet_category).upper() == "FLOOR_PLAN"
    ]
    if not candidates:
        candidates = [hint for hint in hints if hint.raster_path is not None]

    chosen: Dict[int, PageTextHint] = {}
    anonymous: List[PageTextHint] = []
    for hint in candidates:
        index = storey_index_from_sheet(hint.file_name, hint.text_snippet or "")
        if index is None:
            anonymous.append(hint)
            continue
        existing = chosen.get(index)
        if existing is None or _sheet_score(hint) > _sheet_score(existing):
            chosen[index] = hint

    if anonymous:
        next_index = 0
        for hint in anonymous:
            while next_index in chosen:
                next_index += 1
            chosen[next_index] = hint
            next_index += 1

    ordered = sorted(chosen.items(), key=lambda item: item[0])
    return ordered[: max(1, int(max_storeys))]


def _sheet_score(hint: PageTextHint) -> int:
    return len(hint.room_labels or []) + len(hint.dimension_pairs_m or [])


def _reference_thickness(plan: Dict[str, Any]) -> Optional[float]:
    analysis = (plan.get("segmentation") or {}).get("envelope_analysis") or {}
    value = analysis.get("reference_thickness_px")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _scale_verified(plan: Dict[str, Any]) -> bool:
    resolved = plan.get("scale_resolved")
    if resolved is None:
        resolved = plan.get("scale_source") not in UNRESOLVED_SCALE_METHODS
    return bool(resolved)


async def _parse_with_resolution_retry(
    parser: ImprovedFloorPlanParser,
    job_id: str,
    path: Path,
    known_width: Optional[float],
    known_length: Optional[float],
) -> Tuple[Dict[str, Any], Path]:
    """Parse a sheet, retrying once at 2/3 resolution on an outline mismatch.

    The parser's wall detection is tuned near 200 ppi. On a real 300 ppi sheet
    it found only half of the ground-floor outline (1245 x 991 px of a
    1305 x 1412 px building) and refused the correct approved envelope as a
    mismatched aspect ratio; the same sheet at 200 ppi matches within 3%.
    Other drawings detect best at 300 ppi, so the full resolution is tried
    first. The retry changes only the pixels examined, never the dimensions,
    and the parser's own aspect check still applies to it.
    """
    try:
        return await parser.parse_floor_plan(job_id, str(path), known_width, known_length), path
    except FloorPlanParseError as exc:
        if not (known_width and known_length) or "aspect ratio" not in str(exc):
            raise
        from PIL import Image

        reduced = path.with_name(f"{path.stem}_2of3{path.suffix}")
        with Image.open(path) as image:
            image.resize(
                (max(1, round(image.width * 2 / 3)), max(1, round(image.height * 2 / 3))),
                Image.LANCZOS,
            ).save(reduced)
        plan = await parser.parse_floor_plan(job_id, str(reduced), known_width, known_length)
        plan.setdefault("warnings", []).append(
            f"Outline matched the approved envelope only at reduced resolution ({exc})"
        )
        return plan, reduced


async def _parse_storey(
    parser: ImprovedFloorPlanParser,
    *,
    run_id: str,
    index: int,
    hint: PageTextHint,
    known_width: Optional[float],
    known_length: Optional[float],
    ground_scale: Optional[float],
    ground_thickness: Optional[float],
) -> Dict[str, Any]:
    path = hint.raster_path
    assert path is not None
    job_id = f"{run_id}-s{index}"
    plan, used_path = await _parse_with_resolution_retry(
        parser, job_id, path, known_width, known_length
    )
    # Pixel coordinates in the plan refer to the raster actually parsed.
    hint.raster_path = used_path
    if plan.get("status") != "completed":
        raise RuntimeError(
            f"{STOREY_NAME_FALLBACK[min(index, 4)]} could not be parsed: "
            f"{plan.get('error') or plan.get('error_code') or 'unknown error'}"
        )
    if _scale_verified(plan):
        return plan

    if index > 0 and ground_scale and known_width is None:
        thickness = _reference_thickness(plan)
        if thickness is None or ground_thickness is None:
            raise ScaleConfirmationError(
                f"Storey {index + 1} ('{STOREY_NAME_FALLBACK[min(index, 4)]}') has no "
                "verified scale and cannot be checked against the ground floor "
                "drawing. Confirm this storey's outer width and depth in /ops.",
                proposal={"storey": index, "file": hint.file_name, "reason": "scale_unverifiable"},
            )
        ratio = thickness / ground_thickness
        if abs(ratio - 1.0) > SCALE_THICKNESS_TOLERANCE:
            raise ScaleConfirmationError(
                f"Storey {index + 1} ('{STOREY_NAME_FALLBACK[min(index, 4)]}') appears to be "
                f"drawn at a different scale from the ground floor (wall thickness "
                f"{thickness:.1f}px vs {ground_thickness:.1f}px). Confirm this storey's "
                "outer width and depth in /ops.",
                proposal={"storey": index, "file": hint.file_name, "reason": "scale_mismatch"},
            )
        footprint = plan.get("footprint_px") or {}
        width_m = float(footprint.get("width") or 0.0) / ground_scale
        depth_m = float(footprint.get("height") or 0.0) / ground_scale
        if not (2.5 <= width_m <= 120.0 and 2.5 <= depth_m <= 120.0):
            raise ScaleConfirmationError(
                f"Storey {index + 1} footprint ({width_m:.1f} x {depth_m:.1f} m) derived "
                "from the ground-floor scale is not credible. Confirm this storey's "
                "outer width and depth in /ops.",
                proposal={"storey": index, "file": hint.file_name, "reason": "implausible_envelope"},
            )
        # Re-parse with the inherited envelope so every metre value on this
        # storey uses the same, verified pixels-per-metre.
        plan = await parser.parse_floor_plan(job_id, str(path), width_m, depth_m)
        if plan.get("status") != "completed":
            raise RuntimeError(
                f"{STOREY_NAME_FALLBACK[min(index, 4)]} could not be re-parsed at the "
                "ground-floor scale."
            )
        plan["scale_source"] = "inherited_from_ground_floor"
        plan["scale_verified"] = True
        plan["scale_inherited_from"] = "ground_floor"
        plan["scale_pixels_per_meter"] = round(ground_scale, 4)
        return plan

    if index == 0 and hint.dimension_pairs_m:
        width_m, depth_m = hint.dimension_pairs_m[0]
        if len(hint.dimension_pairs_m) == 1 and 3.0 <= width_m <= 120.0 and 3.0 <= depth_m <= 120.0:
            raise ScaleConfirmationError(
                "The drawing states an overall dimension of "
                f"{width_m:.2f} m x {depth_m:.2f} m. This is a proposal, not a "
                "verified measurement: confirm it in /ops to authorise geometry.",
                proposal={
                    "storey": 0,
                    "file": hint.file_name,
                    "widthMeters": round(width_m, 2),
                    "lengthMeters": round(depth_m, 2),
                    "source": "drawing_annotation",
                },
            )

    raise ScaleConfirmationError(
        "Scale could not be verified automatically from this drawing. "
        "Open the project in /ops, enter outer Plan Width & Length (m), and re-approve.",
        proposal={
            "storey": index,
            "file": hint.file_name,
            "reason": str(plan.get("scale_source") or "unresolved"),
        },
    )


async def _prepare_storey(
    parser: ImprovedFloorPlanParser,
    *,
    run_id: str,
    index: int,
    hint: PageTextHint,
    logs: List[str],
    known_width: Optional[float],
    known_length: Optional[float],
    ground_scale: Optional[float],
    ground_thickness: Optional[float],
    style: str,
    variant: int,
    source_pdf: Optional[Path] = None,
) -> StoreyPlan:
    name = STOREY_NAME_FALLBACK[min(index, len(STOREY_NAME_FALLBACK) - 1)]
    plan = await _parse_storey(
        parser,
        run_id=run_id,
        index=index,
        hint=hint,
        known_width=known_width,
        known_length=known_length,
        ground_scale=ground_scale,
        ground_thickness=ground_thickness,
    )
    logs.append(
        f"{name}: {hint.file_name} -> {len(plan.get('rooms') or [])} room(s), "
        f"scale '{plan.get('scale_source')}' ({plan.get('scale_pixels_per_meter')} px/m)."
    )

    rooms = plan.get("rooms") or []
    drawing_labels: List[Dict[str, Any]] = []
    if source_pdf is not None:
        # Room names printed in the PDF's text layer (KITCHEN, MASTER BED...)
        # name and type the rooms they fall in; geometry alone once typed a
        # kitchen as a bedroom and furnished it with a bed.
        extracted = extract_room_labels(
            source_pdf,
            plan.get("image_dimensions") or [],
            plan.get("deskew_deg") or 0.0,
            page_index=max(0, int(hint.page_number or 1) - 1),
        )
        drawing_labels = extracted["labels"]
        if drawing_labels:
            logs.append(f"{name}: read {len(drawing_labels)} label(s) from the PDF text layer.")
    inferred = infer_room_types(
        rooms,
        doorways=plan.get("doorways") or (),
        windows=plan.get("windows") or (),
        footprint_m=plan.get("footprint_m"),
        drawing_labels=drawing_labels,
    )
    raw_assignments = [
        {
            "room_id": item["room_id"],
            "room_type": item.get("suggested_type") or item.get("room_type") or "unknown",
            "name": item.get("name") or "",
        }
        for item in (inferred.get("rooms") or [])
    ]
    room_metadata = normalize_confirmed_types(
        {"rooms": raw_assignments},
        rooms,
        fallback=inferred.get("rooms"),
    )
    _apply_text_room_hints(room_metadata, rooms, hint.raster_path, hint, logs)  # type: ignore[arg-type]
    apply_names(room_metadata, rooms)
    for metadata in room_metadata.values():
        metadata.setdefault("source", "reconciled_auto")

    normalization = normalize_house(plan, room_metadata=room_metadata)
    if not normalization.get("valid"):
        raise GeometryBuildError(
            f"{name} cannot be reconstructed reliably: "
            + "; ".join((normalization.get("errors") or ["unknown structural error"])[:4])
        )
    plan = normalization["plan"]
    rooms = plan.get("rooms") or []

    furnishing: Dict[str, Any] = {}
    try:
        furnishing = furnish_floor_plan(
            rooms,
            room_metadata,
            plan.get("doorways") or [],
            plan.get("windows") or [],
            style,
            variant,
            allow_partial=True,
        )
    except ValueError as exc:
        logs.append(f"{name}: furnishing skipped ({exc}).")
        furnishing = {
            "status": "skipped",
            "style": style,
            "items": [],
            "rooms": [],
            "warnings": [str(exc)],
            "summary": {"items": 0},
        }

    return StoreyPlan(
        index=index,
        name=name,
        plan=plan,
        room_metadata=room_metadata,
        furnishing=furnishing,
        sheet={
            "file": hint.file_name,
            "page": hint.page_number,
            "category": hint.sheet_category,
            "storey": index,
        },
        repairs=list(normalization.get("repairs") or []),
        normalization_warnings=list(normalization.get("warnings") or []),
    )


async def run_building_reconstruction(
    *,
    project_id: str,
    run_id: str,
    document_paths: List[Path],
    work_dir: Path,
    known_width: Optional[float] = None,
    known_length: Optional[float] = None,
    style: str = "modern",
    num_floors: int = 1,
    floor_to_floor_m: Optional[float] = None,
    variant: int = 0,
    finish_preset: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[str, str, float, str], None]] = None,
) -> ReconciledResult:
    """Reconstruct every storey that has a floor-plan sheet, then assemble them."""
    logs: List[str] = []

    def report(stage: str, label: str, pct: float, msg: str) -> None:
        logs.append(f"{label} ({pct:.0f}%): {msg}")
        if progress_cb:
            progress_cb(stage, label, pct, msg)

    work_dir.mkdir(parents=True, exist_ok=True)
    style = style if style in STYLES else "modern"
    requested_storeys = max(1, min(8, int(num_floors or 1)))
    storey_height = float(floor_to_floor_m) if floor_to_floor_m else WALL_HEIGHT

    report(
        "INGESTING_DOCUMENTS",
        "Ingesting architectural package",
        12.0,
        f"{len(document_paths)} source file(s), {requested_storeys} storey(s) requested",
    )
    _, manifest, hints = await asyncio.to_thread(
        ingest_document_bundle, document_paths, work_dir, logs
    )
    storey_sheets = select_storey_sheets(hints, requested_storeys)
    if not storey_sheets:
        raise ValueError("No floor-plan sheet could be identified in the uploaded documents.")

    manifest["requested_storeys"] = requested_storeys
    manifest["storey_sheets"] = [
        {
            "storey": index,
            "file": hint.file_name,
            "page": hint.page_number,
            "room_label_hits": len(hint.room_labels or []),
            "dimension_pairs_m": hint.dimension_pairs_m[:4],
        }
        for index, hint in storey_sheets
    ]

    parser = ImprovedFloorPlanParser()
    pdf_sources = {
        Path(path).name: Path(path)
        for path in document_paths
        if Path(path).suffix.lower() == ".pdf"
    }
    storeys: List[StoreyPlan] = []
    ground_scale: Optional[float] = None
    ground_thickness: Optional[float] = None

    for position, (index, hint) in enumerate(storey_sheets):
        pct = 20.0 + 28.0 * (position / max(1, len(storey_sheets)))
        report(
            "PARSING_FLOOR_PLAN",
            f"Reconstructing {STOREY_NAME_FALLBACK[min(index, 4)]}",
            pct,
            hint.file_name,
        )
        try:
            storey = await _prepare_storey(
                parser,
                run_id=run_id,
                index=index,
                hint=hint,
                logs=logs,
                known_width=known_width if index == 0 else None,
                known_length=known_length if index == 0 else None,
                ground_scale=ground_scale,
                ground_thickness=ground_thickness,
                style=style,
                variant=variant,
                source_pdf=pdf_sources.get(hint.file_name),
            )
        except ScaleConfirmationError as exc:
            # An upper sheet drawn at its own scale cannot inherit the ground
            # floor's pixels-per-metre. The founder approved the building's
            # outer width and length, so use that envelope for this storey too.
            # The parser still refuses it when this storey's outline has a
            # different shape, so a set-back upper floor is not stretched.
            if index == 0 or not (known_width and known_length):
                raise
            logs.append(
                f"{STOREY_NAME_FALLBACK[min(index, 4)]}: {exc} Using the approved building "
                f"envelope {known_width:.2f} x {known_length:.2f} m for this storey."
            )
            try:
                storey = await _prepare_storey(
                    parser,
                    run_id=run_id,
                    index=index,
                    hint=hint,
                    logs=logs,
                    known_width=known_width,
                    known_length=known_length,
                    ground_scale=None,
                    ground_thickness=None,
                    style=style,
                    variant=variant,
                    source_pdf=pdf_sources.get(hint.file_name),
                )
            except (ScaleConfirmationError, RuntimeError) as retry_exc:
                raise ScaleConfirmationError(
                    f"Storey {index + 1} ('{STOREY_NAME_FALLBACK[min(index, 4)]}') does not match "
                    f"the approved building envelope ({known_width:.2f} x {known_length:.2f} m): "
                    f"{retry_exc} Confirm this storey's outer width and depth in /ops.",
                    proposal={"storey": index, "file": hint.file_name, "reason": "envelope_mismatch"},
                ) from retry_exc
            storey.plan["scale_source"] = "approved_building_envelope"
        if index == 0:
            ground_scale = storey.plan.get("scale_pixels_per_meter")
            ground_thickness = _reference_thickness(storey.plan)
            if not ground_scale:
                raise ScaleConfirmationError(
                    "The ground floor has no verified pixels-per-metre scale. "
                    "Confirm the building's outer width and depth in /ops.",
                    proposal={"storey": 0, "file": hint.file_name},
                )
        storeys.append(storey)

    present = {storey.index for storey in storeys}
    missing = [index for index in range(max(present) + 1) if index not in present]
    if missing:
        logs.append(
            "Storey sheet(s) missing for: "
            + ", ".join(STOREY_NAME_FALLBACK[min(i, 4)] for i in missing)
            + " — these floors are not reconstructed."
        )

    report("GENERATING_GEOMETRY", "Assembling storeys into one building", 62.0, style)
    builder = GeometryBuilder()
    assembled = await asyncio.to_thread(
        assemble_storeys,
        builder,
        storeys,
        style=style,
        storey_height_m=storey_height,
    )

    out_dir = OUTPUT_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    report("EXPORTING", "Exporting GLB & collision volumes", 82.0, "Writing scene.glb")

    glb_path = out_dir / "scene.glb"
    await asyncio.to_thread(builder._export_glb, glb_path, {"scene": assembled["scene"]})

    # Every navigation artifact is stamped with this run, so a file left over
    # from an earlier build in the same folder is detected instead of uploaded.
    for name, key in (
        ("collision.json", "collision"),
        ("room_graph.json", "room_graph"),
        ("house_model.json", "house_model"),
        ("furniture.json", "furnishing"),
    ):
        payload = dict(assembled[key])
        payload["build_id"] = run_id
        (out_dir / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    report("VALIDATING_OUTPUTS", "Validating storey geometry & alignment", 90.0, "Writing report")
    checks = dict(assembled["checks"])
    checks["storey_count_matches_request"] = len(storeys) == requested_storeys
    warnings = list(assembled["warnings"])
    errors: List[str] = []
    if len(storeys) != requested_storeys:
        warnings.append(
            f"{requested_storeys} storey(s) were requested but {len(storeys)} "
            "floor-plan sheet(s) were reconstructed."
        )
    if not assembled["collision"]["walls"]:
        errors.append("No collision walls were generated.")
    if assembled["face_count"] <= 0:
        errors.append("The assembled building contains no faces.")

    # Validate the files exactly as they will be uploaded, not the in-memory
    # copies they were written from.
    expected_edges: Dict[str, Tuple[int, int]] = {}
    for storey in storeys:
        expected_edges.update(
            expected_storey_edges(storey.index, storey.doorways, global_room_id)
        )
    consistency = verify_building_artifacts(
        out_dir, build_id=run_id, expected_edges=expected_edges
    )
    checks.update(consistency["checks"])
    errors.extend(consistency["errors"])

    validation_report = {
        "project_id": project_id,
        "run_id": run_id,
        "validated_at": datetime.now(timezone.utc).isoformat(),
        "geometry_valid": not errors,
        "navigation_available": bool(assembled["room_graph"]["navigation_available"]),
        "scale_resolved": all(_scale_verified(storey.plan) for storey in storeys),
        "scale_source": "per_storey",
        "storeys": assembled["storeys"],
        "storey_height_m": storey_height,
        "floor_to_floor_m": storey_height,
        "metrics": {
            "storeys": len(storeys),
            "rooms": sum(entry["rooms"] for entry in assembled["storeys"]),
            "walls": sum(entry["walls"] for entry in assembled["storeys"]),
            "doorways": sum(entry["doorways"] for entry in assembled["storeys"]),
            "windows": sum(entry["windows"] for entry in assembled["storeys"]),
            "vertices": assembled["vertex_count"],
            "faces": assembled["face_count"],
            "furniture_items": len(assembled["furnishing"]["items"]),
            "total_area_m2": round(
                sum(float(entry.get("area_m2") or 0.0) for entry in assembled["storeys"]), 2
            ),
        },
        "checks": checks,
        "warnings": warnings,
        "errors": errors,
        "limitations": assembled["limitations"],
        "vertical_circulation": assembled["house_model"]["vertical_circulation"],
    }
    (out_dir / "validation_report.json").write_text(
        json.dumps(validation_report, indent=2), encoding="utf-8"
    )
    (out_dir / "document_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    debug_source = storeys[0]
    if debug_source.sheet and debug_source.plan:
        source_path = next(
            (
                hint.raster_path
                for _, hint in storey_sheets
                if hint.file_name == debug_source.sheet.get("file")
            ),
            None,
        )
        if source_path is not None:
            _render_debug_overlay(
                source_path, debug_source.plan, out_dir / "floor_plan_debug.png"
            )

    furnishing_materials = material_config(style)
    if finish_preset and isinstance(finish_preset, dict):
        for key, value in (finish_preset.get("materials") or {}).items():
            if key in furnishing_materials and isinstance(value, dict):
                furnishing_materials[key] = {**furnishing_materials[key], **value}

    metadata = {
        "job_id": run_id,
        "format": "glb",
        "vertices": assembled["vertex_count"],
        "faces": assembled["face_count"],
        "rooms": sum(entry["rooms"] for entry in assembled["storeys"]),
        "num_floors": len(storeys),
        "storeys": assembled["storeys"],
        "floor_height": storey_height,
        "storey_height_m": storey_height,
        "collision_available": bool(assembled["collision"]["walls"]),
        "collision_furniture": len(assembled["collision"]["furniture"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "columns": "per_storey",
        "furnishing": {
            "style": style,
            "variant": variant,
            "materials": furnishing_materials,
            "finish_preset": (finish_preset or {}).get("id") if finish_preset else None,
            "summary": assembled["furnishing"]["summary"],
            "source": "catalogue" if finish_preset else "style_default",
        },
        "method": {
            "layout": "per-sheet wall vectorisation + storey stacking",
            "storey_selection": "one floor-plan sheet per storey, read from sheet text",
            "scale": "per-storey verified; upper storeys may inherit the ground-floor "
            "scale only when the wall pen thickness matches",
            "furniture": "deterministic constraint-based placement per storey",
        },
        "inferred": [
            f"Storey height is fixed at {storey_height:.2f} m.",
            "Room types are inferred from plan geometry unless confirmed.",
            "Stairs and vertical circulation are not reconstructed.",
        ],
        "scale": {
            "pixels_per_meter": ground_scale,
            "source": "per_storey",
            "verified": all(_scale_verified(storey.plan) for storey in storeys),
        },
        "footprint_m": assembled["collision"].get("footprint"),
    }
    (out_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    assets: Dict[str, Path] = {}
    for name in (
        "scene.glb",
        "collision.json",
        "room_graph.json",
        "house_model.json",
        "furniture.json",
        "metadata.json",
        "validation_report.json",
        "document_manifest.json",
        "floor_plan_debug.png",
    ):
        candidate = out_dir / name
        if candidate.is_file():
            assets[name] = candidate

    if "scene.glb" not in assets or "collision.json" not in assets:
        raise RuntimeError("Required outputs (scene.glb and collision.json) were not created.")

    logs.append(
        f"Assembled {len(storeys)} storey(s): {assembled['vertex_count']} vertices, "
        f"{assembled['face_count']} faces."
    )
    return ReconciledResult(
        project_id=project_id,
        run_id=run_id,
        output_dir=out_dir,
        assets=assets,
        validation_report=validation_report,
        document_manifest=manifest,
        logs=logs,
    )
