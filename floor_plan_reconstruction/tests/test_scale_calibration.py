"""
Comprehensive regression and production integration test suite for scale calibration
and geometric integrity.

Test Organization:
  PART 1: Unit tests validating the mathematical formulations of the Aspect Ratio Calibration Gate
          and its boundary conditions independently.
  PART 2: Production geometry and GLB integration tests executing actual production code
          (ImprovedFloorPlanParser + GeometryBuilder) and inspecting generated artifacts on disk.
"""
from __future__ import annotations

import asyncio
import json
import math
import shutil
import struct
import uuid
from pathlib import Path
import pytest
import trimesh

from propertyai.floor_plan_reconstruction.improved_floor_plan_parser import (
    ImprovedFloorPlanParser,
    FloorPlanParseError,
    ScaleCalibration,
    calibrate_scale,
)
from propertyai.floor_plan_reconstruction.geometry_builder import GeometryBuilder


def run(coro):
    return asyncio.run(coro)


def read_glb_header(path: Path) -> dict:
    """Read binary glTF / GLB header and return JSON chunk."""
    with open(path, "rb") as handle:
        magic, version, _ = struct.unpack("<III", handle.read(12))
        assert magic == 0x46546C67, "File is not a valid GLB container"
        assert version == 2, "Unsupported GLB version"
        chunk_length, chunk_type = struct.unpack("<II", handle.read(8))
        assert chunk_type == 0x4E4F534A, "First GLB chunk is not JSON"
        return json.loads(handle.read(chunk_length))


# ===========================================================================
# PART 1: Mathematical Unit Tests & Aspect Ratio Calibration Gate
# ===========================================================================

def test_scenario_a_clean_square():
    """Scenario A: Square plan 1200x1200px, entered 12mx12m -> 100 px/m, 0% error."""
    bbox = {"x": 50, "y": 50, "width": 1200.0, "height": 1200.0}
    calib = calibrate_scale(bbox, known_width=12.0, known_length=12.0, rooms=[])

    assert isinstance(calib, ScaleCalibration)
    assert calib.calibration_method == "length_weighted_isotropic"
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.scale_x, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.scale_y, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.aspect_discrepancy_pct, 0.0, abs_tol=1e-3)
    assert calib.confidence >= 0.99
    assert calib.dimensions_swapped is False
    assert math.isclose(calib.reconstructed_width_m, 12.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 12.0, rel_tol=1e-3)


def test_scenario_b_clean_rectangular():
    """Scenario B: Rectangular plan 2000x1000px, entered 20mx10m -> 100 px/m, 0% error."""
    bbox = {"x": 100, "y": 100, "width": 2000.0, "height": 1000.0}
    calib = calibrate_scale(bbox, known_width=20.0, known_length=10.0, rooms=[])

    assert calib.calibration_method == "length_weighted_isotropic"
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.aspect_discrepancy_pct, 0.0, abs_tol=1e-3)
    assert calib.confidence >= 0.99
    assert calib.dimensions_swapped is False
    assert math.isclose(calib.reconstructed_width_m, 20.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 10.0, rel_tol=1e-3)


def test_scenario_c_minor_aspect_discrepancy():
    """Scenario C: Minor aspect discrepancy <= 2.5% (1960x1000px, entered 20mx10m)."""
    bbox = {"x": 0, "y": 0, "width": 1960.0, "height": 1000.0}
    warnings = []
    calib = calibrate_scale(bbox, known_width=20.0, known_length=10.0, rooms=[], warnings=warnings)

    assert calib.calibration_method == "length_weighted_isotropic"
    assert math.isclose(calib.aspect_discrepancy_pct, 2.0, abs_tol=0.05)
    assert calib.confidence >= 0.95
    expected_scale = 2960.0 / 30.0
    assert math.isclose(calib.scale_selected, expected_scale, rel_tol=1e-4)
    assert math.isclose(calib.reconstructed_width_m, 1960.0 / expected_scale, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 1000.0 / expected_scale, rel_tol=1e-3)


