"""Phase 1: claim races, structured error codes and upload retries in worker.py."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import worker  # noqa: E402
from engine.errors import JOB_ERROR_CODES, JobError, classify_exception  # noqa: E402


class _Client:
    """Stands in for WorkerApiClient at the HTTP boundary."""

    def __init__(self, claim_error: Exception | None = None) -> None:
        self.worker_id = "test-worker"
        self.claim_error = claim_error
        self.progress: list[dict] = []
        self.claims = 0

    def claim_job(self, project_id, run_id):
        self.claims += 1
        if self.claim_error:
            raise self.claim_error
        return {"ok": True}

    def send_progress(self, project_id, run_id, **kwargs):
        self.progress.append(kwargs)


def test_lost_claim_race_skips_the_job_without_building(tmp_path, monkeypatch):
    built = []
    monkeypatch.setattr(worker, "run_reconciled_reconstruction", lambda **kw: built.append(kw))
    client = _Client(claim_error=JobError("LEASE_LOST", "POST claim returned HTTP 409: taken"))
    ok = asyncio.run(worker.process_one_job(client, {"projectId": "p-1", "files": []}, tmp_path))
    assert ok is False
    assert built == []
    assert client.progress == []  # never reports progress on a job it does not own


def test_http_409_on_claim_becomes_lease_lost(monkeypatch):
    api = worker.WorkerApiClient("http://127.0.0.1:1", "secret", "w")

    def boom(*_a, **_k):
        raise RuntimeError("POST /api/worker/jobs/p/claim returned HTTP 409: Another worker claimed this project first.")

    monkeypatch.setattr(api, "_claim", boom)
    with pytest.raises(JobError) as info:
        api.claim_job("p", "r")
    assert info.value.code == "LEASE_LOST"


def test_failure_reports_a_structured_code(tmp_path, monkeypatch):
    client = _Client()
    job = {"projectId": "p-2", "files": []}  # nothing to download
    ok = asyncio.run(worker.process_one_job(client, job, tmp_path))
    assert ok is False
    failed = [p for p in client.progress if p.get("status") == "failed"]
    assert failed and failed[-1]["error_code"] == "SOURCE_MISSING"


def test_upload_retries_transient_errors_then_gives_up(tmp_path, monkeypatch):
    target = tmp_path / "scene.glb"
    target.write_bytes(b"glTF")
    calls = []

    def flaky(url, path):
        calls.append(url)
        raise RuntimeError("Signed upload failed for scene.glb (503): busy")

    monkeypatch.setattr(worker, "_upload_signed_file_once", flaky)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    with pytest.raises(JobError) as info:
        worker._upload_signed_file("https://x.supabase.co/u", target)
    assert info.value.code == "UPLOAD_FAILED"
    assert len(calls) == worker.UPLOAD_ATTEMPTS


def test_upload_does_not_retry_a_conflict(tmp_path, monkeypatch):
    """409/400 from Storage means the object already exists: outputs are
    immutable, so retrying cannot help and must not overwrite."""
    target = tmp_path / "scene.glb"
    target.write_bytes(b"glTF")
    calls = []

    def conflict(url, path):
        calls.append(url)
        raise RuntimeError("Signed upload failed for scene.glb (409): The resource already exists")

    monkeypatch.setattr(worker, "_upload_signed_file_once", conflict)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    with pytest.raises(JobError):
        worker._upload_signed_file("https://x.supabase.co/u", target)
    assert len(calls) == 1


def test_legacy_exceptions_are_classified():
    class ScaleConfirmationError(RuntimeError):
        pass

    assert classify_exception(ScaleConfirmationError("x")) == "SCALE_UNCONFIRMED"
    assert classify_exception(RuntimeError("Generated 3D scene failed geometry validation: y")) == "GEOMETRY_INVALID"
    assert classify_exception(KeyError("boom")) == "INTERNAL"
    assert set(JOB_ERROR_CODES) >= {"LEASE_LOST", "UPLOAD_FAILED", "INTERNAL"}


def test_error_codes_match_the_website_list():
    """The portal and the worker must agree on every code."""
    ts = Path(__file__).resolve().parents[3] / "src" / "lib" / "jobErrors.ts"
    if not ts.is_file():
        pytest.skip("WorldSmith checkout not beside propertyai")
    import re

    website_codes = set(re.findall(r"^\s{2}([A-Z_]+): \{ retryable", ts.read_text(encoding="utf-8"), re.M))
    assert website_codes == set(JOB_ERROR_CODES)
