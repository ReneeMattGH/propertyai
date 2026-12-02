"""Typed inputs and outputs for the engine stages.

Each stage takes one frozen input dataclass and returns one output dataclass.
The dicts inside them are the engine's existing internal formats (the
floor-plan result, room metadata, furnishing payload, geometry result); the
contracts module turns them into the versioned plan.json / scene_spec.json.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ProgressCallback = Callable[[str, str, float, str], None]


@dataclass(frozen=True)
class PlanParseInput:
    project_id: str
    run_id: str
    document_paths: List[Path]
    work_dir: Path
    known_width_m: Optional[float] = None
    known_length_m: Optional[float] = None


@dataclass
class PlanParseOutput:
    """plan_parser result: the selected drawing, its parsed plan and room semantics."""

    selected_plan_path: Path
    floor_plan: Dict[str, Any]          # ImprovedFloorPlanParser result
    room_metadata: Dict[int, Dict[str, Any]]
    document_manifest: Dict[str, Any]
    known_width_m: Optional[float]
    known_length_m: Optional[float]
    logs: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class CatalogueRequest:
    floor_plan: Dict[str, Any]
    room_metadata: Dict[int, Dict[str, Any]]
    style: str = "modern"
    variant: int = 0
    allow_partial: bool = False


@dataclass
class CatalogueResolution:
    """catalogue_resolver result: furniture placements resolved to catalogue items."""

    furnishing: Dict[str, Any]          # furnish_floor_plan payload
    catalogue_item_ids: List[str]


@dataclass(frozen=True)
class GeometryRequest:
    run_id: str
    floor_plan: Dict[str, Any]
    room_metadata: Dict[int, Dict[str, Any]]
    furnishing: Optional[Dict[str, Any]]
    style: str
    num_floors: int = 1
    known_width_m: Optional[float] = None
    known_length_m: Optional[float] = None


@dataclass
class GeometryResult:
    """geometry_builder result. GeometryBuilder writes scene.glb and the
    sidecar JSON files into output_dir as part of building."""

    geometry: Dict[str, Any]
    output_dir: Path


@dataclass
class SceneValidation:
    passed: bool
    report: Dict[str, Any]
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class ComposedScene:
    """scene_composer result: the repaired plan, its furnishing, geometry and
    validation after the repair loop, plus the scene_spec contract."""

    floor_plan: Dict[str, Any]
    room_metadata: Dict[int, Dict[str, Any]]
    furnishing: Dict[str, Any]
    geometry: GeometryResult
    validation: SceneValidation
    scene_spec: Dict[str, Any]
    plan_json: Dict[str, Any]


@dataclass
class ExportBundle:
    """exporter result: every file the worker uploads, by name."""

    output_dir: Path
    assets: Dict[str, Path]
    validation_report: Dict[str, Any]


@dataclass
class PipelineResult:
    project_id: str
    run_id: str
    output_dir: Path
    assets: Dict[str, Path]
    validation_report: Dict[str, Any]
    document_manifest: Dict[str, Any]
    logs: List[str]
    plan_json: Dict[str, Any]
    scene_spec: Dict[str, Any]
