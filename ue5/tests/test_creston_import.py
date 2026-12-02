"""creston_import.py glue, run against a stand-in `unreal` module.

This cannot prove the Unreal API calls are right (only a real editor can);
it checks the argument handling, the version pin, the bounds check and the
outputs and CRESTON_RESULT line the desktop app relies on.
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

UE5 = Path(__file__).resolve().parents[1]
VILLA = UE5.parent / "contracts" / "examples" / "villa"
sys.path.insert(0, str(UE5))

from creston_ue5_plan import CANDIDATE_MAPPINGS, footprint_gltf, ue_bounds  # noqa: E402


def _glb(path: Path) -> Path:
    import struct
    doc = {"asset": {"version": "2.0"}, "extras": {"crestionRender": {"preset": "daylight", "views": [
        {"id": "spawn", "room": 0, "eye": [1.455, 1.65, 3.71], "target": [3.7, 1.3, 1.8], "fov_deg": 68}]}}}
    enc = json.dumps(doc).encode()
    enc += b" " * ((4 - len(enc) % 4) % 4)
    path.write_bytes(struct.pack("<III", 0x46546C67, 2, 20 + len(enc)) + struct.pack("<II", len(enc), 0x4E4F534A) + enc)
    return path


def _fake_unreal(tmp: Path, version: str, offset_cm: float = 0.0):
    spec = json.loads((VILLA / "scene_spec.json").read_text())
    lo, hi = ue_bounds(CANDIDATE_MAPPINGS[0], *footprint_gltf(spec))
    centre = [(a + b) / 2 + offset_cm for a, b in zip(lo, hi)]
    half = [(b - a) / 2 for a, b in zip(lo, hi)]
    house = mock.MagicMock()
    house.get_class.return_value.get_name.return_value = "StaticMeshActor"
    house.get_actor_bounds.return_value = (SimpleNamespace(x=centre[0], y=centre[1], z=centre[2]),
                                           SimpleNamespace(x=half[0], y=half[1], z=half[2]))
    config = tmp / "Config"
    config.mkdir(exist_ok=True)
    (config / "DefaultEngine.ini").write_text("[/Script/EngineSettings.GameMapsSettings]\nGameDefaultMap=/Engine/Maps/Entry\n")
    ue = mock.MagicMock()
    ue.SystemLibrary.get_engine_version.return_value = version
    ue.Paths.convert_relative_path_to_full.return_value = str(config)
    ue.Paths.get_project_file_path.return_value = str(tmp / "CrestonTemplate.uproject")
    actors = ue.get_editor_subsystem.return_value
    actors.get_all_level_actors.return_value = [house]
    actors.new_level.return_value = True
    spawned = actors.spawn_actor_from_class.return_value
    spawned.get_cine_camera_component.return_value.filmback.sensor_width = 36.0
    return ue, config


def _run(tmp_path, capsys, version="5.4.4-35576357+++UE5+Release-5.4", offset=0.0, delivery="pixel_streaming"):
    ue, config = _fake_unreal(tmp_path, version, offset)
    with mock.patch.dict(sys.modules, {"unreal": ue}):
        import creston_import
        importlib.reload(creston_import)
        creston_import.main([
            f"--spec={VILLA / 'scene_spec.json'}", f"--glb={_glb(tmp_path / 'scene.glb')}", f"--out={tmp_path / 'out'}",
            f"--delivery={delivery}", "--expect-version=5.4", "--stream-url=https://stream.example/p",
        ])
    line = [l for l in capsys.readouterr().out.splitlines() if l.startswith("CRESTON_RESULT ")][-1]
    return json.loads(line[len("CRESTON_RESULT "):]), config, ue


def test_builds_level_and_writes_outputs(tmp_path, capsys):
    result, config, ue = _run(tmp_path, capsys)
    assert result["ok"], result
    assert result["mapping"] == "x,y,h" and result["counts"]["cameras"] == 1
    manifest = json.loads(Path(result["outputs"]["ue5_manifest.json"]).read_text())
    assert manifest["level"].startswith("/Game/Creston/Scenes/") and manifest["bounds_error_cm"] < 1
    stream = json.loads(Path(result["outputs"]["ue5_stream.json"]).read_text())
    assert stream["status"] == "live"
    assert f"GameDefaultMap={manifest['level']}." in (config / "DefaultEngine.ini").read_text()
    ue.get_editor_subsystem.return_value.save_current_level.assert_called_once()


def test_version_pin_is_enforced(tmp_path, capsys):
    result, _, _ = _run(tmp_path, capsys, version="5.3.2-29314046+++UE5+Release-5.3")
    assert not result["ok"] and result["code"] == "VALIDATION_MISMATCH"


def test_misplaced_import_is_refused(tmp_path, capsys):
    result, _, ue = _run(tmp_path, capsys, offset=900.0)
    assert not result["ok"] and result["code"] == "VALIDATION_MISMATCH"
    ue.get_editor_subsystem.return_value.save_current_level.assert_not_called()


def test_refuses_to_run_outside_unreal(capsys):
    with mock.patch.dict(sys.modules, {"unreal": None}):
        import creston_import
        importlib.reload(creston_import)
        assert creston_import.main(["--spec=a", "--glb=b", "--out=c", "--delivery=packaged", "--expect-version=5.4"]) == 3
