"""Stage 2: rooms -> furniture placements resolved against the catalogue.

Wraps furnishing.furnish_floor_plan unchanged and records which catalogue
items the placements reference, so a builder (Blender, UE5) can fetch exactly
those assets. Also renders catalogue_item contracts for the engine's
procedural assets.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from engine.types import CatalogueRequest, CatalogueResolution


def resolve_sync(request: CatalogueRequest) -> CatalogueResolution:
    from furnishing import furnish_floor_plan

    plan = request.floor_plan
    furnishing = furnish_floor_plan(
        plan.get("rooms") or [],
        request.room_metadata,
        plan.get("doorways") or [],
        plan.get("windows") or [],
        request.style,
        request.variant,
        allow_partial=request.allow_partial,
    )
    ids = sorted({str(item.get("asset_id")) for item in furnishing.get("items") or [] if item.get("asset_id")})
    return CatalogueResolution(furnishing=furnishing, catalogue_item_ids=ids)


async def resolve(request: CatalogueRequest) -> CatalogueResolution:
    return await asyncio.to_thread(resolve_sync, request)


def catalogue_items() -> List[Dict[str, Any]]:
    """Every engine asset as a catalogue_item contract (schema 1.0.0)."""
    from engine.contracts import catalogue_item_from_spec
    from furniture_assets import ASSETS

    return [catalogue_item_from_spec(spec) for spec in sorted(ASSETS.values(), key=lambda s: s.asset_id)]
