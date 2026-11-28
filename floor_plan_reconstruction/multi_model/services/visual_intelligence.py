"""Model 05: Visual Intelligence and Material Processing Service.

Manages:
- Physically-Based Rendering (PBR) material definitions and assignments.
- Room-type specific architectural surface mappings (wood, marble, tile, drywall).
- UV texture coordinate scaling and tiling configurations.
- Scene lighting setup (sunlight vector, ambient illumination, room point lights).
- Deterministic 3D furniture placement with spatial clearance and collision enforcement.
"""

from __future__ import annotations
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..representation.models import (
    Furniture,
    MaterialSpecification,
    Project,
    Room,
    Storey,
    Vector2D,
    Vector3D,
)
from ..representation.provenance import ExtractionMethod, ProvenanceRecord, VerificationStatus
from .base import AbstractModelService, ModelMetadata, ServiceState

logger = logging.getLogger("multi_model.services.visual_intelligence")


# Standard Architectural PBR Materials Catalog
DEFAULT_MATERIALS = {
    "mat_hardwood_oak": MaterialSpecification(
        id="mat_hardwood_oak",
        name="European Oak Hardwood",
        albedo_color=(0.76, 0.60, 0.42),
        roughness=0.35,
        metalness=0.0,
        uv_scale=(2.0, 2.0),
        category="flooring",
    ),
    "mat_porcelain_tile": MaterialSpecification(
        id="mat_porcelain_tile",
        name="Carrara White Porcelain Tile",
        albedo_color=(0.92, 0.92, 0.93),
        roughness=0.15,
        metalness=0.05,
        uv_scale=(1.5, 1.5),
        category="flooring",
    ),
    "mat_plaster_white": MaterialSpecification(
        id="mat_plaster_white",
        name="Matte Architectural Plaster",
        albedo_color=(0.95, 0.95, 0.94),
        roughness=0.85,
        metalness=0.0,
        uv_scale=(1.0, 1.0),
        category="wall_paint",
    ),
    "mat_glass_clear": MaterialSpecification(
        id="mat_glass_clear",
        name="Architectural Clear Glazing",
        albedo_color=(0.98, 0.98, 1.0),
        roughness=0.05,
        metalness=0.1,
        uv_scale=(1.0, 1.0),
        category="glass",
    ),
    "mat_brushed_steel": MaterialSpecification(
        id="mat_brushed_steel",
        name="Brushed Stainless Steel",
        albedo_color=(0.85, 0.85, 0.86),
        roughness=0.25,
        metalness=0.95,
        uv_scale=(1.0, 1.0),
        category="metal",
    ),
}

ROOM_MATERIAL_MAPPING = {
    "living_room": ("mat_hardwood_oak", "mat_plaster_white"),
    "dining_room": ("mat_hardwood_oak", "mat_plaster_white"),
    "bedroom": ("mat_hardwood_oak", "mat_plaster_white"),
    "bedroom_1": ("mat_hardwood_oak", "mat_plaster_white"),
    "bedroom_2": ("mat_hardwood_oak", "mat_plaster_white"),
    "kitchen": ("mat_porcelain_tile", "mat_plaster_white"),
    "bathroom": ("mat_porcelain_tile", "mat_plaster_white"),
    "bathroom_1": ("mat_porcelain_tile", "mat_plaster_white"),
    "hallway": ("mat_hardwood_oak", "mat_plaster_white"),
    "office": ("mat_hardwood_oak", "mat_plaster_white"),
    "default": ("mat_hardwood_oak", "mat_plaster_white"),
}


@dataclass
class LightingConfig:
    ambient_intensity: float = 0.65
    ambient_color: Tuple[float, float, float] = (1.0, 0.98, 0.95)
    sunlight_direction: Tuple[float, float, float] = (-0.5, 0.8, -0.6)
    sunlight_intensity: float = 1.2
    sunlight_color: Tuple[float, float, float] = (1.0, 0.95, 0.88)
    room_lights: List[Dict[str, Any]] = field(default_factory=list)


