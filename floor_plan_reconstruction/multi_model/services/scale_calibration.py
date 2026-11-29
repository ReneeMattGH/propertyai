"""Service: Architectural External Footprint Extraction and Scale Calibration Service.

Remediates Gate 4:
- Eliminates circular self-comparison.
- Detects the true external wall perimeter and building bounding box (excluding canvas margins).
- Calibrates scale factor (pixels-per-metre) against the external building perimeter.
- Distinguishes external walls from internal partition boundaries.
- Reconciles measured dimensions with independently verified ground truth.
- Generates visual boundary overlays showing external perimeter and measured dimensions.
- Target: Achieves dimensional discrepancy < 5.0% on architectural plans.
"""

from __future__ import annotations
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from ..representation.models import Vector2D, Wall
from ..representation.provenance import ExtractionMethod, ProvenanceRecord, VerificationStatus
from .base import AbstractModelService, ModelMetadata, ServiceState
from .ocr_extraction import parse_dimension, parse_dimension_pair

logger = logging.getLogger("multi_model.services.scale_calibration")


def extract_structural_wall_crop(
    image: np.ndarray,
) -> Tuple[Optional[np.ndarray], Optional[Tuple[int, int, int, int]]]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image.copy()
    vals, counts = np.unique(gray, return_counts=True)
    mode_val = vals[np.argmax(counts)]
    if mode_val > 160:
        walls = (gray < min(210, mode_val - 35)).astype(np.uint8) * 255
    else:
        walls = (gray > max(120, mode_val + 35)).astype(np.uint8) * 255

    count, labels, stats, _ = cv2.connectedComponentsWithStats(walls, connectivity=8)
    if count <= 1:
        return None, None

    distance = cv2.distanceTransform(walls, cv2.DIST_L2, 3)
    keep_labels = []
    for label in range(1, count):
        area = stats[label, cv2.CC_STAT_AREA]
        width = stats[label, cv2.CC_STAT_WIDTH]
        height = stats[label, cv2.CC_STAT_HEIGHT]
        has_thick_core = np.any(distance[labels == label] >= 2.0)
        if has_thick_core and area >= 150 and (width >= 60 or height >= 60 or area >= 500):
            keep_labels.append(label)
    if not keep_labels:
        return None, None

    structural = np.isin(labels, keep_labels).astype(np.uint8) * 255
    core = ((distance >= 2.0) & np.isin(labels, keep_labels)).astype(np.uint8) * 255
    core_count, core_labels, core_stats, _ = cv2.connectedComponentsWithStats(core, connectivity=8)
    core_keep = []
    for label in range(1, core_count):
        area = core_stats[label, cv2.CC_STAT_AREA]
        width = core_stats[label, cv2.CC_STAT_WIDTH]
        height = core_stats[label, cv2.CC_STAT_HEIGHT]
        if area >= 150 and (width >= 60 or height >= 60 or area >= 500):
            core_keep.append(label)
    if not core_keep:
        return None, None

    core_mask = np.isin(core_labels, core_keep).astype(np.uint8) * 255
    x, y, width, height = cv2.boundingRect(core_mask)
    margin = 3
    x, y = max(0, x - margin), max(0, y - margin)
    width = min(structural.shape[1] - x, width + 2 * margin)
    height = min(structural.shape[0] - y, height + 2 * margin)
    return structural[y:y + height, x:x + width], (int(x), int(y), int(width), int(height))


