"""
Floor plan parser.

Pipeline:
  1. Load and validate the plan image (PDF rasterisation is optional).
  2. Select a wall mask that separates structural line work from floors and
     furniture, trying Otsu/adaptive thresholds in both polarities.
  3. Extract axis-aligned wall bands with run-length analysis, then scan each
     wall line for intervals and gaps. Gaps are classified as drawing noise,
     doorways, windows or open passages.
  4. Seal only plausible door/window gaps (plus tiny raster gaps), segment
     rooms from the resulting barrier, and retry with stronger closure if a
     drawing still leaks.
  5. Detect door swing arcs to distinguish doors from windows where possible.
  6. Estimate scale from user-supplied dimensions or from typical room sizes.

Slightly rotated scans are straightened from their dominant wall angle before
line extraction; only axis-aligned walls are reconstructed, and diagonal walls
are reported as a limitation. All outputs are plain dicts so they can be
persisted as JSON. Every stage writes intermediate images so a failed parse is
inspectable.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

MIN_IMAGE_SIDE = 250
MAX_IMAGE_SIDE = 5000
MIN_WALL_PIXEL_RATIO = 0.002
MAX_WALL_PIXEL_RATIO = 0.65
DEFAULT_HOUSE_WIDTH_M = 12.0
DEFAULT_ROOM_MIN_SIDE_M = 3.2
MIN_DOOR_M = 0.45
MAX_DOOR_M = 2.2
# Residential leaf doors are drawn at roughly this width; the median drawn door
# is a far steadier scale anchor than the mix of room sizes on a sheet.
REFERENCE_DOOR_WIDTH_M = 0.86
# Drawn wall strokes are masonry: partitions are about 0.10 m and exterior
# walls about 0.30 m. A candidate scale that turns the drawn stroke into a
# thicker wall than this is physically impossible, which lets the parser
# reject room-size estimates that drift several times off the sheet.
REFERENCE_WALL_THICKNESS_M = 0.19
MIN_WALL_THICKNESS_M = 0.06
MAX_WALL_THICKNESS_M = 0.36
# Below this stroke the mask is tracing the wall's edge line rather than its
# poché, so it cannot anchor the scale; it is only used when the mask actually
# carries the full wall band.
MIN_STROKE_SCALE_PX = 6.0
# Gaps wider than a doorway are open passages, not walls. Sealing them turns
# furniture outlines and dashed annotation into phantom room divisions.
MAX_SEALED_GAP_M = 1.8
# A doorway separates two substantial wall runs. When both flanks are short the
# gap is between fixtures, arcs or leaves that happened to line up, and sealing
# it invents a partition. Drawing gaps (a few pixels) still seal unconditionally.
MIN_SEAL_FLANK_RATIO = 0.08
DOOR_ARC_THRESHOLD = 0.30
MIN_USABLE_ROOM_AREA_M2 = 0.55
MIN_USABLE_ROOM_SIDE_M = 0.45
MAX_SKEW_ANGLE_DEG = 20.0
MIN_SKEW_ANGLE_DEG = 1.0
MIN_SKEW_SUPPORT = 0.35


def _merge_duplicate_openings(entries: List[Dict]) -> List[Dict]:
    """Collapse detections of one opening that landed on both faces of a wall.

    Thick walls are drawn as two parallel lines, so a single doorway can be
    reported once per face. Left alone, the duplicate reserves a second
    furniture-clearance zone and doubles the room's doorway count, which makes
    small rooms impossible to furnish.
    """
    kept: List[Dict] = []
    for entry in entries:
        orientation = entry.get("orientation")
        center = entry.get("center_px") or [0.0, 0.0]
        width = float(entry.get("width_px") or 0.0)
        axis = 0 if orientation == "horizontal" else 1
        low = float(center[axis]) - width / 2.0
        high = float(center[axis]) + width / 2.0
        rooms = sorted(rid for rid in (entry.get("rooms") or []) if rid is not None)
        match = None
        match_span = None
        for existing in kept:
            if existing.get("orientation") != orientation:
                continue
            other_rooms = sorted(
                rid for rid in (existing.get("rooms") or []) if rid is not None
            )
            if rooms != other_rooms:
                continue
            other_center = existing.get("center_px") or [0.0, 0.0]
            other_width = float(existing.get("width_px") or 0.0)
            other_low = float(other_center[axis]) - other_width / 2.0
            other_high = float(other_center[axis]) + other_width / 2.0
            overlap = min(high, other_high) - max(low, other_low)
            if overlap >= max(1.0, 0.6 * min(width, other_width)):
                match = existing
                match_span = (other_low, other_high)
                break
        if match is None:
            kept.append(entry)
            continue

        def support(item: Dict) -> float:
            return max(
                float(item.get("arc_support") or 0.0),
                float(item.get("leaf_support") or 0.0),
            )

        if support(entry) > support(match):
            kept[kept.index(match)] = entry
    return kept

# Confidence attached to each way the metric scale can be established. These
# are evidence weights, not probabilities of plan correctness.
SCALE_CONFIDENCE = {
    "provided_dimensions": 0.97,
    "estimated_from_dimensions": 0.85,
    "estimated_from_labels": 0.75,
    "estimated_from_wall_thickness": 0.6,
    "estimated_from_rooms": 0.55,
    "estimated_from_footprint": 0.35,
}


class FloorPlanParseError(Exception):
    pass


def _load_rgb_image(path: Path) -> Image.Image:
    with Image.open(path) as im:
        im.load()
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            background = Image.new("RGBA", im.size, (255, 255, 255, 255))
            im = Image.alpha_composite(background, im)
        return im.convert("RGB")


def _rasterize_pdf(path: Path, job_id: str, page_index: int = 0, dpi: int = 150) -> Path:
    target = path.parent / f"{path.stem}_page{page_index + 1}.png"
    if target.exists():
        return target
    try:
        from pdf2image import convert_from_path

        pages = convert_from_path(
            str(path), dpi=dpi, first_page=page_index + 1, last_page=page_index + 1
        )
        if pages:
            pages[0].save(target)
            return target
    except Exception:
        pass
    try:
        import pymupdf

        with pymupdf.open(str(path)) as document:
            if page_index >= document.page_count:
                raise FloorPlanParseError("The PDF contains no pages")
            pixmap = document[page_index].get_pixmap(dpi=dpi)
            pixmap.save(str(target))
            return target
    except FloorPlanParseError:
        raise
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise FloorPlanParseError(
            "PDF floor plans require PyMuPDF or pdf2image with poppler. "
            "Export the plan as PNG/JPG instead."
        ) from exc
    except Exception as exc:
        raise FloorPlanParseError(
            f"Could not rasterise the PDF floor plan. Details: {exc}"
        ) from exc


def pdf_page_count(path: Path) -> int:
    try:
        import pymupdf

        with pymupdf.open(str(path)) as document:
            return document.page_count
    except Exception:
        return 1


_LABEL_RE = re.compile(
    r"(?P<name>[A-Za-z][A-Za-z &.'/-]{1,40}?)\s*"
    r"(?P<fw>\d+)\s*'\s*(?P<fi>\d+)?\s*[\"”]?\s*[Xx×]\s*"
    r"(?P<hw>\d+)\s*'\s*(?P<hi>\d+)?\s*[\"”]?"
)

_DIM_ONLY_RE = re.compile(r"^\s*(?P<feet>\d+)\s*'\s*[-\s]?\s*(?P<inch>\d+)?\s*[\"”]?\s*$")


def _feet_inches_to_m(feet: str, inches: Optional[str]) -> float:
    return (float(feet) + float(inches or 0) / 12.0) * 0.3048


def extract_pdf_plan_labels(path: Path, page_index: int = 0) -> Dict:
    """Read room labels with printed dimensions from a vector PDF plan.

    CAD floor plans keep their labels in the text layer, e.g.
    ``MASTER BED 17'0"X16'0"``.  Returning them lets the parser anchor scale to
    real printed sizes and name/type rooms instead of guessing from geometry.
    """
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - environment dependent
        return {"labels": [], "overall_dims": [], "page_size_pt": None}
    try:
        with pymupdf.open(str(path)) as document:
            if page_index >= document.page_count:
                return {"labels": [], "page_size_pt": None}
            page = document[page_index]
            rect = page.rect
            labels: List[Dict] = []
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") != 0:
                    continue
                # A block can hold two labels side by side (two small rooms in a
                # row), so each match is located from the lines that actually
                # carry its name and dimensions rather than the whole block.
                # Using the block centre would put both labels on the wall
                # between the rooms, and both would be assigned to whichever
                # larger room happens to enclose that point.
                line_bounds: List[Tuple[int, int, Tuple]] = []
                pieces: List[str] = []
                cursor = 0
                for line in block["lines"]:
                    text = "".join(span["text"] for span in line["spans"])
                    line_bounds.append((cursor, cursor + len(text), line["bbox"]))
                    pieces.append(text)
                    cursor += len(text) + 1
                text = "\n".join(pieces)
                for match in _LABEL_RE.finditer(text):
                    width_m = _feet_inches_to_m(match.group("fw"), match.group("fi"))
                    height_m = _feet_inches_to_m(match.group("hw"), match.group("hi"))
                    if not (0.5 <= width_m <= 40 and 0.5 <= height_m <= 40):
                        continue
                    covered = [
                        bbox
                        for start, end, bbox in line_bounds
                        if start < match.end() and end > match.start()
                    ]
                    if covered:
                        x0 = min(bbox[0] for bbox in covered)
                        y0 = min(bbox[1] for bbox in covered)
                        x1 = max(bbox[2] for bbox in covered)
                        y1 = max(bbox[3] for bbox in covered)
                    else:
                        x0, y0, x1, y1 = block["bbox"]
                    labels.append(
                        {
                            "name": " ".join(match.group("name").split()),
                            "width_m": round(width_m, 3),
                            "height_m": round(height_m, 3),
                            "center_pt": [round((x0 + x1) / 2.0, 2), round((y0 + y1) / 2.0, 2)],
                        }
                    )
            overall_dims: List[Dict] = []
            for x0, y0, x1, y1, word, *_rest in page.get_text("words"):
                match = _DIM_ONLY_RE.match(word)
                if not match:
                    continue
                value_m = _feet_inches_to_m(match.group("feet"), match.group("inch"))
                if not (2.0 <= value_m <= 100.0):
                    continue
                overall_dims.append(
                    {
                        "value_m": round(value_m, 3),
                        "axis": "h" if (x1 - x0) >= (y1 - y0) else "v",
                        "center_pt": [round((x0 + x1) / 2.0, 2), round((y0 + y1) / 2.0, 2)],
                    }
                )
            # Some CAD exports split ``41'-6"`` across several text runs, so the
            # word scan sees ``41'`` and ``6"`` separately and the overall
            # dimension is lost. Re-scan whole text lines to recover it.
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") != 0:
                    continue
                for line in block["lines"]:
                    text = "".join(span["text"] for span in line["spans"]).strip()
                    match = _DIM_ONLY_RE.match(text)
                    if not match:
                        continue
                    value_m = _feet_inches_to_m(match.group("feet"), match.group("inch"))
                    if not (2.0 <= value_m <= 100.0):
                        continue
                    bx0, by0, bx1, by1 = line["bbox"]
                    overall_dims.append(
                        {
                            "value_m": round(value_m, 3),
                            "axis": "h" if (bx1 - bx0) >= (by1 - by0) else "v",
                            "center_pt": [
                                round((bx0 + bx1) / 2.0, 2),
                                round((by0 + by1) / 2.0, 2),
                            ],
                        }
                    )
            return {
                "labels": labels,
                "overall_dims": overall_dims,
                "page_size_pt": [round(rect.width, 2), round(rect.height, 2)],
            }
    except Exception:
        return {"labels": [], "overall_dims": [], "page_size_pt": None}


def label_room_type(name: str) -> Optional[str]:
    lowered = name.lower()
    rules = (
        ("pooja", ("pooja", "puja", "prayer", "mandir", "mandapam")),
        ("gym", ("gym", "gymnasium", "workout", "fitness")),
        ("kitchen", ("kitchen", "pantry")),
        ("bathroom", ("toilet", "bath", "wc", "washroom")),
        ("bedroom", ("bed", "bedroom")),
        ("dining_room", ("dining",)),
        ("living_room", ("living", "lounge", "family", "hall")),
        ("entrance", ("portico", "porch", "foyer", "entrance", "verandah", "veranda")),
        ("balcony", ("balcony", "terrace")),
        ("hallway", ("stair", "corridor", "passage", "lobby", "dress")),
    )
    for room_type, keywords in rules:
        if any(keyword in lowered for keyword in keywords):
            return room_type
    return None


def _run_lengths(mask: np.ndarray) -> np.ndarray:
    """Total length of the horizontal foreground run containing each pixel."""
    out = np.zeros(mask.shape, dtype=np.int32)
    for y in range(mask.shape[0]):
        row = mask[y] > 0
        if not row.any():
            continue
        changes = np.flatnonzero(np.diff(np.concatenate(([False], row, [False]))))
        for start, end in zip(changes[::2], changes[1::2]):
            out[y, start:end] = end - start
    return out


def _clean_specks(binary: np.ndarray, min_area: int) -> np.ndarray:
    _, labels, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
    keep = stats[:, cv2.CC_STAT_AREA] >= min_area
    # Label 0 is the background and is never part of the ink mask.
    keep[0] = False
    return np.where(keep[labels], 255, 0).astype(binary.dtype)


class ImprovedFloorPlanParser:
    """Extract rooms, walls, doorways, windows and scale from a floor plan image."""

    def check_opencv(self) -> bool:
        try:
            import cv2  # noqa: F401

            return True
        except ImportError:
            return False

    def check_pillow(self) -> bool:
        try:
            from PIL import Image  # noqa: F401

            return True
        except ImportError:
            return False

    # ------------------------------------------------------------------
    # Input validation
    # ------------------------------------------------------------------
    async def validate_inputs(
        self, floor_plan_path: str, photo_paths: Optional[List[str]] = None
    ) -> Dict:
        return await asyncio.to_thread(
            self._validate_inputs_sync, floor_plan_path, photo_paths or []
        )

    def _validate_inputs_sync(
        self, floor_plan_path: str, photo_paths: Optional[List[str]] = None
    ) -> Dict:
        photo_paths = list(photo_paths or [])
        result: Dict = {
            "floor_plan_valid": False,
            "photos_valid": True,
            "photos_required": False,
            "floor_plan": {},
            "photos": {"count": len(photo_paths), "valid_count": 0, "invalid": []},
            "errors": [],
            "warnings": [],
        }
        plan_path = Path(floor_plan_path)
        if not plan_path.exists():
            result["errors"].append("Floor plan file not found")
        elif plan_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".pdf"}:
            result["errors"].append(
                f"Unsupported floor plan format '{plan_path.suffix}'. Allowed: PNG, JPG, JPEG, PDF"
            )
        else:
            try:
                image = self._read_plan_image(plan_path, "validation")
                height, width = image.shape[:2]
                gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                dark_ratio = float(np.mean(gray < 128))
                light_ratio = 1.0 - dark_ratio
                wall_ratio = dark_ratio
                polarity = "dark"
                if (
                    wall_ratio > MAX_WALL_PIXEL_RATIO
                    and MIN_WALL_PIXEL_RATIO <= light_ratio <= MAX_WALL_PIXEL_RATIO
                ):
                    # Some real plans invert the drawing: light walls on a dark fill.
                    polarity = "light"
                    wall_ratio = light_ratio
                plan_info = {
                    "width_px": int(width),
                    "height_px": int(height),
                    "wall_pixel_ratio": round(wall_ratio, 4),
                    "polarity": polarity,
                    "contrast": round(float(np.std(gray)), 2),
                }
                errors = []
                if min(width, height) < MIN_IMAGE_SIDE:
                    errors.append(
                        f"Floor plan is too small ({width}x{height}px). "
                        f"Minimum side is {MIN_IMAGE_SIDE}px."
                    )
                if plan_info["contrast"] < 8:
                    errors.append("Floor plan appears blank or has no visible line work.")
                if wall_ratio < MIN_WALL_PIXEL_RATIO:
                    errors.append("No wall line work detected in the floor plan.")
                if wall_ratio > MAX_WALL_PIXEL_RATIO:
                    errors.append(
                        "Floor plan is too dark to interpret (wall pixels cover most of the image)."
                    )
                plan_info["errors"] = errors
                result["floor_plan"] = plan_info
                result["errors"].extend(errors)
                result["floor_plan_valid"] = not errors
            except Exception as exc:
                result["errors"].append(str(exc))

        valid_photos = 0
        for photo_path in photo_paths:
            photo = Path(photo_path)
            try:
                with Image.open(photo) as im:
                    im.load()
                    width, height = im.size
                if min(width, height) < 160:
                    raise ValueError(f"image too small ({width}x{height}px)")
                if photo.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                    raise ValueError(f"unsupported format '{photo.suffix}'")
                valid_photos += 1
            except (UnidentifiedImageError, OSError, ValueError) as exc:
                result["photos"]["invalid"].append({"file": photo.name, "error": str(exc)})
        result["photos"]["valid_count"] = valid_photos
        result["photos_valid"] = valid_photos == len(photo_paths)
        if photo_paths and valid_photos == 0:
            result["errors"].append("No readable property photographs were provided.")
        elif valid_photos < len(photo_paths):
            result["errors"].append(
                f"{len(photo_paths) - valid_photos} photograph(s) could not be read."
            )
        return result

    def _read_plan_image(
        self, path: Path, job_id: str, page_index: int = 0
    ) -> np.ndarray:
        if path.suffix.lower() == ".pdf":
            path = _rasterize_pdf(path, job_id, page_index)
        image = _load_rgb_image(path)
        if max(image.size) > MAX_IMAGE_SIDE:
            scale = MAX_IMAGE_SIDE / max(image.size)
            image = image.resize(
                (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
                Image.LANCZOS,
            )
        return cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------
    async def parse_floor_plan(
        self,
        job_id: str,
        floor_plan_path: str,
        known_width: Optional[float],
        known_length: Optional[float],
        progress_callback=None,
        preprocessing: Optional[Dict] = None,
        page_index: int = 0,
        detect_partial_stairs: bool = False,
    ) -> Dict:
        return await asyncio.to_thread(
            self._parse_floor_plan_sync,
            job_id,
            floor_plan_path,
            known_width,
            known_length,
            progress_callback,
            preprocessing,
            page_index,
            detect_partial_stairs,
        )

    def _parse_floor_plan_sync(
        self,
        job_id: str,
        floor_plan_path: str,
        known_width: Optional[float],
        known_length: Optional[float],
        progress_callback=None,
        preprocessing: Optional[Dict] = None,
        page_index: int = 0,
        detect_partial_stairs: bool = False,
    ) -> Dict:
        def emit(stage: str):
            if progress_callback is None:
                return
            try:
                progress_callback(stage)
            except Exception:
                pass

        warnings: List[str] = []
        source_path = Path(floor_plan_path)
        pdf_labels: Dict = (
            extract_pdf_plan_labels(source_path, page_index)
            if source_path.suffix.lower() == ".pdf"
            else {"labels": [], "page_size_pt": None}
        )
        preprocessing = preprocessing or {}
        wall_polarity = str(preprocessing.get("wall_polarity") or "auto").lower()
        if wall_polarity not in {"auto", "dark", "light"}:
            wall_polarity = "auto"
        sealing_style = str(preprocessing.get("sealing") or "auto").lower()
        if sealing_style not in {"auto", "minimal", "aggressive"}:
            sealing_style = "auto"
        options_used = {"wall_polarity": wall_polarity, "sealing": sealing_style}
        try:
            image = self._read_plan_image(Path(floor_plan_path), job_id, page_index)
        except FloorPlanParseError as exc:
            return {"status": "failed", "error": str(exc), "error_code": "unreadable_plan"}
        except Exception as exc:
            return {
                "status": "failed",
                "error": f"Could not read floor plan: {exc}",
                "error_code": "unreadable_plan",
            }

        height, width = image.shape[:2]
        diagnostics_dir = Path(__file__).parent / "geometry" / job_id
        diagnostics_dir.mkdir(parents=True, exist_ok=True)
        self._write_normalized(diagnostics_dir, image, width, height)
        emit("preprocessing")

        if min(width, height) < MIN_IMAGE_SIDE:
            return {
                "status": "failed",
                "error": f"Floor plan is too small ({width}x{height}px). "
                f"Minimum side is {MIN_IMAGE_SIDE}px.",
                "error_code": "plan_too_small",
            }

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        min_side = min(width, height)
        min_line = max(14, int(min_side * 0.02))

        wall_mask, mask_meta, probe = self._extract_wall_mask(
            gray,
            min_line,
            warnings,
            known_width,
            known_length,
            wall_polarity,
            color_image=image,
        )

        deskew_deg = 0.0
        skew = self._detect_skew_angle(wall_mask, min_side)
        if abs(skew) >= MIN_SKEW_ANGLE_DEG:
            # A single resampled angle can leave thin, anti-aliased walls on a
            # pixel boundary where run-length extraction under-reads them. Probe
            # the detected angle and two small perturbations, then keep the
            # candidate whose wall mask actually yields the most valid rooms.
            source_image = image
            candidates = []
            for offset in (0.0, -0.2, 0.2):
                angle = float(skew + offset)
                candidate_image = self._rotate_plan_image(source_image, angle)
                candidate_gray = cv2.cvtColor(candidate_image, cv2.COLOR_BGR2GRAY)
                candidate_side = min(candidate_image.shape[:2])
                candidate_line = max(14, int(candidate_side * 0.02))
                candidate_warnings: List[str] = []
                candidate_mask, candidate_meta, candidate_probe = self._extract_wall_mask(
                    candidate_gray,
                    candidate_line,
                    candidate_warnings,
                    known_width,
                    known_length,
                    wall_polarity,
                    color_image=candidate_image,
                )
                candidate_probe = candidate_probe or {}
                candidates.append(
                    {
                        "angle": angle,
                        "image": candidate_image,
                        "gray": candidate_gray,
                        "mask": candidate_mask,
                        "meta": candidate_meta,
                        "probe": candidate_probe,
                        "warnings": candidate_warnings,
                        "valid": bool(candidate_probe.get("valid")),
                        "rooms": len(candidate_probe.get("rooms") or []),
                        "coverage": float(candidate_probe.get("coverage") or 0.0),
                    }
                )
            best = max(
                candidates,
                key=lambda entry: (
                    entry["valid"],
                    entry["rooms"],
                    entry["coverage"],
                    -abs(entry["angle"] - skew),
                ),
            )
            deskew_deg = best["angle"]
            image = best["image"]
            gray = best["gray"]
            wall_mask = best["mask"]
            mask_meta = best["meta"]
            probe = best["probe"]
            warnings.extend(best["warnings"])
            height, width = image.shape[:2]
            min_side = min(width, height)
            min_line = max(14, int(min_side * 0.02))
            self._write_normalized(diagnostics_dir, image, width, height)
            warnings.append(
                f"The plan was rotated {abs(deskew_deg):.1f}°; it was straightened from its "
                "dominant wall direction before reconstruction."
            )
        emit("detecting_rooms")
        cv2.imwrite(str(diagnostics_dir / "walls_mask.png"), wall_mask)
        wall_ratio = float(np.count_nonzero(wall_mask)) / float(width * height)
        if wall_ratio < MIN_WALL_PIXEL_RATIO:
            return self._fail_with_diagnostics(
                job_id,
                diagnostics_dir,
                image,
                wall_mask,
                None,
                "No wall line work was detected. Use a clearer plan with visible wall "
                "lines and neutral background.",
                "no_wall_pixels",
                warnings,
                {"wall_pixel_ratio": round(wall_ratio, 5), "mask": mask_meta},
            )

        probe = probe or {}
        segments = probe.get("segments") or []
        if not segments:
            return self._fail_with_diagnostics(
                job_id,
                diagnostics_dir,
                image,
                wall_mask,
                None,
                "No straight wall runs could be extracted. The plan may be blank, skewed, "
                "or drawn with diagonal walls; upload a clearer orthographic plan.",
                "no_wall_segments",
                warnings,
                {"mask": mask_meta, "structural": probe.get("structural")},
            )

        lines = probe.get("lines") or []
        line_diagnostics = probe.get("line_diagnostics") or {}
        if not lines:
            return self._fail_with_diagnostics(
                job_id,
                diagnostics_dir,
                image,
                wall_mask,
                None,
                "Wall lines were found but none were long enough to form a building. "
                "Upload a plan where exterior walls are continuous and visible.",
                "no_wall_lines",
                warnings,
                {"mask": mask_meta, "structural": probe.get("structural")},
            )

        walls_bbox = probe.get("bbox") or self._bounds_of_lines(lines)
        if walls_bbox["width"] < min_line * 2 or walls_bbox["height"] < min_line * 2:
            return self._fail_with_diagnostics(
                job_id,
                diagnostics_dir,
                image,
                wall_mask,
                None,
                "Detected wall work is too small to reconstruct.",
                "walls_too_small",
                warnings,
                {"walls_bbox": walls_bbox, "mask": mask_meta},
            )

        def segment_layout(
            mask_for_layout: np.ndarray,
            meta_for_layout: Dict,
            probe_for_layout: Optional[Dict],
        ) -> Dict:
            local_probe = probe_for_layout or {}
            local_lines = local_probe.get("lines") or []
            local_bbox = local_probe.get("bbox") or self._bounds_of_lines(local_lines)
            local_hint = float(
                (local_probe.get("line_diagnostics") or {}).get("thickness_hint_px") or 0.0
            )
            local_provisional = local_probe.get(
                "provisional_scale"
            ) or self._provisional_scale(
                local_bbox, known_width, known_length, thickness_hint=local_hint or None
            )
            local_door_max = max(10, int(MAX_SEALED_GAP_M * local_provisional))
            local_caps = local_probe.get("caps") or {
                "interior_px": max(
                    local_door_max + max(4, int(0.01 * min_side)),
                    int(0.05 * min_side),
                ),
                "exterior_px": max(int(2.4 * local_door_max), int(0.22 * min_side)),
            }
            local_attempts: List[Dict] = []
            local_selected = None
            local_warnings: List[str] = []
            for attempt in self._segmentation_attempts(local_caps, sealing_style):
                built_local = self._build_barrier(
                    local_lines,
                    mask_for_layout,
                    local_bbox,
                    attempt["interior_px"],
                    attempt["exterior_px"],
                )
                rooms_local, labels_local, stats_local = self._segment_rooms(
                    built_local["barrier"], (height, width), local_warnings
                )
                facade_sealed = 0
                if self._border_leak_ratio(
                    labels_local, local_bbox, (height, width)
                ) > 0.45:
                    closed, facade_sealed = self._close_facade_leaks(
                        built_local["barrier"], local_bbox
                    )
                    closed_rooms, closed_labels, closed_stats = self._segment_rooms(
                        closed, (height, width), local_warnings
                    )
                    if len(closed_rooms) > len(rooms_local):
                        built_local["barrier"] = closed
                        rooms_local, labels_local, stats_local = (
                            closed_rooms,
                            closed_labels,
                            closed_stats,
                        )
                local_attempts.append(
                    {
                        "name": attempt["name"],
                        "kernel": attempt["kernel"],
                        "interior_seal_px": attempt["interior_px"],
                        "exterior_seal_px": attempt["exterior_px"],
                        "rooms": len(rooms_local),
                        "gap_count": len(built_local["gaps"]),
                        "border_leak_area": stats_local["border_area"],
                        "largest_component_area": stats_local["largest_area"],
                        "facade_gaps_sealed": facade_sealed,
                    }
                )
                if rooms_local and local_selected is None:
                    local_selected = {
                        "attempt": attempt,
                        "built": built_local,
                        "rooms": rooms_local,
                        "labels": labels_local,
                        "stats": stats_local,
                        "facade_gaps_sealed": facade_sealed,
                    }
                    if attempt["kernel"] == 0 and not attempt.get("seal_all"):
                        break
            return {
                "mask": mask_for_layout,
                "meta": meta_for_layout,
                "probe": local_probe,
                "lines": local_lines,
                "bbox": local_bbox,
                "provisional": local_provisional,
                "caps": local_caps,
                "attempts": local_attempts,
                "selected": local_selected,
                "warnings": local_warnings,
            }

        chosen = segment_layout(wall_mask, mask_meta, probe)

        labels_available = bool((pdf_labels or {}).get("labels"))
        if labels_available and chosen["selected"] is not None:
            # Hatch closing strength is resolution dependent: too small leaves
            # hatch slivers that segment as fake rooms, too large welds real
            # doorways shut. Try neighbouring kernels and keep whichever layout
            # agrees best with the dimensions printed on the sheet.
            base_kernel = self._hatch_kernel_for(min_side)
            best_score = self._label_agreement(
                chosen["selected"]["rooms"], pdf_labels, (height, width), chosen["bbox"]
            )
            for ratio in (0.001, 0.002, 0.003):
                kernel_value = self._hatch_kernel_for(min_side, ratio)
                if kernel_value == base_kernel:
                    continue
                alt_warnings: List[str] = []
                alt_mask, alt_meta, alt_probe = self._extract_wall_mask(
                    gray,
                    min_line,
                    alt_warnings,
                    known_width,
                    known_length,
                    wall_polarity,
                    kernel_value,
                    color_image=image,
                )
                alt_probe = alt_probe or {}
                if not (alt_probe.get("lines") or []):
                    continue
                alt_layout = segment_layout(alt_mask, alt_meta, alt_probe)
                if alt_layout["selected"] is None:
                    continue
                alt_score = self._label_agreement(
                    alt_layout["selected"]["rooms"],
                    pdf_labels,
                    (height, width),
                    alt_layout["bbox"],
                )
                if alt_score > best_score:
                    best_score = alt_score
                    chosen = alt_layout

        if chosen["warnings"]:
            warnings.extend(chosen["warnings"])

        wall_mask = chosen["mask"]
        mask_meta = chosen["meta"]
        probe = chosen["probe"]
        lines = chosen["lines"]
        walls_bbox = chosen["bbox"]
        provisional_scale = chosen["provisional"]
        seal_caps = chosen["caps"]
        attempts = chosen["attempts"]
        selected = chosen["selected"]

        if selected is None:
            built = self._build_barrier(
                lines,
                wall_mask,
                walls_bbox,
                seal_caps["interior_px"],
                seal_caps["exterior_px"],
            )
            preview_barrier = built["barrier"]
            error = (
                "No enclosed rooms were found. The parser detected walls and openings but "
                "free space still connects to the image border, so no room could be closed. "
                "The detected walls, openings and leak map are saved for preview. You can "
                "retry with a different preprocessing option or mark room outlines manually."
            )
            result = self._fail_with_diagnostics(
                job_id,
                diagnostics_dir,
                image,
                wall_mask,
                preview_barrier,
                error,
                "no_enclosed_rooms",
                warnings,
                {
                    "mask": mask_meta,
                    "structural": probe.get("structural") if probe else None,
                    "walls_bbox": walls_bbox,
                    "attempts": attempts,
                    "wall_pixel_ratio": round(wall_ratio, 5),
                },
                lines=lines,
                gaps=built["gaps"],
            )
            result["preview"] = {
                "walls_mask": f"geometry/{job_id}/walls_mask.png",
                "barrier": f"geometry/{job_id}/barrier.png",
                "attempts": f"geometry/{job_id}/segmentation_attempts.png",
                "normalized": f"geometry/{job_id}/floor_plan_normalized.png",
            }
            result["correction_supported"] = True
            return result

        # A drawn building is outlined by long continuous wall runs. When the
        # bounding box instead comes from scattered short marks and the only
        # enclosed area is a single blob against the outline, the "room" is page
        # texture closed along the bbox edge. Completing that would report an
        # unusable model as a success, so fail with the structural evidence.
        if not (probe or {}).get("valid"):
            longest_h = max(
                (
                    end - start
                    for line in lines
                    if line["orientation"] == "horizontal"
                    for start, end in line.get("intervals") or []
                ),
                default=0,
            )
            longest_v = max(
                (
                    end - start
                    for line in lines
                    if line["orientation"] == "vertical"
                    for start, end in line.get("intervals") or []
                ),
                default=0,
            )
            layout_rooms = selected["rooms"]
            bbox_area = max(1, walls_bbox["width"] * walls_bbox["height"])
            free_area = sum(int(room["area_px"]) for room in layout_rooms)
            if (
                len(layout_rooms) <= 1
                and free_area / bbox_area >= 0.9
                and longest_h < 0.5 * walls_bbox["width"]
                and longest_v < 0.5 * walls_bbox["height"]
            ):
                return self._fail_with_diagnostics(
                    job_id,
                    diagnostics_dir,
                    image,
                    wall_mask,
                    selected["built"]["barrier"],
                    "The detected marks do not outline a building: no wall run spans even "
                    "half of the detected extent, so the closed area is page texture rather "
                    "than a room. Upload a clear orthographic floor plan.",
                    "no_wall_lines",
                    warnings,
                    {
                        "mask": mask_meta,
                        "longest_horizontal_run_px": longest_h,
                        "longest_vertical_run_px": longest_v,
                        "walls_bbox": walls_bbox,
                        "room_count": len(layout_rooms),
                        "free_area_share": round(free_area / bbox_area, 3),
                    },
                )

        attempt = selected["attempt"]
        built = selected["built"]
        rooms = selected["rooms"]
        room_labels = selected["labels"]
        gaps = built["gaps"]
        wall_segments = built["wall_segments"]
        if selected.get("facade_gaps_sealed"):
            warnings.append(
                "The drawn facade left "
                f"{int(selected['facade_gaps_sealed'])} opening(s) to the page border; "
                "the building outline was closed along the exterior wall so the rooms "
                "behind those openings could be segmented."
            )

        # Use the drawn outer walls as the sheet origin, so metre coordinates
        # are measured from the building corner on every storey and stray
        # dimension arrows cannot inflate the footprint.
        walls_bbox = self._facade_bbox(wall_segments, walls_bbox)

        matched_labels, label_scale, dimension_scale = self._match_plan_labels(
            rooms, pdf_labels, (height, width), walls_bbox
        )
        scale, scale_source, scale_verified = self._resolve_scale(
            walls_bbox,
            rooms,
            known_width,
            known_length,
            warnings,
            dimension_scale,
            label_scale,
            thickness_hint=float(line_diagnostics.get("thickness_hint_px") or 0.0) or None,
        )
        if scale_source == "estimated_from_dimensions":
            warnings.append(
                "Scale was calibrated from the overall dimension strings printed on "
                "the PDF sheet."
            )
        elif scale_source == "estimated_from_labels":
            warnings.append(
                "Scale was calibrated from the printed room dimensions in the PDF "
                "text layer."
            )
        rooms_detected = len(rooms)
        rooms = self._drop_unusable_rooms(rooms, scale, warnings)
        if not rooms:
            return self._fail_with_diagnostics(
                job_id,
                diagnostics_dir,
                image,
                wall_mask,
                built["barrier"],
                "Only wall cavities or slivers were detected; no usable room remains. "
                "Upload a clearer plan with visible room outlines.",
                "no_usable_rooms",
                warnings,
                {"walls_bbox": walls_bbox, "mask": mask_meta},
            )

        edge_mask = self._build_arc_edge_mask(gray, built["barrier"])
        opening_warnings: List[str] = []
        openings, doorways, windows = self._classify_openings(
            gaps, room_labels, rooms, built["barrier"], edge_mask, scale, opening_warnings
        )
        printed_scale = scale_source in (
            "estimated_from_dimensions",
            "estimated_from_labels",
        )
        if not scale_verified and not printed_scale:
            # Doorways are classified from drawn geometry, so their pixel widths
            # are known before the sheet's scale is. Re-derive the scale from
            # those widths and reclassify once, so every metre value on the
            # model uses the corrected scale. A scale read from the dimensions
            # printed on the sheet is stronger evidence than the door-width
            # prior, so it is never overridden.
            calibration = self._calibrate_scale_from_doors(doorways, walls_bbox, scale)
            if calibration:
                previous_scale = scale
                scale = calibration["scale"]
                scale_source = "estimated_from_doors"
                warnings.append(
                    f"Scale was calibrated from {calibration['doors']} interior door "
                    f"openings (median {calibration['median_door_px']:.0f} px wide) instead "
                    "of room sizes."
                )
                rooms = self._drop_unusable_rooms(rooms, scale, warnings)
                if not rooms:
                    return self._fail_with_diagnostics(
                        job_id,
                        diagnostics_dir,
                        image,
                        wall_mask,
                        built["barrier"],
                        "Only wall cavities or slivers were detected; no usable room remains. "
                        "Upload a clearer plan with visible room outlines.",
                        "no_usable_rooms",
                        warnings,
                        {"walls_bbox": walls_bbox, "mask": mask_meta},
                    )
                opening_warnings = []
                openings, doorways, windows = self._classify_openings(
                    gaps, room_labels, rooms, built["barrier"], edge_mask, scale, opening_warnings
                )
                if abs(scale / previous_scale - 1.0) > 0.5:
                    warnings.append(
                        "The previous scale, estimated from room sizes, disagreed with the "
                        f"drawing by {scale / previous_scale:.2f}x; all dimensions now use "
                        "the door-calibrated scale."
                    )
        warnings.extend(opening_warnings)
        rooms_dropped = max(0, rooms_detected - len(rooms))
        label_hints: List[Dict] = []
        if matched_labels:
            by_component = {
                int(room.get("component_label", -1)): room for room in rooms
            }
            for hint in matched_labels:
                room = by_component.get(int(hint.get("component_label", -1)))
                if room is None:
                    continue
                # Rooms dropped as unusable renumber the survivors, so the id
                # recorded when the label was matched is stale. Consumers key
                # label types by this id, and a stale id would type the wrong
                # room (a toilet labelled as the bedroom beside it).
                hint["room_id"] = int(room["id"])
                room["label_name"] = hint["name"]
                if hint.get("room_type"):
                    room["label_room_type"] = hint["room_type"]
                label_hints.append(hint)
            if label_hints:
                warnings.append(
                    f"{len(label_hints)} room label(s) were read from the PDF text "
                    "layer and used for naming and scale."
                )
        emit("validating_layout")

        self._flag_diagonals(wall_mask, warnings)

        origin_x = walls_bbox["x"]
        origin_y = walls_bbox["y"]
        for room in rooms:
            x, y, w, h = room["bounds_px"]
            room["bounds_m"] = [
                round((x - origin_x) / scale, 3),
                round((y - origin_y) / scale, 3),
                round(w / scale, 3),
                round(h / scale, 3),
            ]
            room["center_m"] = [
                round((room["center_px"][0] - origin_x) / scale, 3),
                round((room["center_px"][1] - origin_y) / scale, 3),
            ]
            room["spawn_m"] = [
                round((room["spawn_px"][0] - origin_x) / scale, 3),
                round((room["spawn_px"][1] - origin_y) / scale, 3),
            ]
            room["area_m2"] = round(room["area_px"] / (scale * scale), 2)
            room["polygon_m"] = [
                [round((px - origin_x) / scale, 3), round((py - origin_y) / scale, 3)]
                for px, py in room["polygon_px"]
            ]
            if room.get("fill_ratio", 1.0) < 0.82:
                warnings.append(
                    f"Room {room['id'] + 1} is not a simple rectangle; its walkable area "
                    "is approximated by the detected outline."
                )

        for wall in wall_segments:
            wall["start_m"] = [
                round((wall["start_px"][0] - origin_x) / scale, 3),
                round((wall["start_px"][1] - origin_y) / scale, 3),
            ]
            wall["end_m"] = [
                round((wall["end_px"][0] - origin_x) / scale, 3),
                round((wall["end_px"][1] - origin_y) / scale, 3),
            ]
            wall["thickness_m"] = round(
                min(0.45, max(0.08, wall["thickness_px"] / scale)), 3
            )

        for doorway in doorways:
            doorway["center_m"] = [
                round((doorway["center_px"][0] - origin_x) / scale, 3),
                round((doorway["center_px"][1] - origin_y) / scale, 3),
            ]
        for window in windows:
            window["center_m"] = [
                round((window["center_px"][0] - origin_x) / scale, 3),
                round((window["center_px"][1] - origin_y) / scale, 3),
            ]
        for opening in openings:
            opening["center_m"] = [
                round((opening["center_px"][0] - origin_x) / scale, 3),
                round((opening["center_px"][1] - origin_y) / scale, 3),
            ]
            opening.pop("span_px", None)

        narrow_doorways = [door for door in doorways if door["width_m"] < 0.7]
        if narrow_doorways:
            widths = ", ".join(f"{door['width_m']} m" for door in narrow_doorways)
            warnings.append(
                f"{len(narrow_doorways)} doorway(s) were detected narrower than 0.7 m "
                f"({widths}); each will be widened to 0.8 m for passability."
            )
        unresolved = [room["id"] + 1 for room in rooms if not room.get("connected", True)]
        if unresolved:
            warnings.append(
                "Room(s) "
                + ", ".join(str(room_id) for room_id in unresolved)
                + " have no detected opening. They may be unreachable in the walkthrough."
            )
        if not doorways:
            warnings.append(
                "No doorway-sized gaps were detected. The reconstruction will not have "
                "passable interior openings."
            )
        if windows:
            warnings.append(
                f"{len(windows)} window opening(s) were identified on exterior walls. "
                "Window sill and head heights are inferred at 0.9 m and 2.1 m."
            )

        scale_verified = bool(scale_verified)
        if not scale_verified:
            if scale_source == "estimated_from_doors":
                reasons = "the drawn door widths"
            elif scale_source == "estimated_from_wall_thickness":
                reasons = "the drawn wall thickness"
            else:
                reasons = "room sizes"
            warnings.append(
                f"Scale was estimated from {reasons}, not from verified dimensions. All "
                "measurements are approximate."
            )

        if options_used != {"wall_polarity": "auto", "sealing": "auto"}:
            warnings.append(
                "This reconstruction used user-selected preprocessing "
                f"(wall polarity: {options_used['wall_polarity']}, "
                f"gap closing: {options_used['sealing']})."
            )

        warnings = list(dict.fromkeys(warnings))
        footprint_dimensions = {
            "width": walls_bbox["width"] / scale,
            "height": walls_bbox["height"] / scale,
        }
        metric_scale = scale_source in {
            "provided_dimensions",
            "estimated_from_doors",
            "estimated_from_dimensions",
            "estimated_from_labels",
        }
        stairs: List[Dict] = []
        try:
            from stairs import detect_stairs

            stairs = detect_stairs(
                image,
                (origin_x, origin_y),
                scale,
                scale_verified=scale_verified,
                metric_scale=metric_scale,
                light_lines=bool(mask_meta.get("inverted")),
                entry_points=[
                    (float(door["center_m"][0]), float(door["center_m"][1]))
                    for door in doorways
                    if door.get("center_m")
                ],
                detect_partial=detect_partial_stairs,
            )
        except Exception as exc:  # Detection is additive; never block a plan.
            warnings.append(f"Stair detection was skipped: {exc}")
        stairs = self._reject_stairs_outside_envelope(stairs, walls_bbox, warnings)
        complete_stairs = [stair for stair in stairs if not stair.get("partial")]
        partial_stairs = [stair for stair in stairs if stair.get("partial")]
        if complete_stairs:
            warnings.append(
                f"{len(complete_stairs)} staircase region(s) were detected in the plan "
                "and will be reconstructed with treads and a slab opening where a "
                "connecting floor exists."
            )
        if partial_stairs:
            warnings.append(
                f"{len(partial_stairs)} stairwell location(s) were identified from the "
                "treads that arrive at this storey. They are used to align the storeys; "
                "the flight itself is built from the storey it leaves."
            )
        if stairs:
            self._merge_stair_fragments(rooms, complete_stairs, doorways, warnings)
            if self._add_stairwell_rooms(
                rooms,
                complete_stairs,
                warnings,
                origin=(origin_x, origin_y),
                scale=scale,
                footprint_m=footprint_dimensions,
            ):
                warnings.append(
                    "Stairwell circulation space was added around the staircase so the "
                    "flight starts and ends on walkable floor."
                )
        self._save_success_diagnostics(
            diagnostics_dir,
            image,
            wall_mask,
            built["barrier"],
            rooms,
            doorways,
            windows,
            attempts,
        )

        fill_values = [
            float(room.get("fill_ratio", 1.0)) for room in rooms if rooms
        ]
        connected_ratio = (
            sum(1 for room in rooms if room.get("connected", True)) / len(rooms)
            if rooms
            else 0.0
        )
        retention = (
            len(rooms) / rooms_detected if rooms_detected else 0.0
        )
        room_confidence = float(
            np.clip(
                0.5 * (float(np.mean(fill_values)) if fill_values else 0.0)
                + 0.3 * connected_ratio
                + 0.2 * retention,
                0.0,
                1.0,
            )
        )
        opening_confidence = float(
            np.clip(
                0.4 * (1.0 if doorways else 0.0)
                + 0.6 * connected_ratio,
                0.0,
                1.0,
            )
        )
        stair_confidence = (
            float(np.mean([float(stair.get("confidence") or 0.0) for stair in stairs]))
            if stairs
            else 0.0
        )
        weights = [
            (SCALE_CONFIDENCE.get(scale_source, 0.4), 0.4),
            (room_confidence, 0.3),
            (opening_confidence, 0.2),
        ]
        if stairs:
            weights.append((stair_confidence, 0.1))
        overall_confidence = float(
            sum(value * weight for value, weight in weights)
            / sum(weight for _, weight in weights)
        )
        confidence = {
            "scale": round(SCALE_CONFIDENCE.get(scale_source, 0.4), 2),
            "rooms": round(room_confidence, 2),
            "openings": round(opening_confidence, 2),
            "stairs": round(stair_confidence, 2) if stairs else None,
            "overall": round(overall_confidence, 2),
            "evidence": {
                "scale_source": scale_source,
                "scale_verified": bool(scale_verified),
                "rooms_detected": rooms_detected,
                "rooms_dropped": rooms_dropped,
                "rooms_connected": round(connected_ratio, 3),
                "stair_regions": len(stairs),
            },
        }

        segmentation_info = {
            "selected_attempt": attempt["name"],
            "preprocessing": options_used,
            "deskew_deg": round(deskew_deg, 2),
            "attempts": attempts,
            "gap_count": len(gaps),
            "sealed_gaps": sum(1 for gap in gaps if gap.get("sealed")),
            "open_passages": sum(1 for gap in gaps if not gap.get("sealed")),
            "wall_lines": len(lines),
            "line_diagnostics": line_diagnostics,
            "mask": mask_meta,
            "provisional_scale_px_per_m": round(provisional_scale, 3),
            "seal_caps_px": seal_caps,
            "diagnostics_dir": f"geometry/{job_id}",
        }

        return {
            "status": "completed",
            "page_index": page_index,
            "image_dimensions": [int(width), int(height)],
            "preprocessing": options_used,
            "deskew_deg": round(deskew_deg, 2),
            "inverted_drawing": bool(mask_meta.get("inverted")),
            "wall_pixel_ratio": round(wall_ratio, 4),
            "scale_pixels_per_meter": round(scale, 3),
            "scale_source": scale_source,
            "scale_verified": scale_verified,
            "footprint_px": walls_bbox,
            "footprint_m": {
                "width": round(walls_bbox["width"] / scale, 3),
                "height": round(walls_bbox["height"] / scale, 3),
            },
            "rooms": rooms,
            "label_hints": label_hints,
            "wall_segments": wall_segments,
            "doorways": doorways,
            "windows": windows,
            "openings": openings,
            "stairs": stairs,
            "confidence": confidence,
            "segmentation": segmentation_info,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # Rotation correction
    # ------------------------------------------------------------------
    def _detect_skew_angle(self, wall_mask: np.ndarray, min_side: int) -> float:
        """Return the dominant wall angle when the drawing is slightly rotated.

        Only small corrections are attempted. A plan whose longest line work is
        actually diagonal (45° architecture, dimension callouts, text) is left
        untouched so the existing diagonal-wall limitation still applies
        instead of silently inventing an axis-aligned layout.
        """
        if wall_mask is None or not np.any(wall_mask):
            return 0.0
        min_length = max(24, int(min_side * 0.08))
        segments = cv2.HoughLinesP(
            wall_mask,
            1,
            np.pi / 360,
            threshold=40,
            minLineLength=min_length,
            maxLineGap=4,
        )
        if segments is None:
            return 0.0
        total = 0.0
        entries: List[Tuple[float, float]] = []
        for x1, y1, x2, y2 in segments.reshape(-1, 4):
            length = float(math.hypot(x2 - x1, y2 - y1))
            if length < min_length:
                continue
            total += length
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
            angle = ((angle + 45.0) % 90.0) - 45.0
            if -MAX_SKEW_ANGLE_DEG <= angle <= MAX_SKEW_ANGLE_DEG:
                entries.append((angle, length))
        if len(entries) < 5 or total <= 0:
            return 0.0
        bins = np.zeros(int(MAX_SKEW_ANGLE_DEG * 8) + 1)
        for angle, length in entries:
            index = int(round((angle + MAX_SKEW_ANGLE_DEG) * 4))
            if 0 <= index < len(bins):
                bins[index] += length
        peak_index = int(np.argmax(bins))
        if bins[peak_index] <= 0:
            return 0.0
        peak = peak_index / 4.0 - MAX_SKEW_ANGLE_DEG
        selected = [(angle, length) for angle, length in entries if abs(angle - peak) <= 1.5]
        support = sum(length for _, length in selected)
        if support / total < MIN_SKEW_SUPPORT:
            return 0.0
        angle = sum(angle * length for angle, length in selected) / support
        if abs(angle) < MIN_SKEW_ANGLE_DEG or abs(angle) > MAX_SKEW_ANGLE_DEG:
            return 0.0
        return angle

    def _rotate_plan_image(self, image: np.ndarray, angle_deg: float) -> np.ndarray:
        height, width = image.shape[:2]
        matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), angle_deg, 1.0)
        cos = abs(matrix[0, 0])
        sin = abs(matrix[0, 1])
        new_width = max(1, int(height * sin + width * cos))
        new_height = max(1, int(height * cos + width * sin))
        matrix[0, 2] += new_width / 2.0 - width / 2.0
        matrix[1, 2] += new_height / 2.0 - height / 2.0
        border = np.median(
            np.concatenate([image[0, :], image[-1, :], image[:, 0], image[:, -1]], axis=0),
            axis=0,
        )
        return cv2.warpAffine(
            image,
            matrix,
            (new_width, new_height),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=tuple(int(value) for value in border),
        )

    # ------------------------------------------------------------------
    # Mask selection
    # ------------------------------------------------------------------
    @staticmethod
    def _hatch_kernel_for(min_side: int, ratio: float = 0.0015) -> int:
        """Morphology kernel for closing CAD wall hatching.

        The white slivers between hatch strokes scale with the rasterisation
        resolution, so the kernel is derived from the image side rather than
        fixed. Values around 0.0015 of the short side close hatching without
        bridging real doorways.
        """
        return max(3, int(round(min_side * ratio)) | 1)

    @staticmethod
    def _strip_site_frames(mask: np.ndarray) -> Tuple[np.ndarray, Dict]:
        """Remove thin page/site frames that enclose the whole drawing.

        Presentation sheets often draw a plot boundary or title-block frame
        around the plan. That frame is a closed outline with a large bounding
        box, so it survives thickness filtering and then sets the footprint of
        the building, which cascades into a wrong scale and an unregisterable
        storey. A building facade is a *thick* outline that shares its stroke
        width with the interior walls, so only frames that are both thin and
        far larger than the rest of the line work are removed.
        """
        height, width = mask.shape
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        if count <= 2:
            return mask, {"frames_removed": 0}
        image_area = float(height * width)
        components = []
        for label in range(1, count):
            x, y, w, h, area = [int(value) for value in stats[label]]
            if area <= 0 or w <= 0 or h <= 0:
                continue
            crop = (labels[y : y + h, x : x + w] == label).astype(np.uint8)
            distance = cv2.distanceTransform(crop, cv2.DIST_L2, 5)
            components.append(
                {
                    "label": label,
                    "bbox": (x, y, w, h),
                    "area": area,
                    "fill": area / float(max(1, w * h)),
                    "stroke_px": float(distance.max()) * 2.0,
                }
            )
        if not components:
            return mask, {"frames_removed": 0}
        solid = [
            entry
            for entry in components
            if entry["fill"] >= 0.01 and entry["area"] >= 0.0003 * image_area
        ]
        if not solid:
            return mask, {"frames_removed": 0}
        max_stroke = max(entry["stroke_px"] for entry in solid)
        thick = [entry for entry in solid if entry["stroke_px"] >= 0.55 * max_stroke]
        if not thick:
            return mask, {"frames_removed": 0}
        thick_area = sum(entry["area"] for entry in thick)
        if thick_area < 0.002 * image_area:
            return mask, {"frames_removed": 0}
        tx0 = min(entry["bbox"][0] for entry in thick)
        ty0 = min(entry["bbox"][1] for entry in thick)
        tx1 = max(entry["bbox"][0] + entry["bbox"][2] for entry in thick)
        ty1 = max(entry["bbox"][1] + entry["bbox"][3] for entry in thick)
        remove = np.zeros_like(labels)
        removed_strokes = []
        for entry in components:
            x, y, w, h = entry["bbox"]
            if w * h < 0.45 * image_area:
                continue
            # A frame is nearly all empty space inside its own bounding box.
            if entry["fill"] > 0.02:
                continue
            # ...its stroke is a hairline next to the building's walls...
            if entry["stroke_px"] > max(5.0, 0.5 * max_stroke):
                continue
            # ...and it encloses the thick wall work instead of being it.
            if not (
                x <= tx0 + 2
                and y <= ty0 + 2
                and x + w >= tx1 - 2
                and y + h >= ty1 - 2
            ):
                continue
            remove[labels == entry["label"]] = 1
            removed_strokes.append(entry["stroke_px"])
        if not removed_strokes:
            return mask, {"frames_removed": 0}
        cleaned = mask.copy()
        cleaned[remove > 0] = 0
        return cleaned, {
            "frames_removed": len(removed_strokes),
            "removed_stroke_px": round(max(removed_strokes), 2),
        }

    def _extract_wall_mask(
        self,
        gray: np.ndarray,
        min_line: int,
        warnings: List[str],
        known_width: Optional[float] = None,
        known_length: Optional[float] = None,
        polarity: str = "auto",
        hatch_kernel_size: Optional[int] = None,
        color_image: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, Dict, Optional[Dict]]:
        height, width = gray.shape
        smooth = cv2.GaussianBlur(gray, (3, 3), 0)
        min_side = min(height, width)
        max_thickness = max(6, int(0.12 * min_side))

        candidates: List[Dict] = []
        if hatch_kernel_size is None:
            hatch_kernel_size = self._hatch_kernel_for(min_side)
        hatch_kernel_size = int(hatch_kernel_size)
        hatch_kernel = (
            cv2.getStructuringElement(
                cv2.MORPH_RECT, (hatch_kernel_size, hatch_kernel_size)
            )
            if hatch_kernel_size >= 3
            else None
        )

        def close_hatching(binary: np.ndarray) -> np.ndarray:
            if hatch_kernel_size < 3:
                return binary
            # CAD plans hatch the wall poché with diagonal strokes; the white
            # slivers between strokes otherwise segment as fake rooms.
            closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, hatch_kernel)
            return cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

        def add_candidate(source: np.ndarray, threshold: int, method: str, inverted: bool):
            _, binary = cv2.threshold(source, threshold, 255, cv2.THRESH_BINARY_INV)
            binary = close_hatching(binary)
            binary = _clean_specks(binary, max(20, int(0.00002 * height * width)))
            binary, _ = self._strip_site_frames(binary)
            foreground = float(np.count_nonzero(binary)) / float(height * width)
            if foreground < 0.0005 or foreground > 0.72:
                return
            score, detail = self._mask_structure_score(binary, min_line, max_thickness)
            candidates.append(
                {
                    "mask": binary,
                    "threshold": int(threshold),
                    "method": method,
                    "inverted": inverted,
                    "foreground_ratio": foreground,
                    "score": score,
                    "detail": detail,
                }
            )

        otsu, _ = cv2.threshold(smooth, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        otsu = int(round(float(otsu)))
        percentiles = [int(np.percentile(smooth, 5)), int(np.percentile(smooth, 10))]
        dark_thresholds = {otsu, 128}
        dark_thresholds.update(min(otsu, value + 8) for value in percentiles)
        for threshold in sorted(dark_thresholds):
            add_candidate(smooth, max(12, min(245, threshold)), "otsu/percentile", False)

        block = max(21, int(min_side * 0.06) // 2 * 2 + 1)
        try:
            adaptive = cv2.adaptiveThreshold(
                smooth, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, block, 9
            )
            adaptive = close_hatching(adaptive)
            adaptive = _clean_specks(adaptive, max(20, int(0.00002 * height * width)))
            adaptive, _ = self._strip_site_frames(adaptive)
            foreground = float(np.count_nonzero(adaptive)) / float(height * width)
            if 0.0005 <= foreground <= 0.72:
                score, detail = self._mask_structure_score(adaptive, min_line, max_thickness)
                candidates.append(
                    {
                        "mask": adaptive,
                        "threshold": None,
                        "method": "adaptive_gaussian",
                        "inverted": False,
                        "foreground_ratio": foreground,
                        "score": score,
                        "detail": detail,
                    }
                )
        except cv2.error:
            pass

        inverted_source = 255 - smooth
        inverted_thresholds = {otsu, int(np.percentile(inverted_source, 10)) + 8}
        for threshold in sorted(inverted_thresholds):
            add_candidate(
                inverted_source,
                max(12, min(245, threshold)),
                "otsu/percentile (light lines)",
                True,
            )

        if polarity in {"dark", "light"}:
            wanted_inverted = polarity == "light"
            matching = [item for item in candidates if item["inverted"] == wanted_inverted]
            if not matching:
                warnings.append(
                    f"Requested {'light' if wanted_inverted else 'dark'}-line wall "
                    "analysis found no usable wall candidates in this floor plan."
                )
            candidates = matching
        else:
            # A sheet whose pixels are mostly dark is a light-on-dark drawing:
            # the line work is white.  Adaptive thresholds on such a sheet trace
            # the dark floor fill instead and yield a doubled, fragmented wall
            # model, so only the inverted candidates are kept.  This is the same
            # polarity test the plan validator reports.
            dark_ratio = float(np.mean(smooth < 128))
            light_ratio = 1.0 - dark_ratio
            if (
                dark_ratio > MAX_WALL_PIXEL_RATIO
                and MIN_WALL_PIXEL_RATIO <= light_ratio <= MAX_WALL_PIXEL_RATIO
            ):
                matching = [item for item in candidates if item["inverted"]]
                if matching:
                    candidates = matching

        if not candidates:
            fallback = np.zeros_like(gray)
            return fallback, {
                "method": "none",
                "inverted": polarity == "light",
                "score": 0.0,
                "foreground_ratio": 0.0,
                "selection": "none",
                "requested_polarity": polarity,
            }, None

        return self._select_wall_mask(
            candidates,
            min_line,
            min_side,
            known_width,
            known_length,
            warnings,
            polarity,
            color_image=color_image,
        )

    def _select_wall_mask(
        self,
        candidates: List[Dict],
        min_line: int,
        min_side: int,
        known_width: Optional[float],
        known_length: Optional[float],
        warnings: List[str],
        requested_polarity: str = "auto",
        color_image: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, Dict, Optional[Dict]]:
        """Pick the mask whose layout is physically plausible, not merely the busiest.

        A low threshold or adaptive mask captures door arcs, dimension lines and
        text as well as walls.  Those extra marks can cut rooms into fragments, so
        structural pixel counts alone are not a reliable selector.  Each candidate
        is probed through line extraction and room segmentation and ranked by
        plausibility of the resulting building.
        """
        for candidate in candidates:
            candidate["probe"] = self._probe_layout(
                candidate["mask"],
                min_line,
                min_side,
                known_width,
                known_length,
                color_image=color_image,
            )
            # Wall poché is a minority of a floor-plan sheet. A mask whose ink
            # covers a quarter of the page has read the room fill as wall, which
            # is what an inverted mask does to a dark-on-light drawing. Such a
            # mask encloses a few arbitrary blobs and would pass the layout gate
            # while losing every real room.
            if candidate["foreground_ratio"] > 0.22:
                probe = candidate["probe"]
                probe.setdefault("issues", []).append(
                    f"wall work covers {candidate['foreground_ratio']:.0%} of the "
                    "sheet, so floor or background fill is being read as wall"
                )
                probe["valid"] = False

        def layout_distance(a: Dict, b: Dict) -> int:
            probe_a, probe_b = a.get("probe") or {}, b.get("probe") or {}
            if len(probe_a.get("rooms") or []) != len(probe_b.get("rooms") or []):
                return 2
            footprint_a = probe_a.get("footprint_m") or {}
            footprint_b = probe_b.get("footprint_m") or {}
            if not footprint_a or not footprint_b:
                return 2
            for axis in ("width", "height"):
                value = footprint_a.get(axis, 0) or 0
                reference = footprint_b.get(axis, 0) or 0
                if reference <= 0 or abs(value - reference) / reference > 0.05:
                    return 1
            coverage_a = probe_a.get("coverage") or 0
            coverage_b = probe_b.get("coverage") or 0
            if abs(coverage_a - coverage_b) > 0.05:
                return 1
            return 0

        valid = [c for c in candidates if c.get("probe") and c["probe"].get("valid")]
        clusters: List[List[Dict]] = []
        for candidate in sorted(valid, key=lambda item: item["score"], reverse=True):
            for cluster in clusters:
                if layout_distance(candidate, cluster[0]) <= 1:
                    cluster.append(candidate)
                    break
            else:
                clusters.append([candidate])

        def cluster_key(cluster: List[Dict]) -> Tuple[float, float]:
            # Consensus across thresholds is evidence that a layout is stable,
            # but a layout that loses rooms to a missing facade is reproduced
            # just as faithfully as an intact one. Rank by the completeness of
            # the layout the cluster actually produces and give agreement only
            # a bounded bonus, so it cannot outweigh a materially better parse.
            layout_score = max(
                float(item["probe"].get("score") or 0) for item in cluster
            )
            consensus = min(len(cluster) - 1, 3) * 0.10
            return (
                round(layout_score + consensus, 4),
                max(item["score"] for item in cluster),
            )

        best: Dict
        cluster_size = 0
        cluster_count = 0
        if clusters:
            best_cluster = max(clusters, key=cluster_key)
            cluster_size = len(best_cluster)
            cluster_count = len(clusters)
            best = max(
                best_cluster,
                key=lambda item: (
                    float(item["probe"].get("score") or 0),
                    item["score"],
                ),
            )
        else:
            # No candidate cleared the validity gate. Rank the fallback by the
            # completeness of the layout it actually produces: a leaked mask can
            # carry more ink yet fragment every room, while a cleaner threshold
            # traces the real partitions. Structural score only breaks ties.
            best = max(
                candidates,
                key=lambda item: (
                    float((item.get("probe") or {}).get("score") or 0),
                    item["score"],
                ),
            )
        probe = best.get("probe")
        layout_valid = bool(probe and probe.get("valid"))

        if best["inverted"]:
            warnings.append(
                "Floor plan appears to use light lines on a dark background; the parser "
                "inverted the image for analysis."
            )
        if best["foreground_ratio"] > 0.45:
            warnings.append(
                "The wall mask covers a large part of the image; floors or textures may "
                "be included. Detected walls were filtered by thickness."
            )
        if not layout_valid:
            rejected = [
                item["method"]
                for item in candidates
                if item.get("probe") and not item["probe"].get("valid")
            ]
            if rejected:
                warnings.append(
                    "No threshold produced a physically plausible room layout; the parser "
                    "used the most complete room layout available instead. Review the wall "
                    "preview."
                )

        candidate_summaries = []
        for item in sorted(candidates, key=lambda entry: entry["score"], reverse=True):
            item_probe = item.get("probe") or {}
            candidate_summaries.append(
                {
                    "method": item["method"],
                    "threshold": item["threshold"],
                    "inverted": item["inverted"],
                    "foreground_ratio": round(item["foreground_ratio"], 4),
                    "structural_score": round(item["score"], 2),
                    "rooms": len(item_probe.get("rooms") or []),
                    "layout_valid": bool(item_probe.get("valid")),
                    "layout_issues": item_probe.get("issues") or [],
                    "footprint_m": item_probe.get("footprint_m"),
                    "scale_pixels_per_meter": item_probe.get("scale_pixels_per_meter"),
                    "room_coverage": item_probe.get("coverage"),
                    "border_leak_ratio": item_probe.get("border_leak_ratio"),
                    "selected": item is best,
                }
            )

        meta = {
            "method": best["method"],
            "threshold": best["threshold"],
            "inverted": best["inverted"],
            "foreground_ratio": round(best["foreground_ratio"], 4),
            "score": round(best["score"], 2),
            "candidate_count": len(candidates),
            "selection": "layout_validated" if layout_valid else "structural_score",
            "requested_polarity": requested_polarity,
            "layout_clusters": cluster_count,
            "selected_cluster_size": cluster_size,
            "selected_layout": {
                "valid": layout_valid,
                "rooms": len(probe.get("rooms") or []) if probe else 0,
                "issues": probe.get("issues") if probe else [],
                "score": round(float(probe.get("score") or 0.0), 3) if probe else 0.0,
            },
            "candidates": candidate_summaries[:8],
        }
        return best["mask"], meta, probe

    def _strip_annotations(
        self, mask: np.ndarray, min_side: int
    ) -> Tuple[np.ndarray, Dict]:
        """Remove room captions and symbols that are not part of the wall network.

        Lettering is drawn as thick as a wall stroke, so neither thickness nor
        length filtering separates it from walls.  Captions are, however,
        disconnected ink blobs that either contain letter counters (holes) or
        are compact blocks with text-like proportions.  Left in place their
        strokes are scanned as short wall runs, and gap sealing then welds
        those runs into a full partition straight through a room.
        """
        binary = (mask > 0).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
        if count <= 1:
            return mask, {"components": 0, "removed": 0}
        height, width = mask.shape
        image_area = float(height * width)
        cleaned = mask.copy()
        removed: List[Dict] = []
        for index in range(1, count):
            x = int(stats[index, cv2.CC_STAT_LEFT])
            y = int(stats[index, cv2.CC_STAT_TOP])
            w = int(stats[index, cv2.CC_STAT_WIDTH])
            h = int(stats[index, cv2.CC_STAT_HEIGHT])
            area = int(stats[index, cv2.CC_STAT_AREA])
            span = max(w, h)
            fill = area / float(max(1, w * h))
            component = (labels[y : y + h, x : x + w] == index).astype(np.uint8)
            contours, hierarchy = cv2.findContours(
                component, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE
            )
            holes = 0
            if hierarchy is not None:
                holes = int(sum(1 for item in hierarchy[0] if item[3] >= 0))
            small = span <= 0.35 * min_side and area <= 0.02 * image_area
            # Text words sit in a narrow band of heights and never turn into
            # the needle-thin proportions of a wall stroke or window line.
            text_like = (
                span <= 0.2 * min_side
                and area <= 0.008 * image_area
                and min(w, h) >= 0.012 * min_side
                and fill >= 0.35
                and span <= 6 * max(1, min(w, h))
            )
            # A wall stopped by a doorway is left as a solid rectangular stub.
            # At small spans it looks exactly like a lettering block, but it is
            # solid wall-thickness bar work; word blocks are not solid and keep
            # their letter counters.
            wall_stub = (
                holes == 0
                and fill >= 0.85
                and min(w, h) >= 4
                and span >= 4 * max(1, min(w, h))
            )
            if wall_stub:
                continue
            if (small and holes >= 2) or text_like:
                cleaned[labels == index] = 0
                removed.append(
                    {
                        "bbox": [x, y, w, h],
                        "area": area,
                        "holes": holes,
                        "reason": "lettering" if holes >= 2 else "symbol",
                    }
                )
        return cleaned, {"components": count - 1, "removed": len(removed)}

    def _probe_layout(
        self,
        mask: np.ndarray,
        min_line: int,
        min_side: int,
        known_width: Optional[float],
        known_length: Optional[float],
        color_image: Optional[np.ndarray] = None,
    ) -> Dict:
        mask, annotations = self._strip_annotations(mask, min_side)
        structural = self._extract_structural_bands(mask, min_line, min_side)
        segments = structural["segments"]
        probe: Dict = {
            "segments": segments,
            "structural": structural["diagnostics"],
            "annotations": annotations,
            "lines": [],
            "line_diagnostics": {},
            "bbox": None,
            "caps": None,
            "provisional_scale": None,
            "rooms": [],
            "coverage": 0.0,
            "border_leak_ratio": 0.0,
            "valid": False,
            "issues": [],
            "score": 0.0,
        }
        if not segments:
            probe["issues"].append("no structural wall runs")
            return probe

        lines, line_diagnostics = self._group_wall_lines(
            mask, segments, min_line, min_side, [], color_image=color_image
        )
        probe["lines"] = lines
        probe["line_diagnostics"] = line_diagnostics
        if not lines:
            probe["issues"].append("no stable wall lines")
            return probe

        bbox = self._bounds_of_lines(lines)
        probe["bbox"] = bbox
        if bbox["width"] < min_line * 2 or bbox["height"] < min_line * 2:
            probe["issues"].append("wall footprint too small")
            return probe

        provisional_scale = self._provisional_scale(
            bbox,
            known_width,
            known_length,
            thickness_hint=float(line_diagnostics.get("thickness_hint_px") or 0.0) or None,
        )
        probe["provisional_scale"] = provisional_scale
        door_max_px = max(10, int(MAX_SEALED_GAP_M * provisional_scale))
        thickness_hint = float(line_diagnostics.get("thickness_hint_px") or 1.0)
        # Door leaves span several wall thicknesses. This floor keeps doorway
        # sealing working when supplied dimensions imply a pixels-per-metre
        # scale far smaller than the drawing resolution.
        doorway_floor = int(math.ceil(thickness_hint * 5.5))
        caps = {
            "interior_px": max(
                door_max_px + max(4, int(0.01 * min_side)),
                int(0.05 * min_side),
                doorway_floor,
            ),
            "exterior_px": max(int(2.4 * door_max_px), int(0.22 * min_side)),
        }
        probe["caps"] = caps

        built = self._build_barrier(
            lines, mask, bbox, caps["interior_px"], caps["exterior_px"]
        )
        rooms, labels, _ = self._segment_rooms(built["barrier"], mask.shape, [])
        if self._border_leak_ratio(labels, bbox, mask.shape) > 0.45:
            closed, _ = self._close_facade_leaks(built["barrier"], bbox)
            closed_rooms, closed_labels, _ = self._segment_rooms(
                closed, mask.shape, []
            )
            if len(closed_rooms) > len(rooms):
                built["barrier"] = closed
                rooms, labels = closed_rooms, closed_labels
        if not rooms:
            probe["rooms"] = rooms
            probe["issues"].append("no enclosed rooms")
            return probe
        probe["border_leak_ratio"] = self._border_leak_ratio(labels, bbox, mask.shape)

        scale, _, _ = self._resolve_scale(
            bbox,
            rooms,
            known_width,
            known_length,
            [],
            thickness_hint=thickness_hint
            if thickness_hint >= MIN_STROKE_SCALE_PX
            else None,
        )
        # Judge the layout the parser will actually deliver: thin wall cavities
        # and tread slivers are dropped downstream, so counting them here would
        # reject a correct layout for fragments that never become rooms.
        rooms = self._drop_unusable_rooms(rooms, scale, [])
        probe["rooms"] = rooms
        if not rooms:
            probe["issues"].append("no room large enough to stand in")
            return probe
        probe["scale_pixels_per_meter"] = float(scale)
        width_m = bbox["width"] / scale
        height_m = bbox["height"] / scale
        probe["footprint_m"] = {"width": round(width_m, 2), "height": round(height_m, 2)}
        footprint_area = bbox["width"] * bbox["height"]
        coverage = sum(room["area_px"] for room in rooms) / float(footprint_area or 1)
        probe["coverage"] = round(coverage, 3)
        median_side_m = float(
            np.median([min(room["bounds_px"][2], room["bounds_px"][3]) for room in rooms])
        ) / scale
        probe["median_room_min_side_m"] = round(median_side_m, 2)

        issues = probe["issues"]
        if not 3.0 <= width_m <= 35.0 or not 3.0 <= height_m <= 45.0:
            issues.append(
                f"implausible building size {width_m:.1f}x{height_m:.1f} m"
            )
        if not 1.0 <= median_side_m <= 12.0:
            issues.append(f"implausible median room width {median_side_m:.1f} m")
        if not 0.25 <= coverage <= 0.97:
            issues.append(f"implausible room coverage {coverage:.0%}")
        if coverage >= 0.9 and len(rooms) <= 2:
            # Nearly the whole floor resolving to one open area means the
            # barrier closed every interior doorway gap, merging the rooms
            # behind them. A real open-plan storey would still carry the
            # partition stubs that produced the wall lines driving this parse.
            issues.append(
                f"{coverage:.0%} of the floor is one open area in "
                f"{len(rooms)} room(s); interior partitions are missing"
            )
        leak_ratio = float(probe.get("border_leak_ratio") or 0.0)
        if leak_ratio > 0.45:
            issues.append(
                f"{leak_ratio:.0%} of the building outline is open to the page border "
                "(a facade wall is missing)"
            )
        if len(rooms) >= 4:
            room_area = float(sum(room["area_px"] for room in rooms) or 1)
            largest_share = max(room["area_px"] for room in rooms) / room_area
            # Open-plan living/dining areas legitimately dominate a storey, so
            # only a room that swallows well over half the floor is evidence
            # that a partition was lost.
            if largest_share > 0.6:
                issues.append(
                    f"one room holds {largest_share:.0%} of all room area, so interior "
                    "walls between it and the adjacent rooms are missing"
                )
        room_density_limit = max(4.0, (width_m * height_m) / 6.0)
        if len(rooms) > room_density_limit:
            issues.append(f"{len(rooms)} room fragments for a {width_m * height_m:.0f} m2 plan")

        probe["valid"] = not issues
        probe["score"] = round(
            coverage + min(0.25, len(rooms) / 40.0), 4
        )
        return probe

    @staticmethod
    def _border_leak_ratio(
        labels: np.ndarray, bbox: Dict, image_shape: Tuple[int, int]
    ) -> float:
        """Share of the building outline whose free space reaches the page border.

        A closed facade keeps the page background out of the wall bounding box.
        When a facade run is missing, the flood fill runs from the outside into
        the building and whole rooms dissolve into the background, so the parsed
        layout loses rooms that are clearly drawn on the sheet.
        """
        height, width = image_shape
        border_labels = set(labels[0, :].tolist()) | set(labels[-1, :].tolist())
        border_labels |= set(labels[:, 0].tolist()) | set(labels[:, -1].tolist())
        border_labels.discard(0)
        if not border_labels:
            return 0.0
        x0 = max(0, int(bbox["x"]))
        y0 = max(0, int(bbox["y"]))
        x1 = min(width, int(bbox["x"] + bbox["width"]))
        y1 = min(height, int(bbox["y"] + bbox["height"]))
        if x1 <= x0 or y1 <= y0:
            return 0.0
        crop = labels[y0:y1, x0:x1]
        open_labels = np.fromiter(border_labels, dtype=crop.dtype)
        leaks = np.isin(crop, open_labels)
        return float(np.count_nonzero(leaks)) / float(crop.size)

    def _mask_structure_score(
        self, binary: np.ndarray, min_line: int, max_thickness: int
    ) -> Tuple[float, Dict]:
        horizontal, vertical = self._classify_structural(binary, min_line)
        segments = self._segments_from_structural(
            horizontal, vertical, min_line, max_thickness
        )
        total_length = sum(segment["length_px"] for segment in segments)
        foreground = max(1, int(np.count_nonzero(binary)))
        structural_ratio = sum(
            segment["length_px"] * max(1, segment["thickness_px"]) for segment in segments
        ) / foreground
        score = total_length * (0.5 + min(1.0, structural_ratio))
        return float(score), {
            "segments": len(segments),
            "total_wall_length": int(total_length),
            "structural_ratio": round(float(structural_ratio), 3),
        }

    def _classify_structural(
        self, mask: np.ndarray, min_line: int, ratio: float = 2.0
    ) -> Tuple[np.ndarray, np.ndarray]:
        horizontal_runs = _run_lengths(mask)
        vertical_runs = _run_lengths(mask.T).T
        horizontal = (
            (horizontal_runs >= min_line)
            & (horizontal_runs >= ratio * np.maximum(1, vertical_runs))
        ).astype(np.uint8) * 255
        vertical = (
            (vertical_runs >= min_line)
            & (vertical_runs >= ratio * np.maximum(1, horizontal_runs))
        ).astype(np.uint8) * 255
        return horizontal, vertical

    def _segments_from_structural(
        self,
        horizontal: np.ndarray,
        vertical: np.ndarray,
        min_line: int,
        max_thickness: int,
    ) -> List[Dict]:
        segments: List[Dict] = []
        for mask, orientation in ((horizontal, "horizontal"), (vertical, "vertical")):
            count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
            for index in range(1, count):
                x, y, w, h, area = (
                    int(stats[index, cv2.CC_STAT_LEFT]),
                    int(stats[index, cv2.CC_STAT_TOP]),
                    int(stats[index, cv2.CC_STAT_WIDTH]),
                    int(stats[index, cv2.CC_STAT_HEIGHT]),
                    int(stats[index, cv2.CC_STAT_AREA]),
                )
                if area < min_line:
                    continue
                if orientation == "horizontal":
                    if w < min_line or h > max_thickness:
                        continue
                    segments.append(
                        {
                            "orientation": orientation,
                            "start_px": [x, y + h // 2],
                            "end_px": [x + w, y + h // 2],
                            "thickness_px": h,
                            "length_px": w,
                        }
                    )
                else:
                    if h < min_line or w > max_thickness:
                        continue
                    segments.append(
                        {
                            "orientation": orientation,
                            "start_px": [x + w // 2, y],
                            "end_px": [x + w // 2, y + h],
                            "thickness_px": w,
                            "length_px": h,
                        }
                    )
        return segments

    def _extract_structural_bands(
        self, mask: np.ndarray, min_line: int, min_side: int
    ) -> Dict:
        horizontal, vertical = self._classify_structural(mask, min_line)
        max_thickness = max(6, int(0.12 * min_side))
        segments = self._segments_from_structural(
            horizontal, vertical, min_line, max_thickness
        )
        return {
            "segments": segments,
            "diagnostics": {
                "horizontal_pixels": int(np.count_nonzero(horizontal)),
                "vertical_pixels": int(np.count_nonzero(vertical)),
                "segments": len(segments),
                "max_thickness_px": max_thickness,
            },
        }

    # ------------------------------------------------------------------
    # Wall lines and gap scanning
    # ------------------------------------------------------------------
    def _group_wall_lines(
        self,
        wall_mask: np.ndarray,
        segments: List[Dict],
        min_line: int,
        min_side: int,
        warnings: List[str],
        color_image: Optional[np.ndarray] = None,
    ) -> Tuple[List[Dict], Dict]:
        clusters: List[Dict] = []
        for orientation in ("horizontal", "vertical"):
            group = [s for s in segments if s["orientation"] == orientation]
            group.sort(key=lambda s: s["start_px"][1] if orientation == "horizontal" else s["start_px"][0])
            line_clusters: List[Dict] = []
            for segment in group:
                position = (
                    segment["start_px"][1]
                    if orientation == "horizontal"
                    else segment["start_px"][0]
                )
                placed = False
                for cluster in line_clusters:
                    tolerance = max(
                        3, int(0.5 * min(segment["thickness_px"], cluster["thickness_px"]))
                    )
                    if abs(position - cluster["pos"]) <= tolerance:
                        cluster["segments"].append(segment)
                        cluster["pos"] = float(
                            np.mean(
                                [
                                    item["start_px"][1]
                                    if orientation == "horizontal"
                                    else item["start_px"][0]
                                    for item in cluster["segments"]
                                ]
                            )
                        )
                        cluster["thickness_px"] = int(
                            round(
                                np.median(
                                    [item["thickness_px"] for item in cluster["segments"]]
                                )
                            )
                        )
                        placed = True
                        break
                if not placed:
                    line_clusters.append(
                        {
                            "orientation": orientation,
                            "pos": float(position),
                            "thickness_px": segment["thickness_px"],
                            "segments": [segment],
                        }
                    )
            clusters.extend(line_clusters)

        weighted = [
            segment["thickness_px"]
            for segment in segments
            for _ in range(max(1, segment["length_px"] // 8))
            if segment["length_px"] >= min_line
        ]
        thickness_hint = float(np.median(weighted)) if weighted else 1.0
        # Wall poché is the thickest repeated stroke on a plan. Thinner runs are
        # furniture outlines, door leaves and dashed dimension strings; keeping
        # them lets gap sealing fabricate walls through the middle of a room.
        min_line_thickness = (
            max(2, int(math.ceil(thickness_hint * 0.65))) if thickness_hint >= 3 else 1
        )
        thin_line_thickness = (
            max(3, int(math.ceil(thickness_hint * 0.45))) if thickness_hint >= 3 else 1
        )

        def cluster_span(cluster: Dict) -> Tuple[int, int]:
            if cluster["orientation"] == "horizontal":
                return (
                    min(item["start_px"][0] for item in cluster["segments"]),
                    max(item["end_px"][0] for item in cluster["segments"]),
                )
            return (
                min(item["start_px"][1] for item in cluster["segments"]),
                max(item["end_px"][1] for item in cluster["segments"]),
            )

        def abuts(walls: List[Dict], orientation: str, pos: int, along: int, tol: int) -> bool:
            """Whether the wall cross-section at (along, pos) meets a drawn wall."""
            for wall in walls:
                if wall["orientation"] == orientation:
                    continue
                if abs(int(wall["pos"]) - along) > tol:
                    continue
                low, high = cluster_span(wall)
                if low - tol <= pos <= high + tol:
                    return True
            return False

        lines: List[Dict] = []
        thin_pending: List[Dict] = []
        thin_kept = 0
        for cluster in clusters:
            total_segment_length = sum(item["length_px"] for item in cluster["segments"])
            if total_segment_length < max(min_line, int(0.02 * min_side)):
                continue
            if cluster["thickness_px"] < min_line_thickness:
                if cluster["thickness_px"] >= thin_line_thickness:
                    thin_pending.append(cluster)
                continue
            intervals = self._scan_wall_line(wall_mask, cluster, min_line)
            if not intervals:
                continue
            cluster["intervals"] = intervals
            cluster["pos"] = int(round(cluster["pos"]))
            cluster["thickness_px"] = max(1, int(cluster["thickness_px"]))
            lines.append(cluster)

        # Some plans draw interior partitions at half the facade's line weight.
        # Dropping them wholesale merges every room behind a doorway into one
        # component, so a thin run is kept when it is long and both of its ends
        # meet a drawn wall; furniture outlines and dimension strings do not
        # bridge two walls, and a sparse wall network is itself the evidence
        # that the thick strokes alone are incomplete.
        if thin_pending and len(lines) < 18:
            tol = max(3, int(round(thickness_hint)))
            span_floor = max(4 * int(round(thickness_hint)), int(0.15 * min_side))
            strong = list(lines)
            thin_kept = 0
            for cluster in thin_pending:
                low, high = cluster_span(cluster)
                if high - low < span_floor:
                    continue
                if cluster["orientation"] == "horizontal":
                    ends = (
                        abuts(strong, "vertical", int(cluster["pos"]), low, tol)
                        and abuts(strong, "vertical", int(cluster["pos"]), high, tol)
                    )
                else:
                    ends = (
                        abuts(strong, "horizontal", int(cluster["pos"]), low, tol)
                        and abuts(strong, "horizontal", int(cluster["pos"]), high, tol)
                    )
                if not ends:
                    continue
                intervals = self._scan_wall_line(wall_mask, cluster, min_line)
                if not intervals:
                    continue
                cluster["intervals"] = intervals
                cluster["pos"] = int(round(cluster["pos"]))
                cluster["thickness_px"] = max(1, int(cluster["thickness_px"]))
                lines.append(cluster)
                thin_kept += 1

        if not lines:
            warnings.append(
                "No stable wall lines were found; check that the plan is orthographic and "
                "that wall thickness is consistent."
            )
        lines, decorative_diagnostics = self._drop_decorative_runs(
            lines, wall_mask, color_image, min_side, warnings
        )
        if not lines:
            warnings.append(
                "No stable wall lines remained after colour filtering; check that walls "
                "are drawn in a neutral tone."
            )
        diagnostics = {
            "thickness_hint_px": round(thickness_hint, 2),
            "minimum_line_thickness_px": min_line_thickness,
            "candidate_clusters": len(clusters),
            "kept_lines": len(lines),
            "thin_lines_kept": thin_kept if thin_pending else 0,
            **decorative_diagnostics,
        }
        return lines, diagnostics

    def _drop_decorative_runs(
        self,
        lines: List[Dict],
        wall_mask: np.ndarray,
        color_image: Optional[np.ndarray],
        min_side: int,
        warnings: List[str],
    ) -> Tuple[List[Dict], Dict]:
        """Drop decorative wall-line runs by ink colour.

        Furniture, door leaves and dimension strings are tinted differently from
        the wall poché (red beds on a tan plan, bright orange door leaves).  Those
        runs sit collinear with real walls, so they survive thickness filtering
        and then gap sealing welds them into full-height phantom partitions.  The
        wall colour is taken from the dominant ink cluster on the sheet, so this
        adapts to any palette instead of assuming black-on-white line work.
        """
        if (
            color_image is None
            or color_image.shape[:2] != wall_mask.shape[:2]
            or not lines
        ):
            return lines, {"decorative_filter": "unavailable"}

        hsv = cv2.cvtColor(color_image, cv2.COLOR_BGR2HSV)
        hue = hsv[:, :, 0].astype(np.int16)
        saturation = hsv[:, :, 1]
        near_white = np.min(color_image, axis=2) >= 235
        ink = (wall_mask > 0) & ~near_white
        height, width = wall_mask.shape

        def run_color(line: Dict, start: int, end: int) -> Optional[Tuple[float, float]]:
            pos = int(round(line["pos"]))
            half = max(1, int(line["thickness_px"]) // 2) + 1
            if line["orientation"] == "horizontal":
                lo, hi = max(0, pos - half), min(height, pos + half + 1)
                cols = slice(max(0, start), min(width, end))
                hues = hue[lo:hi, cols][ink[lo:hi, cols]]
                sats = saturation[lo:hi, cols][ink[lo:hi, cols]]
            else:
                lo, hi = max(0, pos - half), min(width, pos + half + 1)
                rows = slice(max(0, start), min(height, end))
                hues = hue[rows, lo:hi][ink[rows, lo:hi]]
                sats = saturation[rows, lo:hi][ink[rows, lo:hi]]
            if hues.size < 8:
                return None
            return float(np.median(hues)), float(np.median(sats))

        def hue_distance(a: float, b: float) -> float:
            gap = abs(a - b) % 180.0
            return min(gap, 180.0 - gap)

        samples: List[Tuple[Dict, int, float, float, int]] = []
        for line in lines:
            for index, (start, end) in enumerate(line["intervals"]):
                color = run_color(line, start, end)
                if color is None:
                    continue
                samples.append((line, index, color[0], color[1], int(end - start)))

        if not samples:
            return lines, {"decorative_filter": "skipped_no_samples"}

        # The reference colour must come from the building's own line work.
        # Bounding-box-edge runs are unreliable: on presentation sheets the
        # outer edge is a red dimension string or a green plot boundary, and
        # calibrating from it makes the filter drop the tan walls instead of
        # the annotation. Weight every run by its length and keep the
        # dominant ink cluster, which is the wall poché on any real plan.
        bins = np.zeros(15)
        for _, _, hue_value, sat_value, length in samples:
            if sat_value < 40:
                continue
            bins[min(14, int(float(hue_value) // 12))] += length
        if float(bins.max()) <= 0:
            return lines, {"decorative_filter": "skipped_neutral_walls"}
        best_bin = int(bins.argmax())
        cluster = [
            (hue_value, sat_value, length)
            for _, _, hue_value, sat_value, length in samples
            if sat_value >= 40 and int(float(hue_value) // 12) == best_bin
        ]
        if not cluster:
            return lines, {"decorative_filter": "skipped_neutral_walls"}
        reference_hue = float(np.median([item[0] for item in cluster]))
        reference_sat = float(np.median([item[1] for item in cluster]))
        if reference_sat < 50:
            # Neutral (black/grey) walls carry no usable hue; the mask is already
            # clean, so leave it alone rather than invent a colour reference.
            return lines, {"decorative_filter": "skipped_neutral_walls"}

        min_hue_distance = 10.0
        saturation_excess = 60.0
        minimum_length = max(14, int(0.02 * min_side))
        drop = set()
        for line, index, run_hue, run_sat, _ in samples:
            start, end = line["intervals"][index]
            if end - start < minimum_length:
                continue
            chromatic_drift = (
                run_sat >= 60.0
                and hue_distance(run_hue, reference_hue) > min_hue_distance
            )
            oversaturated = run_sat >= reference_sat + saturation_excess
            if chromatic_drift or oversaturated:
                drop.add((id(line), index))

        if not drop:
            return lines, {
                "decorative_filter": "applied",
                "hue_reference": round(reference_hue, 1),
                "saturation_reference": round(reference_sat, 1),
                "runs_dropped": 0,
            }

        total_length = sum(end - start for line in lines for start, end in line["intervals"])
        dropped_length = sum(
            line["intervals"][index][1] - line["intervals"][index][0]
            for line, index, _, _, _ in samples
            if (id(line), index) in drop
        )
        ratio = dropped_length / float(total_length or 1)
        if ratio > 0.6:
            warnings.append(
                "Most wall runs are strongly coloured; colour filtering was skipped "
                "so the building outline is not removed."
            )
            return lines, {
                "decorative_filter": "rejected",
                "hue_reference": round(reference_hue, 1),
                "saturation_reference": round(reference_sat, 1),
                "dropped_length_ratio": round(ratio, 3),
            }

        kept_lines: List[Dict] = []
        for line in lines:
            intervals = [
                interval
                for index, interval in enumerate(line["intervals"])
                if (id(line), index) not in drop
            ]
            if intervals:
                line["intervals"] = intervals
                kept_lines.append(line)
        return kept_lines, {
            "decorative_filter": "applied",
            "hue_reference": round(reference_hue, 1),
            "saturation_reference": round(reference_sat, 1),
            "hue_threshold": round(min_hue_distance, 1),
            "saturation_threshold": round(reference_sat + saturation_excess, 1),
            "runs_dropped": len(drop),
            "dropped_length_ratio": round(ratio, 3),
        }

    def _scan_wall_line(
        self, wall_mask: np.ndarray, line: Dict, min_line: int
    ) -> List[Tuple[int, int]]:
        orientation = line["orientation"]
        position = int(round(line["pos"]))
        thickness = max(1, int(line["thickness_px"]))
        half = thickness // 2
        margin = 1
        if orientation == "horizontal":
            lower = max(0, position - half - margin)
            upper = min(wall_mask.shape[0], position + half + margin + 1)
            band = wall_mask[lower:upper, :]
            coverage = (band > 0).sum(axis=0)
        else:
            lower = max(0, position - half - margin)
            upper = min(wall_mask.shape[1], position + half + margin + 1)
            band = wall_mask[:, lower:upper]
            coverage = (band > 0).sum(axis=1)

        required = max(1, int(math.ceil(thickness * 0.4)))
        present = (coverage >= required).astype(np.uint8)
        if present.size == 0:
            return []
        present = cv2.morphologyEx(
            present.reshape(1, -1), cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8)
        ).reshape(-1)
        changes = np.flatnonzero(np.diff(np.concatenate(([0], present, [0]))))
        intervals = [
            (int(start), int(end))
            for start, end in zip(changes[::2], changes[1::2])
            if end - start >= 3
        ]
        merged: List[Tuple[int, int]] = []
        for start, end in intervals:
            if merged and start - merged[-1][1] <= 2:
                merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
        minimum_length = max(4, min_line // 2)
        return [item for item in merged if item[1] - item[0] >= minimum_length]

    def _facade_bbox(self, segments: List[Dict], fallback: Dict) -> Dict:
        """Outermost building envelope from the longest wall lines.

        The raw line bounding box also catches dimension arrows, captions and
        furniture fragments, which inflates the footprint and shifts the sheet
        origin by a metre or more — and two storeys of one house then no longer
        share a coordinate frame. Only segments at least a third as long as the
        longest segment in their orientation can lie on the facade, so the
        envelope is taken from those alone.
        """
        if not segments:
            return fallback
        limits: Dict[str, float] = {}
        lengths: Dict[str, List] = {"horizontal": [], "vertical": []}
        for seg in segments:
            orientation = seg.get("orientation")
            start = seg.get("start_px") or []
            end = seg.get("end_px") or []
            if orientation not in lengths or len(start) < 2 or len(end) < 2:
                continue
            length = math.hypot(float(end[0]) - float(start[0]), float(end[1]) - float(start[1]))
            lengths[orientation].append((length, seg, start, end))
        for orientation, entries in lengths.items():
            if entries:
                limits[orientation] = max(entry[0] for entry in entries) * 0.35
        xs: List[float] = []
        ys: List[float] = []
        for orientation, entries in lengths.items():
            for length, seg, start, end in entries:
                if length < limits.get(orientation, 0):
                    continue
                half = float(seg.get("thickness_px") or 0.0) / 2.0
                if orientation == "horizontal":
                    xs.extend([float(start[0]), float(end[0])])
                    ys.extend([float(start[1]) - half, float(start[1]) + half])
                else:
                    xs.extend([float(start[0]) - half, float(start[0]) + half])
                    ys.extend([float(start[1]), float(end[1])])
        if not xs or not ys:
            return fallback
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        width, height = x1 - x0, y1 - y0
        if width < fallback["width"] * 0.5 or height < fallback["height"] * 0.5:
            return fallback
        return {
            "x": int(round(x0)),
            "y": int(round(y0)),
            "width": int(round(width)),
            "height": int(round(height)),
        }

    def _bounds_of_lines(self, lines: List[Dict]) -> Dict:
        xs: List[float] = []
        ys: List[float] = []
        for line in lines:
            half = line["thickness_px"] / 2.0
            for start, end in line["intervals"]:
                if line["orientation"] == "horizontal":
                    xs.extend([start, end])
                    ys.extend([line["pos"] - half, line["pos"] + half])
                else:
                    ys.extend([start, end])
                    xs.extend([line["pos"] - half, line["pos"] + half])
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        return {
            "x": int(round(min_x)),
            "y": int(round(min_y)),
            "width": int(round(max_x - min_x)),
            "height": int(round(max_y - min_y)),
        }

    def _make_wall_segments(self, lines: List[Dict], walls_bbox: Dict) -> List[Dict]:
        segments: List[Dict] = []
        boundary_tolerance = 0.0
        for line in lines:
            orientation = line["orientation"]
            if orientation == "horizontal":
                exterior = min(
                    abs(line["pos"] - walls_bbox["y"]),
                    abs(line["pos"] - (walls_bbox["y"] + walls_bbox["height"])),
                ) <= max(8, line["thickness_px"])
            else:
                exterior = min(
                    abs(line["pos"] - walls_bbox["x"]),
                    abs(line["pos"] - (walls_bbox["x"] + walls_bbox["width"])),
                ) <= max(8, line["thickness_px"])
            line["exterior"] = bool(exterior)
            for start, end in line["intervals"]:
                if end - start <= 1:
                    continue
                if orientation == "horizontal":
                    start_px = [int(start), int(line["pos"])]
                    end_px = [int(end), int(line["pos"])]
                else:
                    start_px = [int(line["pos"]), int(start)]
                    end_px = [int(line["pos"]), int(end)]
                segments.append(
                    {
                        "id": len(segments),
                        "orientation": orientation,
                        "start_px": start_px,
                        "end_px": end_px,
                        "thickness_px": int(line["thickness_px"]),
                        "length_px": int(end - start),
                        "exterior": bool(exterior),
                    }
                )
        return segments

    # ------------------------------------------------------------------
    # Barrier and adaptive segmentation
    # ------------------------------------------------------------------
    def _segmentation_attempts(self, seal_caps: Dict, style: str = "auto") -> List[Dict]:
        primary = {
            "name": "primary",
            "kernel": 0,
            "interior_px": seal_caps["interior_px"],
            "exterior_px": seal_caps["exterior_px"],
        }
        close_3 = {
            "name": "morph_close_3",
            "kernel": 3,
            "interior_px": seal_caps["interior_px"],
            "exterior_px": seal_caps["exterior_px"],
        }
        wide = {
            "name": "seal_wide_exterior_and_interior",
            "kernel": 0,
            "seal_all": True,
            "interior_px": int(seal_caps["interior_px"] * 1.8),
            "exterior_px": int(seal_caps["exterior_px"] * 1.8),
        }
        close_5 = {
            "name": "morph_close_5",
            "kernel": 5,
            "seal_all": True,
            "interior_px": int(seal_caps["interior_px"] * 1.8),
            "exterior_px": int(seal_caps["exterior_px"] * 1.8),
        }
        close_9 = {
            "name": "morph_close_9",
            "kernel": 9,
            "seal_all": True,
            "interior_px": int(seal_caps["interior_px"] * 2.2),
            "exterior_px": int(seal_caps["exterior_px"] * 2.2),
        }
        if style == "minimal":
            return [primary, close_3]
        if style == "aggressive":
            return [wide, close_5, close_9, primary]
        return [primary, close_3, wide, close_5, close_9]

    def _build_barrier(
        self,
        lines: List[Dict],
        wall_mask: np.ndarray,
        walls_bbox: Dict,
        interior_seal_px: int,
        exterior_seal_px: int,
    ) -> Dict:
        height, width = wall_mask.shape
        barrier = np.zeros((height, width), dtype=np.uint8)
        wall_segments = self._make_wall_segments(lines, walls_bbox)
        gaps: List[Dict] = []
        # A doorway is flanked by wall runs. Short runs on both sides are dashes
        # or furniture outlines, and sealing across them invents a wall that
        # splits a room in two.
        min_seal_flank = max(10, int(MIN_SEAL_FLANK_RATIO * min(height, width)))

        for line in lines:
            orientation = line["orientation"]
            position = int(line["pos"])
            thickness = max(1, int(line["thickness_px"]))
            half = thickness // 2
            intervals = line["intervals"]
            for start, end in intervals:
                if orientation == "horizontal":
                    cv2.rectangle(
                        barrier, (start, position - half), (end, position + half), 255, -1
                    )
                else:
                    cv2.rectangle(
                        barrier, (position - half, start), (position + half, end), 255, -1
                    )
            seal_cap = exterior_seal_px if line.get("exterior") else interior_seal_px
            for (start_a, end_a), (start_b, end_b) in zip(intervals, intervals[1:]):
                gap_width = start_b - end_a
                if gap_width <= 0:
                    continue
                flank_a = end_a - start_a
                flank_b = end_b - start_b
                flank_short = min(flank_a, flank_b)
                flank_long = max(flank_a, flank_b)
                drawing_gap = gap_width <= max(3, half)
                # A doorway leaves wall on both sides. Two long runs are a
                # doorway; one long run plus a jamb-length stub is the same
                # opening drawn against a perpendicular wall. A long run facing
                # a wall's cross-section (a short stub) is room interior, and
                # sealing it partitions a closet or splits a room in two.
                jamb_length = max(3, int(1.5 * thickness))
                if line.get("exterior"):
                    # The facade must stay closed: an opening in it is a real
                    # door or window even when the drawn pier beside it is short.
                    doorway_flanked = flank_long >= min_seal_flank
                else:
                    doorway_flanked = flank_short >= min_seal_flank or (
                        flank_long >= 2 * min_seal_flank
                        and flank_short >= jamb_length
                    )
                sealed = gap_width <= seal_cap and (drawing_gap or doorway_flanked)
                gap = {
                    "id": len(gaps),
                    "orientation": orientation,
                    "line_px": position,
                    "span_px": [int(end_a), int(start_b)],
                    "width_px": int(gap_width),
                    "wall_thickness_px": thickness,
                    "exterior": bool(line.get("exterior")),
                    "sealed": bool(sealed),
                    "seal_reason": (
                        "drawing_gap"
                        if drawing_gap
                        else ("opening_candidate" if sealed else "open_passage")
                    ),
                    "rooms": [None, None],
                    "kind": None,
                    "arc_support": 0.0,
                }
                gaps.append(gap)
                if sealed:
                    if orientation == "horizontal":
                        cv2.rectangle(
                            barrier,
                            (end_a, position - half - 1),
                            (start_b, position + half + 1),
                            255,
                            -1,
                        )
                    else:
                        cv2.rectangle(
                            barrier,
                            (position - half - 1, end_a),
                            (position + half + 1, start_b),
                            255,
                            -1,
                        )

        if np.count_nonzero(barrier):
            barrier = cv2.morphologyEx(
                barrier, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)
            )
        return {"barrier": barrier, "gaps": gaps, "wall_segments": wall_segments}

    def _close_facade_leaks(
        self,
        barrier: np.ndarray,
        bbox: Optional[Dict],
        max_passes: int = 4,
    ) -> Tuple[np.ndarray, int]:
        """Seal facade gaps the drawn wall work leaves open to the page border.

        A facade drawn as a thin parapet or a run of windows can be missed by
        the wall-line scan, so the page background floods into the building and
        every room behind an open interior door dissolves into the exterior
        region.  The building envelope is the outer wall bounding box, so a gap
        that lets the background cross that envelope is missing wall work, not
        an interior passage.  Closing the envelope along only the leaking runs
        keeps the interior rooms segmentable without inventing interior walls.
        """
        if bbox is None or not barrier.size:
            return barrier, 0
        height, width = barrier.shape
        x0 = max(0, int(bbox["x"]))
        y0 = max(0, int(bbox["y"]))
        x1 = min(width - 1, int(round(bbox["x"] + bbox["width"])) - 1)
        y1 = min(height - 1, int(round(bbox["y"] + bbox["height"])) - 1)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return barrier, 0
        sealed = 0
        for _ in range(max_passes):
            free = (barrier == 0).astype(np.uint8)
            _, labels = cv2.connectedComponents(free, 4)
            border_labels = (
                set(labels[0, :].tolist())
                | set(labels[-1, :].tolist())
                | set(labels[:, 0].tolist())
                | set(labels[:, -1].tolist())
            )
            border_labels.discard(0)
            if not border_labels:
                break
            leaked = np.isin(labels, list(border_labels))
            runs: List[Tuple[str, int, int, int]] = []
            for y in (y0, y1):
                start = None
                for x in range(x0, x1 + 1):
                    if leaked[y, x]:
                        start = x if start is None else start
                    elif start is not None:
                        runs.append(("horizontal", y, start, x - 1))
                        start = None
                if start is not None:
                    runs.append(("horizontal", y, start, x1))
            for x in (x0, x1):
                start = None
                for y in range(y0, y1 + 1):
                    if leaked[y, x]:
                        start = y if start is None else start
                    elif start is not None:
                        runs.append(("vertical", x, start, y - 1))
                        start = None
                if start is not None:
                    runs.append(("vertical", x, start, y1))
            if not runs:
                break
            pad = 3
            for orientation, position, start, end in runs:
                low = max(0, start - pad)
                high = min((width if orientation == "horizontal" else height) - 1, end + pad)
                if orientation == "horizontal":
                    cv2.rectangle(
                        barrier,
                        (low, max(0, position - 1)),
                        (high, min(height - 1, position + 1)),
                        255,
                        -1,
                    )
                else:
                    cv2.rectangle(
                        barrier,
                        (max(0, position - 1), low),
                        (min(width - 1, position + 1), high),
                        255,
                        -1,
                    )
            sealed += len(runs)
        return barrier, sealed

    def _segment_rooms(
        self, barrier: np.ndarray, image_shape: Tuple[int, int], warnings: List[str]
    ) -> Tuple[List[Dict], np.ndarray, Dict]:
        height, width = image_shape
        free = cv2.bitwise_not(barrier)
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(free, 4)
        border_labels = set(labels[0, :].tolist()) | set(labels[-1, :].tolist())
        border_labels |= set(labels[:, 0].tolist()) | set(labels[:, -1].tolist())
        border_labels.discard(0)

        image_area = height * width
        min_area = max(500, int(0.0015 * image_area))
        border_area = sum(
            int(stats[label, cv2.CC_STAT_AREA])
            for label in border_labels
            if 0 <= label < count
        )
        rooms: List[Dict] = []
        for label in range(1, count):
            if label in border_labels:
                continue
            area = int(stats[label, cv2.CC_STAT_AREA])
            if area < min_area or area > 0.55 * image_area:
                continue
            x = int(stats[label, cv2.CC_STAT_LEFT])
            y = int(stats[label, cv2.CC_STAT_TOP])
            w = int(stats[label, cv2.CC_STAT_WIDTH])
            h = int(stats[label, cv2.CC_STAT_HEIGHT])
            # Work on the label's bounding box rather than the full sheet: the
            # distance transform and contour search are ~O(area), and a sheet
            # can carry a hundred labels.
            component = (labels[y : y + h, x : x + w] == label).astype(np.uint8) * 255
            distance = cv2.distanceTransform(component, cv2.DIST_L2, 5)
            _, max_val, _, max_loc = cv2.minMaxLoc(distance)
            if max_val < 3:
                continue
            contours, _ = cv2.findContours(component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not contours:
                continue
            contour = max(contours, key=cv2.contourArea)
            epsilon = max(1.5, 0.002 * cv2.arcLength(contour, True))
            approx = cv2.approxPolyDP(contour, epsilon, True).reshape(-1, 2) + np.array(
                [x, y], dtype=np.int32
            )
            if len(approx) < 4:
                approx = np.array(
                    [[x, y], [x + w, y], [x + w, y + h], [x, y + h]], dtype=np.int32
                )
            fill_ratio = area / float(max(1, w * h))
            rooms.append(
                {
                    "id": len(rooms),
                    "component_label": int(label),
                    "bounds_px": [x, y, w, h],
                    "center_px": [float(centroids[label][0]), float(centroids[label][1])],
                    "spawn_px": [float(max_loc[0] + x), float(max_loc[1] + y)],
                    "area_px": area,
                    "fill_ratio": round(fill_ratio, 3),
                    "polygon_px": [[int(px), int(py)] for px, py in approx],
                }
            )
        largest_area = max(
            (int(stats[label, cv2.CC_STAT_AREA]) for label in range(1, count)), default=0
        )
        return rooms, labels, {"border_area": int(border_area), "largest_area": int(largest_area)}

    @staticmethod
    def _reject_stairs_outside_envelope(
        stairs: List[Dict], walls_bbox: Dict, warnings: List[str]
    ) -> List[Dict]:
        """Drop stair-like raster regions outside the building outline.

        Page margins and the bitmap border can carry faint periodic bands that
        the tread scanner mistakes for a flight. Architecture cannot exist
        beyond the exterior walls, so a stair whose tread band leaves the
        detected wall envelope is not real and must not seed a stairwell room.
        """
        if not stairs or not walls_bbox:
            return stairs
        min_x = float(walls_bbox["x"])
        min_y = float(walls_bbox["y"])
        max_x = min_x + float(walls_bbox["width"])
        max_y = min_y + float(walls_bbox["height"])
        kept: List[Dict] = []
        rejected = 0
        for stair in stairs:
            box = stair.get("bbox_px")
            if not box or len(box) < 4:
                kept.append(stair)
                continue
            x, y, width, height = (float(value) for value in box[:4])
            if (
                x >= min_x
                and y >= min_y
                and x + width <= max_x
                and y + height <= max_y
            ):
                kept.append(stair)
            else:
                rejected += 1
        if rejected:
            warnings.append(
                f"Ignored {rejected} stair-like raster region(s) outside the "
                "building outline."
            )
        return kept

    @staticmethod
    def _drop_unusable_rooms(
        rooms: List[Dict], scale: float, warnings: List[str]
    ) -> List[Dict]:
        """Remove wall cavities that are too narrow to be a real room.

        Raster sealing sometimes leaves a thin strip between two wall runs.
        Keeping it creates a phantom room that no player can enter.
        """
        if scale <= 0 or not rooms:
            return rooms
        kept: List[Dict] = []
        dropped: List[Dict] = []
        for room in rooms:
            _, _, width_px, height_px = room["bounds_px"]
            area_m2 = float(room["area_px"]) / (scale * scale)
            min_side_m = min(width_px, height_px) / scale
            if area_m2 < MIN_USABLE_ROOM_AREA_M2 or min_side_m < MIN_USABLE_ROOM_SIDE_M:
                dropped.append(
                    {
                        "bounds_px": room["bounds_px"],
                        "area_m2": round(area_m2, 2),
                        "min_side_m": round(min_side_m, 2),
                    }
                )
                continue
            kept.append(room)
        if dropped:
            smallest = min(dropped, key=lambda entry: entry["area_m2"])
            warnings.append(
                f"Ignored {len(dropped)} wall cavity/sliver region(s) that are too small to "
                f"be rooms (smallest {smallest['area_m2']} m², "
                f"{smallest['min_side_m']} m wide)."
            )
        for index, room in enumerate(kept):
            room["id"] = index
        return kept

    @staticmethod
    def _merge_stair_fragments(
        rooms: List[Dict],
        stairs: List[Dict],
        doorways: List[Dict],
        warnings: List[str],
    ) -> int:
        """Fold tread-wide slivers back into one stairwell room.

        Stair treads are drawn as parallel lines; the room segmenter can cut
        each tread off as its own "room". Those fragments cannot be entered as
        rooms, and the passages between them are not doorways. Merging them
        into a single stairwell room (keeping the lowest id) gives the flight a
        real floor and one navigation node, connected by its actual door.
        """
        if not rooms or not stairs:
            return 0
        merged = 0
        for stair in stairs:
            if stair.get("partial"):
                # A partial stair marks where a flight from below arrives; it is
                # not a room on this storey and must not absorb one.
                continue
            box = [float(value) for value in (stair.get("bbox_m") or [])[:4]]
            if len(box) < 4:
                continue
            sx, sz, sw, sd = box
            if sw <= 0 or sd <= 0:
                continue
            fragments = []
            for room in rooms:
                bounds = room.get("bounds_m") or []
                if len(bounds) < 4:
                    continue
                ox = min(sx + sw, float(bounds[0]) + float(bounds[2])) - max(sx, float(bounds[0]))
                oz = min(sz + sd, float(bounds[1]) + float(bounds[3])) - max(sz, float(bounds[1]))
                if ox <= 0 or oz <= 0:
                    continue
                own = max(1e-9, float(bounds[2]) * float(bounds[3]))
                if ox * oz / own >= 0.6 and float(room.get("area_m2") or 0.0) < 3.0:
                    fragments.append(room)
            if len(fragments) < 2:
                continue
            fragments.sort(key=lambda room: int(room["id"]))
            survivor = fragments[0]
            absorbed = {int(room["id"]) for room in fragments[1:]}
            x0 = min(float(room["bounds_m"][0]) for room in fragments)
            z0 = min(float(room["bounds_m"][1]) for room in fragments)
            x1 = max(float(room["bounds_m"][0]) + float(room["bounds_m"][2]) for room in fragments)
            z1 = max(float(room["bounds_m"][1]) + float(room["bounds_m"][3]) for room in fragments)
            width, depth = x1 - x0, z1 - z0
            if width <= 0 or depth <= 0:
                continue
            survivor["polygon_m"] = [
                [round(x0, 3), round(z0, 3)],
                [round(x1, 3), round(z0, 3)],
                [round(x1, 3), round(z1, 3)],
                [round(x0, 3), round(z1, 3)],
            ]
            survivor["bounds_m"] = [round(x0, 3), round(z0, 3), round(width, 3), round(depth, 3)]
            survivor["center_m"] = [round(x0 + width / 2, 3), round(z0 + depth / 2, 3)]
            survivor["spawn_m"] = list(survivor["center_m"])
            survivor["area_m2"] = round(width * depth, 2)
            survivor["fill_ratio"] = 1.0
            survivor["stairwell"] = True
            survivor.setdefault("room_type_hint", "hallway")
            survivor.setdefault("name_hint", "Stairwell")
            rooms[:] = [room for room in rooms if int(room["id"]) not in absorbed]
            survivor_id = int(survivor["id"])
            kept_doors: List[Dict] = []
            for door in doorways:
                remapped = [
                    survivor_id if (room_id is not None and int(room_id) in absorbed) else room_id
                    for room_id in (door.get("rooms") or [None, None])
                ]
                door["rooms"] = remapped
                if (
                    remapped[0] is not None
                    and remapped[1] is not None
                    and int(remapped[0]) == int(remapped[1])
                ):
                    # The passage only divided two treads of one staircase.
                    continue
                kept_doors.append(door)
            doorways[:] = kept_doors
            merged += 1
        if merged:
            warnings.append(
                f"{merged} staircase(s) were fragmented into tread-wide slivers during "
                "room segmentation; the treads were merged into one stairwell room."
            )
        return merged

    @staticmethod
    def _add_stairwell_rooms(
        rooms: List[Dict],
        stairs: List[Dict],
        warnings: List[str],
        origin: Optional[Tuple[float, float]],
        scale: float,
        footprint_m: Optional[Dict] = None,
    ) -> int:
        """Give each detected staircase a circulation room of its own.

        A stairwell drawn open to a porch or sit-out merges with the exterior
        free-space region, so the room segmenter never emits it.  Without a
        room the flight has no floor slab and no navigation node, and the floor
        above cannot check that the stair top lands in a room.  The stair bbox
        plus the gap to the entry-side obstacle is the space the drawing
        actually shows, so it is added as evidence rather than invented.
        """

        def overlap_area(first: Sequence[float], second: Sequence[float]) -> float:
            if len(first) < 4 or len(second) < 4:
                return 0.0
            ox = min(first[0] + first[2], second[0] + second[2]) - max(
                first[0], second[0]
            )
            oz = min(first[1] + first[3], second[1] + second[3]) - max(
                first[1], second[1]
            )
            return max(0.0, ox) * max(0.0, oz)

        if not stairs:
            return 0
        limit_w = float((footprint_m or {}).get("width") or 0.0)
        limit_h = float((footprint_m or {}).get("height") or 0.0)
        source = (float(origin[0]), float(origin[1])) if origin else None
        added = 0
        for stair in stairs:
            if stair.get("partial"):
                # The arriving treads of a flight from below need no floor or
                # navigation node on this storey; the lower flight supplies one.
                continue
            box = [float(value) for value in (stair.get("bbox_m") or [])[:4]]
            if len(box) < 4:
                continue
            width = float(stair.get("width_m") or 0.0)
            run = float(stair.get("run_m") or 0.0)
            if (
                float(stair.get("confidence") or 0.0) < 0.5
                or width < 0.8
                or run < 1.2
            ):
                continue
            x, z, w, d = box
            if w <= 0 or d <= 0:
                continue
            area = w * d
            covered = sum(
                overlap_area(box, room.get("bounds_m") or []) for room in rooms
            )
            if covered >= 0.5 * area:
                # The detector found a stair inside an already-walled room; that
                # room already provides the floor and the navigation node.
                continue

            left, top, right, bottom = x, z, x + w, z + d
            bottom_pt = stair.get("bottom_m") or []
            try:
                entry_x, entry_z = float(bottom_pt[0]), float(bottom_pt[1])
            except (TypeError, ValueError, IndexError):
                entry_x, entry_z = x + w / 2.0, z + d / 2.0
            edges = {
                "left": entry_x - left,
                "right": right - entry_x,
                "top": entry_z - top,
                "bottom": bottom - entry_z,
            }
            side = min(edges, key=edges.get)

            def strip_for(pad: float) -> Tuple[List[float], List[float]]:
                if side == "left":
                    return [left - pad, top, pad, bottom - top], [
                        max(0.0, left - pad),
                        top,
                        right,
                        bottom,
                    ]
                if side == "right":
                    return [right, top, pad, bottom - top], [
                        left,
                        top,
                        min(limit_w, right + pad) if limit_w else right + pad,
                        bottom,
                    ]
                if side == "top":
                    return [left, top - pad, right - left, pad], [
                        left,
                        max(0.0, top - pad),
                        right,
                        bottom,
                    ]
                return [left, bottom, right - left, pad], [
                    left,
                    top,
                    right,
                    min(limit_h, bottom + pad) if limit_h else bottom + pad,
                ]

            for pad in (1.0, 0.6, 0.3):
                strip, candidate = strip_for(pad)
                grown = max(0.0, candidate[2] - candidate[0]) * max(
                    0.0, candidate[3] - candidate[1]
                ) - area
                if grown <= 1e-6:
                    continue
                blocked = any(
                    overlap_area(strip, room.get("bounds_m") or []) > 0.1
                    for room in rooms
                )
                if blocked:
                    continue
                left, top, right, bottom = candidate
                break

            room_width = right - left
            room_depth = bottom - top
            area_m2 = room_width * room_depth
            if (
                area_m2 < MIN_USABLE_ROOM_AREA_M2
                or min(room_width, room_depth) < MIN_USABLE_ROOM_SIDE_M
            ):
                warnings.append(
                    "A staircase was detected outside every room, but the free space "
                    "around it is too small to walk through; it is drawn without a "
                    "stairwell floor."
                )
                continue

            room_id = len(rooms)
            polygon_m = [
                [round(left, 3), round(top, 3)],
                [round(right, 3), round(top, 3)],
                [round(right, 3), round(bottom, 3)],
                [round(left, 3), round(bottom, 3)],
            ]
            bounds_m = [
                round(left, 3),
                round(top, 3),
                round(room_width, 3),
                round(room_depth, 3),
            ]
            center_m = [
                round(left + room_width / 2.0, 3),
                round(top + room_depth / 2.0, 3),
            ]
            room: Dict = {
                "id": room_id,
                "component_label": -1,
                "bounds_m": bounds_m,
                "center_m": center_m,
                "spawn_m": list(center_m),
                "area_m2": round(area_m2, 2),
                "polygon_m": polygon_m,
                "fill_ratio": 1.0,
                "stairwell": True,
                "room_type_hint": "hallway",
                "name_hint": "Stairwell",
            }
            if source and scale > 0:
                room["bounds_px"] = [
                    int(round(left * scale + source[0])),
                    int(round(top * scale + source[1])),
                    int(round(room_width * scale)),
                    int(round(room_depth * scale)),
                ]
                room["center_px"] = [
                    round(center_m[0] * scale + source[0], 1),
                    round(center_m[1] * scale + source[1], 1),
                ]
                room["spawn_px"] = list(room["center_px"])
                room["polygon_px"] = [
                    [round(px * scale + source[0], 1), round(pz * scale + source[1], 1)]
                    for px, pz in polygon_m
                ]
                room["area_px"] = int(round(area_m2 * scale * scale))
            else:
                room["bounds_px"] = None
                room["center_px"] = None
                room["spawn_px"] = None
                room["polygon_px"] = []
                room["area_px"] = 0
            rooms.append(room)
            added += 1
        return added

    # ------------------------------------------------------------------
    # Opening classification
    # ------------------------------------------------------------------
    def _build_arc_edge_mask(self, gray: np.ndarray, barrier: np.ndarray) -> np.ndarray:
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blurred, 35, 95)
        walls = cv2.dilate(barrier, np.ones((5, 5), np.uint8), iterations=1)
        edges = cv2.bitwise_and(edges, cv2.bitwise_not(walls))
        return cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)

    def _arc_support(
        self,
        edge_mask: np.ndarray,
        center: Tuple[float, float],
        radius: float,
        direction: int,
        side: int,
        orientation: str,
    ) -> float:
        hits = 0
        total = 0
        cx, cy = center
        height, width = edge_mask.shape
        for degrees in np.linspace(3, 87, 36):
            angle = math.radians(float(degrees))
            along = direction * radius * math.cos(angle)
            perpendicular = side * radius * math.sin(angle)
            if orientation == "horizontal":
                px, py = cx + along, cy + perpendicular
            else:
                px, py = cx + perpendicular, cy + along
            ix, iy = int(round(px)), int(round(py))
            if 0 <= ix < width and 0 <= iy < height:
                total += 1
                if edge_mask[iy, ix] > 0:
                    hits += 1
        return hits / total if total else 0.0

    def _best_arc_support(self, edge_mask: np.ndarray, gap: Dict) -> float:
        width = gap["width_px"]
        if width < 8:
            return 0.0
        start, end = gap["span_px"]
        position = gap["line_px"]
        orientation = gap["orientation"]
        best = 0.0
        for scale in (1.0, 1.12, 0.88):
            radius = width * scale
            if orientation == "horizontal":
                hinges = [((start, position), 1), ((end, position), -1)]
            else:
                hinges = [((position, start), 1), ((position, end), -1)]
            for center, direction in hinges:
                for side in (1, -1):
                    best = max(
                        best,
                        self._arc_support(
                            edge_mask, center, radius, direction, side, orientation
                        ),
                    )
        return round(best, 3)

    def _leaf_support(
        self,
        edge_mask: np.ndarray,
        center: Tuple[float, float],
        width: float,
        direction: int,
        side: int,
        orientation: str,
        wall_half: float,
        along_offset: float,
    ) -> float:
        hits = 0
        total = 0
        height, width_px = edge_mask.shape
        cx, cy = center
        for fraction in np.linspace(0.15, 1.0, 26):
            distance = wall_half + width * fraction
            along = direction * along_offset
            if orientation == "horizontal":
                px, py = cx + along, cy + side * distance
            else:
                px, py = cx + side * distance, cy + along
            ix, iy = int(round(px)), int(round(py))
            if 0 <= ix < width_px and 0 <= iy < height:
                total += 1
                if edge_mask[iy, ix] > 0:
                    hits += 1
        return hits / total if total else 0.0

    def _best_leaf_support(self, edge_mask: np.ndarray, gap: Dict) -> float:
        """A door leaf is a straight line from the hinge across the opening.

        Window glazing runs parallel to the wall; a leaf runs perpendicular into
        the room.  Checking this keeps glazed exterior windows from being called
        doors simply because their frame edges resemble a swing arc.
        """
        width = gap["width_px"]
        if width < 8:
            return 0.0
        start, end = gap["span_px"]
        position = gap["line_px"]
        orientation = gap["orientation"]
        wall_half = gap["wall_thickness_px"] / 2.0
        best = 0.0
        if orientation == "horizontal":
            hinges = [((start, position), 1), ((end, position), -1)]
        else:
            hinges = [((position, start), 1), ((position, end), -1)]
        for center, direction in hinges:
            for side in (1, -1):
                for offset_fraction in (0.0, 0.03, 0.08, -0.03, -0.08):
                    best = max(
                        best,
                        self._leaf_support(
                            edge_mask,
                            center,
                            float(width),
                            direction,
                            side,
                            orientation,
                            wall_half,
                            offset_fraction * width,
                        ),
                    )
        return round(best, 3)

    def _probe_room(
        self, room_labels: np.ndarray, rooms: List[Dict], x: float, y: float
    ) -> Optional[int]:
        height, width = room_labels.shape
        ix, iy = int(round(x)), int(round(y))
        if not (0 <= ix < width and 0 <= iy < height):
            return None
        label = int(room_labels[iy, ix])
        if label == 0:
            return None
        for room in rooms:
            if room["component_label"] == label:
                return room["id"]
        return None

    def _probe_room_beyond(
        self,
        room_labels: np.ndarray,
        rooms: List[Dict],
        barrier: np.ndarray,
        x: float,
        y: float,
        step_x: int,
        step_y: int,
        reach: int,
    ) -> Optional[int]:
        """Find the room just beyond a wall face.

        A room fill is inset from its wall by the door recess, a jamb strip or a
        swing arc that the segmentation treated as line work, so a single probe
        at a fixed offset can land in unlabelled space.  Walk outward to the
        first labelled room, stopping if a wall is met first, so an opening is
        still matched to the rooms that actually meet at that wall.
        """
        height, width = room_labels.shape
        for distance in range(0, reach + 1, 4):
            px = x + step_x * distance
            py = y + step_y * distance
            room = self._probe_room(room_labels, rooms, px, py)
            if room is not None:
                return room
            if distance >= 8:
                ix, iy = int(round(px)), int(round(py))
                if 0 <= iy < height and 0 <= ix < width and barrier[iy, ix]:
                    break
        return None

    def _classify_openings(
        self,
        gaps: List[Dict],
        room_labels: np.ndarray,
        rooms: List[Dict],
        barrier: np.ndarray,
        edge_mask: np.ndarray,
        scale: float,
        warnings: List[str],
    ) -> Tuple[List[Dict], List[Dict], List[Dict]]:
        openings: List[Dict] = []
        doorways: List[Dict] = []
        windows: List[Dict] = []
        connected_rooms = {room["id"]: False for room in rooms}

        for gap in gaps:
            if not gap["sealed"]:
                continue
            orientation = gap["orientation"]
            start, end = gap["span_px"]
            center_run = (start + end) / 2.0
            position = gap["line_px"]
            thickness = gap["wall_thickness_px"]
            offset = max(8, int(thickness) + 6)
            reach = max(10, int(round(0.45 * scale)))
            if orientation == "horizontal":
                probes = [
                    (center_run, position - offset),
                    (center_run, position + offset),
                ]
                steps = [(0, -1), (0, 1)]
                center = [center_run, float(position)]
            else:
                probes = [
                    (position - offset, center_run),
                    (position + offset, center_run),
                ]
                steps = [(-1, 0), (1, 0)]
                center = [float(position), center_run]
            room_a = self._probe_room_beyond(
                room_labels, rooms, barrier, *probes[0], *steps[0], reach
            )
            room_b = self._probe_room_beyond(
                room_labels, rooms, barrier, *probes[1], *steps[1], reach
            )
            gap["rooms"] = [room_a, room_b]
            if room_a is None and room_b is None:
                gap["kind"] = "unresolved"
                continue
            width_m = round(gap["width_px"] / scale, 3)
            if room_a is not None and room_a == room_b:
                gap["kind"] = "noise"
                continue

            arc_support = self._best_arc_support(edge_mask, gap)
            leaf_support = self._best_leaf_support(edge_mask, gap)
            gap["arc_support"] = arc_support
            gap["leaf_support"] = leaf_support
            exterior = room_a is None or room_b is None
            gap["exterior"] = bool(exterior)

            if exterior:
                if width_m < MIN_DOOR_M * 0.6:
                    gap["kind"] = "drawing_gap"
                    continue
                door_evidence = arc_support >= 0.5 or (
                    leaf_support >= 0.7 and arc_support >= 0.25
                )
                if door_evidence and width_m <= MAX_DOOR_M * 1.5:
                    kind = "door"
                else:
                    kind = "window"
                opening = {
                    "id": len(openings),
                    "kind": kind,
                    "orientation": orientation,
                    "center_px": center,
                    "span_px": [int(start), int(end)],
                    "width_px": int(gap["width_px"]),
                    "width_m": width_m,
                    "wall_thickness_px": int(thickness),
                    "room": room_a if room_a is not None else room_b,
                    "arc_support": arc_support,
                    "leaf_support": leaf_support,
                    "exterior": True,
                    "inferred": kind == "window",
                }
                openings.append(opening)
                if kind == "door":
                    doorway = {
                        "id": len(doorways),
                        "orientation": orientation,
                        "center_px": center,
                        "width_px": int(gap["width_px"]),
                        "width_m": width_m,
                        "wall_thickness_px": int(thickness),
                        "rooms": [opening["room"], None],
                        "exterior": True,
                        "kind": "door",
                        "arc_support": arc_support,
                        "leaf_support": leaf_support,
                    }
                    doorways.append(doorway)
                    connected_rooms[opening["room"]] = True
                else:
                    windows.append(
                        {
                            "id": len(windows),
                            "orientation": orientation,
                            "center_px": center,
                            "width_px": int(gap["width_px"]),
                            "width_m": width_m,
                            "wall_thickness_px": int(thickness),
                            "room": opening["room"],
                            "sill_m": 0.9,
                            "head_m": 2.1,
                            "arc_support": arc_support,
                            "leaf_support": leaf_support,
                            "inferred_sill_height": True,
                        }
                    )
                gap["kind"] = kind
                continue

            # Interior opening between two rooms.
            door_evidence = arc_support >= DOOR_ARC_THRESHOLD or leaf_support >= 0.7
            if width_m < MIN_DOOR_M:
                if not door_evidence:
                    gap["kind"] = "drawing_gap"
                    continue
                # A drawn leaf or swing arc is stronger evidence than the width
                # estimate: the opening is a real door whose gap was clipped by
                # the drawn leaf, or the scale is loose. Keeping it lets the
                # repair engine widen it to a passable width instead of leaving
                # the room with no opening at all.
                warnings.append(
                    f"A {width_m:.2f} m interior opening carries a drawn door leaf or "
                    "swing arc; it is treated as a doorway and widened for passability."
                )
                kind = "door"
            else:
                kind = "door" if door_evidence else "opening"
            if width_m > MAX_DOOR_M * 1.3:
                warnings.append(
                    f"A {width_m:.1f} m opening between rooms was detected; it is treated "
                    "as a large cased opening and clamped for passability."
                )
            opening = {
                "id": len(openings),
                "kind": kind,
                "orientation": orientation,
                "center_px": center,
                "span_px": [int(start), int(end)],
                "width_px": int(gap["width_px"]),
                "width_m": width_m,
                "wall_thickness_px": int(thickness),
                "rooms": [room_a, room_b],
                "arc_support": arc_support,
                "leaf_support": leaf_support,
                "exterior": False,
                "inferred": kind == "opening",
            }
            openings.append(opening)
            doorway = {
                "id": len(doorways),
                "orientation": orientation,
                "center_px": center,
                "width_px": int(gap["width_px"]),
                "width_m": width_m,
                "wall_thickness_px": int(thickness),
                "rooms": [room_a, room_b],
                "exterior": False,
                "kind": kind,
                "arc_support": arc_support,
                "leaf_support": leaf_support,
            }
            doorways.append(doorway)
            connected_rooms[room_a] = True
            connected_rooms[room_b] = True
            gap["kind"] = kind

        for room in rooms:
            room["connected"] = bool(connected_rooms.get(room["id"], False))
        openings = _merge_duplicate_openings(openings)
        doorways = _merge_duplicate_openings(doorways)
        for index, opening in enumerate(openings):
            opening["id"] = index
        for index, doorway in enumerate(doorways):
            doorway["id"] = index
        return openings, doorways, windows

    # ------------------------------------------------------------------
    # Scale and footprint
    # ------------------------------------------------------------------
    def _provisional_scale(
        self,
        walls_bbox: Dict,
        known_width: Optional[float],
        known_length: Optional[float],
        thickness_hint: Optional[float] = None,
    ) -> float:
        if known_width and known_width > 0:
            return walls_bbox["width"] / known_width
        if known_length and known_length > 0:
            return walls_bbox["height"] / known_length
        if thickness_hint and thickness_hint >= MIN_STROKE_SCALE_PX:
            # The drawn wall stroke is the one dimension on the sheet that does
            # not depend on how rooms happened to segment. Use it to derive the
            # door-sealing caps, which otherwise assume an arbitrary building
            # width and can leave real doorways unsealed -> merged rooms. Below
            # MIN_STROKE_SCALE_PX the mask is tracing a wall edge line, not its
            # poché, and cannot anchor the scale.
            stroke_scale = float(thickness_hint) / REFERENCE_WALL_THICKNESS_M
            stroke_width_m = float(walls_bbox["width"]) / stroke_scale
            stroke_height_m = float(walls_bbox["height"]) / stroke_scale
            if 3.0 <= stroke_width_m <= 45.0 and 3.0 <= stroke_height_m <= 65.0:
                return stroke_scale
        return walls_bbox["width"] / DEFAULT_HOUSE_WIDTH_M

    def _dimension_scale(
        self,
        pdf_labels: Dict,
        rooms: List[Dict],
        walls_bbox: Dict,
        image_shape: Tuple[int, int],
    ) -> Optional[float]:
        """Calibrate scale from the drawing's own overall dimension strings.

        CAD sheets print the building size (e.g. ``41'-6"`` above the plan and
        ``45'`` beside it).  The building extent is taken from the union of
        detected rooms rather than raw wall line work, which includes stray
        dimension arrows and text.  Pick the nearest plausible dimension on each
        axis and divide by that extent in pixels.
        """
        dims = (pdf_labels or {}).get("overall_dims") or []
        page_size = (pdf_labels or {}).get("page_size_pt")
        if not dims or not page_size:
            return None
        height, width = image_shape[0], image_shape[1]
        sx = width / float(page_size[0])
        sy = height / float(page_size[1])
        # Printed overall dimensions measure the exterior walls, so the drawn
        # building envelope is the correct extent; the room union is inset by
        # half a wall and would bias every derived length low.
        extent = walls_bbox
        bbox_w = float(extent["width"])
        bbox_h = float(extent["height"])
        candidates: List[Dict] = []
        for dim in dims:
            cx = float(dim["center_pt"][0]) * sx
            cy = float(dim["center_pt"][1]) * sy
            value_m = float(dim["value_m"])
            if dim["axis"] == "h":
                if cy < extent["y"]:
                    distance = extent["y"] - cy
                elif cy > extent["y"] + bbox_h:
                    distance = cy - (extent["y"] + bbox_h)
                else:
                    continue
                scale = bbox_w / value_m
            else:
                if cx < extent["x"]:
                    distance = extent["x"] - cx
                elif cx > extent["x"] + bbox_w:
                    distance = cx - (extent["x"] + bbox_w)
                else:
                    continue
                scale = bbox_h / value_m
            footprint = bbox_w / scale if dim["axis"] == "h" else bbox_h / scale
            if not (2.5 <= footprint <= 80):
                continue
            candidates.append({"scale": scale, "distance": distance, "axis": dim["axis"]})
        if not candidates:
            return None
        horizontal = [
            item for item in candidates if item["axis"] == "h"
        ]
        vertical = [item for item in candidates if item["axis"] == "v"]
        picks = []
        for axis_candidates in (horizontal, vertical):
            if axis_candidates:
                picks.append(min(axis_candidates, key=lambda item: abs(item["distance"]))["scale"])
        if not picks:
            return None
        scale = float(np.mean(picks))
        return scale if scale > 0 else None

    def _label_agreement(
        self,
        rooms: List[Dict],
        pdf_labels: Dict,
        image_shape: Tuple[int, int],
        walls_bbox: Dict,
    ) -> Tuple[int, int, int]:
        """Score how well a segmentation matches the sheet's printed labels.

        A good segmentation places every room label in its own room and yields
        one consistent pixels-per-metre value across all labelled rooms;
        over-segmentation fragments rooms and merges destroy labels.
        """
        matched, _, _ = self._match_plan_labels(rooms, pdf_labels, image_shape, walls_bbox)
        distinct = len({int(hit["room_id"]) for hit in matched})
        duplicates = len(matched) - distinct
        scales = [float(hit["scale_px_per_m"]) for hit in matched]
        consistent = 0
        if scales:
            median_scale = float(np.median(scales))
            if median_scale > 0:
                consistent = sum(
                    1 for scale in scales
                    if abs(scale - median_scale) / median_scale <= 0.15
                )
        # Two labels landing in one room means a merge or a misassignment, so
        # distinct rooms outrank raw match count.
        return (distinct, consistent, -duplicates)

    def _match_plan_labels(
        self,
        rooms: List[Dict],
        pdf_labels: Dict,
        image_shape: Tuple[int, int],
        walls_bbox: Dict,
    ) -> Tuple[List[Dict], Optional[float], Optional[float]]:
        """Attach printed PDF labels to the rooms that contain them.

        Each label prints exact room dimensions, so the ratio of room pixels to
        printed metres gives a per-room scale; the median across rooms anchors
        the drawing even when other regions segment poorly.
        """
        labels = (pdf_labels or {}).get("labels") or []
        page_size = (pdf_labels or {}).get("page_size_pt")
        dimension_scale = self._dimension_scale(pdf_labels, rooms, walls_bbox, image_shape)
        if not labels or not page_size:
            return [], None, dimension_scale
        height, width = image_shape[0], image_shape[1]
        sx = width / float(page_size[0])
        sy = height / float(page_size[1])
        matched: List[Dict] = []
        scales: List[float] = []
        for label in labels:
            cx = float(label["center_pt"][0]) * sx
            cy = float(label["center_pt"][1]) * sy
            owner = None
            best_key = None
            tolerance = 0.02 * min(height, width)
            for room in rooms:
                polygon = room.get("polygon_px") or []
                area = float(room.get("area_px") or 0.0)
                distance = None
                if len(polygon) >= 3:
                    distance = cv2.pointPolygonTest(
                        np.array(polygon, dtype=np.int32).reshape(-1, 1, 2),
                        (cx, cy),
                        True,
                    )
                if distance is not None and distance >= 0:
                    # Inside the room outline: the smallest such room owns the
                    # label, so an enclosing room never claims a label printed
                    # in a smaller room carved out of it.
                    key = (0, area)
                elif distance is not None and -distance <= tolerance:
                    # The text sits on the wall line rather than in the fill;
                    # the nearest room still owns it.
                    key = (1, -distance, area)
                else:
                    x, y, w, h = room["bounds_px"]
                    if not (x <= cx <= x + w and y <= cy <= y + h):
                        continue
                    key = (2, float(w) * float(h))
                if best_key is None or key < best_key:
                    best_key = key
                    owner = room
            if owner is None:
                continue
            w_px, h_px = float(owner["bounds_px"][2]), float(owner["bounds_px"][3])
            width_m = float(label["width_m"])
            height_m = float(label["height_m"])
            direct = (w_px / width_m + h_px / height_m) / 2.0
            swapped = (w_px / height_m + h_px / width_m) / 2.0
            direct_err = abs(w_px / width_m - h_px / height_m) / max(direct, 1e-6)
            swapped_err = abs(w_px / height_m - h_px / width_m) / max(swapped, 1e-6)
            scale = direct if direct_err <= swapped_err else swapped
            matched.append(
                {
                    "room_id": int(owner["id"]),
                    "component_label": int(owner.get("component_label", -1)),
                    "name": label["name"],
                    "room_type": label_room_type(label["name"]),
                    "width_m": label["width_m"],
                    "height_m": label["height_m"],
                    "scale_px_per_m": round(scale, 2),
                }
            )
            scales.append(scale)
        label_scale = float(np.median(scales)) if len(scales) >= 2 else None
        if dimension_scale is None:
            dimension_scale = label_scale
        return matched, label_scale, dimension_scale

    def _calibrate_scale_from_doors(
        self, doorways: List[Dict], walls_bbox: Dict, estimate: float
    ) -> Optional[Dict]:
        """Recover the drawing scale from the door leaves the plan itself shows.

        Room-size heuristics drift with the mix of room types on a sheet, and a
        sheet full of toilets and utility spaces can skew the estimate by more
        than 2x. Door leaves do not drift: interior doors are drawn between
        roughly 0.76 m and 0.95 m, so their median fixes the scale directly.
        Only doorways that carried leaf or swing-arc evidence are used, and a
        scattered set is rejected rather than trusted.
        """
        widths = sorted(
            float(door.get("width_px") or 0.0)
            for door in doorways
            if not door.get("exterior") and float(door.get("width_px") or 0.0) > 0
        )
        if len(widths) < 3:
            return None
        # Wall-cavity gaps survive classification as narrow "openings"; drop the
        # ones far below the body of the interior openings before taking the
        # median, so a single niche cannot drag the scale down.
        rough_median = float(np.median(widths))
        widths = [width for width in widths if width >= 0.55 * rough_median]
        if len(widths) < 3:
            return None
        if estimate and estimate > 0:
            # A standard door leaf is roughly 0.6-1.1 m wide.  A plan also
            # draws cased openings and passages through the same wall gaps, and
            # those read as far wider openings at the provisional scale.  They
            # carry no leaf-width evidence, so calibrating on them inflates the
            # scale; keep only the openings that look like real doors.
            door_like = [
                width
                for width in widths
                if 0.6 * estimate <= width <= 1.15 * estimate
            ]
            if len(door_like) >= 3:
                widths = door_like
        median_px = float(np.median(widths))
        if median_px <= 0:
            return None
        spread = float(np.median([abs(width - median_px) for width in widths]))
        if spread / median_px > 0.30:
            return None
        scale = median_px / REFERENCE_DOOR_WIDTH_M
        if estimate > 0 and not 0.3 <= scale / estimate <= 4.0:
            return None
        width_m = walls_bbox["width"] / scale
        height_m = walls_bbox["height"] / scale
        if not (2.5 <= width_m <= 45.0) or not (2.5 <= height_m <= 60.0):
            return None
        return {
            "scale": float(scale),
            "doors": len(widths),
            "median_door_px": round(median_px, 1),
        }

    def _resolve_scale(
        self,
        walls_bbox: Dict,
        rooms: List[Dict],
        known_width: Optional[float],
        known_length: Optional[float],
        warnings: List[str],
        dimension_scale: Optional[float] = None,
        label_scale: Optional[float] = None,
        thickness_hint: Optional[float] = None,
    ) -> Tuple[float, str, bool]:
        candidates = []
        if known_width and known_width > 0:
            candidates.append(walls_bbox["width"] / known_width)
        if known_length and known_length > 0:
            candidates.append(walls_bbox["height"] / known_length)
        if candidates:
            scale = float(np.mean(candidates))
            verified = bool(known_width and known_length)
            if not verified:
                warnings.append(
                    "Only one dimension was provided; the other axis inherits the same scale."
                )
            footprint_width_m = walls_bbox["width"] / scale
            if not 2.5 <= footprint_width_m <= 80:
                warnings.append(
                    "The provided dimensions imply an implausible building size; falling back "
                    "to room-based scale estimation."
                )
            else:
                return scale, "provided_dimensions", verified

        if dimension_scale and dimension_scale > 0:
            footprint_width_m = walls_bbox["width"] / dimension_scale
            footprint_length_m = walls_bbox["height"] / dimension_scale
            if 2.5 <= footprint_width_m <= 80 and 2.5 <= footprint_length_m <= 80:
                return dimension_scale, "estimated_from_dimensions", False

        if label_scale and label_scale > 0:
            footprint_width_m = walls_bbox["width"] / label_scale
            footprint_length_m = walls_bbox["height"] / label_scale
            if 2.5 <= footprint_width_m <= 80 and 2.5 <= footprint_length_m <= 80:
                return label_scale, "estimated_from_labels", False

        def physical(candidate: Optional[float]) -> bool:
            """Reject scales that imply a physically impossible wall stroke.

            Drawn poché is 0.10-0.30 m; a room-size estimate that is three
            times too small turns a 0.19 m wall into a 0.55 m slab. That is a
            hard physical contradiction, not a preference, so it is used to
            veto candidates before the footprint is even considered.
            """
            if not candidate or candidate <= 0:
                return False
            width_m = walls_bbox["width"] / candidate
            height_m = walls_bbox["height"] / candidate
            if not (2.5 <= width_m <= 45.0 and 2.5 <= height_m <= 65.0):
                return False
            if thickness_hint and thickness_hint > 0:
                thickness_m = float(thickness_hint) / candidate
                if not (MIN_WALL_THICKNESS_M <= thickness_m <= MAX_WALL_THICKNESS_M):
                    return False
            return True

        stroke_scale = (
            float(thickness_hint) / REFERENCE_WALL_THICKNESS_M
            if thickness_hint and thickness_hint >= MIN_STROKE_SCALE_PX
            else None
        )
        room_scale = None
        room_sides = [
            min(room["bounds_px"][2], room["bounds_px"][3])
            for room in rooms
            if room["area_px"] > 0
        ]
        if room_sides:
            room_scale = float(np.median(room_sides)) / DEFAULT_ROOM_MIN_SIDE_M
        footprint_scale = walls_bbox["width"] / DEFAULT_HOUSE_WIDTH_M

        for candidate, source in (
            (stroke_scale, "estimated_from_wall_thickness"),
            (room_scale, "estimated_from_rooms"),
            (footprint_scale, "estimated_from_footprint"),
        ):
            if physical(candidate):
                if source == "estimated_from_wall_thickness":
                    warnings.append(
                        "Scale was derived from the drawn wall thickness "
                        f"({thickness_hint:.1f} px for a ~{REFERENCE_WALL_THICKNESS_M:.2f} m "
                        "wall), not from verified dimensions. All measurements are "
                        "approximate."
                    )
                return float(candidate), source, False

        scale = float(room_scale or footprint_scale)
        warnings.append(
            "No scale candidate produced a physically consistent building; the "
            "room-based scale was kept. Measurements are approximate."
        )
        return scale, "estimated_from_rooms", False

    # ------------------------------------------------------------------
    # Diagnostics and visualisation
    # ------------------------------------------------------------------
    def _write_normalized(
        self, diagnostics_dir: Path, image: np.ndarray, width: int, height: int
    ):
        cv2.imwrite(str(diagnostics_dir / "floor_plan_normalized.png"), image)

    async def parse_manual_outline(
        self,
        job_id: str,
        floor_plan_path: str,
        known_width: Optional[float],
        known_length: Optional[float],
        rooms: List,
        doorways: Optional[List] = None,
        wall_thickness_px: Optional[float] = None,
        progress_callback=None,
    ) -> Dict:
        return await asyncio.to_thread(
            self._parse_manual_outline_sync,
            job_id,
            floor_plan_path,
            known_width,
            known_length,
            rooms,
            doorways,
            wall_thickness_px,
            progress_callback,
        )

    def _parse_manual_outline_sync(
        self,
        job_id: str,
        floor_plan_path: str,
        known_width: Optional[float],
        known_length: Optional[float],
        rooms: List,
        doorways: Optional[List] = None,
        wall_thickness_px: Optional[float] = None,
        progress_callback=None,
    ) -> Dict:
        def emit(stage: str):
            if progress_callback is None:
                return
            try:
                progress_callback(stage)
            except Exception:
                pass

        warnings: List[str] = []
        try:
            image = self._read_plan_image(Path(floor_plan_path), job_id)
        except Exception as exc:
            return {
                "status": "failed",
                "error": f"Could not read floor plan: {exc}",
                "error_code": "unreadable_plan",
            }
        height, width = image.shape[:2]
        diagnostics_dir = Path(__file__).parent / "geometry" / job_id
        diagnostics_dir.mkdir(parents=True, exist_ok=True)
        self._write_normalized(diagnostics_dir, image, width, height)
        emit("preprocessing")

        def fail(error: str, code: str) -> Dict:
            (diagnostics_dir / "parse_failure.json").write_text(
                json.dumps(
                    {
                        "job_id": job_id,
                        "error": error,
                        "error_code": code,
                        "warnings": warnings,
                        "source": "manual_outline",
                    },
                    indent=2,
                )
            )
            return {
                "status": "failed",
                "error": error,
                "error_code": code,
                "warnings": list(dict.fromkeys(warnings)),
                "diagnostics_dir": f"geometry/{job_id}",
                "correction_supported": True,
            }

        if not rooms:
            return fail("At least one manual room outline is required.", "manual_no_rooms")
        if len(rooms) > 40:
            return fail("At most 40 manual room outlines are allowed.", "manual_too_many_rooms")

        room_defs: List[Dict] = []
        for index, raw in enumerate(rooms):
            points = raw.get("polygon_px") if isinstance(raw, dict) else raw
            if not points or len(points) < 4:
                return fail(
                    f"Room {index + 1} needs at least four corner points.",
                    "manual_invalid_room",
                )
            try:
                xs = [float(point[0]) for point in points]
                ys = [float(point[1]) for point in points]
            except (TypeError, ValueError, IndexError):
                return fail(
                    f"Room {index + 1} contains invalid coordinates.",
                    "manual_invalid_room",
                )
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
                return fail(
                    f"Room {index + 1} extends outside the floor plan image.",
                    "manual_room_outside_image",
                )
            if x1 - x0 < 20 or y1 - y0 < 20:
                return fail(
                    f"Room {index + 1} is too small to be a room.",
                    "manual_room_too_small",
                )
            if not all(
                abs(x - x0) <= 2 or abs(x - x1) <= 2 or abs(y - y0) <= 2 or abs(y - y1) <= 2
                for x, y in zip(xs, ys)
            ):
                return fail(
                    f"Room {index + 1} is not an axis-aligned rectangle. Manual "
                    "correction currently supports rectangular room outlines only.",
                    "manual_room_not_axis_aligned",
                )
            room_defs.append(
                {
                    "id": index,
                    "x0": int(round(x0)),
                    "y0": int(round(y0)),
                    "x1": int(round(x1)),
                    "y1": int(round(y1)),
                }
            )

        for first in range(len(room_defs)):
            for second in range(first + 1, len(room_defs)):
                a, b = room_defs[first], room_defs[second]
                overlap_w = max(0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
                overlap_h = max(0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
                overlap = overlap_w * overlap_h
                smaller = min(
                    (a["x1"] - a["x0"]) * (a["y1"] - a["y0"]),
                    (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]),
                )
                if smaller > 0 and overlap / smaller > 0.1:
                    return fail(
                        f"Room {first + 1} and room {second + 1} overlap. Move the "
                        "outlines so rooms share edges instead of covering each other.",
                        "manual_rooms_overlap",
                    )

        thickness = int(
            round(
                min(
                    60,
                    max(4, float(wall_thickness_px or max(4, min(width, height) * 0.015))),
                )
            )
        )
        labels = np.zeros((height, width), dtype=np.int32)
        for room_def in room_defs:
            labels[
                room_def["y0"] : room_def["y1"] + 1,
                room_def["x0"] : room_def["x1"] + 1,
            ] = room_def["id"] + 1

        rooms_data: List[Dict] = []
        for room_def in room_defs:
            x0, y0, x1, y1 = (
                room_def["x0"],
                room_def["y0"],
                room_def["x1"],
                room_def["y1"],
            )
            mask = np.zeros((height, width), dtype=np.uint8)
            mask[y0 : y1 + 1, x0 : x1 + 1] = 255
            distance = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
            spawn_y, spawn_x = np.unravel_index(int(np.argmax(distance)), distance.shape)
            polygon_px = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            rooms_data.append(
                {
                    "id": room_def["id"],
                    "bounds_px": [x0, y0, x1 - x0, y1 - y0],
                    "area_px": int((x1 - x0) * (y1 - y0)),
                    "center_px": [(x0 + x1) / 2.0, (y0 + y1) / 2.0],
                    "spawn_px": [float(spawn_x), float(spawn_y)],
                    "polygon_px": polygon_px,
                    "fill_ratio": 1.0,
                    "component_label": room_def["id"] + 1,
                    "manual": True,
                }
            )

        walls_bbox = {
            "x": min(room["x0"] for room in room_defs),
            "y": min(room["y0"] for room in room_defs),
            "width": max(room["x1"] for room in room_defs)
            - min(room["x0"] for room in room_defs),
            "height": max(room["y1"] for room in room_defs)
            - min(room["y0"] for room in room_defs),
        }

        candidates: List[Dict] = []
        for room_def in room_defs:
            x0, y0, x1, y1 = (
                room_def["x0"],
                room_def["y0"],
                room_def["x1"],
                room_def["y1"],
            )
            candidates.extend(
                [
                    {"orientation": "horizontal", "line": y0, "start": x0, "end": x1},
                    {"orientation": "horizontal", "line": y1, "start": x0, "end": x1},
                    {"orientation": "vertical", "line": x0, "start": y0, "end": y1},
                    {"orientation": "vertical", "line": x1, "start": y0, "end": y1},
                ]
            )

        tolerance = max(3, thickness * 0.75)
        groups: List[Dict] = []
        for candidate in sorted(candidates, key=lambda item: item["line"]):
            for group in groups:
                if (
                    group["orientation"] == candidate["orientation"]
                    and abs(group["line"] - candidate["line"]) <= tolerance
                ):
                    group["lines"].append(candidate["line"])
                    group["intervals"].append((candidate["start"], candidate["end"]))
                    break
            else:
                groups.append(
                    {
                        "orientation": candidate["orientation"],
                        "line": candidate["line"],
                        "lines": [candidate["line"]],
                        "intervals": [(candidate["start"], candidate["end"])],
                    }
                )

        def merge_intervals(intervals: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
            merged: List[List[float]] = []
            for start, end in sorted(intervals):
                if merged and start <= merged[-1][1] + 0.5:
                    merged[-1][1] = max(merged[-1][1], end)
                else:
                    merged.append([start, end])
            return [(start, end) for start, end in merged]

        def room_at(px: float, py: float) -> int:
            ix, iy = int(round(px)), int(round(py))
            if 0 <= iy < height and 0 <= ix < width:
                return int(labels[iy, ix])
            return 0

        offset = thickness / 2.0 + max(5, thickness * 0.6)
        wall_segments: List[Dict] = []
        for group in groups:
            line = float(np.mean(group["lines"]))
            for start, end in merge_intervals(group["intervals"]):
                if end - start < max(12, thickness * 2):
                    continue
                midpoint = (start + end) / 2.0
                if group["orientation"] == "horizontal":
                    side_a = room_at(midpoint, line - offset)
                    side_b = room_at(midpoint, line + offset)
                    start_px = [float(start), line]
                    end_px = [float(end), line]
                else:
                    side_a = room_at(line - offset, midpoint)
                    side_b = room_at(line + offset, midpoint)
                    start_px = [line, float(start)]
                    end_px = [line, float(end)]
                exterior = not (side_a and side_b and side_a != side_b)
                wall_segments.append(
                    {
                        "orientation": group["orientation"],
                        "start_px": start_px,
                        "end_px": end_px,
                        "thickness_px": thickness,
                        "exterior": bool(exterior),
                        "manual": True,
                    }
                )

        if not wall_segments:
            return fail("No walls could be derived from the manual rooms.", "manual_no_walls")

        scale, scale_source, scale_verified = self._resolve_scale(
            walls_bbox, rooms_data, known_width, known_length, warnings
        )
        if not scale_verified:
            warnings.append(
                "Scale was estimated from the manual room sizes; measurements are approximate."
            )

        origin_x, origin_y = walls_bbox["x"], walls_bbox["y"]
        for room in rooms_data:
            x, y, w, h = room["bounds_px"]
            room["bounds_m"] = [
                round((x - origin_x) / scale, 3),
                round((y - origin_y) / scale, 3),
                round(w / scale, 3),
                round(h / scale, 3),
            ]
            room["center_m"] = [
                round((room["center_px"][0] - origin_x) / scale, 3),
                round((room["center_px"][1] - origin_y) / scale, 3),
            ]
            room["spawn_m"] = [
                round((room["spawn_px"][0] - origin_x) / scale, 3),
                round((room["spawn_px"][1] - origin_y) / scale, 3),
            ]
            room["area_m2"] = round(room["area_px"] / (scale * scale), 2)
            room["polygon_m"] = [
                [round((px - origin_x) / scale, 3), round((py - origin_y) / scale, 3)]
                for px, py in room["polygon_px"]
            ]

        for wall in wall_segments:
            wall["start_m"] = [
                round((wall["start_px"][0] - origin_x) / scale, 3),
                round((wall["start_px"][1] - origin_y) / scale, 3),
            ]
            wall["end_m"] = [
                round((wall["end_px"][0] - origin_x) / scale, 3),
                round((wall["end_px"][1] - origin_y) / scale, 3),
            ]
            wall["thickness_m"] = round(min(0.45, max(0.08, thickness / scale)), 3)

        doorway_records: List[Dict] = []
        for index, raw in enumerate(doorways or []):
            if not isinstance(raw, dict):
                return fail(
                    f"Doorway {index + 1} must be an object with orientation, center_px "
                    "and width_px.",
                    "manual_invalid_doorway",
                )
            orientation = str(raw.get("orientation") or "").lower()
            if orientation not in {"horizontal", "vertical"}:
                return fail(
                    f"Doorway {index + 1} has invalid orientation '{orientation}'.",
                    "manual_invalid_doorway",
                )
            center = raw.get("center_px") or []
            if len(center) != 2:
                return fail(
                    f"Doorway {index + 1} center_px must contain two coordinates.",
                    "manual_invalid_doorway",
                )
            try:
                center_px = [float(center[0]), float(center[1])]
                width_px = float(raw.get("width_px") or 0.9 * scale)
            except (TypeError, ValueError):
                return fail(
                    f"Doorway {index + 1} contains invalid numbers.",
                    "manual_invalid_doorway",
                )
            width_m_value = width_px / scale
            if not (MIN_DOOR_M * 0.8 <= width_m_value <= MAX_DOOR_M * 1.6):
                return fail(
                    f"Doorway {index + 1} is {width_m_value:.2f} m wide, outside the "
                    "supported doorway range.",
                    "manual_doorway_width",
                )
            line_axis = 1 if orientation == "horizontal" else 0
            run_axis = 1 - line_axis
            matching = [
                wall
                for wall in wall_segments
                if wall["orientation"] == orientation
                and abs(wall["start_px"][line_axis] - center_px[line_axis])
                <= thickness + 12
            ]
            if not matching:
                return fail(
                    f"Doorway {index + 1} is not on a wall. Place it on a shared or "
                    "exterior wall line.",
                    "manual_doorway_not_on_wall",
                )
            run_matching = [
                wall
                for wall in matching
                if min(wall["start_px"][run_axis], wall["end_px"][run_axis]) - 8
                <= center_px[run_axis]
                <= max(wall["start_px"][run_axis], wall["end_px"][run_axis]) + 8
            ]
            if not run_matching:
                return fail(
                    f"Doorway {index + 1} lies beyond the end of the wall. Move it "
                    "inside the wall span.",
                    "manual_doorway_not_on_wall",
                )
            room_side_a = room_at(
                center_px[0] - (offset if orientation == "vertical" else 0),
                center_px[1] - (offset if orientation == "horizontal" else 0),
            )
            room_side_b = room_at(
                center_px[0] + (offset if orientation == "vertical" else 0),
                center_px[1] + (offset if orientation == "horizontal" else 0),
            )
            if room_side_a == room_side_b or (room_side_a == 0 and room_side_b == 0):
                return fail(
                    f"Doorway {index + 1} does not connect two rooms or an exterior "
                    "opening. Move it onto a wall between a room and another room or "
                    "the outside.",
                    "manual_doorway_not_connecting",
                )
            side_a = room_side_a - 1 if room_side_a else None
            side_b = room_side_b - 1 if room_side_b else None
            exterior = side_a is None or side_b is None
            doorway_records.append(
                {
                    "id": index,
                    "orientation": orientation,
                    "center_px": center_px,
                    "width_px": width_px,
                    "width_m": round(width_m_value, 3),
                    "wall_thickness_px": thickness,
                    "rooms": [side_a, side_b],
                    "exterior": exterior,
                    "kind": "manual_door",
                    "manual": True,
                    "arc_support": None,
                    "leaf_support": None,
                }
            )

        adjacency = {room["id"]: set() for room in rooms_data}
        for doorway in doorway_records:
            first, second = doorway["rooms"]
            if first is not None and second is not None:
                adjacency[first].add(second)
                adjacency[second].add(first)
        visited = {rooms_data[0]["id"]}
        frontier = [rooms_data[0]["id"]]
        while frontier:
            current = frontier.pop()
            for neighbour in adjacency[current]:
                if neighbour not in visited:
                    visited.add(neighbour)
                    frontier.append(neighbour)
        if len(visited) != len(rooms_data):
            missing = sorted(set(adjacency) - visited)
            return fail(
                "Manual room outlines are disconnected. Add doorways so that room(s) "
                + ", ".join(str(room_id + 1) for room_id in missing)
                + " can be reached.",
                "manual_outline_disconnected",
            )
        for room in rooms_data:
            room["connected"] = bool(adjacency[room["id"]]) or len(rooms_data) == 1

        for doorway in doorway_records:
            doorway["center_m"] = [
                round((doorway["center_px"][0] - origin_x) / scale, 3),
                round((doorway["center_px"][1] - origin_y) / scale, 3),
            ]

        emit("detecting_rooms")
        wall_mask = np.zeros((height, width), dtype=np.uint8)
        for wall in wall_segments:
            half = thickness // 2
            if wall["orientation"] == "horizontal":
                y = int(round(wall["start_px"][1]))
                cv2.rectangle(
                    wall_mask,
                    (int(round(wall["start_px"][0])), y - half),
                    (int(round(wall["end_px"][0])), y + half),
                    255,
                    -1,
                )
            else:
                x = int(round(wall["start_px"][0]))
                cv2.rectangle(
                    wall_mask,
                    (x - half, int(round(wall["start_px"][1]))),
                    (x + half, int(round(wall["end_px"][1]))),
                    255,
                    -1,
                )
        cv2.imwrite(str(diagnostics_dir / "walls_mask.png"), wall_mask)
        cv2.imwrite(str(diagnostics_dir / "barrier.png"), (labels > 0).astype(np.uint8) * 255)
        cv2.imwrite(
            str(diagnostics_dir / "rooms_detected.png"),
            self._visualize_rooms(image, rooms_data),
        )
        cv2.imwrite(
            str(diagnostics_dir / "openings_detected.png"),
            self._visualize_openings(image, doorway_records, []),
        )
        (diagnostics_dir / "manual_outline.json").write_text(
            json.dumps(
                {
                    "rooms": room_defs,
                    "doorways": doorway_records,
                    "wall_thickness_px": thickness,
                },
                indent=2,
            )
        )
        (diagnostics_dir / "segmentation.json").write_text(
            json.dumps(
                {
                    "source": "manual_outline",
                    "rooms": [
                        {
                            "id": room["id"],
                            "bounds_px": room["bounds_px"],
                            "area_px": room["area_px"],
                        }
                        for room in rooms_data
                    ],
                    "doorways": len(doorway_records),
                    "windows": 0,
                },
                indent=2,
            )
        )
        emit("validating_layout")

        warnings = list(dict.fromkeys(warnings))
        stairs: List[Dict] = []
        try:
            from stairs import detect_stairs

            stairs = detect_stairs(
                image,
                (origin_x, origin_y),
                scale,
                scale_verified=scale_verified,
                metric_scale=scale_source
                in {
                    "provided_dimensions",
                    "estimated_from_doors",
                    "estimated_from_dimensions",
                    "estimated_from_labels",
                },
                entry_points=[
                    (float(door["center_m"][0]), float(door["center_m"][1]))
                    for door in doorway_records
                    if door.get("center_m")
                ],
            )
        except Exception as exc:
            warnings.append(f"Stair detection was skipped: {exc}")
        stairs = self._reject_stairs_outside_envelope(stairs, walls_bbox, warnings)
        return {
            "status": "completed",
            "image_dimensions": [int(width), int(height)],
            "preprocessing": {"source": "manual_outline"},
            "inverted_drawing": False,
            "wall_pixel_ratio": round(
                float(np.count_nonzero(wall_mask)) / float(width * height), 4
            ),
            "scale_pixels_per_meter": round(scale, 3),
            "scale_source": scale_source,
            "scale_verified": bool(scale_verified),
            "footprint_px": walls_bbox,
            "footprint_m": {
                "width": round(walls_bbox["width"] / scale, 3),
                "height": round(walls_bbox["height"] / scale, 3),
            },
            "rooms": rooms_data,
            "wall_segments": wall_segments,
            "doorways": doorway_records,
            "windows": [],
            "openings": [],
            "stairs": stairs,
            "segmentation": {
                "source": "manual_outline",
                "selected_attempt": "manual",
                "attempts": [],
                "doorways": len(doorway_records),
                "windows": 0,
                "diagnostics_dir": f"geometry/{job_id}",
            },
            "warnings": warnings,
        }

    def _save_success_diagnostics(
        self,
        diagnostics_dir: Path,
        image: np.ndarray,
        wall_mask: np.ndarray,
        barrier: np.ndarray,
        rooms: List[Dict],
        doorways: List[Dict],
        windows: List[Dict],
        attempts: List[Dict],
    ):
        cv2.imwrite(str(diagnostics_dir / "walls_mask.png"), wall_mask)
        cv2.imwrite(str(diagnostics_dir / "barrier.png"), barrier)
        cv2.imwrite(
            str(diagnostics_dir / "rooms_detected.png"),
            self._visualize_rooms(image, rooms),
        )
        cv2.imwrite(
            str(diagnostics_dir / "openings_detected.png"),
            self._visualize_openings(image, doorways, windows),
        )
        (diagnostics_dir / "segmentation.json").write_text(
            json.dumps(
                {
                    "attempts": attempts,
                    "rooms": [
                        {
                            "id": room["id"],
                            "bounds_px": room["bounds_px"],
                            "area_px": room["area_px"],
                            "component_label": room["component_label"],
                        }
                        for room in rooms
                    ],
                    "doorways": len(doorways),
                    "windows": len(windows),
                },
                indent=2,
            )
        )

    def _fail_with_diagnostics(
        self,
        job_id: str,
        diagnostics_dir: Path,
        image: np.ndarray,
        wall_mask: Optional[np.ndarray],
        barrier: Optional[np.ndarray],
        error: str,
        error_code: str,
        warnings: List[str],
        diagnostics: Dict,
        lines: Optional[List[Dict]] = None,
        gaps: Optional[List[Dict]] = None,
    ) -> Dict:
        if wall_mask is not None:
            cv2.imwrite(str(diagnostics_dir / "walls_mask.png"), wall_mask)
        if barrier is not None:
            cv2.imwrite(str(diagnostics_dir / "barrier.png"), barrier)
            cv2.imwrite(
                str(diagnostics_dir / "barrier_overlay.png"),
                self._visualize_barrier(image, barrier),
            )
        if lines:
            cv2.imwrite(
                str(diagnostics_dir / "walls_detected.png"),
                self._visualize_lines(image, lines, gaps or []),
            )
        (diagnostics_dir / "parse_failure.json").write_text(
            json.dumps(
                {
                    "job_id": job_id,
                    "error": error,
                    "error_code": error_code,
                    "warnings": warnings,
                    "diagnostics": diagnostics,
                    "lines": [
                        {
                            "orientation": line["orientation"],
                            "position_px": line["pos"],
                            "thickness_px": line["thickness_px"],
                            "intervals": line["intervals"],
                            "exterior": line.get("exterior"),
                        }
                        for line in (lines or [])
                    ],
                    "gaps": gaps or [],
                },
                indent=2,
                default=str,
            )
        )
        return {
            "status": "failed",
            "error": error,
            "error_code": error_code,
            "warnings": list(dict.fromkeys(warnings)),
            "attempts": diagnostics.get("attempts", []),
            "wall_pixel_ratio": diagnostics.get("wall_pixel_ratio"),
            "diagnostics_dir": f"geometry/{job_id}",
        }

    def _visualize_rooms(self, image: np.ndarray, rooms: List[Dict]) -> np.ndarray:
        canvas = image.copy()
        palette = [
            (66, 135, 245),
            (64, 192, 87),
            (250, 176, 5),
            (220, 78, 78),
            (156, 89, 209),
            (54, 194, 201),
            (233, 120, 60),
            (110, 168, 86),
        ]
        for room in rooms:
            color = palette[room["id"] % len(palette)]
            overlay = image.copy()
            cv2.fillPoly(overlay, [np.array(room["polygon_px"], dtype=np.int32)], color)
            cv2.addWeighted(overlay, 0.35, canvas, 0.65, 0, canvas)
            x, y, w, h = room["bounds_px"]
            cv2.putText(
                canvas,
                f"Room {room['id'] + 1}",
                (x + 6, y + 22),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (20, 20, 20),
                2,
            )
        return canvas

    def _visualize_openings(
        self, image: np.ndarray, doorways: List[Dict], windows: List[Dict]
    ) -> np.ndarray:
        canvas = image.copy()
        for door in doorways:
            cx, cy = map(int, door["center_px"])
            cv2.circle(canvas, (cx, cy), 10, (0, 0, 230), -1)
            cv2.putText(
                canvas,
                f"D {door['width_m']:.1f}m",
                (cx + 12, cy - 6),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (0, 0, 180),
                1,
            )
        for window in windows:
            cx, cy = map(int, window["center_px"])
            cv2.circle(canvas, (cx, cy), 8, (60, 170, 30), -1)
            cv2.putText(
                canvas,
                f"W {window['width_m']:.1f}m",
                (cx + 10, cy + 16),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.42,
                (30, 130, 10),
                1,
            )
        return canvas

    def _visualize_lines(
        self, image: np.ndarray, lines: List[Dict], gaps: List[Dict]
    ) -> np.ndarray:
        canvas = image.copy()
        for line in lines:
            position = int(line["pos"])
            thickness = max(1, int(line["thickness_px"]))
            color = (0, 0, 255) if line.get("exterior") else (255, 0, 0)
            for start, end in line["intervals"]:
                if line["orientation"] == "horizontal":
                    cv2.rectangle(
                        canvas,
                        (start, position - thickness // 2),
                        (end, position + thickness // 2),
                        color,
                        2,
                    )
                else:
                    cv2.rectangle(
                        canvas,
                        (position - thickness // 2, start),
                        (position + thickness // 2, end),
                        color,
                        2,
                    )
        for gap in gaps:
            start, end = gap["span_px"]
            position = gap["line_px"]
            thickness = max(1, int(gap["wall_thickness_px"]))
            color = (0, 180, 255) if gap["sealed"] else (0, 255, 0)
            if gap["orientation"] == "horizontal":
                cv2.rectangle(
                    canvas,
                    (start, position - thickness // 2 - 2),
                    (end, position + thickness // 2 + 2),
                    color,
                    2,
                )
            else:
                cv2.rectangle(
                    canvas,
                    (position - thickness // 2 - 2, start),
                    (position + thickness // 2 + 2, end),
                    color,
                    2,
                )
        return canvas

    def _visualize_barrier(self, image: np.ndarray, barrier: np.ndarray) -> np.ndarray:
        canvas = image.copy()
        overlay = canvas.copy()
        overlay[barrier > 0] = (40, 40, 220)
        cv2.addWeighted(overlay, 0.35, canvas, 0.65, 0, canvas)
        return canvas

    def _flag_diagonals(self, wall_mask: np.ndarray, warnings: List[str]):
        total_wall_pixels = float(np.count_nonzero(wall_mask))
        if total_wall_pixels == 0:
            return
        covered = np.zeros_like(wall_mask)
        height, width = wall_mask.shape
        min_diagonal_length = int(min(width, height) * 0.08)
        diagonal = cv2.HoughLinesP(
            wall_mask, 1, np.pi / 180, threshold=60,
            minLineLength=min_diagonal_length, maxLineGap=4,
        )
        if diagonal is None:
            return
        for x1, y1, x2, y2 in diagonal.reshape(-1, 4):
            x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
            if abs(x2 - x1) <= 6 or abs(y2 - y1) <= 6:
                continue
            cv2.line(covered, (x1, y1), (x2, y2), 255, 3)
        diagonal_fraction = float(np.count_nonzero(covered)) / total_wall_pixels
        if diagonal_fraction > 0.02:
            warnings.append(
                "The plan contains diagonal wall sections. Only axis-aligned walls are "
                "reconstructed; diagonal areas are approximated."
            )
