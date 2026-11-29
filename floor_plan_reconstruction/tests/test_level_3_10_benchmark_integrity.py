import hashlib
import json
import runpy
from pathlib import Path

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union


RECONSTRUCTION_DIR = Path(__file__).resolve().parents[1]
WORKSPACE_DIR = RECONSTRUCTION_DIR.parents[1]
BENCHMARK_DIR = RECONSTRUCTION_DIR / "level_3_10" / "benchmark"
INDEPENDENT_GEOMETRY_FILE = BENCHMARK_DIR / "independent_geometry_ground_truth.json"
REGRESSION_RUNNER = RECONSTRUCTION_DIR / "level_3_10" / "diagnostics" / "regression" / "run_regression.py"
LEGACY_FILE = RECONSTRUCTION_DIR / "benchmark" / "ground_truth.json"
AUDIT_FILE = BENCHMARK_DIR / "provenance_audit.json"
SOURCE_OF_TRUTH_FILE = BENCHMARK_DIR / "benchmark_source_of_truth.json"
LEGACY_SHA256 = "aa391b50756f3e12708e9439d5906b3d7df72c1fb95146aa8f04a0d2be3bb5f7"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_legacy_manifest_is_unchanged():
    assert file_sha256(LEGACY_FILE) == LEGACY_SHA256


def test_audit_preserves_every_legacy_claim_verbatim():
    legacy = load_json(LEGACY_FILE)
    audit = load_json(AUDIT_FILE)
    assert set(audit["plans"]) == set(legacy["plans"])
    for plan_id, claims in legacy["plans"].items():
        assert audit["plans"][plan_id]["legacy_claims"] == claims


def test_source_of_truth_references_the_current_audit():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    assert source["inputs"]["provenance_audit"]["sha256"] == file_sha256(AUDIT_FILE)
    assert source["inputs"]["legacy_manifest"]["sha256"] == LEGACY_SHA256


def test_normalized_case_counts_and_primary_roles():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    cases = source["evaluation_cases"]
    assert len(cases) == 12
    assert len({case["case_id"] for case in cases}) == 12
    assert sum(case["primary_case"] for case in cases) == 9
    assert source["summary"] == {
        "source_file_count": 10,
        "distinct_source_layout_count": 8,
        "evaluation_case_count": 12,
        "primary_case_count": 9,
        "duplicate_case_count": 3,
        "primary_footprint_dimensional_case_count": 6,
        "synthetic_dimensional_case_count": 2,
        "external_dimensional_case_count": 4,
        "unscaled_case_count": 6,
        "unseen_real_world_case_count": 0,
    }


def test_only_supported_primary_cases_enter_dimensional_scoring():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    eligible = {
        case["case_id"] for case in source["evaluation_cases"]
        if case["primary_case"] and case["eligibility"]["footprint_dimensional_accuracy"]["eligible"]
    }
    assert eligible == {
        "plan_01__ground",
        "plan_06__ground",
        "plan_07__ground",
        "plan_08__ground",
        "plan_09__ground",
        "plan_10__ground",
    }
    for case in source["evaluation_cases"]:
        if case["plan_id"] in {"plan_02", "plan_03", "plan_04", "plan_05"}:
            assert case["normalized_footprint"] is None
            assert case["original_dimension_annotations"] == []
            assert not case["eligibility"]["footprint_dimensional_accuracy"]["eligible"]
            assert case["exclusion_reasons"]


def test_multi_floor_files_are_split_without_combined_dimensions():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    cases = {case["case_id"]: case for case in source["evaluation_cases"]}
    for plan_id in ("plan_04", "plan_05"):
        floors = [case for case in cases.values() if case["plan_id"] == plan_id]
        assert len(floors) == 2
        assert {case["scope"]["evaluated_floor_id"] for case in floors} == {"ground_left", "first_right"}
        assert all(case["scope"]["file_floor_count"] == 2 for case in floors)
        assert all(case["normalized_footprint"] is None for case in floors)
        assert all(case["original_dimension_annotations"] == [] for case in floors)
        assert len({tuple(case["scope"]["crop_px"]) for case in floors}) == 2


def test_duplicate_cases_are_excluded_from_primary_aggregate():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    cases = {case["case_id"]: case for case in source["evaluation_cases"]}
    duplicates = {
        "plan_03__ground": "plan_02__ground",
        "plan_05__ground_left": "plan_04__ground_left",
        "plan_05__first_right": "plan_04__first_right",
    }
    for case_id, primary_id in duplicates.items():
        assert cases[case_id]["duplicate_of"] == primary_id
        assert not cases[case_id]["primary_case"]
        assert cases[primary_id]["primary_case"]
        assert cases[case_id]["source_layout_id"] == cases[primary_id]["source_layout_id"]


