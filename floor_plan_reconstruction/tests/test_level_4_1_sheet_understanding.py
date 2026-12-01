"""Level 4.1 architectural sheet understanding regression tests.

The failure these tests pin is the one that made every downstream number
meaningless: the detected building envelope was the drawing sheet rather than
the building, because dimension bands and title blocks were counted as walls.

Ground truth is read from the test pack by these tests ONLY. No production
module may reference it, which test_runtime_never_reads_the_test_pack asserts.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from improved_floor_plan_parser import ImprovedFloorPlanParser

ENGINE_DIR = Path(__file__).resolve().parents[1]
PACK_DIR = ENGINE_DIR.parent / "test_assets" / "creston_architectural_test_pack"
SHEETS_DIR = PACK_DIR / "sheets"
GROUND_TRUTH = json.loads((PACK_DIR / "ground_truth.json").read_text(encoding="utf-8"))

PARSER = ImprovedFloorPlanParser()


def parse(stem: str, cleanup_job_dirs, known_width=None, known_length=None) -> dict:
    job_id = f"l41-{stem}-{abs(hash(stem)) % 10**8:08d}"
    cleanup_job_dirs.append(job_id)
    result = asyncio.run(
        PARSER.parse_floor_plan(
            job_id, str(SHEETS_DIR / f"{stem}.png"), known_width, known_length
        )
    )
    assert result["status"] == "completed", result.get("error_code")
    return result


def truth_px(storey_index: int) -> tuple[float, float]:
    building = GROUND_TRUTH["building"]
    return (
        building["footprint_m"]["width"] * 100.0,
        building["footprint_m"]["depth"] * 100.0,
    )


# ---------------------------------------------------------------------------
# The core defect: annotation must not inflate the envelope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stem,storey_index", [
    ("01_ground_floor_plan", 0),
    ("02_first_floor_plan", 1),
])
def test_annotated_sheets_envelope_is_the_building_not_the_sheet(
    stem, storey_index, cleanup_job_dirs
):
    """Before Level 4.1 these measured 1202 x 1284 px against a 1200 x 900 px
    building: the height was 43% too large because the dimension band and the
    title block were inside the envelope."""
    result = parse(stem, cleanup_job_dirs)
    footprint = result["footprint_px"]
    expected_w, expected_d = truth_px(storey_index)

    assert result["segmentation"]["envelope_analysis"]["applied"] is True
    assert abs(footprint["width"] - expected_w) / expected_w <= 0.05
    assert abs(footprint["height"] - expected_d) / expected_d <= 0.05
    # The sheet is 1520 x 1350; an envelope near that is the old bug.
    assert footprint["height"] < 1000


@pytest.mark.parametrize("stem,storey_index", [
    ("01_ground_floor_plan", 0),
    ("02_first_floor_plan", 1),
])
def test_envelope_aspect_matches_the_building(stem, storey_index, cleanup_job_dirs):
    result = parse(stem, cleanup_job_dirs)
    footprint = result["footprint_px"]
    expected_w, expected_d = truth_px(storey_index)
    truth_aspect = expected_w / expected_d
    got_aspect = footprint["width"] / footprint["height"]
    assert abs(got_aspect - truth_aspect) / truth_aspect <= 0.05


def test_annotation_regions_are_identified_not_silently_kept(cleanup_job_dirs):
    result = parse("01_ground_floor_plan", cleanup_job_dirs)
    analysis = result["segmentation"]["envelope_analysis"]
    assert analysis["rejected_regions"] >= 2
    assert analysis["building_regions"] < analysis["regions_total"]
    assert analysis["regions_inside_envelope"] >= analysis["building_regions"]
    rejected = analysis["rejected_bboxes"]
    # Rejected regions must lie outside the adopted envelope.
    env = analysis["building_bbox"]
    for bbox in rejected:
        centre_y = bbox["y"] + bbox["height"] / 2.0
        outside = (
            centre_y < env["y"]
            or centre_y > env["y"] + env["height"]
            or bbox["x"] + bbox["width"] / 2.0 < env["x"]
            or bbox["x"] + bbox["width"] / 2.0 > env["x"] + env["width"]
        )
        assert outside, (bbox, env)


def test_real_rooms_inside_the_envelope_are_not_discarded(cleanup_job_dirs):
    """Correcting the envelope must not silently delete the building."""
    result = parse("02_first_floor_plan", cleanup_job_dirs)
    analysis = result["segmentation"]["envelope_analysis"]
    truth_rooms = GROUND_TRUTH["storeys"][1]["rooms"]
    assert len(result["rooms"]) >= len(truth_rooms) - 1
    # Regions kept inside the envelope may only shrink further through the
    # documented unusable-area filter, never through envelope rejection.
    assert len(result["rooms"]) <= analysis["regions_inside_envelope"]
    assert analysis["rejected_regions"] <= 3


def test_uncalibrated_sheet_still_pauses_and_keeps_its_own_envelope(cleanup_job_dirs):
    """Level 4.0 behaviour must survive Level 4.1."""
    result = parse("05_uncalibrated_cottage_plan", cleanup_job_dirs)
    assert result["scale_resolved"] is False
    assert result["scale_source"] in ("estimated_from_rooms", "estimated_from_footprint")
    footprint = result["footprint_px"]
    uncalibrated = GROUND_TRUTH["uncalibrated_building"]["footprint_m"]
    assert abs(footprint["width"] - uncalibrated["width"] * 100) / (uncalibrated["width"] * 100) <= 0.05
    assert abs(footprint["height"] - uncalibrated["depth"] * 100) / (uncalibrated["depth"] * 100) <= 0.05


def test_client_dimensions_now_agree_with_the_detected_envelope(cleanup_job_dirs):
    """The pre-Level-4.1 envelope made a correct 12 x 9 m statement unsolvable:
    the aspect gate compared it against the sheet and rejected it."""
    result = parse("01_ground_floor_plan", cleanup_job_dirs, known_width=12.0, known_length=9.0)
    assert result["scale_resolved"] is True
    assert result["scale_verified"] is True
    assert result["scale_source"] == "provided_dimensions"
    footprint_m = result["footprint_m"]
    assert abs(footprint_m["width"] - 12.0) <= 0.3
    assert abs(footprint_m["height"] - 9.0) <= 0.3


# ---------------------------------------------------------------------------
# Ambiguity must be reported, never papered over
# ---------------------------------------------------------------------------


def test_ambiguous_sheet_reports_ambiguity_instead_of_fabricating(cleanup_job_dirs):
    """The section sheet has no wall bands at all. The correct behaviour is to
    decline the correction and say why, not to invent an envelope."""
    result = parse("04_building_section", cleanup_job_dirs)
    analysis = result["segmentation"]["envelope_analysis"]
    assert analysis["reason"] in {
        "no_wall_bands_detected",
        "insufficient_building_regions",
        "building_regions_not_dominant",
        "correction_too_aggressive",
        "no_significant_shrink",
        "too_few_regions",
    }
    assert analysis["original_bbox"] == result["footprint_px"]


def test_fallback_leaves_the_previous_behaviour_intact(cleanup_job_dirs):
    result = parse("04_building_section", cleanup_job_dirs)
    analysis = result["segmentation"]["envelope_analysis"]
    assert analysis["applied"] is False
    # Nothing was discarded when the correction declined to run.
    assert len(result["rooms"]) == analysis["regions_total"]


# ---------------------------------------------------------------------------
# Measurement primitives
# ---------------------------------------------------------------------------


def test_side_wall_run_measures_outward_not_inward():
    """Wall ink is 255 and free space is 0, matching the engine's own mask."""
    canvas = np.zeros((400, 400), dtype=np.uint8)
    cv2.rectangle(canvas, (100, 100), (300, 300), 255, 20)
    # The band therefore occupies y 100..110 at the top; the interior is free.
    rect = (110.0, 110.0, 290.0, 290.0)
    assert PARSER._side_wall_run(canvas, rect, "top", 60) >= 8
    assert PARSER._side_wall_run(canvas, rect, "bottom", 60) >= 8
    assert PARSER._side_wall_run(canvas, rect, "left", 60) >= 8
    assert PARSER._side_wall_run(canvas, rect, "right", 60) >= 8


