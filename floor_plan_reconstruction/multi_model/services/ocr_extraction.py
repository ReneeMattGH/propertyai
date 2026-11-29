"""Model 02: Architectural OCR and Dimension Extraction Service.

Extracts text, numerical dimensions, and architectural annotations from drawings.
Includes mathematically defensible Topological Spatial Association:
- Associates dimension text to wall segments ONLY when perpendicularly and collinearly validated.
- Rejects naive nearest-wall guessing.
- Normalizes all dimension strings (mm, cm, m, ft, in) to metric metres.
- Enforces strict provenance tracking.
"""

from __future__ import annotations
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from ..representation.models import Vector2D, Wall
from ..representation.provenance import ExtractionMethod, ProvenanceRecord, VerificationStatus
from .base import AbstractModelService, ModelMetadata, ServiceState

logger = logging.getLogger("multi_model.services.ocr_extraction")

_METRIC_NUMBER = r"\d+(?:[.,]\d+)?"
_METRIC_PAIR_PATTERN = re.compile(
    rf"^\s*({_METRIC_NUMBER})\s*(mm|cm|m)?\s*(?:[xX*×]\s*|\s+|(?<=[A-Za-z])(?=\d))({_METRIC_NUMBER})\s*(mm|cm|m)?\s*$",
    re.IGNORECASE,
)
_METRIC_PATTERN = re.compile(rf"^\s*({_METRIC_NUMBER})\s*(mm|cm|m)?\s*$", re.IGNORECASE)
_IMPERIAL_PAIR_PATTERN = re.compile(
    r"^\s*(\d+)\s*['’]\s*-?\s*(\d+(?:[.,]\d+)?)?\s*[\"”]?\s*"
    r"(?:[xX*×]\s*|\s+)\s*(\d+)\s*['’]?\s*-?\s*(\d+(?:[.,]\d+)?)?\s*[\"”]?\s*$",
    re.IGNORECASE,
)
_IMPERIAL_PAIR_SEARCH_PATTERN = re.compile(
    r"(\d+)\s*['’]\s*-?\s*(\d+(?:[.,]\d+)?)?\s*[\"”]?\s*"
    r"(?:[xX*×]\s*|\s+)\s*(\d+)\s*['’]?\s*-?\s*(\d+(?:[.,]\d+)?)?\s*[\"”]?",
    re.IGNORECASE,
)
_IMPERIAL_PATTERN = re.compile(r"^\s*(\d+)\s*['’]\s*-?\s*(\d+(?:[.,]\d+)?)\s*[\"”]?\s*$", re.IGNORECASE)
_FEET_PATTERN = re.compile(r"^\s*(\d+)\s*['’]\s*$", re.IGNORECASE)
_METRIC_PAIR_SEARCH_PATTERN = re.compile(
    rf"({_METRIC_NUMBER})\s*(mm|cm|m)\s*[xX*×]\s*({_METRIC_NUMBER})\s*(mm|cm|m)?",
    re.IGNORECASE,
)


def _metric_to_metres(value: float, unit: Optional[str]) -> Optional[Tuple[float, str]]:
    normalized_unit = (unit or "").lower()
    if normalized_unit == "mm":
        return value / 1000.0, "mm"
    if normalized_unit == "cm":
        return value / 100.0, "cm"
    if normalized_unit == "m":
        return value, "m"
    if value > 500:
        return value / 1000.0, "mm (inferred)"
    if 0.5 <= value <= 30.0:
        return value, "m (inferred)"
    if 30.0 < value <= 500.0:
        return value / 100.0, "cm (inferred)"
    return None


def parse_dimension_pair(text: str) -> Optional[Tuple[float, str, float, str]]:
    clean = text.strip().replace(",", ".").lstrip(":;|[]()")
    if _IMPERIAL_PATTERN.match(clean) or _FEET_PATTERN.match(clean) or _METRIC_PATTERN.match(clean):
        return None

    imperial = _IMPERIAL_PAIR_PATTERN.match(clean) or _IMPERIAL_PAIR_SEARCH_PATTERN.search(clean)
    if imperial:
        first = float(imperial.group(1)) * 0.3048 + float(imperial.group(2) or 0.0) * 0.0254
        second = float(imperial.group(3)) * 0.3048 + float(imperial.group(4) or 0.0) * 0.0254
        return first, "ft_in", second, "ft_in"

    metric = _METRIC_PAIR_PATTERN.match(clean) or _METRIC_PAIR_SEARCH_PATTERN.search(clean)
    if not metric:
        return None

    first_unit = (metric.group(2) or "").lower() or None
    second_unit = (metric.group(4) or "").lower() or None
    inherited_unit = first_unit or second_unit
    first = _metric_to_metres(float(metric.group(1)), first_unit or inherited_unit)
    second = _metric_to_metres(float(metric.group(3)), second_unit or inherited_unit)
    if first is None or second is None:
        return None
    return first[0], first[1], second[0], second[1]


