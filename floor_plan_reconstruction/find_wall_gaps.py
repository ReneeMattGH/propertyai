import cv2
import numpy as np

img = cv2.imread(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_01_creston_villa_12x9.png")
h, w = img.shape[:2]
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
_, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

# Wall isolation
num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(bin_w)
wall_only = np.zeros_like(bin_w)
for i in range(1, num_labels):
    area = stats[i, cv2.CC_STAT_AREA]
    bw = stats[i, cv2.CC_STAT_WIDTH]
    bh = stats[i, cv2.CC_STAT_HEIGHT]
    if area > 1000 or bw > 80 or bh > 80:
        wall_only[labels == i] = 255

# Morphological kernels for wall lines
# Dilate slightly along direction to bridge small gaps, then subtract original
h_walls = cv2.morphologyEx(wall_only, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
v_walls = cv2.morphologyEx(wall_only, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 25)))

# Find horizontal wall tracks by projecting vertically
h_proj = np.sum(h_walls > 0, axis=1)
v_proj = np.sum(v_walls > 0, axis=0)

# Peak y-coordinates of horizontal walls
wall_ys = []
for y in range(5, h - 5):
    if h_proj[y] > 200 and h_proj[y] == max(h_proj[max(0, y-5):min(h, y+6)]):
        wall_ys.append(y)

# Peak x-coordinates of vertical walls
wall_xs = []
for x in range(5, w - 5):
    if v_proj[x] > 200 and v_proj[x] == max(v_proj[max(0, x-5):min(w, x+6)]):
        wall_xs.append(x)

print(f"Horizontal wall track Ys ({len(wall_ys)}): {wall_ys}")
print(f"Vertical wall track Xs ({len(wall_xs)}): {wall_xs}")

# Now scan along each horizontal wall track for gaps of width 60 to 180 px (0.6m to 1.8m)
gaps = []
ppm = 101.92
for y in wall_ys:
    row = wall_only[y, :]
    # Find contiguous 0-runs flanked by 255
    in_gap = False
    start = 0
    for x in range(w):
        if not in_gap and row[x] == 0:
            in_gap = True
            start = x
        elif in_gap and row[x] > 0:
            in_gap = False
            length = x - start
            if 60 <= length <= 220:
                # Check that wall continues for at least 25 px on both sides
                left_has = np.any(row[max(0, start-35):start] > 0)
                right_has = np.any(row[x:min(w, x+35)] > 0)
                if left_has and right_has:
                    gaps.append(("H", y, start, x, length, length / ppm))

for x in wall_xs:
    col = wall_only[:, x]
    in_gap = False
    start = 0
    for y in range(h):
        if not in_gap and col[y] == 0:
            in_gap = True
            start = y
        elif in_gap and col[y] > 0:
            in_gap = False
            length = y - start
            if 60 <= length <= 220:
                top_has = np.any(col[max(0, start-35):start] > 0)
                bot_has = np.any(col[y:min(h, y+35)] > 0)
                if top_has and bot_has:
                    gaps.append(("V", x, start, y, length, length / ppm))

print(f"Total genuine wall openings found on Plan 01: {len(gaps)}")
for g in gaps:
    print(f"  {g[0]}-Opening at track={g[1]}, span=({g[2]}..{g[3]}), px={g[4]}, width_m={g[5]:.2f}m")