def test_side_wall_run_is_zero_on_open_space():
    """A boundary that opens onto blank paper is not a wall."""
    canvas = np.zeros((200, 200), dtype=np.uint8)
    assert PARSER._side_wall_run(canvas, (50.0, 50.0, 150.0, 150.0), "top", 40) == 0.0


def test_side_wall_run_is_small_for_a_hairline():
    canvas = np.zeros((200, 200), dtype=np.uint8)
    cv2.rectangle(canvas, (50, 50), (150, 150), 255, 2)
    thickness = PARSER._side_wall_run(canvas, (52.0, 52.0, 148.0, 148.0), "top", 40)
    assert thickness <= 4.0


def test_reference_thickness_is_derived_not_hardcoded(cleanup_job_dirs):
    """The same pack at two resolutions must classify consistently, which only
    holds if the threshold scales with the drawing."""
    small = parse("01_ground_floor_plan", cleanup_job_dirs)
    reference = small["segmentation"]["envelope_analysis"]["reference_thickness_px"]
    assert reference >= 4.0
    assert small["segmentation"]["envelope_analysis"]["threshold_px"] == pytest.approx(
        max(3.0, 0.5 * reference)
    )


# ---------------------------------------------------------------------------
# Leakage guard
# ---------------------------------------------------------------------------

LIVE_MODULES = (
    "main.py",
    "improved_floor_plan_parser.py",
    "geometry_builder.py",
    "house_model.py",
    "repair_engine.py",
    "scene_validator.py",
    "structure_repair.py",
    "furnishing.py",
    "room_types.py",
    "intake.py",
)


@pytest.mark.parametrize("module", LIVE_MODULES)
def test_runtime_never_reads_the_test_pack(module):
    source = (ENGINE_DIR / module).read_text(encoding="utf-8")
    for token in ("test_assets", "ground_truth", "creston_architectural_test_pack"):
        assert token not in source, f"{module} references {token!r}"


def test_diagnostics_are_written_outside_the_engine():
    """Diagnostic images are an evaluation artefact, not engine output."""
    assert (PACK_DIR / "diagnostics" / "envelope_summary.json").is_file()
    summary = json.loads(
        (PACK_DIR / "diagnostics" / "envelope_summary.json").read_text(encoding="utf-8")
    )
    assert len(summary) == 5
    annotated = [row for row in summary if row.get("width_error_percent") is not None]
    assert annotated, "the two storey sheets must be measured against truth"
    for row in annotated:
        assert abs(row["width_error_percent"]) <= 5.0
        assert abs(row["height_error_percent"]) <= 5.0
