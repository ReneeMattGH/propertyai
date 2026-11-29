"""Score completed reconstructions against independent generator-supported geometry."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

EVALUATION_DIR = Path(__file__).resolve().parent
REGRESSION_DIR = EVALUATION_DIR.parent / "regression"
RECONSTRUCTION_DIR = EVALUATION_DIR.parents[2]
WORKSPACE_DIR = RECONSTRUCTION_DIR.parents[1]
sys.path.insert(0, str(RECONSTRUCTION_DIR))
sys.path.insert(0, str(WORKSPACE_DIR))

from multi_model.representation import Project

RESULTS_FILE = REGRESSION_DIR / "regression_results.json"
GROUND_TRUTH_FILE = RECONSTRUCTION_DIR / "level_3_10" / "benchmark" / "independent_geometry_ground_truth.json"
SOURCE_OF_TRUTH_FILE = RECONSTRUCTION_DIR / "level_3_10" / "benchmark" / "benchmark_source_of_truth.json"
REPORT_FILE = EVALUATION_DIR / "independent_geometry_evaluation.json"
PRODUCTION_FILES = (
    "multi_model/fusion/information_fusion.py",
    "multi_model/pipeline.py",
    "multi_model/representation/models.py",
    "multi_model/services/geometry_reconstruction.py",
    "multi_model/services/ocr_extraction.py",
    "multi_model/services/scale_calibration.py",
)
ROOM_IOU_MIN = 0.80
ROOM_DIMENSION_ERROR_MAX = 0.10
FOOTPRINT_DIMENSION_ERROR_MAX = 0.05
WALL_COVERAGE_MIN = 0.80
OPENING_RECALL_MIN = 0.80
OPENING_PRECISION_MIN = 0.80


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def normalized_label(value: str) -> str:
    compact = re.sub(r"[^a-z0-9]+", "", value.casefold())
    return {"bath": "bathroom", "wc": "toilet"}.get(compact, compact)


def label_similarity(expected: str, actual_labels: list[str]) -> float:
    expected_label = normalized_label(expected)
    best = 0.0
    for actual in actual_labels:
        actual_label = normalized_label(actual)
        if expected_label == actual_label:
            best = 1.0
        elif min(len(expected_label), len(actual_label)) >= 4 and (
            expected_label in actual_label or actual_label in expected_label
        ):
            best = max(best, 0.85)
    return best


def source_polygon(points_m: list[list[float]], crop_px: list[int], ppm: float) -> Polygon:
    crop_x, crop_y = crop_px[:2]
    return Polygon([
        (crop_x + float(point[0]) * ppm, crop_y + float(point[1]) * ppm)
        for point in points_m
    ])


def sample_line(line: LineString, count: int = 41) -> list[Point]:
    if line.length <= 0:
        return [line.interpolate(0)]
    return [line.interpolate(line.length * index / (count - 1)) for index in range(count)]


def boundary_metrics(expected: Polygon, actual: Polygon) -> dict[str, float]:
    expected_boundary = expected.boundary
    actual_boundary = actual.boundary
    expected_samples = sample_line(expected_boundary)
    actual_samples = sample_line(actual_boundary)
    expected_to_actual = [point.distance(actual_boundary) for point in expected_samples]
    actual_to_expected = [point.distance(expected_boundary) for point in actual_samples]
    intersection = expected.intersection(actual).area
    union = expected.union(actual).area
    return {
        "iou": intersection / union if union else 0.0,
        "intersection_over_expected": intersection / expected.area if expected.area else 0.0,
        "symmetric_difference_over_expected": (
            expected.symmetric_difference(actual).area / expected.area if expected.area else 1.0
        ),
        "centroid_error_px": expected.centroid.distance(actual.centroid),
        "boundary_hausdorff_px": expected_boundary.hausdorff_distance(actual_boundary),
        "mean_expected_to_actual_boundary_px": float(np.mean(expected_to_actual)),
        "mean_actual_to_expected_boundary_px": float(np.mean(actual_to_expected)),
    }


def dimension_metrics(expected: dict[str, float] | None, actual: dict[str, Any] | None) -> dict[str, Any]:
    if not expected:
        return {"eligible": False, "reason": "Independent room dimensions are not annotated."}
    if not actual or not actual.get("width_m") or not actual.get("length_m"):
        return {"eligible": True, "passed": False, "reason": "Reconstruction has no positive room dimensions."}
    expected_values = sorted([float(expected["width"]), float(expected["length"])])
    actual_values = sorted([float(actual["width_m"]), float(actual["length_m"])])
    errors = [
        abs(actual_values[index] - expected_values[index]) / expected_values[index]
        for index in range(2)
    ]
    return {
        "eligible": True,
        "passed": max(errors) <= ROOM_DIMENSION_ERROR_MAX,
        "expected_m": expected_values,
        "actual_m": actual_values,
        "width_or_length_error_percent": [round(value * 100.0, 4) for value in errors],
        "maximum_error_percent": round(max(errors) * 100.0, 4),
        "basis": actual.get("basis"),
    }


def match_rooms(expected_rooms: list[dict[str, Any]], actual_rooms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates = []
    for expected_index, expected_room in enumerate(expected_rooms):
        expected_polygon = expected_room["geometry"]
        for actual_index, actual_room in enumerate(actual_rooms):
            similarity = label_similarity(expected_room["label"], actual_room["space_labels"])
            if similarity <= 0:
                continue
            actual_polygon = actual_room["geometry"]
            intersection = expected_polygon.intersection(actual_polygon).area
            union = expected_polygon.union(actual_polygon).area
            iou = intersection / union if union else 0.0
            candidates.append((0.7 * similarity + 0.3 * iou, expected_index, actual_index))
    candidates.sort(reverse=True)
    used_expected = set()
    used_actual = set()
    matches = []
    for score, expected_index, actual_index in candidates:
        if expected_index in used_expected or actual_index in used_actual:
            continue
        used_expected.add(expected_index)
        used_actual.add(actual_index)
        matches.append({
            "expected_index": expected_index,
            "actual_index": actual_index,
            "match_score": round(score, 6),
        })
    return matches


def line_coverage(reference_lines: list[LineString], candidate_lines: list[LineString], tolerance_px: float) -> dict[str, Any]:
    if not candidate_lines:
        return {
            "reference_line_count": len(reference_lines),
            "matched_line_count": 0,
            "mean_coverage_within_tolerance": 0.0,
            "mean_distance_px": None,
            "p95_distance_px": None,
            "maximum_distance_px": None,
            "per_reference_line": [],
        }
    candidate_union = unary_union(candidate_lines)
    per_line = []
    for reference in reference_lines:
        distances = [point.distance(candidate_union) for point in sample_line(reference)]
        coverage = sum(distance <= tolerance_px for distance in distances) / len(distances)
        per_line.append({
            "coverage_within_tolerance": coverage,
            "mean_distance_px": float(np.mean(distances)),
            "p95_distance_px": float(np.percentile(distances, 95)),
            "maximum_distance_px": float(np.max(distances)),
            "matched": coverage >= WALL_COVERAGE_MIN,
        })
    mean_distances = [item["mean_distance_px"] for item in per_line]
    return {
        "reference_line_count": len(reference_lines),
        "candidate_line_count": len(candidate_lines),
        "matched_line_count": sum(item["matched"] for item in per_line),
        "mean_coverage_within_tolerance": float(np.mean([item["coverage_within_tolerance"] for item in per_line])),
        "mean_distance_px": float(np.mean(mean_distances)),
        "p95_distance_px": float(np.percentile(mean_distances, 95)),
        "maximum_distance_px": float(np.max(mean_distances)),
        "per_reference_line": per_line,
    }


def opening_segment(opening: Any, walls: list[LineString], crop_px: list[int], ppm: float) -> tuple[LineString, dict[str, Any]]:
    crop_x, crop_y = crop_px[:2]
    center = Point(
        crop_x + float(opening.position.x) * ppm,
        crop_y + float(opening.position.y) * ppm,
    )
    width_px = float(opening.width) * ppm
    if not walls:
        return LineString([center, center]), {"wall_id": opening.wall_id, "orientation_verified": False}
    nearest_wall = min(walls, key=center.distance)
    projected = nearest_wall.interpolate(nearest_wall.project(center))
    coordinates = list(nearest_wall.coords)
    vector = np.array(coordinates[-1], dtype=float) - np.array(coordinates[0], dtype=float)
    norm = float(np.linalg.norm(vector))
    direction = vector / norm if norm else np.array([1.0, 0.0])
    half_width = width_px / 2.0
    start = projected.coords[0] - direction * half_width
    end = projected.coords[0] + direction * half_width
    return LineString([start, end]), {
        "wall_id": opening.wall_id,
        "orientation_verified": True,
        "center_to_nearest_wall_px": center.distance(nearest_wall),
    }


def match_openings(
    expected_openings: list[dict[str, Any]],
    actual_openings: list[dict[str, Any]],
    tolerance_px: float,
) -> dict[str, Any]:
    candidates = []
    for expected_index, expected in enumerate(expected_openings):
        for actual_index, actual in enumerate(actual_openings):
            if expected["kind"] != actual["kind"]:
                continue
            distance = expected["geometry"].centroid.distance(actual["geometry"].centroid)
            if distance <= tolerance_px:
                candidates.append((distance, expected_index, actual_index))
    candidates.sort()
    used_expected = set()
    used_actual = set()
    matches = []
    for distance, expected_index, actual_index in candidates:
        if expected_index in used_expected or actual_index in used_actual:
            continue
        used_expected.add(expected_index)
        used_actual.add(actual_index)
        expected_geometry = expected_openings[expected_index]["geometry"]
        actual_geometry = actual_openings[actual_index]["geometry"]
        matches.append({
            "expected_index": expected_index,
            "actual_index": actual_index,
            "kind": expected_openings[expected_index]["kind"],
            "midpoint_error_px": distance,
            "segment_hausdorff_px": expected_geometry.hausdorff_distance(actual_geometry),
            "expected_width_m": expected_openings[expected_index].get("width_m"),
            "actual_width_m": actual_openings[actual_index].get("width_m"),
        })
    expected_count = len(expected_openings)
    actual_count = len(actual_openings)
    matched_count = len(matches)
    return {
        "expected_count": expected_count,
        "actual_count": actual_count,
        "matched_count": matched_count,
        "recall": matched_count / expected_count if expected_count else 1.0,
        "precision": matched_count / actual_count if actual_count else 1.0,
        "mean_midpoint_error_px": float(np.mean([item["midpoint_error_px"] for item in matches])) if matches else None,
        "mean_segment_hausdorff_px": float(np.mean([item["segment_hausdorff_px"] for item in matches])) if matches else None,
        "matches": matches,
    }


def validate_ground_truth(case: dict[str, Any], regression: dict[str, Any], workspace_dir: Path) -> None:
    if case["source_sha256"] != regression["source_sha256"]:
        raise ValueError(f"Source hash mismatch for {case['plan_id']}")
    room_polygons = [Polygon(room["polygon_px"]) for room in case["rooms"]]
    if any(not polygon.is_valid or polygon.area <= 0 for polygon in room_polygons):
        raise ValueError(f"Invalid room polygon for {case['plan_id']}")
    for left_index, left in enumerate(room_polygons):
        for right in room_polygons[left_index + 1:]:
            if left.intersection(right).area > 1e-6:
                raise ValueError(f"Overlapping independent room interiors for {case['plan_id']}")
    walls = [LineString([wall["start_px"], wall["end_px"]]) for wall in case["walls"]]
    wall_union = unary_union(walls)
    for opening in case["openings"]:
        segment = LineString([opening["start_px"], opening["end_px"]])
        if segment.centroid.distance(wall_union) > 2.0:
            raise ValueError(f"Opening is not aligned to an annotated wall for {case['plan_id']}")
    source_path = workspace_dir / regression["source_file"]
    if sha256(source_path) != case["source_sha256"]:
        raise ValueError(f"Current source image hash mismatch for {case['plan_id']}")


def font(size: int):
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def draw_geometry(
    panel: Image.Image,
    polygons: list[Polygon],
    labels: list[str],
    color: tuple[int, int, int],
    openings: list[LineString] | None = None,
    walls: list[LineString] | None = None,
) -> None:
    draw = ImageDraw.Draw(panel)
    label_font = font(18)
    if walls:
        for wall in walls:
            draw.line(list(wall.coords), fill=(250, 190, 40), width=2)
    for polygon, label in zip(polygons, labels):
        coordinates = [(round(point[0]), round(point[1])) for point in polygon.exterior.coords]
        draw.line(coordinates, fill=color, width=4)
        centroid = polygon.centroid
        draw.text((round(centroid.x), round(centroid.y)), label, fill=color, font=label_font, stroke_width=2, stroke_fill=(0, 0, 0))
    for opening in openings or []:
        draw.line(list(opening.coords), fill=(255, 140, 0), width=5)


def save_comparison(
    case_id: str,
    source_path: Path,
    expected_polygons: list[Polygon],
    actual_polygons: list[Polygon],
    expected_labels: list[str],
    actual_labels: list[str],
    expected_openings: list[LineString],
    actual_openings: list[LineString],
    expected_walls: list[LineString],
    actual_walls: list[LineString],
) -> str:
    source = Image.open(source_path).convert("RGB")
    width, height = source.size
    title_height = 42
    canvas = Image.new("RGB", (width * 3, height + title_height), (24, 24, 24))
    titles = ImageDraw.Draw(canvas)
    title_font = font(22)
    for index, title in enumerate(("Independent ground truth", "Reconstruction", "Overlay")):
        titles.text((index * width + 18, 10), f"{case_id}: {title}", fill=(255, 255, 255), font=title_font)
    ground_truth = source.copy()
    reconstruction = source.copy()
    overlay = source.copy()
    draw_geometry(ground_truth, expected_polygons, expected_labels, (70, 240, 130), expected_openings, expected_walls)
    draw_geometry(reconstruction, actual_polygons, actual_labels, (80, 190, 255), actual_openings, actual_walls)
    draw_geometry(overlay, expected_polygons, expected_labels, (70, 240, 130), expected_openings, expected_walls)
    draw_geometry(overlay, actual_polygons, actual_labels, (255, 90, 180), actual_openings)
    for index, panel in enumerate((ground_truth, reconstruction, overlay)):
        canvas.paste(panel, (index * width, title_height))
    output_path = EVALUATION_DIR / f"{case_id}_room_boundary_comparison.png"
    canvas.save(output_path)
    return str(output_path.relative_to(WORKSPACE_DIR))


def evaluate_case(
    case_id: str,
    ground_truth: dict[str, Any],
    regression: dict[str, Any],
    project: Project,
    workspace_dir: Path,
) -> dict[str, Any]:
    plan_id = ground_truth["plan_id"]
    if not regression.get("pipeline_returned"):
        return {"case_id": case_id, "status": "error", "error": regression.get("error")}
    if len(regression["storeys"]) != 1:
        return {"case_id": case_id, "status": "error", "error": "Independent case is not single-storey."}
    storey_record = regression["storeys"][0]
    calibration = next(
        item for item in regression["calibrated_footprints"]
        if item["storey_id"] == storey_record["id"]
    )
    crop_px = calibration["crop_px"]
    ppm = float(calibration["calibrated_ppm"])
    storey = next(
        storey
        for building in project.buildings.values()
        for storey in building.storeys.values()
        if storey.id == storey_record["id"]
    )
    expected_rooms = [
        {**room, "geometry": Polygon(room["polygon_px"])}
        for room in ground_truth["rooms"]
    ]
    expected_polygons = [room["geometry"] for room in expected_rooms]
    expected_union = unary_union(expected_polygons)
    diagonal_px = math.hypot(expected_union.bounds[2] - expected_union.bounds[0], expected_union.bounds[3] - expected_union.bounds[1])
    room_tolerance_px = 0.03 * diagonal_px
    centroid_tolerance_px = 0.02 * diagonal_px
    actual_rooms = []
    for room in storey_record["rooms"]:
        actual_rooms.append({
            **room,
            "geometry": source_polygon(room["polygon_m"], crop_px, ppm),
        })
    matches = match_rooms(expected_rooms, actual_rooms)
    matched_expected = {match["expected_index"] for match in matches}
    matched_actual = {match["actual_index"] for match in matches}
    room_results = []
    for match in matches:
        expected_room = expected_rooms[match["expected_index"]]
        actual_room = actual_rooms[match["actual_index"]]
        metrics = boundary_metrics(expected_room["geometry"], actual_room["geometry"])
        metrics["centroid_error_m"] = metrics["centroid_error_px"] / ppm
        dimensions = dimension_metrics(expected_room.get("dimensions_m"), actual_room.get("dimension_estimate_m"))
        metrics.update({
            "expected_label": expected_room["label"],
            "actual_name": actual_room["name"],
            "actual_space_labels": actual_room["space_labels"],
            "dimensions": dimensions,
            "passed": bool(
                metrics["iou"] >= ROOM_IOU_MIN
                and metrics["boundary_hausdorff_px"] <= room_tolerance_px
                and metrics["centroid_error_px"] <= centroid_tolerance_px
                and dimensions.get("passed", True)
            ),
        })
        room_results.append(metrics)
    actual_union = unary_union([room["geometry"] for room in actual_rooms]) if actual_rooms else Polygon()
    expected_bounds = expected_union.bounds
    expected_bbox = Polygon([
        (expected_bounds[0], expected_bounds[1]),
        (expected_bounds[2], expected_bounds[1]),
        (expected_bounds[2], expected_bounds[3]),
        (expected_bounds[0], expected_bounds[3]),
    ])
    rectangular_footprint = expected_union.area >= expected_bbox.area * 0.99
    expected_footprint = expected_bbox if rectangular_footprint else expected_union
    actual_footprint = actual_union.convex_hull if rectangular_footprint else actual_union
    footprint_metrics = boundary_metrics(expected_footprint, actual_footprint)
    reconstructed_dimensions = calibration["reconstructed_dimensions_m"]
    expected_dimensions = ground_truth["footprint_m"]
    footprint_dimension_errors = [
        abs(float(reconstructed_dimensions["width"]) - expected_dimensions["width"]) / expected_dimensions["width"],
        abs(float(reconstructed_dimensions["length"]) - expected_dimensions["length"]) / expected_dimensions["length"],
    ]
    footprint_metrics.update({
        "comparison_geometry": "rectangular_footprint" if rectangular_footprint else "room_union",
        "expected_width_m": expected_dimensions["width"],
        "expected_length_m": expected_dimensions["length"],
        "actual_width_m": reconstructed_dimensions["width"],
        "actual_length_m": reconstructed_dimensions["length"],
        "dimension_error_percent": [round(value * 100.0, 4) for value in footprint_dimension_errors],
        "actual_room_union_area_m2": actual_union.area / (ppm * ppm),
        "expected_area_m2": expected_dimensions["area_m2"],
        "passed": bool(
            max(footprint_dimension_errors) <= FOOTPRINT_DIMENSION_ERROR_MAX
            and footprint_metrics["iou"] >= ROOM_IOU_MIN
        ),
    })
    expected_walls = [LineString([wall["start_px"], wall["end_px"]]) for wall in ground_truth["walls"]]
    actual_walls = []
    for wall in storey.walls.values():
        actual_walls.append(LineString([
            (crop_px[0] + wall.start.x * ppm, crop_px[1] + wall.start.y * ppm),
            (crop_px[0] + wall.end.x * ppm, crop_px[1] + wall.end.y * ppm),
        ]))
    wall_tolerance_px = 0.015 * diagonal_px
    wall_metrics = line_coverage(expected_walls, actual_walls, wall_tolerance_px)
    wall_metrics["tolerance_px"] = wall_tolerance_px
    wall_metrics["passed"] = wall_metrics["mean_coverage_within_tolerance"] >= WALL_COVERAGE_MIN
    expected_openings = [
        {
            "kind": opening["kind"],
            "width_m": opening.get("width_m"),
            "geometry": LineString([opening["start_px"], opening["end_px"]]),
        }
        for opening in ground_truth["openings"]
    ]
    actual_openings = []
    for kind, collection in (("door", storey.doors), ("window", storey.windows)):
        for opening in collection.values():
            geometry, evidence = opening_segment(opening, actual_walls, crop_px, ppm)
            actual_openings.append({
                "kind": kind,
                "width_m": opening.width,
                "geometry": geometry,
                "evidence": evidence,
            })
    opening_tolerance_px = 0.02 * diagonal_px
    opening_metrics = match_openings(expected_openings, actual_openings, opening_tolerance_px)
    opening_metrics["tolerance_px"] = opening_tolerance_px
    opening_metrics["passed"] = bool(
        opening_metrics["recall"] >= OPENING_RECALL_MIN
        and opening_metrics["precision"] >= OPENING_PRECISION_MIN
        and (
            opening_metrics["mean_midpoint_error_px"] is None
            or opening_metrics["mean_midpoint_error_px"] <= opening_tolerance_px
        )
    )
    glb = regression["glb"]
    glb_width_error = abs(glb["extents_m"][0] - expected_dimensions["width"]) / expected_dimensions["width"]
    glb_length_error = abs(glb["extents_m"][1] - expected_dimensions["length"]) / expected_dimensions["length"]
    mesh_metrics = {
        **glb,
        "width_error_percent": round(glb_width_error * 100.0, 4),
        "length_error_percent": round(glb_length_error * 100.0, 4),
        "passed": bool(
            glb["all_watertight"]
            and glb["all_finite"]
            and glb["geometry_nodes_unique"]
            and regression["architectural_opening_gate_passed"]
            and max(glb_width_error, glb_length_error) <= FOOTPRINT_DIMENSION_ERROR_MAX
        ),
    }
    comparison_path = save_comparison(
        case_id,
        workspace_dir / regression["source_file"],
        expected_polygons,
        [room["geometry"] for room in actual_rooms],
        [room["label"] for room in ground_truth["rooms"]],
        [room["name"] for room in actual_rooms],
        [opening["geometry"] for opening in expected_openings],
        [opening["geometry"] for opening in actual_openings],
        expected_walls,
        actual_walls,
    )
    gates = {
        "room_count": len(actual_rooms) == len(expected_polygons),
        "room_labels": len(matches) == len(expected_polygons),
        "room_polygons": bool(room_results) and all(room["passed"] for room in room_results),
        "footprint": footprint_metrics["passed"],
        "wall_centerlines": wall_metrics["passed"],
        "openings": opening_metrics["passed"],
        "glb_dimensions_and_topology": mesh_metrics["passed"],
    }
    return {
        "case_id": case_id,
        "plan_id": plan_id,
        "status": "evaluated",
        "ground_truth_confidence": ground_truth["confidence"],
        "coordinate_mapping": {
            "method": "crop_origin_plus_reconstructed_metres_times_calibrated_ppm",
            "crop_px": crop_px,
            "calibrated_ppm": ppm,
            "ground_truth_coordinate_system": ground_truth["coordinate_system"],
        },
        "gates": gates,
        "passed": all(gates.values()),
        "unmatched_expected_room_indices": sorted(set(range(len(expected_polygons))) - matched_expected),
        "unmatched_actual_room_indices": sorted(set(range(len(actual_rooms))) - matched_actual),
        "rooms": room_results,
        "footprint": footprint_metrics,
        "walls": wall_metrics,
        "openings": opening_metrics,
        "glb": mesh_metrics,
        "comparison_image": comparison_path,
    }


def main() -> int:
    if not RESULTS_FILE.exists():
        raise FileNotFoundError("Run the zero-leakage regression before independent evaluation.")
    results = load_json(RESULTS_FILE)
    ground_truth = load_json(GROUND_TRUTH_FILE)
    source_of_truth = load_json(SOURCE_OF_TRUTH_FILE)
    current_production_hashes = {
        relative: sha256(RECONSTRUCTION_DIR / relative) for relative in PRODUCTION_FILES
    }
    production_matches = current_production_hashes == results["production_sha256"]
    report: dict[str, Any] = {
        "purpose": "post_reconstruction_independent_geometry_evaluation",
        "evaluation_dimensions_read_after_reconstruction": True,
        "runtime_leakage_control": {
            "evaluation_only": True,
            "may_be_passed_to_reconstruction": False,
            "client_confirmed_dimensions": results.get("client_confirmed_dimensions"),
        },
        "inputs": {
            "regression_results": {"path": str(RESULTS_FILE.relative_to(WORKSPACE_DIR)), "sha256": sha256(RESULTS_FILE)},
            "independent_ground_truth": {"path": str(GROUND_TRUTH_FILE.relative_to(WORKSPACE_DIR)), "sha256": sha256(GROUND_TRUTH_FILE)},
            "benchmark_source_of_truth": {"path": str(SOURCE_OF_TRUTH_FILE.relative_to(WORKSPACE_DIR)), "sha256": sha256(SOURCE_OF_TRUTH_FILE)},
        },
        "production_code_matches_regression": production_matches,
        "thresholds": {
            "room_iou_min": ROOM_IOU_MIN,
            "room_boundary_hausdorff_max_fraction_of_footprint_diagonal": 0.03,
            "room_centroid_error_max_fraction_of_footprint_diagonal": 0.02,
            "room_dimension_error_max": ROOM_DIMENSION_ERROR_MAX,
            "footprint_dimension_error_max": FOOTPRINT_DIMENSION_ERROR_MAX,
            "wall_coverage_min_within_0_015_footprint_diagonal": WALL_COVERAGE_MIN,
            "opening_recall_min": OPENING_RECALL_MIN,
            "opening_precision_min": OPENING_PRECISION_MIN,
            "opening_match_tolerance_fraction_of_footprint_diagonal": 0.02,
        },
        "cases": {},
        "excluded_cases": [],
    }
    for case in source_of_truth["evaluation_cases"]:
        if case["case_id"] not in ground_truth["cases"]:
            report["excluded_cases"].append({
                "case_id": case["case_id"],
                "reason": "No independent generator-supported polygon, wall, and opening annotation; quantitative geometry scoring is ineligible.",
            })
    for case_id, case in ground_truth["cases"].items():
        regression = results["plans"][case["plan_id"]]
        validate_ground_truth(case, regression, WORKSPACE_DIR)
        project_path = REGRESSION_DIR / case["plan_id"] / "project_cbr.json"
        project = Project.from_dict(load_json(project_path))
        report["cases"][case_id] = evaluate_case(case_id, case, regression, project, WORKSPACE_DIR)
    evaluated = [case for case in report["cases"].values() if case["status"] == "evaluated"]
    report["summary"] = {
        "supported_case_count": len(evaluated),
        "passed_case_count": sum(case["passed"] for case in evaluated),
        "excluded_case_count": len(report["excluded_cases"]),
        "room_count_gate_passed": sum(case["gates"]["room_count"] for case in evaluated),
        "room_polygon_gate_passed": sum(case["gates"]["room_polygons"] for case in evaluated),
        "footprint_gate_passed": sum(case["gates"]["footprint"] for case in evaluated),
        "wall_centerline_gate_passed": sum(case["gates"]["wall_centerlines"] for case in evaluated),
        "opening_gate_passed": sum(case["gates"]["openings"] for case in evaluated),
        "glb_gate_passed": sum(case["gates"]["glb_dimensions_and_topology"] for case in evaluated),
        "supported_case_acceptance_passed": bool(production_matches and evaluated and all(case["passed"] for case in evaluated)),
        "overall_level_3_10_acceptance": "not_determined_external_and_unseen_evaluation_pending",
    }
    REPORT_FILE.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    return 0 if report["summary"]["supported_case_acceptance_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
