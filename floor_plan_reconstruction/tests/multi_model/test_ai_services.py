"""Tests for AI and Geometry Model Services (Models 01-06)."""

import numpy as np
import pytest
from multi_model.representation import Project, Room, Vector2D, Wall
from multi_model.services import (
    ArchitecturalGeometryEngine,
    ArchitecturalOCRExtractionService,
    ArchitecturalUnderstandingService,
    ArchitecturalDrawingSegmentationService,
    MultiTierValidationService,
    VisualIntelligenceService,
)


def test_model_01_architectural_understanding():
    """Verify VLM proposal generation and element typing."""
    svc = ArchitecturalUnderstandingService()
    svc.initialize()
    svc.load("cpu")

    img = np.ones((800, 800, 3), dtype=np.uint8) * 255
    proposal = svc.execute(img, {"doc_type_hint": "floor_plan"})

    assert proposal.document_type == "floor_plan"
    assert proposal.confidence > 0.8
    assert len(proposal.elements) > 0

    room_elements = [e for e in proposal.elements if e.element_type == "room"]
    assert len(room_elements) >= 3
    assert all(e.provenance.status.value == "AI_INFERRED" for e in room_elements)

    svc.unload()


def test_model_02_ocr_extraction_and_topological_association():
    """Verify dimension normalization and collinear spatial association to walls."""
    svc = ArchitecturalOCRExtractionService()
    svc.initialize()
    svc.load("cpu")

    # 1. Normalization tests
    val, unit = svc.normalize_dimension("5.00m")
    assert val == 5.0 and unit == "m"

    val_mm, unit_mm = svc.normalize_dimension("3500mm")
    assert val_mm == 3.5 and unit_mm == "mm"

    val_imp, unit_imp = svc.normalize_dimension("10' 6\"")
    assert pytest.approx(val_imp, 0.01) == 3.20

    # 2. Topological Spatial Association
    # Wall from (0,0) to (5,0) (length=5.0m)
    wall1 = Wall(id="wall_01", start=Vector2D(0.0, 0.0), end=Vector2D(5.0, 0.0))
    # Wall perpendicular from (5,0) to (5,4)
    wall2 = Wall(id="wall_02", start=Vector2D(5.0, 0.0), end=Vector2D(5.0, 4.0))

    # Scale: 100 pixels per metre.
    # Text "5.00m" at (250, 20) -> x=2.5m, y=0.2m (parallel to wall1, perp dist = 0.2m, length=5.0m)
    results = svc.execute(
        image_input="dummy",
        candidate_walls=[wall1, wall2],
        scale_pixels_per_metre=100.0,
    )

    # Check that "5.00m" associated with wall_01
    dim_5m = next((d for d in results if d.value_metres == 5.0), None)
    assert dim_5m is not None
    assert dim_5m.associated_wall_id == "wall_01"
    assert dim_5m.association_confidence > 0.5


def test_model_03_drawing_segmentation():
    """Verify probability mask generation, polygonization, and IoU calculation."""
    svc = ArchitecturalDrawingSegmentationService()
    svc.initialize()
    svc.load("cpu")

    img = np.ones((400, 500, 3), dtype=np.uint8) * 255
    res = svc.execute(img)

    assert "exterior_wall" in res.probability_masks
    assert "room" in res.probability_masks
    assert len(res.polygons) > 0

    # Check metrics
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
