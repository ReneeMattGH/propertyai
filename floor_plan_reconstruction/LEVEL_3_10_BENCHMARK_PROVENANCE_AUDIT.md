# CRESTON LABS — LEVEL 3.10 BENCHMARK PROVENANCE AUDIT

**Phase:** 1 of 7 — Benchmark forensic audit  
**Date:** 2026-11-29  
**Status:** COMPLETED  
**Acceptance effect:** The legacy benchmark is not accepted as ten independent real-world drawings.

---

## 1. Verdict

The ten files are **not ten independent real architectural drawings**.

Measured findings:

- **10 files** represent **8 distinct source layouts**.
- **2 files are synthetic development fixtures:** plans 01 and 06.
- **2 duplicate-source pairs exist:** plans 02/03 and plans 04/05.
- **2 files are two-floor composites:** plans 04 and 05.
- **1 drawing uses imperial units:** plan 08.
- **4 files have no supported physical dimensions:** plans 02, 03, 04, and 05.
- **0 external original sources are verified.** No source URL, property record, or original upload is available for any non-synthetic drawing.
- **10/10 resolution claims are correct.** The file dimensions agree with the legacy manifest.
- Legacy wall, door, and window counts remain **unverified**, not accepted ground truth.
- The legacy manifest contains false provenance claims, unsupported dimensions, incorrect room inventories, and floor-count contradictions.

These findings invalidate historical aggregate accuracy claims that treated all ten files as independent, dimensioned real plans. They do not invalidate every drawing as a test input: individual files can still support geometry, topology, crop-variation, synthetic-regression, or unit-conversion tests when their scope is explicitly classified.

---

## 2. Source of truth

The authoritative Level 3.10 Phase 1 audit is:

