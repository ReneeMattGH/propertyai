"""Cross-checks the scene artifacts of a multi-storey build as written to disk.

The building pipeline assembles collision.json, room_graph.json,
furniture.json and scene.glb from the same storey plans, but they are written
separately. This module reads those exact files back, the same bytes the worker
uploads, and checks that they describe one consistent building:

* every room-graph node is a collision room on the same floor;
* every edge joins two different rooms on its own floor and comes from a
  doorway of that storey, and every connecting doorway has its edge;
* doorways only reference rooms that exist on their floor;
* the spawn room exists on the ground floor and the spawn point lies inside it;
* per-floor reachability matches the edges;
* furniture belongs to rooms on its own floor;
* every artifact carries the same build id.

Any failure is returned as an error so the run fails instead of publishing a
scene whose navigation data does not match its geometry.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from shapely.geometry import Point, Polygon

from house_model import door_room_pair

ARTIFACTS = ("collision.json", "room_graph.json", "furniture.json", "house_model.json")


def _load(path: Path, errors: List[str]) -> Dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"{path.name} could not be read back: {exc}")
        return {}


def _reachable(start: Optional[int], edges: Iterable[Tuple[int, int]]) -> Set[int]:
    adjacency: Dict[int, Set[int]] = {}
    for first, second in edges:
        adjacency.setdefault(first, set()).add(second)
        adjacency.setdefault(second, set()).add(first)
    if start is None:
        return set()
    seen = {start}
    frontier = [start]
    while frontier:
        current = frontier.pop()
        for neighbour in adjacency.get(current, ()):
            if neighbour not in seen:
                seen.add(neighbour)
                frontier.append(neighbour)
    return seen


def expected_storey_edges(storey_index: int, doorways: Sequence[Dict], global_id) -> Dict[str, Tuple[int, int]]:
    """Edges a storey's doorways must produce, keyed by the assembled door id."""
    expected: Dict[str, Tuple[int, int]] = {}
    for door in doorways:
        pair = door_room_pair(door)
        if pair is None:
            continue
        expected[f"F{storey_index}-D{door.get('id')}"] = tuple(
            sorted((global_id(storey_index, pair[0]), global_id(storey_index, pair[1])))
        )
    return expected


