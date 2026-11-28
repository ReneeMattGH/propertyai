"""Base abstraction and lifecycle contracts for all multi-model AI services."""

from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional


class ServiceState(str, Enum):
    UNINITIALIZED = "UNINITIALIZED"
    READY = "READY"
    LOADED = "LOADED"
    BUSY = "BUSY"
    ERROR = "ERROR"
    UNLOADED = "UNLOADED"


@dataclass
class ModelMetadata:
    name: str
    version: str
    description: str
    target_hardware: str = "rtx_4050_or_cpu"
    estimated_vram_mb: float = 500.0
    is_local: bool = True
    active_device: str = "cpu"
    state: ServiceState = ServiceState.UNINITIALIZED


@dataclass
class ExecutionMetrics:
    service_name: str
    duration_seconds: float = 0.0
    device_used: str = "cpu"
    peak_vram_mb: float = 0.0
    success: bool = True
    error_message: Optional[str] = None
    executed_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "service_name": self.service_name,
            "duration_seconds": round(self.duration_seconds, 4),
            "device_used": self.device_used,
            "peak_vram_mb": round(self.peak_vram_mb, 2),
            "success": self.success,
            "error_message": self.error_message,
            "executed_at": self.executed_at,
        }


class AbstractModelService(ABC):
    """Abstract base class for all AI and geometry model services."""

    def __init__(self, metadata: ModelMetadata) -> None:
        self.metadata = metadata

    @abstractmethod
    def initialize(self) -> bool:
        """One-time environment and configuration setup."""
        pass

    @abstractmethod
    def load(self, device: str = "cpu") -> bool:
        """Load weights or computation pipelines into memory/device."""
        pass

    @abstractmethod
    def unload(self) -> bool:
        """Evict weights from GPU/RAM to free memory."""
        pass

    @abstractmethod
    def execute(self, *args, **kwargs) -> Any:
        """Run service inference/computation."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Verify service operational readiness."""
        pass