def parse_dimension(text: str) -> Optional[Tuple[float, str]]:
    clean = text.strip().replace(",", ".").lstrip(":;|[]()")

    imperial = _IMPERIAL_PATTERN.match(clean)
    if imperial:
        feet = float(imperial.group(1))
        inches = float(imperial.group(2))
        return feet * 0.3048 + inches * 0.0254, "ft_in"

    feet = _FEET_PATTERN.match(clean)
    if feet:
        return float(feet.group(1)) * 0.3048, "ft"

    metric = _METRIC_PATTERN.match(clean)
    if metric:
        return _metric_to_metres(float(metric.group(1)), metric.group(2))

    pair = parse_dimension_pair(clean)
    if pair:
        return pair[0], pair[1]
    return None


@dataclass
class RawOCRText:
    text: str
    confidence: float
    bbox: List[Tuple[float, float]]  # [(x1,y1), (x2,y2), (x3,y3), (x4,y4)]
    angle_degrees: float = 0.0


@dataclass
class ExtractedDimension:
    raw_text: str
    value_metres: float
    unit_detected: str
    confidence: float
    bbox: List[Tuple[float, float]]
    associated_wall_id: Optional[str] = None
    association_confidence: float = 0.0
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)
    secondary_value_metres: Optional[float] = None
    secondary_unit_detected: Optional[str] = None


