# Migration notes: internal format -> contracts v1

The engine keeps its internal dicts unchanged (Phase 2 preserved behaviour);
`engine/contracts.py` converts them. These are the differences a reader of old
files (`house_model.json`, `furniture.json`, the parser result) must know.

## plan.json (from the ImprovedFloorPlanParser result + room metadata)

| Internal | plan.json | Note |
|---|---|---|
| `footprint_m.height` | `footprint_m.length` | Renamed: "height" was the drawing's vertical extent, which is a horizontal length in the building. |
| `rooms[].polygon_m`, `center_m` | `rooms[].polygon`, `center` | Unit suffix dropped; `units: "m"` applies to the whole file. |
| `rooms[].*_px`, `component_label`, `fill_ratio`, `connected` | removed | Pixel-space and segmentation internals stay in the engine. |
| room type/name in a separate `room_metadata` dict keyed by int | `rooms[].type`, `name`, `type_source` | Merged into the room. |
| `wall_segments[]` (`start_m`, `end_m`) | `walls[]` (`start`, `end`) | Renamed; pixel fields removed; non-axis walls get `orientation: "diagonal"`. |
| `doorways[]` and `windows[]` (two lists, integer ids that collide) | one `openings[]` list, ids `door-N` / `window-N` | Merged; `kind` is `door`, `opening` (no leaf) or `window`. |
| `doorways[].rooms` may contain `null` for the outside | `null` removed | `exterior: true` says the same thing. |
| windows' `room` (single int) | `rooms` (array) | Same shape as doors. |
| `scale_pixels_per_meter`, `scale_source`, `scale_verified` | `scale.{pixels_per_meter, source, verified}` | Grouped. |
| (implicit single storey) | `levels[]` | Explicit; storey height 2.8 m as the engine assumes. |
| `segmentation`, `preprocessing`, `scale_calibration`, `deskew_deg` | removed | Diagnostics; still in the engine's debug output. |

## scene_spec.json (from plan.json + furniture.json + house_model.json)

| Internal | scene_spec.json | Note |
|---|---|---|
| `house_model.coordinate_system` text ("x/z horizontal, y vertical") | `axes: "x-right,y-up,z-plan-down"` | Fixed string; horizontal points are `[x, z]`, same numbers as plan `[x, y]`. |
| walls split at openings, no link between them | `openings[].wall_id` and `walls[].openings[]` | Each opening is linked to the collinear wall it is cut into. |
| floors/ceilings built implicitly per room | `slabs[]` (`kind: floor|ceiling`) | Explicit, 0.2 m thick. |
| furniture `items[].asset_id` / `model_id` | `placements[].catalogue_item_id` | One id; matches `catalogue_item.id`. |
| `items[].rotation_deg` (and duplicate `rotation` in radians) | `rotation_y_deg` | Degrees only. |
| `items[].materials` (list of semantic slot names) | `placements[].materials` (slot -> material id) | Resolved through `blender/materials/manifest.json` `semantic_slots`. |
| `furniture.materials` (per-style colour factors) | `materials{}` keyed by material-library id | Library PBR values; the procedural colours are no longer the source of truth for renderers. |
| `items[].bbox`, `footprint`, `collision_bounds`, `wall`, `placement` | removed | Derivable from `position` + `size_m`; collision stays in `collision.json`. |
| (none) | `render.{lighting_preset, material_pack, quality_tier, style}` | New: chosen in the admin app. |
| (none) | `rooms[].practical_lights[]` | New: one ceiling light per ~16 m2, used by both renderers. |
| `house_model.spawn.position` | `spawn.position` + `eye_height_m` (1.65) | Eye height made explicit. |

## catalogue_item (from `furniture_assets.ASSETS` and `export_catalogue.py`)

| `public/catalogue.json` asset | catalogue_item | Note |
|---|---|---|
| `assetId` | `id` | snake_case keys throughout. |
| `sizeM: [w, h, d]` | `dimensions_m: {width, height, depth}` | Named axes. |
| (implicit: built at the origin, base on the floor) | `pivot: "bottom_center"`, `forward_axis: "+z"` | Explicit. |
| `priceMinor`, `priceStatus` | `price.{amount_minor, currency, status}` | Status `unconfigured` until the rate card is approved (unchanged rule). |
| (none) | `lods[]`, `glb_variants[]`, `thumbnail` | Paths follow `catalogue/{item_id}/{lod}/model.glb`; sha256 is filled when an authored GLB replaces the procedural one. |
