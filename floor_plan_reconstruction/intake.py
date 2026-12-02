"""Crestion Labs intake bridge.

Receives signed project submissions from the client portal and stores the
submitted floor plan on this machine. The portal's storage links expire after
an hour, so a submission is only durable once its files have been copied here.

Endpoints:
  POST /intake/requests                     receive a signed portal submission
  POST /intake/requests/pull                fetch the portal queue now (also runs automatically)
  GET  /intake/sync                         when the portal queue was last fetched, and the result
  GET  /intake/requests                     list submissions, newest first
  GET  /intake/requests/{id}                one submission with its stored files
  GET  /intake/requests/{id}/files/{fid}    download a stored file
  POST /intake/requests/{id}/build          start a reconstruction from a stored plan
  POST /intake/requests/{id}/ignore         retire a submission without building it
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest, urlopen

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

MAX_FILE_BYTES = 15 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 12
# A delivery downloads the scene and its collision file from this machine, then
# stores both remotely before answering. Measured at 45s on a local run, so a
# shorter wait reports a portal that succeeded as a failure.
DELIVERY_TIMEOUT_S = 180
ALLOWED_HOST_SUFFIX = ".supabase.co"
PLAN_EXTENSIONS = {".png", ".jpg", ".jpeg", ".pdf"}
TERMINAL_BUILD_STATUSES = {"ignored"}

_LOCK = threading.RLock()
_log = logging.getLogger("crestion.intake")

# How often the engine fetches the portal's waiting queue by itself. Founders
# used to press "Pull from portal" after every submission and again after
# every approval; the same signed pull now runs on this interval. 0 turns it off.
DEFAULT_AUTO_SYNC_SECONDS = 20


def _auto_sync_seconds() -> int:
    raw = os.environ.get("INTAKE_AUTO_SYNC_SECONDS", "").strip()
    if not raw:
        return DEFAULT_AUTO_SYNC_SECONDS
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return DEFAULT_AUTO_SYNC_SECONDS



def _intake_build_enabled() -> bool:
    """Trigger path B (engine-side Build/Deliver) is retired in favour of the
    worker queue, which claims projects atomically. INTAKE_BUILD_ENABLED=1
    restores it (rollback only)."""
    return os.environ.get("INTAKE_BUILD_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def _require_intake_build_enabled() -> None:
    if not _intake_build_enabled():
        raise HTTPException(
            status_code=410,
            detail=(
                "Building from the intake list is retired. Approved projects are claimed "
                "and built by the worker (or the desktop admin app) through the job queue."
            ),
        )

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _secret() -> str:
    return os.environ.get("PRODUCTION_BACKEND_SECRET", "").strip()


def _verify_signature(raw: bytes, signature: Optional[str]) -> None:
    secret = _secret()
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="Intake is not configured. Set PRODUCTION_BACKEND_SECRET on the engine.",
        )
    if not signature or not signature.startswith("sha256="):
        raise HTTPException(status_code=401, detail="Submission is not signed.")
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature[len("sha256="):].strip().lower()):
        raise HTTPException(status_code=403, detail="Submission signature is not valid.")


def _read_store(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _write_store(path: Path, store: Dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _configured_hosts() -> List[str]:
    configured = os.environ.get("INTAKE_ALLOWED_HOSTS", "")
    return [host.strip().lower() for host in configured.split(",") if host.strip()]


def _check_url_host(url: str) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    configured = _configured_hosts()
    # The list is additive: portal storage is always reachable, and extra
    # entries only widen it for local testing.
    allowed = [ALLOWED_HOST_SUFFIX, *configured]
    if not any(host == entry or host.endswith(entry.lstrip(".")) for entry in allowed):
        raise ValueError("File links must point at an allowed storage host.")
    # Plain HTTP is only tolerated for a host named exactly in the allow list,
    # which is how a local engine and a local file server are tested together.
    if parts.scheme == "https" or host in configured:
        return
    raise ValueError("File links must use HTTPS.")


def _download(url: str, target: Path) -> Dict[str, Any]:
    _check_url_host(url)
    digest = hashlib.sha256()
    written = 0
    request = UrlRequest(url, headers={"User-Agent": "crestion-labs-intake/1"})
    with urlopen(request, timeout=DOWNLOAD_TIMEOUT_S) as response:
        with open(target, "wb") as handle:
            for chunk in iter(lambda: response.read(1024 * 256), b""):
                written += len(chunk)
                if written > MAX_FILE_BYTES:
                    raise ValueError("File is larger than the 15 MB reconstruction limit.")
                digest.update(chunk)
                handle.write(chunk)
    if written == 0:
        raise ValueError("Stored file is empty.")
    return {"size_bytes": written, "sha256": digest.hexdigest()}


def _signed_headers(method: str, url: str, secret: str, body: bytes = b"") -> Dict[str, str]:
    """
    The portal's signed envelope (src/lib/workerSignature.ts):
    METHOD, path, timestamp, single-use nonce, and for bodies the body's SHA-256.
    """
    timestamp = str(int(time.time() * 1000))
    nonce = uuid.uuid4().hex
    lines = [method.upper(), urlsplit(url).path, timestamp, nonce]
    if method.upper() not in ("GET", "HEAD", "DELETE"):
        lines.append(hashlib.sha256(body).hexdigest())
    signature = hmac.new(secret.encode(), "\n".join(lines).encode(), hashlib.sha256).hexdigest()
    return {
        "X-Crestion-Signature": f"sha256={signature}",
        "X-Crestion-Timestamp": timestamp,
        "X-Crestion-Nonce": nonce,
    }


def _portal_get(url: str, secret: str) -> Dict[str, Any]:
    """Signed read against the client portal, used to pull its waiting queue."""
    request = UrlRequest(
        url,
        headers={"User-Agent": "crestion-labs-intake/1", **_signed_headers("GET", url, secret)},
    )
    with urlopen(request, timeout=DELIVERY_TIMEOUT_S) as response:
        return json.loads(response.read().decode())


def build_intake_router(
    *,
    data_dir: Path,
    start_build: Callable[..., Awaitable[Dict[str, Any]]],
    valid_styles: tuple,
    get_job: Callable[[str], Optional[Dict[str, Any]]],
) -> APIRouter:
    intake_dir = data_dir / "intake"
    store_path = data_dir / "requests.json"
    router = APIRouter()

    def request_dir(request_id: str) -> Path:
        directory = intake_dir / request_id
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def file_view(request_id: str, entry: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "file_id": entry["file_id"],
            "name": entry["name"],
            "category": entry["category"],
            "kind": entry["kind"],
            "mime_type": entry["mime_type"],
            "size_bytes": entry["size_bytes"],
            "stored": entry["stored"],
            "stored_path": entry.get("stored_path"),
            "sha256": entry.get("sha256"),
            "error": entry.get("error"),
            "url": f"/intake/requests/{request_id}/files/{entry['file_id']}",
        }

    def summary(record: Dict[str, Any]) -> Dict[str, Any]:
        files = record.get("files", [])
        plans = [entry for entry in files if entry.get("kind") == "plan"]
        return {
            "request_id": record["request_id"],
            "project_id": record["project_id"],
            "received_at": record["received_at"],
            "updated_at": record["updated_at"],
            "status": record["status"],
            "project_name": record["project"].get("name", ""),
            "client": {
                "email": record["client"].get("email", ""),
                "name": " ".join(
                    part
                    for part in (
                        record["client"].get("firstName", ""),
                        record["client"].get("lastName", ""),
                    )
                    if part
                ).strip(),
            },
            "company_name": (record.get("company") or {}).get("name", ""),
            "submitted_at": record.get("submitted_at"),
            "review": _review_view(record),
            "plan_count": len(plans),
            "plans_ready": any(entry.get("stored") for entry in plans),
            "file_count": len(files),
            "build": record.get("build"),
            "delivery": record.get("delivery"),
            "issues": record.get("issues", []),
        }

    async def _store_file(target_dir: Path, incoming: Dict[str, Any], file_id: Optional[str] = None) -> Dict[str, Any]:
        name = str(incoming.get("name") or "unnamed")
        extension = Path(name).suffix.lower()
        entry: Dict[str, Any] = {
            "file_id": file_id or str(uuid.uuid4()),
            "portal_file_id": str(incoming.get("id") or "") or None,
            "storage_path": str(incoming.get("storagePath") or "") or None,
            "name": name,
            "category": str(incoming.get("category") or "other"),
            "kind": str(incoming.get("kind") or "file"),
            "mime_type": str(incoming.get("mimeType") or ""),
            "size_bytes": int(incoming.get("sizeBytes") or 0),
            "declared_sha256": str(incoming.get("sha256") or ""),
            "stored": False,
            "stored_path": None,
            "sha256": None,
            "error": None,
        }
        url = str(incoming.get("signedUrl") or "")
        if not url:
            entry["error"] = "No storage link was supplied."
            return entry
        target = target_dir / f"{entry['file_id']}{extension or '.bin'}"
        try:
            result = await run_in_threadpool(_download, url, target)
            entry["stored"] = True
            entry["stored_path"] = str(target)
            entry["sha256"] = result["sha256"]
            entry["size_bytes"] = result["size_bytes"]
        except Exception as exc:
            target.unlink(missing_ok=True)
            entry["error"] = str(exc)
        return entry

    def _issues_for(files: List[Dict[str, Any]]) -> List[str]:
        issues: List[str] = []
        for entry in files:
            if entry.get("error"):
                issues.append(f"{entry['name']}: {entry['error']}")
            elif entry.get("kind") == "plan" and entry.get("stored") and Path(entry["name"]).suffix.lower() not in PLAN_EXTENSIONS:
                issues.append(f"{entry['name']}: plan files must be PNG, JPG or PDF.")
        if not any(entry.get("kind") == "plan" and entry.get("stored") for entry in files):
            issues.append("No floor plan could be stored, so this submission cannot be built yet.")
        return issues

    def _file_key(entry: Dict[str, Any]) -> str:
        # The portal's file id is stable across pulls; older records only have a name.
        return str(entry.get("portal_file_id") or entry.get("id") or f"name:{entry.get('name')}")

    async def _refresh_submission(request_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        A second pull of the same project updates the record in place: the
        founder's latest review decision, the brief, and any document the
        client added or that failed to download last time. It never creates a
        second request for the same project.
        """
        with _LOCK:
            record = dict(_read_store(store_path).get(request_id) or {})
        if not record:
            raise HTTPException(status_code=404, detail="Submission not found.")
        files = list(record.get("files") or [])
        by_key = {_file_key(entry): index for index, entry in enumerate(files)}
        target_dir = request_dir(request_id)
        for incoming in payload.get("files") or []:
            key = _file_key({"portal_file_id": incoming.get("id"), "name": incoming.get("name")})
            index = by_key.get(key)
            if index is None and incoming.get("id"):
                # Legacy entries were keyed by name only.
                index = by_key.get(f"name:{incoming.get('name')}")
            if index is not None and files[index].get("stored"):
                files[index].setdefault("portal_file_id", incoming.get("id"))
                continue
            entry = await _store_file(target_dir, incoming, files[index]["file_id"] if index is not None else None)
            if index is None:
                files.append(entry)
                by_key[_file_key(entry)] = len(files) - 1
            else:
                files[index] = entry

        with _LOCK:
            store = _read_store(store_path)
            current = store.get(request_id) or record
            current["files"] = files
            current["issues"] = _issues_for(files)
            if payload.get("review") is not None:
                current["review"] = payload.get("review")
            for key, source in (("client", "client"), ("company", "company"), ("project", "project")):
                if payload.get(source) is not None:
                    current[key] = payload.get(source)
            current["submitted_at"] = payload.get("submittedAt") or current.get("submitted_at")
            current["updated_at"] = _now()
            store[request_id] = current
            _write_store(store_path, store)
        return current

    async def _store_submission(payload: Dict[str, Any]) -> Dict[str, Any]:
        project = payload.get("project") or {}
        project_id = str(project.get("id") or payload.get("requestId") or "").strip()
        if not project_id:
            raise HTTPException(status_code=400, detail="Submission has no project identifier.")

        with _LOCK:
            store = _read_store(store_path)
            existing = next(
                (
                    record
                    for record in store.values()
                    if record.get("project_id") == project_id and record.get("status") not in TERMINAL_BUILD_STATUSES
                ),
                None,
            )
        if existing:
            refreshed = await _refresh_submission(existing["request_id"], payload)
            return {"ok": True, "deduplicated": True, "request": summary(refreshed)}

        request_id = str(uuid.uuid4())
        target_dir = request_dir(request_id)
        files = [await _store_file(target_dir, incoming) for incoming in payload.get("files") or []]

        now = _now()
        record = {
            "request_id": request_id,
            "project_id": project_id,
            "portal": payload.get("portal", "crestionlabs"),
            "version": payload.get("version"),
            "submitted_at": payload.get("submittedAt"),
            "received_at": now,
            "updated_at": now,
            "status": "new",
            "client": payload.get("client") or {},
            "company": payload.get("company"),
            "project": project,
            "review": payload.get("review"),
            "files": files,
            "issues": _issues_for(files),
            "build": None,
        }
        with _LOCK:
            store = _read_store(store_path)
            # Two concurrent pulls can both miss the check above; the second
            # one to land must not add a duplicate.
            clash = next(
                (
                    item
                    for item in store.values()
                    if item.get("project_id") == project_id and item.get("status") not in TERMINAL_BUILD_STATUSES
                ),
                None,
            )
            if clash:
                return {"ok": True, "deduplicated": True, "request": summary(clash)}
            store[request_id] = record
            _write_store(store_path, store)
        return {"ok": True, "deduplicated": False, "request": summary(record)}

    @router.post("/intake/requests")
    async def receive_request(background_tasks: BackgroundTasks, request: Request):
        raw = await request.body()
        _verify_signature(raw, request.headers.get("x-crestion-signature"))
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="Submission body is not JSON.") from exc
        return await _store_submission(payload)

    sync_state: Dict[str, Any] = {
        "auto": False,
        "interval_seconds": _auto_sync_seconds(),
        "last_attempt_at": None,
        "last_success_at": None,
        "last_result": None,
        "last_error": None,
    }
    pull_lock = asyncio.Lock()

    async def pull_once() -> Dict[str, Any]:
        """
        Pull leg of the bridge. A deployed portal cannot reach an engine sitting
        on a laptop, so the engine asks for the waiting queue instead and the
        submissions land here exactly as a push would have left them. Runs on a
        timer (see _auto_sync_loop) and on demand; both share one lock so two
        pulls never download the same drawing at once.
        """
        portal = os.environ.get("CRESTION_PORTAL_URL", "").strip().rstrip("/")
        if not portal:
            raise HTTPException(
                status_code=503,
                detail="The client portal isn't configured. Set CRESTION_PORTAL_URL on the engine.",
            )
        secret = _secret()
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="Set PRODUCTION_BACKEND_SECRET on the engine to sign the queue request.",
            )

        async with pull_lock:
            sync_state["last_attempt_at"] = _now()
            try:
                result = await _pull_from(portal, secret)
            except HTTPException as exc:
                sync_state["last_error"] = str(exc.detail)
                raise
            sync_state["last_success_at"] = _now()
            sync_state["last_result"] = result
            sync_state["last_error"] = None
            return result

    async def _pull_from(portal: str, secret: str) -> Dict[str, Any]:
        portal_host = urlsplit(portal).netloc or portal
        try:
            queue = await run_in_threadpool(_portal_get, f"{portal}/api/production/queue", secret)
        except HTTPError as exc:
            # The engine is a gateway here: whatever the portal answered, this
            # call failed upstream, so it is reported as 502 with the portal's
            # own status and message carried through.
            detail = exc.read().decode(errors="replace")[:300]
            try:
                message = json.loads(detail).get("message", detail)
            except json.JSONDecodeError:
                message = detail or str(exc)
            hint = ""
            if exc.code == 503:
                hint = (
                    f" The portal at {portal_host} is missing configuration; fix it there, or point "
                    "CRESTION_PORTAL_URL on the engine at a portal that has it."
                )
            elif exc.code in (401, 403):
                hint = " Check that PRODUCTION_BACKEND_SECRET is identical on the engine and the portal, and that both clocks are correct."
            raise HTTPException(
                status_code=502,
                detail=f"The portal at {portal_host} refused the queue request ({exc.code}): {message}{hint}",
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"The portal queue at {portal_host} could not be reached: {exc}",
            ) from exc

        stored = 0
        already_present = 0
        awaiting_review = 0
        approved = 0
        for payload in queue.get("requests") or []:
            result = await _store_submission(payload)
            if result.get("deduplicated"):
                already_present += 1
            else:
                stored += 1
            if (result["request"].get("review") or {}).get("approved"):
                approved += 1
            else:
                awaiting_review += 1

        return {
            "ok": True,
            "portal": portal_host,
            "queued": queue.get("count", 0),
            "stored": stored,
            "already_present": already_present,
            "awaiting_review": awaiting_review,
            "approved": approved,
            "unavailable": queue.get("skipped") or [],
        }

    async def _auto_sync_loop(interval: int) -> None:
        while True:
            try:
                result = await pull_once()
                if result.get("stored"):
                    _log.info("intake auto-sync stored %s new submission(s)", result["stored"])
            except HTTPException as exc:
                _log.warning("intake auto-sync failed: %s", exc.detail)
            except Exception as exc:  # never let the loop die on an unexpected error
                sync_state["last_error"] = str(exc)
                _log.exception("intake auto-sync crashed; retrying")
            await asyncio.sleep(interval)

    async def start_auto_sync() -> None:
        interval = _auto_sync_seconds()
        sync_state["interval_seconds"] = interval
        configured = bool(os.environ.get("CRESTION_PORTAL_URL", "").strip() and _secret())
        if interval <= 0 or not configured:
            sync_state["auto"] = False
            return
        sync_state["auto"] = True
        router.auto_sync_task = asyncio.create_task(_auto_sync_loop(interval))  # type: ignore[attr-defined]

    router.on_startup.append(start_auto_sync)
    router.pull_once = pull_once  # type: ignore[attr-defined]

    @router.post("/intake/requests/pull")
    async def pull_requests():
        """Fetch the portal queue now instead of waiting for the next automatic sync."""
        return await pull_once()

    @router.get("/intake/sync")
    async def sync_status():
        return dict(sync_state)

    @router.get("/intake/requests")
    async def list_requests(status: Optional[str] = None, project_id: Optional[str] = None, limit: int = 100):
        with _LOCK:
            store = _read_store(store_path)
        records = sorted(store.values(), key=lambda item: item.get("received_at", ""), reverse=True)
        if status:
            records = [record for record in records if record.get("status") == status]
        if project_id:
            records = [record for record in records if record.get("project_id") == project_id]
        counts: Dict[str, int] = {}
        for record in store.values():
            counts[record.get("status", "new")] = counts.get(record.get("status", "new"), 0) + 1
        return {
            "total": len(store),
            "counts": counts,
            "requests": [summary(record) for record in records[: max(1, min(limit, 200))]],
        }

    @router.get("/intake/requests/{request_id}")
    async def get_request(request_id: str):
        with _LOCK:
            record = _read_store(store_path).get(request_id)
        if not record:
            raise HTTPException(status_code=404, detail="Submission not found.")
        detail = summary(record)
        detail["files"] = [file_view(request_id, entry) for entry in record.get("files", [])]
        detail["project"] = record.get("project") or {}
        detail["company"] = record.get("company")
        detail["client"] = record.get("client") or {}
        detail["submitted_at"] = record.get("submitted_at")
        return detail

    @router.get("/intake/requests/{request_id}/files/{file_id}")
    async def get_file(request_id: str, file_id: str):
        if "/" in request_id or ".." in request_id or "/" in file_id or ".." in file_id:
            raise HTTPException(status_code=400, detail="Invalid file reference.")
        with _LOCK:
            record = _read_store(store_path).get(request_id)
        if not record:
            raise HTTPException(status_code=404, detail="Submission not found.")
        entry = next(
            (item for item in record.get("files", []) if item["file_id"] == file_id),
            None,
        )
        if not entry or not entry.get("stored") or not entry.get("stored_path"):
            raise HTTPException(status_code=404, detail="That file was not stored.")
        path = Path(entry["stored_path"])
        if not path.is_file():
            raise HTTPException(status_code=410, detail="The stored copy of that file is gone.")
        return FileResponse(path, filename=entry["name"], media_type=entry["mime_type"] or None)

    @router.post("/intake/requests/{request_id}/build")
    async def build_request(
        request_id: str,
        background_tasks: BackgroundTasks,
        body: Dict[str, Any] = Body(default={}),
    ):
        _require_intake_build_enabled()
        with _LOCK:
            store = _read_store(store_path)
            record = store.get(request_id)
        if not record:
            raise HTTPException(status_code=404, detail="Submission not found.")
        if record.get("status") == "building" and (record.get("build") or {}).get("job_id"):
            raise HTTPException(
                status_code=409,
                detail="This submission already has a reconstruction running.",
            )
        if not _review_view(record)["approved"]:
            # Only an explicit founder approval recorded on the portal may start
            # a reconstruction. Pulling again refreshes this from the portal.
            raise HTTPException(
                status_code=403,
                detail=(
                    "This project has not been approved for reconstruction. Approve it in the "
                    "admin dashboard; this page picks up the approval within a few seconds."
                ),
            )

        project = record.get("project") or {}
        plan = None
        for entry in record.get("files", []):
            if entry.get("kind") != "plan" or not entry.get("stored"):
                continue
            stored_path = Path(str(entry.get("stored_path") or ""))
            if stored_path.is_file() and stored_path.suffix.lower() in PLAN_EXTENSIONS:
                plan = entry
                break
        if not plan:
            raise HTTPException(
                status_code=422,
                detail="No stored floor plan is available. Re-submit the project from the portal.",
            )

        def chosen(key: str, fallback: Any) -> Any:
            value = body.get(key)
            return fallback if value in (None, "") else value

        style = _validated_pick(body.get("style"), project.get("furnishingStyle"), valid_styles)
        num_floors = max(1, min(5, int(chosen("num_floors", 1) or 1)))
        known_width = _dimension(chosen("known_width", project.get("planWidthMeters")))
        known_length = _dimension(chosen("known_length", project.get("planLengthMeters")))
        path = Path(plan["stored_path"])
        handle = open(path, "rb")
        try:
            job = await start_build(
                background_tasks,
                file_handle=handle,
                filename=plan["name"],
                project_name=str(project.get("name") or record["project_id"])[:120],
                style=style,
                num_floors=num_floors,
                known_width=known_width,
                known_length=known_length,
                property_id=record["project_id"],
            )
        finally:
            handle.close()

        with _LOCK:
            store = _read_store(store_path)
            current = store.get(request_id)
            if current:
                current["status"] = "building"
                current["updated_at"] = _now()
                current["build"] = {
                    "job_id": job.get("job_id") or job.get("id"),
                    "style": style,
                    "num_floors": num_floors,
                    "known_width_meters": known_width,
                    "known_length_meters": known_length,
                    "scale_verified": bool(known_width and known_length),
                    "started_at": _now(),
                }
                store[request_id] = current
                _write_store(store_path, store)
        return {"ok": True, "request": summary(current or record), "job": job}

    @router.post("/intake/requests/{request_id}/ignore")
    async def ignore_request(request_id: str):
        with _LOCK:
            store = _read_store(store_path)
            record = store.get(request_id)
            if not record:
                raise HTTPException(status_code=404, detail="Submission not found.")
            record["status"] = "ignored"
            record["updated_at"] = _now()
            store[request_id] = record
            _write_store(store_path, store)
        return {"ok": True, "request": summary(record)}

    @router.post("/intake/requests/{request_id}/deliver")
    async def deliver_request(request_id: str):
        _require_intake_build_enabled()
        portal = os.environ.get("CRESTION_PORTAL_URL", "").strip().rstrip("/")
        if not portal:
            raise HTTPException(
                status_code=503,
                detail="The client portal isn't configured. Set CRESTION_PORTAL_URL on the engine.",
            )
        secret = _secret()
        if not secret:
            raise HTTPException(status_code=503, detail="Set PRODUCTION_BACKEND_SECRET on the engine.")

        with _LOCK:
            record = _read_store(store_path).get(request_id)
        if not record:
            raise HTTPException(status_code=404, detail="Submission not found.")
        job_id = (record.get("build") or {}).get("job_id")
        if not job_id:
            raise HTTPException(status_code=422, detail="Nothing has been built for this submission yet.")
        job = get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="The reconstruction for this submission is gone.")

        payload = {
            "version": 1,
            "portal": "crestionlabs",
            "projectId": record["project_id"],
            "requestId": request_id,
            "jobId": job_id,
            "engineStatus": job.get("status"),
            "stage": job.get("stage_label"),
            "error": job.get("error"),
            "deliveredAt": _now(),
        }
        body = json.dumps(payload).encode()
        deliver_url = f"{portal}/api/production/deliver"
        request = UrlRequest(
            deliver_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "crestion-labs-engine/1",
                **_signed_headers("POST", deliver_url, secret, body),
            },
            method="POST",
        )

        def post() -> tuple:
            try:
                with urlopen(request, timeout=DELIVERY_TIMEOUT_S) as response:
                    return response.status, json.loads(response.read().decode())
            except HTTPError as exc:
                return exc.code, {"message": exc.read().decode(errors="replace")[:400]}
            except Exception as exc:
                return 0, {"message": f"The portal could not be reached: {exc}"}

        code, result = await run_in_threadpool(post)

        current = None
        with _LOCK:
            store = _read_store(store_path)
            current = store.get(request_id)
            if current:
                current["delivery"] = {
                    "sent_at": _now(),
                    "portal_http_status": code,
                    "response": result,
                }
                if code == 200 and result.get("delivered"):
                    current["status"] = "delivered"
                current["updated_at"] = _now()
                store[request_id] = current
                _write_store(store_path, store)

        if code != 200:
            raise HTTPException(
                status_code=502,
                detail=result.get("message", "The portal rejected this delivery."),
            )
        return {"ok": True, "portal": result, "request": summary(current or record)}

    return router


def _review_view(record: Dict[str, Any]) -> Dict[str, Any]:
    review = record.get("review")
    if not isinstance(review, dict):
        return {
            "workflowState": None,
            "label": "Review state unknown: pull from portal to refresh",
            "approved": False,
        }
    return {
        "workflowState": review.get("workflowState"),
        "label": review.get("label") or review.get("workflowState") or "",
        "approved": review.get("approved") is True,
        "reviewedAt": review.get("reviewedAt"),
        "reviewedByEmail": review.get("reviewedByEmail"),
    }


def _validated_pick(explicit: Any, fallback: Any, valid_styles: tuple) -> str:
    for candidate in (explicit, fallback):
        value = str(candidate or "").strip().lower()
        if value in valid_styles:
            return value
    return "modern"


def _dimension(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 2 or number > 100:
        return None
    return number
