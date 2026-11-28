from pathlib import Path
from collections import Counter

cache_dir = Path(r"C:\Users\Mackenzie Campbel\.cache\huggingface\hub\datasets--v1nz--cubicasa5k-yolo")
txt_files = list(cache_dir.rglob("*.txt"))

class_counts = Counter()
total_lines = 0

for tf in txt_files:
    try:
        with open(tf, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.strip().split()
                if parts:
                    class_counts[parts[0]] += 1
                    total_lines += 1
    except Exception:
        pass

print(f"Total label files: {len(txt_files)}")
print(f"Total polygon annotations: {total_lines}")
print(f"Class counts: {class_counts.most_common()}")
