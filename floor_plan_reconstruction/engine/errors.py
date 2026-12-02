"""Structured build-job error codes.

Mirrors WorldSmith/src/lib/jobErrors.ts and the desktop app's
src/shared/errors.ts. tests/test_engine_contracts.py checks the three lists
match, so add a code in all three places at once.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

JOB_ERROR_CODES: Dict[str, bool] = {
    # code: retryable (a lease re-claim may try again without a human)
    "SCALE_UNCONFIRMED": False,
    "SOURCE_MISSING": False,
    "SOURCE_DOWNLOAD_FAILED": True,
    "PARSE_FAILED": False,
    "GEOMETRY_INVALID": False,
    "CONTRACT_INVALID": False,
    "VALIDATION_MISMATCH": False,
    "QUALITY_GATE_FAILED": False,
    "RENDERER_VERSION_MISMATCH": False,
    "RENDERER_FAILED": True,
    "UPLOAD_FAILED": True,
    "LEASE_LOST": True,
    "ATTEMPTS_EXHAUSTED": False,
    "INTERNAL": False,
}


class JobError(RuntimeError):
    """An error that knows its structured code and optional detail payload."""

    def __init__(self, code: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code if code in JOB_ERROR_CODES else "INTERNAL"
        self.detail: Dict[str, Any] = dict(detail or {})

    @property
    def retryable(self) -> bool:
        return JOB_ERROR_CODES.get(self.code, False)

    def to_dict(self) -> Dict[str, Any]:
        return {"error_code": self.code, "error_detail": {"message": str(self), **self.detail}}


def classify_exception(exc: BaseException) -> str:
    """Best-effort code for exceptions raised by the existing engine modules,
    which predate structured codes and raise RuntimeError/ValueError."""
    if isinstance(exc, JobError):
        return exc.code
    name = type(exc).__name__
    text = str(exc).lower()
    if name == "ScaleConfirmationError":
        return "SCALE_UNCONFIRMED"
    if name in ("FloorPlanParseError",) or "floor plan parsing failed" in text:
        return "PARSE_FAILED"
    if "failed geometry validation" in text or "scene validation failed" in text:
        return "GEOMETRY_INVALID"
    if "no source files" in text:
        return "SOURCE_MISSING"
    if "signed upload" in text or "upload url" in text:
        return "UPLOAD_FAILED"
    if "download" in text and ("host" in text or "http" in text or "exceeds" in text or "empty" in text):
        return "SOURCE_DOWNLOAD_FAILED"
    if isinstance(exc, ValueError):
        return "PARSE_FAILED"
    return "INTERNAL"
