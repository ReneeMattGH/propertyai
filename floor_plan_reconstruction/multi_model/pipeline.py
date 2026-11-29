"""Production-Oriented 10-Step Multi-Model Reconstruction Pipeline for Creston Labs.

10 Steps:
1. Ingestion: Multi-document ingestion (floor plans, elevations, sections, photos).
2. Classification: Document category classification.
3. Model Inference: Sequential GPU-safe extraction (Model 01 VLM, Model 02 OCR, Model 03 Segmentation).
4. Information Fusion: Multi-source consensus and conflict tagging.
5. Uncertainty Detection: Surface missing properties and generate client questionnaire.
6. Validated CBR: Canonical Creston Building Representation.
7. Deterministic Geometry: Parametric 3D mesh building (walls, openings, slabs).
8. Visual Processing: PBR material assignment, lighting, and deterministic furniture.
9. Multi-Tier Validation: Dimensional, topological, manifold, and clearance validation.
10. Interactive 3D GLB & Scene Export: Watertight GLB, CBR JSON, and validation reports.
"""

from __future__ import annotations
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .fusion import DocumentClassifier, InformationFusionEngine, UncertaintyDetector, UncertaintyReport
from .memory_manager import GPUMemoryManager
from .orchestrator import ModelOrchestrator
from .representation import CBRSerializer, Project
from .services import (
    ArchitecturalGeometryEngine,
    ArchitecturalOCRExtractionService,
    ArchitecturalOpeningDetectionService,
    ArchitecturalScaleCalibrationService,
    ArchitecturalUnderstandingService,
    ArchitecturalDrawingSegmentationService,
    MultiTierValidationService,
    ValidationReport,
    VisualIntelligenceService,
)

logger = logging.getLogger("multi_model.pipeline")


@dataclass
class PipelineResult:
    project: Project
    glb_path: Optional[str]
    cbr_json_path: Optional[str]
    uncertainty_report: UncertaintyReport
    validation_report: ValidationReport
    execution_metrics: List[Dict[str, Any]]
    success: bool
    summary: Dict[str, Any] = field(default_factory=dict)


