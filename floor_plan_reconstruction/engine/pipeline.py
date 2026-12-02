"""The engine as six typed stages:

    plan_parser -> catalogue_resolver -> geometry_builder -> scene_composer
                -> validator -> exporter

run_pipeline() is behaviour-equivalent to
reconciled_pipeline.run_reconciled_reconstruction (same GLB, same validation
verdict; tests/test_engine_modules.py compares them on a real plan) and also
writes plan.json and scene_spec.json for the Blender and UE5 builders.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from engine import exporter, plan_parser, scene_composer
from engine.types import PipelineResult, PlanParseInput, ProgressCallback


async def run_pipeline(
    *,
    project_id: str,
    run_id: str,
    document_paths: List[Path],
    work_dir: Path,
    known_width: Optional[float] = None,
    known_length: Optional[float] = None,
    style: str = "modern",
    num_floors: int = 1,
    progress_cb: Optional[ProgressCallback] = None,
    lighting_preset: str = "daylight",
    material_pack: str = "creston-pbr-v1",
    quality_tier: str = "standard",
) -> PipelineResult:
    from furniture_assets import STYLES

    style = style if style in STYLES else "modern"
    num_floors = max(1, min(5, int(num_floors or 1)))

    parsed = await plan_parser.parse_plan(
        PlanParseInput(project_id, run_id, list(document_paths), work_dir, known_width, known_length),
        progress_cb,
    )
    logs = list(parsed.logs)

    def report(stage: str, label: str, pct: float, msg: str) -> None:
        logs.append(f"{label} ({pct:.0f}%): {msg}")
        if progress_cb:
            progress_cb(stage, label, pct, msg)

    report("GENERATING_GEOMETRY", "Building deterministic 3D GLB & furnishings", 70.0, f"Style: {style}")
    composed = await scene_composer.compose(
        project_id=project_id, run_id=run_id, parsed=parsed, style=style, num_floors=num_floors,
        logs=logs, lighting_preset=lighting_preset, material_pack=material_pack, quality_tier=quality_tier,
    )
    report("VALIDATING_OUTPUTS", "Writing validation report & diagnostic overlays", 88.0, "Finalizing output bundle")
    bundle = exporter.export(project_id, run_id, parsed, composed)
    return PipelineResult(
        project_id=project_id,
        run_id=run_id,
        output_dir=bundle.output_dir,
        assets=bundle.assets,
        validation_report=bundle.validation_report,
        document_manifest=parsed.document_manifest,
        logs=logs,
        plan_json=composed.plan_json,
        scene_spec=composed.scene_spec,
    )
