"""Phase 4: the stdio sidecar the Electron app launches."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _talk(*requests, timeout=120):
    proc = subprocess.run(
        [sys.executable, str(ROOT / "sidecar.py")],
        input="\n".join(json.dumps(r) for r in requests) + "\n" + json.dumps({"id": "z", "method": "shutdown"}) + "\n",
        capture_output=True, text=True, timeout=timeout, cwd=str(ROOT),
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def test_ready_ping_and_unknown_method():
    out = _talk({"id": "1", "method": "ping"}, {"id": "2", "method": "nope"})
    assert out[0]["event"] == "ready"
    by_id = {m["id"]: m for m in out if m.get("id")}
    assert by_id["1"]["result"]["protocol"] == 1
    assert by_id["2"]["event"] == "error"


def test_stdout_is_protocol_only():
    """Engine prints must never corrupt the JSON stream."""
    out = _talk({"id": "1", "method": "validate_contract", "params": {"name": "plan", "document": {}}})
    assert all(isinstance(m, dict) and "event" in m for m in out)
    result = next(m for m in out if m.get("id") == "1")["result"]
    assert result["valid"] is False and result["problems"]


def test_missing_drawing_is_a_structured_error(tmp_path):
    out = _talk({"id": "b", "method": "build_scene", "params": {
        "project_id": "p", "run_id": "sidecar-missing", "document_paths": [str(tmp_path / "nope.pdf")]}})
    err = next(m for m in out if m.get("id") == "b")
    assert err["event"] == "error" and err["error_code"] == "SOURCE_MISSING"
