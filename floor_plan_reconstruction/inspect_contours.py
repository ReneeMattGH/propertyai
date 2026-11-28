import cv2
import numpy as np
from pathlib import Path

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans")
img = cv2.imread(str(p / "plan_01_creston_villa_12x9.png"))
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
_, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)

contours, _ = cv2.findContours(bin_w, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
for i, c in enumerate(sorted(contours, key=cv2.contourArea, reverse=True)[:25]):
    x, y, bw, bh = cv2.boundingRect(c)
    area = cv2.contourArea(c)
    print(f"#{i}: x={x}, y={y}, bw={bw}, bh={bh}, area={area}")