def test_imperial_values_are_preserved_and_converted_exactly():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    case = next(case for case in source["evaluation_cases"] if case["case_id"] == "plan_08__ground")
    raw = [item["raw"] for item in case["original_dimension_annotations"]]
    assert "50'-0\" x 40'-0\"" in raw
    assert "1420 SQ.FT." in raw
    assert "14'-0\" x 11'-0\"" in raw
    assert case["scope"]["units_original"] == "imperial"
    assert case["scope"]["units_internal"] == "metres"
    assert case["normalized_footprint"]["width_m"] == 15.24
    assert case["normalized_footprint"]["length_m"] == 12.192
    assert case["normalized_footprint"]["bounding_area_m2"] == 185.80608
    assert case["normalized_footprint"]["printed_built_up_area_m2"] == 131.9223168
    bedroom_1 = next(item for item in case["original_dimension_annotations"] if item["scope"] == "Bedroom 1")
    assert bedroom_1["normalized"] == {"width_m": 4.2672, "length_m": 3.3528, "area_m2": None}


def test_ambiguous_room_counts_are_not_fabricated():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    cases = {case["case_id"]: case for case in source["evaluation_cases"]}
    assert cases["plan_07__ground"]["ground_truth"]["observed_space_count"] == 5
    assert cases["plan_07__ground"]["ground_truth"]["accepted_room_count"] is None
    assert cases["plan_08__ground"]["ground_truth"]["observed_space_count"] == 11
    assert cases["plan_08__ground"]["ground_truth"]["accepted_room_count"] is None
    assert not cases["plan_07__ground"]["eligibility"]["room_count_accuracy"]["eligible"]
    assert not cases["plan_08__ground"]["eligibility"]["room_count_accuracy"]["eligible"]


def test_unverified_geometry_and_openings_remain_explicit():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    for case in source["evaluation_cases"]:
        assert case["ground_truth"]["room_polygons_px"] is None
        assert case["ground_truth"]["opening_locations_px"] is None
        assert case["ground_truth"]["opening_counts"] is None
        assert not case["eligibility"]["polygon_boundary_accuracy"]["eligible"]
        assert not case["eligibility"]["opening_location_accuracy"]["eligible"]
        assert not case["eligibility"]["unseen_real_world_generalization"]["eligible"]


def test_evaluation_dimensions_cannot_be_runtime_inputs():
    source = load_json(SOURCE_OF_TRUTH_FILE)
    for case in source["evaluation_cases"]:
        assert case["runtime_leakage_control"]["evaluation_dimensions_are_runtime_input"] is False
        assert case["runtime_leakage_control"]["required_client_confirmed_dimensions"] is None


def test_all_audited_image_hashes_still_match_the_files():
    audit = load_json(AUDIT_FILE)
    for record in audit["plans"].values():
        image_path = WORKSPACE_DIR / record["file_evidence"]["path"]
        assert file_sha256(image_path) == record["file_evidence"]["sha256"]


def test_independent_geometry_annotations_are_limited_to_supported_cases():
    independent = load_json(INDEPENDENT_GEOMETRY_FILE)
    assert set(independent["cases"]) == {"plan_01__ground", "plan_06__ground"}
    assert independent["runtime_leakage_control"]["evaluation_only"] is True
    assert independent["runtime_leakage_control"]["may_be_passed_to_reconstruction"] is False


def test_independent_geometry_source_and_generator_hashes_are_current():
    independent = load_json(INDEPENDENT_GEOMETRY_FILE)
    source = load_json(SOURCE_OF_TRUTH_FILE)
    cases = {case["case_id"]: case for case in source["evaluation_cases"]}
    for case_id, annotation in independent["cases"].items():
        source_path = WORKSPACE_DIR / cases[case_id]["file_evidence"]["path"]
        generator_path = WORKSPACE_DIR / annotation["generator_path"]
        assert file_sha256(source_path) == annotation["source_sha256"]
        assert file_sha256(generator_path) == annotation["generator_sha256"]


def test_independent_room_polygons_are_valid_and_disjoint():
    independent = load_json(INDEPENDENT_GEOMETRY_FILE)
    for case_id, annotation in independent["cases"].items():
        polygons = [Polygon(room["polygon_px"]) for room in annotation["rooms"]]
        assert all(polygon.is_valid and polygon.area > 0 for polygon in polygons)
        for index, polygon in enumerate(polygons):
            for other in polygons[index + 1:]:
                assert polygon.intersection(other).area <= 1e-6, case_id


def test_independent_openings_are_aligned_to_annotated_walls():
    independent = load_json(INDEPENDENT_GEOMETRY_FILE)
    for case_id, annotation in independent["cases"].items():
        walls = unary_union([
            LineString([wall["start_px"], wall["end_px"]])
            for wall in annotation["walls"]
        ])
        for opening in annotation["openings"]:
            segment = LineString([opening["start_px"], opening["end_px"]])
            assert segment.centroid.distance(walls) <= 2.0, case_id


def test_regression_does_not_score_ineligible_ambiguous_room_counts():
    runner = runpy.run_path(str(REGRESSION_RUNNER))
    results = {
        "plans": {
            "plan_07": {
                "pipeline_returned": True,
                "storeys": [{"id": "storey_01", "room_count": 8, "rooms": []}],
            }
        }
    }
    evaluated = runner["evaluate_after_reconstruction"](results)
    case = evaluated["plans"]["plan_07"]["evaluation"]["cases"][0]
    assert case["room_count_gate_eligible"] is False
    assert case["space_count_matches"] is None
    assert evaluated["plans"]["plan_07"]["evaluation"]["space_count_gate_passed"] is True
    assert evaluated["plans"]["plan_07"]["evaluation"]["room_count_gate_ineligible_case_count"] == 1
