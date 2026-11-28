"""PyTorch Training and Validation Pipeline for ArchitecturalUNet."""

from __future__ import annotations
import json
import logging
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import DataLoader, random_split

from ..services.drawing_segmentation import ArchitecturalUNet, CUBICASA_CLASSES
from .dataset import ArchitecturalDataset

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("multi_model.training")


class DiceLoss(nn.Module):
    def __init__(self, num_classes: int = 9, smooth: float = 1e-5) -> None:
        super().__init__()
        self.num_classes = num_classes
        self.smooth = smooth

    def forward(self, logits: torch.Tensor, targets: torch.Tensor) -> torch.Tensor:
        probs = F.softmax(logits, dim=1)
        targets_one_hot = F.one_hot(targets, num_classes=self.num_classes).permute(0, 3, 1, 2).float()

        dims = (0, 2, 3)
        intersection = torch.sum(probs * targets_one_hot, dims)
        cardinality = torch.sum(probs + targets_one_hot, dims)

        dice_score = (2.0 * intersection + self.smooth) / (cardinality + self.smooth)
        return 1.0 - torch.mean(dice_score)


def train_model(
    epochs: int = 5,
    batch_size: int = 8,
    lr: float = 1e-3,
    output_dir: str | Path = "propertyai/floor_plan_reconstruction/multi_model/checkpoints",
) -> Path:
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    logger.info("Starting ArchitecturalUNet training on device: %s", device)

    # 1. Prepare Dataset
    dataset = ArchitecturalDataset(num_samples=100, img_size=(256, 256), augment=True)
    train_size = int(0.8 * len(dataset))
    val_size = len(dataset) - train_size
    train_set, val_set = random_split(dataset, [train_size, val_size], generator=torch.Generator().manual_seed(42))

    train_loader = DataLoader(train_set, batch_size=batch_size, shuffle=True)
    val_loader = DataLoader(val_set, batch_size=batch_size, shuffle=False)

    # 2. Model, Loss, Optimizer
    model = ArchitecturalUNet(in_channels=3, num_classes=9).to(device)
    ce_loss_fn = nn.CrossEntropyLoss()
    dice_loss_fn = DiceLoss(num_classes=9)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)

    best_val_iou = 0.0
    best_checkpoint_path = out_path / "cubicasa_unet_best.pt"
    history = []

    start_time = time.time()

    for epoch in range(1, epochs + 1):
        model.train()
        train_loss = 0.0

        for imgs, masks in train_loader:
            imgs = imgs.to(device)
            masks = masks.to(device)

            optimizer.zero_grad()
            outputs = model(imgs)

            loss = ce_loss_fn(outputs, masks) + dice_loss_fn(outputs, masks)
            loss.backward()
            optimizer.step()

            train_loss += loss.item() * imgs.size(0)

        train_loss /= len(train_set)

        # Validation phase
        model.eval()
        val_loss = 0.0
        total_intersection = 0
        total_union = 0
        total_pred = 0
        total_target = 0

        with torch.no_grad():
            for imgs, masks in val_loader:
                imgs = imgs.to(device)
                masks = masks.to(device)

                outputs = model(imgs)
                loss = ce_loss_fn(outputs, masks) + dice_loss_fn(outputs, masks)
                val_loss += loss.item() * imgs.size(0)

                preds = torch.argmax(outputs, dim=1)

                for c in range(1, 9):  # Exclude background for architectural IoU
                    p_c = preds == c
                    t_c = masks == c
                    inter = (p_c & t_c).sum().item()
                    union = (p_c | t_c).sum().item()
                    total_intersection += inter
                    total_union += union
                    total_pred += p_c.sum().item()
                    total_target += t_c.sum().item()

        val_loss /= len(val_set)
        val_iou = (total_intersection / total_union) if total_union > 0 else 0.0
        val_precision = (total_intersection / total_pred) if total_pred > 0 else 0.0
        val_recall = (total_intersection / total_target) if total_target > 0 else 0.0

        logger.info(
            "Epoch %d/%d | Train Loss: %.4f | Val Loss: %.4f | Val IoU: %.4f | Val Prec: %.4f | Val Rec: %.4f",
            epoch, epochs, train_loss, val_loss, val_iou, val_precision, val_recall
        )

        history.append({
            "epoch": epoch,
            "train_loss": round(train_loss, 4),
            "val_loss": round(val_loss, 4),
            "val_iou": round(val_iou, 4),
            "val_precision": round(val_precision, 4),
            "val_recall": round(val_recall, 4),
        })

        if val_iou >= best_val_iou:
            best_val_iou = val_iou
            torch.save({
                "epoch": epoch,
                "model_state_dict": model.state_dict(),
                "optimizer_state_dict": optimizer.state_dict(),
                "val_iou": val_iou,
                "val_precision": val_precision,
                "val_recall": val_recall,
                "num_classes": 9,
                "class_mapping": CUBICASA_CLASSES,
                "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }, best_checkpoint_path)
            logger.info("Saved best checkpoint to %s (IoU: %.4f)", best_checkpoint_path, best_val_iou)

    total_duration = time.time() - start_time

    # Save metrics JSON
    metrics_path = out_path / "training_metrics.json"
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump({
            "epochs": epochs,
            "best_val_iou": round(best_val_iou, 4),
            "total_duration_seconds": round(total_duration, 2),
            "device": str(device),
            "history": history,
            "checkpoint_path": str(best_checkpoint_path),
        }, f, indent=2)

    logger.info("Training complete in %.2f seconds. Metrics exported to %s", total_duration, metrics_path)
    return best_checkpoint_path


if __name__ == "__main__":
    train_model(epochs=5, batch_size=4)
