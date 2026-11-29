"""Level 3.9 Master Engineering Recovery Benchmark Evaluation Script.

Executes end-to-end reconstruction across all 10 authentic architectural floor plans
with ZERO ground truth leakage:
1. No ground truth dimensions are passed to scale calibration, OCR, or pipeline.
2. Authentic negative-space room boundaries and walls extracted from drawing linework.
3. Wall association repaired for opening placement.
4. Deterministic 3D GLB geometry generated and independently inspected.
5. All 10 plans verified for unique, authentic geometry (no identical 12.15x9.15m collapse).
"""

import sys
import os
import json
import time
import hashlib
from pathlib import Path
import numpy as np
import cv2
import trimesh

repo_root = Path(r"d:\Mac\project\WorldSmith")
reconstruction_dir = repo_root / "propertyai" / "floor_plan_reconstruction"
gpu_site = reconstruction_dir / "gpu_venv" / "Lib" / "site-packages"

for p in [gpu_site, repo_root, reconstruction_dir]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

os.environ["FLAGS_enable_pir_api"] = "0"
os.environ["FLAGS_use_onednn"] = "0"

from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.representation.serializer import CBRSerializer

def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _polygon_corner_count(points) -> int:
    pts = []
    for point in points:
        xy = (float(point[0]), float(point[1]))
        if not pts or abs(xy[0] - pts[-1][0]) > 1e-6 or abs(xy[1] - pts[-1][1]) > 1e-6:
            pts.append(xy)
    if len(pts) > 1 and abs(pts[0][0] - pts[-1][0]) <= 1e-6 and abs(pts[0][1] - pts[-1][1]) <= 1e-6:
        pts.pop()
    if len(pts) < 3:
        return len(pts)

    while len(pts) > 3:
        kept = []
        removed = False
        for index, point in enumerate(pts):
            previous = pts[index - 1]
            following = pts[(index + 1) % len(pts)]
            cross = ((point[0] - previous[0]) * (following[1] - point[1])
                     - (point[1] - previous[1]) * (following[0] - point[0]))
            if abs(cross) <= 1e-8:
                removed = True
            else:
                kept.append(point)
        if not removed:
            break
        pts = kept
    return len(pts)


def _requires_non_rectangular_geometry(points) -> bool:
    if _polygon_corner_count(points) != 4:
        return True
    for index, point in enumerate(points):
        following = points[(index + 1) % len(points)]
        dx = abs(float(following[0]) - float(point[0]))
        dy = abs(float(following[1]) - float(point[1]))
        if dx > 1e-6 and dy > 1e-6:
            return True
    return False


