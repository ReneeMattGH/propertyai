"""Normalize Level 3.10 benchmark scope and units without altering legacy claims."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

AUDIT_DIR = Path(__file__).resolve().parent
RECONSTRUCTION_DIR = AUDIT_DIR.parents[1]
WORKSPACE_DIR = RECONSTRUCTION_DIR.parents[1]
PROVENANCE_FILE = AUDIT_DIR / "provenance_audit.json"
OUTPUT_FILE = AUDIT_DIR / "benchmark_source_of_truth.json"


CASE_POLICIES: list[dict[str, Any]] = [
    {"case_id": "plan_01__ground", "plan_id": "plan_01", "floor_id": "ground",
     "source_layout_id": "synthetic_01", "role": "primary", "stratum": "synthetic_regression",
     "footprint_dimensions": True, "room_dimensions": True, "accepted_room_count": 6,
     "room_count_basis": "Six generator-defined enclosed rooms."},
    {"case_id": "plan_02__ground", "plan_id": "plan_02", "floor_id": "ground",
     "source_layout_id": "unscaled_layout_02_03", "role": "primary", "stratum": "unscaled_topology",
     "footprint_dimensions": False, "room_dimensions": False, "accepted_room_count": 5,
     "room_count_basis": "Five habitable rooms; Entrance is counted separately as a labelled space."},
    {"case_id": "plan_03__ground", "plan_id": "plan_03", "floor_id": "ground",
     "source_layout_id": "unscaled_layout_02_03", "role": "duplicate_crop_robustness", "stratum": "unscaled_topology",
     "footprint_dimensions": False, "room_dimensions": False, "accepted_room_count": 5,
     "room_count_basis": "Five habitable rooms; Entrance is counted separately as a labelled space.",
     "duplicate_of": "plan_02__ground"},
    {"case_id": "plan_04__ground_left", "plan_id": "plan_04", "floor_id": "ground_left",
     "source_layout_id": "two_floor_layout_04_05", "role": "primary_floor", "stratum": "unscaled_topology",
     "footprint_dimensions": False, "room_dimensions": False, "accepted_room_count": None,
     "room_count_basis": "Five labelled spaces; habitable-room classification is not imposed.",
     "floor_position": "left"},
    {"case_id": "plan_04__first_right", "plan_id": "plan_04", "floor_id": "first_right",
     "source_layout_id": "two_floor_layout_04_05", "role": "primary_floor", "stratum": "unscaled_topology",
     "footprint_dimensions": False, "room_dimensions": False, "accepted_room_count": None,
     "room_count_basis": "Seven labelled spaces; W and circulation/ancillary spaces prevent a silent room-count convention.",
     "floor_position": "right"},
    {"case_id": "plan_05__ground_left", "plan_id": "plan_05", "floor_id": "ground_left",
     "source_layout_id": "two_floor_layout_04_05", "role": "duplicate_source_floor", "stratum": "unscaled_topology",
     "footprint_dimensions": False, "room_dimensions": False, "accepted_room_count": None,
     "room_count_basis": "Five labelled spaces; habitable-room classification is not imposed.",
     "duplicate_of": "plan_04__ground_left", "floor_position": "left"},
    {"case_id": "plan_05__first_right", "plan_id": "plan_05", "floor_id": "first_right",
     "source_layout_id": "two_floor_layout_04_05", "role": "duplicate_source_floor", "stratum": "unscaled_topology",
     "footprint_dimensions": False, "room_dimensions": False, "accepted_room_count": None,
     "room_count_basis": "Seven labelled spaces; W and circulation/ancillary spaces prevent a silent room-count convention.",
     "duplicate_of": "plan_04__first_right", "floor_position": "right"},
    {"case_id": "plan_06__ground", "plan_id": "plan_06", "floor_id": "ground",
     "source_layout_id": "synthetic_06", "role": "primary", "stratum": "synthetic_regression",
     "footprint_dimensions": True, "room_dimensions": False, "accepted_room_count": 4,
     "room_count_basis": "Four generator-defined rooms."},
    {"case_id": "plan_07__ground", "plan_id": "plan_07", "floor_id": "ground",
     "source_layout_id": "external_layout_07", "role": "primary", "stratum": "external_dimensioned_unverified_provenance",
     "footprint_dimensions": True, "room_dimensions": False, "accepted_room_count": None,
     "room_count_basis": "Four named rooms plus one unlabeled enclosed space; final room count awaits boundary annotation."},
    {"case_id": "plan_08__ground", "plan_id": "plan_08", "floor_id": "ground",
     "source_layout_id": "external_layout_08", "role": "primary", "stratum": "external_dimensioned_unverified_provenance",
     "footprint_dimensions": True, "room_dimensions": True, "accepted_room_count": None,
     "room_count_basis": "Eleven labelled spaces including Porch; enclosed-room count awaits an explicit Porch policy."},
    {"case_id": "plan_09__ground", "plan_id": "plan_09", "floor_id": "ground",
     "source_layout_id": "external_layout_09", "role": "primary", "stratum": "external_dimensioned_unverified_provenance",
     "footprint_dimensions": True, "room_dimensions": False, "accepted_room_count": 5,
     "room_count_basis": "Five named rooms."},
    {"case_id": "plan_10__ground", "plan_id": "plan_10", "floor_id": "ground",
     "source_layout_id": "external_layout_10", "role": "primary", "stratum": "external_dimensioned_unverified_provenance",
     "footprint_dimensions": True, "room_dimensions": False, "accepted_room_count": 7,
     "room_count_basis": "Seven labelled spaces including Corridor."},
]


SOURCE_LAYOUTS: dict[str, dict[str, Any]] = {
    "synthetic_01": {
        "plan_ids": ["plan_01"], "origin": "verified_local_synthetic", "external_source_verified": False,
        "independence_group": "synthetic_01", "notes": "Exact local generator output; not real-world generalization data.",
    },
    "unscaled_layout_02_03": {
        "plan_ids": ["plan_02", "plan_03"], "origin": "unknown_external_source", "external_source_verified": False,
        "independence_group": "unscaled_layout_02_03", "notes": "One source layout captured at two crops/resolutions; no physical scale.",
    },
    "two_floor_layout_04_05": {
        "plan_ids": ["plan_04", "plan_05"], "origin": "unknown_external_source", "external_source_verified": False,
        "independence_group": "two_floor_layout_04_05", "notes": "One two-floor source layout captured twice; each floor is a separate case.",
    },
    "synthetic_06": {
        "plan_ids": ["plan_06"], "origin": "verified_local_synthetic", "external_source_verified": False,
        "independence_group": "synthetic_06", "notes": "Local synthetic fixture; not real-world generalization data.",
    },
    "external_layout_07": {
        "plan_ids": ["plan_07"], "origin": "unknown_external_source", "external_source_verified": False,
        "independence_group": "external_layout_07", "notes": "Dimensioned drawing with an unlabeled lower-left space.",
    },
    "external_layout_08": {
        "plan_ids": ["plan_08"], "origin": "unknown_external_source", "external_source_verified": False,
        "independence_group": "external_layout_08", "notes": "Imperial drawing; original values and printed anomaly are preserved.",
    },
    "external_layout_09": {
        "plan_ids": ["plan_09"], "origin": "unknown_external_source", "external_source_verified": False,
        "independence_group": "external_layout_09", "notes": "Single-floor L-shaped drawing; bounding extents are not floor area.",
    },
    "external_layout_10": {
        "plan_ids": ["plan_10"], "origin": "unknown_external_source", "external_source_verified": False,
        "independence_group": "external_layout_10", "notes": "Single-floor commercial drawing.",
    },
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalized_spaces(spaces: list[str], plan_id: str) -> list[dict[str, Any]]:
    records = []
    for index, label in enumerate(spaces):
        is_descriptor = plan_id == "plan_07" and label == "Unlabeled lower-left space"
        records.append({
            "index": index,
            "label": None if is_descriptor else label,
            "descriptor": label if is_descriptor else None,
            "label_verified": not is_descriptor,
        })
    return records


def eligibility(eligible: bool, reason: str) -> dict[str, Any]:
    return {"eligible": eligible, "reason": reason}


def build_case(policy: dict[str, Any], plan_record: dict[str, Any]) -> dict[str, Any]:
    observed = plan_record["observed_evidence"]
    floor_record = next(floor for floor in observed["floors"] if floor["id"] == policy["floor_id"])
    primary = policy["role"] in {"primary", "primary_floor"}
    footprint = observed["physical_footprint"] if observed["floor_count"] == 1 else None
    if not policy["footprint_dimensions"]:
        footprint = None
    exclusions = []
    if not policy["footprint_dimensions"]:
        exclusions.append("No supported physical scale; excluded from dimensional accuracy scoring.")
    if not primary:
        exclusions.append(f"Duplicate-source robustness case; excluded from primary aggregate. Duplicate of {policy['duplicate_of']}.")
    if policy["stratum"] == "synthetic_regression":
        exclusions.append("Synthetic fixture; excluded from real-world generalization scoring.")
    if policy["plan_id"] == "plan_07":
        exclusions.append("Unlabeled lower-left space prevents final room-count acceptance until annotated.")
    if policy["plan_id"] == "plan_08":
        exclusions.append("Porch counting policy and unusual Bedroom 1 dimension remain explicit qualifications.")

    return {
        "case_id": policy["case_id"],
        "plan_id": policy["plan_id"],
        "filename": plan_record["legacy_claims"]["filename"],
        "source_layout_id": policy["source_layout_id"],
        "role": policy["role"],
        "primary_case": primary,
        "stratum": policy["stratum"],
        "duplicate_of": policy.get("duplicate_of"),
        "scope": {
            "classification": observed["classification"],
            "file_floor_count": observed["floor_count"],
            "evaluated_floor_id": policy["floor_id"],
            "floor_position": policy.get("floor_position"),
            "crop_px": floor_record["manual_crop_px"],
            "structural_bbox_px": floor_record["structural_bbox_px"],
            "units_original": observed["units"],
            "units_internal": "metres",
            "footprint_geometry": observed["footprint_geometry"],
        },
        "file_evidence": plan_record["file_evidence"],
        "legacy_claims": plan_record["legacy_claims"],
        "original_dimension_annotations": floor_record["dimensions"],
        "normalized_footprint": footprint,
        "normalization": {
            "method": "Preserve raw annotation; convert imperial values using exact factors.",
            "feet_to_metres": 0.3048,
            "square_feet_to_square_metres": 0.09290304,
            "rounding": "No additional rounding applied to exact converted values.",
        },
        "ground_truth": {
            "observed_space_count": floor_record["space_count"],
            "accepted_room_count": policy["accepted_room_count"],
            "room_count_basis": policy["room_count_basis"],
            "spaces": normalized_spaces(floor_record["spaces"], policy["plan_id"]),
            "room_polygons_px": None,
            "room_polygons_status": "pending_independent_annotation",
            "opening_locations_px": None,
            "opening_counts": None,
            "opening_status": "not_independently_verified",
            "confidence": observed["confidence"],
        },
        "eligibility": {
            "primary_aggregate": primary,
            "footprint_dimensional_accuracy": eligibility(
                policy["footprint_dimensions"],
                "Visible or generator-supported overall dimensions." if policy["footprint_dimensions"]
                else "No supported physical dimensions for this floor.",
            ),
            "room_dimensional_accuracy": eligibility(
                policy["room_dimensions"],
                "Visible room dimensions are available." if policy["room_dimensions"]
                else "No complete supported set of room dimensions.",
            ),
            "room_count_accuracy": eligibility(
                policy["accepted_room_count"] is not None,
                "Explicit room-count convention is available." if policy["accepted_room_count"] is not None
                else "Room-count convention remains unresolved; space count is preserved separately.",
            ),
            "polygon_boundary_accuracy": eligibility(False, "Independent polygon ground truth is not yet annotated."),
            "opening_location_accuracy": eligibility(False, "Independent opening locations and counts are not yet annotated."),
            "unseen_real_world_generalization": eligibility(False, "Reserved for Phase 6 unseen drawings; no current case qualifies."),
        },
        "ambiguities": floor_record["ambiguities"],
        "discrepancies": observed["discrepancies"],
        "exclusion_reasons": exclusions,
        "runtime_leakage_control": {
            "evaluation_dimensions_are_runtime_input": False,
            "required_client_confirmed_dimensions": None,
            "rule": "Dimensions in this record may be read only after reconstruction for scoring.",
        },
    }


def main() -> None:
    audit = json.loads(PROVENANCE_FILE.read_text(encoding="utf-8"))
    cases = [build_case(policy, audit["plans"][policy["plan_id"]]) for policy in CASE_POLICIES]
    primary_cases = [case for case in cases if case["primary_case"]]
    dimensional_cases = [case for case in primary_cases if case["eligibility"]["footprint_dimensional_accuracy"]["eligible"]]
    source_of_truth = {
        "schema_version": "1.0.0",
        "benchmark_name": "Creston Labs Level 3.10 Normalized Benchmark Source of Truth",
        "version": "1.0.0",
        "normalized_date": "2026-11-29",
        "status": "phase_2_complete",
        "inputs": {
            "provenance_audit": {
                "path": str(PROVENANCE_FILE.relative_to(WORKSPACE_DIR)),
                "sha256": sha256(PROVENANCE_FILE),
            },
            "legacy_manifest": audit["legacy_manifest"],
        },
        "normalization_rules": {
            "legacy_claims": "Preserved verbatim; never silently overwritten.",
            "canonical_units": "metres",
            "imperial_conversion": "1 ft = 0.3048 m exactly; 1 ft² = 0.09290304 m² exactly.",
            "floor_separation": "Each floor is an independent evaluation case; dimensions and counts are never combined across floors.",
            "duplicate_sources": "Grouped by source layout; duplicate captures remain robustness cases but do not enter the primary aggregate.",
            "unsupported_dimensions": "Excluded from dimensional accuracy scoring with explicit reasons.",
            "ambiguous_boundaries": "Preserved as ambiguous; no polygon or room count is fabricated.",
            "openings": "No opening count or location is accepted until independently annotated.",
            "runtime": "Evaluation dimensions must never be injected into reconstruction; client_confirmed_dimensions remains null.",
        },
        "scoring_policy": {
            "strict_acceptance": "Watertight GLB export alone never establishes architectural accuracy.",
            "primary_unit": "evaluation case",
            "dimensional_denominator": "Only primary cases with eligible supported footprint dimensions.",
            "duplicate_handling": "Report duplicate robustness results separately.",
            "synthetic_handling": "Report synthetic regression results separately from external drawings.",
            "provenance_handling": "External drawings remain provenance-unverified and are not called unseen real-world validation.",
            "failed_or_excluded_cases": "Remain visible in all reports with reasons.",
        },
        "summary": {
            "source_file_count": len(audit["plans"]),
            "distinct_source_layout_count": len(SOURCE_LAYOUTS),
            "evaluation_case_count": len(cases),
            "primary_case_count": len(primary_cases),
            "duplicate_case_count": len(cases) - len(primary_cases),
            "primary_footprint_dimensional_case_count": len(dimensional_cases),
            "synthetic_dimensional_case_count": sum(case["stratum"] == "synthetic_regression" for case in dimensional_cases),
            "external_dimensional_case_count": sum(case["stratum"] == "external_dimensioned_unverified_provenance" for case in dimensional_cases),
            "unscaled_case_count": sum(case["stratum"] == "unscaled_topology" for case in cases),
            "unseen_real_world_case_count": 0,
        },
        "source_layouts": SOURCE_LAYOUTS,
        "evaluation_cases": cases,
    }

    OUTPUT_FILE.write_text(json.dumps(source_of_truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "output": str(OUTPUT_FILE),
        "summary": source_of_truth["summary"],
        "dimensional_case_ids": [case["case_id"] for case in dimensional_cases],
        "excluded_case_ids": [case["case_id"] for case in cases if not case["eligibility"]["footprint_dimensional_accuracy"]["eligible"]],
    }, indent=2))


if __name__ == "__main__":
    main()