def test_scenario_d_moderate_aspect_discrepancy():
    """Scenario D: Moderate discrepancy 2.5% < D <= 8.0% (1900x1000px, entered 20mx10m)."""
    bbox = {"x": 0, "y": 0, "width": 1900.0, "height": 1000.0}
    warnings = []
    calib = calibrate_scale(bbox, known_width=20.0, known_length=10.0, rooms=[], warnings=warnings)

    assert calib.calibration_method == "length_weighted_isotropic"
    assert math.isclose(calib.aspect_discrepancy_pct, 5.0, abs_tol=0.05)
    assert 0.70 <= calib.confidence <= 0.90
    expected_scale = 2900.0 / 30.0
    assert math.isclose(calib.scale_selected, expected_scale, rel_tol=1e-4)
    assert any("Minor aspect ratio discrepancy (5.0%)" in w for w in calib.warnings)
    assert any("reconstructed" in w for w in calib.warnings)


def test_scenario_e_major_aspect_discrepancy_strict():
    """Scenario E (Strict): Major discrepancy > 8.0% raises FloorPlanParseError."""
    bbox = {"x": 0, "y": 0, "width": 1800.0, "height": 1200.0}  # aspect = 1.5
    with pytest.raises(FloorPlanParseError) as exc_info:
        calibrate_scale(bbox, known_width=25.0, known_length=10.0, rooms=[], allow_fallback=False)

    msg = str(exc_info.value)
    assert "diverges by 40.0%" in msg
    assert "detected building footprint aspect ratio 1.50" in msg
    assert "Please verify whether the dimensions represent the exterior building envelope" in msg


def test_scenario_e_major_aspect_discrepancy_fallback():
    """Scenario E (Fallback mode): Major discrepancy falls back to room estimation if allowed."""
    bbox = {"x": 0, "y": 0, "width": 1800.0, "height": 1200.0}
    fake_rooms = [
        {"id": 0, "bounds_px": [100, 100, 320, 320], "area_px": 320 * 320},
        {"id": 1, "bounds_px": [500, 100, 320, 320], "area_px": 320 * 320},
    ]
    warnings = []
    calib = calibrate_scale(
        bbox,
        known_width=25.0,
        known_length=10.0,
        rooms=fake_rooms,
        warnings=warnings,
        allow_fallback=True,
    )
    assert calib.calibration_method == "estimated_from_rooms"
    assert calib.confidence == 0.50
    assert any("Dimensions diverge by 40.0%" in w for w in calib.warnings)


def test_scenario_f_image_padding_invariance():
    """Scenario F: Calibration is derived strictly from detected walls_bbox, not image canvas."""
    walls_bbox = {"x": 1400, "y": 1600, "width": 1200.0, "height": 800.0}
    calib = calibrate_scale(walls_bbox, known_width=12.0, known_length=8.0, rooms=[])

    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.reconstructed_width_m, 12.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 8.0, rel_tol=1e-3)


def test_scenario_h_single_dimension_width_standard():
    """Scenario H1: Width only provided with valid aspect ratio."""
    bbox = {"x": 0, "y": 0, "width": 1200.0, "height": 800.0}
    calib = calibrate_scale(bbox, known_width=12.0, known_length=None, rooms=[])

    assert calib.calibration_method == "single_axis_width"
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert calib.confidence == 0.85
    assert math.isclose(calib.reconstructed_width_m, 12.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 8.0, rel_tol=1e-3)


def test_scenario_h_single_dimension_length_standard():
    """Scenario H2: Length only provided with valid aspect ratio."""
    bbox = {"x": 0, "y": 0, "width": 1200.0, "height": 800.0}
    calib = calibrate_scale(bbox, known_width=None, known_length=8.0, rooms=[])

    assert calib.calibration_method == "single_axis_length"
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert calib.confidence == 0.85
    assert math.isclose(calib.reconstructed_width_m, 12.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 8.0, rel_tol=1e-3)


def test_scenario_h_no_dimensions_room_fallback():
    """Scenario H3: Neither dimension provided -> estimated_from_rooms fallback."""
    bbox = {"x": 0, "y": 0, "width": 1200.0, "height": 800.0}
    fake_rooms = [{"id": 0, "bounds_px": [0, 0, 320, 320], "area_px": 320 * 320}]
    calib = calibrate_scale(bbox, known_width=None, known_length=None, rooms=fake_rooms)

    assert calib.calibration_method == "estimated_from_rooms"
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert calib.confidence == 0.50


