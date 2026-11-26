"""Detect staircases from a parsed, axis-aligned floor plan image.

The parser already vectorises walls and rooms. Stair treads are the other
strong repetitive pattern on a plan: a run of thin, evenly spaced parallel
lines. This module isolates black line work (coloured walls, furniture and
dimension lines are ignored), clusters tread lines, merges perpendicular
flights into L-shaped stairs and returns them in metres relative to the same
origin as the rooms and walls.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# A tread line is only trusted when it is a thin ink stroke of roughly this
# length. Short strokes are text or symbols; long strokes are walls.
MIN_TREAD_LENGTH_M = 0.45
MAX_TREAD_LENGTH_M = 2.8
# Treads are drawn between these spacings in real stair construction.
MIN_TREAD_SPACING_M = 0.14
MAX_TREAD_SPACING_M = 0.5
MIN_TREADS = 5
MIN_RUN_M = 1.8
MIN_WIDTH_M = 0.65
MAX_WIDTH_M = 2.5
# An upper sheet often draws only the treads that arrive at that storey: a few
# straight steps beside a winder, connected to the flight below.  Such a
# fragment is still real stair drawing, and is used to locate the stairwell for
# registration and floor linking, but it is never built or walked on its own.
MIN_PARTIAL_RUN_M = 0.7
MIN_PARTIAL_WIDTH_M = 0.8
# A single walkable flight is at most this wide. Anything wider that still
# reads as one band of treads is two parallel flights drawn side by side.
MAX_FLIGHT_WIDTH_M = 1.6
# Two parallel flights sharing a landing need at least this much band width
# (~0.95 m per flight). Narrower bands are one straight flight, never a dog-leg.
MIN_DOGLEG_BAND_M = 1.9
# The widest tread band worth reading as a stairwell (two flights + handrail).
MAX_BAND_WIDTH_M = 2.8
# A single straight flight must not need risers taller than this. When the
# drawn treads would produce 0.3 m risers the same tread count split over two
# flights gives comfortable ~0.17 m risers, which is direct evidence for a
# half-turn (dog-leg) stair.
MAX_SINGLE_RISER_M = 0.21
# Two perpendicular flights belong to one L-shaped stair when their rectangles
# touch within this distance.
JUNCTION_TOLERANCE_M = 0.4
STAIR_RISE_M = 3.0


def _ink_mask(image: np.ndarray, light_lines: bool = False) -> np.ndarray:
    """Grey line work only; coloured plan symbology is excluded.

    Treads are commonly drawn as light grey, one-pixel-high strokes, so the
    threshold has to reach into the grey range and no morphological opening may
    run: a 2x2 opening erases every one-pixel line on the sheet.

    ``light_lines`` selects plans drawn light-on-dark.  There the room fill is a
    dark (mid-value) colour and the treads are white strokes on top of it, so
    the dark-line rule would turn the whole floor into ink and bury the treads.
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    _, saturation, value = cv2.split(hsv)
    if light_lines:
        mask = ((value > 150) & (saturation < 90)).astype(np.uint8) * 255
    else:
        mask = ((value < 200) & (saturation < 90)).astype(np.uint8) * 255
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count > 1:
        areas = stats[:, cv2.CC_STAT_AREA]
        remove = np.isin(labels, np.where(areas < 4)[0])
        mask[remove] = 0
    return mask


def _merge_collinear(raw: Sequence[Tuple[float, float, float]]) -> List[Dict]:
    """Merge Hough fragments that lie on the same tread line."""
    ordered = sorted(raw, key=lambda item: item[0])
    groups: List[Dict] = []
    for position, low, high in ordered:
        merged = False
        for group in groups:
            if abs(group["position"] - position) > 3:
                continue
            overlap = min(group["high"], high) - max(group["low"], low)
            shorter = min(group["high"] - group["low"], high - low)
            # Two strokes only belong to one tread when they actually share
            # length. A wall run that ends a few pixels beside a tread is a
            # different line; merging them stretches the tread past the flight
            # and corrupts its width and run.
            if overlap < 0.25 * max(1.0, shorter):
                continue
            count = group["count"]
            group["position"] = (group["position"] * count + position) / (count + 1)
            group["low"] = min(group["low"], low)
            group["high"] = max(group["high"], high)
            group["count"] = count + 1
            merged = True
            break
        if not merged:
            groups.append(
                {
                    "position": float(position),
                    "low": float(low),
                    "high": float(high),
                    "count": 1,
                }
            )
    return groups


