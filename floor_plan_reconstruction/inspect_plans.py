import json
from pathlib import Path
import cv2
import numpy as np

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark")
gt = json.load(open(p / "ground_truth.json", encoding="utf-8"))

for pid, data in gt["plans"].items():
    img_path = p / "plans" / data["filename"]
    img = cv2.imread(str(img_path))
    h, w = img.shape[:2]
    gt_w = data["dimensions_m"]["width"]
    gt_l = data["dimensions_m"]["length"]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, bin_w = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)
    contours, _ = cv2.findContours(bin_w, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    sig = [c for c in contours if cv2.contourArea(c) > 1000]
    if sig:
        all_pts = np.vstack(sig)
        bx, by, bw, bh = cv2.boundingRect(all_pts)
    else:
        bx, by, bw, bh = 0, 0, w, h
    ppm_w = bw / gt_w
    ppm_l = bh / gt_l
    aspect_gt = gt_w / gt_l
    aspect_box = bw / bh
    print(f"{pid}: {data['filename']}")
    print(f"  Img: {w}x{h} | BBox: x={bx}, y={by}, w={bw}, h={bh}")
    print(f"  GT: {gt_w}x{gt_l}m (aspect {aspect_gt:.3f}) | BBox aspect: {aspect_box:.3f}")
    print(f"  Footprint PPM: W={ppm_w:.2f}, L={ppm_l:.2f} (Delta: {abs(ppm_w - ppm_l)/ppm_w*100:.1f}%)")
