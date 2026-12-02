"""Pure-Python half of the UE5 premium path.

Everything that can be decided without Unreal lives here, so it can be tested
without an engine install: reading the Blender-built GLB's extras, turning the
fixed camera views, sun, sky and practical lights into a UE actor plan, and
checking that the imported geometry landed where the plan says it should.
ue5/creston_import.py (which runs inside UnrealEditor-Cmd) executes the plan.

Coordinates
  scene_spec plan  [x, y] metres, y pointing "down" the drawing
  Blender          (x, -y, z)
  glTF / three.js  (x, height, y)
  Unreal           centimetres, Z up, left-handed. The expected mapping is
                   UE = (x, y, height) * 100, but importers differ between
                   engine versions, so choose_mapping() picks the candidate
                   that matches the imported bounds and refuses if none does.
"""
from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

PLAN_SCHEMA = "creston.ue5_plan"
PLAN_VERSION = 1

# UE starting values per lighting preset. Sun elevation and colour mirror
# blender/creston_template.PRESETS (tests/test_ue5_plan.py keeps them in step);
# lux and EV100 are physical-unit starting points for Lumen, tuned on the
# build machine (see ue5/README.md).
UE_PRESETS: Dict[str, Dict[str, Any]] = {
    "daylight": {"sun_elevation_deg": 42.0, "sun_color": (1.0, 0.96, 0.9), "sun_lux": 100000.0, "ev100": 9.0,
                 "practical_scale": 0.0, "sky_intensity": 1.0},
    "overcast": {"sun_elevation_deg": 60.0, "sun_color": (1.0, 1.0, 1.0), "sun_lux": 0.0, "ev100": 8.0,
                 "practical_scale": 0.0, "sky_intensity": 1.6},
    "dusk": {"sun_elevation_deg": 6.0, "sun_color": (1.0, 0.62, 0.36), "sun_lux": 20000.0, "ev100": 6.5,
             "practical_scale": 0.6, "sky_intensity": 0.8},
    "evening": {"sun_elevation_deg": -10.0, "sun_color": (1.0, 1.0, 1.0), "sun_lux": 0.0, "ev100": 4.0,
                "practical_scale": 1.0, "sky_intensity": 0.25},
}

# Blender "watts" in scene_spec practicals -> lumens of a household bulb.
LUMENS_PER_SPEC_WATT = 12.0


@dataclass
class Mapping:
    """glTF (x, h, y) metres -> UE centimetres."""

    name: str
    sx: float  # sign of plan x on UE X (or Y when swapped)
    sy: float
    swap: bool  # True: plan x -> UE Y, plan y -> UE X

    def to_ue(self, gltf: Sequence[float]) -> Tuple[float, float, float]:
        x, h, y = float(gltf[0]), float(gltf[1]), float(gltf[2])
        a, b = self.sx * x * 100.0, self.sy * y * 100.0
        return (b, a, h * 100.0) if self.swap else (a, b, h * 100.0)


CANDIDATE_MAPPINGS = [
    Mapping("x,y,h", 1, 1, False),  # expected: Blender -> UE flips Y, which undoes plan -> Blender
    Mapping("x,-y,h", 1, -1, False),
    Mapping("y,x,h", 1, 1, True),
    Mapping("-y,x,h", 1, -1, True),
]


def read_glb_json(path: Path) -> Dict[str, Any]:
    data = Path(path).read_bytes()
    magic, _version, _length = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise ValueError(f"{path} is not a GLB file.")
    length, kind = struct.unpack_from("<II", data, 12)
    if kind != 0x4E4F534A:
        raise ValueError(f"{path} has no JSON chunk.")
    return json.loads(data[20:20 + length].decode("utf-8"))


def footprint_gltf(spec: Dict[str, Any]) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    """Bounds of the walls in glTF coordinates (x, h, y), metres."""
    xs: List[float] = []
    ys: List[float] = []
    top = 0.0
    levels = {lv["index"]: lv for lv in spec.get("levels", [])}
    for w in spec.get("walls", []):
        half = float(w.get("thickness_m", 0.2)) / 2.0
        for px, py in (w["start"], w["end"]):
            xs += [px - half, px + half]
            ys += [py - half, py + half]
        base = float(levels.get(w.get("level", 0), {}).get("elevation_m", 0.0))
        top = max(top, base + float(w.get("height_m", 2.8)))
    if not xs:
        raise ValueError("scene_spec has no walls.")
    return (min(xs), 0.0, min(ys)), (max(xs), top, max(ys))