def _scan_runs(
    mask: np.ndarray, min_len: int, max_len: int, bridge: int, horizontal: bool
) -> List[Tuple[float, float, float]]:
    """Find thin, isolated line strokes by scanning rows and columns.

    Hough detection is probabilistic: on a busy sheet it can skip correct
    treads while locking on to furniture.  A stair's treads are, however,
    strictly axis-aligned thin strokes, so a deterministic run scan finds
    them every time.  Dashed treads (the part of the flight above the plan's
    cut line) are reconnected first with a short horizontal closing; the
    kernel is kept shorter than one tread spacing so distinct treads never
    merge.

    Strokes are only kept when the rows/columns a few pixels away are empty.
    That rejects walls, filled room areas and text, which are thick in the
    perpendicular direction, while a 1-3 px tread survives.
    """
    binary = mask > 0
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(1, bridge), 1))
    strokes: List[Tuple[float, float, float]] = []
    source = binary if horizontal else binary.T
    if bridge > 1:
        source = cv2.morphologyEx(
            source.astype(np.uint8), cv2.MORPH_CLOSE, kernel
        ) > 0
    height, width = source.shape
    for position in range(height):
        row = source[position]
        indices = np.flatnonzero(row)
        if indices.size == 0 or indices[-1] - indices[0] + 1 < min_len:
            continue
        breaks = np.flatnonzero(np.diff(indices) > 1)
        starts = np.r_[indices[0], indices[breaks + 1]]
        ends = np.r_[indices[breaks], indices[-1]]
        for start, end in zip(starts, ends):
            length = int(end - start + 1)
            if not (min_len <= length <= max_len):
                continue
            neighbours = [
                source[position + offset, start : end + 1]
                for offset in (-3, 3)
                if 0 <= position + offset < height
            ]
            if neighbours and float(np.mean([item.mean() for item in neighbours])) > 0.5:
                continue
            strokes.append((float(position), float(start), float(end)))
    return strokes


def _spans_align(first: Dict, second: Dict) -> bool:
    overlap = min(first["high"], second["high"]) - max(first["low"], second["low"])
    shorter = min(first["high"] - first["low"], second["high"] - second["low"])
    return overlap >= 0.55 * max(shorter, 1.0)


def _plausible_gap(
    gap_px: float, first: Dict, second: Dict, scale: float, relative: bool
) -> bool:
    if gap_px <= 0:
        return False
    if relative:
        span = min(first["high"] - first["low"], second["high"] - second["low"])
        return span > 0 and 0.05 * span <= gap_px <= 0.36 * span
    gap = gap_px / scale
    return MIN_TREAD_SPACING_M <= gap <= MAX_TREAD_SPACING_M


def _cluster_treads(
    lines: Sequence[Dict],
    scale: float,
    relative: bool = False,
    min_treads: int = MIN_TREADS,
) -> List[List[Dict]]:
    """Group neighbouring tread lines whose spans overlap consistently.

    When the sheet's scale is only estimated, tread spacing is judged against
    the drawn tread length instead of absolute metres: a stair's tread depth is
    a steady fraction (roughly 1:7) of its width, and that holds no matter what
    the pixels-per-metre guess is.

    A flight is a *rhythm*, and a stairwell often draws two rhythms side by
    side: the straight run's treads and a winder fan with a wider pitch. A
    single greedy pass locks onto whichever rhythm it meets first and swallows
    the other's lines, which is why a correctly drawn flight was accepted at
    one estimated scale and rejected at another. Every line is therefore tried
    as the start of its own rhythm, and each resulting chain is offered to the
    geometry filters, so the run's own treads always survive as a candidate.
    """
    ordered = list(lines)
    chains: List[List[Dict]] = []
    seen: set = set()
    count = len(ordered)
    for seed_index in range(count):
        seed = ordered[seed_index]
        best: Optional[List[Dict]] = None
        for next_index in range(seed_index + 1, min(count, seed_index + 6)):
            neighbour = ordered[next_index]
            period = neighbour["position"] - seed["position"]
            if not _plausible_gap(period, seed, neighbour, scale, relative):
                continue
            if not _spans_align(seed, neighbour):
                continue
            chain = [seed, neighbour]
            last = neighbour
            for other in ordered[next_index + 1 :]:
                gap = other["position"] - last["position"]
                if gap <= 0:
                    continue
                if 0.75 * period <= gap <= 1.3 * period and _spans_align(last, other):
                    chain.append(other)
                    last = other
            if best is None or len(chain) > len(best):
                best = chain
        if best is None or len(best) < min_treads:
            continue
        key = tuple(round(line["position"], 1) for line in best)
        if key in seen:
            continue
        seen.add(key)
        chains.append(best)
    chains.sort(key=len, reverse=True)
    kept: List[List[Dict]] = []
    kept_keys: List[set] = []
    for chain in chains:
        positions = {round(line["position"], 1) for line in chain}
        if any(positions <= other for other in kept_keys):
            continue
        kept.append(chain)
        kept_keys.append(positions)
    return kept


