"""Tests for AI and Geometry Model Services (Models 01-06)."""

from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from multi_model.representation import Project, Room, Vector2D, Wall, VerificationStatus
from multi_model.fusion.information_fusion import InformationFusionEngine
from multi_model.services import (
    ArchitecturalGeometryEngine,
    ArchitecturalOCRExtractionService,
    ArchitecturalUnderstandingService,
    ArchitecturalDrawingSegmentationService,
    ArchitecturalScaleCalibrationService,
    MultiTierValidationService,
    VisualIntelligenceService,
)
from multi_model.services.ocr_extraction import RawOCRText


def test_model_01_architectural_understanding():
    """Verify VLM proposal generation and element typing."""
    svc = ArchitecturalUnderstandingService()
    svc.initialize()
    svc.load("cpu")

    img = np.ones((800, 800, 3), dtype=np.uint8) * 255
    proposal = svc.execute(img, {"doc_type_hint": "floor_plan"})

    assert proposal.document_type == "floor_plan"
    assert proposal.confidence <= 0.5
    assert proposal.elements == []
    assert proposal.detected_scale_hint is None
    assert proposal.ceiling_height_hint is None

    svc.unload()


def test_model_02_ocr_extraction_and_topological_association(monkeypatch):
    """Verify dimension normalization and collinear spatial association to walls."""
    svc = ArchitecturalOCRExtractionService()
    svc.initialize()

    val, unit = svc.normalize_dimension("5.00m")
    assert val == 5.0 and unit == "m"

    val_mm, unit_mm = svc.normalize_dimension("3500mm")
    assert val_mm == 3.5 and unit_mm == "mm"

    val_imp, unit_imp = svc.normalize_dimension("10' 6\"")
    assert val_imp == pytest.approx(3.20, abs=0.01)
    assert svc.normalize_dimension_pair("15.0 m  10.2 m") == (15.0, "m", 10.2, "m")
    assert svc.normalize_dimension_pair("15.0m10.2m") == (15.0, "m", 10.2, "m")
    imperial_pair = svc.normalize_dimension_pair(":50'x40'")
    assert imperial_pair is not None
    assert imperial_pair[0] == pytest.approx(15.24)
    assert imperial_pair[2] == pytest.approx(12.192)
    assert svc.normalize_dimension_pair("50'x40") == imperial_pair
    assert svc.normalize_dimension_pair("PLOT SIZE : 50' x 40'") == imperial_pair
    assert svc.normalize_dimension_pair("Overall 12.0 m x 9.0 m") == (12.0, "m", 9.0, "m")
    assert svc.normalize_dimension_pair("10' 6\"") is None

    wall1 = Wall(id="wall_01", start=Vector2D(0.0, 0.0), end=Vector2D(5.0, 0.0))
    wall2 = Wall(id="wall_02", start=Vector2D(5.0, 0.0), end=Vector2D(5.0, 4.0))
    monkeypatch.setattr(
        svc,
        "_detect_text_boxes",
        lambda _: [RawOCRText("5.00m", 0.96, [(250, 20), (310, 20), (310, 35), (250, 35)])],
    )

    results = svc.execute(
        image_input=np.ones((100, 400, 3), dtype=np.uint8) * 255,
        candidate_walls=[wall1, wall2],
        scale_pixels_per_metre=100.0,
    )

    dim_5m = next((d for d in results if d.value_metres == 5.0), None)
    assert dim_5m is not None
    assert dim_5m.associated_wall_id == "wall_01"
    assert dim_5m.association_confidence > 0.5

    unloaded = ArchitecturalOCRExtractionService()
    unloaded.initialize()
    with pytest.raises(RuntimeError, match="PaddleOCR is not loaded"):
        unloaded.execute(np.ones((10, 10, 3), dtype=np.uint8) * 255)


def test_ocr_rejects_low_confidence_bare_numbers(monkeypatch):
    svc = ArchitecturalOCRExtractionService()
    svc.initialize()
    monkeypatch.setattr(
        svc,
        "_detect_text_boxes",
        lambda _: [
            RawOCRText("8", 0.259, [(10, 10), (30, 10), (30, 30), (10, 30)]),
            RawOCRText("12m", 0.99, [(50, 10), (90, 10), (90, 30), (50, 30)]),
        ],
    )

    dimensions = svc.execute(np.ones((100, 200, 3), dtype=np.uint8) * 255)

    assert [dim.raw_text for dim in dimensions] == ["12m"]


