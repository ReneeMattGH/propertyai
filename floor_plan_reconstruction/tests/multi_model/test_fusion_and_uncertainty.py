"""Tests for Document Classification, Information Fusion, and Uncertainty Detection."""

import pytest
from multi_model.fusion import (
    ClassifiedDocument,
    DocumentCategory,
    DocumentClassifier,
    InformationFusionEngine,
    UncertaintyDetector,
)
from multi_model.representation import VerificationStatus
from multi_model.services.architectural_understanding import (
    ArchitecturalProposal,
    ProposalElement,
)
from multi_model.services.drawing_segmentation import SegmentedPolygon
from multi_model.services.ocr_extraction import ExtractedDimension


def test_document_classification():
    """Verify document category classifier on multi-document inputs."""
    docs = DocumentClassifier.classify_bundle([
        "ground_floor_plan.png",
        "North_Elevation.pdf",
        "building_section_AA.jpg",
        "window_schedule.csv",
    ])
    assert docs[0].category == DocumentCategory.FLOOR_PLAN
    assert docs[1].category == DocumentCategory.ELEVATION
    assert docs[2].category == DocumentCategory.SECTION
    assert docs[3].category == DocumentCategory.SCHEDULE


def test_information_fusion_and_conflict_detection():
    """Verify multi-modal fusion and conflict tagging when OCR differs from geometry."""
    fusion = InformationFusionEngine(project_id="proj_fusion", project_name="Fusion Test")

    # Synthetic proposal
    proposal = ArchitecturalProposal(
        document_type="floor_plan",
        confidence=0.9,
        elements=[
            ProposalElement(
                element_type="room",
                label="Living Room",
                confidence=0.92,
                bbox_or_polygon=[(0, 0), (6, 0), (6, 4), (0, 4)],
                properties={"room_type": "living_room"},
            )
        ],
        ceiling_height_hint=2.80,
    )

    # OCR dimension that conflicts with wall length:
    # Wall length is 6.0m, but OCR says 8.0m (33% discrepancy)
    conflicting_dim = ExtractedDimension(
        raw_text="8.00m",
        value_metres=8.0,
        unit_detected="m",
        confidence=0.95,
        bbox=[(0, 0), (1, 0), (1, 1), (0, 1)],
        associated_wall_id="wall_001",
        association_confidence=0.9,
    )

    room_polygon = SegmentedPolygon(
        class_id=5,
        class_name="room",
        confidence=0.95,
        polygon=[(0, 0), (600, 0), (600, 400), (0, 400)],
        area_pixels=240000.0,
    )
    project = fusion.fuse(
        proposal=proposal,
        dimensions=[conflicting_dim],
        polygons=[room_polygon],
        scale_pixels_per_metre=100.0,
    )

    storey = project.buildings["bldg_01"].storeys["storey_01"]
    assert len(storey.rooms) == 1
    assert len(storey.walls) >= 4

    # Check that wall_001 has CONFLICTING status
    wall_1 = storey.walls["wall_001"]
    assert wall_1.provenance.status == VerificationStatus.CONFLICTING
    assert 8.0 in wall_1.provenance.conflicting_values


def test_uncertainty_detector_generates_questionnaire():
    """Verify scanning for conflicts and generating clarification questions."""
    fusion = InformationFusionEngine(project_id="proj_unc", project_name="Uncertainty Test")

    proposal = ArchitecturalProposal(
        document_type="floor_plan",
        confidence=0.9,
        elements=[
            ProposalElement(
                element_type="room",
                label="Room 1",  # Unlabelled room
                confidence=0.8,
                bbox_or_polygon=[(0, 0), (5, 0), (5, 4), (0, 4)],
                properties={"room_type": "general"},
            )
        ],
    )

    conflicting_dim = ExtractedDimension(
        raw_text="7.50m",
        value_metres=7.5,
        unit_detected="m",
        confidence=0.95,
        bbox=[(0, 0), (1, 0), (1, 1), (0, 1)],
        associated_wall_id="wall_001",
        association_confidence=0.9,
    )

    room_polygon = SegmentedPolygon(
        class_id=5,
        class_name="room",
        confidence=0.95,
        polygon=[(0, 0), (500, 0), (500, 400), (0, 400)],
        area_pixels=200000.0,
    )
    project = fusion.fuse(proposal=proposal, dimensions=[conflicting_dim], polygons=[room_polygon])
    report = UncertaintyDetector.scan_project(project)

    assert report.total_uncertainties > 0
    assert report.high_priority_count >= 1

    conflict_q = next((q for q in report.questions if q.category == "dimension_conflict"), None)
    assert conflict_q is not None
    assert conflict_q.priority == "HIGH"
    assert "conflicting dimensions" in conflict_q.prompt


def test_fusion_rejects_missing_room_geometry():
    fusion = InformationFusionEngine()
    with pytest.raises(ValueError, match="No authentic room boundaries"):
        fusion.fuse()
