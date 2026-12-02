# Creston contracts (v1)

Versioned JSON Schemas (Draft 2020-12) shared by the engine, the Python
sidecar, the Electron admin app, the Blender builder and the UE5 automation.

| Contract | Schema | Produced by | Consumed by |
|---|---|---|---|
| `plan.json` | `v1/plan.schema.json` | `engine.plan_parser` via `engine.contracts.plan_json_from_internal` | scene composer, validator, archive |
| `scene_spec.json` | `v1/scene_spec.schema.json` | `engine.scene_composer` | `blender/build_scene.py`, `ue5/CrestonImport.py`, admin app |
| `catalogue_item` | `v1/catalogue_item.schema.json` | `engine.catalogue_resolver.catalogue_items()` | admin app asset cache, Blender, UE5 |
| `job` / `scene_version` | SQL in `WorldSmith/supabase/migrations/20261202_01_*.sql` | database RPCs | admin app, website |

## Where validation runs

Every boundary validates, and a failure is a `CONTRACT_INVALID` job error:

1. Engine exporter, before writing `plan.json` / `scene_spec.json` (`engine/exporter.py`).
2. Sidecar, on every `scene_spec` it is handed and every one it returns (`sidecar.py`).
3. Electron main process, before launching Blender or UE5 (`desktop/src/main/contracts.ts`, ajv).
4. Blender build script, on load (`blender/build_scene.py`, jsonschema when available, structural check otherwise).
5. UE5 import script, on load (`ue5/Content/Python/creston_import.py`, structural check).

## Versioning

`schema_version` is semver. Additive, optional fields bump the minor version
and every consumer must ignore unknown minor versions within the same major.
Anything that removes, renames or retypes a field is a new major version in a
new directory (`v2/`) and consumers refuse majors they do not know.

See `MIGRATION_NOTES.md` for every field that differs from the engine's
internal format.
