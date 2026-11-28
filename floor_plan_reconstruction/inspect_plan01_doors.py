import cv2
import numpy as np
from pathlib import Path

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans")
img = cv2.imread(str(p / "plan_01_creston_villa_12x9.png"))
h, w = img.shape[:2]

# Let's save a grayscale edge map and inspect where the door swings are
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
_, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

# Find all contours in bin_w
contours, hier = cv2.findContours(bin_w, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
print(f"Total contours: {len(contours)}")

# Sort contours by perimeter
door_candidates = []
for i, c in enumerate(contours):
    area = cv2.contourArea(c)
    peri = cv2.arcLength(c, True)
    x, y, bw, bh = cv2.boundingRect(c)
    # Door swings are typically 50 to 120 pixels in width and height
    if 40 <= bw <= 150 and 40 <= bh <= 150 and 0.6 <= bw/bh <= 1.6:
        # Check aspect and fill ratio
        fill = area / (bw * bh)
        if fill < 0.35: # Hollow or curve
            door_candidates.append((x, y, bw, bh, area, peri, fill))

print(f"Door swing candidates (bounding box + hollow): {len(door_candidates)}")
for d in door_candidates[:10]:
    print(f"  Candidate at x={d[0]}, y={d[1]}, w={d[2]}, h={d[3]}, fill={d[6]:.2f}")
