import cv2
from pathlib import Path

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans")
img = cv2.imread(str(p / "plan_01_creston_villa_12x9.png"))

# Save a crop of the center where interior doors are
# Center is around (710, 560)
crop = img[400:800, 500:1000]
cv2.imwrite(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\plan01_center_crop.png", crop)
print("Crop saved, shape:", crop.shape)