class ArchitecturalOCRExtractionService(AbstractModelService):
    """Architectural OCR service with topological dimension-to-wall spatial association."""

    METRIC_PATTERN = _METRIC_PATTERN
    PAIR_PATTERN = _METRIC_PAIR_PATTERN
    IMPERIAL_PATTERN = _IMPERIAL_PATTERN
    FRACTION_IMPERIAL = _FEET_PATTERN

    def __init__(self) -> None:
        metadata = ModelMetadata(
            name="ocr_extraction",
            version="1.0.0",
            description="Architectural OCR with genuine PaddleOCR and topological collinear dimension-to-wall spatial association",
            target_hardware="rtx_4050_or_cpu",
            estimated_vram_mb=800.0,
            is_local=True,
        )
        super().__init__(metadata)
        self.ocr_engine = None
        self.last_raw_texts: List[RawOCRText] = []

    def initialize(self) -> bool:
        self.metadata.state = ServiceState.READY
        return True

    def load(self, device: str = "cpu") -> bool:
        self.metadata.active_device = device
        try:
            import os
            os.environ["FLAGS_enable_pir_api"] = "0"
            os.environ["FLAGS_use_onednn"] = "0"
            from paddleocr import PaddleOCR
            self.ocr_engine = PaddleOCR(
                lang="en",
                ocr_version="PP-OCRv4",
                enable_mkldnn=False,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
            )
            logger.info("Real PaddleOCR engine loaded successfully on %s", device)
        except Exception as e:
            self.ocr_engine = None
            self.metadata.state = ServiceState.ERROR
            logger.error("Could not load PaddleOCR: %s", e)
            return False

        self.metadata.state = ServiceState.LOADED
        return True

    def unload(self) -> bool:
        self.ocr_engine = None
        self.metadata.state = ServiceState.UNLOADED
        return True

    def normalize_dimension_pair(self, text: str) -> Optional[Tuple[float, str, float, str]]:
        return parse_dimension_pair(text)

    def normalize_dimension(self, text: str) -> Optional[Tuple[float, str]]:
        """Parses a dimension string and normalizes to metres."""
        return parse_dimension(text)

    def execute(
        self,
        image_input: Any,
        candidate_walls: Optional[List[Wall]] = None,
        scale_pixels_per_metre: Optional[float] = None,
        source_doc: Optional[str] = None,
    ) -> List[ExtractedDimension]:
        """Runs OCR extraction and performs topological spatial association against candidate walls."""
        # 1. Extract raw text elements (mock / real engine)
        raw_texts = self._detect_text_boxes(image_input)
        self.last_raw_texts = list(raw_texts)

        extracted_dimensions: List[ExtractedDimension] = []

        for item in raw_texts:
            pair = self.normalize_dimension_pair(item.text)
            norm = pair[:2] if pair else self.normalize_dimension(item.text)
            if norm is None:
                continue

            val_m, unit = norm
            secondary_m = pair[2] if pair else None
            secondary_unit = pair[3] if pair else None
            values = [val_m] + ([secondary_m] if secondary_m is not None else [])
            # Plausibility filter for architectural dimensions: 0.2m to 50m
            if any(not (0.2 <= value <= 50.0) for value in values):
                continue
            if "inferred" in unit and re.fullmatch(r"\d+(?:[.,]\d+)?", item.text.strip()) and item.confidence < 0.80:
                continue

            dim = ExtractedDimension(
                raw_text=item.text,
                value_metres=val_m,
                unit_detected=unit,
                confidence=item.confidence,
                bbox=item.bbox,
                provenance=ProvenanceRecord(
                    status=VerificationStatus.AI_INFERRED,
                    method=ExtractionMethod.OCR_DIMENSION,
                    source_document=source_doc,
                    confidence=item.confidence,
                    notes=f"Parsed '{item.text}' as {val_m:.3f}m ({unit})",
                ),
                secondary_value_metres=secondary_m,
                secondary_unit_detected=secondary_unit,
            )

            # 2. Topological Spatial Association to Walls
            if candidate_walls and scale_pixels_per_metre and scale_pixels_per_metre > 0:
                self._associate_dimension_to_wall(dim, candidate_walls, scale_pixels_per_metre)

            extracted_dimensions.append(dim)

        return extracted_dimensions

    def _associate_dimension_to_wall(
        self,
        dim: ExtractedDimension,
        walls: List[Wall],
        ppm: float,
        max_perpendicular_dist_m: float = 1.2,
        length_tolerance_ratio: float = 0.15,
    ) -> None:
        """Topological spatial association:

        Only associates if:
        1. Text center perpendicularly projects onto the wall segment (between start and end).
        2. Perpendicular distance is within architectural dimension line threshold.
        3. Text orientation angle aligns with wall direction (parallel).
        4. Extracted dimension matches candidate wall length within length_tolerance_ratio.
        """
        # Calculate text center in metres
        pts = dim.bbox
        center_px_x = sum(p[0] for p in pts) / len(pts)
        center_px_y = sum(p[1] for p in pts) / len(pts)
        tx_m = center_px_x / ppm
        ty_m = center_px_y / ppm

        # Compute text baseline angle
        dx_txt = pts[1][0] - pts[0][0]
        dy_txt = pts[1][1] - pts[0][1]
        text_angle = math.degrees(math.atan2(dy_txt, dx_txt)) % 180

        best_wall_id: Optional[str] = None
        best_score = 0.0

        for wall in walls:
            w_start = (wall.start.x, wall.start.y)
            w_end = (wall.end.x, wall.end.y)
            w_len = wall.length

            if w_len < 0.1:
                continue

            # Wall vector and angle
            w_dx = w_end[0] - w_start[0]
            w_dy = w_end[1] - w_start[1]
            wall_angle = math.degrees(math.atan2(w_dy, w_dx)) % 180

            # Angle difference (accounting for modulo 180)
            angle_diff = min(abs(text_angle - wall_angle), 180 - abs(text_angle - wall_angle))
            if angle_diff > 25.0:  # Must be collinear/parallel
                continue

            # Perpendicular projection of text center (tx_m, ty_m) onto line segment
            t = ((tx_m - w_start[0]) * w_dx + (ty_m - w_start[1]) * w_dy) / (w_len * w_len)
            # Must project strictly within the segment extent
            if not (-0.05 <= t <= 1.05):
                continue

            # Closest projected point on the line segment
            proj_x = w_start[0] + t * w_dx
            proj_y = w_start[1] + t * w_dy
            perp_dist = math.hypot(tx_m - proj_x, ty_m - proj_y)

            if perp_dist > max_perpendicular_dist_m:
                continue

            # Check dimension value similarity to wall physical length
            len_diff_ratio = abs(dim.value_metres - w_len) / max(w_len, 0.01)
            if len_diff_ratio > length_tolerance_ratio:
                # Dim text does not match this wall length
                continue

            # Score based on distance and dimension match
            score = (1.0 - (perp_dist / max_perpendicular_dist_m)) * 0.4 + (1.0 - len_diff_ratio) * 0.6
            if score > best_score:
                best_score = score
                best_wall_id = wall.id

        if best_wall_id and best_score >= 0.5:
            dim.associated_wall_id = best_wall_id
            dim.association_confidence = round(best_score, 4)
            logger.debug(
                "Associated dimension %.2fm with wall %s (confidence=%.2f)",
                dim.value_metres,
                best_wall_id,
                best_score,
            )

    @staticmethod
    def _read_image(image_input: Any) -> np.ndarray:
        if isinstance(image_input, (str, Path)):
            image = cv2.imdecode(np.fromfile(str(image_input), dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError(f"Could not read image: {image_input}")
        elif isinstance(image_input, np.ndarray):
            image = image_input.copy()
        else:
            raise TypeError("OCR input must be an image path or numpy array")

        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        elif image.shape[2] == 4:
            image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        return image

    @staticmethod
    def _parse_ocr_results(results: Any) -> List[RawOCRText]:
        detected: List[RawOCRText] = []
        for page in results or []:
            if isinstance(page, dict) and "rec_texts" in page:
                entries = [
                    (poly, (text, score))
                    for text, score, poly in zip(
                        page.get("rec_texts", []),
                        page.get("rec_scores", []),
                        page.get("dt_polys", []),
                    )
                ]
            elif isinstance(page, list):
                entries = page
            else:
                continue

            for item in entries:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    continue
                poly, recognition = item
                if not isinstance(recognition, (list, tuple)) or len(recognition) < 2:
                    continue
                text, score = recognition[0], recognition[1]
                pts = [(float(point[0]), float(point[1])) for point in poly]
                if len(pts) < 2:
                    continue
                dx = pts[1][0] - pts[0][0]
                dy = pts[1][1] - pts[0][1]
                angle = math.degrees(math.atan2(dy, dx)) % 180
                detected.append(RawOCRText(text=str(text), confidence=float(score), bbox=pts, angle_degrees=angle))
        return detected

    def _detect_text_boxes(self, image_input: Any) -> List[RawOCRText]:
        """Runs full-image OCR plus upscaled edge passes for small dimension annotations."""
        if self.ocr_engine is None:
            raise RuntimeError("PaddleOCR is not loaded")

        image = self._read_image(image_input)
        height, width = image.shape[:2]
        passes = [(image, 0, 0, 1.0)]
        edge_depth = 0.30
        top_end = max(1, int(height * edge_depth))
        bottom_start = min(height - 1, int(height * (1.0 - edge_depth)))
        left_end = max(1, int(width * edge_depth))
        right_start = min(width - 1, int(width * (1.0 - edge_depth)))
        regions = [
            (image[:top_end, :], 0, 0),
            (image[bottom_start:, :], 0, bottom_start),
            (image[:, :left_end], 0, 0),
            (image[:, right_start:], right_start, 0),
        ]
        for region, offset_x, offset_y in regions:
            scale = 3.0
            resized = cv2.resize(
                region,
                (max(1, round(region.shape[1] * scale)), max(1, round(region.shape[0] * scale))),
                interpolation=cv2.INTER_CUBIC,
            )
            passes.append((resized, offset_x, offset_y, scale))

        detected: List[RawOCRText] = []
        for pass_image, offset_x, offset_y, scale in passes:
            try:
                results = self.ocr_engine.ocr(pass_image)
            except Exception as e:
                logger.warning("PaddleOCR inference failed for one image pass: %s", e)
                continue

            for item in self._parse_ocr_results(results):
                item.bbox = [
                    (round(x / scale + offset_x, 2), round(y / scale + offset_y, 2))
                    for x, y in item.bbox
                ]
                normalized_text = re.sub(r"\s+", "", item.text).casefold()
                center_x = sum(point[0] for point in item.bbox) / len(item.bbox)
                center_y = sum(point[1] for point in item.bbox) / len(item.bbox)
                duplicate_index = None
                for index, existing in enumerate(detected):
                    existing_text = re.sub(r"\s+", "", existing.text).casefold()
                    existing_x = sum(point[0] for point in existing.bbox) / len(existing.bbox)
                    existing_y = sum(point[1] for point in existing.bbox) / len(existing.bbox)
                    if normalized_text == existing_text and math.hypot(center_x - existing_x, center_y - existing_y) <= 20.0:
                        duplicate_index = index
                        break
                if duplicate_index is None:
                    detected.append(item)
                elif item.confidence > detected[duplicate_index].confidence:
                    detected[duplicate_index] = item

        logger.info("PaddleOCR detected %d unique text regions on drawing", len(detected))
        return detected

    def health_check(self) -> Dict[str, Any]:
        return {
            "service": self.metadata.name,
            "status": "healthy" if self.ocr_engine is not None else "unhealthy",
            "state": self.metadata.state.value,
            "active_device": self.metadata.active_device,
        }