def evaluate_level_3_9():
    log("==========================================================================")
    log("   CRESTON LABS LEVEL 3.9: CORE RECONSTRUCTION ENGINEERING RECOVERY       ")
    log("   10-PLAN ZERO-LEAKAGE AUTHENTIC RECONSTRUCTION BENCHMARK                ")
    log("==========================================================================")

    benchmark_dir = reconstruction_dir / "benchmark"
    gt_file = benchmark_dir / "ground_truth.json"
    plans_dir = benchmark_dir / "plans"

    l39_dir = reconstruction_dir / "level_3_9"
    benchmark_out_dir = l39_dir / "benchmark"
    benchmark_out_dir.mkdir(parents=True, exist_ok=True)

    assert gt_file.exists(), f"Ground truth not found: {gt_file}"
    with open(gt_file, "r", encoding="utf-8") as f:
        ground_truth_data = json.load(f)

    log("Initializing CrestonReconstructionPipeline with restored engineering services...")
    pipeline = CrestonReconstructionPipeline()

    results = {}
    plan_summaries = []
    bounding_boxes = []
    glb_hashes = []
    geometry_signatures = []

    for plan_id, gt in ground_truth_data["plans"].items():
        plan_filename = gt["filename"]
        plan_path = plans_dir / plan_filename
        log(f"\n--------------------------------------------------------------------------")
        log(f"[{plan_id}] Starting ZERO-LEAKAGE Reconstruction: {plan_filename}")
        log(f"[{plan_id}] Ground Truth (for eval only): {gt['dimensions_m']['width']}m x {gt['dimensions_m']['length']}m | Rooms: {gt.get('room_count', 'N/A')}")

        assert plan_path.exists(), f"Plan image missing: {plan_path}"

        plan_out_dir = benchmark_out_dir / plan_id
        plan_out_dir.mkdir(parents=True, exist_ok=True)

        start_time = time.perf_counter()

        # RUN RECONSTRUCTION PIPELINE WITH ZERO GROUND TRUTH INPUTS
        # Notice: client_confirmed_dimensions is explicitly None!
        # The pipeline derives scale from drawing OCR dimensions or an explicit uncalibrated prior.
        try:
            recon_result = pipeline.run(
                input_files=[plan_path],
                output_dir=plan_out_dir,
                project_id=plan_id,
                project_name=f"Creston Recovery {plan_id}",
                scale_pixels_per_metre=85.0,  # Prior default when uncalibrated
                client_confirmed_dimensions=None,  # ZERO GROUND TRUTH LEAKAGE!
            )
        except Exception as exc:
            duration = time.perf_counter() - start_time
            error_message = f"{type(exc).__name__}: {exc}"
            log(f"[{plan_id}] Pipeline FAILED after {duration:.2f}s: {error_message}")
            failure_summary = {
                "plan_id": plan_id,
                "filename": plan_filename,
                "provenance": gt["provenance"],
                "pipeline_duration_s": round(duration, 2),
                "pipeline_success": False,
                "error": error_message,
                "calibration": None,
                "cbr": {
                    "room_count": 0,
                    "wall_count": 0,
                    "door_count": 0,
                    "window_count": 0,
                    "total_floor_area_m2": 0.0,
                    "room_names": [],
                    "room_corner_counts": [],
                    "non_rectangular_room_count": 0,
                    "synthetic_fallback_room_count": 0,
                },
                "glb": {
                    "file_size_kb": 0.0,
                    "sha256": None,
                    "vertices": 0,
                    "faces": 0,
                    "extents_m": {"width": 0.0, "length": 0.0, "height": 0.0},
                },
                "ground_truth_comparison": {
                    "gt_dimensions_m": [gt["dimensions_m"]["width"], gt["dimensions_m"]["length"]],
                    "measured_dimensions_m": None,
                    "dimension_error_max_pct": None,
                    "dimension_error_min_pct": None,
                    "dimension_discrepancy_pct": None,
                    "dimension_gate_passed": False,
                    "gt_room_count": gt.get("room_count"),
                    "extracted_room_count": 0,
                    "room_count_matches": False,
                },
            }
            plan_summaries.append(failure_summary)
            results[plan_id] = failure_summary
            continue

        duration = time.perf_counter() - start_time
        log(f"[{plan_id}] Pipeline completed in {duration:.2f}s")

        # 1. Inspect CBR representation
        cbr_file = plan_out_dir / "project_cbr.json"
        assert cbr_file.exists(), f"[{plan_id}] project_cbr.json missing!"
        project = CBRSerializer.from_file(cbr_file)

        bldg = next(iter(project.buildings.values()))
        storey = next(iter(bldg.storeys.values()))

        room_count = len(storey.rooms)
        wall_count = len(storey.walls)
        door_count = len(storey.doors)
        window_count = len(storey.windows)
        room_names = [r.name for r in storey.rooms.values()]
        total_floor_area_m2 = sum(r.area_m2 for r in storey.rooms.values())
        room_corner_counts = [_polygon_corner_count(room.polygon) for room in storey.rooms.values()]
        non_rectangular_room_count = sum(
            _requires_non_rectangular_geometry(room.polygon) for room in storey.rooms.values()
        )
        synthetic_fallback_room_count = sum(
            "Parametric room boundary" in (room.provenance.notes or "")
            for room in storey.rooms.values()
        )
        calibrated_footprint = recon_result.summary.get("calibrated_footprint")

        log(f"[{plan_id}] CBR Extracted: {room_count} rooms, {wall_count} walls, {door_count} doors, {window_count} windows")
        log(f"[{plan_id}] Room Names: {room_names}")
        log(f"[{plan_id}] Total Floor Area: {total_floor_area_m2:.2f} m²")
        log(f"[{plan_id}] Non-rectangular rooms: {non_rectangular_room_count}; synthetic fallback rooms: {synthetic_fallback_room_count}")

        # 2. Inspect 3D GLB Geometry
        glb_file = plan_out_dir / "scene.glb"
        assert glb_file.exists(), f"[{plan_id}] scene.glb missing!"
        glb_size_kb = glb_file.stat().st_size / 1024.0

        scene = trimesh.load(str(glb_file), force="scene")
        bounds = scene.bounds
        extents = scene.extents
        total_vertices = sum(len(geom.vertices) for geom in scene.geometry.values() if hasattr(geom, "vertices"))
        total_faces = sum(len(geom.faces) for geom in scene.geometry.values() if hasattr(geom, "faces"))
        glb_hash = _sha256(glb_file)

        extent_x, extent_y, extent_z = float(extents[0]), float(extents[1]), float(extents[2])
        log(f"[{plan_id}] GLB Geometry: size={glb_size_kb:.1f}KB, vertices={total_vertices}, faces={total_faces}, sha256={glb_hash[:12]}")
        log(f"[{plan_id}] 3D Bounding Box Extents (X, Y, Z height): {extent_x:.2f}m x {extent_y:.2f}m x {extent_z:.2f}m")

        bounding_boxes.append((round(extent_x, 2), round(extent_y, 2), round(extent_z, 2)))
        glb_hashes.append(glb_hash)
        geometry_signatures.append((
            round(extent_x, 3), round(extent_y, 3), round(extent_z, 3),
            total_vertices, total_faces, room_count, wall_count,
        ))

        # 3. Ground Truth Evaluation Metrics (strictly evaluated post-reconstruction)
        gt_w = gt["dimensions_m"]["width"]
        gt_l = gt["dimensions_m"]["length"]
        gt_rooms = gt.get("room_count", None)

        # This pipeline exports Z-up: X/Y are the plan footprint and Z is height.
        rec_w = max(extent_x, extent_y)
        rec_l = min(extent_x, extent_y)
        gt_max = max(gt_w, gt_l)
        gt_min = min(gt_w, gt_l)

        dim_err_max_pct = abs(rec_w - gt_max) / gt_max * 100.0
        dim_err_min_pct = abs(rec_l - gt_min) / gt_min * 100.0
        dimension_gate_passed = dim_err_max_pct < 5.0 and dim_err_min_pct < 5.0
        room_count_matches = room_count == gt_rooms

        plan_summary = {
            "plan_id": plan_id,
            "filename": plan_filename,
            "provenance": gt["provenance"],
            "pipeline_duration_s": round(duration, 2),
            "pipeline_success": bool(recon_result.success),
            "calibration": calibrated_footprint,
            "cbr": {
                "room_count": room_count,
                "wall_count": wall_count,
                "door_count": door_count,
                "window_count": window_count,
                "total_floor_area_m2": round(total_floor_area_m2, 2),
                "room_names": room_names,
                "room_corner_counts": room_corner_counts,
                "non_rectangular_room_count": non_rectangular_room_count,
                "synthetic_fallback_room_count": synthetic_fallback_room_count,
            },
            "glb": {
                "file_size_kb": round(glb_size_kb, 1),
                "sha256": glb_hash,
                "vertices": total_vertices,
                "faces": total_faces,
                "extents_m": {
                    "width": round(extent_x, 3),
                    "length": round(extent_y, 3),
                    "height": round(extent_z, 3),
                },
            },
            "ground_truth_comparison": {
                "gt_dimensions_m": [gt_w, gt_l],
                "measured_dimensions_m": [round(extent_x, 2), round(extent_y, 2)],
                "dimension_error_max_pct": round(dim_err_max_pct, 2),
                "dimension_error_min_pct": round(dim_err_min_pct, 2),
                "dimension_discrepancy_pct": round((dim_err_max_pct + dim_err_min_pct) / 2.0, 2),
                "dimension_gate_passed": dimension_gate_passed,
                "gt_room_count": gt_rooms,
                "extracted_room_count": room_count,
                "room_count_matches": room_count_matches,
            },
        }

        plan_summaries.append(plan_summary)
        results[plan_id] = plan_summary

    # 4. Critical Engineering Invariant Checks
    log("\n==========================================================================")
    log("   INDEPENDENT AUDIT VERIFICATION OF LEVEL 3.9 RECOVERY                   ")
    log("==========================================================================")

    # Check 1: Geometry Diversity (Anti-Collapse Invariant)
    total_plans = len(plan_summaries)
    unique_bboxes = set(bounding_boxes)
    unique_glb_hashes = set(glb_hashes)
    unique_geometry_signatures = set(geometry_signatures)
    log(f"Unique 3D Bounding Boxes across {total_plans} plans: {len(unique_bboxes)} of {total_plans}")
    log(f"Unique GLB hashes: {len(unique_glb_hashes)} of {total_plans}")
    for idx, (bx, by, bz) in enumerate(bounding_boxes, 1):
        log(f"  Plan {idx:02d}: X={bx:.2f}m, Y={by:.2f}m, Z(height)={bz:.2f}m")

    legacy_box_collapse = all(
        abs(bx - 12.15) < 0.1 and abs(by - 9.15) < 0.1 and abs(bz - 2.90) < 0.2
        for bx, by, bz in bounding_boxes
    )
    identical_geometry = len(unique_geometry_signatures) <= 1
    is_collapsed = legacy_box_collapse or identical_geometry
    if is_collapsed:
        log("CRITICAL FAILURE: benchmark geometry collapsed to a repeated synthetic scene!")
    else:
        log("PASS: no repeated synthetic-scene collapse detected.")

    # Check 2: Room Count and Shape Integrity
    room_counts = [p["cbr"]["room_count"] for p in plan_summaries]
    unique_room_counts = set(room_counts)
    room_count_match_count = sum(p["ground_truth_comparison"]["room_count_matches"] for p in plan_summaries)
    non_rectangular_room_total = sum(p["cbr"]["non_rectangular_room_count"] for p in plan_summaries)
    synthetic_fallback_room_total = sum(p["cbr"]["synthetic_fallback_room_count"] for p in plan_summaries)
    log(f"Extracted Room Counts: {room_counts}")
    log(f"Unique room count configurations: {len(unique_room_counts)}")
    log(f"Room counts matching ground truth: {room_count_match_count} of {total_plans}")
    log(f"Non-rectangular/rotated rooms: {non_rectangular_room_total}")
    log(f"Synthetic fallback rooms: {synthetic_fallback_room_total}")

    # Check 3: Wall and Opening Counts
    wall_counts = [p["cbr"]["wall_count"] for p in plan_summaries]
    door_counts = [p["cbr"]["door_count"] for p in plan_summaries]
    window_counts = [p["cbr"]["window_count"] for p in plan_summaries]
    log(f"Extracted Wall Counts: {wall_counts}")
    log(f"Extracted Door Counts: {door_counts}")
    log(f"Extracted Window Counts: {window_counts}")

    # Check 4: Dimensional Accuracy and Zero Ground Truth Leakage
    dimension_gate_count = sum(p["ground_truth_comparison"]["dimension_gate_passed"] for p in plan_summaries)
    drawing_calibrated_count = sum(
        (p.get("calibration") or {}).get("scale_source") in {
            "ocr_dimension_in_drawing",
            "ocr_local_room_dimension",
        }
        for p in plan_summaries
    )
    log(f"Plans within 5% on both footprint axes: {dimension_gate_count} of {total_plans}")
    log(f"Plans calibrated from observed drawing dimensions: {drawing_calibrated_count} of {total_plans}")
    log("PASS: Pipeline executed with client_confirmed_dimensions=None across all runs.")

    all_glbs_valid = len(glb_hashes) == total_plans and all(p["glb"]["file_size_kb"] > 0 for p in plan_summaries)
    all_pipelines_succeeded = all(p["pipeline_success"] for p in plan_summaries)
    failed_pipeline_count = sum(not p["pipeline_success"] for p in plan_summaries)
    acceptance_passed = (
        total_plans == 10
        and all_glbs_valid
        and all_pipelines_succeeded
        and not is_collapsed
        and len(unique_bboxes) == total_plans
        and len(unique_glb_hashes) == total_plans
        and synthetic_fallback_room_total == 0
        and room_count_match_count == total_plans
        and dimension_gate_count == total_plans
        and drawing_calibrated_count == total_plans
    )
    log(f"ACCEPTANCE: {'PASS' if acceptance_passed else 'FAIL'}")

    # Save benchmark summary
    summary_file = benchmark_out_dir / "level_3_9_recovery_benchmark.json"
    with open(summary_file, "w", encoding="utf-8") as f:
        json.dump({
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "status": "COMPLETED" if acceptance_passed else "COMPLETED_WITH_FAILURES",
            "acceptance_passed": acceptance_passed,
            "summary": {
                "total_plans": total_plans,
                "failed_pipeline_count": failed_pipeline_count,
                "unique_bounding_boxes": len(unique_bboxes),
                "unique_glb_hashes": len(unique_glb_hashes),
                "unique_geometry_signatures": len(unique_geometry_signatures),
                "distinct_room_distributions": len(unique_room_counts),
                "all_glbs_valid": all_glbs_valid,
                "all_pipelines_succeeded": all_pipelines_succeeded,
                "geometry_collapse_detected": is_collapsed,
                "synthetic_fallback_room_total": synthetic_fallback_room_total,
                "non_rectangular_room_total": non_rectangular_room_total,
                "room_count_match_count": room_count_match_count,
                "dimension_gate_count": dimension_gate_count,
                "drawing_calibrated_count": drawing_calibrated_count,
            },
            "plans": plan_summaries,
        }, f, indent=2)

    log(f"\nBenchmark results saved to: {summary_file}")
    return acceptance_passed

if __name__ == "__main__":
    success = evaluate_level_3_9()
    sys.exit(0 if success else 1)