def _span_coverage(mask: np.ndarray, lines: Sequence[Dict], horizontal: bool) -> float:
    coverages: List[float] = []
    height, width = mask.shape
    for line in lines:
        low = max(0, int(round(line["low"])))
        high = min((width if horizontal else height) - 1, int(round(line["high"])))
        if high <= low:
            continue
        if horizontal:
            row = min(height - 1, max(0, int(round(line["position"]))))
            sample = mask[row, low:high]
        else:
            column = min(width - 1, max(0, int(round(line["position"]))))
            sample = mask[low:high, column]
        if len(sample):
            coverages.append(float(np.count_nonzero(sample)) / len(sample))
    return float(np.mean(coverages)) if coverages else 1.0


def _trim_tread_band(
    mask: np.ndarray,
    lines: Sequence[Dict],
    horizontal: bool,
    low: float,
    high: float,
    bridge_px: float = 6.0,
) -> Tuple[float, float]:
    """Shrink a tread band to the drawn treads, excluding enclosing walls.

    A tread stroke often runs straight into the wall beside the flight, and the
    dash-bridging scan then reads tread plus wall as one long line.  Walls are
    inked along the whole run while tread columns carry only a few strokes, so
    columns that are inked for most of the run are wall, not stair.
    """
    binary = (mask > 0).astype(np.uint8)
    height, width = binary.shape
    first = int(round(lines[0]["position"]))
    last = int(round(lines[-1]["position"]))
    low_i = max(0, int(round(low)))
    high_i = min(width if horizontal else height, int(round(high)) + 1)
    if last <= first or high_i - low_i < 8:
        return low, high
    if horizontal:
        band = binary[first : last + 1, low_i:high_i]
        occupancy = band.mean(axis=0)
    else:
        band = binary[low_i:high_i, first : last + 1]
        occupancy = band.mean(axis=1)
    keep = occupancy <= 0.5
    if not np.any(keep):
        return low, high
    edges = np.diff(np.r_[False, keep, False].astype(np.int8))
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1) - 1
    if not len(starts):
        return low, high
    runs = [
        (float(low_i + start), float(low_i + end))
        for start, end in zip(starts, ends)
    ]
    # The drawn treads are the width reference, not the occupancy columns: a
    # handrail or balustrade crosses the flight and is inked down every column
    # it passes, so the longest clear run stops short of the real tread end.
    # The 25th/75th percentile span of the tread strokes ignores the odd line
    # that runs on into a wall while keeping the body of the flight.
    p_low = float(np.percentile([line["low"] for line in lines], 25))
    p_high = float(np.percentile([line["high"] for line in lines], 75))

    def band_overlap(run: Tuple[float, float]) -> float:
        return min(run[1], p_high) - max(run[0], p_low)

    start, end = max(runs, key=band_overlap)
    # Re-cross a thin crossing stroke (a handrail is drawn as a few thin lines,
    # roughly 6 cm apart) that lives inside the drawn tread extent. A wall gap
    # is wider and sits outside the tread body, so it is still trimmed away.
    for run_start, run_end in sorted(runs):
        if run_end < p_low - 1 or run_start > p_high + 1:
            continue
        if 0 < run_start - end <= bridge_px:
            end = max(end, run_end)
        elif 0 < start - run_end <= bridge_px:
            start = min(start, run_start)
    if end - start < 8:
        return low, high
    return float(max(low_i, start)), float(min(high_i - 1, end))


