"""Capture fresh Level 3.10 stage evidence for benchmark plans 02 and 03."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

DIAGNOSTICS_DIR = Path(__file__).resolve().parent
RECONSTRUCTION_DIR = DIAGNOSTICS_DIR.parents[1]
PLANS_DIR = RECONSTRUCTION_DIR / "benchmark" / "plans"
sys.path.insert(0, str(RECONSTRUCTION_DIR))

from multi_model.fusion import DocumentClassifier, InformationFusionEngine
from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.representation import CBRSerializer
from multi_model.services.scale_calibration import extract_line_preserving_wall_crop


PLANS = {
    "plan_02": "plan_02_real_user_door_gaps.png",
    "plan_03": "plan_03_residential_suite.png",
}


def vector_dict(vector: Any) -> dict[str, float]:
    return {"x": float(vector.x), "y": float(vector.y)}


def opening_dict(opening: Any) -> dict[str, Any]:
    return {
        "id": opening.id,
        "kind": opening.kind,
        "position_m": vector_dict(opening.position_m),
        "span_m": [vector_dict(opening.span_m[0]), vector_dict(opening.span_m[1])],
        "width_m": opening.width_m,
        "orientation": opening.orientation,
        "confidence": opening.confidence,
        "evidence_source": opening.evidence_source,
        "is_uncertain": opening.is_uncertain,
    }


def polygon_summary(polygons: list[Any]) -> dict[str, Any]:
    by_class: dict[str, list[dict[str, Any]]] = {}
    for polygon in polygons:
        by_class.setdefault(polygon.class_name, []).append({
            "vertices": len(polygon.polygon),
            "area_pixels": polygon.area_pixels,
            "confidence": polygon.confidence,
            "polygon": polygon.polygon,
        })
    return {"total": len(polygons), "by_class": by_class}


def seal_and_close(mask: np.ndarray, openings: list[Any], ppm: float,
                   offset: tuple[int, int]) -> np.ndarray:
    sealed = mask.copy()
    for opening in openings:
        if opening.kind not in ("door", "cased_opening") or opening.is_uncertain:
            continue
        start = (round(opening.span_m[0].x * ppm - offset[0]), round(opening.span_m[0].y * ppm - offset[1]))
        end = (round(opening.span_m[1].x * ppm - offset[0]), round(opening.span_m[1].y * ppm - offset[1]))
        cv2.line(sealed, start, end, 255, 5)
    return cv2.morphologyEx(
        sealed,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)),
    )


def component_report(mask: np.ndarray, ppm: float) -> dict[str, Any]:
    inv_spaces = cv2.bitwise_not(mask)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(inv_spaces, connectivity=8)
    h, w = labels.shape
    border = np.zeros((h, w), dtype=bool)
    border[:3, :] = True
    border[h - 3:, :] = True
    border[:, :3] = True
    border[:, w - 3:] = True
    border_labels = set(np.unique(labels[border]).tolist())
    min_area = max(150, 1.5 * ppm * ppm)
    max_area = max(2000, 300.0 * ppm * ppm)
    components = []
    for label in range(1, count):
        x, y, width, height, area = (int(value) for value in stats[label])
        aspect = max(width, height) / max(1, min(width, height))
        components.append({
            "label": label,
            "bbox_px": [x, y, width, height],
            "area_px": area,
            "area_m2_at_prior": area / (ppm * ppm),
            "touches_border": label in border_labels,
            "passes_current_filters": (
                label not in border_labels and min_area <= area <= max_area
                and width > 8 and height > 8 and aspect < 15.0 and area / (ppm * ppm) >= 1.0
            ),
        })
    components.sort(key=lambda item: -item["area_px"])
    return {
        "component_count": count - 1,
        "border_labels": sorted(border_labels),
        "valid_component_count": sum(item["passes_current_filters"] for item in components),
        "largest_components": components[:20],
    }


def mask_variants(mask: np.ndarray, openings: list[Any], ppm: float,
                  offset: tuple[int, int]) -> dict[str, Any]:
    variants: dict[str, Any] = {}
    for padding in (0, 8, 16):
        padded = cv2.copyMakeBorder(mask, padding, padding, padding, padding, cv2.BORDER_CONSTANT, value=0)
        closed = seal_and_close(
            padded,
            openings,
            ppm,
            (offset[0] - padding, offset[1] - padding),
        )
        variants[f"pad_{padding}_local_close"] = component_report(closed, ppm)
        if padding == 8:
            cv2.imwrite(str(DIAGNOSTICS_DIR / "probe_local_close.png"), closed)
    return variants


def diagnose(plan_id: str, filename: str, pipeline: CrestonReconstructionPipeline) -> dict[str, Any]:
    output_dir = DIAGNOSTICS_DIR / plan_id
    output_dir.mkdir(parents=True, exist_ok=True)
    image_path = PLANS_DIR / filename
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"Could not read {image_path}")

    classified = DocumentClassifier.classify_file(image_path)
    proposal = pipeline.orchestrator.execute_service("architectural_understanding", image, {"doc_type_hint": "floor_plan"})
    segmentation = pipeline.orchestrator.execute_service("drawing_segmentation", image, source_doc=str(image_path))
    dimensions = pipeline.orchestrator.execute_service(
        "ocr_extraction", str(image_path), scale_pixels_per_metre=85.0, source_doc=str(image_path)
    )
    raw_texts = pipeline.ocr_service._detect_text_boxes(str(image_path))
    calibration = pipeline.orchestrator.execute_service(
        "scale_calibration", image, client_confirmed_dimensions=None, ocr_dimensions=dimensions,
        provided_scale_ppm=85.0, segmentation_polygons=segmentation.polygons,
        source_doc=str(image_path), visualization_path=output_dir / "calibrated_footprint.png",
    )
    ppm = calibration.calibrated_ppm
    openings = pipeline.orchestrator.execute_service(
        "opening_detection", image, scale_pixels_per_metre=ppm, source_doc=str(image_path),
        visualization_path=output_dir / "detected_openings.png",
    )

    mask, offset = extract_line_preserving_wall_crop(image)
    if mask is None or offset is None:
        raise RuntimeError("No structural mask for diagnostic")
    closed = seal_and_close(mask, openings, ppm, offset)
    cv2.imwrite(str(output_dir / "structural_walls.png"), mask)
    cv2.imwrite(str(output_dir / "closed_walls.png"), closed)
    cv2.imwrite(str(output_dir / "negative_space.png"), cv2.bitwise_not(closed))

    fusion = InformationFusionEngine(project_id=plan_id, project_name=f"Level 3.10 diagnostic {plan_id}")
    fusion_error = None
    project = None
    geometry = None
    try:
        project = fusion.fuse(
            proposal=proposal, dimensions=dimensions, polygons=segmentation.polygons,
            scale_pixels_per_metre=ppm, source_doc=str(image_path), client_confirmed_dimensions=None,
            detected_openings=openings, image_input=image, calibrated_footprint=calibration,
            ocr_annotations=raw_texts,
        )
        CBRSerializer.to_file(project, output_dir / "project_cbr.json")
        geometry = pipeline.orchestrator.execute_service(
            "geometry_reconstruction", project, output_path=output_dir / "scene.glb"
        )
    except Exception as exc:
        fusion_error = f"{type(exc).__name__}: {exc}"

    variants = mask_variants(mask, openings, ppm, offset)
    for name, report in variants.items():
        variant_dir = output_dir / name
        variant_dir.mkdir(parents=True, exist_ok=True)
        padding = int(name.split("_")[1])
        padded = cv2.copyMakeBorder(mask, padding, padding, padding, padding, cv2.BORDER_CONSTANT, value=0)
        closed = seal_and_close(
            padded,
            openings,
            ppm,
            (offset[0] - padding, offset[1] - padding),
        )
        cv2.imwrite(str(variant_dir / "closed_walls.png"), closed)
        cv2.imwrite(str(variant_dir / "negative_space.png"), cv2.bitwise_not(closed))

    return {
        "plan_id": plan_id,
        "filename": filename,
        "classification": {"category": classified.category.value, "confidence": classified.confidence},
        "vlm": {"element_count": len(proposal.elements), "notes": proposal.notes},
        "ocr": {
            "raw_texts": [{"text": item.text, "confidence": item.confidence, "bbox": item.bbox} for item in raw_texts],
            "parsed_dimensions": [
                {"raw_text": item.raw_text, "value_metres": item.value_metres,
                 "secondary_value_metres": item.secondary_value_metres, "confidence": item.confidence}
                for item in dimensions
            ],
        },
        "segmentation": polygon_summary(segmentation.polygons),
        "calibration": calibration.to_dict(),
        "openings": [opening_dict(opening) for opening in openings],
        "structural_mask": {
            "offset_px": list(offset),
            "shape_px": list(mask.shape),
            "wall_pixels": int(np.count_nonzero(mask)),
            "current_component_report": component_report(closed, ppm),
            "variants": variants,
        },
        "fusion": {
            "error": fusion_error,
            "room_count": len(next(iter(project.buildings.values())).storeys["storey_01"].rooms) if project else 0,
            "wall_count": len(next(iter(project.buildings.values())).storeys["storey_01"].walls) if project else 0,
        },
        "geometry": None if geometry is None else {
            "mesh_stats": geometry.mesh_stats,
            "is_watertight": geometry.is_watertight,
            "output_glb_path": geometry.output_glb_path,
        },
    }


def main() -> None:
    pipeline = CrestonReconstructionPipeline()
    results = {}
    for plan_id, filename in PLANS.items():
        results[plan_id] = diagnose(plan_id, filename, pipeline)
        print(json.dumps({
            "plan_id": plan_id,
            "calibration": results[plan_id]["calibration"],
            "openings": len(results[plan_id]["openings"]),
            "current_valid_components": results[plan_id]["structural_mask"]["current_component_report"]["valid_component_count"],
            "variant_valid_components": {
                name: report["valid_component_count"]
                for name, report in results[plan_id]["structural_mask"]["variants"].items()
            },
            "fusion": results[plan_id]["fusion"],
            "geometry": results[plan_id]["geometry"],
        }, indent=2))
    (DIAGNOSTICS_DIR / "diagnosis.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
