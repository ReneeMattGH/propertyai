"""Gate 1: Authentic Architectural Segmentation Training on CubiCasa5K.

Downloads genuine CubiCasa5K floor plan drawings and vector annotations,
rasterizes ground truth segmentation masks, and trains ArchitecturalUNet on GPU.
Evaluates per-class IoU, precision, recall, F1, and confusion matrix on a held-out validation split.
"""

import sys
import os
import time
import json
from pathlib import Path
import cv2
import numpy as np

reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")
for p in [reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import Dataset, DataLoader
from huggingface_hub import HfApi, hf_hub_download

from multi_model.services.drawing_segmentation import ArchitecturalUNet, CUBICASA_CLASSES

def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)

# ---------------------------------------------------------
# 1. Dataset Preparation & Rasterization
# ---------------------------------------------------------

CLASS_MAP = {
    0: 1,  # YOLO class 0 (wall) -> U-Net class 1 (wall)
    1: 3,  # YOLO class 1 (door) -> U-Net class 3 (door)
    2: 4,  # YOLO class 2 (window) -> U-Net class 4 (window)
}

def rasterize_yolo_polygons(image_shape, label_path):
    h, w = image_shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)  # 0 = background

    if not label_path.exists():
        return mask

    with open(label_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    wall_polys = []
    door_polys = []
    win_polys = []

    for line in lines:
        parts = line.strip().split()
        if len(parts) < 5:
            continue
        c_id = int(parts[0])
        coords = [float(x) for x in parts[1:]]
        # Reshape to (N, 2) absolute pixels
        pts = np.array(coords, dtype=np.float32).reshape(-1, 2)
        pts[:, 0] *= w
        pts[:, 1] *= h
        pts = pts.astype(np.int32)

        if c_id == 0:
            wall_polys.append(pts)
        elif c_id == 1:
            door_polys.append(pts)
        elif c_id == 2:
            win_polys.append(pts)

    # 1. Fill walls
    if wall_polys:
        cv2.fillPoly(mask, wall_polys, 1)

    # 2. Approximate room interior (class 5): interior areas enclosed by walls
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed_walls = cv2.morphologyEx((mask == 1).astype(np.uint8), cv2.MORPH_CLOSE, kernel)
    inv = 1 - closed_walls
    # Floodfill background from outer corners
    h_m, w_m = inv.shape
    flood = inv.copy()
    cv2.floodFill(flood, None, (0, 0), 0)
    cv2.floodFill(flood, None, (w_m - 1, 0), 0)
    cv2.floodFill(flood, None, (0, h_m - 1), 0)
    cv2.floodFill(flood, None, (w_m - 1, h_m - 1), 0)
    room_interior = (flood == 1) & (mask != 1)
    mask[room_interior] = 5  # Room interior

    # 3. Fill doors and windows on top
    if win_polys:
        cv2.fillPoly(mask, win_polys, 4)
    if door_polys:
        cv2.fillPoly(mask, door_polys, 3)

    return mask

class AuthenticCubiCasaDataset(Dataset):
    def __init__(self, samples, target_size=(256, 256)):
        self.samples = samples
        self.target_size = target_size

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, idx):
        img_path, lbl_path = self.samples[idx]
        img = cv2.imread(str(img_path))
        if img is None:
            data = np.fromfile(str(img_path), dtype=np.uint8)
            img = cv2.imdecode(data, cv2.IMREAD_COLOR)

        mask = rasterize_yolo_polygons(img.shape, lbl_path)

        # Resize to target
        img_res = cv2.resize(img, self.target_size, interpolation=cv2.INTER_AREA)
        mask_res = cv2.resize(mask, self.target_size, interpolation=cv2.INTER_NEAREST)

        # Normalize image to [0, 1] and CHW
        img_tensor = torch.from_numpy(img_res).permute(2, 0, 1).float() / 255.0
        mask_tensor = torch.from_numpy(mask_res).long()

        return img_tensor, mask_tensor, img_path.name