def _find_flights(
    mask: np.ndarray,
    origin: Tuple[float, float],
    scale: float,
    relative: bool = False,
    allow_partial: bool = False,
) -> List[Dict]:
    height, width = mask.shape[:2]
    min_length_px = 8 if relative else int(MIN_TREAD_LENGTH_M * scale)
    segments = cv2.HoughLinesP(
        mask,
        1,
        np.pi / 360,
        threshold=30,
        minLineLength=max(8, min_length_px),
        maxLineGap=max(6, int(0.25 * scale)),
    )
    increments: Dict[str, List[Tuple[float, float, float]]] = {
        "horizontal": [],
        "vertical": [],
    }
    if segments is not None:
        for x1, y1, x2, y2 in segments.reshape(-1, 4):
            length_px = math.hypot(x2 - x1, y2 - y1)
            length = length_px / scale
            if relative:
                if length_px < 8:
                    continue
            elif not (MIN_TREAD_LENGTH_M <= length <= MAX_TREAD_LENGTH_M):
                continue
            if abs(y2 - y1) <= 2:
                increments["horizontal"].append(
                    (float(min(y1, y2)), float(min(x1, x2)), float(max(x1, x2)))
                )
            elif abs(x2 - x1) <= 2:
                increments["vertical"].append(
                    (float(min(x1, x2)), float(min(y1, y2)), float(max(y1, y2)))
                )

    # Hough is probabilistic and drops correctly drawn treads on busy sheets.
    # Add the deterministic run scan, which finds the same thin strokes every
    # time and also reconnects the dashed upper flight.
    if relative:
        scan_min, scan_max, bridge = 8, max(height, width), 3
    else:
        scan_min = max(3, int(MIN_TREAD_LENGTH_M * scale))
        scan_max = max(scan_min, int(MAX_TREAD_LENGTH_M * scale))
        bridge = max(3, min(21, int(0.6 * MIN_TREAD_SPACING_M * scale)))
    increments["horizontal"].extend(
        _scan_runs(mask, scan_min, scan_max, bridge, horizontal=True)
    )
    increments["vertical"].extend(
        _scan_runs(mask, scan_min, scan_max, bridge, horizontal=False)
    )
    flights: List[Dict] = []
    for orientation, raw in increments.items():
        if len(raw) < MIN_TREADS:
            continue
        horizontal = orientation == "horizontal"
        clusters = _cluster_treads(
            _merge_collinear(raw), scale, relative=relative, min_treads=MIN_TREADS
        )
        for lines in clusters:
            first, last = lines[0], lines[-1]
            low = float(np.median([line["low"] for line in lines]))
            high = float(np.median([line["high"] for line in lines]))
            low, high = _trim_tread_band(
                mask, lines, horizontal, low, high, bridge_px=max(4.0, 0.06 * scale)
            )
            span_px = high - low
            run_px = last["position"] - first["position"]
            width_m = span_px / scale
            run_m = run_px / scale
            spacing = np.diff([line["position"] for line in lines])
            mean_spacing = float(np.mean(spacing)) if len(spacing) else 1.0
            regularity = float(np.std(spacing)) / max(1e-6, mean_spacing)
            if regularity > 0.35:
                continue
            partial = False
            if relative:
                # Judge the flight by its own proportions: a stair is several
                # treads long and roughly 5-20 tread-depth units wide.
                if span_px < 30 or run_px < 4.0 * mean_spacing:
                    continue
                if not 0.04 <= mean_spacing / span_px <= 0.36:
                    continue
            elif allow_partial:
                # Only the arriving treads may be drawn on this sheet (the
                # flight leaves through the floor below), so a short run is
                # still genuine stair drawing.  It is reported as a partial
                # stairwell and is never walked or rendered on its own.
                # A tread deeper than about a third of the flight's width is
                # the classic period-doubled alias: the cluster has sampled
                # every other drawn tread line (a winder fan or the storey
                # above supplies the in-between strokes).
                if not 0.05 <= mean_spacing / span_px <= 0.36:
                    continue
                complete = (
                    MIN_WIDTH_M <= width_m <= MAX_BAND_WIDTH_M
                    and run_m >= MIN_RUN_M
                )
                if not complete and not (
                    MIN_PARTIAL_WIDTH_M <= width_m <= MAX_BAND_WIDTH_M
                    and run_m >= MIN_PARTIAL_RUN_M
                ):
                    continue
                partial = not complete
            elif not (
                MIN_WIDTH_M <= width_m <= MAX_BAND_WIDTH_M and run_m >= MIN_RUN_M
            ):
                continue
            else:
                if not 0.05 <= mean_spacing / span_px <= 0.36:
                    continue
            if horizontal:
                bbox_px = [low, first["position"], span_px, run_px]
            else:
                bbox_px = [first["position"], low, run_px, span_px]
            flights.append(
                {
                    "orientation": orientation,
                    "travel": "z" if horizontal else "x",
                    "bbox_px": bbox_px,
                    "rect_m": [
                        round((bbox_px[0] - origin[0]) / scale, 3),
                        round((bbox_px[1] - origin[1]) / scale, 3),
                        round(bbox_px[2] / scale, 3),
                        round(bbox_px[3] / scale, 3),
                    ],
                    "run_m": round(run_m, 3),
                    "width_m": round(width_m, 3),
                    "treads": len(lines),
                    "spacing_m": round(mean_spacing / scale, 3),
                    "regularity": round(regularity, 3),
                    "dash_coverage": round(_span_coverage(mask, lines, horizontal), 3),
                    "confidence": round(
                        max(0.35, min(0.98, 1.0 - regularity * 1.4))
                        * min(1.0, len(lines) / 8.0),
                        3,
                    ),
                    "partial": partial,
                }
            )
    return flights


def _overlap(start_a: float, end_a: float, start_b: float, end_b: float) -> float:
    return max(0.0, min(end_a, end_b) - max(start_a, start_b))