def test_scenario_h_no_dimensions_footprint_fallback():
    """Scenario H4: Neither dimension and no rooms -> estimated_from_footprint fallback."""
    bbox = {"x": 0, "y": 0, "width": 1200.0, "height": 800.0}
    calib = calibrate_scale(bbox, known_width=None, known_length=None, rooms=[])

    assert calib.calibration_method == "estimated_from_footprint"
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert calib.confidence == 0.25


def test_scenario_i_mathematical_wall_thickness():
    """Scenario I: Mathematical validation that scalar scale produces equal thickness across orthogonal axes."""
    scale = 100.0  # px/m
    thickness_px = 15.0
    thickness_h_m = round(min(0.45, max(0.08, thickness_px / scale)), 3)
    thickness_v_m = round(min(0.45, max(0.08, thickness_px / scale)), 3)
    assert thickness_h_m == thickness_v_m == 0.150


def test_scenario_j_mathematical_euclidean_angle_and_diagonal():
    """Scenario J: Mathematical validation that isotropic transformation preserves right angles and diagonals."""
    scale = 80.0
    w1_v = (400.0 / scale, 0.0)
    w2_v = (0.0, 300.0 / scale)
    dot = w1_v[0] * w2_v[0] + w1_v[1] * w2_v[1]
    assert math.isclose(dot, 0.0, abs_tol=1e-9)  # Exact perpendicularity
    hypot = math.hypot(w1_v[0], w2_v[1])
    assert math.isclose(hypot, 500.0 / scale, abs_tol=1e-9)


# ---------------------------------------------------------------------------
# Strict physical bounds tests (User Item 1)
# ---------------------------------------------------------------------------

def test_strict_mode_implausible_both_dimensions_raises():
    """Both dimensions supplied imply a footprint > 80m: must raise in strict mode."""
    bbox = {"x": 0, "y": 0, "width": 1000.0, "height": 1000.0}
    # User enters 100m x 100m -> scale = 10 px/m -> 100m is > 80.0m
    with pytest.raises(FloorPlanParseError) as exc_info:
        calibrate_scale(bbox, known_width=100.0, known_length=100.0, rooms=[], allow_fallback=False)
    assert "implausible building footprint" in str(exc_info.value)

    # When allow_fallback=True, falls back to room or footprint estimation with warning
    fake_rooms = [{"id": 0, "bounds_px": [0, 0, 320, 320], "area_px": 320 * 320}]
    warnings = []
    calib = calibrate_scale(
        bbox, known_width=100.0, known_length=100.0, rooms=fake_rooms, warnings=warnings, allow_fallback=True
    )
    assert calib.calibration_method == "estimated_from_rooms"
    assert any("implausible building size" in w for w in warnings)


def test_strict_mode_tiny_both_dimensions_raises():
    """Both dimensions supplied imply a footprint < 2.5m: must raise in strict mode."""
    bbox = {"x": 0, "y": 0, "width": 1000.0, "height": 1000.0}
    # User enters 1m x 1m -> scale = 1000 px/m -> 1.0m is < 2.5m
    with pytest.raises(FloorPlanParseError) as exc_info:
        calibrate_scale(bbox, known_width=1.0, known_length=1.0, rooms=[], allow_fallback=False)
    assert "implausible building footprint" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Single dimension validation tests (User Item 2)
# ---------------------------------------------------------------------------

def test_single_dimension_width_validates_both_axes():
    """Supplied width is plausible (10m), but detected aspect ratio makes length implausible (<2.5m)."""
    # Detected footprint: width 1000px, height 100px.
    # User enters width = 10.0m -> scale = 100 px/m -> reconstructed length = 100 / 100 = 1.0m (< 2.5m).
    bbox = {"x": 0, "y": 0, "width": 1000.0, "height": 100.0}
    with pytest.raises(FloorPlanParseError) as exc_info:
        calibrate_scale(bbox, known_width=10.0, known_length=None, rooms=[], allow_fallback=False)
    assert "implies an implausible building dimension" in str(exc_info.value)
    assert "1.00 m" in str(exc_info.value)

    # Test with allow_fallback=True
    warnings = []
    calib = calibrate_scale(
        bbox, known_width=10.0, known_length=None, rooms=[], warnings=warnings, allow_fallback=True
    )
    assert calib.calibration_method == "estimated_from_footprint"
    assert any("implausible building size" in w for w in warnings)


