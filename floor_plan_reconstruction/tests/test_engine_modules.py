"""Phase 2: each engine stage against one real floor plan.

Fixture: tests/fixtures/real-world/user-floor-plan-door-gaps.png, a plan the
project owner uploaded (see PROVENANCE.md there), at the operations-confirmed
envelope of 9.10 m x 14.75 m. Expected counts are in
tests/fixtures/engine/real_plan_expected.json; they record today's behaviour,
which this phase must preserve, not improve.

The end-to-end equivalence test uses the benchmark villa plan, because the
real plan does not pass the engine's own navigation validation today (furniture
blocks routes); both the old and the new pipeline must refuse it the same way.
"""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

pytest.importorskip("cv2")
pytest.importorskip("trimesh")
pytest.importorskip("jsonschema")

from engine import catalogue_resolver, contracts, geometry_builder, plan_parser, validator  # noqa: E402
from engine.errors import JobError  # noqa: E402
from engine.pipeline import run_pipeline  # noqa: E402
from engine.types import CatalogueRequest, GeometryRequest, PlanParseInput  # noqa: E402

REAL_PLAN = ROOT / "tests" / "fixtures" / "real-world" / "user-floor-plan-door-gaps.png"
VILLA_PLAN = ROOT / "benchmark" / "plans" / "plan_01_creston_villa_12x9.png"
EXPECTED = json.loads((ROOT / "tests" / "fixtures" / "engine" / "real_plan_expected.json").read_text())


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def parsed(tmp_path_factory):
    work = tmp_path_factory.mktemp("parse")
    return _run(plan_parser.parse_plan(PlanParseInput(
        "fixture-real", f"t-{uuid.uuid4().hex[:8]}", [REAL_PLAN], work,
        EXPECTED["known_width_m"], EXPECTED["known_length_m"],
    )))


def test_plan_parser_reads_the_real_plan(parsed):
    fp = parsed.floor_plan
    assert fp["status"] == "completed"
    assert fp["scale_source"] == "provided_dimensions"
    for key, count in EXPECTED["counts"].items():
        assert len(fp.get(key) or []) == count, key
    assert sorted({m["room_type"] for m in parsed.room_metadata.values()}) == EXPECTED["room_types"]


def test_plan_parser_refuses_unverified_scale(tmp_path):
    from reconciled_pipeline import ScaleConfirmationError

    with pytest.raises(ScaleConfirmationError):
        _run(plan_parser.parse_plan(PlanParseInput("fixture-real", "t-noscale", [REAL_PLAN], tmp_path)))


def test_plan_json_contract_is_valid(parsed):
    doc = contracts.plan_json_from_internal(
        project_id="fixture-real", run_id="t", floor_plan=parsed.floor_plan,
        room_metadata=parsed.room_metadata, source_path=REAL_PLAN,
    )
    assert contracts.validate_contract("plan", doc) == []
    assert doc["footprint_m"] == {"width": 9.1, "length": 14.75}
    assert doc["source"]["sha256"] == EXPECTED["source_sha256"]
    assert len([o for o in doc["openings"] if o["kind"] == "window"]) == EXPECTED["counts"]["windows"]


def test_catalogue_resolver_places_known_items(parsed):
    from furniture_assets import ASSETS

    res = _run(catalogue_resolver.resolve(CatalogueRequest(parsed.floor_plan, parsed.room_metadata, "modern", 0)))
    assert len(res.furnishing["items"]) == EXPECTED["furniture_items"]
    assert res.catalogue_item_ids and all(item in ASSETS for item in res.catalogue_item_ids)


def test_catalogue_items_match_their_schema():
    items = catalogue_resolver.catalogue_items()
    assert len(items) >= 30
    for item in items:
        assert contracts.validate_contract("catalogue_item", item) == [], item["id"]


