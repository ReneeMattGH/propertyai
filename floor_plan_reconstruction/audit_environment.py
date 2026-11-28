import sys
import os
from pathlib import Path

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

print("=== PYTHON & HARDWARE ENVIRONMENT AUDIT ===")
print("Python:", sys.version)
print("Executable:", sys.executable)

# Check Torch & CUDA
try:
    import torch
    print("PyTorch Version:", torch.__version__)
    print("CUDA Available:", torch.cuda.is_available())
    if torch.cuda.is_available():
        print("Device Count:", torch.cuda.device_count())
        print("Device 0:", torch.cuda.get_device_name(0))
        print("VRAM (MB):", torch.cuda.get_device_properties(0).total_memory / (1024*1024))
except ImportError as e:
    print("PyTorch Error:", e)

# Check OCR libraries
for pkg in ["paddleocr", "easyocr", "pytesseract", "timm", "transformers", "accelerate", "bitsandbytes", "cv2", "shapely", "trimesh", "scipy", "sklearn"]:
    try:
        mod = __import__(pkg)
        ver = getattr(mod, "__version__", "installed")
        print(f"{pkg}: {ver}")
    except ImportError:
        print(f"{pkg}: NOT INSTALLED")

# Check HuggingFace cache
hf_cache = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface" / "hub"))
print(f"\nHF Cache Path: {hf_cache} (Exists: {hf_cache.exists()})")
if hf_cache.exists():
    models = list(hf_cache.glob("models--*"))
    print(f"HF Cached Models ({len(models)}):")
    for m in models:
        print(f"  - {m.name}")

# Check local floor plans and test drawings in repository
print("\n=== SEARCHING FOR TEST DRAWINGS IN REPOSITORY ===")
drawing_exts = {".png", ".jpg", ".jpeg", ".pdf", ".svg"}
drawings = []
for root, dirs, files in os.walk(r"d:\Mac\project\WorldSmith"):
    if "node_modules" in root or ".git" in root or "venv" in root:
        continue
    for f in files:
        if Path(f).suffix.lower() in drawing_exts and any(k in f.lower() for k in ["plan", "floor", "drawing", "arch", "house", "villa", "layout"]):
            drawings.append(Path(root) / f)

print(f"Found {len(drawings)} relevant drawing images:")
for d in drawings[:15]:
    print(f"  - {d}")
