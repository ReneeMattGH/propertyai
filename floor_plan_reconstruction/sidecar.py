"""Creston engine sidecar for the Electron admin app.

Protocol: newline-delimited JSON over stdio (no network port, so nothing else
on the machine can talk to it).

  request  -> {"id": "1", "method": "build_scene", "params": {...}}
  events   <- {"id": "1", "event": "progress", "stage": "...", "label": "...", "progress": 42.0, "message": "..."}
  result   <- {"id": "1", "event": "result", "result": {...}}
  failure  <- {"id": "1", "event": "error", "error_code": "PARSE_FAILED", "message": "...", "detail": {...}}

Methods: ping, build_scene, validate_contract, catalogue, quality_gate, shutdown.
Requests run concurrently; stdout carries only protocol lines (engine prints
are redirected to stderr, which the app writes to its log).

Run by hand:  python sidecar.py   (then type a request line)
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

PROTOCOL_VERSION = 1
_PROTOCOL_OUT = sys.stdout
sys.stdout = sys.stderr  # anything the engine prints goes to the log, not the protocol
_WRITE_LOCK = threading.Lock()


def emit_sync(message: Dict[str, Any]) -> None:
    """Write one protocol line. Thread-safe and immediate, so progress from
    engine worker threads and results from the loop stay in order."""
    line = json.dumps(message, default=str) + "\n"
    with _WRITE_LOCK:
        _PROTOCOL_OUT.write(line)
        _PROTOCOL_OUT.flush()


async def emit(message: Dict[str, Any]) -> None:
    emit_sync(message)


def _error_payload(exc: BaseException) -> Dict[str, Any]:
    from engine.errors import JobError, classify_exception

    detail: Dict[str, Any] = {}
    if isinstance(exc, JobError):
        detail = exc.detail
    proposal = getattr(exc, "proposal", None)
    if proposal:
        detail["proposal"] = proposal
    return {"error_code": classify_exception(exc), "message": str(exc), "detail": detail}


async def method_ping(_params: Dict[str, Any], _req: str) -> Dict[str, Any]:
    try:
        import jsonschema  # noqa: F401

        has_jsonschema = True
    except ImportError:
        has_jsonschema = False
    from engine.contracts import PLAN_SCHEMA_VERSION, SCENE_SPEC_SCHEMA_VERSION

    return {
        "protocol": PROTOCOL_VERSION,
        "python": platform.python_version(),
        "executable": sys.executable,
        "engine_dir": str(BASE_DIR),
        "jsonschema": has_jsonschema,
        "contracts": {"plan": PLAN_SCHEMA_VERSION, "scene_spec": SCENE_SPEC_SCHEMA_VERSION},
    }


async def method_build_scene(params: Dict[str, Any], req: str) -> Dict[str, Any]:
    from engine.pipeline import run_pipeline

    def progress(stage: str, label: str, pct: float, msg: str) -> None:
        emit_sync({"id": req, "event": "progress", "stage": stage, "label": label, "progress": pct, "message": msg})

    docs = [Path(p) for p in params.get("document_paths") or []]
    missing = [str(p) for p in docs if not p.is_file()]
    if not docs or missing:
        from engine.errors import JobError

        raise JobError("SOURCE_MISSING", f"Source drawings not found: {missing or 'none given'}")
    result = await run_pipeline(
        project_id=str(params["project_id"]),
        run_id=str(params["run_id"]),
        document_paths=docs,
        work_dir=Path(params.get("work_dir") or BASE_DIR / "data" / "desktop_runs" / str(params["run_id"])),
        known_width=params.get("known_width"),
        known_length=params.get("known_length"),
        style=str(params.get("style") or "modern"),
        num_floors=int(params.get("num_floors") or 1),
        progress_cb=progress,
        lighting_preset=str(params.get("lighting_preset") or "daylight"),
        material_pack=str(params.get("material_pack") or "creston-pbr-v1"),
        quality_tier=str(params.get("quality_tier") or "standard"),
    )
    return {
        "output_dir": str(result.output_dir),
        "assets": {k: str(v) for k, v in result.assets.items()},
        "validation_report": result.validation_report,
        "scene_spec_path": str(result.assets.get("scene_spec.json", "")),
        "plan_path": str(result.assets.get("plan.json", "")),
        "logs": result.logs[-50:],
    }


async def method_validate_contract(params: Dict[str, Any], _req: str) -> Dict[str, Any]:
    from engine.contracts import validate_contract

    name = str(params.get("name") or "")
    if name not in ("plan", "scene_spec", "catalogue_item"):
        raise ValueError("name must be plan, scene_spec or catalogue_item")
    doc = params.get("document")
    if doc is None and params.get("path"):
        doc = json.loads(Path(params["path"]).read_text(encoding="utf-8"))
    problems = validate_contract(name, doc)
    return {"valid": not problems, "problems": problems}


async def method_catalogue(_params: Dict[str, Any], _req: str) -> Dict[str, Any]:
    from engine.catalogue_resolver import catalogue_items

    return {"items": await asyncio.to_thread(catalogue_items)}


async def method_quality_gate(params: Dict[str, Any], _req: str) -> Dict[str, Any]:
    from engine.quality_gate import run_quality_gate

    return await asyncio.to_thread(
        run_quality_gate,
        Path(params["output_dir"]),
        previous_dir=Path(params["previous_dir"]) if params.get("previous_dir") else None,
        viewer_metrics=params.get("viewer_metrics"),
    )


METHODS = {
    "ping": method_ping,
    "build_scene": method_build_scene,
    "validate_contract": method_validate_contract,
    "catalogue": method_catalogue,
    "quality_gate": method_quality_gate,
}


_TASKS: "set[asyncio.Task]" = set()


async def drain() -> None:
    """Let running requests finish (graceful shutdown / stdin closed)."""
    while _TASKS:
        await asyncio.gather(*list(_TASKS), return_exceptions=True)


async def handle(line: str) -> bool:
    try:
        request = json.loads(line)
    except json.JSONDecodeError:
        await emit({"id": None, "event": "error", "error_code": "INTERNAL", "message": "Request is not JSON."})
        return True
    req = str(request.get("id") or "")
    method = str(request.get("method") or "")
    if method == "shutdown":
        await drain()
        await emit({"id": req, "event": "result", "result": {"bye": True}})
        return False
    fn = METHODS.get(method)
    if fn is None:
        await emit({"id": req, "event": "error", "error_code": "INTERNAL", "message": f"Unknown method '{method}'."})
        return True

    async def run() -> None:
        try:
            result = await fn(request.get("params") or {}, req)
            await emit({"id": req, "event": "result", "result": result})
        except Exception as exc:  # report every failure as a structured error
            traceback.print_exc(file=sys.stderr)
            await emit({"id": req, "event": "error", **_error_payload(exc)})

    task = asyncio.create_task(run())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return True


async def main() -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    await emit({"id": None, "event": "ready", "protocol": PROTOCOL_VERSION, "pid": os.getpid()})
    while True:
        raw = await reader.readline()
        if not raw:
            break  # parent closed stdin: exit with it
        line = raw.decode("utf-8").strip()
        if line and not await handle(line):
            break
    await drain()


def run_stdio() -> None:
    if os.name == "nt":
        # connect_read_pipe needs the proactor loop's pipe support on Windows;
        # fall back to a thread reading stdin.
        asyncio.run(_main_windows())
    else:
        asyncio.run(main())


async def _main_windows() -> None:
    loop = asyncio.get_running_loop()
    await emit({"id": None, "event": "ready", "protocol": PROTOCOL_VERSION, "pid": os.getpid()})
    while True:
        raw = await loop.run_in_executor(None, sys.stdin.readline)
        if not raw:
            break
        line = raw.strip()
        if line and not await handle(line):
            break
    await drain()


if __name__ == "__main__":
    run_stdio()
