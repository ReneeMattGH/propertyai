# Level 3.9 Engineering Recovery Report

Date: 2026-11-28
Scope: `propertyai/floor_plan_reconstruction`
Benchmark: [level_3_9_recovery_benchmark.json](level_3_9/benchmark/level_3_9_recovery_benchmark.json)
Benchmark timestamp: 2026-11-28 16:56:17
Benchmark status: `COMPLETED_WITH_FAILURES`
Benchmark exit code: `1` (the evaluator's expected strict-failure exit)

## Verdict

**Strict ten-plan Level 3.9 acceptance: FAIL.**

**Anti-collapse recovery: PASS for every GLB produced by the current benchmark run.**

The current run produced eight valid, drawing-derived GLBs. All eight have distinct SHA-256 hashes, bounding boxes, vertex/face counts, and combined geometry signatures. None is the legacy repeated `12.15 × 9.15 × 2.90 m` four-room scene. No synthetic fallback rooms were emitted.

The ten-plan acceptance still fails because plans 02 and 03 did not produce rooms or GLBs, only four of ten room counts match the benchmark metadata, only two of ten dimension gates pass, and only six of ten plans have drawing-derived scale evidence. Several failures are caused by incorrect benchmark metadata rather than engine error; those contradictions are documented below and were not used to relax any gate.

## Integrity Boundaries

- Benchmark ground truth was used only after reconstruction for scoring. Every pipeline call passed `client_confirmed_dimensions=None`.
- The evaluator's explicit `85.0 px/m` value is a morphology prior, not hidden dimensional evidence. It is reported as `provided_scale_prior` with confidence `0.35` when no drawing or client scale is available.
- OCR-derived scale remains `AI_INFERRED`; it is not presented as client-verified.
- The independent GLB audit selected only plans with `pipeline_success: true` and verified each file's current SHA-256 against the benchmark JSON.
- Old `plan_02/scene.glb` and `plan_03/scene.glb` files remain on disk from earlier runs. They are stale artifacts, are excluded from this audit, and are not evidence of current pipeline success.
- No acceptance threshold, room-count rule, dimension tolerance, or anti-collapse rule was weakened to obtain a pass.

## Reproduction Commands

Run from `D:\Mac\project\WorldSmith` using the required GPU environment.

Full reconstruction test suite:

```powershell
& "d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\gpu_venv\Scripts\python.exe" -m pytest propertyai/floor_plan_reconstruction -q
```

Final parser/service regression run, from `D:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction`:

```powershell
& "d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\gpu_venv\Scripts\python.exe" -m pytest tests/multi_model/test_ai_services.py -q
```

Authoritative benchmark:

```powershell
& "d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\gpu_venv\Scripts\python.exe" "d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\level_3_9\evaluate_level_3_9_recovery.py"
```

Measured results:

- Full suite: `159 passed, 2437 warnings in 194.85s`.
- Focused integration set: `19 passed, 1 warning in 25.47s`.
- Final OCR/service regression set after the last parser guard: `11 passed in 5.93s`.
- Benchmark: ten attempts, eight successes, two failures, `COMPLETED_WITH_FAILURES`, exit code `1`.

Runtime versions: Python 3.11.9, OpenCV 4.10.0, NumPy 2.3.5, trimesh 5.2.0, Torch 2.5.1+cu121, PaddleOCR 3.7.0, PaddlePaddle 3.3.1.

## Acceptance Ledger

| Gate | Required | Measured | Result |
|---|---:|---:|---|
| Pipeline successes | 10/10 | 8/10 | FAIL |
| Current GLBs produced and valid | 10/10 | 8/10 | FAIL |
| Unique current bounding boxes | 10/10 | 8/10 | FAIL |
| Unique current GLB hashes | 10/10 | 8/10 | FAIL |
| Unique current geometry signatures | 10/10 | 8/10 | FAIL |
| Synthetic fallback rooms | 0 | 0 | PASS |
| Legacy synthetic-scene collapse | None | None detected | PASS |
| Room counts matching metadata | 10/10 | 4/10 | FAIL |
| Both footprint axes within 5% of metadata | 10/10 | 2/10 | FAIL |
| Drawing-derived scale calibration | 10/10 | 6/10 | FAIL |

`all_glbs_valid: false` in the aggregate JSON means the ten-plan set is incomplete: plans 02 and 03 have no current GLB. The independent audit found all eight GLBs that were produced to be valid and watertight.

## Per-Plan Measured Results

GLB extents are Z-up: X and Y are footprint axes; Z is height. Dimension errors are reported against the evaluator's metadata, with major-axis error first and minor-axis error second.

| Plan | Pipeline | Scale source / px per m | Rooms extracted / metadata | GLB X × Y × Z (m) | Vertices / faces | Major / minor error | Room + dimension gates | SHA-256 prefix |
|---|---|---|---:|---|---:|---:|---|---|
| 01 | Success | Local-room OCR / 94.562 | 6 / 6 | 12.736 × 9.564 × 2.900 | 288 / 432 | 6.13% / 6.26% | Pass / Fail | `e02e0f1f4107` |
| 02 | **Failed** | None | 0 / 4 | No current GLB | 0 / 0 | — | Fail / Fail | — |
| 03 | **Failed** | None | 0 / 6 | No current GLB | 0 / 0 | — | Fail / Fail | — |
| 04 | Success | Explicit prior / 85.000 | 11 / 5 | 15.006 × 12.100 × 2.900 | 852 / 1332 | 3.49% / 8.04% | Fail / Fail | `243c4fe1217a` |
| 05 | Success | Explicit prior / 85.000 | 7 / 5 | 11.182 × 8.582 × 2.900 | 576 / 904 | 18.97% / 19.79% | Fail / Fail | `26212248a52e` |
| 06 | Success | External OCR / 73.625 | 4 / 4 | 12.008 × 9.020 × 2.900 | 192 / 288 | 20.08% / 12.75% | Pass / Fail | `b40232f7d1b2` |
| 07 | Success | External OCR / 67.037 | 5 / 3 | 10.652 × 7.669 × 2.900 | 300 / 460 | 33.16% / 27.82% | Fail / Fail | `e7ea667cbe59` |
| 08 | Success | External OCR / 62.689 | 11 / 6 | 15.646 × 11.115 × 2.900 | 936 / 1472 | 13.08% / 7.37% | Fail / Fail | `8a023ba35953` |
| 09 | Success | External OCR / 85.152 | 5 / 5 | 11.198 × 8.850 × 2.900 | 240 / 360 | 1.80% / 1.67% | **Pass / Pass** | `7925c689266f` |
| 10 | Success | External OCR / 71.227 | 7 / 7 | 15.435 × 9.819 × 2.900 | 336 / 504 | 2.90% / 3.74% | **Pass / Pass** | `80682c345ef8` |

Aggregate observations:

- Room-count matches: plans 01, 06, 09, and 10.
- Dimension-gate passes: plans 09 and 10 only.
- Drawing-calibrated plans: 01, 06, 07, 08, 09, and 10.
- Distinct room-count configurations: six.
- Non-rectangular/rotated extracted rooms: 31.
- Synthetic fallback rooms: zero.

## Independent `trimesh` Audit

The final independent audit re-opened the eight current `scene.glb` files and checked file hashes, mesh validity, finite vertices, extents, and uniqueness.

| Check | Measured |
|---|---:|
| Current GLBs audited | 8 |
| SHA-256 hashes matching the benchmark JSON | 8/8 |
| Unique SHA-256 hashes | 8 |
| Unique bounding boxes | 8 |
| Unique vertex/face/extent geometry signatures | 8 |
| Watertight meshes | 8/8 |
| GLBs with all-finite vertices | 8/8 |
| Total vertices | 3,720 |
| Total faces | 5,752 |
| Legacy `12.15 × 9.15 × 2.90 m` collapse instances | 0 |
| Stale failed-plan GLBs included | 0 |

Watertightness and finite vertices establish file/mesh validity, not dimensional or semantic accuracy. Accuracy remains governed by the separate room-count and 5% footprint gates.

## Drawing Evidence vs Benchmark Metadata

These contradictions are release-relevant. The engine should be evaluated against evidence visible in the drawing or client-confirmed dimensions, not unsupported metadata. Correcting the benchmark is not the same as weakening acceptance.

| Plan | Evidence in the supplied image | Metadata claim | Assessment |
|---|---|---|---|
| 01 | Six labelled rooms. Header includes `Ground floor - 12.0 MAIN ENTRANCE scale 1:100`; internal room dimensions are visible. A combined literal `12.0 × 9.0 m` outer-size annotation is not visible. | 12 × 9 m, six rooms | Room recovery succeeds. Local room dimensions yield 94.562 px/m. The metadata dimensions appear nominal or derived from the filename rather than literal outer GLB extents, so the 5% gate remains failed. |
| 02 | Furnished render with Bedroom 2, Bathroom, Kitchen, Living Room, Bedroom 1, and Entrance; no visible dimensions. | 6.5 × 13.3 m, four rooms | Metadata dimensions are unsupported and the five main spaces plus Entrance do not establish four rooms. The current engine failure is genuine, not a stale-file or scoring artifact. |
| 03 | Essentially the same furnished arrangement as plan 02; no visible dimensions. | 7.11 × 11.53 m, six rooms | Metadata dimensions and six-room count are unsupported by the image. The current engine failure is genuine. |
| 04 | One image combines Ground Floor and First Floor. There are twelve labelled spaces across the two plans. | 14.5 × 11.2 m, five rooms | Dimensions are unsupported. The engine emits eleven rooms into one scene because floor/storey separation is not implemented. This is an engine limitation plus a benchmark-definition problem. |
| 05 | Another combined two-floor image with twelve labelled spaces and a near-duplicate layout to plan 04. | 13.8 × 10.7 m, five rooms | Dimensions and room count are unsupported. Seven rooms are extracted into one storey. Multi-floor handling is required before this can be judged as a single-plan reconstruction. |
| 06 | Drawing visibly labels 12 m and 9 m. Four rooms are shown. | 10 × 8 m, four rooms | The engine reconstructs approximately 12.01 × 9.02 m, consistent with the drawing. The dimension-gate failure is a metadata contradiction, not an OCR/scale failure. Room count passes. |
| 07 | Drawing visibly labels 10 m and 8 m. Four named areas include Kitchen, with an additional unlabeled lower-left space. | 8 × 6 m, three rooms, three windows | The metadata dimensions and room count conflict with the drawing. Five extracted rooms are plausible. No window symbols are clearly visible, so window precision remains unverified despite seven detections. |
| 08 | Drawing shows `50'-0"`, `40'-0"`, `PLOT SIZE : 50' x 40'`, and `BUILT UP : 1420 SQ.FT.`. Eleven spaces are labelled. | 18 × 12 m, six rooms, unrelated room names | Drawing conversion is 15.24 × 12.192 m, not 18 × 12 m. External OCR calibration is drawing-derived. Eleven extracted rooms match the visible count, not the metadata count. |
| 09 | Single-level L-shaped drawing labelled 11.0 m × 9.0 m, with five labelled spaces. | 11 × 9 m, five rooms, duplex, four windows | Room and dimension gates pass. The image is one storey, not a duplex. No window symbols are clearly visible; the engine reports two windows, so window semantics remain uncertain. |
| 10 | Single-level commercial office labelled 15.0 m × 10.2 m, with seven spaces including Corridor. | 15 × 10.2 m, seven rooms, six windows | Room and dimension gates pass. The use type is commercial, not residential. No window symbols are clearly visible; the engine reports four windows. |

The cleanest visible-dimension residential cases are plans 01, 06, 07, and 09. Plans 06, 07, and 09 have directly visible overall dimensions; plan 01 relies on internal room dimensions and has ambiguous nominal outer-size metadata.

## Engineering Recovery Completed

- Removed fabricated OCR text, VLM room proposals, blank-image substitution, synthetic room grids, random segmentation polygons, and canvas fallback geometry.
- Added real PaddleOCR loading and multi-pass OCR, including full-image and upscaled edge crops.
- Added metric/imperial single-dimension and dimension-pair parsing, including labelled pairs and adjacent unit forms.
- Added honest scale provenance and explicit precedence: external drawing dimensions, local-room drawing dimensions, client-confirmed dimensions, then caller prior.
- Added component-aware structural-wall cropping using mode-adaptive thresholding, connected components, distance-transform wall cores, and filtered crop bounds.
- Added local-room calibration against enclosed negative-space components, with both dimension orientations and aspect-error rejection.
- Wired segmentation door polygons and detected door/cased-opening spans into room-boundary sealing.
- Shifted wall centerlines outward by half the 0.15 m wall thickness so wall geometry aligns with structural boundaries rather than clear inner-face contours.
- Fixed orchestrator state ordering so a successful service remains `LOADED` and is not reloaded on every execution.
- Made the evaluator continue after individual plan failures and record current-run hashes, geometry signatures, true polygon corner counts, and synthetic-fallback provenance.
- Added regression coverage for parser ambiguity, low-confidence OCR rejection, local/external scale precedence, door-span sealing, authentic plan-10 integration, and orchestrator reuse.

## Remaining Blockers and Recommended Next Work

1. **Repair plans 02 and 03 without fallback fabrication.** Improve structural-boundary recovery for furnished perspective-like renders. Until authentic rooms can be extracted, the correct behavior is an explicit failure, not a synthetic scene.
2. **Correct benchmark ground truth before the next acceptance run.** Resolve the contradictions for plans 01–08, define whether plans 04/05 are evaluated per floor or as multi-storey models, and use visible or client-confirmed dimensions. Do not tune the engine to unsupported metadata.
3. **Add explicit multi-storey handling.** Plans 04 and 05 currently combine two drawings into one footprint and one room set.
4. **Improve opening/window semantics.** Window counts on plans 07, 09, and 10 are not supported by clearly visible window symbols and should not be treated as validated.
5. **Re-run the unchanged strict benchmark and independent GLB audit.** Acceptance requires ten successful pipelines, ten unique valid current GLBs, ten room-count matches, ten dimension-gate passes, ten drawing-calibrated plans, and zero synthetic fallback/collapse.
6. **Rotate the historically tracked backend credentials.** `propertyai/backend/.env` must continue to be treated as leaked until rotation is confirmed. No secret values are reproduced in this report.

## Repository and Handoff State

- Nested repository: `D:\Mac\project\WorldSmith\propertyai`
- Nested branch: `updated`
- Nested HEAD remains `53fde9a95ef1ce343b4e56a8367f8298bd551801`.
- Root repository HEAD remains `a557c05b11626cca5741edd22f30f595ce2d63d5`.
- Existing checkpoint tag: `checkpoint/pre-level-3.9-benchmark-audit`.
- Source changes, tests, generated CBR/GLB/validation artifacts, benchmark JSON, and this report are present in the working tree.
- Unrelated root working-tree changes were preserved.
- **No commit, tag creation, push, cleanup, or destructive Git operation was performed.**

Final handoff statement: **The repeated synthetic-scene collapse has been removed from every current output, but Level 3.9 ten-plan acceptance remains open and failed.**
