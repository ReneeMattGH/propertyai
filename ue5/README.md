# UE5 premium path

Optional, premium. A standard build (Blender to GLB to the web viewer) never
waits on Unreal, and the web client never depends on it.

## What it does

The premium scene is built from the **same `scene_spec.json`** and the **same
Blender-built `scene.glb`** (walls, openings, trim, furniture and authored PBR
materials) as the web scene. Unreal adds real-time Lumen global illumination
and reflections, a physical sky, and a walkable packaged build or a Pixel
Streaming session.

```
scene_spec.json ─► engine ─► Blender (build_scene.py) ─► scene.glb ─┬─► web viewer (threejs scene_version)
                                                                    └─► UnrealEditor-Cmd + creston_import.py
                                                                          ─► RunUAT BuildCookRun ─► ue5_build.zip
                                                                          └─► ue5_stream.json (Pixel Streaming)
```

Unreal is never embedded in the Electron app. The desktop app starts the
pinned `UnrealEditor-Cmd.exe` as an external child process.

## Pin

| Item | Value |
| --- | --- |
| Engine | Unreal Engine **5.4.4** (`PINNED_UE5_VERSION` in `desktop/src/main/settings.ts`) |
| Executable | `C:\Program Files\Epic Games\UE_5.4\Engine\Binaries\Win64\UnrealEditor-Cmd.exe` (Settings, UE5) |
| Template | `ue5/CrestonTemplate/CrestonTemplate.uproject` (fixed; never edited per project) |

The desktop app refuses a premium build if the installed engine does not
report the pinned version (`RENDERER_VERSION_MISMATCH`). `creston_import.py`
checks it again inside the editor (`VALIDATION_MISMATCH`, exit 5).

## Files

| File | Runs where | Purpose |
| --- | --- | --- |
| `creston_ue5_plan.py` | anywhere (pure Python) | Reads the GLB's `crestionRender` extras and `validation.json`; produces the actor plan (cameras, PlayerStart, sun, sky, practical lights, Lumen post process); chooses and checks the coordinate mapping; writes the stream descriptor. |
| `creston_import.py` | inside `UnrealEditor-Cmd` | New level, Interchange scene import of the GLB, bounds check against the plan, actor plan applied, level saved, `GameDefaultMap` set, `ue5_manifest.json` written, `CRESTON_RESULT {json}` printed. |
| `CrestonTemplate/` | — | Minimal project: Python, Editor Scripting, Interchange, Pixel Streaming and Movie Render Queue plugins; Lumen, virtual shadow maps, no static lighting. |
| `tests/` | CI / container | 12 tests: plan, mapping, presets kept in step with Blender, and the import script against a stand-in `unreal` module. |

## Automated build (desktop app)

1. A staff member queues a premium job (a `build_jobs` row with `renderer = 'ue5'`).
2. In the desktop app: **Build next premium (UE5)**. It claims only `ue5` jobs,
   so the standard queue keeps moving.
3. The app runs the engine and Blender as for a standard build, then copies the
   template into the job folder (`<work>/<project>/<job>/ue5/project`) so the
   fixed template is never changed, and runs:

   ```
   UnrealEditor-Cmd.exe <job>\ue5\project\CrestonTemplate.uproject -run=pythonscript
     -script="<resources>\ue5\creston_import.py --spec=… --glb=…\blender\scene.glb
              --validation=…\blender\validation.json --out=<job>\ue5
              --delivery=packaged --expect-version=5.4.4"
     -unattended -nopause -nosplash -stdout -FullStdOutLogOutput
   ```

4. Packaged delivery: `RunUAT.bat BuildCookRun -project=… -platform=Win64
   -clientconfig=Shipping -build -cook -map=<level> -stage -pak -iostore
   -package -archive -archivedirectory=<job>\ue5\archive`, then
   `tar -a -c -f ue5_build.zip` (bsdtar ships with Windows 10 and later).
5. Uploads `ue5_build.zip` (or `ue5_stream.json`), `thumbnail.webp`,
   `validation.json` and `scene_spec.json` to
   `scenes/{org}/{project}/{scene_version}/` and completes the job as a
   `scene_version` with `renderer = 'ue5'` and `ue5_delivery` set.

## Pixel Streaming

Set **Settings → UE5 → delivery** to `pixel_streaming` and **stream URL** to
the https address of the Pixel Streaming player that serves your builds. The
build writes `ue5_stream.json`:

```json
{ "schema": "creston.ue5_stream", "version": 1, "level": "/Game/Creston/Scenes/<run>/L_<run>",
  "ueVersion": "5.4.4-…", "streamUrl": "https://…", "status": "live" }
```

Without a stream URL the status is `needs_host`, and the client sees "The
premium walkthrough is being prepared". Running the signalling server and GPU
host is outside this repository; only https URLs are accepted.

## Manual build (allowed at first)

1. Run a standard build so the job folder has `blender\scene.glb` and `validation.json`.
2. Copy `ue5\CrestonTemplate` to a scratch folder and open it in UE 5.4.4.
3. **Tools → Execute Python Script…**, choose `creston_import.py`, or from a terminal
   run the `UnrealEditor-Cmd` command above.
4. Check the level (cameras `Creston_View_*`, `Creston_PlayerStart`), then
   **Platforms → Windows → Package Project**, zip the output as `ue5_build.zip`.
5. Upload with the desktop app's premium build, or record it by hand with
   `complete_build_job` (renderer `ue5`, `p_ue5_artifact_path`, `p_ue5_delivery`).

## Starting values to tune on the build machine

Physical units cannot be calibrated in the container (no Unreal there):

- Sun: 100,000 lux (daylight), 20,000 lux (dusk), off for overcast and evening.
- Manual exposure, EV100 9 (daylight), 8 (overcast), 6.5 (dusk), 4 (evening).
- Practicals: 12 lumens per scene_spec watt (60 W ≈ 720 lm), 8 m attenuation.

Change them in `UE_PRESETS` and `LUMENS_PER_SPEC_WATT` in `creston_ue5_plan.py`.

## Known limits

- Lightmaps baked by Blender are not used in Unreal; Lumen lights the scene.
- No automated visual quality gate for UE5 renders: the geometry is the same
  as the gated web scene, and the import is checked against the plan bounds.
  A Movie Render Queue still or flythrough (`ue5_flythrough.mp4`) is the next
  step and is listed in `MIGRATION_REPORT.md`.
- The Unreal API calls were checked against the stand-in module only; the first
  real run on the build machine is the acceptance test (runbook step R-6).
