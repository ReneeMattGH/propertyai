"""Build a Creston scene in Unreal Engine 5 from the same scene_spec.

Runs inside the pinned editor, never inside Electron:

  UnrealEditor-Cmd <ue5/CrestonTemplate/CrestonTemplate.uproject> -run=pythonscript
      -script="creston_import.py --spec=scene_spec.json --glb=scene.glb
               --validation=validation.json --out=<dir> --delivery=packaged|pixel_streaming
               --expect-version=5.4 [--stream-url=https://...]"
      -unattended -nopause -nosplash -stdout

Steps: check the engine version against the pin, import the Blender-built GLB
(same geometry, materials and furniture as the web scene) into a fresh level
with Interchange, check the imported bounds against the plan, add the
lighting rig (sun, sky atmosphere, sky light, practicals), Lumen post process
with manual exposure, one CineCamera per fixed view and a PlayerStart, then
save the level and write ue5_manifest.json. The desktop app packages the
project afterwards (RunUAT BuildCookRun) or writes ue5_stream.json.

The last stdout line is `CRESTON_RESULT {json}`. Exit codes: 0 ok, 3 error,
4 the imported scene does not match the plan, 5 version mismatch.
"""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from creston_ue5_plan import (  # noqa: E402
    build_plan,
    choose_mapping,
    parse_script_args,
    read_glb_json,
    stream_descriptor,
)

try:
    import unreal  # type: ignore
except ImportError:  # pragma: no cover - only importable inside the editor
    unreal = None

CONTENT_ROOT = "/Game/Creston/Scenes"


def log(msg: str) -> None:
    line = f"[creston] {msg}"
    if unreal:
        unreal.log(line)
    print(line, flush=True)


def finish(rc: int, payload: dict) -> None:
    print("CRESTON_RESULT " + json.dumps(payload), flush=True)
    if unreal and rc != 0:
        unreal.log_error(payload.get("message", "failed"))
    # Commandlets ignore sys.exit; the desktop app reads CRESTON_RESULT.
    os.environ["CRESTON_EXIT_CODE"] = str(rc)


def engine_version() -> str:
    return str(unreal.SystemLibrary.get_engine_version())  # e.g. "5.4.4-35576357+++UE5+Release-5.4"


def version_matches(installed: str, expected: str) -> bool:
    core = installed.split("-")[0]
    return core == expected or core.startswith(expected + ".")


def import_glb(glb: Path, dest: str):
    """Interchange scene import: meshes and materials as assets, actors in the open level."""
    source = unreal.InterchangeManager.create_source_data(str(glb))
    params = unreal.ImportAssetParameters()
    params.is_automated = True
    manager = unreal.InterchangeManager.get_interchange_manager_scripted()
    manager.import_scene(dest, source, params)


def level_actor_bounds(exclude_classes=("CineCameraActor", "PlayerStart")):
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
    for actor in actors:
        if actor.get_class().get_name() in exclude_classes:
            continue
        if not actor.get_components_by_class(unreal.StaticMeshComponent):
            continue
        origin, extent = actor.get_actor_bounds(False)
        for i, (o, e) in enumerate(zip((origin.x, origin.y, origin.z), (extent.x, extent.y, extent.z))):
            lo[i] = min(lo[i], o - e)
            hi[i] = max(hi[i], o + e)
    return lo, hi


def spawn(cls, location, rotation=(0.0, 0.0, 0.0), label=None):
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actor = subsystem.spawn_actor_from_class(
        cls, unreal.Vector(*location), unreal.Rotator(pitch=rotation[0], yaw=rotation[1], roll=rotation[2])
    )
    if label:
        actor.set_actor_label(label)
    return actor


def apply_plan(plan: dict) -> dict:
    counts = {"cameras": 0, "practicals": 0}
    sun_cfg = plan["sun"]
    if sun_cfg["enabled"]:
        sun = spawn(unreal.DirectionalLight, (0, 0, 2000), sun_cfg["rotation"], "Creston_Sun")
        comp = sun.light_component
        comp.set_intensity(sun_cfg["lux"])
        comp.set_light_color(unreal.LinearColor(*sun_cfg["color"], 1.0))
        comp.set_editor_property("atmosphere_sun_light", True)
        comp.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    spawn(unreal.SkyAtmosphere, (0, 0, 0), label="Creston_SkyAtmosphere")
    sky = spawn(unreal.SkyLight, (0, 0, 500), label="Creston_SkyLight")
    sky.light_component.set_editor_property("real_time_capture", bool(plan["sky"]["skylight_realtime_capture"]))
    sky.light_component.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    sky.light_component.set_intensity(float(plan["sky"]["intensity"]))
    spawn(unreal.ExponentialHeightFog, (0, 0, 0), label="Creston_Fog")

    ppv = spawn(unreal.PostProcessVolume, (0, 0, 0), label="Creston_PostProcess")
    ppv.set_editor_property("unbound", True)
    settings = ppv.settings
    settings.set_editor_property("override_auto_exposure_method", True)
    settings.set_editor_property("auto_exposure_method", unreal.AutoExposureMethod.AEM_MANUAL)
    settings.set_editor_property("override_auto_exposure_apply_physical_camera_exposure", True)
    settings.set_editor_property("auto_exposure_apply_physical_camera_exposure", False)
    settings.set_editor_property("override_auto_exposure_bias", True)
    # Manual exposure: bias relative to EV100 0 (UE's manual exposure reference).
    settings.set_editor_property("auto_exposure_bias", -float(plan["post"]["ev100"]))
    settings.set_editor_property("override_dynamic_global_illumination_method", True)
    settings.set_editor_property("dynamic_global_illumination_method", unreal.DynamicGlobalIlluminationMethod.LUMEN)
    settings.set_editor_property("override_reflection_method", True)
    settings.set_editor_property("reflection_method", unreal.ReflectionMethod.LUMEN)
    ppv.set_editor_property("settings", settings)

    for p in plan["practicals"]:
        light = spawn(unreal.PointLight, p["location"], label=f"Creston_{p['id']}")
        comp = light.light_component
        comp.set_editor_property("intensity_units", unreal.LightUnits.LUMENS)
        comp.set_intensity(p["lumens"])
        comp.set_light_color(unreal.LinearColor(*p["color"], 1.0))
        comp.set_editor_property("attenuation_radius", p["attenuation_cm"])
        comp.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
        counts["practicals"] += 1

    for cam in plan["cameras"]:
        actor = spawn(unreal.CineCameraActor, cam["location"], cam["rotation"], f"Creston_View_{cam['id']}")
        comp = actor.get_cine_camera_component()
        # Horizontal FOV -> focal length on the camera's own filmback.
        comp.set_editor_property("current_focal_length",
                                 comp.filmback.sensor_width / 2 / math.tan(math.radians(cam["hfov_deg"]) / 2))
        counts["cameras"] += 1
    if plan.get("player_start"):
        ps = plan["player_start"]
        spawn(unreal.PlayerStart, [ps["location"][0], ps["location"][1], ps["location"][2] + 92.0],
              ps.get("rotation", (0, 0, 0)), "Creston_PlayerStart")
    return counts


