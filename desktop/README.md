# Creston Admin (desktop)

Electron + React + TypeScript. Claims approved build jobs, builds them on this
machine with the Python engine (sidecar over stdio) and headless Blender, runs
the quality gate, uploads an immutable scene version and lets staff publish it.

## Run

```bash
cd propertyai/desktop
npm ci
npm run build        # main (tsc) + renderer (vite)
npm start            # electron .
npm run dev          # vite dev server + electron with reload
npm test             # vitest (uses the engine venv for the real-sidecar test)
npm run typecheck
npm run dist         # installer via electron-builder (NSIS on Windows)
```

Set in Settings on first run: website URL, Supabase URL and **publishable**
key, engine folder (`propertyai/floor_plan_reconstruction`), its Python
(`gpu_venv\Scripts\python.exe`), the Blender 4.2.0 executable, and optionally
UE5 5.4.4 `UnrealEditor-Cmd.exe` plus the template project.

## Pieces

| File | Role |
| --- | --- |
| `src/main/sidecar.ts` | Spawns `python sidecar.py`, JSON-lines requests with progress, restart on exit |
| `src/main/blender.ts` | `blender --factory-startup -b --python blender/build_scene.py -- ...` |
| `src/main/ue5.ts` | `UnrealEditor-Cmd <template> -run=pythonscript -script=ue5/creston_import.py` |
| `src/main/rendererVersions.ts` | Exact version pins; a mismatch refuses the build |
| `src/main/api.ts` | Supabase RPCs with the staff JWT; website routes for signed URLs |
| `src/main/uploadQueue.ts` | Persisted offline upload queue with backoff and fresh signed URLs |
| `src/main/assetCache.ts` | Catalogue GLB cache keyed by sha256 |
| `src/main/buildRunner.ts` | claim → sources → engine → contracts → Blender → gate → upload |
| `src/main/updateCheck.ts` | Forced minimum version from `/api/admin/desktop-version` |
| `src/renderer/App.tsx` | Sign-in (staff only), jobs, project detail, log, publish, settings |
