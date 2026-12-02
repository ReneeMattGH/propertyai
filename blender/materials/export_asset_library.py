"""Save the material pack as a Blender asset library (.blend).

Builds every material in manifest.json with the same code the scene build
uses (creston_materials.Library), marks each one as an asset with its
category and tags, packs the textures, and saves one .blend that can be added
under Preferences > File Paths > Asset Libraries.

  blender -b --factory-startup --python blender/materials/export_asset_library.py -- \
      [--size 1024] [--out blender/materials/build/creston-pbr-v1.blend] [--previews]

The manifest stays the source of truth; this file is a convenience for
artists and is regenerated, not edited.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import bpy

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from creston_materials import Library  # noqa: E402


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--out", default=None)
    ap.add_argument("--previews", action="store_true", help="render asset thumbnails (needs a GPU/EGL)")
    args = ap.parse_args(argv)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    lib = Library(args.size)
    pack = lib.manifest.get("pack", "creston-pbr-v1")
    out = Path(args.out or HERE / "build" / f"{pack}.blend")
    out.parent.mkdir(parents=True, exist_ok=True)
    for material_id, spec in lib.by_id.items():
        mat = lib.material(material_id)
        mat.use_fake_user = True
        mat.asset_mark()
        if args.previews:
            mat.asset_generate_preview()
        data = mat.asset_data
        data.description = spec.get("description") or material_id
        data.tags.new(material_id.split(".", 1)[0])
        data.tags.new(pack)
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(out), compress=True)
    print(f"[creston] saved {len(lib.by_id)} material assets to {out}")
    return 0


if __name__ == "__main__":
    rc = main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    import os
    os._exit(rc)