def _rect_iou(first: Sequence[float], second: Sequence[float]) -> float:
    if len(first) < 4 or len(second) < 4:
        return 0.0
    ax, az, aw, ad = [float(value) for value in first[:4]]
    bx, bz, bw, bd = [float(value) for value in second[:4]]
    overlap = _overlap(ax, ax + aw, bx, bx + bw) * _overlap(az, az + ad, bz, bz + bd)
    union = aw * ad + bw * bd - overlap
    return overlap / union if union > 0 else 0.0


def _merge_l_shape(first: Dict, second: Dict) -> Optional[Dict]:
    """Merge two perpendicular flights that meet at a corner landing."""
    if first.get("travel") == second.get("travel"):
        return None
    if first["travel"] == "x":
        x_flight, z_flight = first, second
    else:
        x_flight, z_flight = second, first

    xx, xz, xw, xd = x_flight["rect_m"]  # travels x, width in z
    zx, zz, zw, zd = z_flight["rect_m"]  # travels z, width in x
    x_center_z = xz + xd / 2
    z_center_x = zx + zw / 2
    # The x-travelling flight has to terminate on the width of the z flight,
    # and the z-travelling flight has to terminate on the width of the x flight.
    x_near = xx if abs(xx - z_center_x) <= abs(xx + xw - z_center_x) else xx + xw
    z_near = zz if abs(zz - x_center_z) <= abs(zz + zd - x_center_z) else zz + zd
    x_distance = max(0.0, abs(x_near - max(zx, min(x_near, zx + zw))))
    z_distance = max(0.0, abs(z_near - max(xz, min(z_near, xz + xd))))
    if x_distance > JUNCTION_TOLERANCE_M or z_distance > JUNCTION_TOLERANCE_M:
        return None
    x_far = xx + xw if abs(x_near - xx) < 1e-6 else xx
    z_far = zz + zd if abs(z_near - zz) < 1e-6 else zz
    if abs(x_far - x_near) < 0.8 or abs(z_far - z_near) < 0.8:
        return None

    # Solid treads are below the plan's cut plane; dashed treads are the part
    # above it, so the dashed flight is always the upper one.
    bottom, top = sorted(
        (x_flight, z_flight), key=lambda flight: flight["dash_coverage"], reverse=True
    )
    bottom_travels_x = bottom["travel"] == "x"
    if bottom_travels_x:
        bottom_start = (x_far, x_center_z)
        bottom_near = (x_near, x_center_z)
        top_near = (z_center_x, z_near)
        top_far = (z_center_x, z_far)
    else:
        # Here "top" is the x-travelling flight and "bottom" the z-travelling one.
        bottom_start = (z_center_x, z_far)
        bottom_near = (z_center_x, z_near)
        top_near = (x_near, x_center_z)
        top_far = (x_far, x_center_z)
    corner = (z_center_x, x_center_z)
    path = [bottom_start, bottom_near, corner, top_near, top_far]
    heights = [0.0]
    runs = [bottom["run_m"], top["run_m"]]
    landing_rise = STAIR_RISE_M * runs[0] / max(1e-6, runs[0] + runs[1])
    heights.extend([landing_rise / STAIR_RISE_M] * 3)
    heights.append(1.0)

    bbox_x = min(xx, zx)
    bbox_z = min(xz, zz)
    bbox_w = max(xx + xw, zx + zw) - bbox_x
    bbox_d = max(xz + xd, zz + zd) - bbox_z
    opening_rect = top["rect_m"]
    if top["travel"] == "z":
        opening = [
            round(opening_rect[0] - 0.12, 3),
            round(opening_rect[1] - 0.28, 3),
            round(opening_rect[2] + 0.24, 3),
            round(opening_rect[3] + 0.36, 3),
        ]
    else:
        opening = [
            round(opening_rect[0] - 0.28, 3),
            round(opening_rect[1] - 0.12, 3),
            round(opening_rect[2] + 0.56, 3),
            round(opening_rect[3] + 0.24, 3),
        ]
    return {
        "shape": "L",
        "bbox_m": [round(bbox_x, 3), round(bbox_z, 3), round(bbox_w, 3), round(bbox_d, 3)],
        "bbox_px": first.get("bbox_px"),
        "width_m": round(max(x_flight["width_m"], z_flight["width_m"]), 3),
        "run_m": round(x_flight["run_m"] + z_flight["run_m"], 3),
        "rise_m": STAIR_RISE_M,
        "bottom_m": [round(path[0][0], 3), round(path[0][1], 3)],
        "top_m": [round(path[-1][0], 3), round(path[-1][1], 3)],
        "path_m": [[round(x, 3), round(z, 3)] for x, z in path],
        "path_rise": [round(value, 4) for value in heights],
        "opening_m": opening,
        "flights": [bottom, top],
        "confidence": round(
            min(0.98, (x_flight["confidence"] + z_flight["confidence"]) / 2 + 0.08), 3
        ),
        "treads": int(
            round(
                (x_flight["run_m"] / max(1e-6, x_flight["spacing_m"]))
                + (z_flight["run_m"] / max(1e-6, z_flight["spacing_m"]))
            )
        )
        + 2,
    }


