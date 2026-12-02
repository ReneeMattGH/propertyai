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
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .fusion import DocumentClassifier, InformationFusionEngine, UncertaintyDetector, UncertaintyReport
from .memory_manager import GPUMemoryManager
from .orchestrator import ModelOrchestrator
from .representation import (
    Building,
    CBRSerializer,
    ExtractionMethod,
    Project,
    ProvenanceRecord,
    VerificationStatus,
)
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
from .services.scale_calibration import extract_floor_plan_regions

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

    @staticmethod
    def _floor_identity(raw_texts: List[Any], index: int) -> Tuple[str, int, str]:
        compact_texts = [re.sub(r"\s+", "", str(item.text)).casefold() for item in raw_texts]
        labels = (
            (0, "Ground Floor", r"(?:groundfloor|floor00|floor0)(?!\d)"),
            (1, "First Floor", r"(?:firstfloor|floor01|floor1)(?!\d)"),
            (2, "Second Floor", r"(?:secondfloor|floor02|floor2)(?!\d)"),
            (3, "Third Floor", r"(?:thirdfloor|floor03|floor3)(?!\d)"),
        )
        for rank, name, pattern in labels:
            if any(re.search(pattern, text) for text in compact_texts):
                return name, rank, "ocr_floor_label"
        normalized_texts = [text.replace("eloor", "floor") for text in compact_texts]
        for rank, name, pattern in labels:
            if any(re.search(pattern, text) for text in normalized_texts):
                return name, rank, "ocr_floor_label_normalized"
        return f"Floor {index + 1}", index, "inferred_input_order"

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
        import cv2

        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)

        logger.info("Starting Creston Reconstruction Pipeline for %s", project_name)
        if not input_files:
            raise ValueError("At least one input document is required")
        logger.info("[Step 1/10] Ingesting %d documents", len(input_files))

        classified_docs = DocumentClassifier.classify_bundle(input_files)
        floor_docs = [document for document in classified_docs if document.category.value == "FLOOR_PLAN"]
        if not floor_docs:
            floor_docs = classified_docs[:1]

        region_specs = []
        for document in floor_docs:
            image_path = Path(document.file_path)
            if not image_path.exists():
                raise ValueError(f"The floor plan is missing or unreadable: {image_path}")
            raster_path = image_path
            if image_path.suffix.lower() == ".pdf":
                from improved_floor_plan_parser import ImprovedFloorPlanParser

                raster_path = Path(
                    ImprovedFloorPlanParser._rasterize_pdf(
                        image_path,
                        out_path / f"{image_path.stem}_page1.png",
                    )
                )
            image = cv2.imread(str(raster_path))
            if image is None:
                raise ValueError(f"The floor plan is missing or unreadable: {image_path}")
            for region_image, crop_px in extract_floor_plan_regions(image):
                region_specs.append((image_path, region_image, crop_px))

        if len(region_specs) > 1 and client_confirmed_dimensions:
            raise ValueError("Client-confirmed dimensions must be scoped to one floor; multi-floor input is ambiguous")

        reconstructed = []
        for index, (image_path, region_image, crop_px) in enumerate(region_specs):
            logger.info("[Step 2/10] Classifying floor region %d/%d", index + 1, len(region_specs))
            floor_out = out_path if len(region_specs) == 1 else out_path / f"floor_{index + 1:02d}"
            floor_out.mkdir(parents=True, exist_ok=True)
            source_doc = str(image_path)

            logger.info("[Step 3/10] Executing AI model inference for %s", image_path.name)
            vlm_proposal = self.orchestrator.execute_service(
                "architectural_understanding",
                region_image,
                {"doc_type_hint": "floor_plan"},
            )
            segmentation_res = self.orchestrator.execute_service(
                "drawing_segmentation",
                region_image,
                source_doc=source_doc,
            )
            ocr_dimensions = self.orchestrator.execute_service(
                "ocr_extraction",
                region_image,
                scale_pixels_per_metre=scale_pixels_per_metre,
                source_doc=source_doc,
            )
            raw_texts = list(self.ocr_service.last_raw_texts)

            calibrated_footprint = self.orchestrator.execute_service(
                "scale_calibration",
                region_image,
                client_confirmed_dimensions=client_confirmed_dimensions if len(region_specs) == 1 else None,
                ocr_dimensions=ocr_dimensions,
                provided_scale_ppm=scale_pixels_per_metre,
                segmentation_polygons=segmentation_res.polygons,
                source_doc=source_doc,
                visualization_path=floor_out / "calibrated_footprint.png",
            )
            effective_scale = (
                calibrated_footprint.calibrated_ppm
                if calibrated_footprint and getattr(calibrated_footprint, "calibrated_ppm", 0) > 0
                else scale_pixels_per_metre
            )
            detected_openings = self.orchestrator.execute_service(
                "opening_detection",
                region_image,
                scale_pixels_per_metre=effective_scale,
                source_doc=source_doc,
                visualization_path=floor_out / "detected_openings.png",
            )

            logger.info("[Step 4/10] Fusing multi-source observations into CBR")
            fusion_engine = InformationFusionEngine(project_id=project_id, project_name=project_name)
            floor_project = fusion_engine.fuse(
                proposal=vlm_proposal,
                dimensions=ocr_dimensions,
                polygons=segmentation_res.polygons,
                scale_pixels_per_metre=effective_scale,
                source_doc=source_doc,
                client_confirmed_dimensions=client_confirmed_dimensions if len(region_specs) == 1 else None,
                detected_openings=detected_openings,
                image_input=region_image,
                calibrated_footprint=calibrated_footprint,
                ocr_annotations=raw_texts,
                source_crop_px=crop_px,
            )
            storey = next(iter(next(iter(floor_project.buildings.values())).storeys.values()))
            floor_name, floor_rank, label_source = self._floor_identity(raw_texts, index)
            reconstructed.append({
                "project": floor_project,
                "storey": storey,
                "floor_name": floor_name,
                "floor_rank": floor_rank,
                "input_index": index,
                "label_source": label_source,
                "source_document": source_doc,
                "crop_px": crop_px,
                "calibration": calibrated_footprint,
            })

        reconstructed.sort(key=lambda item: (item["floor_rank"], item["input_index"]))
        if len(reconstructed) == 1:
            project = reconstructed[0]["project"]
            storey = reconstructed[0]["storey"]
            storey.id = "storey_01"
            storey.name = reconstructed[0]["floor_name"]
        else:
            project = Project(id=project_id, name=project_name)
            building = Building(id="bldg_01", name="Main Building")
            elevation = 0.0
            for index, item in enumerate(reconstructed, start=1):
                storey = item["storey"]
                storey.id = f"storey_{index:02d}"
                storey.name = item["floor_name"]
                storey.elevation = elevation
                storey.height = max(
                    (room.ceiling_height for room in storey.rooms.values()),
                    default=2.80,
                )
                elevation += storey.height
                building.storeys[storey.id] = storey
            building.calculate_total_area()
            project.buildings[building.id] = building

        calibration_records = []
        for item in reconstructed:
            storey = item["storey"]
            label_confidence = {
                "ocr_floor_label": 0.75,
                "ocr_floor_label_normalized": 0.65,
            }.get(item["label_source"], 0.40)
            storey.provenance = ProvenanceRecord(
                status=VerificationStatus.AI_INFERRED,
                method=ExtractionMethod.GEOMETRIC_INFERENCE,
                source_document=item["source_document"],
                confidence=label_confidence,
                notes=(
                    f"Floor region crop {list(item['crop_px'])}; floor label from {item['label_source']}; "
                    "storey elevation is inferred from ordered floor heights"
                ),
            )
            calibration_records.append({
                "storey_id": storey.id,
                "storey_name": storey.name,
                "source_document": item["source_document"],
                "crop_px": list(item["crop_px"]),
                **item["calibration"].to_dict(),
            })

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
            "floor_region_count": len(reconstructed),
            "calibrated_footprint": calibration_records[0] if len(calibration_records) == 1 else None,
            "calibrated_footprints": calibration_records,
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
