"""GPU Memory Manager and Hardware Adaptation for Creston Multi-Model Architecture.

Designed specifically for consumer/laptop GPUs (such as NVIDIA GeForce RTX 4050 6GB):
- Enforces strict VRAM budget (4.5 GB default safe threshold on 6GB hardware).
- Provides sequential GPU execution locks to prevent concurrent out-of-memory (OOM) crashes.
- Manages on-demand model loading, explicit eviction, CUDA cache clearing, and garbage collection.
- Seamlessly falls back to CPU execution when CUDA is unavailable or memory budget is exhausted.
"""

from __future__ import annotations
import gc
import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Generator, Optional

logger = logging.getLogger("multi_model.memory_manager")

try:
    import torch
    HAS_TORCH = True
except ImportError:
    torch = None
    HAS_TORCH = False


@dataclass
class MemorySnapshot:
    total_mb: float
    allocated_mb: float
    reserved_mb: float
    free_mb: float
    device_name: str


class GPUMemoryManager:
    """Manages GPU resources, sequential execution, and CPU fallback."""

    def __init__(self, max_vram_mb: float = 4600.0, enforce_sequential: bool = True) -> None:
        self.max_vram_mb = max_vram_mb
        self.enforce_sequential = enforce_sequential
        self._lock = threading.Lock()
        self._cuda_available = HAS_TORCH and torch.cuda.is_available()

        if self._cuda_available:
            try:
                device_props = torch.cuda.get_device_properties(0)
                self.device_name = device_props.name
                self.total_device_vram_mb = device_props.total_memory / (1024 * 1024)
                logger.info(
                    "CUDA available on %s (Total VRAM: %.1f MB, Budget: %.1f MB)",
                    self.device_name,
                    self.total_device_vram_mb,
                    self.max_vram_mb,
                )
            except Exception as e:
                logger.warning("Error querying CUDA device properties: %s", e)
                self.device_name = "CPU (Fallback)"
                self.total_device_vram_mb = 0.0
                self._cuda_available = False
        else:
            self.device_name = "CPU"
            self.total_device_vram_mb = 0.0
            logger.info("CUDA not available. GPU Memory Manager operating in CPU-only mode.")

    @property
    def is_cuda_available(self) -> bool:
        return self._cuda_available

    def get_memory_snapshot(self) -> MemorySnapshot:
        """Query current GPU VRAM utilization."""
        if not self._cuda_available:
            return MemorySnapshot(
                total_mb=0.0,
                allocated_mb=0.0,
                reserved_mb=0.0,
                free_mb=0.0,
                device_name=self.device_name,
            )

        allocated = torch.cuda.memory_allocated(0) / (1024 * 1024)
        reserved = torch.cuda.memory_reserved(0) / (1024 * 1024)
        free = max(0.0, self.total_device_vram_mb - reserved)

        return MemorySnapshot(
            total_mb=self.total_device_vram_mb,
            allocated_mb=allocated,
            reserved_mb=reserved,
            free_mb=free,
            device_name=self.device_name,
        )

    def can_allocate_vram(self, required_mb: float) -> bool:
        """Check if required VRAM fits within safe budget."""
        if not self._cuda_available:
            return False

        snapshot = self.get_memory_snapshot()
        estimated_after = snapshot.reserved_mb + required_mb
        return estimated_after <= self.max_vram_mb

    def select_device_for_model(self, required_vram_mb: float, prefer_gpu: bool = True) -> str:
        """Determine whether model should run on 'cuda' or 'cpu'."""
        if not prefer_gpu or not self._cuda_available:
            return "cpu"

        if self.can_allocate_vram(required_vram_mb):
            return "cuda"

        # Attempt garbage collection and cache clear to reclaim space
        self.reclaim_memory()
        if self.can_allocate_vram(required_vram_mb):
            return "cuda"

        logger.warning(
            "VRAM budget exceeded (needed %.1f MB). Falling back to CPU.",
            required_vram_mb,
        )
        return "cpu"

    def reclaim_memory(self) -> None:
        """Evict cached tensors and run garbage collection."""
        gc.collect()
        if self._cuda_available:
            try:
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
            except Exception as e:
                logger.warning("Error clearing CUDA cache: %s", e)

    @contextmanager
    def execution_scope(self, model_name: str, required_vram_mb: float = 0.0) -> Generator[str, None, None]:
        """Context manager enforcing sequential GPU execution and memory cleanup."""
        acquired = False
        if self.enforce_sequential:
            acquired = self._lock.acquire(timeout=60.0)
            if not acquired:
                logger.warning("Lock acquisition timed out for %s. Continuing...", model_name)

        device = self.select_device_for_model(required_vram_mb)
        logger.debug("Executing %s on device: %s", model_name, device)

        try:
            yield device
        finally:
            self.reclaim_memory()
            if acquired:
                self._lock.release()
