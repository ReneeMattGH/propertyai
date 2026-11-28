import json

with open(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\benchmark_results.json") as f:
    d = json.load(f)

print("=== 10-PLAN INDEPENDENT BENCHMARK TABLE ===")
for pid, p in d["per_plan_results"].items():
    fn = p["filename"]
    gt = p["ground_truth"]
    rc = p["reconstructed"]
    ocr = p["ocr_performance"]
    glb = p["glb_asset"]
    print(
        f"{pid}: {fn:32} | GT: {gt['width_m']:5.1f}x{gt['length_m']:4.1f}m ({gt['rooms']}R, {gt['doors']}D, {gt['windows']}W) "
        f"-> Rec: {rc['width_m']:5.2f}x{rc['length_m']:4.2f}m ({rc['rooms']}R, {rc['doors']}D, {rc['windows']}W) "
        f"| Err: W={rc['width_error_percent']:5.1f}%, L={rc['length_error_percent']:5.1f}% "
        f"| OCR: {ocr['recall']*100:5.1f}% | GLB: {glb['size_kb']:5.1f}KB"
    )

print("\n=== AGGREGATE ===")
for k, v in d["aggregate_metrics"].items():
    print(f"  {k}: {v}")
