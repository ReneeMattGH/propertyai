# Visual benchmark

What "good" looks like for a Creston scene, and how the web viewer is held to it.

## Golden references: what exists and what does not

**External golden references are not included yet.** The brief asked for
reference renders (for example UE5 archviz samples or photographed interiors)
with their licensing recorded. None were added, because the licence for each
image has to be checked and recorded by a person before it can go in the
repository, and this work ran unattended. Freely licensed sources to draw from:

| Source | Licence | Use |
| --- | --- | --- |
| Poly Haven (polyhaven.com) interior HDRIs and scenes | CC0 | Lighting references, HDRIs |
| Blender demo files (blender.org/download/demo-files) | Varies per file, many CC0 or CC-BY | Interior lighting benchmarks rendered in Cycles |
| Epic Games "Archviz Interior" learning project | Unreal Engine EULA (use inside UE projects only) | UE5 premium look; **not** redistributable as images here |

When an external reference is added, record it in the table below with its
source URL, licence, and who checked the licence.

| File | Source | Licence | Checked by |
| --- | --- | --- | --- |
| *(none yet)* | | | |

## The reference we do have: our own Cycles render

The ground truth for the web viewer is the **path-traced Cycles render of the
same scene**, written by `blender/build_scene.py` as `preview_cycles.webp`. It
uses the same materials, lighting rig and exposure as the bake, so the web
scene can be compared against it directly.

| File | What it is |
| --- | --- |
| `villa-cycles-reference.webp` | Cycles, villa example, daylight preset, draft tier (128 bake samples), spawn view |
| `villa-viewer-room-views.jpg` | The reference viewer harness (`desktop/src/harness`): the optimised GLB in Three.js with baked lightmaps, ACES and calibrated exposure; spawn view plus one view per room. This is `regression.png` of that build. |
| `villa-web-viewer-dollhouse.jpg` | The client viewer (`WorldSmith DeliveredWorld.tsx`) opening the same optimised GLB, dollhouse mode |

All three come from `contracts/examples/villa` (a synthetic plan, no client data).

## Calibration

The harness and the client viewer read exposure from the GLB
(`extras.crestionRender.exposure = 2^(EV − 2.7)`). The constant was fitted on
the villa spawn view. Mean 8-bit luminance in the harness at viewer exposure
0.6, 1.0, 1.6 and 2.4 was about 65, 89, 116 and 139. Cycles at the preset EV
measured 81. At the daylight preset (EV 3.0) the viewer exposure is 1.23.

## Budgets measured on the villa (draft tier)

| Measure | Value | Budget |
| --- | --- | --- |
| Triangles | 22,390 | 1.5 M |
| Draw calls, worst room view | 184 | 300 |
| Texture memory (RGBA8 + mips) | 96 MB | 512 MB |
| GLB size, meshopt | 5.2 MB (6.3 MB before) | 60 MB (tier budget) |
| Load time in the harness | 2.2 s (local file) | — |
| Frame rate | not measurable in the container (software renderer) | 30 FPS integrated, 55 discrete |

## How to refresh

```
python blender/build_scene.py --spec contracts/examples/villa/scene_spec.json \
  --engine-glb contracts/examples/villa/engine_scene.glb --out <dir> --tier standard
# then, in the desktop app's build, or by hand:
node <harness runner> <dir>/scene.glb <dir>     # writes thumbnail.webp, regression.png, viewer_metrics.json
```

Copy the new images here only when the change is intended; the quality gate's
visual regression check compares each build with the previous version
automatically.
