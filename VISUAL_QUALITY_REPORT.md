# Visual quality report

Brief: "UE5-level visual quality for every project", sections 1 to 13. This
report says what was built, what is measured automatically, what is only
approximated, and what is not done. Evidence images are in
`docs/visual-benchmark/`. Decisions referenced as D-0xx are in WorldSmith
`DECISIONS.md`.

## Summary

Every standard build now goes through a fixed Blender template, a 28-material
PBR pack, real architectural detail, a Cycles lightmap bake, a meshopt-optimised
GLB, a reference render in the same three.js the client uses, and a **26-check
quality gate**. Any failed check blocks publish and is written to
`validation.json` with its reason. A failed candidate can only be published
with a written override (10+ characters), which is stored on the scene
version.

The honest limits:

- No external golden references are included yet. The benchmark is our own
  Cycles render.
- KTX2 textures are not produced, because `toktx` is not available.
- Frame rate can only be measured on a real GPU, so in the container the gate
  always fails it.
- At draft tier on a CPU, the bake is too noisy to pass. The gate catches this,
  as intended.
- The engine still produces no roof, facade detailing or stairs.

## Section by section

| # | Requirement | Status | Where |
| --- | --- | --- | --- |
| 1 | Golden references with licensing | **Gap.** Licences need a person to check. Sources and a licence table are ready; our Cycles render is the reference meanwhile. | `docs/visual-benchmark/README.md` |
| 2 | Master Blender template | Done. Metric units at scale 1.0, AgX, Cycles with GPU detection. HDRI, sun, portals, area fill and practical lights. Eye height 1.65 m, 68° horizontal FOV. Four presets: daylight, overcast, dusk, evening. Exact Blender pin is 4.2.0. | `blender/creston_template.py` |
| 3 | 20+ PBR materials | Done: 28 materials. Each has albedo, roughness, normal and AO maps. Albedo is clamped to 0.02–0.90 linear. Defined in a manifest and saved as a Blender asset library (`export_asset_library.py`; 28 assets, 112 packed textures). | `blender/materials/` |
| 4 | Architectural detail | Done for interiors. 2.5 mm bevels; skirting with door gaps; cornice; door linings and casings; window frames, mullions, glass, inner sills and outer ledges; real boolean openings. Furniture has floor pivots and checks for scale, floor contact, staying inside its room and overlaps. The villa has 7 door frames, 8 window frames, 8 sills, and skirting and cornice in all 6 rooms. | `blender/creston_architecture.py`, `build_scene.py` |
| 5 | Lighting and bake | Done. The sun is matched to the window-facing azimuth (+25°). One Cycles diffuse bake per room tile at 512/1024/2048 px, denoised with OpenImageDenoise. The gate rejects missing, splotchy (denoiser residual and noise) and banded lightmaps. | `blender/creston_bake.py`, gate `bake_*` |
| 6 | GLB | Mostly done. Transforms applied. Weld, dedup, reorder, quantise and EXT_meshopt_compression. WebP textures. Lightmaps relinked. Thumbnail rendered from the final baked GLB. **KTX2 not produced** (D-022). | `desktop/src/main/optimizeGlb.ts` |
| 7 | Three.js | Done. sRGB output, ACES filmic, calibrated exposure and environment intensity from the GLB (D-020). Lightmaps are the primary light, with per-material pages. The client viewer and the harness share the rules. The viewer's existing GTAO and bloom passes are kept as they were; they are not retuned per scene. | WorldSmith `DeliveredWorld.tsx`, `desktop/src/harness/` |
| 8 | Budgets | Measured. Triangles at most 1.5 M; draw calls at most 300 in every room view; texture memory at most 512 MB; GLB size by tier; at least 30 FPS on an integrated GPU and 55 on a discrete one (60 Hz vsync); loading state kept in the viewer. | gate `triangles`, `draw_calls`, `texture_memory`, `glb_size`, `viewer_performance` |
| 9 | Quality gate before publish | Done. 26 checks, each with an id, value, threshold and reason, written to `validation.json["quality_gate"]`. | `floor_plan_reconstruction/engine/quality_gate.py` |
| 10 | Visual regression per room | Done. Each room view is a tile in `regression.png`, compared in Lab against the previous version of the same project. Flagged at more than 15% relative brightness change or a chroma shift over 6. The first version passes. | gate `visual_regression` |
| 11 | Admin app | Done. The scene card shows the preset, material pack, tier and the table of checks. Publish is enabled only when the gate passed or an override reason is written. | `desktop/src/renderer/App.tsx`, `quality.ts` |
| 12 | Publish rule | Enforced in the database. `publish_scene_version` refuses a failed candidate without a reason of 10+ characters and records the override. | WorldSmith migration, D-009, D-017 |
| 13 | Honest report | This file. | |

