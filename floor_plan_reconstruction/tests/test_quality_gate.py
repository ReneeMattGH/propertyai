"""Quality gate: every mandatory check blocks publish and writes its reason."""
from __future__ import annotations

import copy
import json
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

cv2 = pytest.importorskip("cv2")

from engine.quality_gate import run_quality_gate  # noqa: E402


def _glb(path: Path, *, compressed=True, lightmap=True, tris=1000, eye=1.65, fov=68.0):
    png = struct.pack(">8sI4sII", b"\x89PNG\r\n\x1a\n", 13, b"IHDR", 1024, 1024) + b"\0" * 20
    doc = {
        "asset": {"version": "2.0"},
        "extensionsUsed": ["EXT_meshopt_compression"] if compressed else [],
        "accessors": [{"count": tris * 3}, {"count": tris * 3}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 1}, "indices": 0}]}],
        "nodes": [{"mesh": 0}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(png)}],
        "images": [{"bufferView": 0, "mimeType": "image/png", "name": "crestion_lightmap_0"}],
        "buffers": [{"byteLength": len(png)}],
        "extras": {"crestionRender": {"toneMapping": "ACESFilmic", "eyeHeight": eye, "fovDeg": fov, "exposure": 1.0, "outputColorSpace": "srgb"}},
    }
    if lightmap:
        doc["extras"]["crestionLightmap"] = {"version": 1, "texture": 0, "page": 0}
    enc = json.dumps(doc).encode()
    enc += b" " * ((4 - len(enc) % 4) % 4)
    binary = png + b"\0" * ((4 - len(png) % 4) % 4)
    path.write_bytes(struct.pack("<III", 0x46546C67, 2, 28 + len(enc) + len(binary)) + struct.pack("<II", len(enc), 0x4E4F534A) + enc
                     + struct.pack("<II", len(binary), 0x004E4942) + binary)


GOOD_VALIDATION = {
    "quality_tier": "standard",
    "preset": "daylight",
    "material_pack": "creston-pbr-v1",
    "units": {"system": "METRIC", "scale_length": 1.0, "view_transform": "AgX"},
    "plan_conformance": {"passed": True, "checks": {"walls_built_at_thickness": True}, "errors": [], "detail": {"walls": [{"measured_m": 0.21}]}},
    "architecture": {"bevel_m": 0.0025, "doors": 2, "door_frames": 2, "windows": 3, "window_frames": 3, "window_sills": 3,
                     "rooms": 2, "rooms_with_skirting": 2, "rooms_with_cornice": 2},
    "materials": {"untextured": [], "materials": {"wall": {"maps": {"albedo": True, "roughness": True, "normal": True, "ao": True},
                                                            "has_albedo": True, "min": 0.3, "max": 0.8, "size": [1024, 1024],
                                                            "colorspaces": {"albedo": "sRGB", "roughness": "Non-Color", "normal": "Non-Color", "ao": "Non-Color"}}}},
    "bake": {"tile_px": 1024, "denoised": True, "denoiser": "OpenImageDenoise",
             "rooms": [{"room": 0, "coverage": 0.6, "cv": 0.6, "residual": 0.2, "noise": 0.01, "banding": 0.0, "mean": 0.2}]},
    "furniture": [{"id": "sofa", "scale_ok": True, "floor_contact_ok": True, "pivot_ok": True, "inside_room_ok": True}],
    "lighting": {"window_portals": 3, "sun": True},
}
GOOD_METRICS = {"ok": True, "gpu": "NVIDIA GeForce RTX 3060", "softwareRenderer": False, "fps": 59.8, "frameMsP95": 18,
                "maxDrawCalls": 120, "views": [{"id": "spawn", "tile": [0, 0]}], "sheetTile": [48, 27, 1]}


def _folder(tmp_path: Path, validation=None, metrics=None, **glb):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    (out / "validation.json").write_text(json.dumps(validation or GOOD_VALIDATION))
    _glb(out / "scene.glb", **glb)
    rng = np.random.default_rng(0)
    cv2.imwrite(str(out / "thumbnail.webp"), rng.integers(0, 255, (36, 64, 3), dtype=np.uint8))
    cv2.imwrite(str(out / "regression.png"), np.full((27, 48, 3), 120, np.uint8))
    return out, (GOOD_METRICS if metrics is None else metrics)