def test_geometry_builder_writes_a_glb(parsed):
    res_cat = _run(catalogue_resolver.resolve(CatalogueRequest(parsed.floor_plan, parsed.room_metadata, "modern", 0)))
    run_id = f"t-geo-{uuid.uuid4().hex[:8]}"
    res = _run(geometry_builder.build(GeometryRequest(
        run_id, parsed.floor_plan, parsed.room_metadata, res_cat.furnishing, "modern",
        known_width_m=EXPECTED["known_width_m"], known_length_m=EXPECTED["known_length_m"],
    )))
    assert (res.output_dir / "scene.glb").is_file()
    assert res.geometry["vertices_count"] == EXPECTED["vertices"]
    assert res.geometry["faces_count"] == EXPECTED["faces"]

    # validator: today's engine refuses this layout for navigation reasons...
    verdict = _run(validator.validate_scene(run_id, res.geometry, parsed.floor_plan, res_cat.furnishing))
    assert verdict["geometry_valid"] is EXPECTED["geometry_valid_unrepaired"]
    # ...but the built shell matches the drawing within tolerance.
    conformance = validator.plan_conformance(parsed.floor_plan, validator.load_house_model(res.output_dir))
    assert conformance["errors"] == []
    assert all(conformance["checks"].values())


def test_plan_conformance_catches_a_missing_room(parsed):
    house = {"rooms": [r for r in parsed.floor_plan["rooms"] if r["id"] != 0], "walls": [], "doorways": []}
    house["rooms"] = [{"id": r["id"], "area_m2": r["area_m2"], "polygon_m": r["polygon_m"]} for r in house["rooms"]]
    result = validator.plan_conformance(parsed.floor_plan, house)
    assert any("room" in e.lower() for e in result["errors"])


def test_real_plan_is_refused_the_same_way_as_before(tmp_path):
    """Behaviour preserved: the old pipeline and the split one both refuse
    the real plan with a geometry-validation error."""
    from reconciled_pipeline import run_reconciled_reconstruction

    kwargs = dict(project_id="fixture-real", document_paths=[REAL_PLAN], work_dir=tmp_path,
                  known_width=EXPECTED["known_width_m"], known_length=EXPECTED["known_length_m"])
    with pytest.raises(RuntimeError, match="failed geometry validation"):
        _run(run_reconciled_reconstruction(run_id=f"t-old-{uuid.uuid4().hex[:6]}", **kwargs))
    with pytest.raises(JobError) as info:
        _run(run_pipeline(run_id=f"t-new-{uuid.uuid4().hex[:6]}", **kwargs))
    assert info.value.code == "GEOMETRY_INVALID"


def test_split_pipeline_matches_the_old_pipeline(tmp_path):
    from reconciled_pipeline import run_reconciled_reconstruction

    kwargs = dict(project_id="fixture-villa", document_paths=[VILLA_PLAN], work_dir=tmp_path,
                  known_width=12.0, known_length=9.0)
    old = _run(run_reconciled_reconstruction(run_id=f"t-old-{uuid.uuid4().hex[:6]}", **kwargs))
    new = _run(run_pipeline(run_id=f"t-new-{uuid.uuid4().hex[:6]}", **kwargs))
    assert new.validation_report["metrics"] == old.validation_report["metrics"]
    assert new.validation_report["geometry_valid"] is old.validation_report["geometry_valid"] is True
    assert new.validation_report["checks"] == old.validation_report["checks"]
    assert set(old.assets) <= set(new.assets)
    assert {"plan.json", "scene_spec.json"} <= set(new.assets)

    import trimesh

    old_mesh = trimesh.load(old.assets["scene.glb"], force="scene")
    new_mesh = trimesh.load(new.assets["scene.glb"], force="scene")
    assert len(old_mesh.geometry) == len(new_mesh.geometry)
    assert abs(old_mesh.bounds - new_mesh.bounds).max() < 1e-6

    spec = json.loads(new.assets["scene_spec.json"].read_text())
    assert contracts.validate_contract("scene_spec", spec) == []
    assert all(o["wall_id"] for o in spec["openings"]), "every opening is cut into a wall"
    assert set(spec["catalogue_refs"]) == {p["catalogue_item_id"] for p in spec["placements"]}
    assert new.validation_report["plan_conformance"]["errors"] == []