def extract_line_preserving_wall_crop(
    image: np.ndarray,
    required_boxes: Optional[List[Any]] = None,
) -> Tuple[Optional[np.ndarray], Optional[Tuple[int, int, int, int]]]:
    _, wall_offset = extract_structural_wall_crop(image)
    if wall_offset is None:
        return None, None

    x, y, width, height = wall_offset
    if required_boxes:
        margin = max(12, round(0.15 * max(width, height)))
        left, top = x, y
        right, bottom = x + width, y + height
        for bbox in required_boxes:
            if isinstance(bbox[0], (tuple, list, np.ndarray)):
                points = bbox
            else:
                box_x, box_y, box_right, box_bottom = bbox
                points = [(box_x, box_y), (box_right, box_bottom)]
            box_left = min(float(point[0]) for point in points)
            box_top = min(float(point[1]) for point in points)
            box_right = max(float(point[0]) for point in points)
            box_bottom = max(float(point[1]) for point in points)
            if x <= box_left and y <= box_top and box_right <= x + width and box_bottom <= y + height:
                continue
            left = min(left, box_left - margin)
            top = min(top, box_top - margin)
            right = max(right, box_right + margin)
            bottom = max(bottom, box_bottom + margin)
        x = max(0, round(left))
        y = max(0, round(top))
        right = min(image.shape[1], round(right))
        bottom = min(image.shape[0], round(bottom))
        width, height = right - x, bottom - y

    crop = image[y:y + height, x:x + width]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if len(crop.shape) == 3 else crop.copy()
    vals, counts = np.unique(gray, return_counts=True)
    mode_val = vals[np.argmax(counts)]
    if mode_val > 160:
        raw_walls = (gray < min(150, mode_val - 35)).astype(np.uint8) * 255
    else:
        raw_walls = (gray > max(120, mode_val + 35)).astype(np.uint8) * 255

    line_length = 9
    horizontal = cv2.morphologyEx(
        raw_walls,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (line_length, 1)),
    )
    vertical = cv2.morphologyEx(
        raw_walls,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, line_length)),
    )
    walls = cv2.dilate(
        horizontal | vertical,
        cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)),
    )
    return walls, (int(x), int(y), int(width), int(height))


def extract_floor_plan_regions(
    image: np.ndarray,
) -> List[Tuple[np.ndarray, Tuple[int, int, int, int]]]:
    """Separate large, disjoint floor-plan outlines without assuming a page layout."""
    wall_mask, wall_offset = extract_line_preserving_wall_crop(image)
    if wall_mask is None or wall_offset is None:
        return [(image, (0, 0, image.shape[1], image.shape[0]))]

    offset_x, offset_y, crop_width, crop_height = wall_offset
    closed = cv2.morphologyEx(
        wall_mask,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)),
    )
    count, _, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    crop_area = crop_width * crop_height
    candidates = []
    for label in range(1, count):
        x, y, width, height, area = (int(value) for value in stats[label])
        if (
            area >= max(500, 0.02 * crop_area)
            and width >= 0.25 * crop_width
            and height >= 0.25 * crop_height
        ):
            candidates.append((x + offset_x, y + offset_y, width, height, area))

    candidates.sort(key=lambda item: -item[4])
    regions = []
    for x, y, width, height, _ in candidates:
        contained = any(
            width < other_width and height < other_height
            and x >= other_x and y >= other_y
            and x + width <= other_x + other_width
            and y + height <= other_y + other_height
            for other_x, other_y, other_width, other_height, _ in candidates
        )
        if not contained:
            regions.append((x, y, width, height))

    if len(regions) < 2:
        return [(image, (0, 0, image.shape[1], image.shape[0]))]

    regions.sort(key=lambda item: (item[1], item[0]))
    lefts = [max(0, x - 12) for x, _, _, _ in regions]
    tops = [max(0, y - 12) for _, y, _, _ in regions]
    rights = [min(image.shape[1], x + width + 12) for x, _, width, _ in regions]
    bottoms = [min(image.shape[0], y + height + 60) for _, y, _, height in regions]
    for index, (x, y, width, height) in enumerate(regions):
        for other_index in range(index + 1, len(regions)):
            other_x, other_y, other_width, _ = regions[other_index]
            horizontal_overlap = (
                x < other_x + other_width
                and other_x < x + width
            )
            if horizontal_overlap and other_y >= y + height:
                split = (y + height + other_y) // 2
                bottoms[index] = min(bottoms[index], split)
                tops[other_index] = max(tops[other_index], split)
    crops = []
    for left, top, right, bottom in zip(lefts, tops, rights, bottoms):
        crops.append((image[top:bottom, left:right], (left, top, right - left, bottom - top)))
    return crops


def _dimension_center(dimension: Any) -> Optional[Tuple[float, float]]:
    bbox = getattr(dimension, "bbox", None)
    if not bbox or len(bbox) != 4:
        return None
    if isinstance(bbox[0], (tuple, list, np.ndarray)):
        return (
            sum(float(point[0]) for point in bbox) / len(bbox),
            sum(float(point[1]) for point in bbox) / len(bbox),
        )
    return ((float(bbox[0]) + float(bbox[2])) / 2.0, (float(bbox[1]) + float(bbox[3])) / 2.0)


