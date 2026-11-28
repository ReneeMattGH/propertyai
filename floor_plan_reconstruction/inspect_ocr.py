import json
from pathlib import Path
import cv2
import os

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
import sys
for s in [p / "gpu_venv" / "Lib" / "site-packages", p / "venv" / "Lib" / "site-packages", p]:
    if str(s) not in sys.path:
        sys.path.insert(0, str(s))

os.environ["FLAGS_enable_pir_api"] = "0"
os.environ["FLAGS_use_onednn"] = "0"

from multi_model.services.ocr_extraction import ArchitecturalOCRExtractionService
ocr = ArchitecturalOCRExtractionService()
ocr.initialize()
ocr.load(device="cpu")

gt = json.load(open(p / "benchmark" / "ground_truth.json", encoding="utf-8"))

for pid, data in gt["plans"].items():
    img_path = p / "benchmark" / "plans" / data["filename"]
    img = cv2.imread(str(img_path))
    boxes = ocr._detect_text_boxes(img)
    texts = [b.text for b in boxes]
    dims = ocr.execute(img, scale_pixels_per_metre=100.0)
    dim_vals = [f"{d.raw_text} -> {d.value_metres:.2f}m" for d in dims]
    print(f"\n[{pid}] {data['filename']}")
    print(f"  All texts ({len(texts)}): {texts[:10]}...")
    print(f"  Extracted dimensions ({len(dims)}): {dim_vals}")