def ue_bounds(mapping: Mapping, lo: Sequence[float], hi: Sequence[float]) -> Tuple[Tuple[float, ...], Tuple[float, ...]]:
    a, b = mapping.to_ue(lo), mapping.to_ue(hi)
    return tuple(min(p, q) for p, q in zip(a, b)), tuple(max(p, q) for p, q in zip(a, b))


def choose_mapping(spec: Dict[str, Any], actual_min: Sequence[float], actual_max: Sequence[float],
                   tolerance_cm: float = 40.0) -> Tuple[Optional[Mapping], float]:
    """The mapping whose expected wall bounds match the imported actors' bounds.

    Tolerance covers slabs, trim and window ledges that sit slightly outside
    the wall centre-line footprint. Returns (None, error) if nothing fits.
    """
    lo, hi = footprint_gltf(spec)
    best: Tuple[Optional[Mapping], float] = (None, math.inf)
    for m in CANDIDATE_MAPPINGS:
        emin, emax = ue_bounds(m, lo, hi)
        err = max(abs(e - a) for e, a in zip(list(emin[:2]) + list(emax[:2]), list(actual_min[:2]) + list(actual_max[:2])))
        if err < best[1]:
            best = (m, err)
    return (best[0], best[1]) if best[1] <= tolerance_cm else (None, best[1])


def look_rotation(eye: Sequence[float], target: Sequence[float]) -> Tuple[float, float, float]:
    """UE (pitch, yaw, roll) in degrees for a camera at eye looking at target (UE cm)."""
    dx, dy, dz = (t - e for t, e in zip(target, eye))
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return (pitch, yaw, 0.0)


def vertical_fov(hfov_deg: float, aspect: float) -> float:
    return math.degrees(2 * math.atan(math.tan(math.radians(hfov_deg) / 2) / aspect))


def kelvin_to_rgb(k: float) -> Tuple[float, float, float]:
    """Tanner Helland's approximation, 0-1 per channel."""
    t = max(1000.0, min(40000.0, k)) / 100.0
    r = 255.0 if t <= 66 else 329.698727446 * ((t - 60) ** -0.1332047592)
    g = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * ((t - 60) ** -0.0755148492)
    b = 255.0 if t >= 66 else (0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307)
    return tuple(round(max(0.0, min(255.0, c)) / 255.0, 4) for c in (r, g, b))  # type: ignore[return-value]


