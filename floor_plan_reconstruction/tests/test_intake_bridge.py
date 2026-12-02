"""Intake bridge: signed pull, idempotent import, review gating and errors.

The portal is stubbed at the HTTP boundary (`_portal_get` / `_download`) so the
router's own logic runs unchanged.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import intake  # noqa: E402

SECRET = "unit-test-secret-not-real"
PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _payload(project_id: str, approved: bool, files=None, name="CLAUDE INTEGRATION TEST 001"):
    return {
        "version": 2,
        "requestId": project_id,
        "projectId": project_id,
        "submittedAt": "2026-12-01T17:30:00Z",
        "portal": "crestionlabs",
        "client": {"id": "owner-1", "email": "client@example.com", "firstName": "Test", "lastName": "Client"},
        "company": {"id": "co-1", "name": "EnKrypto", "website": "", "details": ""},
        "project": {"id": project_id, "name": name, "type": "Residential", "developer": "EnKrypto"},
        "files": files
        if files is not None
        else [
            {
                "id": "file-1",
                "name": "ground_floor_plan.pdf",
                "category": "floor_plans",
                "kind": "plan",
                "mimeType": "application/pdf",
                "sizeBytes": len(PDF_BYTES),
                "storagePath": f"{project_id}/floor_plans/ground_floor_plan.pdf",
                "signedUrl": "https://example.supabase.co/storage/v1/object/sign/project-files/x?token=t",
            }
        ],
        "review": {
            "workflowState": "APPROVED_FOR_PROCESSING" if approved else "PENDING_REVIEW",
            "label": "Approved (Worker Queue)" if approved else "Pending Review",
            "approved": approved,
        },
    }


@pytest.fixture()
def harness(tmp_path, monkeypatch):
    monkeypatch.setenv("PRODUCTION_BACKEND_SECRET", SECRET)
    monkeypatch.setenv("CRESTION_PORTAL_URL", "http://127.0.0.1:3009")
    # These tests cover the retired Build/Deliver path itself, so they opt back
    # in; test_intake_build_is_retired_by_default covers the default.
    monkeypatch.setenv("INTAKE_BUILD_ENABLED", "1")
    state = {"queue": {"ok": True, "count": 0, "requests": [], "skipped": []}, "downloads": 0, "builds": []}

    def fake_download(url, target):
        state["downloads"] += 1
        Path(target).write_bytes(PDF_BYTES)
        return {"size_bytes": len(PDF_BYTES), "sha256": hashlib.sha256(PDF_BYTES).hexdigest()}

    def fake_portal_get(url, secret):
        assert secret == SECRET
        state["last_url"] = url
        if isinstance(state["queue"], Exception):
            raise state["queue"]
        return state["queue"]

    async def fake_start_build(background_tasks, **kwargs):
        state["builds"].append(kwargs)
        return {"job_id": "job-1"}

    monkeypatch.setattr(intake, "_download", fake_download)
    monkeypatch.setattr(intake, "_portal_get", fake_portal_get)
    app = FastAPI()
    app.include_router(
        intake.build_intake_router(
            data_dir=tmp_path, start_build=fake_start_build, valid_styles=("modern",), get_job=lambda _id: None
        )
    )
    return TestClient(app), state


def test_pull_imports_pending_submission_without_approving_it(harness):
    client, state = harness
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", approved=False)], "skipped": []}

    result = client.post("/intake/requests/pull").json()
    assert result["stored"] == 1 and result["awaiting_review"] == 1 and result["approved"] == 0
    assert state["last_url"] == "http://127.0.0.1:3009/api/production/queue"

    listing = client.get("/intake/requests").json()
    assert listing["total"] == 1
    summary = listing["requests"][0]
    assert summary["project_name"] == "CLAUDE INTEGRATION TEST 001"
    assert summary["client"] == {"email": "client@example.com", "name": "Test Client"}
    assert summary["company_name"] == "EnKrypto"
    assert summary["submitted_at"] == "2026-12-01T17:30:00Z"
    assert summary["status"] == "new"
    assert summary["review"]["approved"] is False
    assert summary["review"]["workflowState"] == "PENDING_REVIEW"

    detail = client.get(f"/intake/requests/{summary['request_id']}").json()
    pdf = detail["files"][0]
    assert pdf["name"] == "ground_floor_plan.pdf" and pdf["stored"] is True
    download = client.get(pdf["url"])
    assert download.status_code == 200
    assert download.content == PDF_BYTES
    assert "ground_floor_plan.pdf" in download.headers.get("content-disposition", "")


def test_second_pull_does_not_duplicate_or_redownload(harness):
    client, state = harness
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", approved=False)], "skipped": []}
    client.post("/intake/requests/pull")
    second = client.post("/intake/requests/pull").json()
    assert second["stored"] == 0 and second["already_present"] == 1
    assert client.get("/intake/requests").json()["total"] == 1
    assert state["downloads"] == 1


def test_build_is_refused_until_the_portal_reports_approval(harness):
    client, state = harness
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", approved=False)], "skipped": []}
    client.post("/intake/requests/pull")
    request_id = client.get("/intake/requests").json()["requests"][0]["request_id"]

    refused = client.post(f"/intake/requests/{request_id}/build", json={})
    assert refused.status_code == 403
    assert state["builds"] == []

    # The founder approves on the portal; the next pull refreshes the same record.
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", approved=True)], "skipped": []}
    refreshed = client.post("/intake/requests/pull").json()
    assert refreshed["already_present"] == 1 and refreshed["approved"] == 1
    assert client.get("/intake/requests").json()["total"] == 1

    accepted = client.post(f"/intake/requests/{request_id}/build", json={})
    assert accepted.status_code == 200, accepted.text
    assert len(state["builds"]) == 1


def test_records_without_a_review_state_cannot_be_built(harness):
    client, state = harness
    payload = _payload("p-legacy", approved=True)
    payload.pop("review")
    state["queue"] = {"ok": True, "count": 1, "requests": [payload], "skipped": []}
    client.post("/intake/requests/pull")
    request_id = client.get("/intake/requests").json()["requests"][0]["request_id"]
    assert client.post(f"/intake/requests/{request_id}/build", json={}).status_code == 403


def test_refresh_adds_new_documents_and_retries_failed_ones(harness):
    client, state = harness
    files = _payload("p-1", approved=False)["files"]
    missing_link = dict(files[0], id="file-2", name="first_floor_plan.pdf", signedUrl="")
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", False, files=[files[0], missing_link])], "skipped": []}
    client.post("/intake/requests/pull")
    request_id = client.get("/intake/requests").json()["requests"][0]["request_id"]
    first = client.get(f"/intake/requests/{request_id}").json()
    assert [f["stored"] for f in first["files"]] == [True, False]

    fixed = dict(missing_link, signedUrl=files[0]["signedUrl"])
    extra = dict(files[0], id="file-3", name="elevations.pdf", kind="file", category="elevations")
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", False, files=[files[0], fixed, extra])], "skipped": []}
    client.post("/intake/requests/pull")
    second = client.get(f"/intake/requests/{request_id}").json()
    assert [f["name"] for f in second["files"]] == ["ground_floor_plan.pdf", "first_floor_plan.pdf", "elevations.pdf"]
    assert all(f["stored"] for f in second["files"])
    assert second["files"][1]["file_id"] == first["files"][1]["file_id"]
    assert client.get("/intake/requests").json()["total"] == 1


def test_portal_refusal_is_reported_as_bad_gateway_with_the_portal_message(harness):
    client, state = harness
    body = json.dumps({"message": "Intake signing isn't configured on the portal."}).encode()
    state["queue"] = HTTPError("http://127.0.0.1:3009/api/production/queue", 503, "x", {}, io.BytesIO(body))
    response = client.post("/intake/requests/pull")
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "(503)" in detail and "Intake signing isn't configured" in detail and "127.0.0.1:3009" in detail
    assert SECRET not in detail


def test_pull_requires_configuration(harness, monkeypatch):
    client, _ = harness
    monkeypatch.delenv("CRESTION_PORTAL_URL")
    assert client.post("/intake/requests/pull").status_code == 503
    monkeypatch.setenv("CRESTION_PORTAL_URL", "http://127.0.0.1:3009")
    monkeypatch.delenv("PRODUCTION_BACKEND_SECRET")
    assert client.post("/intake/requests/pull").status_code == 503


def test_pull_signature_includes_timestamp_and_nonce(monkeypatch):
    """The signed GET must match the portal's canonical string exactly."""
    captured = {}

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout):
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        return FakeResponse(b'{"ok": true, "count": 0, "requests": []}')

    monkeypatch.setattr(intake, "urlopen", fake_urlopen)
    intake._portal_get("http://127.0.0.1:3009/api/production/queue", SECRET)
    headers = captured["headers"]
    nonce = headers["x-crestion-nonce"]
    timestamp = headers["x-crestion-timestamp"]
    assert 8 <= len(nonce) <= 128
    canonical = "\n".join(("GET", "/api/production/queue", timestamp, nonce))
    expected = hmac.new(SECRET.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    assert headers["x-crestion-signature"] == f"sha256={expected}"


def test_delivery_envelope_matches_portal_vector(monkeypatch):
    """Same vector as tests/workerSignature.test.mjs in the platform repo."""
    monkeypatch.setattr(intake.time, "time", lambda: 1796145748.0)
    monkeypatch.setattr(intake.uuid, "uuid4", lambda: type("U", (), {"hex": "fedcba9876543210"})())
    headers = intake._signed_headers(
        "POST", "http://127.0.0.1:3100/api/worker/jobs/p1/claim", "test-secret-not-real", b'{"a":1}'
    )
    assert headers["X-Crestion-Timestamp"] == "1796145748000"
    assert headers["X-Crestion-Signature"] == (
        "sha256=a63472eb887e9ca923f9e2a83eb7d24bc93e75bcb4086aedd689b6a70626667c"
    )


def test_auto_sync_imports_submissions_and_approvals_without_a_manual_pull(harness, monkeypatch):
    """The engine fetches the portal queue by itself once it starts."""
    import time as _time

    client, state = harness
    monkeypatch.setenv("INTAKE_AUTO_SYNC_SECONDS", "1")
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-auto", approved=False)], "skipped": []}
    with client:  # runs the router's startup hook, which starts the timer
        deadline = _time.time() + 5
        while _time.time() < deadline and client.get("/intake/requests").json()["total"] == 0:
            _time.sleep(0.1)
        listed = client.get("/intake/requests").json()["requests"]
        assert [item["project_id"] for item in listed] == ["p-auto"]
        assert listed[0]["review"]["approved"] is False

        # The founder approves on the portal; the next automatic pull carries it.
        state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-auto", approved=True)], "skipped": []}
        deadline = _time.time() + 5
        while _time.time() < deadline and not client.get("/intake/requests").json()["requests"][0]["review"]["approved"]:
            _time.sleep(0.1)
        assert client.get("/intake/requests").json()["requests"][0]["review"]["approved"] is True
        assert client.get("/intake/requests").json()["total"] == 1

        status = client.get("/intake/sync").json()
        assert status["auto"] is True and status["interval_seconds"] == 1
        assert status["last_success_at"] and status["last_error"] is None
        assert SECRET not in json.dumps(status)


def test_auto_sync_stays_off_without_configuration(harness, monkeypatch):
    client, _ = harness
    monkeypatch.delenv("CRESTION_PORTAL_URL")
    with client:
        assert client.get("/intake/sync").json()["auto"] is False


def test_auto_sync_records_a_portal_failure_and_keeps_running(harness, monkeypatch):
    import time as _time

    client, state = harness
    monkeypatch.setenv("INTAKE_AUTO_SYNC_SECONDS", "1")
    state["queue"] = HTTPError("http://127.0.0.1:3009/api/production/queue", 403, "x", {}, io.BytesIO(b'{"message":"bad signature"}'))
    with client:
        deadline = _time.time() + 5
        while _time.time() < deadline and not client.get("/intake/sync").json()["last_error"]:
            _time.sleep(0.1)
        assert "403" in client.get("/intake/sync").json()["last_error"]
        state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-later", approved=False)], "skipped": []}
        deadline = _time.time() + 5
        while _time.time() < deadline and client.get("/intake/requests").json()["total"] == 0:
            _time.sleep(0.1)
        assert client.get("/intake/requests").json()["total"] == 1
        assert client.get("/intake/sync").json()["last_error"] is None


def test_intake_build_is_retired_by_default(harness, monkeypatch):
    """Phase 1: the worker queue is the only build trigger. Without the
    rollback flag the engine refuses Build and Deliver even for approved work."""
    client, state = harness
    monkeypatch.delenv("INTAKE_BUILD_ENABLED", raising=False)
    state["queue"] = {"ok": True, "count": 1, "requests": [_payload("p-1", approved=True)], "skipped": []}
    client.post("/intake/requests/pull")
    request_id = client.get("/intake/requests").json()["requests"][0]["request_id"]
    assert client.post(f"/intake/requests/{request_id}/build", json={}).status_code == 410
    assert client.post(f"/intake/requests/{request_id}/deliver").status_code == 410
    assert state["builds"] == []
