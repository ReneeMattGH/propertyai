"""End-to-end integration test for Creston 10-Step Multi-Model Reconstruction Pipeline."""

from pathlib import Path
import pytest
from multi_model.pipeline import CrestonReconstructionPipeline


def test_full_10_step_pipeline_execution(tmp_path):
    """Executes the complete 10-step pipeline and verifies outputs."""
    out_dir = tmp_path / "pipeline_output"

    # Create dummy input files representing a project bundle
    doc_plan = tmp_path / "ground_floor_plan.png"
    doc_plan.write_bytes(b"dummy_image_data")
    doc_elev = tmp_path / "south_elevation.png"
    doc_elev.write_bytes(b"dummy_elevation_data")

    pipeline = CrestonReconstructionPipeline()
    result = pipeline.run(
        input_files=[doc_plan, doc_elev],
        output_dir=out_dir,
        project_id="proj_integration_01",
        project_name="Integration Villa",
        scale_pixels_per_metre=100.0,
    )

    # Verify pipeline execution
    assert result.project is not None
    assert result.project.id == "proj_integration_01"
    assert result.project.name == "Integration Villa"

    # Step 6: Validated CBR
    assert result.cbr_json_path is not None
    assert Path(result.cbr_json_path).exists()

    # Step 7 & 10: 3D GLB export
    assert result.glb_path is not None
    assert Path(result.glb_path).exists()
    assert Path(result.glb_path).stat().st_size > 0

    # Step 5 & 10: Uncertainty report
    assert (out_dir / "uncertainty_report.json").exists()
    assert result.uncertainty_report.total_uncertainties >= 0

    # Step 9 & 10: Validation report
    assert (out_dir / "validation_report.json").exists()
    assert result.validation_report.is_valid is True

    # Telemetry
    assert len(result.execution_metrics) >= 5
    services_executed = [m["service_name"] for m in result.execution_metrics]
    assert "architectural_understanding" in services_executed
    assert "drawing_segmentation" in services_executed
    assert "ocr_extraction" in services_executed
    assert "geometry_reconstruction" in services_executed
    assert "visual_intelligence" in services_executed
    assert "validation_service" in services_executed

    # Summary checks
    assert result.summary["buildings"] == 1
    assert result.summary["storeys"] >= 1
    assert result.summary["rooms"] >= 1
    assert result.summary["walls"] >= 1
    assert result.summary["glb_exported"] is True
