import cv2
import numpy as np

img = cv2.imread(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_04_real_estate_screen.png")
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
bin_w = (gray > 180).astype(np.uint8) * 255

num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(bin_w)
wall_only = np.zeros_like(bin_w)
for i in range(1, num_labels):
    area = stats[i, cv2.CC_STAT_AREA]
    bw = stats[i, cv2.CC_STAT_WIDTH]
    bh = stats[i, cv2.CC_STAT_HEIGHT]
    if area > 1000 or bw > 80 or bh > 80:
        wall_only[labels == i] = 255

print(f"Plan 04 wall_only non-zero: {np.count_nonzero(wall_only)}")
cv2.imwrite(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\p4_walls.png", wall_only)
