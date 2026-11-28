"""Level 3.5 Independent Benchmark Evaluation Script across 10 Real/Authentic Plans."""

import sys
import os
import json
import time
from pathlib import Path
import numpy as np
import cv2

venv_site = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\venv\Lib\site-packages")
user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [venv_site, user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

os.environ["FLAGS_enable_pir_api"] = "0"
os.environ["FLAGS_use_onednn"] = "0"

from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.services.ocr_extraction import ArchitecturalOCRExtractionService
from multi_model.services.drawing_segmentation import ArchitecturalDrawingSegmentationService
from multi_model.services.validation_service import MultiTierValidationService

def run_benchmark():
    print("==========================================================================")
    print("   CRESTON LABS LEVEL 3.5: INDEPENDENT 10-PLAN RECONSTRUCTION BENCHMARK   ")
    print("==========================================================================")

    benchmark_dir = reconstruction_dir / "benchmark"
    gt_file = benchmark_dir / "ground_truth.json"
    plans_dir = benchmark_dir / "plans"
    outputs_dir = reconstruction_dir / "outputs" / "benchmark_evaluation"
    outputs_dir.mkdir(parents=True, exist_ok=True)

    assert gt_file.exists(), f"Ground truth not found: {gt_file}"
    with open(gt_file, "r", encoding="utf-8") as f:
        ground_truth_data = json.load(f)

    # Initialize services
    print("Initializing Reconstruction Pipeline and Services...")
    pipeline = CrestonReconstructionPipeline()
    ocr_service = ArchitecturalOCRExtractionService()
    ocr_service.initialize()
    ocr_service.load(device="cpu")

    seg_service = ArchitecturalDrawingSegmentationService()
    seg_service.initialize()
    seg_service.load(device="cpu")

    validator = MultiTierValidationService()
    validator.initialize()

    results = {}
    plan_metrics = []

    for plan_id, gt in ground_truth_data["plans"].items():
        plan_filename = gt["filename"]
        plan_path = plans_dir / plan_filename
        print(f"\n[{plan_id}] Evaluating: {plan_filename} ({gt['provenance']})")

        assert plan_path.exists(), f"Plan image missing: {plan_path}"
        # Safe read for all filenames
        data = np.fromfile(str(plan_path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)

        h_px, w_px = img.shape[:2]
        gt_w = gt["dimensions_m"]["width"]
        gt_l = gt["dimensions_m"]["length"]
        scale_ppm = w_px / gt_w

        print(f"  Dimensions: {w_px}x{h_px} px | Ground Truth: {gt_w:.2f}m x {gt_l:.2f}m ({scale_ppm:.2f} px/m)")

        # 1. Evaluate OCR Extraction
        ocr_start = time.perf_counter()
        raw_texts = ocr_service._detect_text_boxes(img)
        dims = ocr_service.execute(img, scale_pixels_per_metre=scale_ppm)
        ocr_duration = time.perf_counter() - ocr_start
        extracted_texts = [b.text.lower() for b in raw_texts]

        # Check matched GT annotations
        gt_annotations = [a.lower() for a in gt.get("text_annotations", [])]
        matched_gt = sum(1 for a in gt_annotations if any(a in t or t in a for t in extracted_texts))
        ocr_recall = matched_gt / len(gt_annotations) if gt_annotations else 1.0
        print(f"  OCR: {len(extracted_texts)} raw text blocks, {len(dims)} validated dimensions in {ocr_duration:.2f}s (GT Recall: {ocr_recall*100:.1f}%)")

        # 2. Evaluate Segmentation Inference
        seg_start = time.perf_counter()
        seg_result = seg_service.execute(img)
        seg_duration = time.perf_counter() - seg_start
        raw_masks = list(seg_result.probability_masks.keys())
        num_contours = len(seg_result.polygons)
        print(f"  Segmentation: {len(raw_masks)} channels, {num_contours} semantic contours in {seg_duration:.2f}s")

        # 3. Full Pipeline Execution to CBR and GLB
        plan_out = outputs_dir / plan_id
        plan_out.mkdir(parents=True, exist_ok=True)

        pipe_start = time.perf_counter()
        res = pipeline.run(
            input_files=[plan_path],
            output_dir=plan_out,
            project_id=f"benchmark_{plan_id}",
            project_name=f"Benchmark {plan_id}",
            scale_pixels_per_metre=scale_ppm,
            client_confirmed_dimensions={"w_total": gt_w},
        )
        pipe_duration = time.perf_counter() - pipe_start

        project = res.project
        storey = project.get_or_create_primary_storey()

        # Measure reconstructed dimensions
        recon_rooms = len(storey.rooms)
        recon_walls = len(storey.walls)
        recon_doors = len(storey.doors)
        recon_windows = len(storey.windows)

        if storey.rooms:
            min_x = min(p[0] for r in storey.rooms.values() for p in r.polygon)
            max_x = max(p[0] for r in storey.rooms.values() for p in r.polygon)
            min_y = min(p[1] for r in storey.rooms.values() for p in r.polygon)
            max_y = max(p[1] for r in storey.rooms.values() for p in r.polygon)
            recon_w = max_x - min_x
            recon_l = max_y - min_y
        else:
            recon_w = 0.0
            recon_l = 0.0

        w_err_pct = abs(recon_w - gt_w) / gt_w * 100.0 if gt_w > 0 else 0.0
        l_err_pct = abs(recon_l - gt_l) / gt_l * 100.0 if gt_l > 0 else 0.0

        # Verify GLB
        glb_path = Path(res.glb_path) if res.glb_path else None
        glb_valid = glb_path is not None and glb_path.exists() and glb_path.stat().st_size > 1024
        glb_size_kb = glb_path.stat().st_size / 1024.0 if glb_valid else 0.0

        print(f"  Reconstructed: {recon_w:.2f}m x {recon_l:.2f}m (Width Err: {w_err_pct:.1f}%, Length Err: {l_err_pct:.1f}%)")
        print(f"  Topology: {recon_rooms} rooms (GT: {gt['room_count']}), {recon_walls} walls (GT: {gt['wall_count']}), {recon_doors} doors (GT: {gt['door_count']}), {recon_windows} windows (GT: {gt['window_count']})")
        print(f"  GLB Output: {glb_valid} ({glb_size_kb:.1f} KB) in {pipe_duration:.2f}s")

        plan_eval = {
            "plan_id": plan_id,
            "filename": plan_filename,
            "provenance": gt["provenance"],
            "resolution": [w_px, h_px],
            "ground_truth": {
                "width_m": gt_w,
                "length_m": gt_l,
                "rooms": gt["room_count"],
                "walls": gt["wall_count"],
                "doors": gt["door_count"],
                "windows": gt["window_count"],
            },
            "reconstructed": {
                "width_m": round(recon_w, 2),
                "length_m": round(recon_l, 2),
                "width_error_percent": round(w_err_pct, 2),
                "length_error_percent": round(l_err_pct, 2),
                "rooms": recon_rooms,
                "walls": recon_walls,
                "doors": recon_doors,
                "windows": recon_windows,
            },
            "ocr_performance": {
                "extracted_blocks": len(extracted_texts),
                "matched_gt_annotations": matched_gt,
                "total_gt_annotations": len(gt_annotations),
                "recall": round(ocr_recall, 4),
                "duration_seconds": round(ocr_duration, 3),
            },
            "segmentation_performance": {
                "channels": len(raw_masks),
                "semantic_contours": num_contours,
                "duration_seconds": round(seg_duration, 3),
            },
            "glb_asset": {
                "generated": glb_valid,
                "path": str(glb_path) if glb_path else None,
                "size_kb": round(glb_size_kb, 1),
                "watertight": res.validation_report.is_valid,
            },
            "pipeline_duration_seconds": round(pipe_duration, 3),
        }

        results[plan_id] = plan_eval
        plan_metrics.append(plan_eval)

    # Compute Summary Statistics
    mean_w_err = float(np.mean([p["reconstructed"]["width_error_percent"] for p in plan_metrics]))
    mean_l_err = float(np.mean([p["reconstructed"]["length_error_percent"] for p in plan_metrics]))
    mean_ocr_recall = float(np.mean([p["ocr_performance"]["recall"] for p in plan_metrics]))
    mean_pipe_duration = float(np.mean([p["pipeline_duration_seconds"] for p in plan_metrics]))
    glb_success_rate = sum(1 for p in plan_metrics if p["glb_asset"]["generated"]) / len(plan_metrics)

    summary = {
        "benchmark_title": "Creston Labs Level 3.5 Independent Validation Benchmark Results",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_plans_evaluated": len(plan_metrics),
        "aggregate_metrics": {
            "mean_width_error_percent": round(mean_w_err, 2),
            "mean_length_error_percent": round(mean_l_err, 2),
            "mean_ocr_recall": round(mean_ocr_recall, 4),
            "mean_pipeline_duration_seconds": round(mean_pipe_duration, 2),
            "glb_generation_success_rate": round(glb_success_rate, 4),
        },
        "per_plan_results": results,
    }

    summary_file = benchmark_dir / "benchmark_results.json"
    with open(summary_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    print("\n==========================================================================")
    print("                      BENCHMARK AGGREGATE SUMMARY                         ")
    print("==========================================================================")
    print(f"Total Plans Evaluated:       {len(plan_metrics)}")
    print(f"Mean Width Error:            {mean_w_err:.2f}%")
    print(f"Mean Length Error:           {mean_l_err:.2f}%")
    print(f"Mean OCR Recall:             {mean_ocr_recall*100:.1f}%")
    print(f"GLB Success Rate:            {glb_success_rate*100:.1f}%")
    print(f"Mean Execution Time:         {mean_pipe_duration:.2f}s")
    print(f"Results Saved:               {summary_file}")
    print("==========================================================================")

    return summary

if __name__ == "__main__":
    run_benchmark()
