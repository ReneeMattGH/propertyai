"""Compare production boundary-sealing sources for plans 05 and 08."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

DIAGNOSTICS_DIR = Path(__file__).resolve().parent
RECONSTRUCTION_DIR = DIAGNOSTICS_DIR.parents[1]
sys.path.insert(0, str(RECONSTRUCTION_DIR))

from multi_model.fusion.information_fusion import (
    InformationFusionEngine,
    _bbox_center,
    _clear_ocr_text_pixels,
    _close_wall_mask,
    _match_room_label,
    _room_component_score,
    _semantically_seal_wall_gaps,
)
from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.services.scale_calibration import (
    extract_floor_plan_regions,
    extract_line_preserving_wall_crop,
)


CASES = {
    "plan_01": ("plan_01_creston_villa_12x9.png", 0),
    "plan_05_floor_02": ("plan_05_house_layout.png", 1),
    "plan_08": ("plan_08_modern_villa_luxury.png", 0),
}


def semantic_labels(raw_texts: list[Any], ppm: float) -> tuple[list[tuple[str, float, float, float]], list[Any]]:
    annotations = []
    for item in raw_texts:
        text = str(getattr(item, "text", "")).strip()
        bbox = getattr(item, "bbox", None)
        confidence = float(getattr(item, "confidence", 0.0))
        if text and bbox and len(bbox) == 4 and confidence >= 0.5:
            center_x, center_y = _bbox_center(bbox)
            annotations.append((text, bbox, confidence, center_x, center_y))
    annotations.sort(key=lambda item: (-len(re.sub(r"\s+", "", item[0])), -item[2]))

    labels = []
    boxes = []
    for text, bbox, confidence, center_x, center_y in annotations:
        matched = _match_room_label(text)
        if matched is None:
            continue
        if any(
            matched[0].casefold() == existing[0].casefold()
            and math.hypot(center_x - existing[2], center_y - existing[3]) <= 0.20 * ppm
            for existing in labels
        ):
            continue
        labels.append((matched[0], confidence, center_x, center_y))
        boxes.append(bbox)
    return labels, boxes


def component_summary(mask: np.ndarray, ppm: float, offset: tuple[int, int, int, int], labels: list[Any]) -> dict[str, Any]:
    negative = cv2.bitwise_not(mask)
    count, components, stats, _ = cv2.connectedComponentsWithStats(negative, connectivity=8)
    height, width = mask.shape
    border = np.zeros((height, width), dtype=bool)
    border[:3, :] = True
    border[-3:, :] = True
    border[:, :3] = True
    border[:, -3:] = True
    border_labels = set(np.unique(components[border]).tolist())
    records = []
    for label in range(1, count):
        if label in border_labels:
            continue
        x, y, component_width, component_height, area = (int(value) for value in stats[label])
        if area < max(150, 0.20 * ppm * ppm):
            continue
        component_mask = (components == label).astype(np.uint8) * 255
        contours, _ = cv2.findContours(component_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contour = max(contours, key=cv2.contourArea)
        contained = []
        for text, _, center_x, center_y in labels:
            if cv2.pointPolygonTest(contour, (round(center_x - offset[0]), round(center_y - offset[1])), False) >= 0:
                contained.append(text)
        records.append({
            "bbox_px": [x, y, component_width, component_height],
            "area_px": area,
            "area_m2": round(area / (ppm * ppm), 4),
            "labels": contained,
        })
    records.sort(key=lambda item: -item["area_px"])
    return {
        "score": list(_room_component_score(mask, ppm, offset, labels)),
        "components": records,
    }


def fill_door_polygons(mask: np.ndarray, polygons: list[Any], offset: tuple[int, int, int, int]) -> np.ndarray:
    filled = mask.copy()
    offset_x, offset_y, _, _ = offset
    for polygon in polygons:
        if polygon.class_name != "door" or len(polygon.polygon) < 3:
            continue
        points = np.array(
            [[round(x - offset_x), round(y - offset_y)] for x, y in polygon.polygon],
            dtype=np.int32,
        )
        cv2.fillPoly(filled, [points], 255)
    return filled


def probe(case_id: str, filename: str, floor_index: int, pipeline: CrestonReconstructionPipeline) -> dict[str, Any]:
    image_path = RECONSTRUCTION_DIR / "benchmark" / "plans" / filename
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    crop, crop_px = extract_floor_plan_regions(image)[floor_index]
    output_dir = DIAGNOSTICS_DIR / case_id
    output_dir.mkdir(parents=True, exist_ok=True)

    proposal = pipeline.orchestrator.execute_service(
        "architectural_understanding", crop, {"doc_type_hint": "floor_plan"}
    )
    segmentation = pipeline.orchestrator.execute_service(
        "drawing_segmentation", crop, source_doc=str(image_path)
    )
    dimensions = pipeline.orchestrator.execute_service(
        "ocr_extraction", crop, scale_pixels_per_metre=85.0, source_doc=str(image_path)
    )
    raw_texts = list(pipeline.ocr_service.last_raw_texts)
    calibration = pipeline.orchestrator.execute_service(
        "scale_calibration", crop, client_confirmed_dimensions=None,
        ocr_dimensions=dimensions, provided_scale_ppm=85.0,
        segmentation_polygons=segmentation.polygons, source_doc=str(image_path),
        visualization_path=output_dir / "calibrated_footprint.png",
    )
    ppm = calibration.calibrated_ppm
    openings = pipeline.orchestrator.execute_service(
        "opening_detection", crop, scale_pixels_per_metre=ppm,
        source_doc=str(image_path), visualization_path=output_dir / "detected_openings.png",
    )

    mask, offset = extract_line_preserving_wall_crop(crop)
    labels, text_boxes = semantic_labels(raw_texts, ppm)
    text_free = mask.copy()
    _clear_ocr_text_pixels(text_free, text_boxes, offset)
    base = _close_wall_mask(text_free)
    segmented = _close_wall_mask(fill_door_polygons(text_free, segmentation.polygons, offset))
    semantic, accepted_gaps = _semantically_seal_wall_gaps(
        text_free, crop, ppm, offset, labels, text_boxes
    )
    semantic_after_segmented, accepted_after = _semantically_seal_wall_gaps(
        segmented, crop, ppm, offset, labels, text_boxes
    )

    variants = {
        "base": base,
        "segmented_doors": segmented,
        "semantic_only": semantic,
        "semantic_after_segmented": semantic_after_segmented,
    }
    reports = {
        name: component_summary(variant, ppm, offset, labels)
        for name, variant in variants.items()
    }
    for name, variant in variants.items():
        cv2.imwrite(str(output_dir / f"{name}_walls.png"), variant)
        cv2.imwrite(str(output_dir / f"{name}_negative.png"), cv2.bitwise_not(variant))

    per_polygon = []
    door_polygons = [polygon for polygon in segmentation.polygons if polygon.class_name == "door"]
    for index, polygon in enumerate(door_polygons, start=1):
        trial = _close_wall_mask(fill_door_polygons(text_free, [polygon], offset))
        per_polygon.append({
            "index": index,
            "polygon": polygon.polygon,
            "confidence": polygon.confidence,
            "area_pixels": polygon.area_pixels,
            "score": list(_room_component_score(trial, ppm, offset, labels)),
            "components": component_summary(trial, ppm, offset, labels)["components"],
        })

    engine = InformationFusionEngine(project_id=case_id, project_name=case_id)
    room_variants = {}
    for name, polygons in (("production", segmentation.polygons), ("without_segmentation", [])):
        rooms = engine._extract_authentic_rooms_from_drawing(
            crop, ppm, dimensions=dimensions, proposal=proposal,
            source_doc=str(image_path), calibrated_footprint=calibration,
            polygons=polygons, detected_openings=openings, ocr_annotations=raw_texts,
            source_crop_px=crop_px,
        )
        room_variants[name] = [
            {
                "name": room.name,
                "labels": room.space_labels,
                "polygon_px": [
                    [
                        round(x * ppm + calibration.footprint_bbox_px["x"], 6),
                        round(y * ppm + calibration.footprint_bbox_px["y"], 6),
                    ]
                    for x, y in room.polygon
                ],
                "area_m2": room.area_m2,
                "gap_sealing": room.uncertainty.get("gap_sealing"),
            }
            for room in rooms
        ]

    result = {
        "case_id": case_id,
        "source": str(image_path),
        "crop_px": list(crop_px),
        "ppm": ppm,
        "raw_texts": [
            {"text": item.text, "confidence": item.confidence, "bbox": item.bbox}
            for item in raw_texts
        ],
        "semantic_labels": [
            {"text": text, "confidence": confidence, "center": [center_x, center_y]}
            for text, confidence, center_x, center_y in labels
        ],
        "segmentation_counts": {
            name: sum(polygon.class_name == name for polygon in segmentation.polygons)
            for name in sorted({polygon.class_name for polygon in segmentation.polygons})
        },
        "door_polygons": per_polygon,
        "openings": [opening.to_dict() for opening in openings],
        "variants": reports,
        "accepted_semantic_gaps": [
            {
                "orientation": gap.orientation,
                "start": list(gap.endpoints()[0]),
                "end": list(gap.endpoints()[1]),
                "leaf_evidence": gap.evidence,
            }
            for gap in accepted_gaps
        ],
        "accepted_after_segmented_gaps": [
            {
                "orientation": gap.orientation,
                "start": list(gap.endpoints()[0]),
                "end": list(gap.endpoints()[1]),
                "leaf_evidence": gap.evidence,
            }
            for gap in accepted_after
        ],
        "room_variants": room_variants,
    }
    (output_dir / "boundary_source_probe.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main() -> None:
    pipeline = CrestonReconstructionPipeline()
    results = {}
    for case_id, (filename, floor_index) in CASES.items():
        print(f"Probing {case_id}", flush=True)
        record = probe(case_id, filename, floor_index, pipeline)
        results[case_id] = record
        print(json.dumps({
            "case_id": case_id,
            "ppm": record["ppm"],
            "semantic_labels": record["semantic_labels"],
            "segmentation_counts": record["segmentation_counts"],
            "variant_scores": {
                name: report["score"] for name, report in record["variants"].items()
            },
            "variant_components": {
                name: len(report["components"]) for name, report in record["variants"].items()
            },
            "room_variants": {
                name: [{"name": room["name"], "labels": room["labels"]} for room in rooms]
                for name, rooms in record["room_variants"].items()
            },
        }, indent=2), flush=True)
    (DIAGNOSTICS_DIR / "room_boundary_source_probe.json").write_text(
        json.dumps(results, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