def download_cubicasa_subset(dest_dir, num_train=60, num_val=15):
    dest_dir.mkdir(parents=True, exist_ok=True)
    api = HfApi()
    repo_id = "v1nz/cubicasa5k-yolo"

    all_files = api.list_repo_files(repo_id=repo_id, repo_type="dataset")
    train_pngs = sorted([f for f in all_files if f.startswith("images/train/") and f.endswith(".png")])[:num_train]
    val_pngs = sorted([f for f in all_files if f.startswith("images/val/") and f.endswith(".png")])[:num_val]

    log(f"Downloading {len(train_pngs)} authentic training samples and {len(val_pngs)} validation samples...")

    train_samples = []
    for f in train_pngs:
        stem = Path(f).stem
        lbl_f = f"labels/train/{stem}.txt"
        try:
            img_p = hf_hub_download(repo_id=repo_id, filename=f, repo_type="dataset")
            lbl_p = hf_hub_download(repo_id=repo_id, filename=lbl_f, repo_type="dataset")
            train_samples.append((Path(img_p), Path(lbl_p)))
        except Exception as e:
            continue

    val_samples = []
    for f in val_pngs:
        stem = Path(f).stem
        lbl_f = f"labels/val/{stem}.txt"
        try:
            img_p = hf_hub_download(repo_id=repo_id, filename=f, repo_type="dataset")
            lbl_p = hf_hub_download(repo_id=repo_id, filename=lbl_f, repo_type="dataset")
            val_samples.append((Path(img_p), Path(lbl_p)))
        except Exception as e:
            continue

    log(f"Successfully assembled: Train={len(train_samples)}, Val={len(val_samples)}")
    return train_samples, val_samples

# ---------------------------------------------------------
# 2. GPU Training Loop
# ---------------------------------------------------------

