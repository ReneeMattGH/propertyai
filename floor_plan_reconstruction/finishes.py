"""Architectural finish presets.

A finish preset is a named, deterministic combination of an interior style
palette and a furnishing variant. It is the only way a client or operations can
change finishes, so every option a customer can buy maps to a palette the engine
can actually render — there are no swatches that do not exist in the output.

The engine never interprets a finish as a measured material; the metadata records
the preset id and the palette that was used so a delivered world is reproducible.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from furniture_assets import PALETTES, STYLES, STYLE_LABELS, material_config

FINISH_PRESETS: tuple[Dict[str, Any], ...] = (
    {
        "id": "signature-oak",
        "label": "Signature Oak",
        "style": "warm_luxury",
        "variant": 0,
        "description": "Warm oak flooring, off-white plaster and brass detailing.",
        "swatches": {"floor": "wood_light", "wall": "ceramic", "cabinet": "wood_dark"},
    },
    {
        "id": "cool-stone",
        "label": "Cool Stone",
        "style": "modern",
        "variant": 0,
        "description": "Grey stone floors, plaster walls and dark metal joinery.",
        "swatches": {"floor": "stone", "wall": "ceramic", "cabinet": "metal_dark"},
    },
    {
        "id": "scandi-light",
        "label": "Scandi Light",
        "style": "scandinavian",
        "variant": 1,
        "description": "Pale timber, soft textiles and a light, airy palette.",
        "swatches": {"floor": "wood_light", "wall": "ceramic", "cabinet": "wood"},
    },
    {
        "id": "quiet-minimal",
        "label": "Quiet Minimal",
        "style": "minimalist",
        "variant": 0,
        "description": "Restrained neutrals, matte surfaces and minimal ornament.",
        "swatches": {"floor": "stone", "wall": "ceramic", "cabinet": "fabric"},
    },
    {
        "id": "warm-heritage",
        "label": "Warm Heritage",
        "style": "warm_luxury",
        "variant": 2,
        "description": "Deep timber tones, warm textiles and layered lighting.",
        "swatches": {"floor": "wood_dark", "wall": "ceramic", "cabinet": "wood_dark"},
    },
    {
        "id": "coastal-calm",
        "label": "Coastal Calm",
        "style": "scandinavian",
        "variant": 2,
        "description": "Bleached timber, linen textiles and pale stone.",
        "swatches": {"floor": "wood_light", "wall": "ceramic", "cabinet": "accent"},
    },
)

FINISH_IDS = tuple(preset["id"] for preset in FINISH_PRESETS)


def finish_preset(preset_id: str) -> Optional[Dict[str, Any]]:
    for preset in FINISH_PRESETS:
        if preset["id"] == preset_id:
            return dict(preset)
    return None


def resolve_finish(
    selection: Optional[Any],
    *,
    fallback_style: str = "modern",
    fallback_variant: int = 0,
) -> Dict[str, Any]:
    """Resolve a finish selection into the style/variant the engine builds with.

    ``selection`` may be a preset id or a dict carrying ``id``/``style``/
    ``variant``. An unknown id is rejected rather than silently downgraded, so a
    client can never be charged for a finish that is not rendered.
    """
    style = fallback_style if fallback_style in STYLES else "modern"
    variant = max(0, min(3, int(fallback_variant or 0)))
    resolved: Dict[str, Any] = {
        "id": None,
        "label": None,
        "style": style,
        "style_label": STYLE_LABELS.get(style, style),
        "variant": variant,
        "source": "style_default",
    }
    if selection is None:
        return resolved

    preset: Optional[Dict[str, Any]] = None
    if isinstance(selection, str):
        preset = finish_preset(selection.strip())
        if preset is None:
            raise ValueError(f"Unknown finish preset '{selection}'.")
    elif isinstance(selection, dict):
        candidate_id = selection.get("id")
        if isinstance(candidate_id, str) and candidate_id.strip():
            preset = finish_preset(candidate_id.strip())
            if preset is None:
                if selection.get("style") not in STYLES:
                    raise ValueError(f"Unknown finish preset '{candidate_id}'.")
            else:
                preset = dict(preset)
                if selection.get("variant") is not None:
                    preset["variant"] = int(selection["variant"])
        elif isinstance(selection.get("style"), str):
            preset = {
                "id": None,
                "label": None,
                "style": selection["style"],
                "variant": int(selection.get("variant") or 0),
                "description": "",
                "swatches": {},
            }
        else:
            raise ValueError("Finish selection must name a preset or a known style.")
    else:
        raise ValueError("Finish selection must be a preset id or an object.")

    if preset.get("style") not in STYLES:
        raise ValueError(f"Unknown interior style '{preset.get('style')}'.")

    resolved.update(
        {
            "id": preset.get("id"),
            "label": preset.get("label"),
            "style": preset["style"],
            "style_label": STYLE_LABELS.get(preset["style"], preset["style"]),
            "variant": max(0, min(3, int(preset.get("variant") or 0))),
            "description": preset.get("description") or "",
            "swatches": dict(preset.get("swatches") or {}),
            "source": "finish_preset" if preset.get("id") else "style",
        }
    )
    return resolved


def finish_catalogue_rows() -> List[Dict[str, Any]]:
    """Serialisable preset list with the actual palette colours rendered."""
    rows = []
    for preset in FINISH_PRESETS:
        palette = PALETTES[preset["style"]]
        colours = {
            key: palette.get(material_key, "")
            for key, material_key in (preset.get("swatches") or {}).items()
        }
        rows.append(
            {
                "id": preset["id"],
                "label": preset["label"],
                "style": preset["style"],
                "style_label": STYLE_LABELS.get(preset["style"], preset["style"]),
                "variant": preset["variant"],
                "description": preset["description"],
                "swatches": colours,
                "materials": material_config(preset["style"]),
            }
        )
    return rows


def catalogue_styles() -> Iterable[Dict[str, str]]:
    return ({"id": style, "label": STYLE_LABELS.get(style, style)} for style in STYLES)
