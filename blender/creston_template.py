"""Master scene template: units, colour management, render settings, lighting
rig presets and the walkthrough camera. Every Creston scene starts here so
two projects built on two machines look the same.

Coordinates: plan [x, y] (metres) -> Blender (x, -y, z_up). The glTF exporter
turns Blender Z-up into three.js Y-up, giving three.js (x, height, y), the
same frame as the engine's GLB.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

import bpy
from mathutils import Vector

PINNED_BLENDER = (4, 2, 0)

EYE_HEIGHT_M = 1.65  # within the 1.6-1.7 m brief
CAMERA_FOV_DEG = 68.0  # within the 60-75 deg brief (horizontal)

# Bake resolution per room tile and samples, by quality tier.
TIERS = {
    "draft": {"tile_px": 512, "samples": 24, "texture_px": 512},
    "standard": {"tile_px": 1024, "samples": 256, "texture_px": 1024},
    "premium": {"tile_px": 2048, "samples": 1024, "texture_px": 2048},
}


@dataclass(frozen=True)
class Preset:
    name: str
    hdri: str  # Blender's bundled CC0 studio-light worlds (HDRI Haven)
    hdri_strength: float
    sun_strength: float  # W/m^2
    sun_elevation_deg: float
    sun_color: tuple[float, float, float]
    sun_angle_deg: float  # disc size: soft shadows
    portal: bool
    fill_w_per_m2: float  # soft area fill per m^2 of room
    practical_scale: float  # multiplier on scene_spec practical lights
    practical_color_k: float
    exposure_ev: float  # interior exposure compensation (photographers expose for the room, not the sky)
    notes: str = ""


PRESETS: dict[str, Preset] = {
    "daylight": Preset("daylight", "forest.exr", 1.0, 4.0, 42.0, (1.0, 0.96, 0.9), 1.2, True, 0.0, 0.0, 3000, 3.0,
                       "Clear midday: sun through the windows, practicals off."),
    "overcast": Preset("overcast", "city.exr", 1.6, 0.0, 60.0, (1.0, 1.0, 1.0), 10.0, True, 0.6, 0.0, 3000, 3.3,
                       "Soft sky only; no sun disc; slightly raised exposure."),
    "dusk": Preset("dusk", "sunset.exr", 0.8, 1.6, 6.0, (1.0, 0.62, 0.36), 2.0, True, 0.4, 0.6, 2700, 3.2,
                   "Low warm sun, practicals at 60 %."),
    "evening": Preset("evening", "night.exr", 0.25, 0.0, -10.0, (1.0, 1.0, 1.0), 1.0, False, 0.3, 1.0, 2700, 1.6,
                      "Dark sky; warm practical lights carry the room."),
}


def plan_to_blender(x: float, y: float, z: float = 0.0) -> Vector:
    return Vector((x, -y, z))


def log(message: str) -> None:
    print(f"[creston] {message}", flush=True)


def check_version(expected: str | None) -> str:
    version = ".".join(str(v) for v in bpy.app.version)
    if expected and version != expected:
        raise RuntimeError(f"RENDERER_VERSION_MISMATCH: Blender {version} is running but {expected} is pinned.")
    return version


def reset_scene(tier: str) -> bpy.types.Scene:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    units = scene.unit_settings
    units.system = "METRIC"
    units.scale_length = 1.0
    units.length_unit = "METERS"
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Base Contrast"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0
    scene.render.engine = "CYCLES"
    cycles = scene.cycles
    cycles.device = "GPU" if _gpu_available() else "CPU"
    cycles.samples = TIERS[tier]["samples"]
    cycles.use_denoising = True
    cycles.denoiser = "OPENIMAGEDENOISE"
    cycles.max_bounces = 8
    cycles.diffuse_bounces = 4
    cycles.glossy_bounces = 3
    cycles.transmission_bounces = 6
    cycles.caustics_reflective = False
    cycles.caustics_refractive = False
    cycles.sample_clamp_indirect = 10.0
    scene.render.film_transparent = False
    return scene


def _gpu_available() -> bool:
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for backend in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
            try:
                prefs.compute_device_type = backend
            except TypeError:
                continue
            prefs.get_devices()
            if any(d.type != "CPU" for d in prefs.devices):
                for d in prefs.devices:
                    d.use = d.type != "CPU"
                return True
    except Exception:
        pass
    return False


def hdri_path(name: str) -> str:
    folder = bpy.utils.system_resource("DATAFILES", path="studiolights/world")
    return os.path.join(folder, name)


@dataclass
class Rig:
    preset: Preset
    sun_azimuth_deg: float
    objects: list = field(default_factory=list)


def window_facing_azimuth(spec: dict) -> float | None:
    """Mean outward direction (plan degrees, 0 = +x, 90 = +y) of exterior windows."""
    walls = {w["id"]: w for w in spec["walls"]}
    rooms = spec["rooms"]
    if not rooms:
        return None
    cx = sum(p[0] for r in rooms for p in r["polygon"]) / sum(len(r["polygon"]) for r in rooms)
    cy = sum(p[1] for r in rooms for p in r["polygon"]) / sum(len(r["polygon"]) for r in rooms)
    sx = sy = 0.0
    for o in spec["openings"]:
        if o["kind"] != "window" or not o.get("exterior", True):
            continue
        wall = walls.get(o.get("wall_id"))
        if wall:
            dx, dy = wall["end"][0] - wall["start"][0], wall["end"][1] - wall["start"][1]
            nx, ny = -dy, dx
        else:
            nx, ny = (0.0, 1.0) if o.get("orientation") == "horizontal" else (1.0, 0.0)
        if (o["center"][0] - cx) * nx + (o["center"][1] - cy) * ny < 0:
            nx, ny = -nx, -ny
        length = math.hypot(nx, ny) or 1.0
        weight = float(o.get("width_m", 1.0))
        sx += nx / length * weight
        sy += ny / length * weight
    if abs(sx) + abs(sy) < 1e-6:
        return None
    return math.degrees(math.atan2(sy, sx))


def build_lighting(spec: dict, preset_name: str, windows: list[dict], rooms_with_windows: set | None = None) -> Rig:
    """HDRI world, sun aimed through the main window wall, window portals,
    soft area fill and the practical lights from scene_spec."""
    preset = PRESETS[preset_name]
    scene = bpy.context.scene
    world = bpy.data.worlds.new(f"Sky_{preset.name}")
    scene.world = world
    world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    background = nodes["Background"]
    env = nodes.new("ShaderNodeTexEnvironment")
    env.image = bpy.data.images.load(hdri_path(preset.hdri))
    links.new(env.outputs["Color"], background.inputs["Color"])
    background.inputs["Strength"].default_value = preset.hdri_strength

    azimuth = window_facing_azimuth(spec)
    sun_azimuth = azimuth if azimuth is not None else 135.0
    rig = Rig(preset, sun_azimuth)
    scene.view_settings.exposure = preset.exposure_ev
    if preset.sun_strength > 0 and preset.sun_elevation_deg > 0:
        sun = bpy.data.lights.new("Sun", type="SUN")
        sun.energy = preset.sun_strength
        sun.color = preset.sun_color
        sun.angle = math.radians(preset.sun_angle_deg)
        obj = bpy.data.objects.new("Sun", sun)
        scene.collection.objects.link(obj)
        # Light travels from the sun towards the house: it comes in through
        # windows facing sun_azimuth. Rotated 25 deg off-axis so it rakes.
        az = math.radians(sun_azimuth + 25.0)
        el = math.radians(preset.sun_elevation_deg)
        to_sun = plan_to_blender(math.cos(az) * math.cos(el), math.sin(az) * math.cos(el), math.sin(el))
        obj.rotation_mode = "QUATERNION"
        obj.rotation_quaternion = to_sun.normalized().to_track_quat("Z", "Y")
        rig.objects.append(obj)

    level_z = {lv["index"]: float(lv["elevation_m"]) for lv in spec["levels"]}
    if preset.portal:
        for w in windows:
            light = bpy.data.lights.new(f"Portal_{w['id']}", type="AREA")
            light.shape = "RECTANGLE"
            light.size = w["width"]
            light.size_y = w["height"]
            light.cycles.is_portal = True
            obj = bpy.data.objects.new(light.name, light)
            obj.matrix_world = w["outer_matrix"]
            scene.collection.objects.link(obj)
            rig.objects.append(obj)

    for room in spec["rooms"]:
        z0 = level_z.get(room["level"], 0.0)
        height = next((float(lv["height_m"]) for lv in spec["levels"] if lv["index"] == room["level"]), 2.8)
        xs = [p[0] for p in room["polygon"]]
        ys = [p[1] for p in room["polygon"]]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        area = float(room.get("area_m2") or (max(xs) - min(xs)) * (max(ys) - min(ys)))
        if preset.fill_w_per_m2 > 0:
            fill = bpy.data.lights.new(f"Fill_{room['id']}", type="AREA")
            fill.shape = "RECTANGLE"
            fill.size = max(0.5, (max(xs) - min(xs)) * 0.6)
            fill.size_y = max(0.5, (max(ys) - min(ys)) * 0.6)
            fill.energy = preset.fill_w_per_m2 * area
            fill.color = (1.0, 0.97, 0.93)
            obj = bpy.data.objects.new(fill.name, fill)
            obj.location = plan_to_blender(cx, cy, z0 + height - 0.05)
            scene.collection.objects.link(obj)
            rig.objects.append(obj)
        # A room with no window has its lights on whatever the time of day.
        scale = preset.practical_scale if (rooms_with_windows is None or room["id"] in rooms_with_windows) else max(1.0, preset.practical_scale)
        if scale > 0:
            for i, p in enumerate(room.get("practical_lights") or []):
                lamp = bpy.data.lights.new(f"Practical_{room['id']}_{i}", type="POINT")
                lamp.energy = float(p.get("power_w", 60.0)) * 1.2 * scale  # Blender point-light watts; ~70 W reads as a 60 W-equivalent lamp under AgX
                lamp.shadow_soft_size = 0.12
                lamp.color = kelvin_to_rgb(float(p.get("color_k", preset.practical_color_k)))
                obj = bpy.data.objects.new(lamp.name, lamp)
                x, height_m, y = p["position"]  # scene_spec practical: [plan x, height above the level floor, plan y]
                obj.location = plan_to_blender(x, y, z0 + height_m)
                scene.collection.objects.link(obj)
                rig.objects.append(obj)
    return rig


def kelvin_to_rgb(k: float) -> tuple[float, float, float]:
    """Tanner Helland's blackbody fit, normalised to the brightest channel."""
    t = k / 100.0
    r = 255.0 if t <= 66 else 329.698727446 * ((t - 60) ** -0.1332047592)
    g = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * ((t - 60) ** -0.0755148492)
    b = 255.0 if t >= 66 else (0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307)
    rgb = [max(0.0, min(255.0, c)) / 255.0 for c in (r, g, b)]
    m = max(rgb) or 1.0
    return tuple(c / m for c in rgb)  # type: ignore[return-value]


