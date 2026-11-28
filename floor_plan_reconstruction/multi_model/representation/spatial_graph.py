"""Topological Spatial Relationship Graph for Creston Building Representation.

Manages relational, containment, hosting, and adjacency topologies:
- Storey -> Rooms, Walls, Columns, Stairs
- Wall -> Openings (Doors, Windows)
- Room -> Furniture, Fixtures, Enclosing Walls
- Door -> Connected Rooms
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple

from .models import Door, Project, Room, Storey, Wall, Window


class RelationType(str, Enum):
    CONTAINS = "CONTAINS"
    HOSTED_BY = "HOSTED_BY"
    BOUNDS = "BOUNDS"
    ADJACENT_TO = "ADJACENT_TO"
    CONNECTS = "CONNECTS"


@dataclass
class GraphEdge:
    source_id: str
    target_id: str
    relation: RelationType
    properties: Dict[str, str] = field(default_factory=dict)


class SpatialRelationshipGraph:
    """Directed topological graph modeling architectural connectivity."""

    def __init__(self) -> None:
        self.nodes: Dict[str, dict] = {}  # id -> {type, metadata}
        self.adjacency: Dict[str, List[GraphEdge]] = {}
        self.reverse_adjacency: Dict[str, List[GraphEdge]] = {}

    def add_node(self, node_id: str, node_type: str, metadata: Optional[dict] = None) -> None:
        self.nodes[node_id] = {"type": node_type, "metadata": metadata or {}}
        if node_id not in self.adjacency:
            self.adjacency[node_id] = []
        if node_id not in self.reverse_adjacency:
            self.reverse_adjacency[node_id] = []

    def add_edge(self, source_id: str, target_id: str, relation: RelationType, properties: Optional[dict] = None) -> None:
        if source_id not in self.nodes or target_id not in self.nodes:
            return
        edge = GraphEdge(source_id=source_id, target_id=target_id, relation=relation, properties=properties or {})
        self.adjacency[source_id].append(edge)
        self.reverse_adjacency[target_id].append(edge)

    def get_related(self, node_id: str, relation: Optional[RelationType] = None, direction: str = "outgoing") -> List[str]:
        edges = self.adjacency.get(node_id, []) if direction == "outgoing" else self.reverse_adjacency.get(node_id, [])
        if relation is None:
            return [e.target_id if direction == "outgoing" else e.source_id for e in edges]
        return [e.target_id if direction == "outgoing" else e.source_id for e in edges if e.relation == relation]

    @classmethod
    def from_project(cls, project: Project) -> SpatialRelationshipGraph:
        graph = cls()
        graph.add_node(project.id, "Project", {"name": project.name})

        for b_id, bldg in project.buildings.items():
            graph.add_node(b_id, "Building", {"name": bldg.name})
            graph.add_edge(project.id, b_id, RelationType.CONTAINS)

            for s_id, storey in bldg.storeys.items():
                graph.add_node(s_id, "Storey", {"name": storey.name})
                graph.add_edge(b_id, s_id, RelationType.CONTAINS)

                # Walls
                for w_id, wall in storey.walls.items():
                    graph.add_node(w_id, "Wall", {"wall_type": wall.wall_type})
                    graph.add_edge(s_id, w_id, RelationType.CONTAINS)

                # Doors
                for d_id, door in storey.doors.items():
                    graph.add_node(d_id, "Door", {"door_type": door.door_type})
                    graph.add_edge(s_id, d_id, RelationType.CONTAINS)
                    if door.wall_id and door.wall_id in storey.walls:
                        graph.add_edge(d_id, door.wall_id, RelationType.HOSTED_BY)

                # Windows
                for win_id, window in storey.windows.items():
                    graph.add_node(win_id, "Window", {"window_type": window.window_type})
                    graph.add_edge(s_id, win_id, RelationType.CONTAINS)
                    if window.wall_id and window.wall_id in storey.walls:
                        graph.add_edge(win_id, window.wall_id, RelationType.HOSTED_BY)

                # Rooms
                for r_id, room in storey.rooms.items():
                    graph.add_node(r_id, "Room", {"name": room.name, "room_type": room.room_type})
                    graph.add_edge(s_id, r_id, RelationType.CONTAINS)

                    for f_id in room.furniture_ids:
                        if f_id in storey.furniture:
                            graph.add_node(f_id, "Furniture", {"asset_type": storey.furniture[f_id].asset_type})
                            graph.add_edge(r_id, f_id, RelationType.CONTAINS)

                    for fix_id in room.fixture_ids:
                        if fix_id in storey.fixtures:
                            graph.add_node(fix_id, "Fixture", {"fixture_type": storey.fixtures[fix_id].fixture_type})
                            graph.add_edge(r_id, fix_id, RelationType.CONTAINS)

                # Infer Room to Room connections via Doors
                cls._associate_doors_to_rooms(graph, storey)

        return graph

    @classmethod
    def _associate_doors_to_rooms(cls, graph: SpatialRelationshipGraph, storey: Storey) -> None:
        """Find rooms connected by doors by checking proximity to door position."""
        from shapely.geometry import Point, Polygon

        room_polys = {}
        for r_id, room in storey.rooms.items():
            if len(room.polygon) >= 3:
                try:
                    poly = Polygon(room.polygon)
                    if poly.is_valid:
                        room_polys[r_id] = poly
                except Exception:
                    pass

        for d_id, door in storey.doors.items():
            d_pt = Point(door.position.x, door.position.y)
            connected_rooms = []
            for r_id, poly in room_polys.items():
                # Distance to room boundary within 0.45m
                if poly.distance(d_pt) < 0.45 or poly.contains(d_pt):
                    connected_rooms.append(r_id)

            for r_id in connected_rooms:
                graph.add_edge(d_id, r_id, RelationType.CONNECTS)

            if len(connected_rooms) >= 2:
                graph.add_edge(connected_rooms[0], connected_rooms[1], RelationType.ADJACENT_TO, {"door_id": d_id})
                graph.add_edge(connected_rooms[1], connected_rooms[0], RelationType.ADJACENT_TO, {"door_id": d_id})

    def validate_spatial_integrity(self) -> List[str]:
        """Validate topological integrity: detect unhosted openings, isolated elements, etc."""
        issues: List[str] = []
        for node_id, data in self.nodes.items():
            ntype = data["type"]
            if ntype in ("Door", "Window"):
                hosts = self.get_related(node_id, RelationType.HOSTED_BY, direction="outgoing")
                if not hosts:
                    issues.append(f"{ntype} '{node_id}' is not hosted by any valid Wall.")
            elif ntype == "Room":
                parent = self.get_related(node_id, RelationType.CONTAINS, direction="incoming")
                if not parent:
                    issues.append(f"Room '{node_id}' has no containing Storey.")
        return issues
