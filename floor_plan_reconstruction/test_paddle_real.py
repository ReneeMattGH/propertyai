import sys
from pathlib import Path

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import os
os.environ["FLAGS_enable_pir_api"] = "0"
os.environ["FLAGS_use_onednn"] = "0"

print("Testing PaddleOCR import and real OCR execution...")
from paddleocr import PaddleOCR

# Initialize PaddleOCR with PP-OCRv4 and mkldnn disabled
ocr = PaddleOCR(lang='en', ocr_version='PP-OCRv4', enable_mkldnn=False)

test_img_path = r"d:\Mac\project\WorldSmith\.audit\crestion-test-plan-12x9.png"
if not Path(test_img_path).exists():
    print("Test image does not exist:", test_img_path)
    sys.exit(1)

print(f"Running PaddleOCR on real drawing: {test_img_path}")
result = ocr.ocr(test_img_path)

print(f"PaddleOCR raw result type: {type(result)}, length: {len(result) if result else 0}")
if result:
    for i, res in enumerate(result):
        print(f"Result[{i}] type: {type(res)}")
        if isinstance(res, dict):
            print("Detected texts count:", len(res.get("rec_texts", [])))
            for text, score, poly in zip(res.get("rec_texts", []), res.get("rec_scores", []), res.get("dt_polys", [])):
                print(f"  Detected: '{text}' ({score:.3f}) at poly: {poly.tolist() if hasattr(poly, 'tolist') else poly}")
        elif isinstance(res, list):
            for item in res:
                print(f"  Item type: {type(item)}, content: {item}")
