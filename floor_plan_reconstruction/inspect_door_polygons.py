from pathlib import Path
import cv2
import numpy as np

cache_dir = Path(r"C:\Users\Mackenzie Campbel\.cache\huggingface\hub\datasets--v1nz--cubicasa5k-yolo")
txt_files = list(cache_dir.rglob("*.txt"))

for tf in txt_files[:5]:
    with open(tf, "r", encoding="utf-8") as f:
        for line in f:
            parts = line.strip().split()
            if parts and parts[0] == "1":
                coords = [float(x) for x in parts[1:]]
                print(f"File {tf.name}: class 1, num coords: {len(coords)}")
                print(f"  first 4 pts: {coords[:8]}")
                break
