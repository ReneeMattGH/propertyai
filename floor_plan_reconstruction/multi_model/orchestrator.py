"""Model Orchestrator for managing multi-model lifecycle, scheduling, and telemetry."""

from __future__ import annotations
import logging
import time
from typing import Any, Dict, List, Optional

from .memory_manager import GPUMemoryManager
from .services.base import AbstractModelService, ExecutionMetrics, ModelMetadata, ServiceState

logger = logging.getLogger("multi_model.orchestrator")


class ModelOrchestrator:
    """Coordinates registration, memory-safe execution, and telemetry for all model services."""

    def __init__(self, memory_manager: Optional[GPUMemoryManager] = None) -> None:
        self.memory_manager = memory_manager or GPUMemoryManager()
        self._services: Dict[str, AbstractModelService] = {}
        self._telemetry: List[ExecutionMetrics] = []

    def register_service(self, service: AbstractModelService) -> None:
        """Register a model service with the orchestrator."""
        name = service.metadata.name
        self._services[name] = service
        logger.info("Registered model service: %s (%s)", name, service.metadata.version)

    def get_service(self, name: str) -> Optional[AbstractModelService]:
        return self._services.get(name)

    def list_services(self) -> Dict[str, Dict[str, Any]]:
        return {
            name: {
                "version": s.metadata.version,
                "state": s.metadata.state.value,
                "active_device": s.metadata.active_device,
                "estimated_vram_mb": s.metadata.estimated_vram_mb,
            }
            for name, s in self._services.items()
        }

    def execute_service(self, service_name: str, *args, **kwargs) -> Any:
        """Executes a model service within the GPU memory manager scope."""
        service = self._services.get(service_name)
        if not service:
            raise KeyError(f"Service '{service_name}' is not registered.")

        start_time = time.perf_counter()
        required_vram = service.metadata.estimated_vram_mb

        with self.memory_manager.execution_scope(service_name, required_vram) as device:
            # Load service on designated device if not already loaded there
            if service.metadata.active_device != device or service.metadata.state != ServiceState.LOADED:
                service.load(device=device)
            service.metadata.state = ServiceState.BUSY

            snap_before = self.memory_manager.get_memory_snapshot()
            error_msg: Optional[str] = None
            success = True
            result = None

            try:
                result = service.execute(*args, **kwargs)
                service.metadata.state = ServiceState.LOADED
            except Exception as e:
                success = False
                error_msg = str(e)
                service.metadata.state = ServiceState.ERROR
                logger.error("Execution failed for %s: %s", service_name, e, exc_info=True)
                raise
            finally:
                duration = time.perf_counter() - start_time
                snap_after = self.memory_manager.get_memory_snapshot()
                peak_vram = max(0.0, snap_after.allocated_mb - snap_before.allocated_mb)

                metrics = ExecutionMetrics(
                    service_name=service_name,
                    duration_seconds=duration,
                    device_used=device,
                    peak_vram_mb=peak_vram,
                    success=success,
                    error_message=error_msg,
                )
                self._telemetry.append(metrics)

            return result

    def get_telemetry(self) -> List[Dict[str, Any]]:
        return [m.to_dict() for m in self._telemetry]

    def health_check(self) -> Dict[str, Any]:
        """Perform comprehensive health check across all registered services and memory manager."""
        service_statuses = {}
        for name, service in self._services.items():
            try:
                service_statuses[name] = service.health_check()
            except Exception as e:
                service_statuses[name] = {"status": "unhealthy", "error": str(e)}

        return {
            "orchestrator_status": "healthy",
            "memory_snapshot": self.memory_manager.get_memory_snapshot().__dict__,
            "registered_services": service_statuses,
            "total_telemetry_records": len(self._telemetry),
        }
