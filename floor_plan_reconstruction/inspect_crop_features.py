import cv2
import numpy as np

crop = cv2.imread(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\plan01_center_crop.png")
gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
_, bin_c = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

# Let's inspect unique lines and circles in crop
edges = cv2.Canny(gray, 50, 150)
circles = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1, minDist=30, param1=50, param2=30, minRadius=40, maxRadius=120)

print("Hough circles found:", len(circles[0]) if circles is not None else 0)
if circles is not None:
    for c in circles[0]:
        print(f"  Circle: x={c[0]:.1f}, y={c[1]:.1f}, r={c[2]:.1f}")