class CrestonReconstructionPipeline:
    """Unified 10-step multi-model reconstruction pipeline."""

    def __init__(self, memory_manager: Optional[GPUMemoryManager] = None) -> None:
        self.memory_manager = memory_manager or GPUMemoryManager()
        self.orchestrator = ModelOrchestrator(self.memory_manager)

        # Initialize all model services
        self.vlm_service = ArchitecturalUnderstandingService()
        self.ocr_service = ArchitecturalOCRExtractionService()
        self.segmentation_service = ArchitecturalDrawingSegmentationService()
        self.opening_service = ArchitecturalOpeningDetectionService()
        self.scale_service = ArchitecturalScaleCalibrationService()
        self.geometry_service = ArchitecturalGeometryEngine()
        self.visual_service = VisualIntelligenceService()
        self.validation_service = MultiTierValidationService()

        # Register services
        for svc in [
            self.vlm_service,
            self.ocr_service,
            self.segmentation_service,
            self.opening_service,
            self.scale_service,
            self.geometry_service,
            self.visual_service,
            self.validation_service,
        ]:
            svc.initialize()
            self.orchestrator.register_service(svc)

    def run(
        self,
        input_files: List[str | Path],
        output_dir: str | Path,
        project_id: str = "proj_01",
        project_name: str = "Creston Reconstruction",
        scale_pixels_per_metre: float = 100.0,
        client_confirmed_dimensions: Optional[Dict[str, float]] = None,
    ) -> PipelineResult:
        """Execute the 10-step multi-model pipeline."""
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)

        logger.info("Starting Creston Reconstruction Pipeline for %s", project_name)

        # Step 1: Ingestion
        if not input_files:
            raise ValueError("At least one input document is required")
        logger.info("[Step 1/10] Ingesting %d documents", len(input_files))

        # Step 2: Classification
        logger.info("[Step 2/10] Classifying input documents")
        classified_docs = DocumentClassifier.classify_bundle(input_files)

        primary_floor_plan = next(
            (d for d in classified_docs if d.category.value == "FLOOR_PLAN"),
            classified_docs[0] if classified_docs else None,
        )

        import cv2

        real_img = None
        if primary_floor_plan and Path(primary_floor_plan.file_path).exists():
            real_img = cv2.imread(str(primary_floor_plan.file_path))
        if real_img is None:
            raise ValueError("The primary floor plan is missing or unreadable")

        # Step 3: Model Inference (Sequential & Safe)
        logger.info("[Step 3/10] Executing AI model inference")
        vlm_proposal = self.orchestrator.execute_service(
            "architectural_understanding",
            real_img,
            {"doc_type_hint": "floor_plan"},
        )

        segmentation_res = self.orchestrator.execute_service(
            "drawing_segmentation",
            real_img,
            source_doc=primary_floor_plan.file_path if primary_floor_plan else "default_plan",
        )

        ocr_dimensions = self.orchestrator.execute_service(
            "ocr_extraction",
            real_img if primary_floor_plan is None else primary_floor_plan.file_path,
            scale_pixels_per_metre=scale_pixels_per_metre,
            source_doc=primary_floor_plan.file_path if primary_floor_plan else "default_plan",
        )

        # Gate 4: External Wall Perimeter & Footprint Scale Calibration
        calibrated_footprint = self.orchestrator.execute_service(
            "scale_calibration",
            real_img,
            client_confirmed_dimensions=client_confirmed_dimensions,
            ocr_dimensions=ocr_dimensions,
            provided_scale_ppm=scale_pixels_per_metre,
            segmentation_polygons=segmentation_res.polygons,
            source_doc=primary_floor_plan.file_path if primary_floor_plan else "default_plan",
            visualization_path=out_path / "calibrated_footprint.png",
        )
        effective_scale = (
            calibrated_footprint.calibrated_ppm
            if (calibrated_footprint and getattr(calibrated_footprint, "calibrated_ppm", 0) > 0)
            else scale_pixels_per_metre
        )

        detected_openings = self.orchestrator.execute_service(
            "opening_detection",
            real_img,
            scale_pixels_per_metre=effective_scale,
            source_doc=primary_floor_plan.file_path if primary_floor_plan else "default_plan",
            visualization_path=out_path / "detected_openings.png",
        )

        # Step 4: Information Fusion
        logger.info("[Step 4/10] Fusing multi-source observations into CBR")
        fusion_engine = InformationFusionEngine(project_id=project_id, project_name=project_name)
        project = fusion_engine.fuse(
            proposal=vlm_proposal,
            dimensions=ocr_dimensions,
            polygons=segmentation_res.polygons,
            scale_pixels_per_metre=effective_scale,
            source_doc=primary_floor_plan.file_path if primary_floor_plan else "default_plan",
            client_confirmed_dimensions=client_confirmed_dimensions,
            detected_openings=detected_openings,
            image_input=real_img,
            calibrated_footprint=calibrated_footprint,
        )

        # Step 5: Uncertainty Detection
        logger.info("[Step 5/10] Scanning project for uncertainties and conflicts")
        uncertainty_report = UncertaintyDetector.scan_project(project)

        # Step 6: Validated Canonical Project CBR
        logger.info("[Step 6/10] Serializing canonical CBR representation")
        cbr_file = out_path / "project_cbr.json"
        CBRSerializer.to_file(project, cbr_file)

        # Step 7: Deterministic Geometry Construction
        logger.info("[Step 7/10] Building deterministic 3D geometry")
        glb_file = out_path / "scene.glb"
        geom_result = self.orchestrator.execute_service(
            "geometry_reconstruction",
            project,
            output_path=glb_file,
        )

        # Step 8: Visual Processing & Materials & Lighting & Furniture
        logger.info("[Step 8/10] Applying PBR materials, lighting, and furniture")
        self.orchestrator.execute_service("visual_intelligence", project)

        # Step 9: Multi-Tier Validation
        logger.info("[Step 9/10] Performing multi-tiered validation")
        validation_report = self.orchestrator.execute_service(
            "validation_service",
            project,
            scene=geom_result.scene,
        )

        # Step 10: Interactive 3D GLB & Scene Package Export
        logger.info("[Step 10/10] Exporting final scene package")
        with open(out_path / "uncertainty_report.json", "w", encoding="utf-8") as f:
            json.dump(uncertainty_report.to_dict(), f, indent=2)

        with open(out_path / "validation_report.json", "w", encoding="utf-8") as f:
            json.dump(validation_report.to_dict(), f, indent=2)

        summary = {
            "project_id": project.id,
            "project_name": project.name,
            "buildings": len(project.buildings),
            "storeys": sum(len(b.storeys) for b in project.buildings.values()),
            "rooms": sum(len(s.rooms) for b in project.buildings.values() for s in b.storeys.values()),
            "walls": sum(len(s.walls) for b in project.buildings.values() for s in b.storeys.values()),
            "doors": sum(len(s.doors) for b in project.buildings.values() for s in b.storeys.values()),
            "windows": sum(len(s.windows) for b in project.buildings.values() for s in b.storeys.values()),
            "furniture": sum(len(s.furniture) for b in project.buildings.values() for s in b.storeys.values()),
            "materials": len(project.materials),
            "is_valid": validation_report.is_valid,
            "uncertainties": uncertainty_report.total_uncertainties,
            "glb_exported": glb_file.exists(),
            "calibrated_footprint": calibrated_footprint.to_dict() if calibrated_footprint else None,
        }

        logger.info("Reconstruction pipeline complete. Valid: %s", validation_report.is_valid)

        return PipelineResult(
            project=project,
            glb_path=str(glb_file) if glb_file.exists() else None,
            cbr_json_path=str(cbr_file) if cbr_file.exists() else None,
            uncertainty_report=uncertainty_report,
            validation_report=validation_report,
            execution_metrics=self.orchestrator.get_telemetry(),
            success=validation_report.is_valid,
            summary=summary,
        )
