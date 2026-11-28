import cv2
import numpy as np

img = cv2.imread(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_01_creston_villa_12x9.png")
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
_, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

# Remove text by size/connected component analysis
num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(bin_w)
wall_only = np.zeros_like(bin_w)
for i in range(1, num_labels):
    area = stats[i, cv2.CC_STAT_AREA]
    bw = stats[i, cv2.CC_STAT_WIDTH]
    bh = stats[i, cv2.CC_STAT_HEIGHT]
    # Walls are either large area or long aspect ratio
    if area > 1000 or bw > 80 or bh > 80:
        wall_only[labels == i] = 255

# Thin to skeleton
# Using morphological gradient or opening
h_walls = cv2.morphologyEx(wall_only, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
v_walls = cv2.morphologyEx(wall_only, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 25)))

print(f"H-walls non-zero: {np.count_nonzero(h_walls)}, V-walls non-zero: {np.count_nonzero(v_walls)}")
# Let's save debug image showing wall_only
cv2.imwrite(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\debug_walls.png", wall_only)
