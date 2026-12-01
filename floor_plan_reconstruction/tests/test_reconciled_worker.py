"""Tests for the unified Creston Labs reconciled pipeline & signed local worker."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
from pathlib import Path

import pytest

from reconciled_pipeline import ScaleConfirmationError, run_reconciled_reconstruction
from worker import WorkerApiClient


SHEETS_DIR = (
    Path(__file__).resolve().parents[2]
    / "test_assets"
    / "creston_architectural_test_pack"
    / "sheets"
)


def test_worker_hmac_signing_canonical_format():
    client = WorkerApiClient("https://portal.example.com", "super-secret-key", "test-worker")
    get_headers = client._signed_headers("GET", "/api/worker/jobs", b"")
    ts = get_headers["X-Crestion-Timestamp"]
    nonce = get_headers["X-Crestion-Nonce"]
    assert nonce and len(nonce) >= 8
    expected_get = hmac.new(
        b"super-secret-key",
        f"GET\n/api/worker/jobs\n{ts}\n{nonce}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert get_headers["X-Crestion-Signature"] == f"sha256={expected_get}"

    body = b'{"workerId":"test-worker"}'
    post_headers = client._signed_headers("POST", "/api/worker/jobs/abc/claim", body)
    ts2 = post_headers["X-Crestion-Timestamp"]
    nonce2 = post_headers["X-Crestion-Nonce"]
    body_hash = hashlib.sha256(body).hexdigest()
    expected_post = hmac.new(
        b"super-secret-key",
        f"POST\n/api/worker/jobs/abc/claim\n{ts2}\n{nonce2}\n{body_hash}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert post_headers["X-Crestion-Signature"] == f"sha256={expected_post}"


def test_reconciled_pipeline_multi_pdf_bundle_to_validated_glb(tmp_path):
    plan_pdf = SHEETS_DIR / "01_ground_floor_plan.pdf"
    elev_pdf = SHEETS_DIR / "03_front_elevation.pdf"
    sect_pdf = SHEETS_DIR / "04_building_section.pdf"
    assert plan_pdf.is_file()

    docs = [p for p in (elev_pdf, sect_pdf, plan_pdf) if p.is_file()]
    result = asyncio.run(
        run_reconciled_reconstruction(
            project_id="test-proj-001",
            run_id="testrun001",
            document_paths=docs,
            work_dir=tmp_path / "work",
            known_width=12.0,
            known_length=9.0,
            style="modern",
            num_floors=1,
        )
    )

    assert result.assets["scene.glb"].is_file()
    assert result.assets["scene.glb"].stat().st_size > 1024
    assert result.assets["collision.json"].is_file()
    assert result.assets["validation_report.json"].is_file()
    assert result.assets["document_manifest.json"].is_file()
    assert result.validation_report["geometry_valid"] is True
    assert result.document_manifest["input_count"] == len(docs)
    assert result.document_manifest["selected_floor_plan"]["file"] == "01_ground_floor_plan.pdf"


def test_reconciled_pipeline_rejects_uncalibrated_plan_without_scale(tmp_path):
    uncal_pdf = SHEETS_DIR / "05_uncalibrated_cottage_plan.pdf"
    if not uncal_pdf.is_file():
        pytest.skip("Uncalibrated cottage PDF fixture not present")

    with pytest.raises(ScaleConfirmationError):
        asyncio.run(
            run_reconciled_reconstruction(
                project_id="test-proj-uncal",
                run_id="testrun_uncal",
                document_paths=[uncal_pdf],
                work_dir=tmp_path / "work_uncal",
                known_width=None,
                known_length=None,
                style="modern",
                num_floors=1,
            )
        )