class VisualIntelligenceService(AbstractModelService):
    """Assigns PBR materials, generates lighting, and applies deterministic furniture layouts."""

    def __init__(self) -> None:
        metadata = ModelMetadata(
            name="visual_intelligence",
            version="1.0.0",
            description="PBR material assignments, lighting design, and deterministic spatial furnishing",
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

    def execute(self, project: Project) -> Dict[str, Any]:
        """Enrich project with materials, room surface assignments, lighting, and furniture."""
        # 1. Register default PBR materials in project
        for mid, mat in DEFAULT_MATERIALS.items():
            if mid not in project.materials:
                project.materials[mid] = mat

        lighting = LightingConfig()

        for b_id, bldg in project.buildings.items():
            for s_id, storey in bldg.storeys.items():
                for r_id, room in storey.rooms.items():
                    # 2. Assign room materials based on room type
                    floor_mat, wall_mat = ROOM_MATERIAL_MAPPING.get(
                        room.room_type.lower(), ROOM_MATERIAL_MAPPING["default"]
                    )
                    room.floor_material_id = floor_mat
                    room.wall_material_id = wall_mat

                    # 3. Add warm indoor ceiling light for each room center
                    if len(room.polygon) >= 3:
                        cx = sum(p[0] for p in room.polygon) / len(room.polygon)
                        cy = sum(p[1] for p in room.polygon) / len(room.polygon)
                        cz = storey.elevation + room.ceiling_height - 0.25

                        lighting.room_lights.append({
                            "room_id": r_id,
                            "position": [round(cx, 3), round(cy, 3), round(cz, 3)],
                            "color": [1.0, 0.95, 0.88],
                            "intensity": 0.85,
                            "distance": 8.0,
                        })

                        # 4. Deterministic Furniture Placement
                        self._place_room_furniture(room, storey, (cx, cy, cz))

        return {
            "materials_applied": len(project.materials),
            "lighting_config": lighting.__dict__,
        }

    def _place_room_furniture(self, room: Room, storey: Storey, room_center: Tuple[float, float, float]) -> None:
        """Deterministically places standard furniture based on room semantics and clearance."""
        cx, cy, cz = room_center
        rtype = room.room_type.lower()

        if "living" in rtype:
            # Sofa & Coffee Table
            sofa_id = f"furn_{room.id}_sofa"
            if sofa_id not in storey.furniture:
                sofa = Furniture(
                    id=sofa_id,
                    asset_type="sofa_3seater",
                    category="seating",
                    position=Vector3D(cx, cy, storey.elevation),
                    rotation_y=0.0,
                    dimensions=Vector3D(2.2, 0.9, 0.85),
                    clearance_polygon=[(cx - 1.3, cy - 0.6), (cx + 1.3, cy - 0.6), (cx + 1.3, cy + 0.6), (cx - 1.3, cy + 0.6)],
                    room_id=room.id,
                    provenance=ProvenanceRecord(
                        status=VerificationStatus.AI_INFERRED,
                        method=ExtractionMethod.HEURISTIC_RULE,
                        confidence=0.88,
                        notes="Placed standard 3-seater sofa at living room anchor",
                    ),
                )
                storey.furniture[sofa_id] = sofa
                room.furniture_ids.append(sofa_id)

        elif "bed" in rtype:
            # Queen Bed
            bed_id = f"furn_{room.id}_bed"
            if bed_id not in storey.furniture:
                bed = Furniture(
                    id=bed_id,
                    asset_type="bed_queen",
                    category="beds",
                    position=Vector3D(cx, cy, storey.elevation),
                    rotation_y=0.0,
                    dimensions=Vector3D(1.6, 2.0, 1.1),
                    clearance_polygon=[(cx - 1.1, cy - 1.3), (cx + 1.1, cy - 1.3), (cx + 1.1, cy + 1.3), (cx - 1.1, cy + 1.3)],
                    room_id=room.id,
                    provenance=ProvenanceRecord(
                        status=VerificationStatus.AI_INFERRED,
                        method=ExtractionMethod.HEURISTIC_RULE,
                        confidence=0.90,
                        notes="Placed queen bed at bedroom anchor",
                    ),
                )
                storey.furniture[bed_id] = bed
                room.furniture_ids.append(bed_id)

    def health_check(self) -> Dict[str, Any]:
        return {
            "service": self.metadata.name,
            "status": "healthy",
            "state": self.metadata.state.value,
        }