def _dog_leg(
    flight: Dict, entry_points: Sequence[Tuple[float, float]] = ()
) -> Optional[Dict]:
    """Model a wide tread band as a half-turn (dog-leg) stair.

    Plans draw the two flights of a half-turn stair side by side and run the
    tread lines straight across both, so the detector sees one band twice as
    wide as a flight.  A single straight run over that band would need ~0.3 m
    risers; the same tread count shared by two parallel flights gives standard
    ~0.17 m risers.  The walker therefore climbs one half, turns on the landing
    and climbs the other half back to the entry side.

    Both ends of a dog-leg are on the same side of the band.  That side is
    taken from the drawing: a half-turn stair is entered from the floor it
    serves, so the side nearest a doorway on this sheet is the entry side.
    """
    width = float(flight.get("width_m") or 0.0)
    run = float(flight.get("run_m") or 0.0)
    treads = int(flight.get("treads") or 0)
    spacing = float(flight.get("spacing_m") or 0.0)
    half = width / 2
    if (
        width < MIN_DOGLEG_BAND_M
        or width > MAX_BAND_WIDTH_M
        or run < MIN_RUN_M
        or treads < MIN_TREADS
        or spacing <= 0
    ):
        return None
    if not (MIN_WIDTH_M <= half <= MAX_FLIGHT_WIDTH_M):
        return None
    if STAIR_RISE_M / (treads + 1) <= MAX_SINGLE_RISER_M:
        # The treads already support a straight flight at a normal riser.
        return None

    x, z, w, d = [float(value) for value in flight["rect_m"][:4]]
    if flight["travel"] == "z":
        low_center = x + width * 0.25
        high_center = x + width * 0.75
        low_end = (x + width / 2, z)
        high_end = (x + width / 2, z + run)
    else:
        low_center = z + width * 0.25
        high_center = z + width * 0.75
        low_end = (x, z + width / 2)
        high_end = (x + run, z + width / 2)
    entry_at_high = True
    if entry_points:
        def nearest_distance(point: Tuple[float, float]) -> float:
            return min(
                math.hypot(point[0] - px, point[1] - pz) for px, pz in entry_points
            )
        entry_at_high = nearest_distance(high_end) <= nearest_distance(low_end)

    entry = high_end if entry_at_high else low_end
    far = low_end if entry_at_high else high_end
    if flight["travel"] == "z":
        entry_z, far_z = entry[1], far[1]
        path = [
            (low_center, entry_z),
            (low_center, far_z),
            (high_center, far_z),
            (high_center, entry_z),
        ]
        flight_rects = [[x, z, half, run], [x + half, z, half, run]]
    else:
        entry_x, far_x = entry[0], far[0]
        path = [
            (entry_x, low_center),
            (far_x, low_center),
            (far_x, high_center),
            (entry_x, high_center),
        ]
        flight_rects = [[x, z, run, half], [x, z + half, run, half]]

    flights: List[Dict] = []
    for index, rect in enumerate(flight_rects):
        entry = dict(flight)
        entry["rect_m"] = [round(value, 3) for value in rect]
        entry["width_m"] = round(half, 3)
        entry["run_m"] = round(run, 3)
        entry["id"] = index
        flights.append(entry)

    opening = [
        round(x - 0.15, 3),
        round(z - 0.15, 3),
        round(w + 0.3, 3),
        round(d + 0.3, 3),
    ]
    confidence = round(min(0.96, float(flight["confidence"]) * 0.95), 3)
    return {
        "shape": "dogleg",
        "bbox_m": [round(value, 3) for value in (x, z, w, d)],
        "bbox_px": flight.get("bbox_px"),
        "width_m": round(half, 3),
        "band_width_m": round(width, 3),
        "run_m": round(run * 2, 3),
        "rise_m": STAIR_RISE_M,
        "bottom_m": [round(path[0][0], 3), round(path[0][1], 3)],
        "top_m": [round(path[3][0], 3), round(path[3][1], 3)],
        "path_m": [[round(px, 3), round(pz, 3)] for px, pz in path],
        "path_rise": [0.0, 0.5, 0.5, 1.0],
        "opening_m": opening,
        "flights": flights,
        "confidence": confidence,
        "treads": int(round(treads * 2)),
        "dogleg_evidence": (
            f"{treads} drawn treads over a {width:.2f} m wide band would give "
            f"{STAIR_RISE_M / (treads + 1):.2f} m risers as one flight; split over two "
            "parallel flights they give a standard rise."
        ),
    }


