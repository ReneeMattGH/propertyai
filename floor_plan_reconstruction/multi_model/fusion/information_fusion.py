"""Information Fusion and Multi-Source Conflict Resolution Engine.

Merges multi-source observations:
- Architectural VLM proposals (Model 01)
- Extracted OCR dimensions (Model 02)
- Segmentation polygon masks (Model 03)
- Client-supplied ground truth

Enforces strict provenance and conflict management:
- When two sources differ significantly (> 5% on dimensions), flags status as CONFLICTING.
- Inferred properties are NEVER automatically promoted to VERIFIED.
- Preserves all conflicting values for auditability and client resolution.
"""

from __future__ import annotations
import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from shapely import minimum_rotated_rectangle
from shapely.geometry import LineString, Polygon

from ..representation.models import (
    Building,
    Door,
    Project,
    Room,
    Storey,
    Vector2D,
    Wall,
    Window,
)
from ..representation.provenance import (
    ExtractionMethod,
    ProvenanceRecord,
    VerificationStatus,
)
from ..services.architectural_understanding import ArchitecturalProposal
from ..services.drawing_segmentation import SegmentedPolygon
from ..services.ocr_extraction import ExtractedDimension, RawOCRText
from ..services.scale_calibration import extract_line_preserving_wall_crop

logger = logging.getLogger("multi_model.fusion.information_fusion")


def _clean_polygon(points: List[Tuple[float, float]]) -> Tuple[List[Tuple[float, float]], Optional[str]]:
    polygon = Polygon(points)
    repair = None
    if not polygon.is_valid:
        repaired = polygon.buffer(0)
        parts = [repaired] if isinstance(repaired, Polygon) else list(repaired.geoms)
        parts = [part for part in parts if not part.is_empty and part.area > 0]
        if not parts:
            return [], "invalid polygon had no recoverable area"
        polygon = max(parts, key=lambda part: part.area)
        repair = "buffer(0); largest recoverable polygon retained"
    if polygon.is_empty or polygon.area <= 0:
        return [], "polygon had no positive area"
    cleaned = [(round(float(x), 4), round(float(y), 4)) for x, y in list(polygon.exterior.coords)[:-1]]
    return cleaned, repair


def _geometric_dimension_estimate(points: List[Tuple[float, float]], confidence: float) -> Dict[str, Any]:
    rectangle = minimum_rotated_rectangle(Polygon(points))
    coordinates = list(rectangle.exterior.coords)
    first_edge = math.hypot(coordinates[1][0] - coordinates[0][0], coordinates[1][1] - coordinates[0][1])
    second_edge = math.hypot(coordinates[2][0] - coordinates[1][0], coordinates[2][1] - coordinates[1][1])
    return {
        "width_m": round(min(first_edge, second_edge), 4),
        "length_m": round(max(first_edge, second_edge), 4),
        "basis": "minimum_rotated_rectangle",
        "confidence": round(confidence, 4),
    }


def _match_room_label(text: str) -> Optional[Tuple[str, str]]:
    clean_text = re.sub(r"[^\w\s]", "", text).strip()
    compact = clean_text.casefold().replace(" ", "")
    title_words = {"villa", "house", "layout", "plan", "floor", "storey"}
    if title_words.intersection(clean_text.casefold().split()):
        return None
    if any(
        word in compact
        for word in ("villa", "residence", "layout", "floor", "storey", "detail", "elevation")
    ):
        return None
    if compact == "athroom":
        return "Bathroom", "bathroom"
    if compact in ("bath", "bathroom"):
        return "Bathroom", "bathroom"
    if compact == "w":
        return "W", "general"
    bedroom_number = re.fullmatch(r"bedroom(\d+)", compact)
    if bedroom_number is None:
        bedroom_number = re.fullmatch(r"room(\d+)", compact)
    if bedroom_number is None:
        bedroom_number = re.fullmatch(r"(?:br+[o]+|be[o]+)(\d+)", compact)
    if bedroom_number is not None:
        return f"Bedroom {bedroom_number.group(1)}", "bedroom"
    keywords = (
        ("living", "living_room"), ("bed", "bedroom"), ("kitchen", "kitchen"),
        ("bath", "bathroom"), ("toilet", "toilet"), ("dining", "dining_room"),
        ("office", "office"), ("corridor", "corridor"), ("hall", "hallway"),
        ("entrance", "entrance"), ("entry", "entrance"), ("foyer", "entrance"),
        ("porch", "porch"), ("balcony", "balcony"), ("utility", "utility"),
        ("store", "storage"), ("lounge", "living_room"), ("wc", "toilet"),
        ("room", "general"),
    )
    for keyword, room_type in keywords:
        if keyword not in compact:
            continue
        bedroom_number = re.fullmatch(r"bedroom(\d+)", compact)
        label = f"Bedroom {bedroom_number.group(1)}" if bedroom_number else clean_text
        return label, room_type
    return None


def _bbox_center(bbox: Any) -> Tuple[float, float]:
    if isinstance(bbox[0], (tuple, list, np.ndarray)):
        return (
            sum(point[0] for point in bbox) / len(bbox),
            sum(point[1] for point in bbox) / len(bbox),
        )
    return (bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0


def _clear_ocr_text_pixels(
    mask: np.ndarray,
    boxes: List[Any],
    offset: Tuple[int, int, int, int],
) -> None:
    offset_x, offset_y, _, _ = offset
    for bbox in boxes:
        if isinstance(bbox[0], (tuple, list, np.ndarray)):
            points = [(point[0] - offset_x, point[1] - offset_y) for point in bbox]
        else:
            left, top, right, bottom = bbox
            points = [
                (left - offset_x, top - offset_y),
                (right - offset_x, top - offset_y),
                (right - offset_x, bottom - offset_y),
                (left - offset_x, bottom - offset_y),
            ]
        cv2.fillPoly(mask, [np.array(points, dtype=np.int32)], 0)


def _seal_door_polygon(
    mask: np.ndarray,
    polygon: Any,
    offset: Tuple[int, int, int, int],
) -> None:
    offset_x, offset_y, _, _ = offset
    points = np.array(
        [[round(x - offset_x), round(y - offset_y)] for x, y in polygon.polygon],
        dtype=np.int32,
    )
    left, top = points.min(axis=0)
    right, bottom = points.max(axis=0)
    margin = max(12, round(max(right - left, bottom - top) * 0.25))
    if bottom - top >= right - left:
        search_left = max(0, left - margin)
        search_right = min(mask.shape[1] - 1, right + margin)
        wall_pixels = mask[top:bottom + 1, search_left:search_right + 1].sum(axis=0)
        wall_x = search_left + int(np.argmax(wall_pixels)) if wall_pixels.any() else round((left + right) / 2)
        cv2.line(mask, (wall_x, top), (wall_x, bottom), 255, 5)
    else:
        search_top = max(0, top - margin)
        search_bottom = min(mask.shape[0] - 1, bottom + margin)
        wall_pixels = mask[search_top:search_bottom + 1, left:right + 1].sum(axis=1)
        wall_y = search_top + int(np.argmax(wall_pixels)) if wall_pixels.any() else round((top + bottom) / 2)
        cv2.line(mask, (left, wall_y), (right, wall_y), 255, 5)


@dataclass(frozen=True)
class _WallGap:
    orientation: str
    fixed: int
    start: int
    end: int
    evidence: float

    @property
    def width(self) -> int:
        return self.end - self.start

    def endpoints(self) -> Tuple[Tuple[int, int], Tuple[int, int]]:
        if self.orientation == "horizontal":
            return (self.start, self.fixed), (self.end, self.fixed)
        return (self.fixed, self.start), (self.fixed, self.end)


def _close_wall_mask(mask: np.ndarray) -> np.ndarray:
    return cv2.morphologyEx(
        mask,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)),
    )


