import cv2
import numpy as np

for pid in ["plan_04", "plan_05"]:
    img = cv2.imread(rf"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\{pid}_real_estate_screen.png" if pid == "plan_04" else rf"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_05_house_layout.png")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, bin_200 = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)
    _, bin_otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    print(f"[{pid}] Mean intensity: {np.mean(gray):.1f}, bin_200 non-zero: {np.count_nonzero(bin_200)}, bin_otsu non-zero: {np.count_nonzero(bin_otsu)}")
