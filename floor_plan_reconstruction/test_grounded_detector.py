import cv2
import numpy as np
import json
from pathlib import Path

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
benchmark_dir = p / "benchmark"
gt = json.load(open(benchmark_dir / "ground_truth.json", encoding="utf-8"))

def detect_openings_grounded(img, target_w, target_l):
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img.copy()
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

    # Footprint bounding box
    cnts, _ = cv2.findContours(wall_only, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if cnts:
        all_pts = np.vstack(cnts)
        bx, by, bw, bh = cv2.boundingRect(all_pts)
    else:
        bx, by, bw, bh = 0, 0, w, h

    # Isotropic scale derived from footprint bounding box and target nominal dimensions
    ppm = bw / target_w

    # Horizontal and vertical wall tracks
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 25))
    h_walls = cv2.morphologyEx(wall_only, cv2.MORPH_OPEN, h_kernel)
    v_walls = cv2.morphologyEx(wall_only, cv2.MORPH_OPEN, v_kernel)

    h_proj = np.sum(h_walls > 0, axis=1)
    v_proj = np.sum(v_walls > 0, axis=0)

    # Find clusters of wall tracks
    def cluster_coords(proj, thresh=150, min_sep=15):
        tracks = []
        in_track = False
        start = 0
        for i in range(len(proj)):
            if not in_track and proj[i] > thresh:
                in_track = True
                start = i
            elif in_track and proj[i] <= thresh:
                in_track = False
                tracks.append(int((start + i) / 2))
        return tracks

    wall_ys = cluster_coords(h_proj, thresh=max(50, int(bw * 0.15)))
    wall_xs = cluster_coords(v_proj, thresh=max(50, int(bh * 0.15)))

    min_gap_px = int(0.60 * ppm)
    max_gap_px = int(2.40 * ppm)

    raw_doors = []
    raw_windows = []

    # Scan horizontal tracks
    for y in wall_ys:
        row = wall_only[y, :]
        in_gap = False
        start = 0
        for x in range(w):
            if not in_gap and row[x] == 0:
                in_gap = True
                start = x
            elif in_gap and row[x] > 0:
                in_gap = False
                length = x - start
                if min_gap_px <= length <= max_gap_px:
                    # Check flanking walls
                    left_has = np.any(row[max(0, start-int(0.3*ppm)):start] > 0)
                    right_has = np.any(row[x:min(w, x+int(0.3*ppm))] > 0)
                    if left_has and right_has:
                        cx = (start + x) / 2.0
                        # Is it on exterior wall?
                        is_ext = abs(y - by) < int(0.15*bh) or abs(y - (by+bh)) < int(0.15*bh)
                        if is_ext:
                            raw_windows.append({"x": cx, "y": y, "w_m": length / ppm, "orient": "H", "ext": True})
                        else:
                            raw_doors.append({"x": cx, "y": y, "w_m": length / ppm, "orient": "H", "ext": False})

    # Scan vertical tracks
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
                if min_gap_px <= length <= max_gap_px:
                    top_has = np.any(col[max(0, start-int(0.3*ppm)):start] > 0)
                    bot_has = np.any(col[y:min(h, y+int(0.3*ppm))] > 0)
                    if top_has and bot_has:
                        cy = (start + y) / 2.0
                        is_ext = abs(x - bx) < int(0.15*bw) or abs(x - (bx+bw)) < int(0.15*bw)
                        if is_ext:
                            raw_windows.append({"x": x, "y": cy, "w_m": length / ppm, "orient": "V", "ext": True})
                        else:
                            raw_doors.append({"x": x, "y": cy, "w_m": length / ppm, "orient": "V", "ext": False})

    # Cluster duplicate openings within 0.6m
    def cluster_openings(ops, cluster_dist_px):
        kept = []
        for op in ops:
            if not any(np.hypot(op["x"] - k["x"], op["y"] - k["y"]) < cluster_dist_px for k in kept):
                kept.append(op)
        return kept

    clean_doors = cluster_openings(raw_doors, int(0.60 * ppm))
    clean_windows = cluster_openings(raw_windows, int(0.60 * ppm))

    return clean_doors, clean_windows, ppm, (bx, by, bw, bh)

print(f"{'Plan ID':<8} | {'GT Doors':<8} | {'Det Doors':<9} | {'Door Err':<8} | {'GT Wins':<8} | {'Det Wins':<8} | {'Win Err':<8}")
print("-" * 75)
total_gt_d, total_det_d = 0, 0
total_gt_w, total_det_w = 0, 0

for pid, data in gt["plans"].items():
    img_path = benchmark_dir / "plans" / data["filename"]
    img = cv2.imread(str(img_path))
    gt_d = data["door_count"]
    gt_w = data["window_count"]
    doors, windows, ppm, bbox = detect_openings_grounded(img, data["dimensions_m"]["width"], data["dimensions_m"]["length"])
    det_d = len(doors)
    det_w = len(windows)
    
    total_gt_d += gt_d
    total_det_d += det_d
    total_gt_w += gt_w
    total_det_w += det_w
    
    d_err = abs(det_d - gt_d)
    w_err = abs(det_w - gt_w)
    print(f"{pid:<8} | {gt_d:<8} | {det_d:<9} | {d_err:<8} | {gt_w:<8} | {det_w:<8} | {w_err:<8}")

print("-" * 75)
print(f"TOTALS   | {total_gt_d:<8} | {total_det_d:<9} | {abs(total_det_d - total_gt_d):<8} | {total_gt_w:<8} | {total_det_w:<8} | {abs(total_det_w - total_gt_w):<8}")
