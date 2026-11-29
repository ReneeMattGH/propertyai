"""End-to-end integrity tests for the Creston reconstruction pipeline."""

from pathlib import Path

import pytest
import trimesh

from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.services.ocr_extraction import RawOCRText


PLAN_PATH = Path(__file__).resolve().parents[2] / "benchmark" / "plans" / "plan_10_commercial_office.png"


def test_pipeline_rejects_unreadable_input(tmp_path):
    doc_plan = tmp_path / "ground_floor_plan.png"
    doc_plan.write_bytes(b"dummy_image_data")
    pipeline = CrestonReconstructionPipeline()

    with pytest.raises(ValueError, match="missing or unreadable"):
        pipeline.run([doc_plan], tmp_path / "pipeline_output")

    assert not (tmp_path / "pipeline_output" / "scene.glb").exists()


def test_full_10_step_pipeline_execution(tmp_path, monkeypatch):
    out_dir = tmp_path / "pipeline_output"
    pipeline = CrestonReconstructionPipeline()
    monkeypatch.setattr(
        pipeline.ocr_service,
        "_detect_text_boxes",
        lambda _: [
            RawOCRText(
                "15.0m10.2m",
                0.95,
                [(520, 797), (642, 797), (642, 812), (520, 812)],
            )
        ],
    )

    result = pipeline.run(
        input_files=[PLAN_PATH],
        output_dir=out_dir,
        project_id="proj_integration_01",
        project_name="Integration Office",
        scale_pixels_per_metre=85.0,
        client_confirmed_dimensions=None,
    )

    assert result.project.id == "proj_integration_01"
    assert result.cbr_json_path is not None
    assert Path(result.cbr_json_path).exists()
    assert result.glb_path is not None
    assert Path(result.glb_path).exists()
    assert Path(result.glb_path).stat().st_size > 0
    assert (out_dir / "uncertainty_report.json").exists()
    assert (out_dir / "validation_report.json").exists()
    assert result.validation_report.is_valid is True

    storey = next(iter(next(iter(result.project.buildings.values())).storeys.values()))
    assert len(storey.rooms) == 7
    assert all("Parametric room boundary" not in (room.provenance.notes or "") for room in storey.rooms.values())
    assert result.summary["calibrated_footprint"]["scale_source"] == "ocr_dimension_in_drawing"

    scene = trimesh.load(result.glb_path, force="scene")
    extent_x, extent_y, _ = map(float, scene.extents)
    measured_major = max(extent_x, extent_y)
    measured_minor = min(extent_x, extent_y)
    assert abs(measured_major - 15.0) / 15.0 < 0.05
    assert abs(measured_minor - 10.2) / 10.2 < 0.05

    services_executed = [metric["service_name"] for metric in result.execution_metrics]
    assert "architectural_understanding" in services_executed
    assert "drawing_segmentation" in services_executed
    assert "ocr_extraction" in services_executed
    assert "geometry_reconstruction" in services_executed
    assert "visual_intelligence" in services_executed
    assert "validation_service" in services_executed