def _single_flight(flight: Dict) -> Dict:
    rect = flight["rect_m"]
    if flight["travel"] == "x":
        z = rect[1] + rect[3] / 2
        start = (rect[0], z)
        end = (rect[0] + rect[2], z)
        opening = [rect[0] - 0.28, rect[1] - 0.12, rect[2] + 0.56, rect[3] + 0.24]
    else:
        x = rect[0] + rect[2] / 2
        start = (x, rect[1])
        end = (x, rect[1] + rect[3])
        opening = [rect[0] - 0.12, rect[1] - 0.28, rect[2] + 0.24, rect[3] + 0.56]
    return {
        "shape": "straight",
        "bbox_m": rect,
        "bbox_px": flight.get("bbox_px"),
        "width_m": flight["width_m"],
        "run_m": flight["run_m"],
        "rise_m": STAIR_RISE_M,
        "bottom_m": [round(start[0], 3), round(start[1], 3)],
        "top_m": [round(end[0], 3), round(end[1], 3)],
        "path_m": [
            [round(start[0], 3), round(start[1], 3)],
            [round(end[0], 3), round(end[1], 3)],
        ],
        "path_rise": [0.0, 1.0],
        "opening_m": [round(value, 3) for value in opening],
        "flights": [flight],
        "confidence": flight["confidence"],
        "treads": int(round(flight["run_m"] / max(1e-6, flight["spacing_m"]))) + 1,
    }


