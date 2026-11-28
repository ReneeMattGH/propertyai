import sys
from pathlib import Path

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import torch

ckpt_path = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\multi_model\checkpoints\cubicasa_unet_best.pt")

print("=== INSPECTING SEGMENTATION CHECKPOINT ===")
print("Checkpoint Exists:", ckpt_path.exists())
if ckpt_path.exists():
    print("Checkpoint Size (bytes):", ckpt_path.stat().st_size)
    ckpt = torch.load(ckpt_path, map_location="cpu")
    print("Keys in checkpoint:", list(ckpt.keys()))
    print("Epoch:", ckpt.get("epoch"))
    print("Val IoU in checkpoint:", ckpt.get("val_iou"))
    print("Val Precision:", ckpt.get("val_precision"))
    print("Val Recall:", ckpt.get("val_recall"))
    print("Classes in checkpoint:", ckpt.get("class_mapping"))
    
    state_dict = ckpt.get("model_state_dict", {})
    print("Number of parameter tensors:", len(state_dict))
    total_params = sum(p.numel() for p in state_dict.values())
    print("Total Parameters:", total_params)
    for name, param in list(state_dict.items())[:6]:
        print(f"  - {name}: shape={list(param.shape)}, mean={param.float().mean().item():.5f}, std={param.float().std().item():.5f}")
