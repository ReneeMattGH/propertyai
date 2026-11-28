"""Tests for Creston Building Representation (CBR) and Provenance."""

import pytest
from multi_model.representation import (
    CBRSerializer,
    ExtractionMethod,
    Project,
    ProvenanceRecord,
    RelationType,
    Room,
    SpatialRelationshipGraph,
    Storey,
    Vector2D,
    Vector3D,
    VerificationStatus,
    Wall,
)


def test_provenance_lifecycle_and_invariants():
    """Verify that AI_INFERRED can never be upgraded to VERIFIED automatically."""
    rec = ProvenanceRecord(
        status=VerificationStatus.AI_INFERRED,
        method=ExtractionMethod.VLM_MULTIMODAL,
        confidence=0.85,
    )
    assert not rec.is_trusted()

    # Promote via client confirmation
    confirmed = rec.mark_confirmed(notes="Client verified room dimension")
    assert confirmed.status == VerificationStatus.CLIENT_CONFIRMED
    assert confirmed.is_trusted()
    assert confirmed.confidence == 1.0

    # Mark conflict
    conflicted = rec.mark_conflict(alternate_value=4.20)
    assert conflicted.status == VerificationStatus.CONFLICTING
    assert not conflicted.is_trusted()
    assert 4.20 in conflicted.conflicting_values


def test_cbr_project_hierarchy_and_roundtrip(tmp_path):
    """Test project assembly, serialization, and deserialization roundtrip."""
    project = Project(id="proj_test_01", name="Creston Test House")
    storey = project.get_or_create_primary_storey()

    # Add Room
    room = Room(
        id="rm_living",
        name="Living Room",
        room_type="living_room",
        polygon=[(0.0, 0.0), (5.0, 0.0), (5.0, 4.0), (0.0, 4.0)],
        ceiling_height=2.80,
    )
    assert room.calculate_area() == 20.0
    storey.rooms[room.id] = room

    # Add Wall
    wall = Wall(
        id="w_north",
        start=Vector2D(0.0, 4.0),
        end=Vector2D(5.0, 4.0),
        thickness=0.20,
        height=2.80,
        wall_type="exterior",
    )
    assert wall.length == 5.0
    storey.walls[wall.id] = wall

    # Serialize to JSON and back
    json_path = tmp_path / "test_project.json"
    CBRSerializer.to_file(project, json_path)
    loaded = CBRSerializer.from_file(json_path)

    assert loaded.id == "proj_test_01"
    assert loaded.name == "Creston Test House"
    assert "storey_01" in loaded.buildings["bldg_01"].storeys
    assert "rm_living" in loaded.buildings["bldg_01"].storeys["storey_01"].rooms
    assert loaded.buildings["bldg_01"].storeys["storey_01"].rooms["rm_living"].area_m2 == 20.0


def test_spatial_relationship_graph():
    """Verify topological spatial graph construction and queries."""
    project = Project(id="proj_graph", name="Graph Test")
    storey = project.get_or_create_primary_storey()

    r1 = Room(id="r1", name="Room 1", room_type="living_room", polygon=[(0, 0), (4, 0), (4, 4), (0, 4)])
    r2 = Room(id="r2", name="Room 2", room_type="kitchen", polygon=[(4, 0), (8, 0), (8, 4), (4, 4)])
    storey.rooms["r1"] = r1
    storey.rooms["r2"] = r2

    # Add wall and door on boundary between r1 and r2
    from multi_model.representation import Door
    wall = Wall(id="w_div", start=Vector2D(4, 0), end=Vector2D(4, 4), thickness=0.15)
    door = Door(id="d_connect", position=Vector2D(4, 2), width=0.9, wall_id="w_div")
    wall.openings.append("d_connect")

    storey.walls["w_div"] = wall
    storey.doors["d_connect"] = door

    graph = SpatialRelationshipGraph.from_project(project)
    assert "r1" in graph.nodes
    assert "d_connect" in graph.nodes

    # Check door hosting
    hosts = graph.get_related("d_connect", RelationType.HOSTED_BY, direction="outgoing")
    assert hosts == ["w_div"]

    # Check connected rooms
    connected = graph.get_related("d_connect", RelationType.CONNECTS, direction="outgoing")
    assert set(connected) == {"r1", "r2"}