def test_model_03_drawing_segmentation():
    """Verify probability mask generation, polygonization, and IoU calculation."""
    svc = ArchitecturalDrawingSegmentationService()
    svc.initialize()
    svc.load("cpu")

    plan_path = Path(__file__).resolve().parents[2] / "benchmark" / "plans" / "plan_10_commercial_office.png"
    res = svc.execute(cv2.imread(str(plan_path)))

    assert "exterior_wall" in res.probability_masks
    assert "room" in res.probability_masks
    assert len(res.polygons) > 0
    assert all("Canvas boundary" not in (polygon.provenance.notes or "") for polygon in res.polygons)

    assert "mean_iou" in res.metrics
    assert res.metrics["mean_iou"] > 0.0

    svc.unload()


def test_model_04_geometry_engine_and_glb_export(tmp_path):
    """Verify deterministic 3D extrusion and watertight mesh export."""
    svc = ArchitecturalGeometryEngine()
    svc.initialize()
    svc.load("cpu")

    project = Project(id="proj_geom", name="Geometry Test")
    storey = project.get_or_create_primary_storey()

    room = Room(id="r1", name="Room", room_type="living_room", polygon=[(0, 0), (4, 0), (4, 3), (0, 3)], ceiling_height=2.8)
    storey.rooms[room.id] = room

    wall = Wall(id="w1", start=Vector2D(0, 0), end=Vector2D(4, 0), thickness=0.2, height=2.8)
    storey.walls[wall.id] = wall

    glb_out = tmp_path / "test_scene.glb"
    build_res = svc.execute(project, output_path=glb_out)

    assert build_res.mesh_stats["total_geometries"] > 0
    assert build_res.mesh_stats["total_triangles"] > 0
    assert glb_out.exists()
    assert glb_out.stat().st_size > 0


def test_model_05_visual_intelligence():
    """Verify PBR material assignments, lighting, and furniture placement."""
    svc = VisualIntelligenceService()
    svc.initialize()
    svc.load("cpu")

    project = Project(id="proj_visual", name="Visual Test")
    storey = project.get_or_create_primary_storey()

    room = Room(id="r1", name="Master Bed", room_type="bedroom", polygon=[(0, 0), (5, 0), (5, 4), (0, 4)])
    storey.rooms[room.id] = room

    res = svc.execute(project)
    assert res["materials_applied"] > 0
    assert len(res["lighting_config"]["room_lights"]) == 1

    # Check that furniture was placed
    assert len(storey.furniture) >= 1
    furn = next(iter(storey.furniture.values()))
    assert furn.asset_type == "bed_queen"
    assert furn.room_id == "r1"


def test_model_06_validation_service():
    """Verify multi-tier validation checks."""
    svc = MultiTierValidationService()
    svc.initialize()
    svc.load("cpu")

    project = Project(id="proj_val", name="Validation Test")
    storey = project.get_or_create_primary_storey()

    # Valid room and wall
    room = Room(id="r1", name="Valid Room", room_type="living_room", polygon=[(0, 0), (4, 0), (4, 4), (0, 4)])
    storey.rooms[room.id] = room
    wall = Wall(id="w1", start=Vector2D(0, 0), end=Vector2D(4, 0), thickness=0.15, height=2.8)
    storey.walls[wall.id] = wall

    report = svc.execute(project)
    assert report.is_valid is True
    assert report.summary["errors"] == 0

    # Introduce a degenerate wall (< 0.1m)
    storey.walls["w_bad"] = Wall(id="w_bad", start=Vector2D(0, 0), end=Vector2D(0.02, 0), thickness=0.15)
    report_bad = svc.execute(project)
    assert report_bad.is_valid is False
    assert report_bad.summary["errors"] >= 1


