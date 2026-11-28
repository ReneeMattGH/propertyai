"""Multi-model services package."""

from .architectural_understanding import (
    ArchitecturalProposal,
    ArchitecturalUnderstandingService,
    ProposalElement,
)
from .base import (
    AbstractModelService,
    ExecutionMetrics,
    ModelMetadata,
    ServiceState,
)
from .drawing_segmentation import (
    ArchitecturalDrawingSegmentationService,
    SegmentedPolygon,
    SegmentationResult,
)
from .geometry_reconstruction import (
    ArchitecturalGeometryEngine,
    GeometryBuildResult,
)
from .ocr_extraction import (
    ArchitecturalOCRExtractionService,
    ExtractedDimension,
)
from .opening_detection import (
    ArchitecturalOpeningDetectionService,
    DetectedOpening,
)
from .scale_calibration import (
    ArchitecturalScaleCalibrationService,
    CalibratedFootprint,
)
from .validation_service import (
    MultiTierValidationService,
    ValidationIssue,
    ValidationReport,
)
from .visual_intelligence import (
    DEFAULT_MATERIALS,
    LightingConfig,
    VisualIntelligenceService,
)

__all__ = [
    "AbstractModelService",
    "ModelMetadata",
    "ExecutionMetrics",
    "ServiceState",
    "ArchitecturalUnderstandingService",
    "ArchitecturalProposal",
    "ProposalElement",
    "ArchitecturalOCRExtractionService",
    "ExtractedDimension",
    "ArchitecturalOpeningDetectionService",
    "DetectedOpening",
    "ArchitecturalDrawingSegmentationService",
    "SegmentationResult",
    "SegmentedPolygon",
    "ArchitecturalGeometryEngine",
    "GeometryBuildResult",
    "VisualIntelligenceService",
    "LightingConfig",
    "DEFAULT_MATERIALS",
    "MultiTierValidationService",
    "ValidationReport",
    "ValidationIssue",
]
