"""Per-room lightmaps: each room (and the exterior shell) gets its own square
tile of `tile_px` (1024 standard, 2048 premium) in one or more 4096 atlas
pages; Cycles bakes direct + indirect diffuse light into them in one pass,
Open Image Denoise cleans every page, and each room tile is measured for the
quality gate (coverage, uniformity, splotchiness, banding).
"""
from __future__ import annotations

import math
import os
import time

import bpy
import numpy as np

from creston_template import log

PAGE_MAX = 4096
PAD_PX = 6


def _set_active_layer(obj, name: str):
    layers = obj.data.uv_layers
    if "UVMap" not in layers:
        layers.new(name="UVMap")
    layer = layers.get(name) or layers.new(name=name)
    layers.active = layer
    return layer


def assign_tiles(groups: dict[int, list], tile_px: int) -> dict:
    """Lays room tiles out on atlas pages. Returns {room: (page, col, row)} and page sizes."""
    per_row = max(1, PAGE_MAX // tile_px)
    per_page = per_row * per_row
    rooms = sorted(groups)
    layout = {}
    pages: list[list[int]] = []
    for i, rid in enumerate(rooms):
        page, k = divmod(i, per_page)
        if page >= len(pages):
            pages.append([])
        pages[page].append(rid)
        layout[rid] = (page, k % per_row, k // per_row)
    sizes = []
    for members in pages:
        cols = min(per_row, len(members))
        rows = math.ceil(len(members) / per_row)
        sizes.append((cols * tile_px, rows * tile_px))
    return {"layout": layout, "sizes": sizes, "tile_px": tile_px}


def build_lightmap_uvs(groups: dict[int, list], atlas: dict) -> None:
    tile = atlas["tile_px"]
    for rid, objs in groups.items():
        page, col, row = atlas["layout"][rid]
        w, h = atlas["sizes"][page]
        bpy.ops.object.select_all(action="DESELECT")
        for o in objs:
            _set_active_layer(o, "lightmap")
            o.select_set(True)
        bpy.context.view_layer.objects.active = objs[0]
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.0, area_weight=0.0,
                                 correct_aspect=True, scale_to_bounds=False)
        bpy.ops.uv.pack_islands(rotate=True, margin_method="FRACTION", margin=0.004, shape_method="AABB")
        bpy.ops.object.mode_set(mode="OBJECT")
        # into the tile, inset by PAD_PX so bake margins never bleed between rooms
        sx = (tile - 2 * PAD_PX) / w
        sy = (tile - 2 * PAD_PX) / h
        ox = (col * tile + PAD_PX) / w
        oy = (row * tile + PAD_PX) / h
        for o in objs:
            layer = o.data.uv_layers["lightmap"]
            uv = np.empty(len(layer.data) * 2, dtype=np.float32)
            layer.data.foreach_get("uv", uv)
            uv[0::2] = ox + uv[0::2] * sx
            uv[1::2] = oy + uv[1::2] * sy
            layer.data.foreach_set("uv", uv)
            o.data.uv_layers.active = o.data.uv_layers["UVMap"]
            o["creston_lightmap_page"] = page


def page_materials(groups: dict[int, list], atlas: dict) -> None:
    """Objects on page k>0 use material copies tagged with their page, so the
    viewer can give each material the right lightmap."""
    copies: dict[tuple[str, int], bpy.types.Material] = {}
    for rid, objs in groups.items():
        page = atlas["layout"][rid][0]
        for o in objs:
            for slot in o.material_slots:
                m = slot.material
                if m is None:
                    continue
                m["creston_lightmap_page"] = m.get("creston_lightmap_page", 0)
                if page == 0:
                    continue
                key = (m.name, page)
                if key not in copies:
                    c = m.copy()
                    c.name = f"{m.name}@lm{page}"
                    c["creston_lightmap_page"] = page
                    copies[key] = c
                slot.material = copies[key]


def bake(groups: dict[int, list], atlas: dict, samples: int) -> tuple[list[np.ndarray], list[np.ndarray]]:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False  # denoised explicitly afterwards, per page
    scene.render.bake.margin = PAD_PX - 1
    scene.render.bake.use_clear = True
    images = [bpy.data.images.new(f"Lightmap_{i}", width=w, height=h, float_buffer=True, alpha=False)
              for i, (w, h) in enumerate(atlas["sizes"])]
    meshes = [o for objs in groups.values() for o in objs]
    mats = {s.material for o in meshes for s in o.material_slots if s.material}
    for m in mats:
        node = m.node_tree.nodes.new("ShaderNodeTexImage")
        node.name = "LightmapBakeTarget"
        node.image = images[int(m.get("creston_lightmap_page", 0))]
        m.node_tree.nodes.active = node
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.duplicate()
    bpy.ops.object.join()
    proxy = bpy.context.view_layer.objects.active
    proxy.name = "LightmapBakeProxy"
    for o in meshes:
        o.hide_render = True
    bpy.ops.object.select_all(action="DESELECT")
    proxy.select_set(True)
    bpy.context.view_layer.objects.active = proxy
    started = time.time()
    bpy.ops.object.bake(type="DIFFUSE", pass_filter={"DIRECT", "INDIRECT"}, uv_layer="lightmap",
                        margin=PAD_PX - 1, use_clear=True)
    log(f"baked {len(images)} lightmap page(s) {atlas['sizes']} at {samples} samples in {time.time() - started:.0f}s")
    bpy.data.objects.remove(proxy)
    for o in meshes:
        o.hide_render = False
    for m in mats:
        node = m.node_tree.nodes.get("LightmapBakeTarget")
        if node:
            m.node_tree.nodes.remove(node)
    raw = [np.array(img.pixels[:], dtype=np.float32).reshape(img.size[1], img.size[0], 4)[:, :, :3] for img in images]
    return [denoise(img, arr, i) for i, (img, arr) in enumerate(zip(images, raw))], raw


def denoise(image: bpy.types.Image, raw: np.ndarray, index: int) -> np.ndarray:
    """Open Image Denoise through the compositor (HDR mode)."""
    h, w = raw.shape[:2]
    work = os.path.abspath(f"lightmap_raw_{index}.exr")
    image.filepath_raw = work
    image.file_format = "OPEN_EXR"
    image.save()
    scene = bpy.context.scene
    saved = (scene.render.engine, scene.render.resolution_x, scene.render.resolution_y, scene.camera,
             scene.view_settings.view_transform, scene.view_settings.look)
    cam = bpy.data.objects.new("DenoiseCamera", bpy.data.cameras.new("DenoiseCamera"))
    scene.collection.objects.link(cam)
    scene.camera = cam
    scene.render.engine = "CYCLES"
    scene.render.resolution_x, scene.render.resolution_y = w, h
    scene.render.resolution_percentage = 100
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    scene.use_nodes = True
    tree = scene.node_tree
    tree.nodes.clear()
    src = tree.nodes.new("CompositorNodeImage")
    src.image = bpy.data.images.load(work)
    dn = tree.nodes.new("CompositorNodeDenoise")
    dn.use_hdr = True
    dn.prefilter = "ACCURATE"
    comp = tree.nodes.new("CompositorNodeComposite")
    comp.use_alpha = False
    tree.links.new(src.outputs[0], dn.inputs["Image"])
    tree.links.new(dn.outputs[0], comp.inputs[0])
    # Rendering the scene is wasted work; the compositor only needs the image.
    for o in scene.objects:
        o["_was_hidden"] = o.hide_render
        o.hide_render = True
    scene.cycles.samples, saved_samples = 1, scene.cycles.samples
    out = os.path.abspath(f"lightmap_denoised_{index}.exr")
    scene.render.filepath = out
    bpy.ops.render.render(write_still=True)
    for o in scene.objects:
        o.hide_render = bool(o.get("_was_hidden", False))
        if "_was_hidden" in o:
            del o["_was_hidden"]
    scene.cycles.samples = saved_samples
    result = bpy.data.images.load(out)
    px = np.array(result.pixels[:], dtype=np.float32).reshape(h, w, 4)[:, :, :3]
    scene.use_nodes = False
    (scene.render.engine, scene.render.resolution_x, scene.render.resolution_y, scene.camera,
     scene.view_settings.view_transform, scene.view_settings.look) = saved
    bpy.data.objects.remove(cam)
    for p in (work, out):
        try:
            os.remove(p)
        except OSError:
            pass
    # The denoiser does not know about uncovered texels: keep them black.
    covered = raw.max(axis=2) > 0
    px[~covered] = 0
    return np.maximum(px, 0)


def encode(pixels: np.ndarray) -> tuple[np.ndarray, float]:
    lit = pixels[pixels.max(axis=2) > 1e-5]
    scale = max(float(np.percentile(lit, 99.5)) if lit.size else 1.0, 1e-3)
    encoded = np.clip(pixels / scale, 0.0, 1.0) ** (1 / 2.2)
    return np.round(encoded * 255).astype(np.uint8), scale


def png_bytes(rgb8: np.ndarray, name: str) -> bytes:
    h, w = rgb8.shape[:2]
    img = bpy.data.images.new(name, width=w, height=h, alpha=False)
    rgba = np.concatenate([rgb8.astype(np.float32) / 255.0, np.ones((h, w, 1), np.float32)], axis=2)
    img.pixels.foreach_set(rgba.ravel())
    path = os.path.abspath(f"{name}.png")
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    data = open(path, "rb").read()
    os.remove(path)
    bpy.data.images.remove(img)
    return data


def _blur(a: np.ndarray, r: int) -> np.ndarray:
    k = 2 * r + 1
    c = np.cumsum(np.pad(a, ((r + 1, r), (0, 0)), mode="edge"), axis=0)
    a = (c[k:] - c[:-k]) / k
    c = np.cumsum(np.pad(a, ((0, 0), (r + 1, r)), mode="edge"), axis=1)
    return (c[:, k:] - c[:, :-k]) / k


def tile_metrics(pixels: np.ndarray, raw: np.ndarray, rgb8: np.ndarray, atlas: dict, rid: int) -> dict:
    """Quality numbers for one room tile (covered texels only).

    coverage   share of tile texels that received a bake
    cv         luminance std/mean: a near-uniform tile means the bake failed
    residual   mean |raw - denoised| / mean: how much the denoiser had to
               invent. High residual = too few samples = splotches.
    noise      mean |L - blur3(L)| / mean after denoising: fireflies/grain left
    banding    share of empty 8-bit codes inside the 5-95 % range of the encoded tile
    """
    page, col, row = atlas["layout"][rid]
    t = atlas["tile_px"]
    y0, x0 = row * t + PAD_PX, col * t + PAD_PX
    sl = (slice(y0, y0 + t - 2 * PAD_PX), slice(x0, x0 + t - 2 * PAD_PX))
    w = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    lum = pixels[sl] @ w
    lum_raw = raw[sl] @ w
    mask = pixels[sl].max(axis=2) > 1e-5
    cov = float(mask.mean())
    base = {"room": rid, "page": page, "coverage": round(cov, 4)}
    if mask.sum() < 64:
        return base | {"cv": 0.0, "residual": 1.0, "noise": 1.0, "banding": 1.0, "mean": 0.0}
    m = float(lum[mask].mean()) or 1e-6
    inner = (_blur(mask.astype(np.float32), 3) > 0.999) & mask
    if not inner.any():
        inner = mask
    residual = float(np.abs(lum_raw - lum)[inner].mean() / m)
    noise = float(np.abs(lum - _blur(lum, 1))[inner].mean() / m)
    l8 = (rgb8[sl].astype(np.float32) @ w).round().astype(int)[mask]
    lo, hi = np.percentile(l8, [5, 95]).astype(int)
    banding = float((np.bincount(l8, minlength=256)[lo:hi + 1] == 0).mean()) if hi - lo >= 8 else 0.0
    return base | {"cv": round(float(lum[mask].std() / m), 4), "residual": round(residual, 4), "noise": round(noise, 4),
                   "banding": round(banding, 4), "mean": round(m, 5)}
