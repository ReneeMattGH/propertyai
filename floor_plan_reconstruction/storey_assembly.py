"""Multi-storey assembly for the Creston Labs reconstruction engine.

The parser reconstructs one drawing sheet at a time. This module takes the
per-storey plans that were each independently parsed and scaled, and assembles
them into a single navigable building:

  * every storey is extruded with the existing, already-validated mesh builder
    and then translated vertically by its elevation
  * collision volumes, doors and rooms carry the storey they belong to so the
    browser can render and collide only the floor the visitor is standing on
  * the room graph keeps per-storey connectivity separate from vertical access

Vertical access is deliberately *not* invented. The engine can only reconstruct
a stair when a drawing states where it is; until then the walkthrough exposes an
explicit floor switch and the validation report records that no stair was
detected. Nothing in this module adds geometry the drawings do not support.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from geometry_builder import (
    CEILING_THICKNESS,
    DOOR_HEIGHT,
    FLOOR_THICKNESS,
    WALL_HEIGHT,
    GeometryBuildError,
    GeometryBuilder,
)
from house_model import PLAYER_RADIUS, door_room_pair, normalize_house

# Global room ids are storey-numbered so a doorway edge, a furniture item and a
# room-graph node can never be confused across floors.
ROOM_ID_STRIDE = 1000

STOREY_NAME_FALLBACK = (
    "Ground Floor",
    "First Floor",
    "Second Floor",
    "Third Floor",
    "Fourth Floor",
)


def global_room_id(storey_index: int, local_id: int) -> int:
    return int(storey_index) * ROOM_ID_STRIDE + int(local_id)


@dataclass
class StoreyPlan:
    """One parsed storey ready for assembly."""

    index: int
    name: str
    plan: Dict[str, Any]
    room_metadata: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    furnishing: Dict[str, Any] = field(default_factory=dict)
    elevation_m: float = 0.0
    sheet: Dict[str, Any] = field(default_factory=dict)
    repairs: List[Dict[str, Any]] = field(default_factory=list)
    normalization_warnings: List[str] = field(default_factory=list)

    @property
    def rooms(self) -> List[Dict[str, Any]]:
        return list(self.plan.get("rooms") or [])

    @property
    def walls(self) -> List[Dict[str, Any]]:
        return list(self.plan.get("wall_segments") or [])

    @property
    def doorways(self) -> List[Dict[str, Any]]:
        return list(self.plan.get("doorways") or [])

    @property
    def windows(self) -> List[Dict[str, Any]]:
        return list(self.plan.get("windows") or [])


def elevation_for(index: int, floor_to_floor_m: float) -> float:
    return round(float(floor_to_floor_m) * int(index), 4)


def _remap_room_id(value: Any, storey_index: int) -> Optional[int]:
    if value is None:
        return None
    try:
        return global_room_id(storey_index, int(value))
    except (TypeError, ValueError):
        return None


def _copy_room_for_floor(room: Dict[str, Any], storey_index: int) -> Dict[str, Any]:
    clone = dict(room)
    clone["local_id"] = int(room["id"])
    clone["id"] = global_room_id(storey_index, int(room["id"]))
    clone["floor"] = int(storey_index)
    return clone


def _merge_scenes(
    combined: trimesh.Scene,
    floor_scene: trimesh.Scene,
    storey_index: int,
    elevation_m: float,
) -> Tuple[int, int]:
    """Bake the vertical offset into a storey scene and merge it into the building."""
    # The offset must be baked into the vertices: transforming the scene only
    # moves its graph root, while the loop below copies the bare geometry, so
    # every upper storey used to land on top of the ground floor at y = 0.
    lift = trimesh.transformations.translation_matrix([0.0, float(elevation_m), 0.0])
    placement: Dict[str, Any] = {}
    for node_name in floor_scene.graph.nodes_geometry:
        transform, geometry_name = floor_scene.graph[node_name]
        placement.setdefault(geometry_name, transform)
    vertices = 0
    faces = 0
    for name, source in floor_scene.geometry.items():
        mesh = source.copy()
        transform = placement.get(name)
        if transform is not None:
            mesh.apply_transform(transform)
        mesh.apply_transform(lift)
        node = f"L{storey_index}_{name}"
        combined.add_geometry(mesh, node_name=node, geom_name=node)
        vertices += len(mesh.vertices)
        faces += len(mesh.faces)
    return vertices, faces


def _storey_mesh(
    builder: GeometryBuilder,
    storey: StoreyPlan,
    *,
    style: str,
    wall_color: Sequence[int],
    floor_color: Sequence[int],
    ceiling_color: Sequence[int],
) -> Dict[str, Any]:
    geometry = builder._build_meshes(
        storey.rooms,
        storey.walls,
        storey.doorways,
        tuple(wall_color),
        tuple(floor_color),
        tuple(ceiling_color),
        room_textures={},
        windows=storey.windows,
        use_photo_floor_textures=False,
        room_metadata=storey.room_metadata,
        style=style,
    )
    if storey.furnishing.get("items"):
        geometry["furniture"] = builder._add_furniture(
            geometry["scene"], storey.furnishing, style
        )
    return geometry


def _storey_collision(
    builder: GeometryBuilder,
    storey: StoreyPlan,
    *,
    elevation_m: float,
    storey_height_m: float,
) -> Dict[str, Any]:
    collision = builder._build_collision(
        storey.rooms,
        storey.walls,
        storey.doorways,
        storey.plan,
        windows=storey.windows,
    )
    collision = builder._apply_collision_metadata(collision, storey.room_metadata)

    walls = []
    for wall in collision.get("walls") or []:
        entry = dict(wall)
        entry["floor"] = int(storey.index)
        entry["min_y"] = round(elevation_m, 3)
        entry["max_y"] = round(elevation_m + storey_height_m, 3)
        walls.append(entry)

    doors = []
    for door in collision.get("doors") or []:
        entry = dict(door)
        rooms = list(entry.get("rooms") or [None, None])
        entry["rooms"] = [
            _remap_room_id(rooms[0], storey.index) if len(rooms) > 0 else None,
            _remap_room_id(rooms[1], storey.index) if len(rooms) > 1 else None,
        ]
        entry["floor"] = int(storey.index)
        entry["elevation_m"] = round(elevation_m, 3)
        doors.append(entry)

    rooms = []
    for room in collision.get("rooms") or []:
        entry = dict(room)
        local_id = int(room["id"])
        entry["local_id"] = local_id
        entry["id"] = global_room_id(storey.index, local_id)
        entry["floor"] = int(storey.index)
        entry["elevation_m"] = round(elevation_m, 3)
        entry["name"] = (
            storey.room_metadata.get(local_id, {}).get("name") or entry.get("name")
        )
        entry["room_type"] = storey.room_metadata.get(local_id, {}).get(
            "room_type"
        ) or entry.get("room_type")
        rooms.append(entry)

    return {
        "walls": walls,
        "doors": doors,
        "rooms": rooms,
        "spawn": collision.get("spawn"),
    }


def _storey_furniture_collision(storey: StoreyPlan) -> List[Dict[str, Any]]:
    from furnishing import furniture_collision_items

    items: List[Dict[str, Any]] = []
    for entry in furniture_collision_items(storey.furnishing):
        clone = dict(entry)
        clone["floor"] = int(storey.index)
        clone["elevation_m"] = round(storey.elevation_m, 3)
        clone["min_y"] = round(storey.elevation_m, 3)
        clone["max_y"] = round(
            storey.elevation_m + float(entry.get("height") or 0.9), 3
        )
        item_room = clone.get("room_id")
        if item_room is not None:
            clone["room_id"] = global_room_id(storey.index, int(item_room))
        items.append(clone)
    return items


def _storey_nodes(storey: StoreyPlan, elevation_m: float) -> List[Dict[str, Any]]:
    furniture_by_room = {
        int(entry["room_id"]): entry
        for entry in (storey.furnishing.get("rooms") or [])
    }
    nodes = []
    for room in storey.rooms:
        local_id = int(room["id"])
        metadata = storey.room_metadata.get(local_id) or {}
        entry = furniture_by_room.get(local_id) or {}
        nodes.append(
            {
                "id": global_room_id(storey.index, local_id),
                "local_id": local_id,
                "floor": int(storey.index),
                "elevation_m": round(elevation_m, 3),
                "name": metadata.get("name") or f"Room {local_id + 1}",
                "room_type": metadata.get("room_type"),
                "room_type_source": metadata.get("source"),
                "center": room.get("center_m"),
                "bounds": room.get("bounds_m"),
                "area_m2": room.get("area_m2"),
                "polygon": room.get("polygon_m", []),
                "furniture": entry.get("furniture") or [],
                "furniture_count": len(entry.get("furniture") or []),
                "furnishing_status": entry.get("status"),
            }
        )
    return nodes


def _storey_edges(storey: StoreyPlan) -> List[Dict[str, Any]]:
    edges = []
    for door in storey.doorways:
        pair = door_room_pair(door)
        if pair is None:
            continue
        a, b = pair
        edges.append(
            {
                "door_id": f"F{storey.index}-D{door.get('id')}",
                "floor": int(storey.index),
                "from": global_room_id(storey.index, int(a)),
                "to": global_room_id(storey.index, int(b)),
                "position": door.get("center_m"),
                "width_m": round(float(door.get("width_m", 0.9)), 2),
            }
        )
    return edges


def _connected_rooms(
    nodes: Sequence[Dict[str, Any]], edges: Sequence[Dict[str, Any]], start_id: Optional[int]
) -> set[int]:
    adjacency: Dict[int, set[int]] = {int(node["id"]): set() for node in nodes}
    for edge in edges:
        a, b = int(edge["from"]), int(edge["to"])
        if a in adjacency and b in adjacency:
            adjacency[a].add(b)
            adjacency[b].add(a)
    if start_id is None or int(start_id) not in adjacency:
        return set()
    visited = {int(start_id)}
    frontier = [int(start_id)]
    while frontier:
        current = frontier.pop()
        for neighbour in adjacency[current]:
            if neighbour not in visited:
                visited.add(neighbour)
                frontier.append(neighbour)
    return visited


def _polygon_area(points: Sequence[Sequence[float]]) -> float:
    if not points or len(points) < 3:
        return 0.0
    total = 0.0
    for index, (x, z) in enumerate(points):
        nx, nz = points[(index + 1) % len(points)]
        total += float(x) * float(nz) - float(nx) * float(z)
    return abs(total) / 2.0


def _envelope_alignment(storeys: Sequence[StoreyPlan]) -> Dict[str, Any]:
    """Compare per-storey envelopes so a mis-scaled sheet cannot hide."""
    rows = []
    for storey in storeys:
        footprint = storey.plan.get("footprint_m") or {}
        rows.append(
            {
                "index": storey.index,
                "name": storey.name,
                "width_m": round(float(footprint.get("width") or 0.0), 3),
                "depth_m": round(float(footprint.get("height") or 0.0), 3),
                "scale_source": storey.plan.get("scale_source"),
                "scale_pixels_per_meter": storey.plan.get("scale_pixels_per_meter"),
            }
        )
    if not rows:
        return {"rows": rows, "max_width_deviation": 0.0, "max_depth_deviation": 0.0}
    base = rows[0]
    max_width = 0.0
    max_depth = 0.0
    for row in rows[1:]:
        if base["width_m"] > 0:
            max_width = max(
                max_width, abs(row["width_m"] - base["width_m"]) / base["width_m"]
            )
        if base["depth_m"] > 0:
            max_depth = max(
                max_depth, abs(row["depth_m"] - base["depth_m"]) / base["depth_m"]
            )
    for row in rows:
        row["width_deviation_from_ground"] = round(
            abs(row["width_m"] - base["width_m"]) / base["width_m"], 4
            if base["width_m"]
            else 0.0,
        )
        row["depth_deviation_from_ground"] = round(
            abs(row["depth_m"] - base["depth_m"]) / base["depth_m"], 4
            if base["depth_m"]
            else 0.0,
        )
    return {
        "rows": rows,
        "max_width_deviation": round(max_width, 4),
        "max_depth_deviation": round(max_depth, 4),
    }


def assemble_storeys(
    builder: GeometryBuilder,
    storeys: Sequence[StoreyPlan],
    *,
    style: str = "modern",
    storey_height_m: float = WALL_HEIGHT,
    wall_color: Sequence[int] = (228, 224, 216),
    floor_color: Sequence[int] = (188, 169, 145),
    ceiling_color: Sequence[int] = (246, 246, 244),
    stair_evidence: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble parsed storeys into one building scene, collision and room graph."""
    ordered = sorted(storeys, key=lambda item: item.index)
    if not ordered:
        raise GeometryBuildError("No storeys were supplied for assembly")

    errors: List[str] = []
    warnings: List[str] = []
    limitations: List[str] = [
        "Vertical circulation (stairs) is not reconstructed unless a drawing "
        "locates it; the walkthrough switches floors explicitly.",
        "Storey height is fixed at "
        f"{storey_height_m:.2f} m unless a confirmed value was supplied.",
    ]

    for storey in ordered:
        if not storey.rooms:
            errors.append(f"{storey.name}: no rooms were detected on this sheet.")
        if not storey.walls:
            errors.append(f"{storey.name}: no walls were detected on this sheet.")
        storey.elevation_m = elevation_for(storey.index, storey_height_m)

    if errors:
        raise GeometryBuildError("; ".join(errors))

    combined = trimesh.Scene()
    total_vertices = 0
    total_faces = 0
    storey_summaries: List[Dict[str, Any]] = []
    all_walls: List[Dict[str, Any]] = []
    all_doors: List[Dict[str, Any]] = []
    all_rooms: List[Dict[str, Any]] = []
    all_furniture: List[Dict[str, Any]] = []
    all_nodes: List[Dict[str, Any]] = []
    all_edges: List[Dict[str, Any]] = []
    furnishing_items: List[Dict[str, Any]] = []
    furnishing_rooms: List[Dict[str, Any]] = []
    per_floor_connected: List[Dict[str, Any]] = []
    ground_spawn: Optional[Dict[str, Any]] = None

    for storey in ordered:
        geometry = _storey_mesh(
            builder,
            storey,
            style=style,
            wall_color=wall_color,
            floor_color=floor_color,
            ceiling_color=ceiling_color,
        )
        vertices, faces = _merge_scenes(
            combined, geometry["scene"], storey.index, storey.elevation_m
        )
        total_vertices += vertices
        total_faces += faces

        collision = _storey_collision(
            builder,
            storey,
            elevation_m=storey.elevation_m,
            storey_height_m=storey_height_m,
        )
        all_walls.extend(collision["walls"])
        all_doors.extend(collision["doors"])
        all_rooms.extend(collision["rooms"])
        all_furniture.extend(_storey_furniture_collision(storey))

        nodes = _storey_nodes(storey, storey.elevation_m)
        edges = _storey_edges(storey)
        all_nodes.extend(nodes)
        all_edges.extend(edges)

        start_id = (
            global_room_id(storey.index, int(collision["spawn"]["room_id"]))
            if collision.get("spawn") and collision["spawn"].get("room_id") is not None
            else (int(nodes[0]["id"]) if nodes else None)
        )
        reachable = _connected_rooms(nodes, edges, start_id)
        connected = bool(nodes) and len(reachable) == len(nodes)
        isolated = sorted(
            int(node["id"]) for node in nodes if int(node["id"]) not in reachable
        )
        per_floor_connected.append(
            {
                "floor": storey.index,
                "name": storey.name,
                "rooms": len(nodes),
                "start_room": start_id,
                "reachable_rooms": len(reachable),
                "connected": connected,
                "unreachable_rooms": isolated,
            }
        )
        if not connected:
            warnings.append(
                f"{storey.name}: {len(isolated)} room(s) are not reachable through "
                "detected doorways."
            )

        if storey.index == 0:
            ground_spawn = collision.get("spawn")

        for item in storey.furnishing.get("items") or []:
            clone = dict(item)
            clone["floor"] = storey.index
            clone["elevation_m"] = storey.elevation_m
            clone["room_id"] = global_room_id(storey.index, int(item["room_id"]))
            clone["local_room_id"] = int(item["room_id"])
            furnishing_items.append(clone)
        for room in storey.furnishing.get("rooms") or []:
            clone = dict(room)
            clone["floor"] = storey.index
            clone["local_room_id"] = int(room["room_id"])
            clone["room_id"] = global_room_id(storey.index, int(room["room_id"]))
            furnishing_rooms.append(clone)

        areas = sum(float(room.get("area_m2") or 0.0) for room in storey.rooms)
        footprint = storey.plan.get("footprint_m") or {}
        footprint_area = float(footprint.get("width") or 0.0) * float(
            footprint.get("height") or 0.0
        )
        ratio = (areas / footprint_area) if footprint_area > 0 else None
        if ratio is not None and ratio > 1.08:
            warnings.append(
                f"{storey.name}: detected room area ({areas:.1f} m²) exceeds the "
                f"detected envelope ({footprint_area:.1f} m²); rooms may overlap."
            )

        storey_summaries.append(
            {
                "index": storey.index,
                "name": storey.name,
                "elevation_m": round(storey.elevation_m, 3),
                "height_m": round(storey_height_m, 3),
                "sheet": storey.sheet or None,
                "rooms": len(storey.rooms),
                "walls": len(storey.walls),
                "doorways": len(storey.doorways),
                "windows": len(storey.windows),
                "area_m2": round(areas, 2),
                "footprint_m": footprint or None,
                "area_ratio": round(ratio, 4) if ratio is not None else None,
                "scale_source": storey.plan.get("scale_source"),
                "scale_verified": storey.plan.get("scale_verified"),
                "scale_pixels_per_meter": storey.plan.get("scale_pixels_per_meter"),
                "connected": connected,
                "furnished_rooms": sum(
                    1
                    for room in (storey.furnishing.get("rooms") or [])
                    if room.get("status") in ("furnished", "partially_furnished")
                ),
            }
        )

    if ground_spawn is None:
        raise GeometryBuildError("Ground floor has no usable walkthrough spawn")

    ground_spawn = dict(ground_spawn)
    ground_spawn["floor"] = 0
    ground_spawn["room_id"] = global_room_id(0, int(ground_spawn["room_id"]))
    ground_spawn["position"] = [
        float(ground_spawn["position"][0]),
        0.0,
        float(ground_spawn["position"][2]),
    ]

    alignment = _envelope_alignment(ordered)
    stairs = {
        "reconstructed": False,
        "evidence": list(stair_evidence or []),
        "note": (
            "No stair geometry was reconstructed. The walkthrough provides an "
            "explicit floor switch so every reconstructed storey is reachable."
        ),
    }
    if len(ordered) > 1 and alignment["max_width_deviation"] > 0.15:
        warnings.append(
            "Upper storey envelope differs from the ground floor by "
            f"{alignment['max_width_deviation']:.0%}; verify the sheets belong to "
            "the same building and are drawn at the same scale."
        )

    collision = {
        "units": "meters",
        "walls": all_walls,
        "doors": all_doors,
        "rooms": all_rooms,
        "furniture": all_furniture,
        "spawn": ground_spawn,
        "floor": 0,
        "floors": storey_summaries,
        "footprint": (ordered[0].plan.get("footprint_m") or None),
        "wall_height": storey_height_m,
        "door_height": DOOR_HEIGHT,
        "player_radius": PLAYER_RADIUS,
        "vertical_circulation": stairs,
    }

    any_connected = any(entry["connected"] for entry in per_floor_connected)
    room_graph = {
        "nodes": all_nodes,
        "edges": all_edges,
        "floors": storey_summaries,
        "spawn_room": ground_spawn["room_id"],
        "spawn_floor": 0,
        "reachable_rooms": sorted(
            int(node_id)
            for entry in per_floor_connected
            for node_id in (
                [node["id"] for node in all_nodes if node["floor"] == entry["floor"]]
                if entry["connected"]
                else []
            )
        ),
        "per_floor": per_floor_connected,
        "connected": bool(per_floor_connected)
        and all(entry["connected"] for entry in per_floor_connected),
        "navigation_available": any_connected,
        "vertical_access": {
            "mode": "floor_switch",
            "stairs_reconstructed": False,
            "floors": len(ordered),
        },
    }

    house_model = {
        "version": 2,
        "storeys": storey_summaries,
        "aligned_exterior": alignment["max_width_deviation"] <= 0.15
        and alignment["max_depth_deviation"] <= 0.15,
        "envelope_alignment": alignment,
        "vertical_circulation": stairs,
        "spawn": ground_spawn,
    }

    furnishing = {
        "status": "completed",
        "style": style,
        "items": furnishing_items,
        "rooms": furnishing_rooms,
        "summary": {
            "items": len(furnishing_items),
            "collision_items": len(all_furniture),
            "rooms_total": len(all_nodes),
            "rooms_furnished": sum(
                1
                for room in furnishing_rooms
                if room.get("status") in ("furnished", "partially_furnished")
            ),
            "storeys": len(ordered),
            "style": style,
        },
    }

    checks = {
        "storeys": len(ordered),
        "storey_count_matches_request": None,
        "per_storey": [
            {
                "floor": entry["index"],
                "name": entry["name"],
                "rooms": entry["rooms"],
                "walls": entry["walls"],
                "doorways": entry["doorways"],
                "windows": entry["windows"],
                "area_m2": entry["area_m2"],
                "connected": connected["connected"],
            }
            for entry, connected in zip(storey_summaries, per_floor_connected)
        ],
        "envelope_alignment": {
            "max_width_deviation": alignment["max_width_deviation"],
            "max_depth_deviation": alignment["max_depth_deviation"],
        },
        "vertical_circulation": stairs["reconstructed"],
        "room_area_ratio": {
            str(entry["index"]): entry["area_ratio"] for entry in storey_summaries
        },
        "floor_elevations": {
            str(entry["index"]): entry["elevation_m"] for entry in storey_summaries
        },
    }

    return {
        "scene": combined,
        "vertex_count": int(total_vertices),
        "face_count": int(total_faces),
        "collision": collision,
        "room_graph": room_graph,
        "house_model": house_model,
        "furnishing": furnishing,
        "storeys": storey_summaries,
        "checks": checks,
        "warnings": warnings,
        "limitations": limitations,
    }