def test_scale_calibration_requires_evidence_and_marks_priors():
    image = np.ones((700, 1000, 3), dtype=np.uint8) * 255
    cv2.rectangle(image, (50, 50), (950, 650), (0, 0, 0), 4)
    svc = ArchitecturalScaleCalibrationService()
    svc.initialize()
    svc.load()

    with pytest.raises(ValueError, match="Scale calibration requires"):
        svc.execute(image)

    prior = svc.execute(image, provided_scale_ppm=85.0)
    assert prior.scale_source == "provided_scale_prior"
    assert prior.provenance.status == VerificationStatus.AI_INFERRED
    assert prior.provenance.confidence == 0.35

    observed = SimpleNamespace(raw_text="15.0m10.2m", confidence=0.95, secondary_value_metres=None)
    calibrated = svc.execute(image, ocr_dimensions=[observed], provided_scale_ppm=85.0)
    assert calibrated.scale_source == "ocr_dimension_in_drawing"
    assert calibrated.provenance.method.value == "OCR_DIMENSION"
    assert calibrated.calibrated_ppm != 85.0


def test_scale_calibration_uses_local_room_dimensions_before_prior():
    image = np.ones((700, 1000, 3), dtype=np.uint8) * 255
    cv2.rectangle(image, (50, 50), (950, 650), (0, 0, 0), 6)
    cv2.line(image, (500, 50), (500, 650), (0, 0, 0), 6)
    room_dimension = SimpleNamespace(
        raw_text="6.0 x 8.0 m",
        value_metres=6.0,
        secondary_value_metres=8.0,
        unit_detected="m",
        secondary_unit_detected="m",
        confidence=0.98,
        bbox=[(220, 285), (280, 285), (280, 315), (220, 315)],
    )
    svc = ArchitecturalScaleCalibrationService()
    svc.initialize()
    svc.load()

    calibrated = svc.execute(
        image,
        ocr_dimensions=[room_dimension],
        provided_scale_ppm=85.0,
    )

    assert calibrated.scale_source == "ocr_local_room_dimension"
    assert calibrated.calibrated_ppm == pytest.approx(75.0, rel=0.03)


def test_scale_calibration_prefers_external_dimensions_over_local_rooms():
    image = np.ones((760, 1000, 3), dtype=np.uint8) * 255
    cv2.rectangle(image, (50, 50), (950, 650), (0, 0, 0), 6)
    cv2.line(image, (500, 50), (500, 650), (0, 0, 0), 6)
    dimensions = [
        SimpleNamespace(
            raw_text="15.0 x 10.0 m",
            value_metres=15.0,
            secondary_value_metres=10.0,
            confidence=0.99,
            bbox=[(450, 690), (550, 690), (550, 720), (450, 720)],
        ),
        SimpleNamespace(
            raw_text="6.0 x 8.0 m",
            value_metres=6.0,
            secondary_value_metres=8.0,
            confidence=0.98,
            bbox=[(220, 285), (280, 285), (280, 315), (220, 315)],
        ),
    ]
    svc = ArchitecturalScaleCalibrationService()
    svc.initialize()
    svc.load()

    calibrated = svc.execute(image, ocr_dimensions=dimensions, provided_scale_ppm=85.0)

    assert calibrated.scale_source == "ocr_dimension_in_drawing"
    assert calibrated.calibrated_ppm == pytest.approx(60.0, rel=0.03)


def test_room_extraction_seals_detected_door_spans():
    image = np.ones((400, 500, 3), dtype=np.uint8) * 255
    cv2.rectangle(image, (50, 50), (450, 350), (0, 0, 0), 8)
    cv2.line(image, (250, 50), (250, 180), (0, 0, 0), 8)
    cv2.line(image, (250, 250), (250, 350), (0, 0, 0), 8)
    engine = InformationFusionEngine()

    unsealed = engine._extract_authentic_rooms_from_drawing(image, 100.0)
    opening = SimpleNamespace(
        kind="door",
        is_uncertain=False,
        span_m=(Vector2D(2.5, 1.8), Vector2D(2.5, 2.5)),
    )
    sealed = engine._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        detected_openings=[opening],
    )

    assert unsealed == []
    assert len(sealed) == 2
    assert {room.name for room in sealed} == {"Room 1", "Room 2"}
    assert all(
        room.uncertainty["boundary_evidence"]["accepted_detected_door_span_count"] == 1
        for room in sealed
    )
    assert all(len(room.polygon) >= 3 for room in sealed)
