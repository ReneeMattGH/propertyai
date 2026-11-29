"""Canonical typed architectural domain models for Creston Building Representation (CBR).

Covers all primary architectural entities:
- Project, Site, Building, Storey
- Room, Zone, FloorSlab, Ceiling, Roof
- Wall, Door, Window, Column, Beam, Stairs
- Furniture, Fixture, MaterialSpecification

Every entity carries a ProvenanceRecord to ensure strict dimensional and architectural traceability.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .provenance import ExtractionMethod, ProvenanceRecord, VerificationStatus


@dataclass
class Vector2D:
    x: float
    y: float

    def to_tuple(self) -> Tuple[float, float]:
        return (self.x, self.y)

    def to_dict(self) -> dict[str, float]:
        return {"x": round(self.x, 4), "y": round(self.y, 4)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Vector2D:
        return cls(x=float(data["x"]), y=float(data["y"]))


@dataclass
class Vector3D:
    x: float
    y: float
    z: float

    def to_tuple(self) -> Tuple[float, float, float]:
        return (self.x, self.y, self.z)

    def to_dict(self) -> dict[str, float]:
        return {"x": round(self.x, 4), "y": round(self.y, 4), "z": round(self.z, 4)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Vector3D:
        return cls(x=float(data["x"]), y=float(data["y"]), z=float(data["z"]))


@dataclass
class BoundingBox2D:
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return max(0.0, self.max_x - self.min_x)

    @property
    def height(self) -> float:
        return max(0.0, self.max_y - self.min_y)

    def to_dict(self) -> dict[str, float]:
        return {
            "min_x": round(self.min_x, 4),
            "min_y": round(self.min_y, 4),
            "max_x": round(self.max_x, 4),
            "max_y": round(self.max_y, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BoundingBox2D:
        return cls(
            min_x=float(data["min_x"]),
            min_y=float(data["min_y"]),
            max_x=float(data["max_x"]),
            max_y=float(data["max_y"]),
        )


@dataclass
class BoundingBox3D:
    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float

    @property
    def width(self) -> float:
        return max(0.0, self.max_x - self.min_x)

    @property
    def depth(self) -> float:
        return max(0.0, self.max_y - self.min_y)

    @property
    def height(self) -> float:
        return max(0.0, self.max_z - self.min_z)

    def to_dict(self) -> dict[str, float]:
        return {
            "min_x": round(self.min_x, 4),
            "min_y": round(self.min_y, 4),
            "min_z": round(self.min_z, 4),
            "max_x": round(self.max_x, 4),
            "max_y": round(self.max_y, 4),
            "max_z": round(self.max_z, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BoundingBox3D:
        return cls(
            min_x=float(data["min_x"]),
            min_y=float(data["min_y"]),
            min_z=float(data.get("min_z", 0.0)),
            max_x=float(data["max_x"]),
            max_y=float(data["max_y"]),
            max_z=float(data.get("max_z", 0.0)),
        )


@dataclass
class MaterialSpecification:
    """PBR material definition for architectural surfaces."""
    id: str
    name: str
    albedo_color: Tuple[float, float, float] = (0.8, 0.8, 0.8)
    roughness: float = 0.5
    metalness: float = 0.0
    normal_map_path: Optional[str] = None
    albedo_texture_path: Optional[str] = None
    roughness_texture_path: Optional[str] = None
    uv_scale: Tuple[float, float] = (1.0, 1.0)
    category: str = "general"  # flooring, wall_paint, glass, wood, metal, masonry
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "albedo_color": list(self.albedo_color),
            "roughness": round(self.roughness, 3),
            "metalness": round(self.metalness, 3),
            "normal_map_path": self.normal_map_path,
            "albedo_texture_path": self.albedo_texture_path,
            "roughness_texture_path": self.roughness_texture_path,
            "uv_scale": list(self.uv_scale),
            "category": self.category,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MaterialSpecification:
        return cls(
            id=data["id"],
            name=data["name"],
            albedo_color=tuple(data.get("albedo_color", [0.8, 0.8, 0.8])),
            roughness=float(data.get("roughness", 0.5)),
            metalness=float(data.get("metalness", 0.0)),
            normal_map_path=data.get("normal_map_path"),
            albedo_texture_path=data.get("albedo_texture_path"),
            roughness_texture_path=data.get("roughness_texture_path"),
            uv_scale=tuple(data.get("uv_scale", [1.0, 1.0])),
            category=data.get("category", "general"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Wall:
    id: str
    start: Vector2D
    end: Vector2D
    thickness: float = 0.15  # metres
    height: float = 2.80     # metres
    wall_type: str = "interior"  # exterior, interior, partition, curtain, retaining
    material_id: Optional[str] = None
    openings: List[str] = field(default_factory=list)  # Door and window IDs hosted on this wall
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    @property
    def length(self) -> float:
        import math
        return math.hypot(self.end.x - self.start.x, self.end.y - self.start.y)

    @property
    def start_point(self) -> Vector2D:
        return self.start

    @property
    def end_point(self) -> Vector2D:
        return self.end

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start": self.start.to_dict(),
            "end": self.end.to_dict(),
            "thickness": round(self.thickness, 4),
            "height": round(self.height, 4),
            "wall_type": self.wall_type,
            "material_id": self.material_id,
            "openings": self.openings,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Wall:
        return cls(
            id=data["id"],
            start=Vector2D.from_dict(data["start"]),
            end=Vector2D.from_dict(data["end"]),
            thickness=float(data.get("thickness", 0.15)),
            height=float(data.get("height", 2.8)),
            wall_type=data.get("wall_type", "interior"),
            material_id=data.get("material_id"),
            openings=data.get("openings", []),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Door:
    id: str
    position: Vector2D       # centre point on floor plane
    width: float = 0.90      # metres
    height: float = 2.10     # metres
    wall_id: Optional[str] = None
    door_type: str = "single"  # single, double, sliding, pocket, bifold
    swing_direction: Optional[str] = "inward_right"  # inward_left, inward_right, outward_left, outward_right
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "position": self.position.to_dict(),
            "width": round(self.width, 4),
            "height": round(self.height, 4),
            "wall_id": self.wall_id,
            "door_type": self.door_type,
            "swing_direction": self.swing_direction,
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Door:
        return cls(
            id=data["id"],
            position=Vector2D.from_dict(data["position"]),
            width=float(data.get("width", 0.90)),
            height=float(data.get("height", 2.10)),
            wall_id=data.get("wall_id"),
            door_type=data.get("door_type", "single"),
            swing_direction=data.get("swing_direction"),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Window:
    id: str
    position: Vector2D
    width: float = 1.20      # metres
    height: float = 1.40     # metres
    sill_height: float = 0.90  # metres above floor
    wall_id: Optional[str] = None
    window_type: str = "casement"  # casement, fixed, double_hung, sliding, awning
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "position": self.position.to_dict(),
            "width": round(self.width, 4),
            "height": round(self.height, 4),
            "sill_height": round(self.sill_height, 4),
            "wall_id": self.wall_id,
            "window_type": self.window_type,
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Window:
        return cls(
            id=data["id"],
            position=Vector2D.from_dict(data["position"]),
            width=float(data.get("width", 1.20)),
            height=float(data.get("height", 1.40)),
            sill_height=float(data.get("sill_height", 0.90)),
            wall_id=data.get("wall_id"),
            window_type=data.get("window_type", "casement"),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Column:
    id: str
    position: Vector2D
    shape: str = "rectangular"  # rectangular, circular
    dimensions: Tuple[float, float] = (0.30, 0.30)
    height: float = 2.80
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "position": self.position.to_dict(),
            "shape": self.shape,
            "dimensions": list(self.dimensions),
            "height": round(self.height, 4),
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Column:
        return cls(
            id=data["id"],
            position=Vector2D.from_dict(data["position"]),
            shape=data.get("shape", "rectangular"),
            dimensions=tuple(data.get("dimensions", [0.3, 0.3])),
            height=float(data.get("height", 2.8)),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Beam:
    id: str
    start: Vector3D
    end: Vector3D
    profile: Tuple[float, float] = (0.20, 0.40)  # width x depth
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start": self.start.to_dict(),
            "end": self.end.to_dict(),
            "profile": list(self.profile),
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Beam:
        return cls(
            id=data["id"],
            start=Vector3D.from_dict(data["start"]),
            end=Vector3D.from_dict(data["end"]),
            profile=tuple(data.get("profile", [0.2, 0.4])),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Stairs:
    id: str
    footprint_polygon: List[Tuple[float, float]]
    total_rise: float = 2.80
    total_run: float = 3.50
    num_risers: int = 16
    num_treads: int = 15
    flight_type: str = "straight"  # straight, l_shape, u_shape, spiral
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "footprint_polygon": [[round(x, 4), round(y, 4)] for x, y in self.footprint_polygon],
            "total_rise": round(self.total_rise, 4),
            "total_run": round(self.total_run, 4),
            "num_risers": self.num_risers,
            "num_treads": self.num_treads,
            "flight_type": self.flight_type,
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Stairs:
        return cls(
            id=data["id"],
            footprint_polygon=[(float(pt[0]), float(pt[1])) for pt in data["footprint_polygon"]],
            total_rise=float(data.get("total_rise", 2.8)),
            total_run=float(data.get("total_run", 3.5)),
            num_risers=int(data.get("num_risers", 16)),
            num_treads=int(data.get("num_treads", 15)),
            flight_type=data.get("flight_type", "straight"),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Room:
    id: str
    name: str
    room_type: str  # living_room, bedroom, bathroom, kitchen, dining_room, hallway, office, storage
    polygon: List[Tuple[float, float]]  # 2D coordinates in metres
    area_m2: float = 0.0
    ceiling_height: float = 2.80
    floor_material_id: Optional[str] = None
    wall_material_id: Optional[str] = None
    ceiling_material_id: Optional[str] = None
    furniture_ids: List[str] = field(default_factory=list)
    fixture_ids: List[str] = field(default_factory=list)
    space_labels: List[str] = field(default_factory=list)
    dimension_estimate_m: Optional[Dict[str, Any]] = None
    uncertainty: Dict[str, Any] = field(default_factory=dict)
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def calculate_area(self) -> float:
        """Calculate polygon area via shoelace formula."""
        if len(self.polygon) < 3:
            return 0.0
        n = len(self.polygon)
        area = 0.0
        for i in range(n):
            j = (i + 1) % n
            area += self.polygon[i][0] * self.polygon[j][1]
            area -= self.polygon[j][0] * self.polygon[i][1]
        self.area_m2 = abs(area) / 2.0
        return self.area_m2

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "room_type": self.room_type,
            "polygon": [[round(x, 4), round(y, 4)] for x, y in self.polygon],
            "area_m2": round(self.area_m2, 4),
            "ceiling_height": round(self.ceiling_height, 4),
            "floor_material_id": self.floor_material_id,
            "wall_material_id": self.wall_material_id,
            "ceiling_material_id": self.ceiling_material_id,
            "furniture_ids": self.furniture_ids,
            "fixture_ids": self.fixture_ids,
            "space_labels": self.space_labels,
            "dimension_estimate_m": self.dimension_estimate_m,
            "uncertainty": self.uncertainty,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Room:
        r = cls(
            id=data["id"],
            name=data["name"],
            room_type=data.get("room_type", "general"),
            polygon=[(float(pt[0]), float(pt[1])) for pt in data["polygon"]],
            area_m2=float(data.get("area_m2", 0.0)),
            ceiling_height=float(data.get("ceiling_height", 2.8)),
            floor_material_id=data.get("floor_material_id"),
            wall_material_id=data.get("wall_material_id"),
            ceiling_material_id=data.get("ceiling_material_id"),
            furniture_ids=data.get("furniture_ids", []),
            fixture_ids=data.get("fixture_ids", []),
            space_labels=data.get("space_labels", []),
            dimension_estimate_m=data.get("dimension_estimate_m"),
            uncertainty=data.get("uncertainty", {}),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )
        if r.area_m2 == 0.0 and len(r.polygon) >= 3:
            r.calculate_area()
        return r


@dataclass
class FloorSlab:
    id: str
    polygon: List[Tuple[float, float]]
    thickness: float = 0.20
    elevation: float = 0.0
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "polygon": [[round(x, 4), round(y, 4)] for x, y in self.polygon],
            "thickness": round(self.thickness, 4),
            "elevation": round(self.elevation, 4),
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FloorSlab:
        return cls(
            id=data["id"],
            polygon=[(float(pt[0]), float(pt[1])) for pt in data["polygon"]],
            thickness=float(data.get("thickness", 0.2)),
            elevation=float(data.get("elevation", 0.0)),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Ceiling:
    id: str
    polygon: List[Tuple[float, float]]
    elevation: float = 2.80
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "polygon": [[round(x, 4), round(y, 4)] for x, y in self.polygon],
            "elevation": round(self.elevation, 4),
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Ceiling:
        return cls(
            id=data["id"],
            polygon=[(float(pt[0]), float(pt[1])) for pt in data["polygon"]],
            elevation=float(data.get("elevation", 2.8)),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Roof:
    id: str
    roof_type: str = "flat"  # flat, gable, hip, mansard, shed
    polygon: List[Tuple[float, float]] = field(default_factory=list)
    pitch_degrees: float = 0.0
    material_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "roof_type": self.roof_type,
            "polygon": [[round(x, 4), round(y, 4)] for x, y in self.polygon],
            "pitch_degrees": round(self.pitch_degrees, 2),
            "material_id": self.material_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Roof:
        return cls(
            id=data["id"],
            roof_type=data.get("roof_type", "flat"),
            polygon=[(float(pt[0]), float(pt[1])) for pt in data.get("polygon", [])],
            pitch_degrees=float(data.get("pitch_degrees", 0.0)),
            material_id=data.get("material_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Furniture:
    id: str
    asset_type: str        # e.g. "bed_double", "sofa_3seater", "dining_table"
    category: str          # seating, beds, tables, storage, electronics
    position: Vector3D     # metres (x, y, z)
    rotation_y: float = 0.0  # radians
    dimensions: Vector3D = field(default_factory=lambda: Vector3D(1.0, 1.0, 0.8))  # width, length, height
    clearance_polygon: List[Tuple[float, float]] = field(default_factory=list)
    room_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "asset_type": self.asset_type,
            "category": self.category,
            "position": self.position.to_dict(),
            "rotation_y": round(self.rotation_y, 4),
            "dimensions": self.dimensions.to_dict(),
            "clearance_polygon": [[round(x, 4), round(y, 4)] for x, y in self.clearance_polygon],
            "room_id": self.room_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Furniture:
        return cls(
            id=data["id"],
            asset_type=data["asset_type"],
            category=data.get("category", "general"),
            position=Vector3D.from_dict(data["position"]),
            rotation_y=float(data.get("rotation_y", 0.0)),
            dimensions=Vector3D.from_dict(data.get("dimensions", {"x": 1.0, "y": 1.0, "z": 0.8})),
            clearance_polygon=[(float(pt[0]), float(pt[1])) for pt in data.get("clearance_polygon", [])],
            room_id=data.get("room_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Fixture:
    id: str
    fixture_type: str  # sink, toilet, bathtub, shower, kitchen_sink, stove
    position: Vector3D
    dimensions: Vector3D = field(default_factory=lambda: Vector3D(0.6, 0.6, 0.8))
    rotation_y: float = 0.0
    room_id: Optional[str] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "fixture_type": self.fixture_type,
            "position": self.position.to_dict(),
            "dimensions": self.dimensions.to_dict(),
            "rotation_y": round(self.rotation_y, 4),
            "room_id": self.room_id,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Fixture:
        return cls(
            id=data["id"],
            fixture_type=data["fixture_type"],
            position=Vector3D.from_dict(data["position"]),
            dimensions=Vector3D.from_dict(data.get("dimensions", {"x": 0.6, "y": 0.6, "z": 0.8})),
            rotation_y=float(data.get("rotation_y", 0.0)),
            room_id=data.get("room_id"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Storey:
    id: str
    name: str = "Ground Floor"
    elevation: float = 0.0
    height: float = 2.80
    rooms: Dict[str, Room] = field(default_factory=dict)
    walls: Dict[str, Wall] = field(default_factory=dict)
    doors: Dict[str, Door] = field(default_factory=dict)
    windows: Dict[str, Window] = field(default_factory=dict)
    columns: Dict[str, Column] = field(default_factory=dict)
    beams: Dict[str, Beam] = field(default_factory=dict)
    stairs: Dict[str, Stairs] = field(default_factory=dict)
    floor_slabs: Dict[str, FloorSlab] = field(default_factory=dict)
    ceilings: Dict[str, Ceiling] = field(default_factory=dict)
    furniture: Dict[str, Furniture] = field(default_factory=dict)
    fixtures: Dict[str, Fixture] = field(default_factory=dict)
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "elevation": round(self.elevation, 4),
            "height": round(self.height, 4),
            "rooms": {k: v.to_dict() for k, v in self.rooms.items()},
            "walls": {k: v.to_dict() for k, v in self.walls.items()},
            "doors": {k: v.to_dict() for k, v in self.doors.items()},
            "windows": {k: v.to_dict() for k, v in self.windows.items()},
            "columns": {k: v.to_dict() for k, v in self.columns.items()},
            "beams": {k: v.to_dict() for k, v in self.beams.items()},
            "stairs": {k: v.to_dict() for k, v in self.stairs.items()},
            "floor_slabs": {k: v.to_dict() for k, v in self.floor_slabs.items()},
            "ceilings": {k: v.to_dict() for k, v in self.ceilings.items()},
            "furniture": {k: v.to_dict() for k, v in self.furniture.items()},
            "fixtures": {k: v.to_dict() for k, v in self.fixtures.items()},
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Storey:
        return cls(
            id=data["id"],
            name=data.get("name", "Ground Floor"),
            elevation=float(data.get("elevation", 0.0)),
            height=float(data.get("height", 2.80)),
            rooms={k: Room.from_dict(v) for k, v in data.get("rooms", {}).items()},
            walls={k: Wall.from_dict(v) for k, v in data.get("walls", {}).items()},
            doors={k: Door.from_dict(v) for k, v in data.get("doors", {}).items()},
            windows={k: Window.from_dict(v) for k, v in data.get("windows", {}).items()},
            columns={k: Column.from_dict(v) for k, v in data.get("columns", {}).items()},
            beams={k: Beam.from_dict(v) for k, v in data.get("beams", {}).items()},
            stairs={k: Stairs.from_dict(v) for k, v in data.get("stairs", {}).items()},
            floor_slabs={k: FloorSlab.from_dict(v) for k, v in data.get("floor_slabs", {}).items()},
            ceilings={k: Ceiling.from_dict(v) for k, v in data.get("ceilings", {}).items()},
            furniture={k: Furniture.from_dict(v) for k, v in data.get("furniture", {}).items()},
            fixtures={k: Fixture.from_dict(v) for k, v in data.get("fixtures", {}).items()},
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Building:
    id: str
    name: str = "Main Building"
    building_type: str = "residential"  # residential, commercial, industrial, mixed_use
    storeys: Dict[str, Storey] = field(default_factory=dict)
    roofs: Dict[str, Roof] = field(default_factory=dict)
    footprint_polygon: List[Tuple[float, float]] = field(default_factory=list)
    total_area_m2: float = 0.0
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def calculate_total_area(self) -> float:
        total = 0.0
        for storey in self.storeys.values():
            for room in storey.rooms.values():
                total += room.area_m2
        self.total_area_m2 = total
        return total

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "building_type": self.building_type,
            "storeys": {k: v.to_dict() for k, v in self.storeys.items()},
            "roofs": {k: v.to_dict() for k, v in self.roofs.items()},
            "footprint_polygon": [[round(x, 4), round(y, 4)] for x, y in self.footprint_polygon],
            "total_area_m2": round(self.total_area_m2, 4),
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Building:
        b = cls(
            id=data["id"],
            name=data.get("name", "Main Building"),
            building_type=data.get("building_type", "residential"),
            storeys={k: Storey.from_dict(v) for k, v in data.get("storeys", {}).items()},
            roofs={k: Roof.from_dict(v) for k, v in data.get("roofs", {}).items()},
            footprint_polygon=[(float(pt[0]), float(pt[1])) for pt in data.get("footprint_polygon", [])],
            total_area_m2=float(data.get("total_area_m2", 0.0)),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )
        if b.total_area_m2 == 0.0:
            b.calculate_total_area()
        return b


@dataclass
class Site:
    id: str
    name: str = "Site"
    boundaries: List[Tuple[float, float]] = field(default_factory=list)
    orientation_degrees: float = 0.0  # North offset in degrees
    geographic_location: Optional[Dict[str, float]] = None
    provenance: ProvenanceRecord = field(default_factory=ProvenanceRecord)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "boundaries": [[round(x, 4), round(y, 4)] for x, y in self.boundaries],
            "orientation_degrees": round(self.orientation_degrees, 2),
            "geographic_location": self.geographic_location,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Site:
        return cls(
            id=data["id"],
            name=data.get("name", "Site"),
            boundaries=[(float(pt[0]), float(pt[1])) for pt in data.get("boundaries", [])],
            orientation_degrees=float(data.get("orientation_degrees", 0.0)),
            geographic_location=data.get("geographic_location"),
            provenance=ProvenanceRecord.from_dict(data.get("provenance", {})),
        )


@dataclass
class Project:
    """Canonical Creston Building Representation root object."""
    id: str
    name: str
    site: Site = field(default_factory=lambda: Site(id="site_default", name="Default Site"))
    buildings: Dict[str, Building] = field(default_factory=dict)
    materials: Dict[str, MaterialSpecification] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    schema_version: str = "1.0.0"

    def get_primary_building(self) -> Optional[Building]:
        if not self.buildings:
            return None
        return next(iter(self.buildings.values()))

    def get_or_create_primary_storey(self) -> Storey:
        building = self.get_primary_building()
        if not building:
            building = Building(id="bldg_01", name="Main Building")
            self.buildings[building.id] = building
        if not building.storeys:
            storey = Storey(id="storey_01", name="Ground Floor")
            building.storeys[storey.id] = storey
        return next(iter(building.storeys.values()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "id": self.id,
            "name": self.name,
            "site": self.site.to_dict(),
            "buildings": {k: v.to_dict() for k, v in self.buildings.items()},
            "materials": {k: v.to_dict() for k, v in self.materials.items()},
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Project:
        return cls(
            schema_version=data.get("schema_version", "1.0.0"),
            id=data["id"],
            name=data["name"],
            site=Site.from_dict(data["site"]) if "site" in data else Site(id="site_default"),
            buildings={k: Building.from_dict(v) for k, v in data.get("buildings", {}).items()},
            materials={k: MaterialSpecification.from_dict(v) for k, v in data.get("materials", {}).items()},
            metadata=data.get("metadata", {}),
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            updated_at=data.get("updated_at", datetime.now(timezone.utc).isoformat()),
        )
