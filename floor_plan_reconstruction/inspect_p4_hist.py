import cv2
import numpy as np

img = cv2.imread(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_04_real_estate_screen.png")
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
print("Plan 04 min:", np.min(gray), "max:", np.max(gray), "mean:", np.mean(gray))
for p in [10, 25, 50, 75, 90, 95, 99]:
    print(f"Percentile {p}%: {np.percentile(gray, p)}")
