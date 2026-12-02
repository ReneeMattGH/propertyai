"""Runs the Blender build on the benchmark villa scene_spec (draft tier).

Needs the bpy 4.2 wheel (python3.11 -m pip install bpy==4.2.0) or a Blender
4.2.0 binary via CRESTON_BLENDER. About 2 minutes on 4 CPU cores.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "contracts" / "examples" / "villa" / "scene_spec.json"
SCRIPT = ROOT / "blender" / "build_scene.py"
ENGINE_GLB = os.environ.get("CRESTON_VILLA_GLB") or str(ROOT / "contracts" / "examples" / "villa" / "engine_scene.glb")


def _runner() -> list[str] | None:
    exe = os.environ.get("CRESTON_BLENDER")
    if exe and Path(exe).exists():
        return [exe, "--factory-startup", "-b", "--python-exit-code", "3", "--python", str(SCRIPT), "--"]
    py = os.environ.get("CRESTON_BPY_PYTHON")
    if py and Path(py).exists():
        return [py, str(SCRIPT)]
    return None


@pytest.fixture(scope="module")
def build(tmp_path_factory):
    runner = _runner()
    if not runner or not ENGINE_GLB:
        pytest.skip("set CRESTON_BLENDER or CRESTON_BPY_PYTHON and CRESTON_VILLA_GLB")
    out = tmp_path_factory.mktemp("blender")
    proc = subprocess.run(runner + ["--spec", str(SPEC), "--engine-glb", ENGINE_GLB, "--out", str(out),
                                    "--tier", "draft", "--samples", "16", "--expect-version", "4.2.0"],
                          capture_output=True, text=True, timeout=1800)
    line = [l for l in proc.stdout.splitlines() if l.startswith("CRESTON_RESULT ")][-1]
    return proc.returncode, json.loads(line[15:]), out


def test_build_passes_plan_conformance(build):
    rc, result, out = build
    assert rc == 0 and result["passed"], result
    v = json.loads((out / "validation.json").read_text())
    assert all(v["plan_conformance"]["checks"].values())
    assert v["units"] == {"system": "METRIC", "scale_length": 1.0, "view_transform": "AgX"}


def test_architectural_detail_is_present(build):
    _, _, out = build
    a = json.loads((out / "validation.json").read_text())["architecture"]
    assert a["door_frames"] == a["doors"] and a["window_frames"] == a["windows"] == a["window_sills"]
    assert a["rooms_with_skirting"] == a["rooms"] == a["rooms_with_cornice"]
    assert 0.002 <= a["bevel_m"] <= 0.003


def test_materials_and_furniture(build):
    _, _, out = build
    v = json.loads((out / "validation.json").read_text())
    assert v["materials"]["untextured"] == []
    for m in v["materials"]["materials"].values():
        assert m["min"] >= 0.019 and m["max"] <= 0.91, m
    for f in v["furniture"]:
        assert f["scale_ok"] and f["floor_contact_ok"] and f.get("inside_room_ok", True), f


def test_glb_carries_lightmap_and_render_settings(build):
    import struct

    _, _, out = build
    blob = (out / "scene.glb").read_bytes()
    doc = json.loads(blob[20:20 + struct.unpack("<I", blob[12:16])[0]])
    extras = doc["extras"]
    assert extras["crestionLightmap"]["texCoord"] == 1
    assert extras["crestionRender"]["toneMapping"] == "ACESFilmic"
    assert len(extras["crestionRender"]["views"]) >= 2
    assert all("TEXCOORD_1" in p["attributes"] for m in doc["meshes"] for p in m["primitives"])


def test_version_pin_is_enforced(tmp_path):
    runner = _runner()
    if not runner or not ENGINE_GLB:
        pytest.skip("no Blender")
    proc = subprocess.run(runner + ["--spec", str(SPEC), "--engine-glb", ENGINE_GLB, "--out", str(tmp_path),
                                    "--expect-version", "9.9.9"], capture_output=True, text=True, timeout=300)
    line = [l for l in proc.stdout.splitlines() if l.startswith("CRESTON_RESULT ")][-1]
    assert json.loads(line[15:])["error_code"] == "RENDERER_VERSION_MISMATCH"
    assert proc.returncode != 0