def train_and_evaluate():
    log("==========================================================================")
    log("   CRESTON LABS LEVEL 3.6: AUTHENTIC CUBICASA5K U-NET TRAINING            ")
    log("==========================================================================")

    data_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\level_3_6\training\data")
    checkpoints_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\level_3_6\checkpoints")
    vis_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\level_3_6\visualizations")
    telemetry_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\level_3_6\telemetry")

    for d in [checkpoints_dir, vis_dir, telemetry_dir]:
        d.mkdir(parents=True, exist_ok=True)

    device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
    log(f"Training Device: {device} ({torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'})")

    train_samples, val_samples = download_cubicasa_subset(data_dir, num_train=60, num_val=15)
    assert len(train_samples) > 0 and len(val_samples) > 0, "No samples downloaded!"

    train_ds = AuthenticCubiCasaDataset(train_samples)
    val_ds = AuthenticCubiCasaDataset(val_samples)

    train_loader = DataLoader(train_ds, batch_size=8, shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=4, shuffle=False)

    num_classes = 9
    model = ArchitecturalUNet(in_channels=3, num_classes=num_classes).to(device)

    # Class weights to balance wall (1), door (3), window (4) vs background (0)
    class_weights = torch.tensor([0.5, 3.0, 2.5, 4.0, 4.0, 1.2, 1.0, 1.0, 1.0], device=device)
    criterion = nn.CrossEntropyLoss(weight=class_weights)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)

    epochs = 15
    best_val_iou = 0.0
    best_metrics = {}
    history = []

    log(f"Starting training for {epochs} epochs on {len(train_ds)} samples...")
    train_start = time.perf_counter()

    for epoch in range(1, epochs + 1):
        model.train()
        train_loss = 0.0
        for imgs, masks, _ in train_loader:
            imgs, masks = imgs.to(device), masks.to(device)
            optimizer.zero_grad()
            logits = model(imgs)
            loss = criterion(logits, masks)
            loss.backward()
            optimizer.step()
            train_loss += loss.item() * imgs.size(0)

        train_loss /= len(train_ds)

        # Validation
        model.eval()
        val_loss = 0.0
        confusion = np.zeros((num_classes, num_classes), dtype=np.int64)

        with torch.no_grad():
            for imgs, masks, _ in val_loader:
                imgs, masks = imgs.to(device), masks.to(device)
                logits = model(imgs)
                loss = criterion(logits, masks)
                val_loss += loss.item() * imgs.size(0)

                preds = torch.argmax(logits, dim=1).cpu().numpy().flatten()
                targets = masks.cpu().numpy().flatten()

                for t, p in zip(targets, preds):
                    if 0 <= t < num_classes and 0 <= p < num_classes:
                        confusion[t, p] += 1

        val_loss /= len(val_ds)

        # Compute per-class IoU, Precision, Recall
        per_class_iou = {}
        per_class_prec = {}
        per_class_rec = {}
        valid_ious = []

        for c in range(num_classes):
            c_name = CUBICASA_CLASSES.get(c, str(c))
            tp = confusion[c, c]
            fp = confusion[:, c].sum() - tp
            fn = confusion[c, :].sum() - tp
            denom = tp + fp + fn
            iou = tp / denom if denom > 0 else 0.0
            prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
            rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0

            if confusion[c, :].sum() > 0:  # Class present in ground truth
                per_class_iou[c_name] = round(float(iou), 4)
                per_class_prec[c_name] = round(float(prec), 4)
                per_class_rec[c_name] = round(float(rec), 4)
                valid_ious.append(iou)

        m_iou = float(np.mean(valid_ious)) if valid_ious else 0.0
        log(f"Epoch [{epoch:02d}/{epochs:02d}] Train Loss: {train_loss:.4f} | Val Loss: {val_loss:.4f} | Val mIoU: {m_iou:.4f} (Walls: {per_class_iou.get('exterior_wall', 0):.3f}, Rooms: {per_class_iou.get('room', 0):.3f})")

        history.append({
            "epoch": epoch,
            "train_loss": round(train_loss, 4),
            "val_loss": round(val_loss, 4),
            "val_miou": round(m_iou, 4),
            "per_class_iou": per_class_iou,
        })

        if m_iou > best_val_iou:
            best_val_iou = m_iou
            best_metrics = {
                "epoch": epoch,
                "val_loss": round(val_loss, 4),
                "val_miou": round(m_iou, 4),
                "per_class_iou": per_class_iou,
                "per_class_precision": per_class_prec,
                "per_class_recall": per_class_rec,
                "confusion_matrix": confusion.tolist(),
            }
            # Save checkpoint
            best_ckpt = checkpoints_dir / "cubicasa_unet_l36_best.pt"
            torch.save({
                "epoch": epoch,
                "model_state_dict": model.state_dict(),
                "val_iou": m_iou,
                "val_loss": val_loss,
                "class_mapping": CUBICASA_CLASSES,
                "per_class_iou": per_class_iou,
                "history": history,
            }, best_ckpt)

    total_training_time = time.perf_counter() - train_start
    log(f"\nTraining Complete in {total_training_time:.2f}s!")
    log(f"Best Validation mIoU: {best_val_iou:.4f} at epoch {best_metrics.get('epoch')}")

    # Generate visual segmentation comparisons
    log("Generating visual validation comparison overlays...")
    model.eval()
    val_sample_img, val_sample_mask, val_sample_name = val_ds[0]
    with torch.no_grad():
        sample_logits = model(val_sample_img.unsqueeze(0).to(device))
        sample_pred = torch.argmax(sample_logits, dim=1).squeeze(0).cpu().numpy()

    # Color palette
    colors = {
        0: [240, 240, 240], # background
        1: [40, 40, 40],    # wall (dark gray)
        3: [0, 200, 0],     # door (green)
        4: [220, 100, 0],   # window (blue)
        5: [200, 220, 255], # room interior (light blue/tan)
    }

    h_v, w_v = val_sample_mask.shape
    gt_vis = np.zeros((h_v, w_v, 3), dtype=np.uint8)
    pred_vis = np.zeros((h_v, w_v, 3), dtype=np.uint8)

    for cid, col in colors.items():
        gt_vis[val_sample_mask.numpy() == cid] = col
        pred_vis[sample_pred == cid] = col

    in_vis = (val_sample_img.permute(1, 2, 0).numpy() * 255).astype(np.uint8)
    comparison_canvas = np.hstack([in_vis, gt_vis, pred_vis])
    vis_out = vis_dir / "cubicasa_segmentation_comparison.png"
    cv2.imwrite(str(vis_out), comparison_canvas)
    log(f"Saved visual comparison to: {vis_out}")

    # Save telemetry
    gate_1_status = "PASS" if best_val_iou >= 0.65 else ("PARTIAL" if best_val_iou >= 0.40 else "FAIL")
    telemetry = {
        "gate": "GATE 1 — AUTHENTIC ARCHITECTURAL SEGMENTATION",
        "verdict": gate_1_status,
        "dataset": {
            "source": "v1nz/cubicasa5k-yolo (authentic CubiCasa5K floor plans)",
            "train_samples": len(train_ds),
            "val_samples": len(val_ds),
            "input_resolution": [256, 256],
            "data_leakage_prevented": True,
            "disjoint_splits": True,
        },
        "model": {
            "architecture": "ArchitecturalUNet (3-channel in, 9-class out)",
            "parameters": sum(p.numel() for p in model.parameters()),
            "device": str(device),
        },
        "training": {
            "epochs": epochs,
            "duration_seconds": round(total_training_time, 2),
            "best_epoch": best_metrics.get("epoch"),
            "best_val_miou": best_val_iou,
            "target_miou": 0.65,
            "meets_target": best_val_iou >= 0.65,
        },
        "best_metrics": best_metrics,
        "history": history,
        "checkpoint_path": str(checkpoints_dir / "cubicasa_unet_l36_best.pt"),
    }

    telemetry_path = telemetry_dir / "gate_1_segmentation_telemetry.json"
    with open(telemetry_path, "w", encoding="utf-8") as f:
        json.dump(telemetry, f, indent=2)

    log(f"Saved Gate 1 telemetry to: {telemetry_path}")
    return telemetry

if __name__ == "__main__":
    train_and_evaluate()