def _wall_gap_candidates(raw_walls: np.ndarray, ppm: float) -> List[_WallGap]:
    candidates: List[_WallGap] = []
    min_run = max(6, round(0.07 * ppm))
    for orientation, kernel in (("horizontal", (3, 1)), ("vertical", (1, 3))):
        opened = cv2.morphologyEx(
            raw_walls,
            cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_RECT, kernel),
        )
        scan = opened if orientation == "horizontal" else opened.T
        for fixed, row in enumerate(scan):
            runs: List[Tuple[int, int]] = []
            start = None
            for coordinate, value in enumerate(np.r_[row, 0]):
                if value and start is None:
                    start = coordinate
                elif not value and start is not None:
                    if coordinate - start >= min_run:
                        runs.append((start, coordinate))
                    start = None
            for (_, left_end), (right_start, _) in zip(runs, runs[1:]):
                width = right_start - left_end
                if round(0.45 * ppm) <= width <= round(1.65 * ppm):
                    candidates.append(_WallGap(orientation, fixed, left_end, right_start, 0.0))
    return candidates


def _gap_leaf_evidence(lines: np.ndarray, gap: _WallGap, ppm: float) -> float:
    best = 0.0
    for x1, y1, x2, y2 in lines:
        length = math.hypot(x2 - x1, y2 - y1)
        if length < 0.25 * ppm or length > 1.6 * ppm:
            continue
        if gap.orientation == "horizontal":
            if abs(x2 - x1) > 0.25 * length:
                continue
            for hinge_x in (gap.start, gap.end):
                distances = [math.hypot(px - hinge_x, py - gap.fixed) for px, py in ((x1, y1), (x2, y2))]
                reach = max(abs(y1 - gap.fixed), abs(y2 - gap.fixed))
                along = min(abs(x1 - hinge_x), abs(x2 - hinge_x))
                if min(distances) <= 0.18 * ppm and 0.30 * gap.width <= reach <= 1.45 * gap.width and along <= 0.25 * gap.width:
                    best = max(best, min(reach / gap.width, 1.0))
        else:
            if abs(y2 - y1) > 0.25 * length:
                continue
            for hinge_y in (gap.start, gap.end):
                distances = [math.hypot(px - gap.fixed, py - hinge_y) for px, py in ((x1, y1), (x2, y2))]
                reach = max(abs(x1 - gap.fixed), abs(x2 - gap.fixed))
                along = min(abs(y1 - hinge_y), abs(y2 - hinge_y))
                if min(distances) <= 0.18 * ppm and 0.30 * gap.width <= reach <= 1.45 * gap.width and along <= 0.25 * gap.width:
                    best = max(best, min(reach / gap.width, 1.0))
    return best


def _cluster_wall_gaps(gaps: List[_WallGap], ppm: float) -> List[_WallGap]:
    tolerance = max(8, round(0.09 * ppm))
    clustered: List[_WallGap] = []
    for gap in sorted(gaps, key=lambda item: -item.evidence):
        if any(
            gap.orientation == existing.orientation
            and abs(gap.fixed - existing.fixed) < tolerance
            and abs(gap.start - existing.start) < tolerance
            and abs(gap.end - existing.end) < tolerance
            for existing in clustered
        ):
            continue
        clustered.append(gap)
    return clustered


def _draw_wall_gap(mask: np.ndarray, gap: _WallGap) -> None:
    start, end = gap.endpoints()
    cv2.line(mask, start, end, 255, 5)


