"""Room labels read from a PDF drawing's text layer.

CAD exports usually keep room names and their stated sizes ("MASTER BED /
17'0"X16'0"") as real text. Reading that text is exact, unlike OCR on the
raster, so the room-type proposal can use what the architect wrote instead of
guessing from geometry. A stated size is only reported next to the measured
one; it never overrides the measured geometry or the confirmed scale.

Positions are returned in the raster's pixel space, derived from the page size
and the dimensions of the image the parser actually used, so a resized raster
still lines up. Rotated pages and deskewed rasters are not mapped: labels are
skipped there rather than placed in the wrong room.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# Label words to room types. Order matters: the first match wins, so more
# specific words come first. Types outside the engine's set stay "unknown" but
# keep the drawing's name, so they are named correctly and left unfurnished.
_TYPE_WORDS: Tuple[Tuple[str, str], ...] = (
    (r"\b(?:DRESS(?:ING)?|WARDROBE|W\.?I\.?C)\b", "unknown"),
    (r"\b(?:TOILET|BATH(?:ROOM)?|W\.?C\.?|POWDER|WASH ?ROOM|ENSUITE|EN-SUITE)\b", "bathroom"),
    (r"\b(?:BED(?:ROOM)?|BR|GUEST ROOM|KIDS? ROOM|NURSERY)\b", "bedroom"),
    (r"\b(?:KITCHEN|KIT|PANTRY)\b", "kitchen"),
    (r"\bDINING\b", "dining_room"),
    (r"\b(?:LIVING|LOUNGE|FAMILY|DRAWING ROOM|SITTING)\b", "living_room"),
    (r"\b(?:FOYER|ENTRANCE|ENTRY|VESTIBULE)\b", "entrance"),
    (r"\b(?:CORRIDOR|PASSAGE|LOBBY|HALLWAY)\b", "hallway"),
    (r"\b(?:BALCONY|TERRACE|DECK|VERANDAH?)\b", "balcony"),
)

_FT_IN = r"(\d{1,3})\s*'\s*-?\s*(\d{1,2}(?:\.\d+)?)?\s*\"?"
_SIZE_FT = re.compile(rf"^{_FT_IN}\s*[xX×]\s*{_FT_IN}$")
_SIZE_M = re.compile(r"^(\d{1,2}(?:\.\d{1,3})?)\s*m?\s*[xX×]\s*(\d{1,2}(?:\.\d{1,3})?)\s*m?$")
_SIZE_MM = re.compile(r"^(\d{3,5})\s*(?:mm)?\s*[xX×]\s*(\d{3,5})\s*(?:mm)?$")
_NAME = re.compile(r"^[A-Z][A-Z .&/-]{1,30}$")


def room_type_for_label(text: str) -> Optional[str]:
    """Map a drawing label to an engine room type, or None if it names no room."""
    upper = text.upper()
    for pattern, room_type in _TYPE_WORDS:
        if re.search(pattern, upper):
            return room_type
    return None


def parse_stated_size(text: str) -> Optional[Dict]:
    """Parse "17'0"X16'0"", "3.5 x 4.2" or "3500 X 4200" into metres."""
    value = text.strip().replace("’", "'").replace("”", '"').replace("″", '"').replace("′", "'")
    match = _SIZE_FT.match(value)
    if match:
        a_ft, a_in, b_ft, b_in = match.groups()
        a = (int(a_ft) + float(a_in or 0) / 12.0) * 0.3048
        b = (int(b_ft) + float(b_in or 0) / 12.0) * 0.3048
        return {"text": value, "unit": "ft-in", "a_m": round(a, 3), "b_m": round(b, 3)}
    match = _SIZE_MM.match(value)
    if match:
        return {
            "text": value,
            "unit": "mm",
            "a_m": round(int(match.group(1)) / 1000.0, 3),
            "b_m": round(int(match.group(2)) / 1000.0, 3),
        }
    match = _SIZE_M.match(value)
    if match:
        return {"text": value, "unit": "m", "a_m": float(match.group(1)), "b_m": float(match.group(2))}
    return None


def _text_lines(pdf_path: Path, page_index: int = 0) -> Tuple[Tuple[float, float], List[Tuple[Tuple[float, float, float, float], str]]]:
    """Return (page size in points, [(bbox top-left origin, text)]) for one page."""
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(str(pdf_path))
    try:
        page = document[page_index]
        if int(page.get_rotation() or 0) % 360:
            return (0.0, 0.0), []
        width, height = page.get_size()
        textpage = page.get_textpage()
        lines: List[Tuple[Tuple[float, float, float, float], str]] = []
        for index in range(textpage.count_rects()):
            left, bottom, right, top = textpage.get_rect(index)
            text = textpage.get_text_bounded(left, bottom, right, top)
            for part in re.split(r"[\r\n]+", text or ""):
                part = " ".join(part.split())
                if part:
                    lines.append(((left, height - top, right, height - bottom), part))
        return (width, height), lines
    finally:
        document.close()


def extract_room_labels(
    pdf_path: Path | str,
    image_dimensions: Sequence[int],
    deskew_deg: float = 0.0,
    page_index: int = 0,
) -> Dict:
    """Read room labels and stated sizes from one page of a PDF drawing.

    Returns ``{"labels": [...], "skipped_reason": str | None}``. Each label has
    the text, the room type it implies (or None), its centre in raster pixels,
    and the stated size in metres when a size line sits directly below it.
    """
    path = Path(pdf_path)
    if path.suffix.lower() != ".pdf":
        return {"labels": [], "skipped_reason": "not_pdf"}
    if abs(float(deskew_deg or 0.0)) > 0.25:
        return {"labels": [], "skipped_reason": "raster_deskewed"}
    try:
        (page_w, page_h), lines = _text_lines(path, page_index)
    except Exception as exc:  # noqa: BLE001 - a missing text layer is not fatal
        return {"labels": [], "skipped_reason": f"text_layer_unreadable: {exc}"}
    if not lines or not page_w or not page_h:
        return {"labels": [], "skipped_reason": "no_text_layer"}
    if not image_dimensions or len(image_dimensions) < 2:
        return {"labels": [], "skipped_reason": "no_image_dimensions"}
    sx = float(image_dimensions[0]) / page_w
    sy = float(image_dimensions[1]) / page_h

    sizes = [(bbox, parse_stated_size(text)) for bbox, text in lines]
    labels: List[Dict] = []
    for bbox, text in lines:
        if parse_stated_size(text) or not _NAME.match(text.upper()) or "PLAN" in text.upper():
            continue
        room_type = room_type_for_label(text)
        cx = (bbox[0] + bbox[2]) / 2.0
        line_h = max(1.0, bbox[3] - bbox[1])
        # The size line, when present, sits just below the name and roughly
        # centred under it. Pick the closest such line.
        below = [
            (abs((sb[0] + sb[2]) / 2.0 - cx) + abs(sb[1] - bbox[3]), size)
            for sb, size in sizes
            if size
            and -0.5 * line_h <= sb[1] - bbox[3] <= 2.5 * line_h
            and abs((sb[0] + sb[2]) / 2.0 - cx) <= max(40.0, (bbox[2] - bbox[0]) * 1.5)
        ]
        stated = min(below, key=lambda item: item[0])[1] if below else None
        labels.append(
            {
                "text": text,
                "room_type": room_type,
                "center_px": [round(cx * sx, 1), round((bbox[1] + bbox[3]) / 2.0 * sy, 1)],
                "stated_size": stated,
            }
        )
    return {"labels": labels, "skipped_reason": None}
