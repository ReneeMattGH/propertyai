"""Multi-storey building reconstruction regression tests.

These pin the behaviour that makes a two-storey architectural package become one
building: one sheet per storey, storeys stacked at their elevations, collision and
the room graph scoped per floor, and no invented vertical circulation.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import building_pipeline
from building_pipeline import (
    ScaleConfirmationError,
    run_building_reconstruction,
    select_storey_sheets,
    storey_index_from_sheet,
)
from reconciled_pipeline import PageTextHint

ENGINE_DIR = Path(__file__).resolve().parents[1]
SHEETS_DIR = ENGINE_DIR.parent / "test_assets" / "creston_architectural_test_pack" / "sheets"


def sheet_path(name: str) -> Path:
    path = SHEETS_DIR / name
    if not path.is_file():
        pytest.skip(f"{name} fixture not present")
    return path


def _hint(name: str, category: str = "FLOOR_PLAN", pairs=()) -> PageTextHint:
    """A hint backed by a real raster file, as the ingester produces."""
    return PageTextHint(
        file_name=name,
        page_number=1,
        sheet_category=category,
        text_snippet="",
        dimension_pairs_m=list(pairs),
        raster_path=sheet_path("01_ground_floor_plan.png"),
    )


# ---------------------------------------------------------------------------
# Storey detection and sheet selection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,expected",
    [
        ("01_ground_floor_plan.png", 0),
        ("02_first_floor_plan.png", 1),
        ("Level 2 plan.png", 2),
        ("Third Floor Layout.png", 3),
        ("03_front_elevation.png", None),
    ],
)
def test_storey_index_is_read_from_the_sheet_name(name, expected):
    assert storey_index_from_sheet(name, "") == expected


def test_one_sheet_is_chosen_per_storey():
    hints = [
        _hint("01_ground_floor_plan.png"),
        _hint("02_first_floor_plan.png"),
        _hint("03_front_elevation.png", category="ELEVATION"),
        _hint("01_ground_floor_duplicate.png"),
    ]
    chosen = select_storey_sheets(hints, max_storeys=4)
    assert [index for index, _ in chosen] == [0, 1]
    # The elevation sheet is never treated as a storey plan.
    assert all("elevation" not in hint.file_name for _, hint in chosen)


def test_storey_selection_never_invents_floors_beyond_the_sheets():
    chosen = select_storey_sheets([_hint("01_ground_floor_plan.png")], max_storeys=4)
    assert len(chosen) == 1


def test_unlabelled_sheets_keep_their_discovery_order():
    chosen = select_storey_sheets(
        [_hint("scan_a.png"), _hint("scan_b.png")], max_storeys=3
    )
    assert [index for index, _ in chosen] == [0, 1]
    assert [hint.file_name for _, hint in chosen] == ["scan_a.png", "scan_b.png"]


# ---------------------------------------------------------------------------
# Two-storey assembly
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def two_storey_run(tmp_path_factory):
    work = tmp_path_factory.mktemp("multi-storey")
    docs = [sheet_path("01_ground_floor_plan.png"), sheet_path("02_first_floor_plan.png")]
    return asyncio.run(
        run_building_reconstruction(
            project_id="test-two-storey",
            run_id="testtwostorey",
            document_paths=docs,
            work_dir=work / "work",
            known_width=12.0,
            known_length=9.0,
            style="modern",
            num_floors=2,
        )
    )


def test_two_storey_building_produces_a_valid_scene(two_storey_run):
    assert two_storey_run.validation_report["geometry_valid"] is True
    assert two_storey_run.assets["scene.glb"].stat().st_size > 100_000
    metrics = two_storey_run.validation_report["metrics"]
    assert metrics["storeys"] == 2
    assert metrics["rooms"] == 15
    assert metrics["walls"] == 112


def test_storeys_are_stacked_at_their_elevations(two_storey_run):
    collision = json.loads((two_storey_run.output_dir / "collision.json").read_text())
    floors = collision["floors"]
    assert [floor["index"] for floor in floors] == [0, 1]
    assert floors[0]["elevation_m"] == 0.0
    assert floors[1]["elevation_m"] == 2.8
    assert floors[1]["rooms"] == 8
    # Every wall carries the storey it belongs to, and the walls never overlap
    # between storeys.
    by_floor = {0: [], 1: []}
    for wall in collision["walls"]:
        by_floor[wall["floor"]].append(wall)
    assert by_floor[0] and by_floor[1]
    assert max(wall["max_y"] for wall in by_floor[0]) == pytest.approx(2.8)
    assert min(wall["min_y"] for wall in by_floor[1]) == pytest.approx(2.8)
    assert max(wall["max_y"] for wall in by_floor[1]) == pytest.approx(5.6)


def test_exported_glb_stacks_the_upper_storey(two_storey_run):
    """The collision data said 2.8 m, but the GLB itself used to put every
    storey at y = 0, so the viewer drew both floors inside each other."""
    import numpy as np
    import trimesh

    scene = trimesh.load(two_storey_run.assets["scene.glb"])
    lows = {"L0": [], "L1": []}
    highs = {"L0": [], "L1": []}
    for node in scene.graph.nodes_geometry:
        level = node.split("_", 1)[0]
        if level not in lows:
            continue
        transform, geometry = scene.graph[node]
        points = trimesh.transform_points(scene.geometry[geometry].vertices, transform)
        lows[level].append(points[:, 1].min())
        highs[level].append(points[:, 1].max())
    assert max(highs["L0"]) <= 2.8 + 0.05
    assert min(lows["L1"]) >= 2.8 - 0.1
    assert np.isclose(max(highs["L1"]), 5.6, atol=0.05)


def test_room_ids_are_unique_across_storeys(two_storey_run):
    collision = json.loads((two_storey_run.output_dir / "collision.json").read_text())
    ids = [room["id"] for room in collision["rooms"]]
    assert len(ids) == len(set(ids))
    assert len(ids) == 15
    ground = {room["id"] for room in collision["rooms"] if room["floor"] == 0}
    upper = {room["id"] for room in collision["rooms"] if room["floor"] == 1}
    assert ground.isdisjoint(upper)


def test_room_graph_is_connected_on_every_storey(two_storey_run):
    graph = json.loads((two_storey_run.output_dir / "room_graph.json").read_text())
    assert graph["connected"] is True
    assert graph["navigation_available"] is True
    per_floor = {entry["floor"]: entry for entry in graph["per_floor"]}
    assert per_floor[0]["connected"] is True
    assert per_floor[1]["connected"] is True
    assert {node["floor"] for node in graph["nodes"]} == {0, 1}


def test_vertical_circulation_is_reported_not_invented(two_storey_run):
    collision = json.loads((two_storey_run.output_dir / "collision.json").read_text())
    assert collision["vertical_circulation"]["reconstructed"] is False
    assert collision["spawn"]["floor"] == 0
    graph = json.loads((two_storey_run.output_dir / "room_graph.json").read_text())
    assert graph["vertical_access"]["mode"] == "floor_switch"
    assert graph["vertical_access"]["stairs_reconstructed"] is False


def test_requesting_more_storeys_than_sheets_is_reported(tmp_path):
    docs = [sheet_path("01_ground_floor_plan.png")]
    result = asyncio.run(
        run_building_reconstruction(
            project_id="test-missing-storey",
            run_id="testmissingstorey",
            document_paths=docs,
            work_dir=tmp_path / "work",
            known_width=12.0,
            known_length=9.0,
            num_floors=3,
        )
    )
    assert result.validation_report["metrics"]["storeys"] == 1
    assert result.validation_report["checks"]["storey_count_matches_request"] is False
    assert any("requested" in warning for warning in result.validation_report["warnings"])


# ---------------------------------------------------------------------------
# Scale is never inherited from a sheet drawn at another scale
# ---------------------------------------------------------------------------


def test_upper_storey_at_a_different_scale_uses_the_approved_envelope(tmp_path, monkeypatch):
    """The ground floor's verified pixels-per-metre may only be reused on a sheet
    that is demonstrably drawn at the same scale. When an upper sheet is drawn
    at another scale, the founder-approved outer width and length are applied
    to it instead (the parser still checks the outline's shape against them),
    and the storey records where its scale came from."""

    calls = {"count": 0}

    def fake_thickness(plan):
        # First call measures the ground floor sheet, the second the upper sheet.
        calls["count"] += 1
        return 10.0 if calls["count"] == 1 else 40.0

    monkeypatch.setattr(building_pipeline, "_reference_thickness", fake_thickness)
    docs = [sheet_path("01_ground_floor_plan.png"), sheet_path("02_first_floor_plan.png")]
    result = asyncio.run(
        run_building_reconstruction(
            project_id="test-scale-mismatch",
            run_id="testscalemismatch",
            document_paths=docs,
            work_dir=tmp_path / "work",
            known_width=12.0,
            known_length=9.0,
            num_floors=2,
        )
    )
    report = result.validation_report
    sources = [storey["scale_source"] for storey in report["storeys"]]
    assert sources[1] == "approved_building_envelope"
    assert any("approved building envelope" in line for line in result.logs)


def test_upper_storey_at_a_different_scale_without_an_envelope_requires_confirmation(
    tmp_path, monkeypatch
):
    calls = {"count": 0}

    def fake_thickness(plan):
        calls["count"] += 1
        return 10.0 if calls["count"] == 1 else 40.0

    async def fake_prepare(parser, **kwargs):
        raise ScaleConfirmationError(
            "Storey 2 ('First Floor') appears to be drawn at a different scale",
            proposal={"storey": kwargs["index"]},
        )

    monkeypatch.setattr(building_pipeline, "_reference_thickness", fake_thickness)
    real_prepare = building_pipeline._prepare_storey

    async def prepare(parser, **kwargs):
        if kwargs["index"] == 0:
            return await real_prepare(parser, **kwargs)
        return await fake_prepare(parser, **kwargs)

    monkeypatch.setattr(building_pipeline, "_prepare_storey", prepare)
    docs = [sheet_path("01_ground_floor_plan.png"), sheet_path("02_first_floor_plan.png")]
    with pytest.raises(ScaleConfirmationError) as caught:
        asyncio.run(
            run_building_reconstruction(
                project_id="test-scale-mismatch",
                run_id="testscalemismatch2",
                document_paths=docs,
                work_dir=tmp_path / "work",
                known_width=12.0,
                known_length=9.0,
                num_floors=2,
            )
        )
    assert "approved building envelope" in str(caught.value)
    assert caught.value.proposal.get("storey") == 1