def test_a_good_scene_passes_and_is_recorded(tmp_path):
    out, metrics = _folder(tmp_path)
    result = run_quality_gate(out, viewer_metrics=metrics)
    assert result["passed"], result["failed_checks"]
    assert json.loads((out / "validation.json").read_text())["quality_gate"]["passed"] is True


@pytest.mark.parametrize("mutate,check", [
    (lambda v: v["units"].update(scale_length=0.01), "units"),
    (lambda v: v["architecture"].update(window_sills=1), "architectural_details"),
    (lambda v: v["materials"].update(untextured=["Item_sofa[0]"]), "materials_everywhere"),
    (lambda v: v["materials"]["materials"]["wall"].update(max=1.0), "albedo_range"),
    (lambda v: v["materials"]["materials"]["wall"]["colorspaces"].update(normal="sRGB"), "colour_space"),
    (lambda v: v["bake"]["rooms"][0].update(cv=0.0), "bake_present"),
    (lambda v: v["bake"]["rooms"][0].update(residual=1.2), "bake_clean"),
    (lambda v: v["bake"].update(tile_px=512), "bake_resolution"),
    (lambda v: v["bake"].update(denoised=False), "bake_denoised"),
    (lambda v: v["furniture"][0].update(floor_contact_ok=False), "furniture_contact"),
    (lambda v: v["furniture"][0].update(overlaps=["bed"]), "furniture_clear"),
    (lambda v: v["plan_conformance"].update(passed=False, errors=["room 1: area"]), "plan_conformance"),
])
def test_each_failure_blocks_publish_with_a_reason(tmp_path, mutate, check):
    v = copy.deepcopy(GOOD_VALIDATION)
    mutate(v)
    out, metrics = _folder(tmp_path, validation=v)
    result = run_quality_gate(out, viewer_metrics=metrics)
    assert not result["passed"] and check in result["failed_checks"]
    failed = next(c for c in result["checks"] if c["id"] == check)
    assert failed["reason"]
    stored = json.loads((out / "validation.json").read_text())["quality_gate"]
    assert check in stored["failed_checks"]


def test_glb_budgets_and_render_settings(tmp_path):
    out, metrics = _folder(tmp_path, compressed=False, tris=2_000_000, eye=1.2)
    failed = run_quality_gate(out, viewer_metrics=metrics)["failed_checks"]
    assert {"geometry_compressed", "triangles", "camera_and_tonemap"} <= set(failed)


def test_viewer_metrics_must_come_from_a_gpu(tmp_path):
    out, _ = _folder(tmp_path)
    soft = dict(GOOD_METRICS, gpu="SwiftShader", softwareRenderer=True)
    assert "viewer_performance" in run_quality_gate(out, viewer_metrics=soft)["failed_checks"]
    slow_igpu = dict(GOOD_METRICS, gpu="Intel(R) UHD Graphics 620", fps=24)
    assert "viewer_performance" in run_quality_gate(out, viewer_metrics=slow_igpu)["failed_checks"]
    ok_igpu = dict(GOOD_METRICS, gpu="Intel(R) Iris(R) Xe Graphics", fps=34)
    assert "viewer_performance" not in run_quality_gate(out, viewer_metrics=ok_igpu)["failed_checks"]
    busy = dict(GOOD_METRICS, maxDrawCalls=420)
    assert "draw_calls" in run_quality_gate(out, viewer_metrics=busy)["failed_checks"]
    assert {"viewer_performance", "thumbnail"} <= set(run_quality_gate(out, viewer_metrics={})["failed_checks"])


def test_regression_flags_a_brightness_shift(tmp_path):
    out, metrics = _folder(tmp_path)
    prev = tmp_path / "prev"
    prev.mkdir()
    cv2.imwrite(str(prev / "regression.png"), np.full((27, 48, 3), 120, np.uint8))
    assert run_quality_gate(out, previous_dir=prev, viewer_metrics=metrics)["passed"]
    cv2.imwrite(str(prev / "regression.png"), np.full((27, 48, 3), 200, np.uint8))
    result = run_quality_gate(out, previous_dir=prev, viewer_metrics=metrics)
    assert "visual_regression" in result["failed_checks"]
    assert result["regression"]["flagged"][0]["view"] == "spawn"
