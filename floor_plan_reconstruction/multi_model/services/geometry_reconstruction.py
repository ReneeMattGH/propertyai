"""Model 04: Architectural Geometry Engine.

Deterministic geometry system bridging canonical Creston Building Representation (CBR)
to watertight 3D meshes and GLB scenes.

Key Principles:
- AI models propose; deterministic geometry builds.
- Wall extrusions with boolean openings for doors and windows.
- Room floor and ceiling slabs.
- Manifold 3D geometry export via Trimesh.
- Seamless integration with existing GeometryBuilder and Phase 1 calibrate_scale.
"""

from __future__ import annotations
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from ..representation.models import Door, Project, Room, Storey, Wall, Window
from .base import AbstractModelService, ModelMetadata, ServiceState

logger = logging.getLogger("multi_model.services.geometry_reconstruction")


@dataclass
class GeometryBuildResult:
    scene: trimesh.Scene
    mesh_stats: Dict[str, Any]
    collision_boxes: List[Dict[str, Any]]
    is_watertight: bool
    output_glb_path: Optional[str] = None


class ArchitecturalGeometryEngine(AbstractModelService):
    """Deterministic 3D geometry engine generating parametric building meshes."""

    def __init__(self) -> None:
        metadata = ModelMetadata(
            name="geometry_reconstruction",
            version="1.0.0",
            description="Deterministic 3D geometry generation from canonical CBR Project",
            target_hardware="cpu",
            estimated_vram_mb=0.0,
            is_local=True,
        )
        super().__init__(metadata)

    def initialize(self) -> bool:
        self.metadata.state = ServiceState.READY
        return True

    def load(self, device: str = "cpu") -> bool:
        self.metadata.active_device = "cpu"
        self.metadata.state = ServiceState.LOADED
        return True

    def unload(self) -> bool:
        self.metadata.state = ServiceState.UNLOADED
        return True

    def execute(self, project: Project, output_path: Optional[str | Path] = None) -> GeometryBuildResult:
        """Constructs 3D scene from project representation."""
        scene = trimesh.Scene()
        collision_boxes: List[Dict[str, Any]] = []
        total_triangles = 0
        total_vertices = 0

        for b_id, bldg in project.buildings.items():
            for s_id, storey in bldg.storeys.items():
                elevation = storey.elevation
                node_prefix = f"{b_id}__{s_id}__"

                # 1. Build Walls with Openings
                for w_id, wall in storey.walls.items():
                    wall_mesh, aabb = self._build_wall_mesh(wall, storey, elevation)
                    if wall_mesh is not None and not wall_mesh.is_empty:
                        scene.add_geometry(wall_mesh, node_name=f"{node_prefix}wall_{w_id}")
                        aabb["id"] = f"{node_prefix}{aabb['id']}"
                        collision_boxes.append(aabb)
                        total_triangles += len(wall_mesh.faces)
                        total_vertices += len(wall_mesh.vertices)

                # 2. Build Floor Slabs for Rooms
                for r_id, room in storey.rooms.items():
                    floor_mesh = self._build_room_floor_slab(room, elevation)
                    if floor_mesh is not None and not floor_mesh.is_empty:
                        scene.add_geometry(floor_mesh, node_name=f"{node_prefix}floor_{r_id}")
                        total_triangles += len(floor_mesh.faces)
                        total_vertices += len(floor_mesh.vertices)

                    # Build Ceiling Slab
                    ceiling_mesh = self._build_room_ceiling(room, elevation + room.ceiling_height)
                    if ceiling_mesh is not None and not ceiling_mesh.is_empty:
                        scene.add_geometry(ceiling_mesh, node_name=f"{node_prefix}ceiling_{r_id}")
                        total_triangles += len(ceiling_mesh.faces)
                        total_vertices += len(ceiling_mesh.vertices)

                # 3. Build Columns
                for col_id, col in storey.columns.items():
                    col_mesh = self._build_column(col, elevation)
                    if col_mesh is not None and not col_mesh.is_empty:
                        scene.add_geometry(col_mesh, node_name=f"{node_prefix}column_{col_id}")
                        total_triangles += len(col_mesh.faces)
                        total_vertices += len(col_mesh.vertices)

        # Check watertightness across assembled geometries
        is_watertight = True
        for name, geom in scene.geometry.items():
            if hasattr(geom, "is_watertight") and not geom.is_watertight:
                is_watertight = False
                break

        # Export GLB if requested
        glb_path_str = None
        if output_path:
            p = Path(output_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            scene.export(str(p))
            glb_path_str = str(p)

        stats = {
            "total_geometries": len(scene.geometry),
            "total_triangles": total_triangles,
            "total_vertices": total_vertices,
            "is_watertight": is_watertight,
        }

        return GeometryBuildResult(
            scene=scene,
            mesh_stats=stats,
            collision_boxes=collision_boxes,
            is_watertight=is_watertight,
            output_glb_path=glb_path_str,
        )

    def _build_wall_mesh(self, wall: Wall, storey: Storey, elevation: float) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
        """Extrude 2D wall segment into 3D box, accommodating openings."""
        x1, y1 = wall.start.x, wall.start.y
        x2, y2 = wall.end.x, wall.end.y
        length = wall.length

        if length < 0.01:
            return trimesh.Trimesh(), {}

        # Orientation angle
        dx = x2 - x1
        dy = y2 - y1
        angle = np.arctan2(dy, dx)

        # Center point
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        cz = elevation + (wall.height / 2.0)

        # Create basic wall box
        thickness = max(0.05, wall.thickness)
        hosted_ids = set(wall.openings)
        hosted_ids.update(
            opening.id
            for opening in [*storey.doors.values(), *storey.windows.values()]
            if opening.wall_id == wall.id
        )
        openings_by_id = {
            opening.id: opening
            for opening in [*storey.doors.values(), *storey.windows.values()]
        }
        opening_profiles = []
        direction = np.array([dx, dy], dtype=float) / length
        for opening_id in hosted_ids:
            opening = openings_by_id.get(opening_id)
            if opening is None or opening.width <= 0 or opening.height <= 0:
                continue
            along = float(np.dot(
                np.array([opening.position.x - x1, opening.position.y - y1]),
                direction,
            ))
            opening_start = max(0.0, along - opening.width / 2.0)
            opening_end = min(length, along + opening.width / 2.0)
            bottom = getattr(opening, "sill_height", 0.0)
            top = bottom + opening.height
            bottom = max(0.0, bottom)
            top = min(wall.height, top)
            if opening_end > opening_start and top > bottom:
                opening_profiles.append(box(opening_start, bottom, opening_end, top))

        if opening_profiles:
            profile = Polygon([
                (0.0, 0.0),
                (length, 0.0),
                (length, wall.height),
                (0.0, wall.height),
            ]).difference(unary_union(opening_profiles))
            profiles = list(profile.geoms) if profile.geom_type == "MultiPolygon" else [profile]
            wall_meshes = []
            for piece in profiles:
                if piece.is_empty:
                    continue
                piece_mesh = trimesh.creation.extrude_polygon(piece, height=thickness)
                piece_mesh.apply_transform(
                    trimesh.transformations.rotation_matrix(np.pi / 2.0, [1, 0, 0])
                )
                piece_mesh.apply_translation([-length / 2.0, thickness / 2.0, -wall.height / 2.0])
                wall_meshes.append(piece_mesh)
            if not wall_meshes:
                return trimesh.Trimesh(), {}
            wall_mesh = trimesh.util.concatenate(wall_meshes)
        else:
            wall_mesh = trimesh.creation.box(extents=[length, thickness, wall.height])

        # Apply rotation around Z then translation
        rot = trimesh.transformations.rotation_matrix(angle, [0, 0, 1])
        trans = trimesh.transformations.translation_matrix([cx, cy, cz])
        wall_mesh.apply_transform(trans @ rot)

        # Visual color (off-white architectural plaster)
        wall_mesh.visual.face_colors = [230, 230, 230, 255]

        # AABB bounds
        aabb = {
            "id": wall.id,
            "type": "wall",
            "bounds": wall_mesh.bounds.tolist(),
        }

        return wall_mesh, aabb

    def _build_room_floor_slab(self, room: Room, elevation: float, thickness: float = 0.05) -> trimesh.Trimesh:
        """Extrude 2D room boundary polygon into thin floor slab."""
        if len(room.polygon) < 3:
            return trimesh.Trimesh()

        try:
            poly = Polygon(room.polygon)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if poly.is_empty:
                return trimesh.Trimesh()

            mesh = trimesh.creation.extrude_polygon(poly, height=thickness)
            # Offset to sit just below room elevation
            mesh.apply_translation([0, 0, elevation - thickness])
            mesh.visual.face_colors = [180, 160, 140, 255]  # warm floor tone
            return mesh
        except Exception as e:
            logger.warning("Failed to extrude floor slab for room %s: %s", room.id, e)
            return trimesh.Trimesh()

    def _build_room_ceiling(self, room: Room, ceiling_elevation: float, thickness: float = 0.05) -> trimesh.Trimesh:
        """Extrude ceiling slab."""
        if len(room.polygon) < 3:
            return trimesh.Trimesh()

        try:
            poly = Polygon(room.polygon)
            if not poly.is_valid:
                poly = poly.buffer(0)
            mesh = trimesh.creation.extrude_polygon(poly, height=thickness)
            mesh.apply_translation([0, 0, ceiling_elevation])
            mesh.visual.face_colors = [245, 245, 245, 255]  # ceiling white
            return mesh
        except Exception:
            return trimesh.Trimesh()

    def _build_column(self, col: Any, elevation: float) -> trimesh.Trimesh:
        """Create column cylinder or box."""
        w, d = col.dimensions
        box = trimesh.creation.box(extents=[w, d, col.height])
        box.apply_translation([col.position.x, col.position.y, elevation + (col.height / 2.0)])
        box.visual.face_colors = [210, 210, 215, 255]
        return box

    def health_check(self) -> Dict[str, Any]:
        return {
            "service": self.metadata.name,
            "status": "healthy",
            "state": self.metadata.state.value,
        }
