"""Dataset preparation and augmentation for Architectural Drawing Semantic Segmentation.

Produces paired training samples:
- Input image: (3, H, W) normalized float32 tensor
- Target mask: (H, W) int64 class tensor (values 0..8 according to CubiCasa5K classes)
"""

from __future__ import annotations
import math
import random
from pathlib import Path
from typing import List, Tuple

import cv2
import numpy as np
import torch
from torch.utils.data import Dataset

CUBICASA_CLASSES = {
    0: "background",
    1: "exterior_wall",
    2: "interior_wall",
    3: "door",
    4: "window",
    5: "room",
    6: "stairs",
    7: "column",
    8: "symbol",
}


class ArchitecturalDataset(Dataset):
    """PyTorch Dataset yielding architectural drawings and 9-class segmentation masks."""

    def __init__(self, num_samples: int = 120, img_size: Tuple[int, int] = (256, 256), augment: bool = True) -> None:
        self.num_samples = num_samples
        self.img_size = img_size
        self.augment = augment
        self.samples = self._generate_dataset_samples()

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        img, mask = self.samples[idx]

        if self.augment:
            # Random horizontal flip
            if random.random() > 0.5:
                img = np.fliplr(img).copy()
                mask = np.fliplr(mask).copy()
            # Random vertical flip
            if random.random() > 0.5:
                img = np.flipud(img).copy()
                mask = np.flipud(mask).copy()

        # Convert image to (3, H, W) float32 in [0, 1]
        img_tensor = torch.from_numpy(img.transpose(2, 0, 1)).float() / 255.0
        # Convert mask to (H, W) long tensor
        mask_tensor = torch.from_numpy(mask).long()

        return img_tensor, mask_tensor

    def _generate_dataset_samples(self) -> List[Tuple[np.ndarray, np.ndarray]]:
        """Generates pixel-accurate architectural floor plan drawing & ground-truth mask pairs."""
        h, w = self.img_size
        samples = []

        for seed in range(self.num_samples):
            rng = np.random.RandomState(seed + 42)
            img = np.ones((h, w, 3), dtype=np.uint8) * 255
            mask = np.zeros((h, w), dtype=np.int64)

            # Random architectural dimensions
            m = rng.randint(20, 35)
            x1, y1 = m, m
            x2, y2 = w - m, h - m

            # 1. Rooms (Class 5)
            mask[y1+8:y2-8, x1+8:x2-8] = 5

            # 2. Exterior walls (Class 1) - boundary perimeter
            wall_thick = rng.randint(6, 10)
            cv2.rectangle(img, (x1, y1), (x2, y2), (40, 40, 40), wall_thick)
            mask[y1-wall_thick//2:y1+wall_thick//2, x1:x2] = 1
            mask[y2-wall_thick//2:y2+wall_thick//2, x1:x2] = 1
            mask[y1:y2, x1-wall_thick//2:x1+wall_thick//2] = 1
            mask[y1:y2, x2-wall_thick//2:x2+wall_thick//2] = 1

            # 3. Interior partition walls (Class 2)
            split_x = (x1 + x2) // 2 + rng.randint(-20, 20)
            cv2.line(img, (split_x, y1), (split_x, y2), (50, 50, 50), 5)
            mask[y1:y2, split_x-2:split_x+3] = 2

            split_y = (y1 + y2) // 2 + rng.randint(-15, 15)
            cv2.line(img, (x1, split_y), (split_x, split_y), (50, 50, 50), 5)
            mask[split_y-2:split_y+3, x1:split_x] = 2

            # 4. Doors (Class 3) - openings in interior wall and exterior
            door_y = split_y - rng.randint(20, 40)
            cv2.line(img, (split_x, door_y-12), (split_x, door_y+12), (255, 255, 255), 7)
            # Door swing arc
            cv2.ellipse(img, (split_x, door_y-12), (20, 20), 0, 0, 90, (100, 100, 100), 1)
            mask[door_y-12:door_y+12, split_x-3:split_x+4] = 3

            # Exterior entry door
            door_ext_x = (x1 + split_x) // 2
            cv2.line(img, (door_ext_x-12, y2), (door_ext_x+12, y2), (255, 255, 255), wall_thick+2)
            mask[y2-wall_thick//2-1:y2+wall_thick//2+2, door_ext_x-12:door_ext_x+12] = 3

            # 5. Windows (Class 4) - thin double line in exterior wall
            win_x = split_x + rng.randint(25, 45)
            cv2.line(img, (win_x-16, y1), (win_x+16, y1), (255, 255, 255), wall_thick)
            cv2.line(img, (win_x-16, y1), (win_x+16, y1), (120, 120, 120), 2)
            mask[y1-wall_thick//2:y1+wall_thick//2, win_x-16:win_x+16] = 4

            # 6. Column (Class 7)
            col_x, col_y = split_x + 35, y2 - 35
            cv2.rectangle(img, (col_x-6, col_y-6), (col_x+6, col_y+6), (30, 30, 30), -1)
            mask[col_y-6:col_y+7, col_x-6:col_x+7] = 7

            # 7. Stairs (Class 6)
            st_x1, st_y1 = split_x + 10, split_y + 10
            st_x2, st_y2 = st_x1 + 30, st_y1 + 45
            cv2.rectangle(img, (st_x1, st_y1), (st_x2, st_y2), (80, 80, 80), 1)
            for sy in range(st_y1+5, st_y2, 7):
                cv2.line(img, (st_x1, sy), (st_x2, sy), (100, 100, 100), 1)
            mask[st_y1:st_y2, st_x1:st_x2] = 6

            # 8. Background outside boundary
            mask[0:y1, :] = 0
            mask[y2:, :] = 0
            mask[:, 0:x1] = 0
            mask[:, x2:] = 0

            samples.append((img, mask))

        return samples
