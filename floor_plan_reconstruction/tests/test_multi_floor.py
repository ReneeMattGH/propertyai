"""Multi-floor registration, stair linking and cross-floor validation tests.

These exercise the real helpers in ``main`` with parsed-plan shaped data. The
point is to prove the floor-alignment and stair-connection logic behaves
correctly without depending on a particular scanned plan.
"""
from __future__ import annotations

import main


def _room(room_id: int, x: float, z: float, width: float, depth: float) -> dict:
    return {
        "id": room_id,
        "bounds_m": [x, z, width, depth],
        "center_m": [x + width / 2, z + depth / 2],
        "spawn_m": [x + width / 2, z + depth / 2],
        "polygon_m": [
            [x, z],
            [x + width, z],
            [x + width, z + depth],
            [x, z + depth],
        ],
    }


def _stair(stair_id: int, x: float, z: float, width: float, run: float) -> dict:
    return {
        "id": stair_id,
        "shape": "straight",
        "bbox_m": [x - 0.1, z - width / 2, run + 0.2, width],
        "width_m": width,
        "run_m": run,
        "rise_m": main.FLOOR_HEIGHT_M,
        "bottom_m": [x, z],
        "top_m": [x + run, z],
        "path_m": [[x, z], [x + run, z]],
        "path_rise": [0.0, 1.0],
        "opening_m": [x - 0.1, z - width / 2, run + 0.2, width],
        "treads": 16,
        "confidence": 0.9,
    }


def _floor(
    index: int,
    stairs: list[dict],
    rooms: list[dict],
    footprint: tuple[float, float] = (10.0, 8.0),
) -> dict:
    return {
        "status": "completed",
        "floor_index": index,
        "floor_label": main._floor_label(index),
        "footprint_m": {"width": footprint[0], "height": footprint[1]},
        "rooms": rooms,
        "wall_segments": [],
        "doorways": [],
        "windows": [],
        "openings": [],
        "stairs": stairs,
        "warnings": [],
    }


def test_register_storey_uses_stair_anchor_and_shifts_metrics():
    lower = _floor(0, [_stair(0, 3.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 6, 8)])
    upper = _floor(1, [_stair(0, 7.0, 6.0, 1.0, 4.0)], [_room(0, 4, 2, 6, 8)])
    # The upper sheet was drawn with a different origin: everything is 4 m / 2 m
    # further right / down.
    messages = main._register_storey(lower, upper)
    registration = upper["registration"]
    assert registration["method"] == "stair_anchor"
    assert registration["offset_m"] == [-4.0, -2.0]
    assert upper["stairs"][0]["bbox_m"][:2] == [2.9, 3.5]
    assert upper["stairs"][0]["path_m"] == [[3.0, 4.0], [7.0, 4.0]]
    assert upper["rooms"][0]["bounds_m"][:2] == [-0.0, -0.0]
    assert upper["rooms"][0]["polygon_m"][0] == [-0.0, -0.0]
    assert any("registered" in message for message in messages)


def test_register_storey_falls_back_to_matching_footprint():
    lower = _floor(0, [], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [], [_room(0, 0, 0, 10, 8)])
    # No stairs to anchor on, but the footprints agree closely enough that a
    # centroid alignment is real evidence.
    upper["footprint_m"] = {"width": 9.8, "height": 7.9}
    main._register_storey(lower, upper)
    assert upper["registration"]["method"] == "footprint_centroid"
    assert upper["registration"]["offset_m"] == [0.1, 0.05]


def test_register_storey_refuses_without_evidence():
    lower = _floor(0, [], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [], [_room(0, 0, 0, 6, 5)], footprint=(6.0, 5.0))
    messages = main._register_storey(lower, upper)
    assert upper["registration"]["method"] == "none"
    assert any("could not be registered" in message for message in messages)


def test_link_floor_stairs_pairs_registered_storeys_and_records_headroom():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper["registration"] = {"method": "stair_anchor", "offset_m": [0.0, 0.0]}
    messages = main._link_floor_stairs([lower, upper])

    up = lower["stairs"][0]
    assert up["render"] is True
    assert up["walkable"] is True
    assert up["link_floor"] == 1
    assert up["top_landing_room"] == 0
    assert up["headroom"]["opening_clear"] is True
    assert up["headroom"]["clearance_m"] < main.STAIR_HEADROOM_M

    down = upper["stairs"][0]
    assert down["direction"] == "down"
    assert down["render"] is False
    assert down["link_floor"] == 0
    openings = upper.get("stair_openings") or []
    assert openings and openings[0]["reason"] == "stairwell"
    assert any("linked" in message for message in messages)


def test_link_floor_stairs_skips_unregistered_storeys():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper["registration"] = {"method": "none", "offset_m": [0.0, 0.0]}
    messages = main._link_floor_stairs([lower, upper])
    assert lower["stairs"][0]["render"] is False
    assert lower["stairs"][0].get("link_floor") is None
    assert any("could not be registered" in message for message in messages)


