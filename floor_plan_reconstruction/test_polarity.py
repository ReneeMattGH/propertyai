import cv2
import numpy as np

for pid in ["plan_04", "plan_05"]:
    img = cv2.imread(rf"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\{pid}_real_estate_screen.png" if pid == "plan_04" else rf"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_05_house_layout.png")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    corners = [gray[0,0], gray[0,-1], gray[-1,0], gray[-1,-1]]
    bg_is_dark = np.median(corners) < 128
    if bg_is_dark:
        _, bin_w = cv2.threshold(gray, int(np.median(corners) + 40), 255, cv2.THRESH_BINARY)
    else:
        _, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(bin_w)
    wall_only = np.zeros_like(bin_w)
    for i in range(1, num_labels):
        area = stats[i, cv2.CC_STAT_AREA]
        bw = stats[i, cv2.CC_STAT_WIDTH]
        bh = stats[i, cv2.CC_STAT_HEIGHT]
        if area > 1000 or bw > 80 or bh > 80:
            wall_only[labels == i] = 255

    print(f"[{pid}] bg_is_dark: {bg_is_dark}, wall_only non-zero: {np.count_nonzero(wall_only)}")
