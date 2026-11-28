import sys
from pathlib import Path

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from multi_model.services.ocr_extraction import ArchitecturalOCRExtractionService

print("Testing ArchitecturalOCRExtractionService with genuine PaddleOCR...")
svc = ArchitecturalOCRExtractionService()
svc.load("cpu")

test_img = r"d:\Mac\project\WorldSmith\.audit\crestion-test-plan-12x9.png"
dims = svc.execute(test_img)

print(f"\nExtracted {len(dims)} dimensions from {test_img}:")
for d in dims:
    print(f"  - Raw text: '{d.raw_text}' -> Value: {d.value_metres:.2f}m (Confidence: {d.confidence:.2f})")

assert len(dims) > 0, "No dimensions were extracted by PaddleOCR!"
print("\nPaddleOCR integration test PASSED successfully!")