@dataclass
class UePlan:
    preset: str
    mapping: str
    cameras: List[Dict[str, Any]] = field(default_factory=list)
    player_start: Optional[Dict[str, Any]] = None
    sun: Dict[str, Any] = field(default_factory=dict)
    sky: Dict[str, Any] = field(default_factory=dict)
    post: Dict[str, Any] = field(default_factory=dict)
    practicals: List[Dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> Dict[str, Any]:
        return {"schema": PLAN_SCHEMA, "version": PLAN_VERSION, "preset": self.preset, "mapping": self.mapping,
                "cameras": self.cameras, "player_start": self.player_start, "sun": self.sun, "sky": self.sky,
                "post": self.post, "practicals": self.practicals}


def build_plan(spec: Dict[str, Any], glb_json: Dict[str, Any], validation: Optional[Dict[str, Any]],
               mapping: Mapping, aspect: float = 16 / 9) -> UePlan:
    render = (glb_json.get("extras") or {}).get("crestionRender") or {}
    preset_name = str(render.get("preset") or (spec.get("render") or {}).get("lighting_preset") or "daylight")
    preset = UE_PRESETS.get(preset_name, UE_PRESETS["daylight"])
    plan = UePlan(preset=preset_name, mapping=mapping.name)

    for view in render.get("views") or []:
        eye = mapping.to_ue(view["eye"])
        target = mapping.to_ue(view["target"])
        plan.cameras.append({
            "id": view["id"], "room": view.get("room"), "location": [round(c, 2) for c in eye],
            "rotation": [round(c, 3) for c in look_rotation(eye, target)],
            "hfov_deg": float(view.get("fov_deg", 68.0)),
            "vfov_deg": round(vertical_fov(float(view.get("fov_deg", 68.0)), aspect), 3),
        })
    spawn = spec.get("spawn") or {}
    if spawn.get("position"):
        x, y = spawn["position"]
        eye_h = float(spawn.get("eye_height_m", 1.65))
        # PlayerStart sits on the floor; the pawn adds its own eye height.
        plan.player_start = {"location": [round(c, 2) for c in mapping.to_ue([x, 0.0, y])], "eye_height_cm": eye_h * 100}
        if plan.cameras:
            plan.player_start["rotation"] = [0.0, plan.cameras[0]["rotation"][1], 0.0]

    # Sun: same azimuth as the Blender bake (window-facing + 25 degrees),
    # pointing from the sky towards the house.
    azimuth = float(((validation or {}).get("lighting") or {}).get("sun_azimuth_deg", 135.0))
    elevation = float(preset["sun_elevation_deg"])
    toward = mapping.to_ue([math.cos(math.radians(azimuth)), 0.0, math.sin(math.radians(azimuth))])
    yaw_to_sun = math.degrees(math.atan2(toward[1], toward[0]))
    plan.sun = {"enabled": preset["sun_lux"] > 0 and elevation > 0, "azimuth_plan_deg": azimuth,
                "rotation": [-elevation, yaw_to_sun + 180.0, 0.0], "lux": preset["sun_lux"],
                "color": list(preset["sun_color"])}
    plan.sky = {"atmosphere": True, "skylight_realtime_capture": True, "intensity": preset["sky_intensity"],
                "hdri": render.get("environment")}
    plan.post = {"exposure": "manual", "ev100": preset["ev100"], "lumen_gi": True, "lumen_reflections": True,
                 "tonemapper": "filmic", "eye_height_cm": float(render.get("eyeHeight", 1.65)) * 100}

    levels = {lv["index"]: float(lv.get("elevation_m", 0.0)) for lv in spec.get("levels", [])}
    windowed = _rooms_with_windows(spec)
    for room in spec.get("rooms", []):
        scale = preset["practical_scale"] if room["id"] in windowed else max(1.0, preset["practical_scale"])
        if scale <= 0:
            continue
        base = levels.get(room.get("level", 0), 0.0)
        for i, p in enumerate(room.get("practical_lights") or []):
            x, height, y = p["position"]
            plan.practicals.append({
                "id": f"room{room['id']}_light{i}", "room": room["id"], "kind": p.get("kind", "ceiling"),
                "location": [round(c, 2) for c in mapping.to_ue([x, base + float(height) - 0.05, y])],
                "lumens": round(float(p.get("power_w", 60.0)) * LUMENS_PER_SPEC_WATT * scale, 1),
                "color": list(kelvin_to_rgb(float(p.get("color_k", 3000.0)))),
                "attenuation_cm": 800.0,
            })
    return plan


def _rooms_with_windows(spec: Dict[str, Any]) -> set:
    out = set()
    for o in spec.get("openings", []):
        if o.get("kind") == "window":
            out.update(o.get("rooms") or [])
    return out


def stream_descriptor(level: str, stream_url: Optional[str], ue_version: str, scene_version: Optional[str] = None) -> Dict[str, Any]:
    """ue5_stream.json. The web client opens streamUrl (https only) in a new tab."""
    url = stream_url if stream_url and stream_url.startswith("https://") else None
    return {"schema": "creston.ue5_stream", "version": 1, "level": level, "ueVersion": ue_version,
            "streamUrl": url, "status": "live" if url else "needs_host", "sceneVersion": scene_version}


def parse_script_args(argv: Iterable[str]) -> Dict[str, str]:
    """--key=value pairs from the -script="creston_import.py --a=b ..." command line."""
    out: Dict[str, str] = {}
    for token in argv:
        if token.startswith("--") and "=" in token:
            k, v = token[2:].split("=", 1)
            out[k.replace("-", "_")] = v.strip('"')
    return out
