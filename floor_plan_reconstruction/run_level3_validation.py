"""End-to-End Level 3 Reconstruction and Ground Truth Validation on Real Drawing."""

import sys
import os
import json
import time
from pathlib import Path
import cv2
import numpy as np

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.representation import CBRSerializer

def main():
    print("=================================================================")
    print("  CRESTON LABS LEVEL 3: END-TO-END REAL DRAWING RECONSTRUCTION   ")
    print("=================================================================")

    real_drawing_path = Path(r"d:\Mac\project\WorldSmith\.audit\crestion-test-plan-12x9.png")
    output_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\outputs\level3_evaluation")
    output_dir.mkdir(parents=True, exist_ok=True)

    assert real_drawing_path.exists(), f"Drawing not found: {real_drawing_path}"

    # Load image to determine resolution
    img = cv2.imread(str(real_drawing_path))
    h_px, w_px = img.shape[:2]
    print(f"Loaded Real Architectural Plan: {real_drawing_path.name} ({w_px}x{h_px} px)")

    # Ground truth: 12.0m width x 9.0m length
    # Pixel to metre scale: approx 1420 px / 12.0m = 118.33 px/m
    ground_truth_width = 12.0
    ground_truth_length = 9.0
    scale_ppm = w_px / ground_truth_width
    print(f"Ground Truth Footprint: {ground_truth_width:.2f}m x {ground_truth_length:.2f}m (Scale: {scale_ppm:.2f} px/m)")

    pipeline = CrestonReconstructionPipeline()

    start_time = time.perf_counter()

    result = pipeline.run(
        input_files=[real_drawing_path],
        output_dir=output_dir,
        project_id="creston_level3_proj",
        project_name="Creston Villa 12x9",
        scale_pixels_per_metre=scale_ppm,
        client_confirmed_dimensions={"w_total": ground_truth_width},
    )

    total_duration = time.perf_counter() - start_time
    print(f"\nPipeline Execution Complete in {total_duration:.2f}s (Success: {result.success})")

    # Inspect Reconstructed CBR Project
    project = result.project
    storey = project.get_or_create_primary_storey()

    print("\n--- RECONSTRUCTED ARCHITECTURAL SUMMARY ---")
    print(f"Project ID: {project.id} | Name: {project.name}")
    print(f"Rooms Reconstructed: {len(storey.rooms)}")
    for r_id, room in storey.rooms.items():
        print(f"  * [{r_id}] '{room.name}' ({room.room_type}): {room.area_m2:.2f} m², status={room.provenance.status.value}")

    print(f"\nWalls Reconstructed: {len(storey.walls)}")
    wall_lengths = [w.length for w in storey.walls.values()]
    print(f"  * Wall length range: min={min(wall_lengths):.2f}m, max={max(wall_lengths):.2f}m, mean={np.mean(wall_lengths):.2f}m")

    print(f"\nDoors: {len(storey.doors)}, Windows: {len(storey.windows)}, Furniture: {len(storey.furniture)}")
    print(f"PBR Materials Applied: {len(project.materials)}")

    # Ground Truth Quantitative Comparison
    min_x = min(p[0] for r in storey.rooms.values() for p in r.polygon) if storey.rooms else 0
    max_x = max(p[0] for r in storey.rooms.values() for p in r.polygon) if storey.rooms else 0
    min_y = min(p[1] for r in storey.rooms.values() for p in r.polygon) if storey.rooms else 0
    max_y = max(p[1] for r in storey.rooms.values() for p in r.polygon) if storey.rooms else 0

    reconstructed_width = max_x - min_x
    reconstructed_length = max_y - min_y
    width_err_pct = abs(reconstructed_width - ground_truth_width) / ground_truth_width * 100.0
    length_err_pct = abs(reconstructed_length - ground_truth_length) / ground_truth_length * 100.0

    print("\n--- QUANTITATIVE ACCURACY EVALUATION ---")
    print(f"Width:  Reconstructed={reconstructed_width:.2f}m vs Ground Truth={ground_truth_width:.2f}m (Error: {width_err_pct:.2f}%)")
    print(f"Length: Reconstructed={reconstructed_length:.2f}m vs Ground Truth={ground_truth_length:.2f}m (Error: {length_err_pct:.2f}%)")

    # 3D GLB Verification
    glb_path = Path(result.glb_path) if result.glb_path else None
    print("\n--- 3D GEOMETRY GLB VERIFICATION ---")
    if glb_path and glb_path.exists():
        glb_size_kb = glb_path.stat().st_size / 1024.0
        print(f"GLB Output Path: {glb_path}")
        print(f"GLB File Size: {glb_size_kb:.1f} KB")
        print(f"Watertight Validation: {result.validation_report.is_valid}")
    else:
        print("ERROR: GLB file was not generated!")

    # Performance and telemetry report
    print("\n--- SERVICE TELEMETRY & LATENCY ---")
    for metric in result.execution_metrics:
        print(f"  * Service: {metric['service_name']:<30} Duration: {metric['duration_seconds']:.3f}s, Device: {metric['device_used']}, Success: {metric['success']}")

    # Save quantitative report
    eval_report = {
        "status": "SUCCESS" if result.success and width_err_pct < 10.0 and length_err_pct < 10.0 else "DEFECT",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "test_input": str(real_drawing_path),
        "total_duration_seconds": round(total_duration, 3),
        "ground_truth": {
            "width_m": ground_truth_width,
            "length_m": ground_truth_length,
        },
        "reconstructed": {
            "width_m": round(reconstructed_width, 2),
            "length_m": round(reconstructed_length, 2),
            "width_error_percent": round(width_err_pct, 2),
            "length_error_percent": round(length_err_pct, 2),
            "rooms_count": len(storey.rooms),
            "walls_count": len(storey.walls),
            "doors_count": len(storey.doors),
            "windows_count": len(storey.windows),
            "furniture_count": len(storey.furniture),
        },
        "glb_asset": {
            "path": str(glb_path) if glb_path else None,
            "size_kb": round(glb_size_kb, 1) if glb_path and glb_path.exists() else 0.0,
            "is_valid": result.validation_report.is_valid,
        },
        "telemetry": result.execution_metrics,
        "validation_summary": result.validation_report.summary,
    }

    eval_json_path = output_dir / "quantitative_evaluation_report.json"
    with open(eval_json_path, "w", encoding="utf-8") as f:
        json.dump(eval_report, f, indent=2)
    print(f"\nSaved Quantitative Evaluation Report: {eval_json_path}")

    return eval_report

if __name__ == "__main__":
    main()
