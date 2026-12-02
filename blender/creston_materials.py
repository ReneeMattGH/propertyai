"""PBR material library: builds Blender materials from materials/manifest.json
and the procedural textures (generate_textures.py), and box-maps UVs so every
surface tiles at its real-world scale.

Each material gets albedo (sRGB), roughness, normal (OpenGL) and AO maps. AO
goes to the glTF occlusion slot through the exporter's "glTF Material Output"
group; Cycles computes its own occlusion when baking.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np

HERE = Path(__file__).resolve().parent
MATERIALS_DIR = HERE / "materials"
MANIFEST = MATERIALS_DIR / "manifest.json"
BUILD_DIR = Path(os.environ.get("CRESTON_TEXTURE_CACHE") or (MATERIALS_DIR / "build"))

# Engine material semantics with no slot in the manifest.
EXTRA_SEMANTICS = {
    "screen": "metal.black_powder",
    "light": "ceramic.sanitary_white",
    "soil": "textile.jute_weave",
    "art": "wall.paint_matte_sage",
    "accent": "fabric.velvet_teal",
    "appliance": "metal.brushed_steel",
    "cabinet": "wood.trim_painted",
    "stone": "stone.quartz_white",
    "ceramic": "ceramic.sanitary_white",
    "glass": "glass.clear",
    "plant": "plant.foliage",
    "metal": "metal.brushed_steel",
    "metal_dark": "metal.black_powder",
}


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def ensure_textures(size: int, ids: list[str]) -> Path:
    """Generates (once) the textures at `size` px into the build cache."""
    out = BUILD_DIR / f"px{size}"
    missing = [i for i in ids if not (out / "textures" / i / "ao.png").is_file()]
    if missing:
        sys.path.insert(0, str(MATERIALS_DIR))
        import generate_textures  # noqa: E402

        generate_textures.main(["--size", str(size), "--only", ",".join(missing), "--out", str(out)])
    return out / "textures"


def _gltf_output_group() -> bpy.types.NodeTree:
    name = "glTF Material Output"
    group = bpy.data.node_groups.get(name)
    if group:
        return group
    group = bpy.data.node_groups.new(name, "ShaderNodeTree")
    group.interface.new_socket("Occlusion", in_out="INPUT", socket_type="NodeSocketFloat")
    return group


class Library:
    def __init__(self, texture_px: int):
        self.manifest = load_manifest()
        self.by_id = {m["id"]: m for m in self.manifest["materials"]}
        self.texture_px = texture_px
        self.textures = ensure_textures(texture_px, list(self.by_id))
        self.cache: dict[str, bpy.types.Material] = {}

    def resolve_semantic(self, semantic: str, overrides: dict | None = None) -> str:
        overrides = overrides or {}
        if semantic in overrides and overrides[semantic] in self.by_id:
            return overrides[semantic]
        slots = self.manifest.get("semantic_slots") or {}
        if slots.get(semantic) in self.by_id:
            return slots[semantic]
        return EXTRA_SEMANTICS.get(semantic, "wall.paint_matte_greige")

    def material(self, material_id: str) -> bpy.types.Material:
        if material_id not in self.by_id:
            raise KeyError(f"Material {material_id} is not in the library.")
        if material_id in self.cache:
            return self.cache[material_id]
        spec = self.by_id[material_id]
        mat = bpy.data.materials.new(material_id)
        mat["creston_library_id"] = material_id
        mat["creston_tile_m"] = float(spec.get("tile_m", 1.0))
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
        uv = nt.nodes.new("ShaderNodeUVMap")
        uv.uv_map = "UVMap"
        folder = self.textures / material_id

        def image(kind: str, colour: str) -> bpy.types.ShaderNodeTexImage:
            node = nt.nodes.new("ShaderNodeTexImage")
            node.name = f"tex_{kind}"
            node.image = bpy.data.images.load(str(folder / f"{kind}.png"), check_existing=True)
            node.image.colorspace_settings.name = colour
            node.interpolation = "Linear"
            nt.links.new(uv.outputs["UV"], node.inputs["Vector"])
            return node

        albedo = image("albedo", "sRGB")
        nt.links.new(albedo.outputs["Color"], bsdf.inputs["Base Color"])
        rough = image("roughness", "Non-Color")
        nt.links.new(rough.outputs["Color"], bsdf.inputs["Roughness"])
        normal_tex = image("normal", "Non-Color")
        normal = nt.nodes.new("ShaderNodeNormalMap")
        normal.inputs["Strength"].default_value = 1.0
        nt.links.new(normal_tex.outputs["Color"], normal.inputs["Color"])
        nt.links.new(normal.outputs["Normal"], bsdf.inputs["Normal"])
        ao = image("ao", "Non-Color")
        group = nt.nodes.new("ShaderNodeGroup")
        group.node_tree = _gltf_output_group()
        nt.links.new(ao.outputs["Color"], group.inputs["Occlusion"])

        bsdf.inputs["Metallic"].default_value = float(spec.get("metallic", 0.0))
        params = spec.get("params") or {}
        if params.get("transmission"):
            # Alpha-blended glazing, not KHR_materials_transmission: real-time
            # transmission re-renders the whole opaque scene (doubles draw calls).
            bsdf.inputs["Alpha"].default_value = max(0.08, 1.0 - float(params["transmission"]) * 0.92)
            bsdf.inputs["IOR"].default_value = float(params.get("ior", 1.5))
            mat.blend_method = "BLEND"
            mat["creston_glass"] = True
        if params.get("sheen"):
            bsdf.inputs["Sheen Weight"].default_value = float(params["sheen"])
        if params.get("subsurface"):
            bsdf.inputs["Subsurface Weight"].default_value = float(params["subsurface"])
        self.cache[material_id] = mat
        return mat

    def emissive(self, name: str, strength: float, colour=(1.0, 0.86, 0.68)) -> bpy.types.Material:
        """Lamp shades/bulbs: an emissive library-free material (tagged)."""
        key = f"emit:{name}"
        if key in self.cache:
            return self.cache[key]
        mat = self.material("ceramic.sanitary_white").copy()
        mat.name = f"{name}"
        mat["creston_library_id"] = "ceramic.sanitary_white"
        mat["creston_emissive"] = True
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bsdf.inputs["Emission Color"].default_value = (*colour, 1.0)
        bsdf.inputs["Emission Strength"].default_value = strength
        self.cache[key] = mat
        return mat


def box_map_uvs(obj: bpy.types.Object, tile_m_by_slot: list[float] | None = None) -> None:
    """World-space box projection into the "UVMap" layer, scaled by each
    face's material tile size, so textures keep real-world scale."""
    mesh = obj.data
    if "UVMap" not in mesh.uv_layers:
        if len(mesh.uv_layers):
            mesh.uv_layers[0].name = "UVMap"
        else:
            mesh.uv_layers.new(name="UVMap")
    bm = bmesh.new()
    bm.from_mesh(mesh)
    uv_layer = bm.loops.layers.uv.get("UVMap") or bm.loops.layers.uv.new("UVMap")
    mw = obj.matrix_world
    rot = mw.to_3x3()
    for face in bm.faces:
        n = (rot @ face.normal)
        ax = max(range(3), key=lambda i: abs(n[i]))
        tile = 1.0
        if tile_m_by_slot and face.material_index < len(tile_m_by_slot):
            tile = tile_m_by_slot[face.material_index] or 1.0
        for loop in face.loops:
            co = mw @ loop.vert.co
            if ax == 0:
                u, v = co.y * (1 if n[0] < 0 else -1), co.z
            elif ax == 1:
                u, v = co.x * (1 if n[1] > 0 else -1), co.z
            else:
                u, v = co.x, co.y * (1 if n[2] > 0 else -1)
            loop[uv_layer].uv = (u / tile, v / tile)
    bm.to_mesh(mesh)
    bm.free()


def slot_tiles(obj: bpy.types.Object) -> list[float]:
    return [float(s.material.get("creston_tile_m", 1.0)) if s.material else 1.0 for s in obj.material_slots]


def albedo_stats(mat: bpy.types.Material) -> dict:
    """Min/max linear albedo of the material's texture (quality gate input)."""
    node = mat.node_tree.nodes.get("tex_albedo") if mat.use_nodes else None
    if not node or not node.image:
        return {"has_albedo": False}
    img = node.image
    px = np.array(img.pixels[:], dtype=np.float32).reshape(-1, img.channels)[:, :3]
    if img.colorspace_settings.name == "sRGB" and not img.is_float:
        # Byte images expose their stored (sRGB-encoded) values.
        px = np.where(px <= 0.04045, px / 12.92, ((px + 0.055) / 1.055) ** 2.4)
    return {
        "has_albedo": True,
        "min": float(px.min()),
        "max": float(px.max()),
        "size": [int(img.size[0]), int(img.size[1])],
        "colorspace": img.colorspace_settings.name,
    }