@dataclass
class CalibratedFootprint:
    footprint_bbox_px: Dict[str, int]  # {"x": int, "y": int, "width": int, "height": int}
    footprint_polygon_px: List[Tuple[int, int]]
    calibrated_ppm: float
    width_m: float
    length_m: float
    area_m2: float
    ground_truth_width_m: Optional[float] = None
    ground_truth_length_m: Optional[float] = None
    width_error_percent: Optional[float] = None
    length_error_percent: Optional[float] = None
    exterior_wall_segments: List[Tuple[Vector2D, Vector2D]] = field(default_factory=list)
    scale_source: str = "client_confirmed"
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "footprint_bbox_px": self.footprint_bbox_px,
            "calibrated_ppm": round(self.calibrated_ppm, 3),
            "reconstructed_dimensions_m": {
                "width": round(self.width_m, 3),
                "length": round(self.length_m, 3),
                "area_m2": round(self.area_m2, 2),
            },
            "ground_truth_dimensions_m": {
                "width": self.ground_truth_width_m,
                "length": self.ground_truth_length_m,
            },
            "accuracy": {
                "width_error_percent": round(self.width_error_percent, 2) if self.width_error_percent is not None else None,
                "length_error_percent": round(self.length_error_percent, 2) if self.length_error_percent is not None else None,
                "meets_gate_4_target": (
                    self.width_error_percent is not None and self.width_error_percent < 5.0 and
                    self.length_error_percent is not None and self.length_error_percent < 5.0
                ),
            },
            "scale_source": self.scale_source,
            "provenance": self.provenance.to_dict(),
        }


