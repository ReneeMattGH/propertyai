import sys
from pathlib import Path
import cv2
import numpy as np

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from multi_model.services.drawing_segmentation import ArchitecturalDrawingSegmentationService

print("Testing ArchitecturalDrawingSegmentationService with trained checkpoint...")
svc = ArchitecturalDrawingSegmentationService()
svc.load("cpu")

test_img_path = r"d:\Mac\project\WorldSmith\.audit\crestion-test-plan-12x9.png"
img = cv2.imread(test_img_path)
assert img is not None, f"Failed to load image: {test_img_path}"

print(f"Running real PyTorch forward pass on {test_img_path} ({img.shape})...")
result = svc.execute(img, source_doc=test_img_path)

print("\nReal Segmentation Result:")
print(" - Probability masks generated:", list(result.probability_masks.keys()))
print(" - Confidence map shape:", result.confidence_map.shape, "mean:", float(np.mean(result.confidence_map)))
print(" - Extracted polygons count:", len(result.polygons))

classes_found = set(p.class_name for p in result.polygons)
print(" - Detected architectural classes:", classes_found)
for p in result.polygons[:5]:
    print(f"   * Class: {p.class_name} (conf: {p.confidence:.3f}, vertices: {len(p.polygon)}, area: {p.area_pixels:.1f})")

assert len(result.polygons) > 0, "No polygons were extracted!"
print("\nGenuine PyTorch Segmentation Inference PASSED successfully!")
