"""Stage 6: write the output bundle.

GLB export itself happens inside GeometryBuilder (trimesh) during the build,
as before; the Blender exporter for scene_spec.json lives in blender/. This
stage writes the validation report, document manifest, debug overlay and the
two contract files beside the GLB, and lists every file to upload.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from engine.contracts import validate_contract
from engine.errors import JobError
from engine.types import ComposedScene, ExportBundle, PlanParseOutput

STANDARD_FILES = (
    "scene.glb",
    "collision.json",
    "room_graph.json",
    "house_model.json",
    "furniture.json",
    "metadata.json",
    "validation_report.json",
    "document_manifest.json",
    "floor_plan_debug.png",
    "plan.json",
    "scene_spec.json",
)


def validation_report(project_id: str, run_id: str, composed: ComposedScene) -> Dict[str, Any]:
    plan = composed.floor_plan
    geo = composed.geometry.geometry
    raw = composed.validation.report
    report = {
        "project_id": project_id,
        "run_id": run_id,
        "validated_at": datetime.now(timezone.utc).isoformat(),
        "geometry_valid": bool(raw.get("geometry_valid")),
        "navigation_available": bool(raw.get("navigation_available")),
        "scale_resolved": True,
        "scale_source": plan.get("scale_source"),
        "scale_pixels_per_meter": plan.get("scale_pixels_per_meter"),
        "metrics": {
            "rooms": len(plan.get("rooms") or []),
            "walls": len(plan.get("wall_segments") or []),
            "doorways": len(plan.get("doorways") or []),
            "windows": len(plan.get("windows") or []),
            "vertices": geo.get("vertices_count"),
            "faces": geo.get("faces_count"),
            "furniture_items": geo.get("furniture_items"),
        },
        "checks": raw.get("checks") or {},
        "warnings": raw.get("warnings") or [],
        "errors": raw.get("errors") or [],
    }
    if "plan_conformance" in raw:
        report["plan_conformance"] = raw["plan_conformance"]
    return report


def export(project_id: str, run_id: str, parsed: PlanParseOutput, composed: ComposedScene) -> ExportBundle:
    from reconciled_pipeline import _render_debug_overlay

    out_dir = composed.geometry.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    for name, doc in (("plan", composed.plan_json), ("scene_spec", composed.scene_spec)):
        problems = validate_contract(name, doc)
        if problems:
            raise JobError("CONTRACT_INVALID", f"{name}.json breaks its schema: {problems[0]}", {"problems": problems[:10]})

    report = validation_report(project_id, run_id, composed)
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out_dir / "document_manifest.json").write_text(json.dumps(parsed.document_manifest, indent=2), encoding="utf-8")
    (out_dir / "plan.json").write_text(json.dumps(composed.plan_json, indent=2), encoding="utf-8")
    (out_dir / "scene_spec.json").write_text(json.dumps(composed.scene_spec, indent=2), encoding="utf-8")
    _render_debug_overlay(parsed.selected_plan_path, composed.floor_plan, out_dir / "floor_plan_debug.png")

    assets = {name: out_dir / name for name in STANDARD_FILES if (out_dir / name).is_file()}
    if "scene.glb" not in assets or "collision.json" not in assets:
        raise JobError("GEOMETRY_INVALID", "Required outputs (scene.glb and collision.json) were not created.")
    try:
        src: Path = parsed.selected_plan_path
        shutil.copy2(src, out_dir / f"source_plan{src.suffix}")
    except OSError:
        pass
    return ExportBundle(output_dir=out_dir, assets=assets, validation_report=report)
