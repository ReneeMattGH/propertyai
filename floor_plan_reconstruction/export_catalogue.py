"""Export the engine's furniture & finish catalogue for the Creston Labs web app.

The engine is the single source of truth for what it can actually build. This
script writes that catalogue to ``public/catalogue.json`` so the portal and /ops
can only offer products the reconstruction engine renders.

Usage:
  gpu_venv\\Scripts\\python.exe export_catalogue.py
  gpu_venv\\Scripts\\python.exe export_catalogue.py --check
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from finishes import catalogue_styles, finish_catalogue_rows  # noqa: E402
from furnishing import PLANNERS  # noqa: E402
from furniture_assets import ASSETS, STYLE_LABELS  # noqa: E402

ENGINE_VERSION = "level-4.2-multi-storey"
DEFAULT_TARGET = BASE_DIR.parents[1] / "public" / "catalogue.json"


def _sku(spec) -> str:
    """Deterministic SKU for an engine asset.

    The engine, not a spreadsheet, decides which products exist, so the SKU is
    derived from the asset identity. Repricing or adding variants never changes
    it, which keeps saved client configurations referentially valid.
    """
    return "CL-%s-%s" % (
        spec.category[:3].upper(),
        spec.asset_id.upper().replace("_", "-"),
    )


def build_catalogue() -> dict:
    assets = []
    for spec in sorted(ASSETS.values(), key=lambda item: item.asset_id):
        assets.append(
            {
                "assetId": spec.asset_id,
                "sku": _sku(spec),
                "label": spec.label,
                "category": spec.category,
                "description": getattr(spec, "description", "") or "",
                "sizeM": [round(float(value), 3) for value in spec.size],
                "collision": bool(spec.collision),
                "source": "procedural",
                # Commercial fields are intentionally empty until Creston's real
                # price list and manufacturer data are configured: a product with
                # no approved price must never produce a payable total.
                "manufacturer": None,
                "priceMinor": None,
                "priceStatus": "unconfigured",
                "variants": [],
                "materials": [],
                "imageUrl": None,
            }
        )
    categories = sorted({asset["category"] for asset in assets})
    room_types = [
        {"id": room_type, "label": room_type.replace("_", " ").title(), "furnishable": room_type != "unknown"}
        for room_type in sorted(PLANNERS)
    ]
    return {
        "schemaVersion": 1,
        "engineVersion": ENGINE_VERSION,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "units": "meters",
        "styles": list(catalogue_styles()),
        "styleLabels": STYLE_LABELS,
        "finishes": finish_catalogue_rows(),
        "roomTypes": room_types,
        "categories": categories,
        "assets": assets,
        "placementRules": {
            "doorClearanceM": 0.85,
            "playerRadiusM": 0.24,
            "walkingGridM": 0.1,
            "deterministic": True,
            "anchoring": "walls and room polygons from the parsed floor plan",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default=str(DEFAULT_TARGET))
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when the committed catalogue is out of date.",
    )
    args = parser.parse_args()

    target = Path(args.target)
    payload = build_catalogue()
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"

    if args.check:
        if not target.is_file():
            print(f"[catalogue] missing: {target}", file=sys.stderr)
            return 1
        current = json.loads(target.read_text(encoding="utf-8"))
        # The timestamp always changes; compare everything else.
        current.pop("generatedAt", None)
        fresh = dict(payload)
        fresh.pop("generatedAt", None)
        if current != fresh:
            print(f"[catalogue] out of date: {target}", file=sys.stderr)
            return 1
        print(f"[catalogue] up to date: {target}")
        return 0

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(
        f"[catalogue] wrote {target} "
        f"({len(payload['assets'])} assets, {len(payload['finishes'])} finishes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
