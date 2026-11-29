"""Run all benchmark plans without evaluation dimensions and record current geometry."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from shapely.geometry import Polygon

REGRESSION_DIR = Path(__file__).resolve().parent
RECONSTRUCTION_DIR = REGRESSION_DIR.parents[2]
PACKAGE_DIR = RECONSTRUCTION_DIR.parent
WORKSPACE_DIR = PACKAGE_DIR.parent
sys.path.insert(0, str(RECONSTRUCTION_DIR))
sys.path.insert(0, str(WORKSPACE_DIR))

from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.representation import Project

PLANS_DIR = RECONSTRUCTION_DIR / "benchmark" / "plans"
SOURCE_OF_TRUTH = RECONSTRUCTION_DIR / "level_3_10" / "benchmark" / "benchmark_source_of_truth.json"
RESULTS_FILE = REGRESSION_DIR / "regression_results.json"
PRODUCTION_FILES = (
    "multi_model/fusion/information_fusion.py",
    "multi_model/pipeline.py",
    "multi_model/representation/models.py",
    "multi_model/services/geometry_reconstruction.py",
    "multi_model/services/ocr_extraction.py",
    "multi_model/services/scale_calibration.py",
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def room_record(room: Any, source_document: str) -> dict[str, Any]:
    polygon = Polygon(room.polygon)
    dimensions = room.dimension_estimate_m or {}
    uncertainty = room.uncertainty
    gap_sealing = uncertainty.get("gap_sealing")
    return {
        "id": room.id,
        "name": room.name,
        "space_labels": room.space_labels,
        "polygon_vertex_count": len(room.polygon),
        "polygon_m": [[round(value, 6) for value in point] for point in room.polygon],
        "polygon_bbox_m": [round(value, 6) for value in polygon.bounds],
        "polygon_valid": polygon.is_valid,
        "polygon_area_m2": polygon.area,
        "recorded_area_m2": room.area_m2,
        "dimension_basis": dimensions.get("basis"),
        "dimension_estimate_m": dimensions,
        "geometry_confidence": uncertainty.get("geometry_confidence"),
        "boundary_evidence": uncertainty.get("boundary_evidence", {}),
        "scale_source": uncertainty.get("scale_source"),
        "scale_confidence": uncertainty.get("scale_confidence"),
        "limitations": uncertainty.get("limitations", []),
        "provenance_source_matches": room.provenance.source_document == source_document,
        "provenance_confidence": room.provenance.confidence,
        "is_fallback_room": "Parametric room boundary" in (room.provenance.notes or ""),
        "gap_sealing": gap_sealing,
        "reliability_record_complete": bool(
            polygon.is_valid
            and polygon.area > 0.0
            and math.isclose(polygon.area, room.area_m2, abs_tol=0.0002)
            and room.space_labels
            and dimensions.get("width_m", 0.0) > 0.0
            and dimensions.get("length_m", 0.0) > 0.0
            and dimensions.get("basis")
            and dimensions.get("confidence") is not None
            and uncertainty.get("scale_source")
            and uncertainty.get("scale_confidence") is not None
            and uncertainty.get("geometry_confidence", 0.0) > 0.0
            and uncertainty.get("dimension_basis") == dimensions.get("basis")
            and isinstance(uncertainty.get("limitations"), list)
            and room.provenance.source_document == source_document
            and room.provenance.confidence > 0.0
            and all(math.isfinite(value) for point in room.polygon for value in point)
        ),
    }


def glb_record(path: Path, project: Project) -> dict[str, Any]:
    scene = trimesh.load(path, force="scene")
    geometries = list(scene.geometry.values())
    node_names = list(scene.graph.nodes_geometry)
    wall_nodes = [name for name in node_names if "__wall_" in name]
    wall_mesh_face_counts = {
        name: len(scene.geometry[scene.graph[name][1]].faces)
        for name in wall_nodes
    }
    walls_with_openings = [
        f"{building.id}__{storey.id}__wall_{wall.id}"
        for building in project.buildings.values()
        for storey in building.storeys.values()
        for wall in storey.walls.values()
        if wall.openings
    ]
    openings = [
        {"id": opening.id, "kind": kind, "wall_id": opening.wall_id}
        for building in project.buildings.values()
        for storey in building.storeys.values()
        for kind, collection in (("door", storey.doors), ("window", storey.windows))
        for opening in collection.values()
    ]
    return {
        "sha256": sha256(path),
        "extents_m": scene.extents.tolist(),
        "geometries": len(geometries),
        "vertices": sum(len(mesh.vertices) for mesh in geometries),
        "faces": sum(len(mesh.faces) for mesh in geometries),
        "all_watertight": all(mesh.is_watertight for mesh in geometries),
        "all_finite": all(np.isfinite(mesh.vertices).all() for mesh in geometries),
        "geometry_node_count": len(node_names),
        "geometry_nodes_unique": len(node_names) == len(set(node_names)),
        "wall_mesh_face_counts": wall_mesh_face_counts,
        "walls_with_hosted_openings": walls_with_openings,
        "wall_meshes_with_boolean_openings": [
            name for name, face_count in wall_mesh_face_counts.items()
            if face_count is not None and face_count > 12
        ],
        "claimed_openings": openings,
        "claimed_openings_have_wall_host": all(opening["wall_id"] for opening in openings),
        "door_or_window_mesh_count": sum(
            "__door_" in name or "__window_" in name for name in node_names
        ),
    }


def run_plan(pipeline: CrestonReconstructionPipeline, plan_id: str, image_path: Path) -> dict[str, Any]:
    started = time.monotonic()
    output_dir = REGRESSION_DIR / plan_id
    record: dict[str, Any] = {
        "plan_id": plan_id,
        "source_file": str(image_path.relative_to(WORKSPACE_DIR)),
        "source_sha256": sha256(image_path),
        "client_confirmed_dimensions": None,
        "scale_prior_ppm": 85.0,
        "pipeline_returned": False,
        "error": None,
    }
    try:
        result = pipeline.run(
            [image_path],
            output_dir,
            project_id=f"proj_{plan_id}",
            project_name=f"Level 3.10 {plan_id}",
            scale_pixels_per_metre=85.0,
            client_confirmed_dimensions=None,
        )
        serialized = Project.from_dict(
            json.loads(Path(result.cbr_json_path).read_text(encoding="utf-8"))
        )
        storeys = [
            storey
            for building in serialized.buildings.values()
            for storey in building.storeys.values()
        ]
        rooms = [room for storey in storeys for room in storey.rooms.values()]
        source_document = str(image_path)
        glb = glb_record(Path(result.glb_path), serialized)
        record.update({
            "pipeline_returned": True,
            "validation_passed": result.validation_report.is_valid,
            "duration_s": round(time.monotonic() - started, 3),
            "floor_region_count": result.summary["floor_region_count"],
            "calibrated_footprints": result.summary["calibrated_footprints"],
            "storeys": [
                {
                    "id": storey.id,
                    "name": storey.name,
                    "elevation_m": storey.elevation,
                    "height_m": storey.height,
                    "floor_label_source": (
                        re.search(r"floor label from ([^;]+)", storey.provenance.notes).group(1)
                        if re.search(r"floor label from ([^;]+)", storey.provenance.notes)
                        else None
                    ),
                    "room_count": len(storey.rooms),
                    "rooms": [room_record(room, source_document) for room in storey.rooms.values()],
                    "walls": len(storey.walls),
                    "doors": len(storey.doors),
                    "windows": len(storey.windows),
                    "provenance_notes": storey.provenance.notes,
                    "provenance_confidence": storey.provenance.confidence,
                }
                for storey in storeys
            ],
            "rooms": len(rooms),
            "room_names": [room.name for room in rooms],
            "walls": sum(len(storey.walls) for storey in storeys),
            "doors": sum(len(storey.doors) for storey in storeys),
            "windows": sum(len(storey.windows) for storey in storeys),
            "fallback_rooms": sum(
                "Parametric room boundary" in (room.provenance.notes or "") for room in rooms
            ),
            "all_room_records_complete": all(
                room_record(room, source_document)["reliability_record_complete"] for room in rooms
            ),
            "glb": glb,
            "integrity_passed": bool(
                result.validation_report.is_valid
                and rooms
                and all(room_record(room, source_document)["reliability_record_complete"] for room in rooms)
                and not any("Parametric room boundary" in (room.provenance.notes or "") for room in rooms)
                and glb["all_watertight"]
                and glb["all_finite"]
                and glb["geometry_nodes_unique"]
            ),
            "architectural_opening_gate_passed": bool(
                glb["claimed_openings_have_wall_host"]
                and set(glb["walls_with_hosted_openings"])
                == set(glb["wall_meshes_with_boolean_openings"])
            ),
        })
    except Exception:
        record["duration_s"] = round(time.monotonic() - started, 3)
        record["error"] = traceback.format_exc()
    return record


def evaluate_after_reconstruction(results: dict[str, Any]) -> dict[str, Any]:
    source_of_truth = json.loads(SOURCE_OF_TRUTH.read_text(encoding="utf-8"))
    cases_by_plan: dict[str, list[dict[str, Any]]] = {}
    for case in source_of_truth["evaluation_cases"]:
        cases_by_plan.setdefault(case["plan_id"], []).append(case)

    for plan_id, record in results["plans"].items():
        cases = sorted(
            cases_by_plan[plan_id],
            key=lambda case: case["scope"]["crop_px"][0] if len(cases_by_plan[plan_id]) > 1 else 0,
        )
        evaluation: dict[str, Any] = {
            "source_of_truth_sha256": sha256(SOURCE_OF_TRUTH),
            "evaluation_dimensions_read_after_reconstruction": True,
            "cases": [],
        }
        if not record["pipeline_returned"]:
            evaluation["space_count_gate_passed"] = False
            results["plans"][plan_id]["evaluation"] = evaluation
            continue
        storeys = record["storeys"]
        evaluation["floor_count_matches"] = len(storeys) == len(cases)
        for index, case in enumerate(cases):
            storey = storeys[index] if index < len(storeys) else None
            expected_count = case["ground_truth"]["observed_space_count"]
            actual_count = storey["room_count"] if storey else None
            count_eligibility = case["eligibility"]["room_count_accuracy"]
            count_eligible = bool(count_eligibility["eligible"])
            case_result: dict[str, Any] = {
                "case_id": case["case_id"],
                "storey_id": storey["id"] if storey else None,
                "expected_observed_space_count": expected_count,
                "actual_reconstructed_polygon_count": actual_count,
                "room_count_gate_eligible": count_eligible,
                "room_count_gate_reason": count_eligibility["reason"],
                "space_count_matches": actual_count == expected_count if count_eligible else None,
                "accepted_room_count": case["ground_truth"]["accepted_room_count"],
                "room_count_eligibility": count_eligibility,
            }
            if plan_id in {"plan_02", "plan_03", "plan_04", "plan_05"}:
                expected_groups = []
                for space in case["ground_truth"]["spaces"]:
                    if space["label"] == "Kitchen/Dining":
                        expected_groups.append(frozenset({"kitchen", "dining"}))
                    else:
                        expected_groups.append(frozenset({space["label"].casefold()}))
                actual_groups = Counter(
                    frozenset(label.casefold() for label in room["space_labels"])
                    for room in storey["rooms"]
                ) if storey else Counter()
                case_result["expected_label_groups"] = [sorted(group) for group in expected_groups]
                case_result["actual_label_groups"] = [sorted(group) for group in actual_groups.elements()]
                case_result["label_groups_match"] = actual_groups == Counter(expected_groups)
            evaluation["cases"].append(case_result)
        evaluation["space_count_gate_passed"] = bool(
            evaluation["floor_count_matches"]
            and all(case["space_count_matches"] is not False for case in evaluation["cases"])
        )
        evaluation["room_count_gate_eligible_case_count"] = sum(
            case["room_count_gate_eligible"] for case in evaluation["cases"]
        )
        evaluation["room_count_gate_ineligible_case_count"] = sum(
            not case["room_count_gate_eligible"] for case in evaluation["cases"]
        )
        evaluation["required_label_gate_passed"] = all(
            case.get("label_groups_match", True) for case in evaluation["cases"]
        )
        results["plans"][plan_id]["evaluation"] = evaluation

    results["summary"] = {
        "plan_count": len(results["plans"]),
        "pipelines_returned": sum(record["pipeline_returned"] for record in results["plans"].values()),
        "integrity_passed": sum(record.get("integrity_passed", False) for record in results["plans"].values()),
        "space_count_gate_passed": sum(
            record.get("evaluation", {}).get("space_count_gate_passed", False)
            for record in results["plans"].values()
        ),
        "room_count_gate_eligible_case_count": sum(
            record.get("evaluation", {}).get("room_count_gate_eligible_case_count", 0)
            for record in results["plans"].values()
        ),
        "room_count_gate_ineligible_case_count": sum(
            record.get("evaluation", {}).get("room_count_gate_ineligible_case_count", 0)
            for record in results["plans"].values()
        ),
        "required_label_gate_passed": sum(
            record.get("evaluation", {}).get("required_label_gate_passed", False)
            for record in results["plans"].values()
        ),
        "architectural_opening_gate_passed": sum(
            record.get("architectural_opening_gate_passed", False)
            for record in results["plans"].values()
        ),
        "fallback_rooms": sum(record.get("fallback_rooms", 0) for record in results["plans"].values()),
        "unique_glb_hashes": len({record["glb"]["sha256"] for record in results["plans"].values() if "glb" in record}),
        "acceptance_decision": "not_acceptance_phase_4_regression_only",
    }
    return results


def main() -> int:
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if "--evaluate-only" in sys.argv:
        results = json.loads(RESULTS_FILE.read_text(encoding="utf-8"))
    else:
        results: dict[str, Any] = {
            "purpose": "zero_leakage_regression_not_acceptance",
            "client_confirmed_dimensions": None,
            "scale_prior_ppm": 85.0,
            "production_sha256": {
                relative: sha256(RECONSTRUCTION_DIR / relative) for relative in PRODUCTION_FILES
            },
            "plans": {},
        }
        pipeline = CrestonReconstructionPipeline()
        for image_path in sorted(PLANS_DIR.glob("plan_*.png")):
            plan_id = image_path.name.split("_")[0] + "_" + image_path.name.split("_")[1]
            print(f"Running {plan_id}: {image_path.name}", flush=True)
            record = run_plan(pipeline, plan_id, image_path)
            results["plans"][plan_id] = record
            RESULTS_FILE.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({
                "plan_id": plan_id,
                "returned": record["pipeline_returned"],
                "validation_passed": record.get("validation_passed"),
                "storeys": len(record.get("storeys", [])),
                "rooms": record.get("rooms"),
                "integrity_passed": record.get("integrity_passed", False),
                "architectural_opening_gate_passed": record.get("architectural_opening_gate_passed", False),
                "error": record["error"],
            }), flush=True)

    results = evaluate_after_reconstruction(results)
    RESULTS_FILE.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results["summary"], indent=2), flush=True)
    return 0 if (
        results["summary"]["pipelines_returned"] == results["summary"]["plan_count"]
        and results["summary"]["integrity_passed"] == results["summary"]["plan_count"]
        and results["summary"]["space_count_gate_passed"] == results["summary"]["plan_count"]
        and results["summary"]["required_label_gate_passed"] == results["summary"]["plan_count"]
        and results["summary"]["fallback_rooms"] == 0
        and results["summary"]["unique_glb_hashes"] == results["summary"]["plan_count"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