- [level_3_10/benchmark/provenance_audit.json](file:///D:/Mac/project/WorldSmith/propertyai/floor_plan_reconstruction/level_3_10/benchmark/provenance_audit.json)
- Rebuild command: [level_3_10/benchmark/audit_benchmark_provenance.py](file:///D:/Mac/project/WorldSmith/propertyai/floor_plan_reconstruction/level_3_10/benchmark/audit_benchmark_provenance.py)

The legacy manifest remains unchanged:

- [benchmark/ground_truth.json](file:///D:/Mac/project/WorldSmith/propertyai/floor_plan_reconstruction/benchmark/ground_truth.json)
- SHA-256: `aa391b50756f3e12708e9439d5906b3d7df72c1fb95146aa8f04a0d2be3bb5f7`

Each plan record in the new audit contains:

1. `legacy_claims`, copied verbatim from the legacy manifest.
2. `file_evidence`, recomputed from the actual image.
3. `observed_evidence`, recorded from visual review and source checks.
4. Explicit discrepancies with `contradicted`, `unsupported`, `incomplete`, `qualified`, `omitted`, or `coincidental_match_with_wrong_convention` status.
5. Separate confidence assessments for geometry, dimensions, rooms, openings, and provenance.

No legacy value was silently replaced. Physical dimensions from this audit are evaluation metadata only and must not be injected into runtime reconstruction.

---

## 3. Method and limits

### Evidence collected

- Visual inspection of all ten original drawings.
- Actual image resolution and SHA-256 measurement.
- PNG, EXIF, XMP, DPI, and embedded user-comment inspection.
- Structural-wall bounding-box measurement using the reconstruction engine's shared structural-crop routine.
- Exact pixel comparison for plan 01 against its local generated reference.
- Regeneration and dark-wall-mask comparison for plan 06.
- SIFT ratio matching followed by RANSAC homography for duplicate-source detection.
- Manual per-floor crops for the two-floor composites.
- Literal transcription of visible room labels and dimension strings.
- Exact imperial-to-metre conversion where required.

### Limits

- Structural bounding boxes are algorithm measurements, not independently annotated architectural polygons.
- Door and window ground truth was not independently counted in Phase 1. Legacy counts therefore remain unverified.
- The original external drawings, listing pages, property records, and upload records were unavailable.
- Visual room review establishes labels and plausible space counts; independent polygon boundaries remain a later verification deliverable.
- SIFT/homography establishes duplicate layout evidence. It does not establish which file is the original or who created it.

---

## 4. Dataset-level findings

| Finding | Plans | Consequence |
|---|---|---|
| Exact synthetic identity | 01 | Exclude from unseen real-world generalization scoring. |
| Synthetic structural identity | 06 | Retain only as a labelled synthetic regression fixture. |
| Same source layout | 02, 03 | Do not count as independent observations. |
| Same two-floor source layout | 04, 05 | Do not count as independent observations; split by floor. |
| Two floors in one image | 04, 05 | Never combine widths, lengths, rooms, or openings across floors. |
| No supported physical scale | 02, 03, 04, 05 | Exclude from dimensional accuracy scoring unless independent scale evidence is obtained. |
| Imperial dimensions | 08 | Preserve original values and use exact conversion to metres. |
| Ambiguous unlabeled space | 07 | Annotate the boundary and counting policy before acceptance scoring. |
| L-shaped footprint | 09 | Score polygon geometry; do not treat bounding-box area as floor area. |
| External provenance absent | 02–05, 07–10 | Provenance confidence remains low. |

### Duplicate-source measurements

Method: SIFT ratio test at `0.75`, followed by RANSAC homography with a `5 px` threshold.

| Pair | Keypoints | Ratio matches | Homography inliers | Result |
|---|---:|---:|---:|---|
| 02 / 03 | 509 / 714 | 296 | 259 | Same source layout |
| 04 / 05 | 3,828 / 1,867 | 1,430 | 913 | Same source layout |

### Synthetic identity measurements

| Plan | Test | Measured result |
|---|---|---|
| 01 | Exact comparison with `.audit/crestion-test-plan-12x9.png` | Same shape; maximum channel difference `0`; identical pixels |
| 06 | Regenerated `create_test_floor_plan.py` output | Same shape; dark pixels `38,781 / 38,781`; dark-wall-mask IoU `1.0`; changed pixels `0.5305%` |

---

## 5. Per-plan forensic audit

Structural boxes below use `(x, y, width, height)` in source-image pixels. Physical dimensions are recorded only where supported by visible annotations or proven generator geometry.

### Plan 01 — `plan_01_creston_villa_12x9.png`

- **Original source:** Verified local synthetic fixture. Byte-for-byte identical to [.audit/crestion-test-plan-12x9.png](file:///D:/Mac/project/WorldSmith/.audit/crestion-test-plan-12x9.png), produced by [.audit/make_plan.py](file:///D:/Mac/project/WorldSmith/.audit/make_plan.py). Legacy `real_drafted_plan` is false.
- **Resolution:** `1420 × 1120`; legacy claim confirmed.
- **Units:** Metric.
- **Floors:** 1.
- **Footprint:** Rectangular, nominal `12.0 × 9.0 m`; structural box `(98, 98, 1225, 925)`.
- **Rooms:** 6 — Living Room, Kitchen, Dining, Master Bedroom, Bedroom 2, Bathroom.
- **Known dimensions:** Living Room `6.2 × 4.6 m`; Kitchen `5.8 × 3.0 m`; Dining `5.8 × 3.2 m`; Master Bedroom `6.2 × 4.4 m`; Bedroom 2 `3.3 × 2.8 m`; Bathroom `2.5 × 2.8 m`; overall `12.0 × 9.0 m`.
- **Ambiguities:** The `MAIN ENTRANCE` caption overlaps part of the overall-dimension header. Generator source independently confirms the nominal overall size.
- **Ground-truth confidence:** Geometry high; dimensions high; rooms high; openings low; provenance high as synthetic.
- **Benchmark role:** Synthetic metric regression fixture, not unseen real-world evidence.

### Plan 02 — `plan_02_real_user_door_gaps.png`

- **Original source:** External source unknown. EXIF/XMP identifies a screenshot, but no production upload, URL, or property record is available. Same source layout as plan 03.
- **Resolution:** `390 × 796`; legacy claim confirmed.
- **Units:** Not stated.
- **Floors:** 1.
- **Footprint:** Single-floor layout; structural box `(7, 62, 368, 650)`. No supported physical footprint.
- **Rooms:** 5 habitable rooms plus Entrance — Bedroom 2, Bathroom, Kitchen, Living Room, Bedroom 1, Entrance.
- **Known dimensions:** None visible.
- **Ambiguities:** No scale statement. Entrance must not be silently counted as a habitable room.
- **Contradictions:** Legacy `6.5 × 13.3 m` is unsupported; legacy four-room count is undocumented; legacy names omit Bedroom 1 and Entrance; independence claim is false.
- **Ground-truth confidence:** Geometry medium; dimensions none; rooms medium; openings low; provenance low.
- **Benchmark role:** Unscaled topology/crop test only until independent scale evidence is obtained.

### Plan 03 — `plan_03_residential_suite.png`

- **Original source:** External source unknown. No production-suite record is available. Same source layout as plan 02.
- **Resolution:** `422 × 745`; legacy claim confirmed.
- **Units:** Not stated.
- **Floors:** 1.
- **Footprint:** Single-floor layout; structural box `(4, 7, 414, 732)`. No supported physical footprint.
- **Rooms:** 5 habitable rooms plus Entrance — Bedroom 2, Bathroom, Kitchen, Living Room, Bedroom 1, Entrance.
- **Known dimensions:** None visible.
- **Ambiguities:** No scale statement. Entrance must not be silently counted as a habitable room.
- **Contradictions:** Legacy `7.11 × 11.53 m` is unsupported. The legacy count of six coincides only when Entrance is included, but the legacy names describe different spaces. Independence claim is false.
- **Ground-truth confidence:** Geometry medium; dimensions none; rooms medium; openings low; provenance low.
- **Benchmark role:** Duplicate-source topology/crop test, not an independent plan.

### Plan 04 — `plan_04_real_estate_screen.png`

- **Original source:** External listing source unknown. EXIF/XMP identifies a screenshot, but no listing URL is recorded. Same two-floor source layout as plan 05.
- **Resolution:** `1650 × 1278`; legacy claim confirmed.
- **Units:** Not stated.
- **Floors:** 2.
- **Footprint:** Whole-image structural box `(166, 128, 1323, 1051)` spans both floors and is not one building footprint. Ground/left structural box `(166, 128, 618, 1047)`; first/right `(869, 128, 620, 1051)`. No supported physical dimensions.
- **Rooms:** 12 labelled spaces across two floors:
  - Ground/left: Kitchen/Dining, Store, WC, Store, Lounge.
  - First/right: Bedroom 2, Bedroom 3, Bathroom, Hall, Store, Bedroom 1, W.
- **Known dimensions:** None visible.
- **Ambiguities:** `Store` appears twice on the ground floor and must remain two distinct spaces. `W` is unexplained. Floor dimensions must never be combined.
- **Contradictions:** Legacy single-floor `14.5 × 11.2 m`, five-room count, and room names are unsupported. Independence claim is false.
- **Ground-truth confidence:** Geometry medium; dimensions none; rooms medium; openings low; provenance low.
- **Benchmark role:** Two unscaled per-floor topology tests after splitting; excluded from dimensional scoring.

### Plan 05 — `plan_05_house_layout.png`

- **Original source:** External source unknown. EXIF/XMP identifies a screenshot, but no source document is recorded. Same two-floor source layout as plan 04.
- **Resolution:** `1200 × 934`; legacy claim confirmed.
- **Units:** Not stated.
- **Floors:** 2.
- **Footprint:** Whole-image structural box `(109, 91, 980, 780)` spans both floors. Ground/left structural box `(109, 92, 458, 776)`; first/right `(629, 91, 460, 780)`. No supported physical dimensions.
- **Rooms:** The same 12 labelled spaces as plan 04, across two floors.
- **Known dimensions:** None visible.
- **Ambiguities:** Repeated Store labels, unexplained `W`, and mandatory per-floor separation.
- **Contradictions:** Legacy single-floor `13.8 × 10.7 m`, five-room count, and room names are unsupported. Independence claim is false.
- **Ground-truth confidence:** Geometry medium; dimensions none; rooms medium; openings low; provenance low.
- **Benchmark role:** Duplicate-source per-floor topology/crop test; excluded from dimensional scoring.

### Plan 06 — `plan_06_four_room_standard.png`

- **Original source:** Verified local synthetic fixture matching [create_test_floor_plan.py](file:///D:/Mac/project/WorldSmith/propertyai/floor_plan_reconstruction/create_test_floor_plan.py).
- **Resolution:** `1000 × 800`; legacy claim confirmed.
- **Units:** Metric.
- **Floors:** 1.
- **Footprint:** Rectangular `12 × 9 m`; structural box `(59, 59, 883, 663)`.
- **Rooms:** 4 — Kitchen, Bedroom, Living Room, Bath.
- **Known dimensions:** Overall `12 m` and `9 m`.
- **Ambiguities:** Minor raster changes distinguish the file from the current generator output, but the dark-wall mask is identical.
- **Contradictions:** Legacy `10 × 8 m` is false. Legacy provenance does not disclose that this is synthetic.
- **Ground-truth confidence:** Geometry high; dimensions high; rooms high; openings low; provenance high as synthetic.
- **Benchmark role:** Synthetic metric regression fixture, not unseen real-world evidence.

### Plan 07 — `plan_07_compact_suite.png`

- **Original source:** External source unknown; no useful provenance metadata or source record.
- **Resolution:** `800 × 600`; legacy claim confirmed.
- **Units:** Metric.
- **Floors:** 1.
- **Footprint:** Rectangular overall boundary `10 × 8 m`; structural box `(47, 47, 707, 507)`.
- **Rooms:** 4 named rooms plus one plausible unlabeled space — Living Room, Kitchen, Bedroom, Bath, Unlabeled lower-left space.
- **Known dimensions:** Overall `10 m` and `8 m`.
- **Ambiguities:** The lower-left enclosed area has no visible label or confirmed function. No unambiguous window symbols were identified.
- **Contradictions:** Legacy `8 × 6 m`, three-room count, and room names contradict the drawing. Legacy three-window count is unsupported.
- **Ground-truth confidence:** Geometry medium; dimensions high; rooms medium; openings low; provenance low.
- **Benchmark role:** Dimensional candidate only after the unlabeled space is independently annotated.

### Plan 08 — `plan_08_modern_villa_luxury.png`

- **Original source:** External source unknown; no useful provenance metadata or source record.
- **Resolution:** `1536 × 1024`; legacy claim confirmed.
- **Units:** Imperial.
- **Floors:** 1.
- **Footprint:** Rectangular outer extents `50'-0" × 40'-0"` = `15.24 × 12.192 m`; structural box `(268, 68, 1007, 723)`. Printed built-up area `1420 SQ.FT.` = `131.9223168 m²`.
- **Rooms:** 11 labelled spaces — Utility, Kitchen, Bedroom 3, Bedroom 2, Toilet 2, Toilet 1, Dining, Living Room, Foyer, Porch, Bedroom 1.
- **Known dimensions:**
  - Utility `6'-0" × 8'-0"`.
  - Kitchen `12'-0" × 8'-0"`.
  - Bedroom 3 `10'-0" × 11'-0"`.
  - Bedroom 2 `12'-0" × 11'-0"`.
  - Toilet 2 and Toilet 1 `8'-0" × 5'-0"`.
  - Dining `14'-0" × 10'-0"`.
  - Living Room `14'-0" × 12'-0"`.
  - Foyer `6'-0" × 10'-0"`.
  - Porch `10'-0" × 6'-0"`.
  - Bedroom 1 printed as `14'-0" × 11'-0"`.
- **Ambiguities:** Preserve Bedroom 1's unusual printed value; do not silently correct it. The `50 ft × 40 ft` outer rectangle is `2000 sq ft`, while `1420 sq ft` is a different built-up-area scope. Porch requires an explicit enclosed-room counting policy.
- **Contradictions:** Legacy `18 × 12 m`, six-room count, and room names are unsupported. Legacy metadata omits the original imperial units.
- **Ground-truth confidence:** Geometry medium; dimensions medium; rooms medium; openings low; provenance low.
- **Benchmark role:** Imperial normalization candidate with the printed anomaly and Porch policy preserved.

### Plan 09 — `plan_09_l_shaped_duplex.png`

- **Original source:** External source unknown; no useful provenance metadata or source record.
- **Resolution:** `1100 × 900`; legacy claim confirmed.
- **Units:** Metric.
- **Floors:** 1, not a duplex.
- **Footprint:** L-shaped; bounding extents `11.0 × 9.0 m`; structural box `(74, 74, 953, 753)`. Rectangular area must not be substituted for L-shaped area.
- **Rooms:** 5 — Living Room, Kitchen, Master Bedroom, Bedroom 2, Bathroom.
- **Known dimensions:** Overall bounding extents `11.0 m × 9.0 m`.
- **Ambiguities:** Polygon area requires boundary annotation. No unambiguous window symbols were identified.
- **Contradictions:** Legacy duplex provenance is false. Legacy four-window count is unsupported.
- **Ground-truth confidence:** Geometry high; dimensions high for extents; rooms high; openings low; provenance low.
- **Benchmark role:** Strong L-shaped dimensional/topological candidate, subject to independent polygon annotation.

### Plan 10 — `plan_10_commercial_office.png`

- **Original source:** External source unknown; no useful provenance metadata or source record.
- **Resolution:** `1250 × 850`; legacy claim confirmed.
- **Units:** Metric.
- **Floors:** 1.
- **Footprint:** Rectangular `15.0 × 10.2 m`; structural box `(74, 74, 1103, 703)`.
- **Rooms:** 7 — Executive Office, Conference Room, Office A, Corridor, Office B, Office C, Breakroom.
- **Known dimensions:** Overall `15.0 m × 10.2 m`.
- **Ambiguities:** No unambiguous window symbols were identified.
- **Contradictions:** Legacy six-window count is unsupported. Dimensions, floor count, and room names are supported.
- **Ground-truth confidence:** Geometry high; dimensions high; rooms high; openings low; provenance low.
- **Benchmark role:** Strong commercial dimensional/topological candidate, subject to independent polygon annotation.

---

## 6. Confidence summary

| Plan | Geometry | Dimensions | Rooms | Openings | Provenance |
|---|---|---|---|---|---|
| 01 | High | High | High | Low | High — synthetic |
| 02 | Medium | None | Medium | Low | Low |
| 03 | Medium | None | Medium | Low | Low |
| 04 | Medium | None | Medium | Low | Low |
| 05 | Medium | None | Medium | Low | Low |
| 06 | High | High | High | Low | High — synthetic |
| 07 | Medium | High | Medium | Low | Low |
| 08 | Medium | Medium | Medium | Low | Low |
| 09 | High | High for extents | High | Low | Low |
| 10 | High | High | High | Low | Low |

No plan currently has independently verified opening ground truth.

---

## 7. Phase 1 acceptance decision

**Phase 1 is complete.** A machine-readable source of truth now preserves legacy claims and observed evidence without silently correcting either.

**The legacy ten-plan benchmark is rejected as an independent real-world accuracy benchmark.** Phase 2 must normalize scope and units, split multi-floor drawings, preserve original imperial values, and explicitly exclude unsupported drawings from dimensional scoring.

No reconstruction runtime code was changed in Phase 1. No model training was started. Level 4 was not started. No commit or push was performed.
