"""Stage 3: plan + furnishing -> walls, slabs, openings and furniture meshes.

Wraps the existing geometry_builder.GeometryBuilder unchanged. Note the
module name matches the legacy top-level module; this file imports that one
explicitly by absolute name (the engine package is never on sys.path itself).
"""
from __future__ import annotations

import importlib
from pathlib import Path

from engine.types import GeometryRequest, GeometryResult

_legacy = importlib.import_module("geometry_builder")


async def build(request: GeometryRequest) -> GeometryResult:
    builder = _legacy.GeometryBuilder()
    geometry = await builder.build_geometry(
        request.run_id,
        request.floor_plan,
        {},
        request.num_floors,
        request.known_width_m,
        request.known_length_m,
        None,
        photo_manifest=None,
        room_metadata=request.room_metadata,
        use_photo_floor_textures=False,
        furnishing=request.furnishing,
        style=request.style,
    )
    output_dir = Path(_legacy.__file__).resolve().parent / "output" / request.run_id
    return GeometryResult(geometry=geometry, output_dir=output_dir)
