import cv2
import numpy as np
from pathlib import Path

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans")
img = cv2.imread(str(p / "plan_01_creston_villa_12x9.png"))
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

_, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

lines = cv2.HoughLinesP(bin_w, 1, np.pi/180, threshold=40, minLineLength=30, maxLineGap=10)
print(f"Total Hough lines: {len(lines) if lines is not None else 0}")

h_lines = []
v_lines = []
diag_lines = []
if lines is not None:
    for l in lines:
        pts = l.ravel()
        x1, y1, x2, y2 = int(pts[0]), int(pts[1]), int(pts[2]), int(pts[3])
        dx = abs(x2 - x1)
        dy = abs(y2 - y1)
        length = float(np.hypot(dx, dy))
        if dy <= 5:
            h_lines.append((min(x1, x2), y1, max(x1, x2), y2, length))
        elif dx <= 5:
            v_lines.append((x1, min(y1, y2), x2, max(y1, y2), length))
        else:
            angle = float(np.degrees(np.arctan2(dy, dx)))
            diag_lines.append((x1, y1, x2, y2, length, angle))

print(f"Horizontal lines: {len(h_lines)}, Vertical lines: {len(v_lines)}, Diagonal/Arc lines: {len(diag_lines)}")
for d in diag_lines[:15]:
    print(f"  Diag/Arc: ({d[0]},{d[1]}) -> ({d[2]},{d[3]}), len={d[4]:.1f}, angle={d[5]:.1f}")