## The 26 checks

`units`, `wall_thickness`, `plan_conformance`, `architectural_details`,
`materials_everywhere`, `albedo_range`, `texture_resolution`, `colour_space`,
`bake_present`, `bake_resolution`, `bake_denoised`, `bake_clean`,
`bake_banding`, `furniture_scale`, `furniture_contact`, `furniture_clear`,
`lighting_rig`, `camera_and_tonemap`, `glb_size`, `triangles`,
`texture_memory`, `geometry_compressed`, `draw_calls`, `viewer_performance`,
`thumbnail`, `visual_regression`.

(The Phase 5 commit message says 27. The count is 26.)

## Checks that are approximations

| Check | What is wanted | What is measured | Why |
| --- | --- | --- | --- |
| `bake_clean` | No splotches | Mean \|raw − denoised\| / mean per room (at most 0.45), and high-frequency noise of the denoised tile (at most 0.06) | "Splotchy" is a perceptual judgement. A large denoiser correction means the denoiser invented the light. |
| `bake_banding` | No banding | Share of long runs of identical 8-bit steps in smooth gradients (at most 0.25) | Proxy for quantisation banding. |
| `bake_present` | The bake shows light and shadow | Texel coverage of at least 0.12 and a coefficient of variation of at least 0.05 per room | A flat or empty lightmap fails it. |
| `viewer_performance` | 30 FPS on a mid-range laptop | Frame time while turning 360° at spawn, on the GPU of the machine that built it; an integrated GPU (matched by name) needs 30, others 55 | Only the build machine's GPU is available (D-021). |
| `visual_regression` | Nothing got worse | Lab brightness and chroma change per room against the previous version | Detects lighting and material shifts; does not judge composition. |
| `furniture_*` | Nothing floats or intersects | Bounding boxes: floor contact within 2 cm, inside the room polygon, pairwise overlap | Mesh-exact intersection would be slower and noisier. |

## Results on the villa example

Draft tier: 512 px tiles, 128 bake samples, 4 CPU cores, no GPU.

| Item | Result |
| --- | --- |
| Plan conformance | Passed: wall thickness, openings, room areas within 2%, footprint within 2 cm |
| Architecture | 70 objects; 15 openings cut |
| Furniture | 36 placements, 0 missing |
| Bake | 1 page (3584×512), 128 samples in 303 s on CPU |
| GLB | 6.3 MB → 5.2 MB (meshopt); 22,390 triangles; 199 primitives |
| Viewer | Worst room 184 draw calls; 96 MB texture memory; exposure 1.23 |
| Gate | **24 of 26 passed.** Failed: `bake_clean` (residual 0.51–0.84 per room at draft samples) and `viewer_performance` (SwiftShader). Both are expected here (D-021, D-027). |

The earlier 16-sample build had a residual of about 1.0 in every room; 128
samples brought it to 0.51–0.84. A standard-tier build (1024 px, 256 samples)
on the laptop's NVIDIA GPU is the publishable configuration and has not been
run from here.

## Not done

- External golden references with licences (section 1).
- KTX2 or Basis textures (section 6, D-022).
- Roof, facade detailing, stairs and exterior landscaping: the engine's
  scene_spec has floors, ceilings, walls and openings only.
- Per-scene tuning of SSAO and bloom.
- A frame-rate measurement on a real integrated GPU.
- An automated visual gate for UE5 renders (D-026).

## How to reproduce

```
# Blender build (Blender 4.2.0, or the bpy 4.2 wheel)
python blender/build_scene.py --spec contracts/examples/villa/scene_spec.json \
  --engine-glb contracts/examples/villa/engine_scene.glb --out out --tier standard
# Tests
cd floor_plan_reconstruction && python -m pytest tests/test_quality_gate.py   # 16 tests
CRESTON_BLENDER="C:\Program Files\Blender Foundation\Blender 4.2\blender.exe" python -m pytest blender/tests
cd desktop && npm test                                                         # optimiser, harness wiring, runner
```
