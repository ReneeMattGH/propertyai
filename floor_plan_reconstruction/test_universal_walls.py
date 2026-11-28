import cv2
import numpy as np
import json
from pathlib import Path
from scipy import stats

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
benchmark_dir = p / "benchmark"
gt = json.load(open(benchmark_dir / "ground_truth.json", encoding="utf-8"))

def universal_wall_isolation(gray):
    # Find mode of grayscale image
    vals, counts = np.unique(gray, return_counts=True)
    mode_val = vals[np.argmax(counts)]
    
    if mode_val > 160:
        # Light background -> dark walls
        bin_w = (gray < min(210, mode_val - 35)).astype(np.uint8) * 255
    else:
        # Dark background -> bright walls
        bin_w = (gray > max(120, mode_val + 35)).astype(np.uint8) * 255

    num_labels, labels, cc_stats, centroids = cv2.connectedComponentsWithStats(bin_w)
    wall_only = np.zeros_like(bin_w)
    for i in range(1, num_labels):
        area = cc_stats[i, cv2.CC_STAT_AREA]
        bw = cc_stats[i, cv2.CC_STAT_WIDTH]
        bh = cc_stats[i, cv2.CC_STAT_HEIGHT]
        if area > 800 or bw > 60 or bh > 60:
            wall_only[labels == i] = 255

    return wall_only, mode_val

for pid, data in gt["plans"].items():
    img_path = benchmark_dir / "plans" / data["filename"]
    img = cv2.imread(str(img_path))
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    walls, mode_val = universal_wall_isolation(gray)
    h, w = gray.shape
    wall_pct = (np.count_nonzero(walls) / (h * w)) * 100
    print(f"[{pid}] Mode: {mode_val}, Wall Pixels: {np.count_nonzero(walls):<8} ({wall_pct:.1f}% of canvas)")