def _room_component_score(
    mask: np.ndarray,
    ppm: float,
    offset: Tuple[int, int, int, int],
    labels: List[Tuple[str, float, float, float]],
) -> Tuple[int, int, int]:
    height, width = mask.shape[:2]
    count, components, stats, _ = cv2.connectedComponentsWithStats(
        cv2.bitwise_not(mask), connectivity=8
    )
    border = np.zeros((height, width), dtype=bool)
    border[:3, :] = True
    border[-3:, :] = True
    border[:, :3] = True
    border[:, -3:] = True
    border_labels = set(np.unique(components[border]).tolist())
    structural_labels = set()
    standard_labels = set()
    standard_min_area = max(150, 1.5 * ppm * ppm)
    structural_min_area = max(150, 0.20 * ppm * ppm)
    for label in range(1, count):
        if label in border_labels:
            continue
        _, _, component_width, component_height, area = (int(value) for value in stats[label])
        if (
            structural_min_area <= area <= max(2000, 300.0 * ppm * ppm)
            and component_width > 8 and component_height > 8
            and max(component_width, component_height) / max(1, min(component_width, component_height)) < 15.0
            and area / (ppm * ppm) >= 0.20
        ):
            structural_labels.add(label)
            if area >= standard_min_area:
                standard_labels.add(label)

    assignments: Dict[int, set[int]] = {label: set() for label in structural_labels}
    contours: Dict[int, np.ndarray] = {}
    for label in structural_labels:
        component_mask = (components == label).astype(np.uint8) * 255
        found, _ = cv2.findContours(component_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if found:
            contours[label] = max(found, key=cv2.contourArea)

    covered: set[int] = set()
    for index, (_, _, center_x, center_y) in enumerate(labels):
        point = (round(center_x - offset[0]), round(center_y - offset[1]))
        for component_label, contour in contours.items():
            if cv2.pointPolygonTest(contour, point, False) < 0:
                continue
            assignments[component_label].add(index)
            covered.add(index)
            break

    labelled_components = sum(bool(indices) for indices in assignments.values())
    unlabelled_components = sum(not assignments[label] for label in standard_labels)
    return labelled_components, len(covered), -unlabelled_components


def _semantically_seal_wall_gaps(
    mask: np.ndarray,
    image: np.ndarray,
    ppm: float,
    offset: Tuple[int, int, int, int],
    labels: List[Tuple[str, float, float, float]],
    text_boxes: Optional[List[Any]] = None,
) -> Tuple[np.ndarray, List[_WallGap]]:
    if not labels:
        return _close_wall_mask(mask), []

    offset_x, offset_y, _, _ = offset
    crop = image[offset_y:offset_y + mask.shape[0], offset_x:offset_x + mask.shape[1]]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if len(crop.shape) == 3 else crop.copy()
    values, counts = np.unique(gray, return_counts=True)
    mode = int(values[np.argmax(counts)])
    raw_walls = (
        (gray < min(150, mode - 35)).astype(np.uint8)
        if mode > 160 else (gray > max(120, mode + 35)).astype(np.uint8)
    )
    _clear_ocr_text_pixels(raw_walls, text_boxes or [], offset)
    lines = cv2.HoughLinesP(raw_walls, 1, np.pi / 1800, threshold=15, minLineLength=15, maxLineGap=4)
    lines = np.empty((0, 4), dtype=np.int32) if lines is None else lines[:, 0, :]
    gaps = _cluster_wall_gaps(
        [_WallGap(g.orientation, g.fixed, g.start, g.end, _gap_leaf_evidence(lines, g, ppm))
         for g in _wall_gap_candidates(raw_walls, ppm)],
        ppm,
    )

    current = _close_wall_mask(mask)
    score = _room_component_score(current, ppm, offset, labels)
    accepted: List[_WallGap] = []
    for gap in gaps:
        trial = current.copy()
        _draw_wall_gap(trial, gap)
        trial = _close_wall_mask(trial)
        trial_score = _room_component_score(trial, ppm, offset, labels)
        if trial_score > score:
            current, score = trial, trial_score
            accepted.append(gap)

    remaining = [gap for gap in gaps if gap not in accepted]
    while remaining:
        best = None
        for index, first in enumerate(remaining):
            for second in remaining[index + 1:]:
                if first.orientation == second.orientation:
                    if abs(first.fixed - second.fixed) > max(10, round(0.12 * ppm)):
                        continue
                    separation = min(first.start, second.start) - max(first.end, second.end)
                    if separation > 0.45 * ppm:
                        continue
                else:
                    first_points, second_points = first.endpoints(), second.endpoints()
                    if min(math.hypot(a[0] - b[0], a[1] - b[1]) for a in first_points for b in second_points) > 0.30 * ppm:
                        continue
                trial = current.copy()
                _draw_wall_gap(trial, first)
                _draw_wall_gap(trial, second)
                trial = _close_wall_mask(trial)
                trial_score = _room_component_score(trial, ppm, offset, labels)
                if trial_score > score and (best is None or trial_score > best[0]):
                    best = (trial_score, trial, first, second)
        if best is None:
            break
        score, current, first, second = best
        accepted.extend((first, second))
        remaining.remove(first)
        remaining.remove(second)

    return current, accepted


class InformationFusionEngine:
    """Fuses multi-modal observations into a canonical CBR Project."""

    def __init__(self, project_id: str = "proj_01", project_name: str = "Creston Architectural Project") -> None:
        self.project_id = project_id
        self.project_name = project_name

    def fuse(
        self,
        proposal: Optional[ArchitecturalProposal] = None,
        dimensions: Optional[List[ExtractedDimension]] = None,
        polygons: Optional[List[SegmentedPolygon]] = None,
        scale_pixels_per_metre: float = 100.0,
        source_doc: Optional[str] = None,
        client_confirmed_dimensions: Optional[Dict[str, float]] = None,
        detected_openings: Optional[List[Any]] = None,
        image_input: Optional[np.ndarray] = None,
        calibrated_footprint: Optional[Any] = None,
        ocr_annotations: Optional[List[RawOCRText]] = None,
        source_crop_px: Optional[Tuple[int, int, int, int]] = None,
    ) -> Project:
        """Execute multi-source fusion to construct canonical CBR Project."""
        project = Project(id=self.project_id, name=self.project_name)
        building = Building(id="bldg_01", name="Main Building")
        storey = Storey(id="storey_01", name="Ground Floor")
        building.storeys[storey.id] = storey
        project.buildings[building.id] = building

        client_confirmed_dimensions = client_confirmed_dimensions or {}

        # 1. Fuse Rooms from Authentic Drawing Linework, Segmentation and VLM Proposals
        accepted_door_spans: List[Any] = []
        door_validation_applied = self._fuse_rooms(
            storey,
            proposal,
            polygons,
            scale_pixels_per_metre,
            source_doc,
            client_confirmed_dimensions,
            image_input=image_input,
            calibrated_footprint=calibrated_footprint,
            dimensions=dimensions,
            detected_openings=detected_openings,
            ocr_annotations=ocr_annotations,
            accepted_door_spans=accepted_door_spans,
            source_crop_px=source_crop_px,
        )
        if not storey.rooms:
            raise ValueError("No authentic room boundaries were extracted from the drawing or segmentation")

        # 2. Fuse Walls from Segmentation Boundaries
        self._fuse_walls(storey, polygons, scale_pixels_per_metre, source_doc, calibrated_footprint)

        # 3. Fuse Openings (Doors and Windows) from Real CV Detection & Proposals
        self._fuse_openings(
            storey,
            proposal,
            detected_openings,
            source_doc,
            accepted_door_spans=accepted_door_spans if door_validation_applied else None,
        )

        # 4. Cross-Reference Dimensions with OCR and Client Ground Truth
        if dimensions:
            self._reconcile_dimensions(storey, dimensions, client_confirmed_dimensions)

        return project

    def _extract_authentic_rooms_from_drawing(
        self,
        image: np.ndarray,
        ppm: float,
        dimensions: Optional[List[ExtractedDimension]] = None,
        proposal: Optional[ArchitecturalProposal] = None,
        source_doc: Optional[str] = None,
        calibrated_footprint: Optional[Any] = None,
        polygons: Optional[List[SegmentedPolygon]] = None,
        detected_openings: Optional[List[Any]] = None,
        ocr_annotations: Optional[List[RawOCRText]] = None,
        accepted_door_span_output: Optional[List[Any]] = None,
        source_crop_px: Optional[Tuple[int, int, int, int]] = None,
    ) -> List[Room]:
        """Extracts genuine architectural rooms from the negative space of structural wall linework."""
        import re

        extracted_text_annotations = []
        for item in ocr_annotations or []:
            txt = str(getattr(item, "text", "")).strip()
            bbox = getattr(item, "bbox", None)
            confidence = float(getattr(item, "confidence", 0.0))
            if txt and bbox and len(bbox) == 4 and confidence >= 0.5:
                center_x, center_y = _bbox_center(bbox)
                extracted_text_annotations.append((txt, bbox, confidence, center_x, center_y))
        extracted_text_annotations.sort(
            key=lambda item: (-len(re.sub(r"\s+", "", item[0])), -item[2])
        )

        semantic_labels: List[Tuple[str, float, float, float]] = []
        room_label_boxes: List[Any] = []
        for txt, bbox, confidence, center_x, center_y in extracted_text_annotations:
            matched = _match_room_label(txt)
            if matched is None:
                continue
            label = matched[0]
            if any(
                label.casefold() == existing[0].casefold()
                and math.hypot(center_x - existing[2], center_y - existing[3]) <= 0.20 * ppm
                for existing in semantic_labels
            ):
                continue
            semantic_labels.append((label, confidence, center_x, center_y))
            room_label_boxes.append(bbox)

        bin_walls, wall_offset = extract_line_preserving_wall_crop(
            image,
            required_boxes=room_label_boxes,
        )
        if bin_walls is None or wall_offset is None:
            return []
        offset_x, offset_y, _, _ = wall_offset
        h, w = bin_walls.shape[:2]

        text_free_walls = bin_walls.copy()
        _clear_ocr_text_pixels(text_free_walls, room_label_boxes, wall_offset)
        door_spans = [
            op for op in (detected_openings or [])
            if getattr(op, "kind", None) in ("door", "cased_opening")
            and not getattr(op, "is_uncertain", False)
            and getattr(op, "span_m", None)
        ]
        door_polygons = [
            polygon for polygon in polygons or []
            if polygon.class_name == "door" and len(polygon.polygon) >= 3
        ]
        sealed_walls = _close_wall_mask(text_free_walls)
        accepted_gaps: List[_WallGap] = []
        accepted_door_spans: List[Any] = []
        accepted_door_polygons: List[Any] = []
        boundary_score = _room_component_score(sealed_walls, ppm, wall_offset, semantic_labels)
        boundary_candidates = [
            *(("detected", opening) for opening in door_spans),
            *(("segmentation", polygon) for polygon in door_polygons),
        ]

        def apply_boundary_candidates(base: np.ndarray, candidates: List[Tuple[str, Any]]) -> np.ndarray:
            trial = base.copy()
            for kind, candidate in candidates:
                if kind == "detected":
                    p1, p2 = candidate.span_m
                    start = (round(p1.x * ppm - offset_x), round(p1.y * ppm - offset_y))
                    end = (round(p2.x * ppm - offset_x), round(p2.y * ppm - offset_y))
                    cv2.line(trial, start, end, 255, 5)
                else:
                    _seal_door_polygon(trial, candidate, wall_offset)
            return _close_wall_mask(trial)

        accepted_candidates: List[Tuple[str, Any]] = []
        if boundary_candidates and not semantic_labels:
            accepted_candidates = boundary_candidates
            sealed_walls = apply_boundary_candidates(sealed_walls, accepted_candidates)
        elif boundary_candidates:
            forward_candidates: List[Tuple[str, Any]] = []
            forward_walls = sealed_walls
            forward_score = boundary_score
            for candidate in boundary_candidates:
                trial = apply_boundary_candidates(forward_walls, [candidate])
                trial_score = _room_component_score(trial, ppm, wall_offset, semantic_labels)
                if trial_score > forward_score:
                    forward_walls = trial
                    forward_score = trial_score
                    forward_candidates.append(candidate)

            grouped_candidates = list(boundary_candidates)
            grouped_walls = apply_boundary_candidates(sealed_walls, grouped_candidates)
            grouped_score = _room_component_score(grouped_walls, ppm, wall_offset, semantic_labels)
            if grouped_score <= boundary_score:
                grouped_candidates = []
                grouped_score = boundary_score
            else:
                for candidate in list(grouped_candidates):
                    trial_candidates = [item for item in grouped_candidates if item is not candidate]
                    trial = apply_boundary_candidates(sealed_walls, trial_candidates)
                    trial_score = _room_component_score(trial, ppm, wall_offset, semantic_labels)
                    if trial_score >= grouped_score:
                        grouped_candidates = trial_candidates
                        grouped_walls = trial
                        grouped_score = trial_score

            if grouped_score > forward_score or (
                grouped_score == forward_score and len(grouped_candidates) < len(forward_candidates)
            ):
                accepted_candidates = grouped_candidates
                sealed_walls = grouped_walls
                boundary_score = grouped_score
            else:
                accepted_candidates = forward_candidates
                sealed_walls = forward_walls
                boundary_score = forward_score

        accepted_door_spans = [candidate for kind, candidate in accepted_candidates if kind == "detected"]
        accepted_door_polygons = [candidate for kind, candidate in accepted_candidates if kind == "segmentation"]

        if accepted_door_span_output is not None:
            accepted_door_span_output.extend(accepted_door_spans)
        fallback_required = (
            (not accepted_door_spans and not accepted_door_polygons)
            or boundary_score[0] < boundary_score[1]
        )
        if fallback_required:
            sealed_walls, accepted_gaps = _semantically_seal_wall_gaps(
                sealed_walls,
                image,
                ppm,
                wall_offset,
                semantic_labels,
                room_label_boxes,
            )
        closed_walls = sealed_walls

        boundary_evidence = {
            "semantic_validation_available": bool(semantic_labels),
            "accepted_detected_door_span_count": len(accepted_door_spans),
            "rejected_detected_door_span_count": len(door_spans) - len(accepted_door_spans),
            "accepted_segmentation_door_polygon_count": len(accepted_door_polygons),
            "rejected_segmentation_door_polygon_count": len(door_polygons) - len(accepted_door_polygons),
        }
        gap_sealing = None
        if fallback_required:
            crop_left, crop_top = (source_crop_px or (0, 0, image.shape[1], image.shape[0]))[:2]
            gap_sealing = {
                "method": "ocr_validated_wall_gap_sealing",
                "coordinate_frame": "source_image_pixels",
                "source_crop_px": list(source_crop_px or (0, 0, image.shape[1], image.shape[0])),
                "accepted_span_count": len(accepted_gaps),
                "accepted_detected_door_span_count": len(accepted_door_spans),
                "accepted_segmentation_door_polygon_count": len(accepted_door_polygons),
                "accepted_spans_px": [
                    {
                        "orientation": gap.orientation,
                        "start": [
                            gap.endpoints()[0][0] + offset_x + crop_left,
                            gap.endpoints()[0][1] + offset_y + crop_top,
                        ],
                        "end": [
                            gap.endpoints()[1][0] + offset_x + crop_left,
                            gap.endpoints()[1][1] + offset_y + crop_top,
                        ],
                        "width_px": gap.width,
                        "leaf_evidence": round(gap.evidence, 4),
                    }
                    for gap in accepted_gaps
                ],
                "opening_locations_verified": False,
                "evaluation_dimensions_used": False,
            }

        # 3. Invert closed wall mask to obtain enclosed room candidate regions
        inv_spaces = cv2.bitwise_not(closed_walls)

        # 4. Connected components analysis to isolate interior rooms from exterior background
        num_labels, labels, cc_stats, centroids = cv2.connectedComponentsWithStats(inv_spaces, connectivity=8)

        # Find exterior background components touching image boundaries
        border_mask = np.zeros((h, w), dtype=bool)
        border_mask[0:3, :] = True
        border_mask[h-3:h, :] = True
        border_mask[:, 0:3] = True
        border_mask[:, w-3:w] = True
        border_labels = set(np.unique(labels[border_mask]))

        rooms: List[Room] = []
        min_room_area_px = max(150, 0.20 * ppm * ppm)   # minimum structural candidate; small rooms require an OCR label
        max_room_area_px = max(2000, 300.0 * ppm * ppm) # maximum 300 m^2

        valid_comps = []
        for lab in range(1, num_labels):
            if lab in border_labels:
                continue
            area = cc_stats[lab, cv2.CC_STAT_AREA]
            if min_room_area_px <= area <= max_room_area_px:
                cw = cc_stats[lab, cv2.CC_STAT_WIDTH]
                ch = cc_stats[lab, cv2.CC_STAT_HEIGHT]
                # Aspect ratio check: avoid long thin slivers
                if cw > 8 and ch > 8 and max(cw, ch) / max(1, min(cw, ch)) < 15.0:
                    valid_comps.append((lab, area))

        valid_comps.sort(key=lambda x: -x[1])

        accepted_opening_geometries: List[Any] = []
        for opening in accepted_door_spans:
            p1, p2 = opening.span_m
            accepted_opening_geometries.append(LineString([
                (p1.x * ppm - offset_x, p1.y * ppm - offset_y),
                (p2.x * ppm - offset_x, p2.y * ppm - offset_y),
            ]))
        for polygon in accepted_door_polygons:
            points = np.array(
                [[round(x - offset_x), round(y - offset_y)] for x, y in polygon.polygon],
                dtype=np.float64,
            )
            geometry = Polygon(points)
            if not geometry.is_valid:
                geometry = geometry.buffer(0)
            if not geometry.is_empty:
                accepted_opening_geometries.append(geometry)
        opening_boundary_tolerance_px = max(3.0, 0.05 * ppm)

        component_contours: Dict[int, np.ndarray] = {}
        for lab, _ in valid_comps:
            comp_mask = (labels == lab).astype(np.uint8) * 255
            cnts, _ = cv2.findContours(comp_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:
                continue
            component_contours[lab] = max(cnts, key=cv2.contourArea)

        room_idx = 1
        for lab, _ in valid_comps:
            cnt = component_contours.get(lab)
            if cnt is None:
                continue
            candidate_polygon = Polygon(cnt.reshape(-1, 2))
            if not candidate_polygon.is_valid:
                candidate_polygon = candidate_polygon.buffer(0)
            if candidate_polygon.is_empty:
                continue
            candidate_boundary = candidate_polygon.boundary.buffer(opening_boundary_tolerance_px)
            has_accepted_opening = any(
                geometry.intersects(candidate_boundary)
                for geometry in accepted_opening_geometries
            )
            peri = cv2.arcLength(cnt, True)
            approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
            if len(approx) < 3:
                continue

            raw_coords_m = [
                (round((float(p[0][0]) + offset_x) / ppm, 4), round((float(p[0][1]) + offset_y) / ppm, 4))
                for p in approx
            ]
            coords_m, polygon_repair = _clean_polygon(raw_coords_m)
            if len(coords_m) < 3:
                continue

            scale_source = getattr(calibrated_footprint, "scale_source", "unspecified")
            scale_confidence = float(getattr(getattr(calibrated_footprint, "provenance", None), "confidence", 0.0))
            geometry_confidence = 0.86
            contained_labels = []
            for txt, _, confidence, tx_c, ty_c in extracted_text_annotations:
                if cv2.pointPolygonTest(cnt, (float(tx_c) - offset_x, float(ty_c) - offset_y), False) < 0:
                    continue
                matched = _match_room_label(txt)
                if matched is not None:
                    contained_labels.append((matched[0], matched[1], confidence))

            unique_labels = []
            for label, room_type, confidence in contained_labels:
                compact_label = re.sub(r"\s+", "", label).casefold()
                if any(
                    compact_label == re.sub(r"\s+", "", existing[0]).casefold()
                    or compact_label in re.sub(r"\s+", "", existing[0]).casefold()
                    for existing in unique_labels
                ):
                    continue
                unique_labels.append((label, room_type, confidence))

            assigned_name = None
            assigned_type = "general"
            if unique_labels:
                assigned_name, assigned_type, _ = unique_labels[0]
            elif proposal and room_idx - 1 < len(proposal.elements):
                elem = proposal.elements[room_idx - 1]
                if elem.element_type == "room" and elem.label:
                    assigned_name = elem.label
                    assigned_type = elem.properties.get("room_type", "general")
            if not assigned_name:
                assigned_name = f"Room {room_idx}"
            space_labels = [label for label, _, _ in unique_labels] or [assigned_name]

            dimension_estimate = None
            for dim in dimensions or []:
                bbox = getattr(dim, "bbox", None)
                secondary = getattr(dim, "secondary_value_metres", None)
                if not bbox or len(bbox) != 4 or secondary is None:
                    continue
                dim_x, dim_y = _bbox_center(bbox)
                if cv2.pointPolygonTest(cnt, (float(dim_x) - offset_x, float(dim_y) - offset_y), False) < 0:
                    continue
                dimension_estimate = {
                    "width_m": round(float(dim.value_metres), 4),
                    "length_m": round(float(secondary), 4),
                    "basis": "ocr_dimension",
                    "raw_text": dim.raw_text,
                    "confidence": round(float(dim.confidence), 4),
                }
                break
            if dimension_estimate is None:
                dimension_estimate = _geometric_dimension_estimate(
                    coords_m,
                    geometry_confidence * scale_confidence,
                )

            limitations = []
            if scale_source == "provided_scale_prior" or scale_confidence < 0.7:
                limitations.append("Physical scale is uncalibrated or low confidence; metric geometry is uncertain.")
            if dimension_estimate["basis"] == "minimum_rotated_rectangle" and len(coords_m) > 4:
                limitations.append("Minimum-rectangle dimensions do not fully describe this irregular boundary.")
            if polygon_repair:
                limitations.append(polygon_repair)
            if len(space_labels) > 1:
                limitations.append("Multiple OCR labels share one open-plan polygon; no partition was fabricated.")
            if assigned_name.startswith("Room "):
                limitations.append("Room function is unverified.")
            if accepted_door_spans:
                limitations.append("Some boundaries depend on semantically accepted detected door or cased-opening spans; opening locations remain unverified.")
            if accepted_door_polygons:
                limitations.append("Some boundaries depend on semantically accepted segmentation door polygons; opening locations remain unverified.")
            if gap_sealing:
                if accepted_gaps:
                    limitations.append("Some boundaries depend on OCR-validated wall-gap sealing; candidate opening locations remain unverified.")
                else:
                    limitations.append("No verified door or cased-opening evidence was available; opening locations remain unverified.")

            r_id = f"room_{room_idx:02d}"
            provenance_notes = f"Room contour extracted from drawing wall negative space for {assigned_name}"
            if accepted_door_spans:
                provenance_notes += (
                    f"; semantically accepted {len(accepted_door_spans)} detected door or cased-opening spans"
                    "; opening locations remain unverified"
                )
            if accepted_door_polygons:
                provenance_notes += (
                    f"; semantically accepted {len(accepted_door_polygons)} segmentation door polygons"
                    "; opening locations remain unverified"
                )
            if gap_sealing and accepted_gaps:
                provenance_notes += (
                    f"; OCR-validated wall-gap sealing accepted {len(accepted_gaps)} spans"
                    "; candidate opening locations remain unverified"
                )
            room = Room(
                id=r_id,
                name=assigned_name,
                room_type=assigned_type,
                polygon=coords_m,
                ceiling_height=proposal.ceiling_height_hint if proposal and proposal.ceiling_height_hint else 2.80,
                space_labels=space_labels,
                dimension_estimate_m=dimension_estimate,
                uncertainty={
                    "scale_source": scale_source,
                    "scale_confidence": round(scale_confidence, 4),
                    "geometry_confidence": geometry_confidence,
                    "dimension_basis": dimension_estimate["basis"],
                    "limitations": limitations,
                    "boundary_evidence": boundary_evidence,
                    **({"gap_sealing": gap_sealing} if gap_sealing else {}),
                },
                provenance=ProvenanceRecord(
                    status=VerificationStatus.AI_INFERRED,
                    method=ExtractionMethod.GEOMETRIC_INFERENCE,
                    source_document=source_doc,
                    confidence=geometry_confidence,
                    notes=provenance_notes,
                ),
            )
            room.calculate_area()
            # Blank fixture and stair enclaves are not rooms without independent room evidence.
            if unique_labels or dimension_estimate["basis"] == "ocr_dimension" or has_accepted_opening:
                rooms.append(room)
                room_idx += 1

        return rooms

    def _fuse_rooms(
        self,
        storey: Storey,
        proposal: Optional[ArchitecturalProposal],
        polygons: Optional[List[SegmentedPolygon]],
        ppm: float,
        source_doc: Optional[str],
        client_confirmed_dimensions: Optional[Dict[str, float]] = None,
        image_input: Optional[np.ndarray] = None,
        calibrated_footprint: Optional[Any] = None,
        dimensions: Optional[List[ExtractedDimension]] = None,
        detected_openings: Optional[List[Any]] = None,
        ocr_annotations: Optional[List[RawOCRText]] = None,
        accepted_door_spans: Optional[List[Any]] = None,
        source_crop_px: Optional[Tuple[int, int, int, int]] = None,
    ) -> bool:
        """Merge room boundaries and semantic labels from drawing negative space or segmentation."""
        room_idx = 1

        # 1. First priority: Extract authentic rooms directly from drawing linework if image is available
        if image_input is not None:
            drawing_rooms = self._extract_authentic_rooms_from_drawing(
                image_input,
                ppm,
                dimensions,
                proposal,
                source_doc,
                calibrated_footprint,
                polygons,
                detected_openings,
                ocr_annotations,
                accepted_door_span_output=accepted_door_spans,
                source_crop_px=source_crop_px,
            )
            if drawing_rooms:
                for r in drawing_rooms:
                    storey.rooms[r.id] = r
                return True

        # 2. Second priority: Use segmentation polygons if available
        room_candidates = [sp for sp in (polygons or []) if sp.class_name == "room"]
        if room_candidates:
            for sp in room_candidates:
                raw_coords_m = [(round(x / ppm, 4), round(y / ppm, 4)) for x, y in sp.polygon]
                coords_m, polygon_repair = _clean_polygon(raw_coords_m)
                if len(coords_m) < 3:
                    continue

                r_id = f"room_{room_idx:02d}"
                r_label = f"Room {room_idx}"
                r_type = "general"
                conf = sp.confidence

                cx = sum(p[0] for p in coords_m) / len(coords_m)
                cy = sum(p[1] for p in coords_m) / len(coords_m)

                if proposal:
                    best_dist = float("inf")
                    for elem in proposal.elements:
                        if elem.element_type == "room":
                            ex = sum(p[0] for p in elem.bbox_or_polygon) / len(elem.bbox_or_polygon) if elem.bbox_or_polygon else cx
                            ey = sum(p[1] for p in elem.bbox_or_polygon) / len(elem.bbox_or_polygon) if elem.bbox_or_polygon else cy
                            dist = math.hypot(cx - ex, cy - ey)
                            if dist < best_dist:
                                best_dist = dist
                                r_label = elem.label
                                r_type = elem.properties.get("room_type", "general")
                                conf = (conf + elem.confidence) / 2.0

                room = Room(
                    id=r_id,
                    name=r_label,
                    room_type=r_type,
                    polygon=coords_m,
                    ceiling_height=proposal.ceiling_height_hint if proposal and proposal.ceiling_height_hint else 2.80,
                    space_labels=[r_label],
                    dimension_estimate_m=_geometric_dimension_estimate(coords_m, 0.0),
                    uncertainty={
                        "scale_source": "unspecified",
                        "scale_confidence": 0.0,
                        "geometry_confidence": round(conf, 4),
                        "dimension_basis": "minimum_rotated_rectangle",
                        "limitations": [
                            "Physical scale is unspecified; metric geometry is uncertain.",
                            *([polygon_repair] if polygon_repair else []),
                        ],
                    },
                    provenance=ProvenanceRecord(
                        status=VerificationStatus.AI_INFERRED,
                        method=ExtractionMethod.SEGMENTATION_MASK,
                        source_document=source_doc,
                        confidence=round(conf, 4),
                        notes="Fused from segmentation contour and VLM proposal",
                    ),
                )
                room.calculate_area()
                if room.area_m2 >= 1.0:
                    storey.rooms[r_id] = room
                    room_idx += 1
        return False

    def _fuse_walls(
        self,
        storey: Storey,
        polygons: Optional[List[SegmentedPolygon]],
        ppm: float,
        source_doc: Optional[str],
        calibrated_footprint: Optional[Any] = None,
    ) -> None:
        """Merge room-boundary segments into unique wall centerlines."""
        wall_idx = 1
        half_thickness = 0.075
        groups: List[Dict[str, Any]] = []

        for r_id, room in storey.rooms.items():
            pts = room.polygon
            centroid_x = sum(point[0] for point in pts) / len(pts)
            centroid_y = sum(point[1] for point in pts) / len(pts)
            for index, p1 in enumerate(pts):
                p2 = pts[(index + 1) % len(pts)]
                dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                length = math.hypot(dx, dy)
                if length < 0.15:
                    continue
                ux, uy = dx / length, dy / length
                if ux < -1e-6 or (abs(ux) <= 1e-6 and uy < 0):
                    ux, uy = -ux, -uy
                    p1, p2 = p2, p1
                normal_x, normal_y = -uy, ux
                midpoint_x, midpoint_y = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
                side = 1 if normal_x * (centroid_x - midpoint_x) + normal_y * (centroid_y - midpoint_y) > 0 else -1
                face_offset = normal_x * midpoint_x + normal_y * midpoint_y
                segment = {
                    "start": ux * p1[0] + uy * p1[1],
                    "end": ux * p2[0] + uy * p2[1],
                    "face_offset": face_offset,
                    "side": side,
                    "length": length,
                    "room_id": r_id,
                }
                angle = math.atan2(uy, ux) % math.pi

                target_group = None
                for group in groups:
                    angle_diff = abs(angle - group["angle"])
                    angle_diff = min(angle_diff, math.pi - angle_diff)
                    if angle_diff <= math.radians(1.0) and abs(face_offset - group["face_offset"]) <= 0.12:
                        target_group = group
                        break
                if target_group is None:
                    target_group = {
                        "angle": angle,
                        "face_offset": face_offset,
                        "ux": ux,
                        "uy": uy,
                        "normal_x": normal_x,
                        "normal_y": normal_y,
                        "segments": [],
                    }
                    groups.append(target_group)
                target_group["segments"].append(segment)

        footprint_points = None
        if calibrated_footprint is not None and getattr(calibrated_footprint, "footprint_polygon_px", None):
            footprint_points = np.array(calibrated_footprint.footprint_polygon_px, dtype=np.int32)

        for group in groups:
            intervals = []
            for segment in sorted(group["segments"], key=lambda item: item["start"]):
                if not intervals or segment["start"] > intervals[-1]["end"] + 0.04:
                    intervals.append({
                        "start": segment["start"],
                        "end": segment["end"],
                        "segments": [segment],
                    })
                else:
                    intervals[-1]["end"] = max(intervals[-1]["end"], segment["end"])
                    intervals[-1]["segments"].append(segment)

            for interval in intervals:
                segments = interval["segments"]
                total_length = sum(segment["length"] for segment in segments)
                weighted_face = sum(segment["face_offset"] * segment["length"] for segment in segments) / total_length
                sides = {segment["side"] for segment in segments}
                if len(sides) == 1:
                    center_offset = weighted_face - next(iter(sides)) * half_thickness
                else:
                    center_offset = sum(
                        (segment["face_offset"] - segment["side"] * half_thickness) * segment["length"]
                        for segment in segments
                    ) / total_length

                ux, uy = group["ux"], group["uy"]
                normal_x, normal_y = group["normal_x"], group["normal_y"]
                start = Vector2D(
                    ux * interval["start"] + normal_x * center_offset,
                    uy * interval["start"] + normal_y * center_offset,
                )
                end = Vector2D(
                    ux * interval["end"] + normal_x * center_offset,
                    uy * interval["end"] + normal_y * center_offset,
                )
                supporting_rooms = sorted({segment["room_id"] for segment in segments})
                wall_type = "interior" if len(sides) > 1 and len(supporting_rooms) > 1 else "exterior"
                if footprint_points is not None and wall_type != "interior":
                    midpoint_px = (
                        round((start.x + end.x) * 0.5 * ppm),
                        round((start.y + end.y) * 0.5 * ppm),
                    )
                    wall_type = "interior" if cv2.pointPolygonTest(footprint_points, midpoint_px, False) >= 0 else "exterior"

                wall = Wall(
                    id=f"wall_{wall_idx:03d}",
                    start=start,
                    end=end,
                    thickness=0.15,
                    height=max(room.ceiling_height for room in storey.rooms.values()),
                    wall_type=wall_type,
                    provenance=ProvenanceRecord(
                        status=VerificationStatus.AI_INFERRED,
                        method=ExtractionMethod.GEOMETRIC_INFERENCE,
                        source_document=source_doc,
                        confidence=0.85,
                        notes=(
                            f"Merged drawing boundary from {', '.join(supporting_rooms)}; "
                            "wall thickness is inferred"
                        ),
                    ),
                )
                storey.walls[wall.id] = wall
                wall_idx += 1

    def _fuse_openings(
        self,
        storey: Storey,
        proposal: Optional[ArchitecturalProposal],
        detected_openings: Optional[List[Any]],
        source_doc: Optional[str],
        accepted_door_spans: Optional[List[Any]] = None,
    ) -> None:
        """Place doors and windows from verified CV detections and VLM proposals, associating with hosting walls."""
        door_idx = 1
        window_idx = 1
        accepted_door_ids = (
            {id(opening) for opening in accepted_door_spans}
            if accepted_door_spans is not None
            else None
        )
        # 1. Process verified CV detected openings first (highest geometric reliability)
        if detected_openings:
            for op in detected_openings:
                if getattr(op, "is_uncertain", False):
                    continue  # Do not invent unverified openings
                if (
                    accepted_door_ids is not None
                    and getattr(op, "kind", None) in ("door", "cased_opening")
                    and id(op) not in accepted_door_ids
                ):
                    continue

                pos = op.position_m
                host_wall = None
                if op.hosting_wall_id and op.hosting_wall_id in storey.walls:
                    host_wall = storey.walls[op.hosting_wall_id]
                else:
                    host_wall = self._find_closest_wall(pos, storey.walls)

                if op.kind == "door":
                    d_id = f"door_{door_idx:02d}"
                    door = Door(
                        id=d_id,
                        position=pos,
                        width=op.width_m,
                        wall_id=host_wall.id if host_wall else None,
                        door_type="single",
                        provenance=op.provenance,
                    )
                    storey.doors[d_id] = door
                    if host_wall:
                        host_wall.openings.append(d_id)
                    door_idx += 1

                elif op.kind == "window":
                    win_id = f"window_{window_idx:02d}"
                    window = Window(
                        id=win_id,
                        position=pos,
                        width=op.width_m,
                        wall_id=host_wall.id if host_wall else None,
                        window_type="casement",
                        provenance=op.provenance,
                    )
                    storey.windows[win_id] = window
                    if host_wall:
                        host_wall.openings.append(win_id)
                    window_idx += 1

        # 2. Process VLM proposals if openings were proposed and have valid geometry
        if proposal:
            for elem in proposal.elements:
                if elem.element_type == "door" and elem.bbox_or_polygon:
                    pts = elem.bbox_or_polygon
                    cx = (pts[0][0] + pts[1][0]) / 2.0
                    cy = (pts[0][1] + pts[1][1]) / 2.0
                    pos = Vector2D(cx, cy)
                    host_wall = self._find_closest_wall(pos, storey.walls)
                    d_id = f"door_{door_idx:02d}"
                    door = Door(
                        id=d_id,
                        position=pos,
                        width=elem.properties.get("width", 0.90),
                        wall_id=host_wall.id if host_wall else None,
                        door_type=elem.properties.get("door_type", "single"),
                        provenance=elem.provenance,
                    )
                    storey.doors[d_id] = door
                    if host_wall:
                        host_wall.openings.append(d_id)
                    door_idx += 1

                elif elem.element_type == "window" and elem.bbox_or_polygon:
                    pts = elem.bbox_or_polygon
                    cx = (pts[0][0] + pts[1][0]) / 2.0
                    cy = (pts[0][1] + pts[1][1]) / 2.0
                    pos = Vector2D(cx, cy)
                    host_wall = self._find_closest_wall(pos, storey.walls)
                    win_id = f"window_{window_idx:02d}"
                    window = Window(
                        id=win_id,
                        position=pos,
                        width=elem.properties.get("width", 1.20),
                        wall_id=host_wall.id if host_wall else None,
                        window_type=elem.properties.get("window_type", "casement"),
                        provenance=elem.provenance,
                    )
                    storey.windows[win_id] = window
                    if host_wall:
                        host_wall.openings.append(win_id)
                    window_idx += 1

    def _find_closest_wall(self, pt: Vector2D, walls: Dict[str, Wall]) -> Optional[Wall]:
        best_wall = None
        min_dist = float("inf")
        for wall in walls.values():
            # Distance from pt to segment
            dist = self._dist_to_segment(pt, wall.start, wall.end)
            if dist < min_dist:
                min_dist = dist
                best_wall = wall
        return best_wall if min_dist < 1.0 else None

    @staticmethod
    def _dist_to_segment(p: Vector2D, s1: Vector2D, s2: Vector2D) -> float:
        dx = s2.x - s1.x
        dy = s2.y - s1.y
        l2 = dx * dx + dy * dy
        if l2 == 0:
            return math.hypot(p.x - s1.x, p.y - s1.y)
        t = max(0.0, min(1.0, ((p.x - s1.x) * dx + (p.y - s1.y) * dy) / l2))
        proj_x = s1.x + t * dx
        proj_y = s1.y + t * dy
        return math.hypot(p.x - proj_x, p.y - proj_y)

    def _reconcile_dimensions(
        self,
        storey: Storey,
        dimensions: List[ExtractedDimension],
        client_confirmed: Dict[str, float],
    ) -> None:
        """Reconcile dimensions between OCR and geometry. Detect conflicts."""
        for dim in dimensions:
            if not dim.associated_wall_id:
                continue

            wall = storey.walls.get(dim.associated_wall_id)
            if not wall:
                continue

            reconstructed_len = wall.length
            ocr_val = dim.value_metres

            # Client confirmed override takes precedence
            if wall.id in client_confirmed:
                confirmed_val = client_confirmed[wall.id]
                wall.provenance = wall.provenance.mark_confirmed(
                    notes=f"Client confirmed wall length: {confirmed_val:.3f}m"
                )
                continue

            # Compare OCR dimension with geometry length
            diff_ratio = abs(reconstructed_len - ocr_val) / max(ocr_val, 0.01)
            if diff_ratio > 0.05:  # > 5% discrepancy
                wall.provenance = wall.provenance.mark_conflict(
                    alternate_value=ocr_val,
                    notes=f"Discrepancy: Reconstructed={reconstructed_len:.2f}m vs OCR Dimension={ocr_val:.2f}m (diff={diff_ratio*100:.1f}%)",
                )
                logger.warning(
                    "Conflict on %s: Reconstructed=%.2fm vs OCR=%.2fm",
                    wall.id,
                    reconstructed_len,
                    ocr_val,
                )
