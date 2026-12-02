"""UE5 premium path: the parts that do not need an Unreal install."""
from __future__ import annotations

import ast
import json
import math
import re
import sys
from pathlib import Path

import pytest

UE5 = Path(__file__).resolve().parents[1]
ROOT = UE5.parent
sys.path.insert(0, str(UE5))

from creston_ue5_plan import (  # noqa: E402
    CANDIDATE_MAPPINGS,
    UE_PRESETS,
    build_plan,
    choose_mapping,
    footprint_gltf,
    look_rotation,
    parse_script_args,
    read_glb_json,
    stream_descriptor,
    ue_bounds,
)

VILLA = ROOT / "contracts" / "examples" / "villa"
SPEC = json.loads((VILLA / "scene_spec.json").read_text())
EXPECTED = CANDIDATE_MAPPINGS[0]


def _render_extras():
    """crestionRender as blender/build_scene.py writes it (subset)."""
    eye = [1.455, 1.65, 3.71]
    return {"extras": {"crestionRender": {
        "preset": "daylight", "environment": "forest", "eyeHeight": 1.65,
        "views": [{"id": "spawn", "room": 0, "eye": eye, "target": [3.7178, 1.3061, 1.7705], "fov_deg": 68}],
    }}}


def test_mapping_is_chosen_from_the_imported_bounds():
    lo, hi = footprint_gltf(SPEC)
    for m in CANDIDATE_MAPPINGS:
        amin, amax = ue_bounds(m, lo, hi)
        # Slabs and trim overhang the wall footprint by a few centimetres.
        amin = [c - 8 for c in amin]
        amax = [c + 8 for c in amax]
        chosen, err = choose_mapping(SPEC, amin, amax)
        assert chosen is m and err <= 10


def test_a_scene_in_the_wrong_place_is_refused():
    lo, hi = footprint_gltf(SPEC)
    amin, amax = ue_bounds(EXPECTED, lo, hi)
    chosen, err = choose_mapping(SPEC, [c + 500 for c in amin], [c + 500 for c in amax])
    assert chosen is None and err > 40
    # Imported at 1/100 scale (a units bug) is refused too.
    chosen, _ = choose_mapping(SPEC, [c / 100 for c in amin], [c / 100 for c in amax])
    assert chosen is None


def test_plan_places_cameras_sun_and_practicals():
    validation = {"lighting": {"sun_azimuth_deg": 90.0}}
    plan = build_plan(SPEC, _render_extras(), validation, EXPECTED).to_json()
    cam = plan["cameras"][0]
    assert cam["location"] == [145.5, 371.0, 165.0]  # eye height 1.65 m
    pitch, yaw, _ = cam["rotation"]
    assert -10 < pitch < 0  # looking slightly down at the room
    assert math.isclose(yaw, math.degrees(math.atan2(177.05 - 371.0, 371.78 - 145.5)), abs_tol=0.01)
    assert cam["vfov_deg"] < cam["hfov_deg"]
    assert plan["player_start"]["location"] == [145.5, 371.0, 0.0]
    # Sun comes from plan +y (azimuth 90) and points back at the house, downwards.
    sun = plan["sun"]
    assert sun["enabled"] and sun["rotation"][0] == -42.0
    assert math.isclose(sun["rotation"][1] % 360, 270.0, abs_tol=0.01)
    # Daylight: practicals off in windowed rooms, on in windowless ones.
    windowed = {r for o in SPEC["openings"] if o["kind"] == "window" for r in o.get("rooms", [])}
    lit = {p["room"] for p in plan["practicals"]}
    assert lit and not (lit & windowed)
    assert plan["post"]["exposure"] == "manual" and plan["post"]["lumen_gi"]


def test_evening_lights_every_room():
    spec = dict(SPEC, render=dict(SPEC["render"], lighting_preset="evening"))
    extras = _render_extras()
    extras["extras"]["crestionRender"]["preset"] = "evening"
    plan = build_plan(spec, extras, None, EXPECTED).to_json()
    assert not plan["sun"]["enabled"]
    assert {p["room"] for p in plan["practicals"]} == {r["id"] for r in SPEC["rooms"] if r.get("practical_lights")}


def test_ue_presets_follow_the_blender_presets():
    src = (ROOT / "blender" / "creston_template.py").read_text()
    for name, cfg in UE_PRESETS.items():
        m = re.search(rf'"{name}": Preset\("{name}", "[^"]+", ([^,]+), ([^,]+), ([^,]+), (\([^)]*\)), [^,]+, \w+, [^,]+, ([^,]+),', src)
        assert m, name
        assert float(m.group(3)) == cfg["sun_elevation_deg"], name
        assert tuple(ast.literal_eval(m.group(4))) == tuple(cfg["sun_color"]), name
        assert float(m.group(5)) == cfg["practical_scale"], name  # after hdri..portal, fill
        assert (float(m.group(2)) > 0) == (cfg["sun_lux"] > 0), name


def test_stream_descriptor_only_accepts_https():
    assert stream_descriptor("/Game/L", "https://stream.example/p", "5.4.4")["status"] == "live"
    bad = stream_descriptor("/Game/L", "javascript:alert(1)", "5.4.4")
    assert bad["streamUrl"] is None and bad["status"] == "needs_host"


def test_script_args_and_look_rotation():
    args = parse_script_args(["--spec=a b.json", "--expect-version=5.4", "--delivery=packaged", "-stdout"])
    assert args == {"spec": "a b.json", "expect_version": "5.4", "delivery": "packaged"}
    assert look_rotation((0, 0, 0), (100, 0, 0)) == (0.0, 0.0, 0.0)
    assert look_rotation((0, 0, 0), (0, 100, -100))[0] == pytest.approx(-45.0)


def test_reads_render_extras_from_a_built_glb():
    glb = Path("/tmp/claude-0/bout128/scene.glb")
    if not glb.exists():
        pytest.skip("no Blender build output on this machine")
    doc = read_glb_json(glb)
    plan = build_plan(SPEC, doc, None, EXPECTED).to_json()
    assert len(plan["cameras"]) == len(doc["extras"]["crestionRender"]["views"]) >= 2