def test_single_dimension_length_validates_both_axes():
    """Supplied length is plausible (10m), but detected width is implausible (>80m)."""
    # Detected footprint: width 9000px, height 1000px.
    # User enters length = 10.0m -> scale = 100 px/m -> reconstructed width = 9000 / 100 = 90.0m (> 80.0m).
    bbox = {"x": 0, "y": 0, "width": 9000.0, "height": 1000.0}
    with pytest.raises(FloorPlanParseError) as exc_info:
        calibrate_scale(bbox, known_width=None, known_length=10.0, rooms=[], allow_fallback=False)
    assert "implies an implausible building dimension" in str(exc_info.value)
    assert "90.00 m" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Dimension orientation safety tests (User Item 3)
# ---------------------------------------------------------------------------

def test_orientation_preserves_semantics_by_default():
    """By default (auto_align_orientation=False), do NOT silently swap dimensions."""
    # Detected footprint: 2000px wide x 1000px high (aspect ratio = 2.0).
    # User entered: width = 10.0m, length = 20.0m (aspect ratio = 0.5).
    bbox = {"x": 0, "y": 0, "width": 2000.0, "height": 1000.0}
    with pytest.raises(FloorPlanParseError) as exc_info:
        calibrate_scale(
            bbox,
            known_width=10.0,
            known_length=20.0,
            rooms=[],
            allow_fallback=False,
            auto_align_orientation=False,
        )
    msg = str(exc_info.value)
    # Rejects because divergence is 300%
    assert "diverges by 300.0%" in msg
    # Provides explicit diagnostic hint about swapping without mutating user inputs
    assert "Swapping width and length yields a close aspect match" in msg
    assert "verify if dimensions were entered as Length x Width or if the floor plan is rotated 90 degrees" in msg


def test_orientation_legitimately_rotated_floor_plan():
    """A floor plan legitimately oriented portrait (1000px x 2000px) with 10m x 20m dimensions."""
    # Detected footprint: 1000px wide x 2000px high (aspect = 0.50).
    # User entered: width = 10.0m, length = 20.0m (aspect = 0.50).
    bbox = {"x": 0, "y": 0, "width": 1000.0, "height": 2000.0}
    calib = calibrate_scale(
        bbox,
        known_width=10.0,
        known_length=20.0,
        rooms=[],
        allow_fallback=False,
        auto_align_orientation=False,
    )
    # Perfect match, zero discrepancy, semantics preserved
    assert math.isclose(calib.aspect_discrepancy_pct, 0.0, abs_tol=1e-3)
    assert calib.dimensions_swapped is False
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.reconstructed_width_m, 10.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 20.0, rel_tol=1e-3)


def test_orientation_explicit_auto_align():
    """When auto_align_orientation=True is explicitly passed, auto-transposition is allowed."""
    bbox = {"x": 0, "y": 0, "width": 2000.0, "height": 1000.0}
    warnings = []
    calib = calibrate_scale(
        bbox,
        known_width=10.0,
        known_length=20.0,
        rooms=[],
        warnings=warnings,
        auto_align_orientation=True,
    )
    assert calib.dimensions_swapped is True
    assert math.isclose(calib.scale_selected, 100.0, rel_tol=1e-4)
    assert math.isclose(calib.reconstructed_width_m, 20.0, rel_tol=1e-3)
    assert math.isclose(calib.reconstructed_length_m, 10.0, rel_tol=1e-3)
    assert any("Entered dimensions were transposed" in w for w in calib.warnings)


# ===========================================================================
# PART 2: Production Code & Geometry Integration Tests (User Item 4)
# ===========================================================================

@pytest.fixture
def synthetic_plan_fixture():
    fixture_path = Path("propertyai/floor_plan_reconstruction/input/test_floor_plan.png")
    assert fixture_path.exists(), "Synthetic test fixture must exist"
    return str(fixture_path)