def room_camera(spec: dict, room: dict, name: str, obstacles: list | None = None) -> bpy.types.Object:
    """Eye-height camera standing in a free corner, looking across the room's
    centre. Corners occupied by furniture (plan-space boxes) are skipped."""
    level = next((lv for lv in spec["levels"] if lv["index"] == room["level"]), {"elevation_m": 0.0})
    xs = [p[0] for p in room["polygon"]]
    ys = [p[1] for p in room["polygon"]]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    candidates = []
    for px, py in room["polygon"]:
        dx, dy = cx - px, cy - py
        d = math.hypot(dx, dy) or 1.0
        pull = min(0.6, d * 0.4)
        ex, ey = px + dx / d * pull, py + dy / d * pull
        blocked = any(x0 <= ex <= x1 and y0 <= ey <= y1 for x0, y0, x1, y1 in (obstacles or []))
        candidates.append((blocked, -d, (ex, ey)))
    candidates.sort()
    eye = candidates[0][2] if candidates else (cx, cy)
    return make_camera(name, eye, (cx, cy), float(level["elevation_m"]))


def make_camera(name: str, eye_xy, target_xy, floor_z: float = 0.0) -> bpy.types.Object:
    cam = bpy.data.cameras.new(name)
    cam.lens_unit = "FOV"
    cam.sensor_fit = "HORIZONTAL"
    cam.angle = math.radians(CAMERA_FOV_DEG)
    cam.clip_start = 0.05
    cam.clip_end = 200.0
    obj = bpy.data.objects.new(name, cam)
    bpy.context.scene.collection.objects.link(obj)
    eye = plan_to_blender(eye_xy[0], eye_xy[1], floor_z + EYE_HEIGHT_M)
    target = plan_to_blender(target_xy[0], target_xy[1], floor_z + EYE_HEIGHT_M - 0.25)
    obj.location = eye
    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = (eye - target).normalized().to_track_quat("Z", "Y")
    return obj