def detect_stairs(
    image: np.ndarray,
    origin: Tuple[float, float],
    scale_pixels_per_meter: float,
    scale_verified: bool = True,
    entry_points: Sequence[Tuple[float, float]] = (),
    metric_scale: Optional[bool] = None,
    light_lines: bool = False,
    detect_partial: bool = False,
) -> List[Dict]:
    """Return detected staircases in metres, ordered by confidence.

    When the sheet's scale is only a guess, flights are judged by drawn
    proportions rather than absolute metre bounds.  ``metric_scale`` overrides
    that: a scale calibrated from door leaves or printed dimensions is
    approximate but still metric, so absolute bounds apply.

    ``entry_points`` are doorway centres on this sheet; a half-turn stair is
    entered from the floor it serves, so the nearest side is used to orient
    the climb rather than guessing from the raster.

    ``light_lines`` marks a sheet drawn light-on-dark (white lines over a dark
    floor fill).  The opposite polarity is tried as a fallback so a plan that
    was not flagged as inverted still yields its stair if the treads are drawn
    the other way round.

    ``detect_partial`` allows a stairwell that only shows its arriving treads
    to be reported when no complete flight is found.  Those entries carry
    ``partial: True`` and are location evidence only; they must never be
    rendered or walked without a complete flight on another sheet.
    """
    if image is None or image.size == 0:
        return []
    scale = float(scale_pixels_per_meter)
    if scale <= 1:
        return []
    relative = not (scale_verified if metric_scale is None else metric_scale)

    # A real tread is 0.15-0.45 m deep and even a wide half-turn band that will
    # later be split in two never needs a riser above 0.35 m.  Anything beyond
    # that is a hatch, an arrow or a shaft section, not a climbable stair.
    def plausible(flights: Sequence[Dict]) -> List[Dict]:
        kept: List[Dict] = []
        for flight in flights:
            treads = int(flight.get("treads") or 0)
            spacing = float(flight.get("spacing_m") or 0.0)
            if treads < MIN_TREADS or not (0.15 <= spacing <= 0.45):
                continue
            if STAIR_RISE_M / (treads + 1) > 0.35:
                continue
            kept.append(flight)
        return kept

    def partial_plausible(flights: Sequence[Dict]) -> List[Dict]:
        """A fragment has no full rise, so only its drawn rhythm is checked."""
        kept: List[Dict] = []
        for flight in flights:
            treads = int(flight.get("treads") or 0)
            spacing = float(flight.get("spacing_m") or 0.0)
            width = float(flight.get("width_m") or 0.0)
            run = float(flight.get("run_m") or 0.0)
            if treads < MIN_TREADS or not (0.15 <= spacing <= 0.45):
                continue
            if not (MIN_PARTIAL_WIDTH_M <= width <= MAX_BAND_WIDTH_M):
                continue
            if run < MIN_PARTIAL_RUN_M:
                continue
            kept.append(flight)
        return kept

    def read(ink: np.ndarray, partial: bool = False) -> List[Dict]:
        if partial:
            return partial_plausible(
                _find_flights(ink, origin, scale, relative=relative, allow_partial=True)
            )
        found = plausible(_find_flights(ink, origin, scale, relative=relative))
        if not found and not relative:
            # The metric scale came from door widths or wall thickness, so it
            # is approximate. Judging tread length and run in absolute metres
            # can miss a correctly drawn stair by a few centimetres; re-reading
            # the same ink by drawn proportions is scale-independent. The
            # metric plausibility filter still runs on the recovered flights,
            # so a hatch or furniture pattern cannot become a stair.
            found = plausible(_find_flights(ink, origin, scale, relative=True))
        return found

    flights = read(_ink_mask(image, light_lines=light_lines))
    if not flights:
        flights = read(_ink_mask(image, light_lines=not light_lines))
    if detect_partial:
        # A stair may be drawn on its upper sheet as only the arriving treads.
        # Those fragments are location evidence for registration and linking;
        # they are never built or walked without a complete flight below, so
        # they are kept alongside any complete flight elsewhere on the sheet.
        fragments = read(_ink_mask(image, light_lines=light_lines), partial=True)
        if not fragments:
            fragments = read(_ink_mask(image, light_lines=not light_lines), partial=True)
        for fragment in fragments:
            if not fragment.get("partial"):
                continue
            fx, fz, fw, fd = fragment["rect_m"]
            duplicate = False
            for flight in flights:
                sx, sz, sw, sd = flight["rect_m"]
                shared = _overlap(fx, fx + fw, sx, sx + sw) * _overlap(
                    fz, fz + fd, sz, sz + sd
                )
                if shared > 0.45 * min(fw * fd, sw * sd):
                    duplicate = True
                    break
            if not duplicate:
                flights.append(fragment)
    if not flights:
        return []

    # Prefer the densest cluster when two detectors see the same treads.
    flights.sort(key=lambda flight: flight["confidence"], reverse=True)
    kept: List[Dict] = []
    for flight in flights:
        fx, fz, fw, fd = flight["rect_m"]
        duplicate = False
        for other in kept:
            ox, oz, ow, od = other["rect_m"]
            if other["orientation"] != flight["orientation"]:
                continue
            overlap_w = _overlap(fx, fx + fw, ox, ox + ow)
            overlap_d = _overlap(fz, fz + fd, oz, oz + od)
            if overlap_w * overlap_d > 0.45 * min(fw * fd, ow * od):
                duplicate = True
                break
        if not duplicate:
            kept.append(flight)

    stairs: List[Dict] = []
    used = set()
    # A wide band whose tread count only works as two parallel flights is a
    # complete half-turn stair on its own.  Letting it pair with a spurious
    # perpendicular "flight" (the handrail or arrow strokes) would replace it
    # with a wrong L-shaped run, so those flights never take part in a merge.
    doglegs = {
        index: (None if flight.get("partial") else _dog_leg(flight, entry_points))
        for index, flight in enumerate(kept)
    }
    for index, flight in enumerate(kept):
        if index in used:
            continue
        best: Optional[Tuple[float, int, Dict]] = None
        if doglegs.get(index) is None and not flight.get("partial"):
            for other_index, other in enumerate(kept):
                if other_index == index or other_index in used:
                    continue
                if doglegs.get(other_index) is not None or other.get("partial"):
                    continue
                merged = _merge_l_shape(flight, other)
                if merged is None:
                    continue
                score = merged["confidence"] + min(flight["run_m"], other["run_m"]) * 0.01
                if best is None or score > best[0]:
                    best = (score, other_index, merged)
        if best is not None:
            used.add(index)
            used.add(best[1])
            stairs.append(best[2])
        else:
            used.add(index)
            single = doglegs.get(index)
            if single is None:
                single = _single_flight(flight)
                if flight.get("partial"):
                    single.update(
                        {
                            "partial": True,
                            "walkable": False,
                            "render": False,
                            "confidence": round(min(0.6, flight["confidence"]), 3),
                        }
                    )
                else:
                    # A band this wide could be two parallel runs the detector
                    # could not separate; it is kept for diagnostics only.
                    single["ambiguous_width"] = flight["width_m"] > MAX_FLIGHT_WIDTH_M
            stairs.append(single)

    # The same stairwell can be detected twice with slightly different bounds
    # when one pass reads the treads as horizontal and another as vertical.
    # Keep the stronger reading.
    stairs.sort(key=lambda stair: stair["confidence"], reverse=True)
    deduped: List[Dict] = []
    for stair in stairs:
        box = stair.get("bbox_m") or []
        if any(_rect_iou(box, kept_stair.get("bbox_m") or []) >= 0.55 for kept_stair in deduped):
            continue
        deduped.append(stair)
    for stair_id, stair in enumerate(deduped):
        stair["id"] = stair_id
    return deduped
