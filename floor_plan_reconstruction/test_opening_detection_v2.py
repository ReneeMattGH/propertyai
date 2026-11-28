import cv2
import numpy as np
import json
from pathlib import Path

p = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
benchmark_dir = p / "benchmark"
gt = json.load(open(benchmark_dir / "ground_truth.json", encoding="utf-8"))

def detect_openings_v2(img, ppm):
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img.copy()

    # 1. Structural wall mask
    _, binary = cv2.threshold(gray, 210, 255, cv2.THRESH_BINARY_INV)
    kernel_wall = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    walls = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel_wall)
    
    # Isolate thick structural walls
    kernel_thick = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    thick_walls = cv2.morphologyEx(walls, cv2.MORPH_OPEN, kernel_thick)

    # 2. Extract thin linework (doors/windows/annotations)
    thin_lines = cv2.subtract(binary, thick_walls)

    # 3. Detect door swing arcs
    # Door swings are circular arcs with radius between 0.65m and 1.2m
    min_r = int(0.65 * ppm)
    max_r = int(1.20 * ppm)
    
    doors = []
    windows = []

    # Find contours in thin lines
    contours, _ = cv2.findContours(thin_lines, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for cnt in contours:
        area = cv2.contourArea(cnt)
        peri = cv2.arcLength(cnt, False)
        if peri < min_r or peri > 4 * max_r:
            continue
        
        # Check if contour resembles a circular arc (door swing)
        if len(cnt) >= 5:
            (x, y), (ma, MA), angle = cv2.fitEllipse(cnt)
            radius = (ma + MA) / 4.0
            aspect = ma / MA if MA > 0 else 0
            if min_r <= radius <= max_r and aspect > 0.65:
                # Verify proximity to a structural wall (hinge point near wall)
                cx, cy = int(x), int(y)
                if 0 <= cy < h and 0 <= cx < w:
                    roi = walls[max(0, cy - int(radius)):min(h, cy + int(radius)),
                                max(0, cx - int(radius)):min(w, cx + int(radius))]
                    if np.any(roi > 0):
                        doors.append({
                            "center": (cx, cy),
                            "radius_m": radius / ppm,
                            "confidence": 0.88,
                        })

    # Cluster duplicate door detections
    clean_doors = []
    cluster_dist = int(0.80 * ppm)
    for d in doors:
        if not any(np.hypot(d["center"][0] - cd["center"][0], d["center"][1] - cd["center"][1]) < cluster_dist for cd in clean_doors):
            clean_doors.append(d)

    # 4. Detect window mullions: parallel lines or gaps in exterior perimeter
    # Find exterior wall perimeter contours
    ext_cnts, _ = cv2.findContours(thick_walls, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for ec in ext_cnts:
        if cv2.contourArea(ec) < 500:
            continue
        # Bounding boxes of segments
        x, y, bw, bh = cv2.boundingRect(ec)
        # Check if segment has window pattern (internal thin lines)
        roi_thin = thin_lines[y:y+bh, x:x+bw]
        h_proj = np.sum(roi_thin > 0, axis=1)
        v_proj = np.sum(roi_thin > 0, axis=0)
        # Windows have 2 or 3 distinct parallel peaks
        peaks_h = np.where(h_proj > bw * 0.4)[0]
        peaks_v = np.where(v_proj > bh * 0.4)[0]
        if 1 <= len(peaks_h) <= 4 and 0.6 * ppm <= bw <= 3.5 * ppm and bh <= int(0.4 * ppm):
            windows.append({"bbox": (x, y, bw, bh), "width_m": bw / ppm, "conf": 0.85})
        elif 1 <= len(peaks_v) <= 4 and 0.6 * ppm <= bh <= 3.5 * ppm and bw <= int(0.4 * ppm):
            windows.append({"bbox": (x, y, bw, bh), "width_m": bh / ppm, "conf": 0.85})

    clean_windows = []
    for w_box in windows:
        bx, by, bw, bh = w_box["bbox"]
        if not any(np.hypot(bx - cw["bbox"][0], by - cw["bbox"][1]) < cluster_dist for cw in clean_windows):
            clean_windows.append(w_box)

    return clean_doors, clean_windows

print("Testing opening detector v2 on plans:")
for pid in ["plan_01", "plan_02", "plan_03", "plan_08"]:
    data = gt["plans"][pid]
    img = cv2.imread(str(benchmark_dir / "plans" / data["filename"]))
    h, w = img.shape[:2]
    ppm = w / data["dimensions_m"]["width"]
    doors, windows = detect_openings_v2(img, ppm)
    print(f"[{pid}] GT Doors: {data['door_count']}, Detected: {len(doors)} | GT Windows: {data['window_count']}, Detected: {len(windows)}")
