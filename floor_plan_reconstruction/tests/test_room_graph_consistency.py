"""The room graph written with the geometry must match what the validator expects.

A reconstruction failed after five repair attempts with "The room graph is
stale relative to the doorways, rooms or spawn". House normalization keeps a
doorway whose two sides fall in the same room (rooms [6, 6]) and records it as
"not a room connection". The validator and the repair engine skipped that
doorway, but the geometry builder wrote it as a graph edge. Each repair rebuilt
the graph correctly, and the replan that followed rebuilt the geometry and
wrote the bad edge back, so validation could never pass.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import building_pipeline
from geometry_builder import GeometryBuilder
from house_model import door_room_pair
from repair_engine import SceneRepairEngine
from scene_consistency import verify_building_artifacts
from scene_validator import SceneValidator

ENGINE_DIR = Path(__file__).resolve().parents[1]
SHEETS_DIR = ENGINE_DIR.parent / "test_assets" / "creston_architectural_test_pack" / "sheets"


def _room(room_id, x0, z0, x1, z1):
    polygon = [[x0, z0], [x1, z0], [x1, z1], [x0, z1]]
    return {
        "id": room_id,
        "center_m": [(x0 + x1) / 2, (z0 + z1) / 2],
        "bounds_m": [x0, z0, x1, z1],
        "polygon_m": polygon,
        "polygon": polygon,
        "area_m2": (x1 - x0) * (z1 - z0),
    }


def _door(door_id, rooms, center):
    return {
        "id": door_id,
        "orientation": "vertical",
        "center_m": center,
        "width_m": 0.9,
        "rooms": rooms,
    }


ROOMS = [_room(0, 0, 0, 4, 4), _room(1, 4, 0, 8, 4), _room(2, 8, 0, 12, 4)]
DOORS = [
    _door(0, [0, 1], [4.0, 2.0]),
    _door(1, [1, 2], [8.0, 2.0]),
    _door(2, [2, None], [12.0, 2.0]),  # exterior door
    _door(3, [1, 1], [6.0, 1.0]),  # opens into room 1 on both sides
]


@pytest.mark.parametrize(
    "rooms,expected",
    [
        ([0, 1], (0, 1)),
        ([1, 0], (1, 0)),
        ([1, 1], None),
        ([1, None], None),
        ([None, None], None),
        ([], None),
        (["2", "3"], (2, 3)),
    ],
)
def test_door_room_pair_is_the_one_edge_rule(rooms, expected):
    assert door_room_pair({"rooms": rooms}) == expected


def test_geometry_graph_skips_doorways_inside_one_room():
    graph = GeometryBuilder()._build_room_graph(ROOMS, DOORS, {"room_id": 0})
    pairs = sorted((edge["from"], edge["to"]) for edge in graph["edges"])
    assert pairs == [(0, 1), (1, 2)]
    assert graph["connected"] is True


def _consistency(graph, spawn_room=0):
    checks, errors, warnings, issues, stats = {}, [], [], [], {}
    collision = {"spawn": {"room_id": spawn_room, "position": [2.0, 0.0, 2.0]}, "doors": [], "walls": []}
    SceneValidator()._check_scene_consistency(
        ROOMS,
        DOORS,
        collision,
        graph,
        {"rooms": ROOMS, "doorways": DOORS},
        checks,
        errors,
        warnings,
        issues,
        stats,
    )
    return checks, issues


def test_geometry_graph_is_current_for_the_validator():
    """The regression: the graph the builder writes must pass the validator's
    staleness check, with a same-room doorway and an exterior door present."""
    graph = GeometryBuilder()._build_room_graph(ROOMS, DOORS, {"room_id": 0})
    checks, issues = _consistency(graph)
    assert checks["navigation_graph_current"] is True
    assert not [issue for issue in issues if issue["code"] == "navigation_graph_stale"]


def test_repair_engine_and_geometry_builder_write_the_same_edges():
    builder_graph = GeometryBuilder()._build_room_graph(ROOMS, DOORS, {"room_id": 0})
    repaired = SceneRepairEngine()._rebuild_graph(
        {"rooms": ROOMS, "doorways": DOORS},
        {},
        {"spawn": {"room_id": 0}},
        {},
        "job",
        {},
    )

    def edges(graph):
        return sorted((edge["door_id"], edge["from"], edge["to"]) for edge in graph["edges"])

    assert edges(builder_graph) == edges(repaired)
    assert builder_graph["reachable_rooms"] == repaired["reachable_rooms"]


def test_a_self_loop_edge_is_still_reported_as_stale():
    """Validation is not weakened: a graph that does contain the bogus edge
    still fails."""
    graph = GeometryBuilder()._build_room_graph(ROOMS, DOORS, {"room_id": 0})
    graph["edges"].append(
        {"door_id": 3, "from": 1, "to": 1, "position": [6.0, 1.0], "width_m": 0.9}
    )
    checks, issues = _consistency(graph)
    assert checks["navigation_graph_current"] is False
    assert any(issue["code"] == "navigation_graph_stale" for issue in issues)


# ---------------------------------------------------------------------------
# Two-storey drawings: the uploaded artifacts are checked as written
# ---------------------------------------------------------------------------


def sheet_path(name: str) -> Path:
    path = SHEETS_DIR / name
    if not path.is_file():
        pytest.skip(f"{name} fixture not present")
    return path


@pytest.fixture(scope="module")
def two_storey_with_same_room_doorway(tmp_path_factory):
    """A two-storey build where the first floor has a doorway that opens into
    one room on both sides, as house normalization produces."""
    work = tmp_path_factory.mktemp("graph-consistency")
    real_prepare = building_pipeline._prepare_storey

    async def prepare(parser, **kwargs):
        storey = await real_prepare(parser, **kwargs)
        if kwargs["index"] == 1 and storey.rooms:
            room = storey.rooms[0]
            storey.doorways.append(
                {
                    "id": 9000,
                    "orientation": "horizontal",
                    "center_m": list(room["center_m"]),
                    "width_m": 0.9,
                    "rooms": [int(room["id"]), int(room["id"])],
                    "exterior": False,
                    "kind": "door",
                }
            )
        return storey

    patch = pytest.MonkeyPatch()
    patch.setattr(building_pipeline, "_prepare_storey", prepare)
    try:
        result = asyncio.run(
            building_pipeline.run_building_reconstruction(
                project_id="test-graph-consistency",
                run_id="testgraphconsistency",
                document_paths=[
                    sheet_path("01_ground_floor_plan.png"),
                    sheet_path("02_first_floor_plan.png"),
                ],
                work_dir=work / "work",
                known_width=12.0,
                known_length=9.0,
                num_floors=2,
            )
        )
    finally:
        patch.undo()
    return result


def test_two_storey_build_passes_the_written_artifact_checks(two_storey_with_same_room_doorway):
    report = two_storey_with_same_room_doorway.validation_report
    assert report["geometry_valid"] is True, report["errors"]
    for key in (
        "same_build",
        "rooms_match_geometry",
        "doorways_reference_valid_rooms",
        "collision_doors_reference_valid_rooms",
        "spawn_valid",
        "navigation_graph_current",
        "furniture_rooms_valid",
    ):
        assert report["checks"][key] is True, key


def test_two_storey_graph_has_no_self_loop_and_floors_are_consistent(
    two_storey_with_same_room_doorway,
):
    out = two_storey_with_same_room_doorway.output_dir
    graph = json.loads((out / "room_graph.json").read_text())
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert all(edge["from"] != edge["to"] for edge in graph["edges"])
    assert not any(edge["door_id"] == "F1-D9000" for edge in graph["edges"])
    for edge in graph["edges"]:
        assert nodes[edge["from"]]["floor"] == nodes[edge["to"]]["floor"] == edge["floor"]
    assert {node["floor"] for node in graph["nodes"]} == {0, 1}
    for name in ("collision.json", "room_graph.json", "furniture.json", "house_model.json"):
        assert json.loads((out / name).read_text())["build_id"] == "testgraphconsistency"


def _expected_edges(out: Path):
    graph = json.loads((out / "room_graph.json").read_text())
    return {
        str(edge["door_id"]): tuple(sorted((edge["from"], edge["to"])))
        for edge in graph["edges"]
    }


def test_a_stale_room_graph_on_disk_is_rejected(two_storey_with_same_room_doorway, tmp_path):
    source = two_storey_with_same_room_doorway.output_dir
    expected = _expected_edges(source)
    for path in source.iterdir():
        (tmp_path / path.name).write_bytes(path.read_bytes())
    graph = json.loads((tmp_path / "room_graph.json").read_text())
    removed = graph["edges"].pop()
    (tmp_path / "room_graph.json").write_text(json.dumps(graph))
    result = verify_building_artifacts(tmp_path, build_id="testgraphconsistency", expected_edges=expected)
    assert result["ok"] is False
    assert result["checks"]["doorways_reference_valid_rooms"] is False
    assert any(str(removed["door_id"]) in error for error in result["errors"])


def test_artifacts_from_another_build_are_rejected(two_storey_with_same_room_doorway, tmp_path):
    source = two_storey_with_same_room_doorway.output_dir
    expected = _expected_edges(source)
    for path in source.iterdir():
        (tmp_path / path.name).write_bytes(path.read_bytes())
    graph = json.loads((tmp_path / "room_graph.json").read_text())
    graph["build_id"] = "an-earlier-run"
    (tmp_path / "room_graph.json").write_text(json.dumps(graph))
    result = verify_building_artifacts(tmp_path, build_id="testgraphconsistency", expected_edges=expected)
    assert result["checks"]["same_build"] is False
    assert any("room_graph.json" in error for error in result["errors"])


def test_a_spawn_outside_its_room_is_rejected(two_storey_with_same_room_doorway, tmp_path):
    source = two_storey_with_same_room_doorway.output_dir
    expected = _expected_edges(source)
    for path in source.iterdir():
        (tmp_path / path.name).write_bytes(path.read_bytes())
    collision = json.loads((tmp_path / "collision.json").read_text())
    collision["spawn"]["position"] = [-50.0, 0.0, -50.0]
    (tmp_path / "collision.json").write_text(json.dumps(collision))
    result = verify_building_artifacts(tmp_path, build_id="testgraphconsistency", expected_edges=expected)
    assert result["checks"]["spawn_valid"] is False
