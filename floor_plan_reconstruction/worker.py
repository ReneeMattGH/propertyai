"""Creston Labs Authenticated Local PropertyAI Worker.

Polls WorldSmith (/api/worker/*) strictly for projects that founders have
manually approved in /ops, downloads architectural source PDFs/drawings, runs
``reconciled_pipeline.run_reconciled_reconstruction``, uploads generated GLB
and JSON assets directly to Supabase Storage via signed PUT URLs (working cleanly
behind NAT without inbound ports or Vercel localhost callbacks), and stages the
project in ``INTERNAL_REVIEW`` for founder quality inspection.

Usage:
  gpu_venv\\Scripts\\python.exe worker.py --once
  gpu_venv\\Scripts\\python.exe worker.py --poll --interval 10
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import mimetypes
import os
import re
import socket
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from building_pipeline import run_building_reconstruction
from engine.errors import JobError, classify_exception
from finishes import resolve_finish
from reconciled_pipeline import ScaleConfirmationError, run_reconciled_reconstruction

MAX_SOURCE_BYTES = 25 * 1024 * 1024
ALLOWED_HOST_SUFFIX = ".supabase.co"

CONTENT_TYPES = {
    ".glb": "model/gltf-binary",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".pdf": "application/pdf",
}


def load_dotenv_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


class WorkerApiClient:
    def __init__(self, portal_url: str, secret: str, worker_id: str) -> None:
        self.portal_url = portal_url.rstrip("/")
        self.secret = secret
        self.worker_id = worker_id

    def _signed_headers(self, method: str, path: str, body: bytes) -> Dict[str, str]:
        timestamp = str(int(time.time() * 1000))
        nonce = uuid.uuid4().hex
        lines = [method.upper(), path, timestamp, nonce]
        if method.upper() not in ("GET", "HEAD", "DELETE"):
            lines.append(hashlib.sha256(body).hexdigest())
        canonical = "\n".join(lines)
        sig = hmac.new(self.secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        return {
            "User-Agent": "crestion-propertyai-worker/2",
            "Content-Type": "application/json",
            "X-Crestion-Timestamp": timestamp,
            "X-Crestion-Nonce": nonce,
            "X-Crestion-Signature": f"sha256={sig}",
        }

    def request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: int = 30,
    ) -> Dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers = self._signed_headers(method, path, body)
        req = Request(
            f"{self.portal_url}{path}",
            data=body if method.upper() not in ("GET", "HEAD") else None,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:400]
            raise RuntimeError(f"{method} {path} returned HTTP {exc.code}: {detail}") from exc

    def list_jobs(self) -> List[Dict[str, Any]]:
        res = self.request_json("GET", "/api/worker/jobs", timeout=30)
        return list(res.get("jobs") or [])

    def claim_job(self, project_id: str, run_id: str) -> Dict[str, Any]:
        """Atomic on the server (compare-and-set). HTTP 409 means another worker
        won the race or the retry limit is spent: raise LEASE_LOST so the caller
        skips the project instead of building it twice."""
        try:
            return self._claim(project_id, run_id)
        except RuntimeError as exc:
            if "HTTP 409" in str(exc):
                raise JobError("LEASE_LOST", str(exc)) from exc
            raise

    def _claim(self, project_id: str, run_id: str) -> Dict[str, Any]:
        return self.request_json(
            "POST",
            f"/api/worker/jobs/{project_id}/claim",
            {"workerId": self.worker_id, "runId": run_id, "leaseSeconds": 900},
        )

    def send_progress(
        self,
        project_id: str,
        run_id: str,
        *,
        status: str = "processing",
        stage: str = "PROCESSING",
        stage_label: str = "Processing",
        progress: float = 25.0,
        message: Optional[str] = None,
        error: Optional[str] = None,
        error_code: Optional[str] = None,
        logs: Optional[List[str]] = None,
        proposal: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.request_json(
            "POST",
            f"/api/worker/jobs/{project_id}/progress",
            {
                "workerId": self.worker_id,
                "runId": run_id,
                "status": status,
                "stage": stage,
                "stageLabel": stage_label,
                "progress": progress,
                "message": message,
                "error": error,
                "errorCode": error_code,
                "logs": logs or [],
                "proposal": proposal or None,
            },
        )

    def get_upload_urls(self, project_id: str, run_id: str, filenames: List[str]) -> Dict[str, Dict[str, Any]]:
        res = self.request_json(
            "POST",
            f"/api/worker/jobs/{project_id}/upload-urls",
            {"runId": run_id, "files": filenames},
            timeout=30,
        )
        return dict(res.get("uploads") or {})

    def complete_job(
        self,
        project_id: str,
        run_id: str,
        asset_manifest: Dict[str, Any],
        validation_report: Dict[str, Any],
        glb_size_bytes: int,
        logs: List[str],
    ) -> Dict[str, Any]:
        return self.request_json(
            "POST",
            f"/api/worker/jobs/{project_id}/complete",
            {
                "workerId": self.worker_id,
                "runId": run_id,
                "assetManifest": asset_manifest,
                "validationReport": validation_report,
                "glbSizeBytes": glb_size_bytes,
                "logs": logs[-20:],
            },
            timeout=60,
        )


def _check_storage_url(url: str) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    configured = [
        h.strip().lower()
        for h in os.environ.get("INTAKE_ALLOWED_HOSTS", "").split(",")
        if h.strip()
    ]
    allowed = [ALLOWED_HOST_SUFFIX, *configured]
    if not any(host == entry or host.endswith(entry.lstrip(".")) for entry in allowed):
        raise ValueError(f"Refusing untrusted download host: {host}")
    if parts.scheme != "https" and host not in configured:
        raise ValueError("Download URL must use HTTPS.")


def _download_file(url: str, target: Path) -> int:
    _check_storage_url(url)
    target.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    req = Request(url, headers={"User-Agent": "crestion-propertyai-worker/2"})
    with urlopen(req, timeout=45) as resp:
        with open(target, "wb") as handle:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SOURCE_BYTES:
                    raise ValueError(f"{target.name} exceeds {MAX_SOURCE_BYTES} byte limit.")
                handle.write(chunk)
    if total == 0:
        raise ValueError(f"Downloaded file {target.name} is empty.")
    return total


UPLOAD_ATTEMPTS = 3


def _upload_signed_file(signed_url: str, file_path: Path) -> None:
    """PUT one output, retrying transient failures (3 attempts, backoff).

    Outputs are immutable: every run writes under its own run id, and the
    upload no longer sends x-upsert, so Storage refuses to overwrite an object
    that already exists instead of silently replacing a published file.
    """
    last: Optional[BaseException] = None
    for attempt in range(1, UPLOAD_ATTEMPTS + 1):
        try:
            _upload_signed_file_once(signed_url, file_path)
            return
        except RuntimeError as exc:
            last = exc
            # 4xx other than 408/429 will not fix itself; do not hammer Storage.
            match = re.search(r"\((\d{3})\)", str(exc))
            status = int(match.group(1)) if match else 0
            if 400 <= status < 500 and status not in (408, 429):
                break
            if attempt < UPLOAD_ATTEMPTS:
                time.sleep(2 ** attempt)
        except OSError as exc:  # network reset, timeout
            last = exc
            if attempt < UPLOAD_ATTEMPTS:
                time.sleep(2 ** attempt)
    raise JobError("UPLOAD_FAILED", f"Upload of {file_path.name} failed: {last}")


def _upload_signed_file_once(signed_url: str, file_path: Path) -> None:
    data = file_path.read_bytes()
    ctype = CONTENT_TYPES.get(file_path.suffix.lower()) or mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    req = Request(
        signed_url,
        data=data,
        headers={
            "Content-Type": ctype,
            "User-Agent": "crestion-propertyai-worker/2",
        },
        method="PUT",
    )
    try:
        with urlopen(req, timeout=120) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"Signed upload failed with HTTP {resp.status} for {file_path.name}")
    except HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"Signed upload failed for {file_path.name} ({exc.code}): {detail}") from exc


async def process_one_job(client: WorkerApiClient, job_payload: Dict[str, Any], work_root: Path) -> bool:
    project = job_payload.get("project") or {}
    ops = job_payload.get("ops") or {}
    project_id = str(job_payload.get("projectId") or project.get("id") or "").strip()
    if not project_id:
        raise RuntimeError("Job payload missing projectId")

    run_id = uuid.uuid4().hex
    print(f"[worker] Claiming project {project_id} ({project.get('name')}) as run {run_id[:8]}...")
    try:
        client.claim_job(project_id, run_id)
    except JobError as exc:
        # Lost the race or out of attempts: someone else owns it, or a human
        # must re-approve. Never build an unclaimed job.
        print(f"[worker] Skipping {project_id}: {exc.code}: {exc}")
        return False

    run_dir = work_root / project_id / run_id
    inputs_dir = run_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    try:
        client.send_progress(
            project_id,
            run_id,
            stage="DOWNLOADING_DOCUMENTS",
            stage_label="Downloading architectural PDFs",
            progress=12.0,
            message="Fetching approved documents via short-lived signed URLs",
        )

        downloaded_paths: List[Path] = []
        for idx, file_entry in enumerate(job_payload.get("files") or []):
            name = Path(str(file_entry.get("name") or f"doc_{idx}.bin")).name
            safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", name)
            target = inputs_dir / f"{idx:02d}_{safe_name}"
            signed_url = str(file_entry.get("signedUrl") or "")
            if not signed_url:
                continue
            size = _download_file(signed_url, target)
            downloaded_paths.append(target)
            print(f"[worker]   downloaded {target.name} ({size} bytes)")

        if not downloaded_paths:
            raise JobError("SOURCE_MISSING", "No source files could be downloaded for this project.")

        def on_progress(stage: str, label: str, pct: float, msg: str) -> None:
            try:
                client.send_progress(
                    project_id,
                    run_id,
                    stage=stage,
                    stage_label=label,
                    progress=pct,
                    message=msg,
                )
            except Exception as exc:
                print(f"[worker]   progress heartbeat warning: {exc}")

        width = ops.get("approvedWidthMeters") or project.get("planWidthMeters")
        length = ops.get("approvedLengthMeters") or project.get("planLengthMeters")
        style = str(ops.get("approvedFurnishingStyle") or project.get("furnishingStyle") or "modern")
        floors = int(ops.get("approvedNumFloors") or project.get("floors") or 1)
        floor_to_floor = (
            ops.get("approvedFloorToFloorMeters")
            or project.get("floorToFloorMeters")
            or (os.environ.get("DEFAULT_FLOOR_TO_FLOOR_M") or "").strip()
            or None
        )
        finish_selection = ops.get("approvedFinishPreset") or None
        variant = int(ops.get("furnishingVariant") or project.get("furnishingVariant") or 0)
        try:
            finish = resolve_finish(
                finish_selection, fallback_style=style, fallback_variant=variant
            )
        except ValueError as exc:
            raise RuntimeError(f"Finish selection is not supported by the engine: {exc}") from exc
        style = finish["style"]
        variant = finish["variant"]
        finish_preset = (
            {**finish, "id": finish["id"] or f"style:{finish['style']}"}
            if finish.get("source") != "style_default"
            else None
        )
        print(f"[worker] Finish: {finish.get('id') or finish['style']} (variant {variant}).")

        if floors > 1:
            print(f"[worker] Reconstructing {floors} storey(s) for {project_id}.")
            result = await run_building_reconstruction(
                project_id=project_id,
                run_id=run_id,
                document_paths=downloaded_paths,
                work_dir=run_dir,
                known_width=float(width) if width else None,
                known_length=float(length) if length else None,
                style=style,
                num_floors=floors,
                floor_to_floor_m=float(floor_to_floor) if floor_to_floor else None,
                variant=variant,
                finish_preset=finish_preset if isinstance(finish_preset, dict) else None,
                progress_cb=on_progress,
            )
        else:
            result = await run_reconciled_reconstruction(
                project_id=project_id,
                run_id=run_id,
                document_paths=downloaded_paths,
                work_dir=run_dir,
                known_width=float(width) if width else None,
                known_length=float(length) if length else None,
                style=style,
                num_floors=floors,
                progress_cb=on_progress,
            )

        report = result.validation_report or {}
        if report.get("geometry_valid") is not True:
            # Never upload or stage a scene that failed its final validation;
            # the run is reported as failed and only founder re-approval
            # queues it again.
            problems = "; ".join(str(item) for item in (report.get("errors") or [])[:5])
            raise JobError(
                "GEOMETRY_INVALID",
                "Scene validation failed; nothing was uploaded: "
                + (problems or "the validation report did not mark the geometry valid"),
            )

        filenames = sorted(result.assets.keys())
        client.send_progress(
            project_id,
            run_id,
            stage="UPLOADING_ASSETS",
            stage_label="Uploading GLB & validation artifacts",
            progress=92.0,
            message=f"Uploading {len(filenames)} files directly to Supabase Storage",
        )
        uploads = client.get_upload_urls(project_id, run_id, filenames)

        uploaded_paths: Dict[str, str] = {}
        for fname in filenames:
            info = uploads.get(fname)
            if not info or not info.get("signedUrl"):
                raise JobError("UPLOAD_FAILED", f"Portal did not return a signed upload URL for {fname}")
            _upload_signed_file(str(info["signedUrl"]), result.assets[fname])
            uploaded_paths[fname] = str(info["path"])
            print(f"[worker]   uploaded {fname} -> {uploaded_paths[fname]}")

        manifest_payload = {
            "runId": run_id,
            "workerId": client.worker_id,
            "glbPath": uploaded_paths["scene.glb"],
            "collisionPath": uploaded_paths["collision.json"],
            "roomGraphPath": uploaded_paths.get("room_graph.json"),
            "houseModelPath": uploaded_paths.get("house_model.json"),
            "furniturePath": uploaded_paths.get("furniture.json"),
            "metadataPath": uploaded_paths.get("metadata.json"),
            "validationReportPath": uploaded_paths.get("validation_report.json"),
            "documentManifestPath": uploaded_paths.get("document_manifest.json"),
            "floorPlanDebugPath": uploaded_paths.get("floor_plan_debug.png"),
        }

        glb_bytes = result.assets["scene.glb"].stat().st_size
        client.complete_job(
            project_id,
            run_id,
            manifest_payload,
            result.validation_report,
            glb_bytes,
            result.logs,
        )
        print(f"[worker] Completed {project_id}; staged for founder QA inspection in /ops.")
        return True
    except ScaleConfirmationError as exc:
        print(f"[worker] Scale confirmation required for {project_id}: {exc}")
        client.send_progress(
            project_id,
            run_id,
            status="needs_scale_confirmation",
            stage="NEEDS_SCALE_CONFIRMATION",
            stage_label="Scale confirmation required in /ops",
            progress=40.0,
            error=str(exc),
            error_code="SCALE_UNCONFIRMED",
            proposal=getattr(exc, "proposal", None),
        )
        return False
    except Exception as exc:
        code = classify_exception(exc)
        print(f"[worker] Project {project_id} failed ({code}): {exc}")
        try:
            client.send_progress(
                project_id,
                run_id,
                status="failed",
                stage="FAILED",
                stage_label="Reconstruction failed",
                progress=0.0,
                error=str(exc),
                error_code=code,
            )
        except Exception as inner:
            print(f"[worker] Failed to report error to portal: {inner}")
        return False


def _job_project_id(job: Dict[str, Any]) -> str:
    return str(job.get("projectId") or (job.get("project") or {}).get("id") or "").strip()


async def run_once(
    client: WorkerApiClient, work_root: Path, only_project: Optional[str] = None
) -> Dict[str, int]:
    jobs = client.list_jobs()
    if only_project:
        # Leave every other approved project in the queue untouched.
        jobs = [job for job in jobs if _job_project_id(job) == only_project]
    if not jobs:
        print("[worker] No founder-approved jobs in queue.")
        return {"found": 0, "succeeded": 0, "failed": 0}
    print(f"[worker] Found {len(jobs)} approved job(s).")
    ok_count = 0
    fail_count = 0
    for job in jobs:
        if await process_one_job(client, job, work_root):
            ok_count += 1
        else:
            fail_count += 1
    return {"found": len(jobs), "succeeded": ok_count, "failed": fail_count}


def main() -> int:
    load_dotenv_file(BASE_DIR / ".env")
    load_dotenv_file(BASE_DIR.parents[1] / ".env.local")

    parser = argparse.ArgumentParser(description="Creston Labs PropertyAI local processing worker")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Process approved queue once and exit")
    mode.add_argument("--poll", action="store_true", help="Poll continuously for approved jobs")
    parser.add_argument("--interval", type=int, default=10, help="Poll interval seconds (default: 10)")
    parser.add_argument(
        "--portal-url",
        default=os.environ.get("CRESTION_PORTAL_URL") or "http://127.0.0.1:3000",
        help="WorldSmith base URL",
    )
    parser.add_argument(
        "--worker-id",
        default=os.environ.get("CRESTION_WORKER_ID") or f"laptop-{socket.gethostname()}",
        help="Identifier recorded on claimed runs",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Process only this approved project id and leave the rest queued",
    )
    args = parser.parse_args()

    secret = os.environ.get("PRODUCTION_BACKEND_SECRET", "").strip()
    if not secret:
        print("[worker] ERROR: PRODUCTION_BACKEND_SECRET is not set.", file=sys.stderr)
        return 1

    work_root = BASE_DIR / "data" / "worker_runs"
    work_root.mkdir(parents=True, exist_ok=True)
    client = WorkerApiClient(args.portal_url, secret, args.worker_id)

    if args.poll:
        print(f"[worker] Polling {args.portal_url} every {args.interval}s as '{args.worker_id}'...")
        while True:
            try:
                asyncio.run(run_once(client, work_root, args.project))
            except Exception as exc:
                print(f"[worker] Poll error: {exc}", file=sys.stderr)
            time.sleep(max(3, args.interval))
    else:
        summary = asyncio.run(run_once(client, work_root, args.project))
        return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