def set_default_map(level_path: str) -> None:
    """Point the packaged game at the generated level.

    The desktop app runs every build on a per-job copy of the template, so
    editing that copy's DefaultEngine.ini never changes the fixed template.
    """
    ini = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_config_dir())) / "DefaultEngine.ini"
    name = level_path.rsplit("/", 1)[-1]
    text = ini.read_text()
    text = re.sub(r"^GameDefaultMap=.*$", f"GameDefaultMap={level_path}.{name}", text, flags=re.M)
    ini.write_text(text)


def main(argv) -> int:
    started = time.time()
    args = parse_script_args(argv)
    missing = [k for k in ("spec", "glb", "out", "delivery", "expect_version") if not args.get(k)]
    if missing:
        finish(3, {"ok": False, "message": f"missing arguments: {missing}"})
        return 3
    if unreal is None:
        finish(3, {"ok": False, "message": "creston_import.py must run inside UnrealEditor-Cmd."})
        return 3

    installed = engine_version()
    if not version_matches(installed, args["expect_version"]):
        finish(5, {"ok": False, "code": "VALIDATION_MISMATCH",
                   "message": f"Unreal {installed} does not match the pinned {args['expect_version']}."})
        return 5

    spec = json.loads(Path(args["spec"]).read_text())
    glb = Path(args["glb"])
    glb_json = read_glb_json(glb)
    validation = json.loads(Path(args["validation"]).read_text()) if args.get("validation") and Path(args["validation"]).exists() else None
    out = Path(args["out"])
    out.mkdir(parents=True, exist_ok=True)
    scene_name = "".join(c if c.isalnum() else "_" for c in str(spec.get("run_id") or spec.get("project_id") or "scene"))
    level_path = f"{CONTENT_ROOT}/{scene_name}/L_{scene_name}"

    log(f"Unreal {installed}; building {level_path}")
    level_subsystem = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    if not level_subsystem.new_level(level_path):
        finish(3, {"ok": False, "message": f"could not create level {level_path}"})
        return 3
    import_glb(glb, f"{CONTENT_ROOT}/{scene_name}/Assets")

    lo, hi = level_actor_bounds()
    mapping, err = choose_mapping(spec, lo, hi)
    if mapping is None:
        finish(4, {"ok": False, "code": "VALIDATION_MISMATCH",
                   "message": f"Imported scene bounds {lo}..{hi} do not match the plan (best error {err:.0f} cm)."})
        return 4
    log(f"coordinate mapping {mapping.name} (bounds error {err:.1f} cm)")

    plan = build_plan(spec, glb_json, validation, mapping).to_json()
    counts = apply_plan(plan)
    level_subsystem.save_current_level()
    set_default_map(level_path)
    log(f"saved level with {counts['cameras']} cameras and {counts['practicals']} practical lights")

    manifest = {"schema": "creston.ue5_manifest", "version": 1, "ue_version": installed, "level": level_path,
                "project_template": unreal.Paths.get_project_file_path(), "delivery": args["delivery"],
                "bounds_cm": {"min": lo, "max": hi}, "bounds_error_cm": round(err, 1), "plan": plan,
                "counts": counts, "seconds": round(time.time() - started, 1)}
    (out / "ue5_manifest.json").write_text(json.dumps(manifest, indent=2))
    outputs = {"ue5_manifest.json": str(out / "ue5_manifest.json")}
    if args["delivery"] == "pixel_streaming":
        desc = stream_descriptor(level_path, args.get("stream_url"), installed, spec.get("run_id"))
        (out / "ue5_stream.json").write_text(json.dumps(desc, indent=2))
        outputs["ue5_stream.json"] = str(out / "ue5_stream.json")
    finish(0, {"ok": True, "level": level_path, "ue_version": installed, "mapping": mapping.name,
               "outputs": outputs, "counts": counts})
    return 0


def _script_argv() -> list:
    # -script="creston_import.py --a=b" arrives as sys.argv[1:] in UE 5.x; fall back to the raw command line.
    if len(sys.argv) > 1:
        return sys.argv[1:]
    if unreal:
        return shlex.split(unreal.SystemLibrary.get_command_line())
    return []


if __name__ == "__main__":
    try:
        main(_script_argv())
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        finish(3, {"ok": False, "code": "RENDERER_FAILED", "message": f"{type(exc).__name__}: {exc}"})