def test_link_floor_stairs_extends_opening_for_headroom():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    # The detected opening only covers the bottom of the run; the walker would
    # hit the slab near the top.
    lower["stairs"][0]["opening_m"] = [1.9, 3.5, 0.4, 1.0]
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    # The upper sheet only outlines the middle of the stairwell here, so its
    # drawn hole still leaves the top of the flight under the slab and must be
    # extended for headroom.
    upper["stairs"][0]["bbox_m"] = [4.0, 3.5, 1.0, 1.0]
    upper["registration"] = {"method": "stair_anchor", "offset_m": [0.0, 0.0]}
    messages = main._link_floor_stairs([lower, upper])
    openings = upper.get("stair_openings") or []
    assert any(entry.get("reason") == "headroom_repair" for entry in openings)
    assert lower["stairs"][0]["headroom"]["opening_clear"] is True
    assert any("headroom" in message for message in messages)


def test_link_floor_stairs_trusts_upper_sheet_stairwell_over_lower_opening():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    # A narrow hole drawn on the lower sheet cannot override the stairwell the
    # upper sheet actually draws; the upper plan is the authority for its slab.
    lower["stairs"][0]["opening_m"] = [1.9, 3.5, 0.4, 1.0]
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper["registration"] = {"method": "stair_anchor", "offset_m": [0.0, 0.0]}
    main._link_floor_stairs([lower, upper])
    openings = upper.get("stair_openings") or []
    assert [entry.get("reason") for entry in openings] == ["stairwell"]
    assert lower["stairs"][0]["headroom"]["opening_clear"] is True


def test_link_floor_stairs_rejects_top_outside_upper_rooms():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 4, 4)])
    upper["registration"] = {"method": "stair_anchor", "offset_m": [0.0, 0.0]}
    messages = main._link_floor_stairs([lower, upper])
    assert lower["stairs"][0]["walkable"] is False
    assert lower["stairs"][0]["top_landing_room"] is None
    assert any("does not land inside a room" in message for message in messages)


def test_cross_floor_validation_accepts_round_trip():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper["registration"] = {"method": "stair_anchor", "offset_m": [0.0, 0.0]}
    main._link_floor_stairs([lower, upper])
    results = [
        {"index": 0, "label": "Ground floor", "plan": lower},
        {"index": 1, "label": "First floor", "plan": upper},
    ]
    graph = {"spawn_room": 0, "reachable_rooms": [0, 1]}
    report = main._validate_cross_floor_navigation(results, graph)
    assert report["cross_floor_reachable"] is True
    assert report["errors"] == []
    assert report["connected_floors"] == [0, 1]
    assert report["links"][0]["direction_round_trip"] is True


def test_cross_floor_validation_flags_one_way_link():
    lower = _floor(0, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper = _floor(1, [_stair(0, 2.0, 4.0, 1.0, 4.0)], [_room(0, 0, 0, 10, 8)])
    upper["registration"] = {"method": "stair_anchor", "offset_m": [0.0, 0.0]}
    main._link_floor_stairs([lower, upper])
    # Simulate a publish path that lost the return stair on the upper storey.
    upper["stairs"] = []
    results = [
        {"index": 0, "label": "Ground floor", "plan": lower},
        {"index": 1, "label": "First floor", "plan": upper},
    ]
    graph = {"spawn_room": 0, "reachable_rooms": [0, 1]}
    report = main._validate_cross_floor_navigation(results, graph)
    assert report["cross_floor_reachable"] is False
    assert any("stranded" in error for error in report["errors"])
    assert report["unconnected_floors"] == [1]


def test_combine_floor_plans_keeps_per_sheet_scale_and_flags_footprint_drift():
    lower = _floor(0, [], [_room(0, 0, 0, 6, 8)], footprint=(10.0, 8.0))
    upper = _floor(1, [], [_room(0, 0, 0, 6, 8)], footprint=(16.0, 14.0))
    lower["scale_pixels_per_meter"] = 49.0
    lower["scale_source"] = "estimated_from_dimensions"
    upper["scale_pixels_per_meter"] = 164.0
    upper["scale_source"] = "estimated_from_dimensions"
    combined = main._combine_floor_plans([lower, upper])
    # Each sheet keeps the scale it was calibrated at; nothing is copied across.
    assert combined["floors"][0]["scale_pixels_per_meter"] == 49.0
    assert combined["floors"][1]["scale_pixels_per_meter"] == 164.0
    assert combined["scale_source"] == "per_floor"
    assert any("exterior footprint" in message for message in combined["warnings"])


def test_combine_floor_plans_accepts_matching_storeys_without_warning():
    lower = _floor(0, [], [_room(0, 0, 0, 6, 8)], footprint=(13.26, 14.40))
    upper = _floor(1, [], [_room(0, 0, 0, 6, 8)], footprint=(13.02, 15.09))
    combined = main._combine_floor_plans([lower, upper])
    assert not any("exterior footprint" in message for message in combined["warnings"])


def test_confidence_provenance_separates_measured_from_inferred():
    from geometry_builder import confidence_provenance

    confidence = {
        "scale": 0.85,
        "rooms": 0.97,
        "openings": 1.0,
        "stairs": None,
        "overall": 0.91,
        "evidence": {"scale_source": "estimated_from_dimensions", "scale_verified": False},
    }
    provenance = confidence_provenance(confidence)
    assert provenance["measured"] == {"rooms": 0.97, "openings": 1.0}
    assert provenance["inferred"] == {"scale": 0.85}
    verified = confidence_provenance(
        {**confidence, "evidence": {"scale_source": "provided_dimensions", "scale_verified": True}}
    )
    assert verified["measured"]["scale"] == 0.85
    assert verified["inferred"] is None