class ArchitecturalScaleCalibrationService(AbstractModelService):
    """Deterministic external footprint calibration and non-circular validation engine."""

    def __init__(self) -> None:
        metadata = ModelMetadata(
            name="scale_calibration",
            version="1.0.0",
            description="External wall perimeter extraction and scale calibration",
            target_hardware="cpu",
            estimated_vram_mb=0.0,
            is_local=True,
        )
        super().__init__(metadata)

    def initialize(self) -> bool:
        self.metadata.state = ServiceState.READY
        return True

    def load(self, device: str = "cpu") -> bool:
        self.metadata.active_device = device
        self.metadata.state = ServiceState.LOADED
        return True

    def unload(self) -> bool:
        self.metadata.state = ServiceState.UNLOADED
        return True

    def health_check(self) -> Dict[str, Any]:
        return {
            "service": self.metadata.name,
            "status": "healthy",
            "state": self.metadata.state.value,
            "active_device": self.metadata.active_device,
        }

    def execute(
        self,
        image_input: np.ndarray,
        ground_truth_width: Optional[float] = None,
        ground_truth_length: Optional[float] = None,
        client_confirmed_dimensions: Optional[Dict[str, float]] = None,
        ocr_dimensions: Optional[List[Any]] = None,
        provided_scale_ppm: Optional[float] = None,
        segmentation_polygons: Optional[List[Any]] = None,
        source_doc: Optional[str] = None,
        visualization_path: Optional[Path | str] = None,
    ) -> CalibratedFootprint:
        """Extracts external wall perimeter and calibrates scale factor with non-circular error calculation."""
        wall_crop, wall_offset = extract_structural_wall_crop(image_input)
        if wall_crop is None or wall_offset is None:
            raise ValueError("No structural wall geometry was detected in the drawing")
        bx, by, bw, bh = wall_offset

        wall_points = cv2.findNonZero(wall_crop)
        hull = cv2.convexHull(wall_points)
        poly_px = [(int(point[0][0] + bx), int(point[0][1] + by)) for point in hull]
        footprint_bbox = {"x": bx, "y": by, "width": bw, "height": bh}

        # 3. Independent Scale Candidate Derivation (Prioritizing In-Drawing OCR Evidence)
        ocr_scale_candidates: List[float] = []
        ocr_confidences: List[float] = []
        external_pairs: List[Tuple[float, float, float]] = []
        external_singles: List[Tuple[float, float]] = []
        box_major, box_minor = max(bw, bh), min(bw, bh)
        box_aspect = box_major / max(box_minor, 1)

        for dim in ocr_dimensions or []:
            raw_txt = str(getattr(dim, "raw_text", dim))
            confidence = float(getattr(dim, "confidence", 0.0))
            center = _dimension_center(dim)
            is_external = center is None or not (
                bx <= center[0] <= bx + bw and by <= center[1] <= by + bh
            )
            pair = None
            if getattr(dim, "secondary_value_metres", None) is not None:
                pair = (
                    float(dim.value_metres),
                    str(getattr(dim, "unit_detected", "m")),
                    float(dim.secondary_value_metres),
                    str(getattr(dim, "secondary_unit_detected", "m")),
                )
            else:
                pair = parse_dimension_pair(raw_txt)

            if pair:
                first, second = float(pair[0]), float(pair[2])
                if first > 0 and second > 0 and is_external:
                    external_pairs.append((first, second, confidence))
                continue

            parsed = parse_dimension(raw_txt)
            if parsed and parsed[0] > 5.0 and is_external:
                external_singles.append((parsed[0], confidence))

        for first, second, confidence in external_pairs:
            major, minor = max(first, second), min(first, second)
            dimension_aspect = major / max(minor, 0.01)
            if major > 5.0 and minor > 2.0 and abs(dimension_aspect / box_aspect - 1.0) <= 0.25:
                ocr_scale_candidates.append(((box_major / major) + (box_minor / minor)) / 2.0)
                ocr_confidences.append(confidence)

        for index, (first, first_confidence) in enumerate(external_singles):
            for second, second_confidence in external_singles[index + 1:]:
                major, minor = max(first, second), min(first, second)
                dimension_aspect = major / max(minor, 0.01)
                if minor > 2.0 and abs(dimension_aspect / box_aspect - 1.0) <= 0.20:
                    ocr_scale_candidates.append(((box_major / major) + (box_minor / minor)) / 2.0)
                    ocr_confidences.append(min(first_confidence, second_confidence))

        local_ppm = None
        local_confidence = None
        used_external_scale = bool(ocr_scale_candidates)
        if not ocr_scale_candidates:
            morphology_ppm = provided_scale_ppm if provided_scale_ppm and provided_scale_ppm > 0 else 85.0
            local_ppm, local_confidence = self._derive_local_room_scale(
                wall_crop,
                wall_offset,
                ocr_dimensions,
                segmentation_polygons,
                morphology_ppm,
            )
            if local_ppm is not None:
                ocr_scale_candidates.append(local_ppm)
                ocr_confidences.append(local_confidence or 0.0)

        if ocr_scale_candidates:
            calibrated_ppm = float(np.median(ocr_scale_candidates))
            scale_source = "ocr_dimension_in_drawing" if used_external_scale else "ocr_local_room_dimension"
            scale_status = VerificationStatus.AI_INFERRED
            scale_method = ExtractionMethod.OCR_DIMENSION
            scale_confidence = float(np.median(ocr_confidences)) if ocr_confidences else 0.0
            if scale_source == "ocr_local_room_dimension":
                scale_notes = f"Scale derived from observed room dimensions and local enclosed components ({bw}x{bh} px footprint)"
            else:
                scale_notes = f"Scale derived from observed external drawing dimensions and structural footprint ({bw}x{bh} px)"
        elif client_confirmed_dimensions and any(k in client_confirmed_dimensions for k in ("w_total", "width")):
            w_nom = float(client_confirmed_dimensions.get("w_total", client_confirmed_dimensions.get("width", 0)))
            l_nom = float(client_confirmed_dimensions.get("l_total", client_confirmed_dimensions.get("length", 0)))
            if w_nom > 0 and l_nom > 0:
                calibrated_ppm = ((bw / w_nom) + (bh / l_nom)) / 2.0
            elif w_nom > 0:
                calibrated_ppm = bw / w_nom
            else:
                calibrated_ppm = 0.0
            if calibrated_ppm <= 0:
                raise ValueError("Client-confirmed dimensions must define a positive scale")
            scale_source = "client_confirmed_dimensions"
            scale_status = VerificationStatus.CLIENT_CONFIRMED
            scale_method = ExtractionMethod.MANUAL_INPUT
            scale_confidence = 1.0
            scale_notes = "Scale derived from client-confirmed building dimensions"
        elif provided_scale_ppm is not None and provided_scale_ppm > 0:
            calibrated_ppm = float(provided_scale_ppm)
            scale_source = "provided_scale_prior"
            scale_status = VerificationStatus.AI_INFERRED
            scale_method = ExtractionMethod.HEURISTIC_RULE
            scale_confidence = 0.35
            scale_notes = "Uncalibrated caller-provided scale prior; no drawing dimension or client confirmation available"
        else:
            raise ValueError("Scale calibration requires drawing dimensions, client-confirmed dimensions, or an explicit scale prior")

        # 4. Isotropic Footprint Reconstruction (Independent Measurement on Both Axes)
        recon_width_m = bw / calibrated_ppm
        recon_length_m = bh / calibrated_ppm
        recon_area_m2 = recon_width_m * recon_length_m

        # 5. Non-Circular Error Calculation against Independent Ground Truth
        w_err = None
        l_err = None
        if ground_truth_width is not None and ground_truth_width > 0:
            w_err = abs(recon_width_m - ground_truth_width) / ground_truth_width * 100.0

        if ground_truth_length is not None and ground_truth_length > 0:
            l_err = abs(recon_length_m - ground_truth_length) / ground_truth_length * 100.0

        # 6. Extract Exterior Wall Segments in Metres
        origin_x_m = bx / calibrated_ppm
        origin_y_m = by / calibrated_ppm
        ext_w_m = bw / calibrated_ppm
        ext_l_m = bh / calibrated_ppm

        exterior_segments = [
            (Vector2D(origin_x_m, origin_y_m), Vector2D(origin_x_m + ext_w_m, origin_y_m)),  # Top
            (Vector2D(origin_x_m + ext_w_m, origin_y_m), Vector2D(origin_x_m + ext_w_m, origin_y_m + ext_l_m)),  # Right
            (Vector2D(origin_x_m + ext_w_m, origin_y_m + ext_l_m), Vector2D(origin_x_m, origin_y_m + ext_l_m)),  # Bottom
            (Vector2D(origin_x_m, origin_y_m + ext_l_m), Vector2D(origin_x_m, origin_y_m)),  # Left
        ]

        result = CalibratedFootprint(
            footprint_bbox_px=footprint_bbox,
            footprint_polygon_px=poly_px,
            calibrated_ppm=calibrated_ppm,
            width_m=recon_width_m,
            length_m=recon_length_m,
            area_m2=recon_area_m2,
            ground_truth_width_m=ground_truth_width,
            ground_truth_length_m=ground_truth_length,
            width_error_percent=w_err,
            length_error_percent=l_err,
            exterior_wall_segments=exterior_segments,
            scale_source=scale_source,
            provenance=ProvenanceRecord(
                status=scale_status,
                method=scale_method,
                source_document=source_doc,
                confidence=scale_confidence,
                notes=scale_notes,
            ),
        )

        # 7. Generate Visual Overlay
        if visualization_path:
            self._render_overlay(image_input, result, visualization_path)

        logger.info(
            "Calibrated Footprint: %s -> %.2fm x %.2fm (Scale: %.2f px/m, W-Err: %s%%, L-Err: %s%%)",
            source_doc,
            recon_width_m,
            recon_length_m,
            calibrated_ppm,
            f"{w_err:.2f}" if w_err is not None else "N/A",
            f"{l_err:.2f}" if l_err is not None else "N/A",
        )
        return result

    def _derive_local_room_scale(
        self,
        wall_crop: np.ndarray,
        wall_offset: Tuple[int, int, int, int],
        ocr_dimensions: Optional[List[Any]],
        segmentation_polygons: Optional[List[Any]],
        morphology_ppm: float,
    ) -> Tuple[Optional[float], Optional[float]]:
        bx, by, _, _ = wall_offset
        sealed_walls = wall_crop.copy()
        for polygon in segmentation_polygons or []:
            if getattr(polygon, "class_name", None) != "door":
                continue
            points = getattr(polygon, "polygon", None)
            if not points or len(points) < 3:
                continue
            local_points = np.array(
                [[round(float(x) - bx), round(float(y) - by)] for x, y in points],
                dtype=np.int32,
            )
            cv2.fillPoly(sealed_walls, [local_points], 255)

        horizontal_radius = max(4, round(1.0 * morphology_ppm))
        vertical_radius = max(4, round(0.45 * morphology_ppm))
        closed_walls = cv2.morphologyEx(
            sealed_walls, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        )
        closed_walls = cv2.morphologyEx(
            closed_walls, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (horizontal_radius, 1))
        )
        closed_walls = cv2.morphologyEx(
            closed_walls, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, vertical_radius))
        )

        inv_spaces = cv2.bitwise_not(closed_walls)
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(inv_spaces, connectivity=8)
        h, w = labels.shape
        border_mask = np.zeros((h, w), dtype=bool)
        border_mask[:3, :] = True
        border_mask[h - 3:, :] = True
        border_mask[:, :3] = True
        border_mask[:, w - 3:] = True
        border_labels = set(np.unique(labels[border_mask]).tolist())

        candidates: List[float] = []
        confidences: List[float] = []
        search_radius = max(6, round(0.15 * morphology_ppm))
        for dim in ocr_dimensions or []:
            pair = None
            if getattr(dim, "secondary_value_metres", None) is not None:
                pair = (
                    float(dim.value_metres),
                    float(dim.secondary_value_metres),
                )
            else:
                parsed_pair = parse_dimension_pair(str(getattr(dim, "raw_text", dim)))
                if parsed_pair:
                    pair = (parsed_pair[0], parsed_pair[2])
            center = _dimension_center(dim)
            if not pair or center is None:
                continue
            first, second = pair
            if first <= 0 or second <= 0:
                continue
            cx, cy = center[0] - bx, center[1] - by
            if not (0 <= cx < w and 0 <= cy < h):
                continue

            px, py = int(round(cx)), int(round(cy))
            label = int(labels[py, px])
            if label == 0 or label in border_labels:
                nearby_labels = []
                for dy in range(-search_radius, search_radius + 1, 3):
                    for dx in range(-search_radius, search_radius + 1, 3):
                        xx, yy = px + dx, py + dy
                        if 0 <= xx < w and 0 <= yy < h:
                            nearby = int(labels[yy, xx])
                            if nearby and nearby not in border_labels:
                                nearby_labels.append(nearby)
                if not nearby_labels:
                    continue
                label = max(set(nearby_labels), key=lambda item: stats[item, cv2.CC_STAT_AREA])

            component_width = int(stats[label, cv2.CC_STAT_WIDTH])
            component_height = int(stats[label, cv2.CC_STAT_HEIGHT])
            if component_width <= 8 or component_height <= 8:
                continue
            expected_aspect = first / second
            direct_error = abs((component_width / component_height) / expected_aspect - 1.0)
            swapped_error = abs((component_height / component_width) / expected_aspect - 1.0)
            if min(direct_error, swapped_error) > 0.25:
                continue
            if direct_error <= swapped_error:
                ppm = (component_width / first + component_height / second) / 2.0
            else:
                ppm = (component_height / first + component_width / second) / 2.0
            if ppm > 0:
                candidates.append(ppm)
                confidences.append(float(getattr(dim, "confidence", 0.0)))

        if not candidates:
            return None, None
        return float(np.median(candidates)), float(np.median(confidences))

    def _render_overlay(
        self,
        image: np.ndarray,
        result: CalibratedFootprint,
        out_path: Path | str,
    ) -> None:
        """Renders calibrated footprint overlay with dimension callouts."""
        vis = image.copy()
        out_p = Path(out_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)

        bx = result.footprint_bbox_px["x"]
        by = result.footprint_bbox_px["y"]
        bw = result.footprint_bbox_px["width"]
        bh = result.footprint_bbox_px["height"]

        # Draw external perimeter box (green)
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), (0, 220, 0), 3)

        # Dimension text
        w_text = f"Calibrated Width: {result.width_m:.2f}m"
        l_text = f"Calibrated Length: {result.length_m:.2f}m"
        if result.width_error_percent is not None:
            w_text += f" (Err: {result.width_error_percent:.1f}%)"
        if result.length_error_percent is not None:
            l_text += f" (Err: {result.length_error_percent:.1f}%)"

        cv2.putText(vis, w_text, (bx, max(30, by - 15)), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 180, 0), 2)
        cv2.putText(vis, l_text, (min(vis.shape[1] - 350, bx + bw + 15), by + bh // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 180, 0), 2)

        cv2.imwrite(str(out_p), vis)
        logger.info("Saved footprint overlay visualization to: %s", out_p)
