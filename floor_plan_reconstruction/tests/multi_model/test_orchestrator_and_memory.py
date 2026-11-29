"""Tests for GPUMemoryManager and ModelOrchestrator."""

import pytest
from multi_model.memory_manager import GPUMemoryManager
from multi_model.orchestrator import ModelOrchestrator
from multi_model.services.base import AbstractModelService, ModelMetadata, ServiceState


class DummyService(AbstractModelService):
    def __init__(self, name: str = "dummy", vram_mb: float = 100.0) -> None:
        super().__init__(
            ModelMetadata(
                name=name,
                version="1.0.0",
                description="Dummy service for test verification",
                estimated_vram_mb=vram_mb,
            )
        )
        self.executed = False
        self.load_count = 0

    def initialize(self) -> bool:
        self.metadata.state = ServiceState.READY
        return True

    def load(self, device: str = "cpu") -> bool:
        self.metadata.active_device = device
        self.metadata.state = ServiceState.LOADED
        self.load_count += 1
        return True

    def unload(self) -> bool:
        self.metadata.state = ServiceState.UNLOADED
        return True

    def execute(self, val: int = 10) -> int:
        self.executed = True
        return val * 2

    def health_check(self) -> dict:
        return {"status": "healthy"}


def test_gpu_memory_manager_budget_and_scope():
    """Verify memory manager snapshot, device selection, and scope cleanup."""
    mgr = GPUMemoryManager(max_vram_mb=4500.0)
    snap = mgr.get_memory_snapshot()
    assert snap.device_name is not None

    # Sequential execution scope
    with mgr.execution_scope("test_model", required_vram_mb=500.0) as device:
        assert device in ("cpu", "cuda")


def test_model_orchestrator_lifecycle_and_telemetry():
    """Verify service registration, execution, telemetry capture, and health check."""
    mgr = GPUMemoryManager(max_vram_mb=4500.0)
    orchestrator = ModelOrchestrator(mgr)

    dummy = DummyService(name="test_worker", vram_mb=200.0)
    dummy.initialize()
    orchestrator.register_service(dummy)

    # Check listing
    services = orchestrator.list_services()
    assert "test_worker" in services
    assert services["test_worker"]["version"] == "1.0.0"

    # Execute service
    result = orchestrator.execute_service("test_worker", val=15)
    assert result == 30
    assert dummy.executed is True
    assert dummy.metadata.state == ServiceState.LOADED
    assert dummy.load_count == 1

    assert orchestrator.execute_service("test_worker", val=5) == 10
    assert dummy.load_count == 1

    # Check telemetry
    telemetry = orchestrator.get_telemetry()
    assert len(telemetry) == 2
    assert telemetry[0]["service_name"] == "test_worker"
    assert telemetry[0]["success"] is True
    assert telemetry[0]["duration_seconds"] >= 0.0

    # Health check
    health = orchestrator.health_check()
    assert health["orchestrator_status"] == "healthy"
    assert health["registered_services"]["test_worker"]["status"] == "healthy"