def verify_building_artifacts(
    out_dir: Path,
    *,
    build_id: str,
    expected_edges: Dict[str, Tuple[int, int]],
) -> Dict:
    """Return ``{"ok", "errors", "checks"}`` for the artifacts in ``out_dir``."""
    errors: List[str] = []
    loaded = {name: _load(out_dir / name, errors) for name in ARTIFACTS}
    collision = loaded["collision.json"]
    graph = loaded["room_graph.json"]
    furnishing = loaded["furniture.json"]
    checks: Dict[str, bool] = {}

    glb = out_dir / "scene.glb"
    checks["scene_glb_present"] = glb.is_file() and glb.stat().st_size > 0
    if not checks["scene_glb_present"]:
        errors.append("scene.glb is missing or empty.")

    stamped = {name: (data or {}).get("build_id") for name, data in loaded.items()}
    checks["same_build"] = all(value == build_id for value in stamped.values())
    if not checks["same_build"]:
        stale = sorted(name for name, value in stamped.items() if value != build_id)
        errors.append(
            f"{', '.join(stale)} do not belong to build {build_id}; the artifacts "
            "come from different reconstruction runs."
        )

    floors = {int(entry["index"]) for entry in collision.get("floors") or []}
    rooms = {int(room["id"]): room for room in collision.get("rooms") or []}
    nodes: Dict[int, Dict] = {}
    duplicate_nodes = False
    for node in graph.get("nodes") or []:
        node_id = int(node["id"])
        duplicate_nodes = duplicate_nodes or node_id in nodes
        nodes[node_id] = node

    node_problems = []
    if duplicate_nodes:
        node_problems.append("duplicate room ids")
    if set(nodes) != set(rooms):
        node_problems.append(
            f"graph rooms {sorted(set(nodes) ^ set(rooms))} are not in both the "
            "room graph and the collision rooms"
        )
    for node_id, node in nodes.items():
        floor = int(node.get("floor", -1))
        room = rooms.get(node_id)
        if floor not in floors:
            node_problems.append(f"room {node_id} is on unknown floor {floor}")
        elif room is not None and int(room.get("floor", -1)) != floor:
            node_problems.append(
                f"room {node_id} is on floor {floor} in the graph but floor "
                f"{room.get('floor')} in the collision data"
            )
    checks["rooms_match_geometry"] = not node_problems
    errors.extend(f"Room graph: {problem}." for problem in node_problems)

    edge_problems = []
    found: Dict[str, Tuple[int, int]] = {}
    for edge in graph.get("edges") or []:
        door_id = str(edge.get("door_id"))
        first, second = int(edge.get("from")), int(edge.get("to"))
        if first == second:
            edge_problems.append(f"door {door_id} connects room {first} to itself")
            continue
        if first not in nodes or second not in nodes:
            edge_problems.append(f"door {door_id} references a room that does not exist")
            continue
        floor = edge.get("floor")
        if not (int(nodes[first]["floor"]) == int(nodes[second]["floor"]) == int(floor)):
            edge_problems.append(f"door {door_id} joins rooms on different floors")
        found[door_id] = tuple(sorted((first, second)))
    if found != expected_edges:
        missing = sorted(set(expected_edges) - set(found))
        extra = sorted(set(found) - set(expected_edges))
        changed = sorted(
            key for key in set(found) & set(expected_edges) if found[key] != expected_edges[key]
        )
        edge_problems.append(
            "edges do not match the storey doorways"
            + (f"; missing {missing}" if missing else "")
            + (f"; unexpected {extra}" if extra else "")
            + (f"; different rooms for {changed}" if changed else "")
        )
    checks["doorways_reference_valid_rooms"] = not edge_problems
    errors.extend(f"Room graph: {problem}." for problem in edge_problems)

    door_problems = []
    for door in collision.get("doors") or []:
        for value in list(door.get("rooms") or [])[:2]:
            if value is None:
                continue
            room = rooms.get(int(value))
            if room is None:
                door_problems.append(f"door {door.get('id')} references unknown room {value}")
            elif door.get("floor") is not None and int(room.get("floor", -1)) != int(door["floor"]):
                door_problems.append(f"door {door.get('id')} references a room on another floor")
    checks["collision_doors_reference_valid_rooms"] = not door_problems
    errors.extend(f"Collision doors: {problem}." for problem in door_problems)

    spawn = collision.get("spawn") or {}
    spawn_room = spawn.get("room_id")
    spawn_ok = spawn_room is not None and int(spawn_room) in nodes
    if spawn_ok:
        node = nodes[int(spawn_room)]
        spawn_ok = int(node.get("floor", -1)) == int(spawn.get("floor", 0)) == 0
        polygon = node.get("polygon") or []
        position = spawn.get("position") or []
        if spawn_ok and len(polygon) >= 3 and len(position) >= 3:
            spawn_ok = Polygon(polygon).buffer(0.01).contains(
                Point(float(position[0]), float(position[2]))
            )
    if spawn_ok and graph.get("spawn_room") is not None:
        spawn_ok = int(graph["spawn_room"]) == int(spawn_room)
    checks["spawn_valid"] = bool(spawn_ok)
    if not spawn_ok:
        errors.append(
            "The walkthrough spawn is not inside a ground-floor room of the room graph."
        )

    reach_problems = []
    reported = {int(entry["floor"]): entry for entry in graph.get("per_floor") or []}
    for floor in sorted(floors):
        floor_nodes = [node_id for node_id, node in nodes.items() if int(node["floor"]) == floor]
        floor_edges = [pair for key, pair in found.items() if int(nodes[pair[0]]["floor"]) == floor]
        entry = reported.get(floor)
        if entry is None:
            reach_problems.append(f"floor {floor} has no reachability entry")
            continue
        start = entry.get("start_room")
        start = int(start) if start is not None else None
        if start is not None and start not in floor_nodes:
            reach_problems.append(f"floor {floor} starts from a room that is not on it")
            continue
        reachable = _reachable(start, floor_edges) & set(floor_nodes)
        if start is not None:
            reachable.add(start)
        if int(entry.get("reachable_rooms", -1)) != len(reachable) or bool(
            entry.get("connected")
        ) != (bool(floor_nodes) and len(reachable) == len(floor_nodes)):
            reach_problems.append(f"floor {floor} reachability does not match its doorways")
    checks["navigation_graph_current"] = not reach_problems
    errors.extend(f"Room graph: {problem}." for problem in reach_problems)

    furniture_problems = []
    for item in furnishing.get("items") or []:
        node = nodes.get(int(item.get("room_id", -1)))
        if node is None or int(node["floor"]) != int(item.get("floor", -1)):
            furniture_problems.append(str(item.get("id")))
    checks["furniture_rooms_valid"] = not furniture_problems
    if furniture_problems:
        errors.append(
            "Furniture is assigned to rooms that are not on its floor: "
            + ", ".join(furniture_problems[:5])
        )

    return {"ok": not errors, "errors": errors, "checks": checks}