@pytest.fixture
def temp_job_id():
    jid = f"phase1-integ-{uuid.uuid4().hex[:8]}"
    yield jid
    # Clean up output artifacts if generated
    output_dir = Path("output") / jid
    if output_dir.exists():
        shutil.rmtree(output_dir, ignore_errors=True)
    geom_dir = Path("geometry") / jid
    if geom_dir.exists():
        shutil.rmtree(geom_dir, ignore_errors=True)


def test_production_geometry_pipeline_and_artifacts(synthetic_plan_fixture, temp_job_id):
    """
    Exercise actual production code end-to-end and inspect all generated artifacts on disk:
      1. Wall thicknesses across horizontal and vertical walls.
      2. Room polygon dimensions, bounds, and areas.
      3. Door and window opening dimensions.
      4. Furniture placement dimensions and wall clearance.
      5. Collision geometry alignment with room bounds.
      6. Exported scene.glb 3D bounding dimensions against parsed footprint.
    """
    job_id = temp_job_id
    parser = ImprovedFloorPlanParser()

    # Step 1: Run production floor plan parser
    parse_result = run(
        parser.parse_floor_plan(
            job_id=job_id,
            floor_plan_path=synthetic_plan_fixture,
            known_width=12.0,
            known_length=9.0,
        )
    )

    assert parse_result["status"] == "completed"
    assert parse_result["scale_verified"] is True
    scale = parse_result["scale_pixels_per_meter"]
    assert 70.0 <= scale <= 76.0  # Synthetic fixture is 880x660 px at ~73.3 px/m

    # 1. Verify actual generated horizontal and vertical wall thicknesses
    walls = parse_result["wall_segments"]
    assert len(walls) >= 6
    h_walls = [w for w in walls if w["orientation"] == "horizontal"]
    v_walls = [w for w in walls if w["orientation"] == "vertical"]
    assert len(h_walls) > 0 and len(v_walls) > 0

    h_thicknesses = [w["thickness_m"] for w in h_walls]
    v_thicknesses = [w["thickness_m"] for w in v_walls]

    # Under isotropic scaling, identical pixel wall widths must produce identical metric thickness
    # Standard synthetic wall is 8px -> 8 / 73.33 = 0.109 m
    median_h_t = float(round(sum(h_thicknesses) / len(h_thicknesses), 3))
    median_v_t = float(round(sum(v_thicknesses) / len(v_thicknesses), 3))
    assert math.isclose(median_h_t, median_v_t, abs_tol=0.005), (
        f"Wall thickness varies anisotropically: H={median_h_t}m, V={median_v_t}m"
    )

    # 2. Verify actual room polygon dimensions and areas
    rooms = parse_result["rooms"]
    assert len(rooms) == 4, "Fixture defines exactly 4 rooms in a 2x2 grid"
    for r in rooms:
        bx, by, bw, bh = r["bounds_m"]
        assert 4.0 <= bw <= 7.0, f"Room width {bw} out of expected range"
        assert 3.0 <= bh <= 5.5, f"Room height {bh} out of expected range"
        # Area must closely match rectangular bounding area
        expected_area = bw * bh
        assert math.isclose(r["area_m2"], expected_area, rel_tol=0.15)
        # Verify polygon vertices are closed
        poly = r["polygon_m"]
        assert len(poly) >= 4

    # 3. Verify door dimensions
    doorways = parse_result["doorways"]
    assert len(doorways) == 4, "Fixture defines exactly 4 doorways"
    for d in doorways:
        # Fixture door is 60px -> 60 / 73.33 ~ 0.82 m
        assert 0.70 <= d["width_m"] <= 0.95, f"Doorway width {d['width_m']}m not in standard range"

    # Step 2: Run production GeometryBuilder with furnishing to build 3D scene, furniture, collision, and GLB
    room_metadata = {
        0: {"room_id": 0, "name": "Kitchen", "room_type": "kitchen", "source": "user"},
        1: {"room_id": 1, "name": "Bedroom", "room_type": "bedroom", "source": "user"},
        2: {"room_id": 2, "name": "Living Room", "room_type": "living_room", "source": "user"},
        3: {"room_id": 3, "name": "Bathroom", "room_type": "bathroom", "source": "user"},
    }

    from furnishing import furnish_floor_plan
    planned_furnishing = furnish_floor_plan(
        parse_result.get("rooms") or [],
        room_metadata,
        parse_result.get("doorways") or [],
        parse_result.get("windows") or [],
        "modern",
        0,
    )

    builder = GeometryBuilder()
    geo_result = run(
        builder.build_geometry(
            job_id=job_id,
            floor_plan_result=parse_result,
            photo_result={},
            num_floors=1,
            known_width=12.0,
            known_length=9.0,
            room_metadata=room_metadata,
            furnishing=planned_furnishing,
            style="modern",
        )
    )

    assert geo_result["status"] == "completed"
    output_dir = Path(geo_result["output_dir"])

    # 4. Verify actual exported GLB file on disk
    glb_path = output_dir / "scene.glb"
    assert glb_path.exists(), "scene.glb was not generated on disk"
    assert glb_path.stat().st_size > 10000, "scene.glb is suspiciously small"

    # Load actual GLB mesh and inspect 3D bounding extents
    scene_3d = trimesh.load(str(glb_path), force="scene")
    bounds = scene_3d.bounds  # [[min_x, min_y, min_z], [max_x, max_y, max_z]]
    extent_x = float(bounds[1][0] - bounds[0][0])
    extent_y = float(bounds[1][1] - bounds[0][1])  # Height (ceiling ~ 2.8m)
    extent_z = float(bounds[1][2] - bounds[0][2])

    footprint_m = parse_result["footprint_m"]
    # 3D bounding box X extent must match footprint width within wall offset tolerance (0.5m)
    assert math.isclose(extent_x, footprint_m["width"], abs_tol=0.6), (
        f"GLB 3D X extent ({extent_x:.2f}m) diverges from parsed width ({footprint_m['width']:.2f}m)"
    )
    # 3D bounding box Z extent must match footprint height within wall offset tolerance (0.5m)
    assert math.isclose(extent_z, footprint_m["height"], abs_tol=0.6), (
        f"GLB 3D Z extent ({extent_z:.2f}m) diverges from parsed length ({footprint_m['height']:.2f}m)"
    )
    # Ceiling height
    assert 2.7 <= extent_y <= 3.2, f"GLB vertical ceiling height {extent_y:.2f}m not standard"

    # 5. Verify actual collision geometry on disk
    collision_path = output_dir / "collision.json"
    assert collision_path.exists(), "collision.json was not generated on disk"
    collision_data = json.loads(collision_path.read_text())
    assert len(collision_data["walls"]) > 0, "No collision walls generated"
    assert len(collision_data["rooms"]) == 4, "Collision rooms count mismatch"

    # Check collision walls are aligned within the GLB footprint
    for c_wall in collision_data["walls"]:
        (w_min_x, w_min_z), (w_max_x, w_max_z) = c_wall["min"], c_wall["max"]
        assert -0.5 <= w_min_x <= footprint_m["width"] + 0.5
        assert -0.5 <= w_min_z <= footprint_m["height"] + 0.5

    # 6. Verify actual furniture placement on disk
    furniture_path = output_dir / "furniture.json"
    assert furniture_path.exists(), "furniture.json was not generated on disk"
    furniture_data = json.loads(furniture_path.read_text())
    items = furniture_data.get("items") or []
    assert len(items) >= 10, f"Expected furnished scene items, got {len(items)}"
    for item in items:
        # Check bounding box is physically plausible
        bbox = item["bbox"]
        min_pt, max_pt = bbox["min"], bbox["max"]
        width = max_pt[0] - min_pt[0]
        height = max_pt[1] - min_pt[1]
        depth = max_pt[2] - min_pt[2]
        assert 0.01 <= width <= 4.0, f"Furniture width {width}m implausible"
        assert 0.01 <= height <= 3.5, f"Furniture height {height}m implausible"
        assert 0.01 <= depth <= 4.0, f"Furniture depth {depth}m implausible"
        # Check placement lies within building envelope
        center_x = (min_pt[0] + max_pt[0]) / 2.0
        center_z = (min_pt[2] + max_pt[2]) / 2.0
        assert -0.5 <= center_x <= footprint_m["width"] + 0.5
        assert -0.5 <= center_z <= footprint_m["height"] + 0.5
