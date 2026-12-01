"""Level 4.0 intelligent scale resolution.

Covers the scale-resolution contract: a drawing whose physical scale cannot be
evidenced must pause at ``needs_scale_confirmation`` and must not produce
dimension-dependent geometry until a client confirms a calibration.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import main
from improved_floor_plan_parser import (
    DEFAULT_HOUSE_WIDTH_M,
    DEFAULT_ROOM_MIN_SIDE_M,
    UNRESOLVED_SCALE_METHODS,
    building_envelope_metres,
    calibrate_scale,
    convert_to_metres,
    envelope_is_plausible,
    scale_from_two_points,
)

ENGINE_DIR = Path(__file__).resolve().parents[1]
REAL_PLAN = ENGINE_DIR / "tests" / "fixtures" / "real-world" / "user-floor-plan-door-gaps.png"

# The shared fixture is authored as a 12 m x 9 m envelope at 73.33 px/m.
FIXTURE_WIDTH_M = 12.0
FIXTURE_LENGTH_M = 9.0


def upload(client, plan_bytes: bytes, plan_name="plan.png", **form):
    return client.post(
        "/reconstructions",
        data={"project_name": "Level 4.0 scale test", **form},
        files={"floor_plan": (plan_name, plan_bytes, "image/png")},
    )


def rotate_png(image_path: Path, angle_deg: float) -> bytes:
    with Image.open(image_path) as handle:
        rotated = handle.convert("RGB").rotate(
            angle_deg, resample=Image.BICUBIC, expand=True, fillcolor=(255, 255, 255)
        )
    buffer = io.BytesIO()
    rotated.save(buffer, format="PNG")
    return buffer.getvalue()


def job_state(client, job_id: str) -> dict:
    return client.get(f"/reconstructions/{job_id}").json()


def pause_at_scale_gate(client, fixture_plan) -> str:
    """Upload the fixture with no dimension evidence; require the new pause."""
    response = upload(client, fixture_plan.read_bytes())
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    job = job_state(client, job_id)
    assert job["status"] == main.JobStatus.NEEDS_SCALE_CONFIRMATION, job.get("error")
    return job_id


# ---------------------------------------------------------------------------
# 1. Drawings that carry external dimensions
# ---------------------------------------------------------------------------


def test_external_dimensions_resolve_scale_and_do_not_pause(client, fixture_plan):
    response = upload(
        client,
        fixture_plan.read_bytes(),
        known_width=str(FIXTURE_WIDTH_M),
        known_length=str(FIXTURE_LENGTH_M),
    )
    assert response.status_code == 201, response.text
    job = job_state(client, response.json()["job_id"])
    assert job["status"] == "awaiting_room_types", job.get("error")
    assert job["scale_resolved"] is True
    assert job["scale_needs_confirmation"] is False
    assert job["scale_verified"] is True
    assert job["limitations"] == [] or not any(
        "scale" in text.lower() for text in job["limitations"]
    )


def test_single_external_dimension_also_counts_as_evidence(client, fixture_plan):
    response = upload(client, fixture_plan.read_bytes(), known_width="12")
    job = job_state(client, response.json()["job_id"])
    assert job["status"] == "awaiting_room_types", job.get("error")
    assert job["scale_resolved"] is True


def test_drawing_evidence_provenance_is_recorded_and_not_client_sourced(
    client, fixture_plan
):
    job_id = upload(
        client,
        fixture_plan.read_bytes(),
        known_width="12",
        known_length="9",
    ).json()["job_id"]
    review = client.get(f"/reconstructions/{job_id}/scale").json()
    assert review["status"] == "not_required"
    assert review["requires_confirmation"] is False
    assert review["scale_resolved"] is True
    # No client confirmation happened, so none may be claimed.
    assert review["confirmation"] is None


# ---------------------------------------------------------------------------
# 2. Drawings whose only "evidence" is room size, never a measurement
# ---------------------------------------------------------------------------


def test_room_size_estimation_is_treated_as_unresolved_not_evidence():
    """A median room side is an assumption, so it must not unlock extrusion."""
    calib = calibrate_scale(
        {"width": 880, "height": 660},
        None,
        None,
        [{"bounds_px": [0, 0, 234, 234], "area_px": 234 * 234}],
    )
    assert calib.calibration_method == "estimated_from_rooms"
    assert calib.resolved is False
    assert math.isclose(calib.scale_selected, 234 / DEFAULT_ROOM_MIN_SIDE_M, rel_tol=1e-6)


def test_footprint_default_is_treated_as_unresolved_not_evidence():
    calib = calibrate_scale({"width": 880, "height": 660}, None, None, [])
    assert calib.calibration_method == "estimated_from_footprint"
    assert calib.resolved is False
    assert math.isclose(calib.scale_selected, 880 / DEFAULT_HOUSE_WIDTH_M, rel_tol=1e-6)


def test_unresolved_methods_are_the_assumption_paths_only():
    assert set(UNRESOLVED_SCALE_METHODS) == {
        "estimated_from_rooms",
        "estimated_from_footprint",
    }


def test_interior_two_point_measurement_resolves_where_room_size_cannot(
    client, fixture_plan
):
    """A client measuring between two interior faces is real evidence."""
    job_id = pause_at_scale_gate(client, fixture_plan)
    review = client.get(f"/reconstructions/{job_id}/scale").json()
    footprint = review["footprint_px"]
    # Measure across the interior of the drawing, not the whole envelope.
    span_px = footprint["width"] * 0.5
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "two_point",
            "point_a": [footprint["x"], footprint["y"] + footprint["height"] / 2],
            "point_b": [footprint["x"] + span_px, footprint["y"] + footprint["height"] / 2],
            "distance": 6.0,
            "unit": "m",
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    job = job_state(client, job_id)
    assert job["status"] == "awaiting_room_types", job.get("error")
    assert job["scale_resolved"] is True
    scale = client.get(f"/reconstructions/{job_id}/scale").json()
    assert math.isclose(scale["scale_pixels_per_meter"], span_px / 6.0, rel_tol=0.02)


# ---------------------------------------------------------------------------
# 3. Drawings without dimensions
# ---------------------------------------------------------------------------


def test_undimensioned_drawing_pauses_before_room_typing(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    job = job_state(client, job_id)
    assert job["scale_resolved"] is False
    assert job["scale_needs_confirmation"] is True
    assert job["room_types_confirmed"] is False
    assert job["room_types"] == []
    assert job["geometry_valid"] is None
    assert job["scene_url"] is None
    assert job["assets"] == []
    assert job["furniture_count"] == 0
    # Room types are derived from scaled areas, so they must not exist yet.
    assert client.get(f"/reconstructions/{job_id}/room-types").status_code == 409


def test_paused_job_reports_why_and_what_was_assumed(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    review = client.get(f"/reconstructions/{job_id}/scale").json()
    assert review["status"] == "pending"
    assert review["requires_confirmation"] is True
    assert review["reason"] == "no_drawing_dimension_evidence"
    assert review["proposed"]["origin"] == "engine_assumption"
    assert review["proposed"]["method"] in UNRESOLVED_SCALE_METHODS
    assert review["proposed"]["scale_pixels_per_meter"] > 0
    assert review["editable"] is True
    assert review["canvas_url"].endswith("floor_plan_normalized.png")
    job = job_state(client, job_id)
    assert any("confirmed" in text.lower() for text in job["limitations"])


def test_no_walkthrough_is_served_while_unconfirmed(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    assert client.get(f"/reconstructions/{job_id}/scene").status_code == 409
    assert client.get(f"/reconstructions/{job_id}/manifest").status_code == 409
    # The report stays readable while paused: it is how a client learns that a
    # scene was deliberately withheld, rather than finding a silent 404.
    report = client.get(f"/reconstructions/{job_id}/report")
    assert report.status_code in (200, 409), report.text
    if report.status_code == 200:
        assert report.json().get("status") == "needs_scale_confirmation"
    assert client.get(f"/reconstructions/{job_id}/assets").json()["assets"] == []


# ---------------------------------------------------------------------------
# 4. Invalid or contradictory client measurements
# ---------------------------------------------------------------------------


def test_contradictory_overall_dimensions_are_rejected(client, fixture_plan):
    """12 m x 9 m is a 1.33 aspect; 4 m x 40 m is 0.1 and cannot be honoured."""
    job_id = pause_at_scale_gate(client, fixture_plan)
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 4, "length": 40, "unit": "m"},
    )
    assert response.status_code == 400, response.text
    assert job_state(client, job_id)["status"] == "needs_scale_confirmation"


def test_dimensions_that_imply_an_impossible_building_are_rejected(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 0.6, "unit": "m"},
    )
    assert response.status_code == 400, response.text
    assert "0.5" in response.json()["detail"] or "400" in str(response.status_code)


def test_non_numeric_and_non_positive_lengths_are_rejected(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    for payload in (
        {"mode": "overall_dimensions", "width": "wide"},
        {"mode": "overall_dimensions", "width": 0},
        {"mode": "overall_dimensions", "width": -12},
        {"mode": "overall_dimensions"},
    ):
        response = client.post(f"/reconstructions/{job_id}/scale", json=payload)
        # 422 is FastAPI rejecting a non-numeric length, 400 is the engine
        # rejecting a physically impossible one. Neither may be accepted.
        assert response.status_code in (400, 422), (payload, response.text)
        assert job_state(client, job_id)["status"] == "needs_scale_confirmation"


def test_unknown_unit_and_unsupported_mode_are_rejected(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "unit": "cubits"},
    )
    assert response.status_code == 400, response.text
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "guess", "width": 12},
    )
    assert response.status_code == 400, response.text
    assert "overall_dimensions" in response.json()["detail"]


def test_degenerate_two_point_selection_is_rejected(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    footprint = client.get(f"/reconstructions/{job_id}/scale").json()["footprint_px"]
    x, y = footprint["x"], footprint["y"]
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "two_point",
            "point_a": [x, y],
            "point_b": [x + 1, y],
            "distance": 5,
            "unit": "m",
        },
    )
    assert response.status_code == 400, response.text
    assert "too close" in response.json()["detail"].lower()


def test_two_point_outside_the_drawing_is_rejected(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    dims = client.get(f"/reconstructions/{job_id}/scale").json()["image_dimensions"]
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "two_point",
            "point_a": [0, 0],
            "point_b": [dims[0] + 5000, 0],
            "distance": 5,
            "unit": "m",
        },
    )
    assert response.status_code == 400, response.text


def test_two_point_that_implies_an_absurd_envelope_is_rejected(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    footprint = client.get(f"/reconstructions/{job_id}/scale").json()["footprint_px"]
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "two_point",
            "point_a": [footprint["x"], footprint["y"]],
            "point_b": [footprint["x"] + footprint["width"], footprint["y"]],
            "distance": 190,
            "unit": "m",
            "confirm": True,
        },
    )
    assert response.status_code == 400, response.text
    assert job_state(client, job_id)["status"] == "needs_scale_confirmation"


# ---------------------------------------------------------------------------
# 5. Pixel coordinate calibration
# ---------------------------------------------------------------------------


def test_scale_from_two_points_uses_euclidean_distance():
    computed = scale_from_two_points([10, 10], [10 + 240, 10 + 70], 5.0, "m")
    assert math.isclose(computed["span_px"], 250.0, rel_tol=1e-9)
    assert math.isclose(computed["scale_pixels_per_meter"], 50.0, rel_tol=1e-9)
    assert math.isclose(computed["distance_m"], 5.0, rel_tol=1e-9)


def test_diagonal_two_point_measurement_is_accepted(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    footprint = client.get(f"/reconstructions/{job_id}/scale").json()["footprint_px"]
    diagonal = math.hypot(footprint["width"], footprint["height"])
    target_scale = footprint["width"] / FIXTURE_WIDTH_M
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "two_point",
            "point_a": [footprint["x"], footprint["y"]],
            "point_b": [
                footprint["x"] + footprint["width"],
                footprint["y"] + footprint["height"],
            ],
            "distance": diagonal / target_scale,
            "unit": "m",
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    scale = client.get(f"/reconstructions/{job_id}/scale").json()
    assert math.isclose(scale["scale_pixels_per_meter"], target_scale, rel_tol=0.01)
    assert math.isclose(scale["footprint_m"]["width"], FIXTURE_WIDTH_M, rel_tol=0.01)


def test_preview_does_not_persist_or_resume(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    footprint = client.get(f"/reconstructions/{job_id}/scale").json()["footprint_px"]
    preview = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "overall_dimensions",
            "width": FIXTURE_WIDTH_M,
            "unit": "m",
            "confirm": False,
        },
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["status"] == "needs_scale_confirmation"
    assert body["scale_review"]["status"] == "pending"
    assert body["scale_review"]["confirmed_scale_pixels_per_meter"] is None
    stored = client.get(f"/reconstructions/{job_id}/scale").json()
    assert stored["status"] == "pending"
    assert stored["confirmation"] is None


# ---------------------------------------------------------------------------
# 6. Metric and imperial units
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, unit, expected_m",
    [
        (12, "m", 12.0),
        (1200, "cm", 12.0),
        (12000, "mm", 12.0),
        (0.012, "km", 12.0),
        (472.441, "in", 12.0),
        (39.3701, "ft", 12.0),
        (13.1234, "yd", 12.0),
        (12, "M", 12.0),
    ],
)
def test_unit_conversion_to_metres(value, unit, expected_m):
    assert math.isclose(convert_to_metres(value, unit), expected_m, rel_tol=1e-4)


def test_imperial_two_point_matches_metric_two_point(client, fixture_plan):
    footprint = {
        "x": 60,
        "y": 60,
        "width": 880,
        "height": 660,
    }
    metric_job = pause_at_scale_gate(client, fixture_plan)
    imperial_job = pause_at_scale_gate(client, fixture_plan)
    metric = client.post(
        f"/reconstructions/{metric_job}/scale",
        json={
            "mode": "two_point",
            "point_a": [60, 60],
            "point_b": [940, 60],
            "distance": 12,
            "unit": "m",
            "confirm": True,
        },
    )
    imperial = client.post(
        f"/reconstructions/{imperial_job}/scale",
        json={
            "mode": "two_point",
            "point_a": [60, 60],
            "point_b": [940, 60],
            "distance": 472.441,  # 12 m expressed in inches
            "unit": "in",
            "confirm": True,
        },
    )
    assert metric.status_code == 200, metric.text
    assert imperial.status_code == 200, imperial.text
    first = client.get(f"/reconstructions/{metric_job}/scale").json()
    second = client.get(f"/reconstructions/{imperial_job}/scale").json()
    assert math.isclose(
        first["confirmation"]["scale_pixels_per_meter"],
        second["confirmation"]["scale_pixels_per_meter"],
        rel_tol=1e-3,
    )
    assert second["confirmation"]["unit"] == "in"
    assert second["confirmation"]["inputs"]["distance"] == 472.441


def test_feet_envelope_matches_metre_envelope(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "overall_dimensions",
            "width": 39.3701,  # 12 m
            "length": 29.5276,  # 9 m
            "unit": "ft",
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    review = client.get(f"/reconstructions/{job_id}/scale").json()
    assert math.isclose(review["footprint_m"]["width"], 12.0, rel_tol=0.01)
    assert math.isclose(review["footprint_m"]["height"], 9.0, rel_tol=0.01)


# ---------------------------------------------------------------------------
# 7. Rotated drawings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("angle", [4.0, -7.0])
def test_rotated_drawing_still_pauses_then_calibrates_on_the_straightened_canvas(
    client, fixture_plan, angle
):
    rotated = rotate_png(fixture_plan, angle)
    response = upload(client, rotated)
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    job = job_state(client, job_id)
    assert job["status"] == "needs_scale_confirmation", job.get("error")

    review = client.get(f"/reconstructions/{job_id}/scale").json()
    # The canvas offered for picking is the deskewed one, so pixel coordinates
    # the client picks are already in the space the envelope is measured in.
    assert review["image_dimensions"][0] >= 1000
    footprint = review["footprint_px"]
    assert review["proposed"]["footprint_px"] == footprint
    confirmed = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "overall_dimensions",
            "width": FIXTURE_WIDTH_M,
            "length": FIXTURE_LENGTH_M,
            "unit": "m",
            "confirm": True,
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    after = client.get(f"/reconstructions/{job_id}/scale").json()
    assert after["scale_resolved"] is True
    assert math.isclose(after["footprint_m"]["width"], FIXTURE_WIDTH_M, rel_tol=0.02)
    assert math.isclose(after["footprint_m"]["height"], FIXTURE_LENGTH_M, rel_tol=0.02)


def test_rotated_drawing_records_deskew_in_the_parse(client, fixture_plan):
    response = upload(client, rotate_png(fixture_plan, 6.0))
    job_id = response.json()["job_id"]
    plan = json.loads(
        (main.GEOMETRY_DIR / job_id / "floor_plan.json").read_text()
    )
    assert abs(plan["deskew_deg"]) > 1.0
    assert any("rotated" in warning.lower() for warning in plan["warnings"])
    # A rotated drawing is not an excuse to accept an assumed scale.
    assert plan["scale_resolved"] is False


# ---------------------------------------------------------------------------
# 8. Multi storey drawings
# ---------------------------------------------------------------------------


def test_multi_storey_upload_without_scale_still_pauses(client, fixture_plan):
    response = upload(client, fixture_plan.read_bytes(), num_floors="2")
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    job = job_state(client, job_id)
    assert job["num_floors"] == 2
    assert job["status"] == "needs_scale_confirmation"
    assert job["scale_resolved"] is False


def test_multi_storey_scale_confirmation_resolves_once_for_the_drawing(
    client, fixture_plan
):
    response = upload(client, fixture_plan.read_bytes(), num_floors="3")
    job_id = response.json()["job_id"]
    assert job_state(client, job_id)["status"] == "needs_scale_confirmation"
    confirmed = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "length": 9, "confirm": True},
    )
    assert confirmed.status_code == 200, confirmed.text
    job = job_state(client, job_id)
    assert job["status"] == "awaiting_room_types", job.get("error")
    review = client.get(f"/reconstructions/{job_id}/scale").json()
    assert review["status"] == "confirmed"
    assert review["scale_resolved"] is True


# ---------------------------------------------------------------------------
# 9. Job persistence and recovery
# ---------------------------------------------------------------------------


def test_calibration_is_written_to_disk_under_the_drawing_revision(
    client, fixture_plan
):
    job_id = pause_at_scale_gate(client, fixture_plan)
    revision = job_state(client, job_id)["scale_review"]["drawing_revision"]
    assert revision == hashlib.sha256(fixture_plan.read_bytes()).hexdigest()
    client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "length": 9, "confirm": True},
    )
    path = main.GEOMETRY_DIR / job_id / main.SCALE_REVIEW_FILE
    assert path.is_file()
    stored = json.loads(path.read_text())
    assert stored["status"] == "confirmed"
    assert stored["drawing_revision"] == revision
    confirmation = stored["confirmation"]
    assert confirmation["source"] == "client_overall_dimensions"
    assert confirmation["verified"] is True
    assert confirmation["confidence"] >= 0.65
    assert confirmation["confirmed_at"]
    assert confirmation["scale_pixels_per_meter"] > 0
    assert confirmation["inputs"] == {"width": 12.0, "length": 9.0}


def test_confirmed_calibration_survives_a_process_restart(client, fixture_plan):
    """Re-read job and review state from disk, as a restarted server would."""
    job_id = pause_at_scale_gate(client, fixture_plan)
    client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "length": 9, "confirm": True},
    )
    jobs = main.load_jobs()
    stored_job = jobs[job_id]
    review = main.load_scale_review(job_id)
    plan = json.loads((main.GEOMETRY_DIR / job_id / "floor_plan.json").read_text())
    settled, reason = main._scale_is_settled(stored_job, plan, review)
    assert settled is True
    # The re-parse consumed the confirmed envelope, so the persisted plan now
    # resolves on its own. Either accepted origin is fine; a stale or forged
    # one is not.
    assert reason in {"client_confirmation", "drawing_evidence"}
    assert review["confirmation"]["source"] in main.SCALE_PROVENANCE_ALLOWLIST
    # A second reader with no in-memory state must reach the same verdict.
    fresh_review = json.loads(
        (main.GEOMETRY_DIR / job_id / main.SCALE_REVIEW_FILE).read_text()
    )
    assert main._scale_is_settled(stored_job, plan, fresh_review)[0] is True


def test_drawing_evidence_survives_restart_without_any_review(client, fixture_plan):
    job_id = upload(
        client, fixture_plan.read_bytes(), known_width="12", known_length="9"
    ).json()["job_id"]
    plan = json.loads((main.GEOMETRY_DIR / job_id / "floor_plan.json").read_text())
    settled, reason = main._scale_is_settled(
        main.load_jobs()[job_id], plan, main.load_scale_review(job_id)
    )
    assert settled is True
    assert reason == "drawing_evidence"


def test_replacing_the_drawing_invalidates_the_old_confirmation(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "confirm": True},
    )
    review = main.load_scale_review(job_id)
    plan = json.loads((main.GEOMETRY_DIR / job_id / "floor_plan.json").read_text())
    # Isolate the revision check: pretend the plan itself still has no
    # evidenced scale, so only the confirmation can unlock extrusion.
    plan["scale_resolved"] = False
    plan["scale_source"] = "estimated_from_footprint"
    tampered_job = dict(main.load_jobs()[job_id])
    tampered_job["inputs"]["floor_plan"]["sha256"] = "0" * 64
    settled, reason = main._scale_is_settled(tampered_job, plan, review)
    assert settled is False
    assert reason == "drawing_changed_since_confirmation"


def test_retry_does_not_resume_into_geometry_without_a_settled_scale(
    client, fixture_plan, monkeypatch
):
    job_id = pause_at_scale_gate(client, fixture_plan)
    # Force the job into a retryable state while leaving the scale unsettled.
    main.update_job(job_id, status="failed", error_code="scale_confirmation_required")
    calls = []
    monkeypatch.setattr(
        main.get_pipeline(),
        "reconstruct_furnished",
        lambda *a, **k: calls.append(a),
        raising=False,
    )
    response = client.post(f"/reconstructions/{job_id}/retry", json={})
    assert response.status_code == 200, response.text
    # The furnished build must not have been queued...
    assert calls == []
    resumed = job_state(client, job_id)
    # ...and the re-parse must land back on the scale gate rather than running
    # straight through to geometry.
    assert resumed["status"] == "needs_scale_confirmation", resumed
    assert resumed["scale_resolved"] is False


# ---------------------------------------------------------------------------
# 10. Resuming reconstruction after confirmation
# ---------------------------------------------------------------------------


def test_confirmation_resumes_through_room_typing_to_completion(
    client, fixture_plan
):
    job_id = pause_at_scale_gate(client, fixture_plan)
    confirmed = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "length": 9, "confirm": True},
    )
    assert confirmed.status_code == 200, confirmed.text
    job = job_state(client, job_id)
    assert job["status"] == "awaiting_room_types", job.get("error")
    review = client.get(f"/reconstructions/{job_id}/room-types").json()
    selections = [
        {"room_id": int(room["room_id"]), "room_type": room["room_type"]}
        for room in review["rooms"]
    ]
    built = client.post(
        f"/reconstructions/{job_id}/room-types",
        json={"rooms": selections, "style": "modern", "variant": 0},
    )
    assert built.status_code == 200, built.text
    job = job_state(client, job_id)
    assert job["status"] == "completed", job.get("error")
    assert job["scale_verified"] is True
    assert job["geometry_valid"] is True
    assert job["scene_url"]
    manifest = client.get(f"/reconstructions/{job_id}/manifest").json()
    assert manifest["scene"]["approximate"] is False
    stage_names = [record["stage"] for record in job["stage_records"]]
    # The deferral is part of the permanent record for this job.
    assert "scale_confirmation" in stage_names
    assert "room_type_inference" in stage_names
    assert stage_names.index("scale_confirmation") < stage_names.index(
        "room_type_inference"
    )


def test_stage_record_documents_the_deferral(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    job = job_state(client, job_id)
    records = {record["stage"]: record for record in job["stage_records"]}
    assert "floor_plan_parse" in records
    assert records["scale_confirmation"]["status"] == "review_required"
    assert records["scale_confirmation"]["detail"]["geometry_deferred"] is True
    assert records["scale_confirmation"]["detail"]["reason"] == (
        "no_drawing_dimension_evidence"
    )
    assert "room_type_inference" not in records


def test_re_confirming_a_new_scale_supersedes_the_previous_one(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 12, "confirm": True},
    )
    first = main.load_scale_review(job_id)["confirmation"]["scale_pixels_per_meter"]
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={"mode": "overall_dimensions", "width": 24, "confirm": True},
    )
    assert response.status_code == 200, response.text
    review = main.load_scale_review(job_id)
    assert review["status"] == "confirmed"
    assert review["confirmation"]["scale_pixels_per_meter"] == pytest.approx(
        first / 2, rel=0.01
    )
    assert len(review["history"]) == 1
    assert review["history"][0]["scale_pixels_per_meter"] == pytest.approx(
        first, rel=1e-6
    )


# ---------------------------------------------------------------------------
# 11. Geometry extrusion cannot bypass the calibration gate
# ---------------------------------------------------------------------------


def test_geometry_builder_refuses_an_assumed_scale(fixture_plan, cleanup_job_dirs):
    from geometry_builder import GeometryBuilder
    from improved_floor_plan_parser import ImprovedFloorPlanParser

    job_id = f"l40-nogate-{np.random.randint(1 << 30):08x}"
    cleanup_job_dirs.append(job_id)
    result = __import__("asyncio").run(
        ImprovedFloorPlanParser().parse_floor_plan(job_id, str(fixture_plan), None, None)
    )
    assert result["status"] == "completed"
    assert result["scale_resolved"] is False
    with pytest.raises(Exception) as raised:
        __import__("asyncio").run(
            GeometryBuilder().build_geometry(job_id, result, {}, 1, None, None)
        )
    assert "assumed" in str(raised.value).lower() or "confirm" in str(raised.value).lower()


def test_geometry_builder_still_excludes_legacy_plans_without_the_new_flag(
    fixture_plan, cleanup_job_dirs
):
    """A plan parsed before Level 4.0 is judged through scale_source."""
    from geometry_builder import GeometryBuilder
    from improved_floor_plan_parser import ImprovedFloorPlanParser

    job_id = f"l40-legacy-{np.random.randint(1 << 30):08x}"
    cleanup_job_dirs.append(job_id)
    result = __import__("asyncio").run(
        ImprovedFloorPlanParser().parse_floor_plan(job_id, str(fixture_plan), None, None)
    )
    result.pop("scale_resolved")
    result.pop("scale_provenance")
    assert result["scale_source"] in UNRESOLVED_SCALE_METHODS
    with pytest.raises(Exception):
        __import__("asyncio").run(
            GeometryBuilder().build_geometry(job_id, result, {}, 1, None, None)
        )


def test_reconstruct_furnished_stops_at_the_gate(client, fixture_plan):
    """Even with a confirmed room review, an unconfirmed scale must not build."""
    job_id = pause_at_scale_gate(client, fixture_plan)
    plan_path = main.GEOMETRY_DIR / job_id / "floor_plan.json"
    plan = json.loads(plan_path.read_text())
    plan["scale_resolved"] = False
    plan["scale_source"] = "estimated_from_footprint"
    plan_path.write_text(json.dumps(plan))
    # A pre-existing confirmed room-type review must not be enough.
    main.save_room_type_review(
        job_id,
        {
            "status": "confirmed",
            "source": "user",
            "rooms": [],
            "assignments": [
                {"room_id": room["id"], "room_type": "bedroom"} for room in plan["rooms"]
            ],
        },
    )
    main.update_job(job_id, status=main.JobStatus.AWAITING_ROOM_TYPES)
    pipeline = main.get_pipeline()
    __import__("asyncio").run(pipeline.reconstruct_furnished(job_id, "modern", 0))
    job = main.load_jobs()[job_id]
    assert job["status"] == "failed"
    assert "scale_confirmation_required" in (job.get("error_code") or "")
    assert not (main.OUTPUT_DIR / job_id / "scene.glb").exists()


def test_forged_provenance_source_cannot_unlock_the_gate(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    review = main.load_scale_review(job_id)
    review["status"] = "confirmed"
    review["confirmation"] = {
        "source": "benchmark_ground_truth",
        "scale_pixels_per_meter": 73.33,
        "verified": True,
    }
    main.save_scale_review(job_id, review)
    plan = json.loads((main.GEOMETRY_DIR / job_id / "floor_plan.json").read_text())
    settled, reason = main._scale_is_settled(main.load_jobs()[job_id], plan, review)
    assert settled is False
    assert reason == "scale_source_not_permitted"


def test_confirmation_endpoint_rejects_a_forged_source_field(client, fixture_plan):
    job_id = pause_at_scale_gate(client, fixture_plan)
    response = client.post(
        f"/reconstructions/{job_id}/scale",
        json={
            "mode": "overall_dimensions",
            "width": 12,
            "source": "benchmark_ground_truth",
            "confirm": True,
        },
    )
    # The field is not part of the contract; the server derives the source.
    assert response.status_code == 200, response.text
    assert (
        main.load_scale_review(job_id)["confirmation"]["source"]
        == "client_overall_dimensions"
    )


# ---------------------------------------------------------------------------
# Evaluation ground truth must not reach runtime calibration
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

FORBIDDEN_RUNTIME_REFERENCES = (
    "ground_truth",
    "benchmark_source_of_truth",
    "independent_geometry_ground_truth",
    "client_confirmed_dimensions",
    "ground_truth_width",
    "ground_truth_length",
)


@pytest.mark.parametrize("module", LIVE_MODULES)
def test_live_modules_never_reference_evaluation_ground_truth(module):
    source = (ENGINE_DIR / module).read_text(encoding="utf-8")
    for token in FORBIDDEN_RUNTIME_REFERENCES:
        assert token not in source, f"{module} references {token!r}"


def test_scale_provenance_allowlist_has_no_ground_truth_origin():
    assert main.SCALE_PROVENANCE_ALLOWLIST == {
        "drawing_dimensions",
        "client_overall_dimensions",
        "client_two_point",
    }
    for source in main.SCALE_PROVENANCE_ALLOWLIST:
        assert "ground" not in source and "benchmark" not in source


def test_scale_endpoint_exposes_no_route_for_a_file_or_job_reference(
    client, fixture_plan
):
    """Only the two documented calibration modes are accepted."""
    job_id = pause_at_scale_gate(client, fixture_plan)
    payload_keys = set(
        main.ScaleConfirmationRequest.model_fields
    )
    assert payload_keys == {
        "mode",
        "width",
        "length",
        "point_a",
        "point_b",
        "distance",
        "unit",
        "confirm",
    }


# ---------------------------------------------------------------------------
# Envelope helpers
# ---------------------------------------------------------------------------


def test_envelope_plausibility_bounds():
    assert envelope_is_plausible(12.0, 9.0) is True
    assert envelope_is_plausible(2.4, 9.0) is False
    assert envelope_is_plausible(12.0, 80.5) is False
    width, length = building_envelope_metres({"width": 880, "height": 660}, 73.3333)
    assert math.isclose(width, 12.0, rel_tol=1e-3)
    assert math.isclose(length, 9.0, rel_tol=1e-3)


def test_scale_from_two_points_rejects_bad_inputs():
    with pytest.raises(ValueError):
        scale_from_two_points([0, 0], [0, 0], 5, "m")
    with pytest.raises(ValueError):
        scale_from_two_points([0, 0], [100, 0], 0, "m")
    with pytest.raises(ValueError):
        scale_from_two_points([0, 0], [100, 0], 5, "furlong")
    with pytest.raises(ValueError):
        scale_from_two_points([0, 0], ["x", 0], 5, "m")
