import cv2
import numpy as np

for pid in ["plan_04", "plan_05"]:
    img = cv2.imread(rf"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\{pid}_real_estate_screen.png" if pid == "plan_04" else rf"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_05_house_layout.png")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    corners = [gray[0,0], gray[0,-1], gray[-1,0], gray[-1,-1]]
    print(f"[{pid}] Corner pixels: {corners}")
