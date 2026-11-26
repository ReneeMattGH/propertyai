"""
RealEstAI property reconstruction service.

Upload a floor plan and receive an interactive, furnished, walkable
three-dimensional scene. The floor plan is the only required input: room
types are inferred from plan geometry, confirmed by the user, and furniture
is placed with deterministic rules from an original procedural asset library.

Endpoints:
  POST /reconstructions                        submit a new reconstruction
  GET  /reconstructions                        list jobs (reopen past tours)
  GET  /reconstructions/{id}                   status + progress + report data
  GET  /reconstructions/{id}/room-types        inferred room types awaiting review
  POST /reconstructions/{id}/room-types        confirm/correct room types
  POST /reconstructions/{id}/furnishings       change style or regenerate layout
  PATCH /reconstructions/{id}/rooms/{room}     change one room's type
  GET  /reconstructions/{id}/scene             collision volumes, room graph, manifest
  GET  /reconstructions/{id}/manifest          asset manifest
  GET  /reconstructions/{id}/assets            generated asset list
  GET  /reconstructions/{id}/assets/{f}        download an asset (path-safe)
  GET  /reconstructions/{id}/logs              human-readable job log
  POST /reconstructions/{id}/cancel            request cancellation
  POST /reconstructions/{id}/retry             retry a failed/cancelled job

The pipeline runs in background tasks and CPU-bound stages are offloaded to
worker threads so the HTTP API stays responsive. The legacy photo-review
helpers remain for jobs created by older releases, but new jobs never upload
or require photographs.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

BASE_DIR = Path(__file__).parent
# On a hosted deployment the application directory is replaced on every
# release. Point REALESTAI_DATA_DIR at a persistent volume so uploaded plans,
# generated scenes and job state survive restarts.
DATA_DIR = Path(os.environ.get("REALESTAI_DATA_DIR", str(BASE_DIR))).expanduser().resolve()
INPUT_DIR = DATA_DIR / "input"
FLOOR_PLANS_DIR = DATA_DIR / "floor_plans"
PHOTOS_DIR = DATA_DIR / "photos"
GEOMETRY_DIR = DATA_DIR / "geometry"
OUTPUT_DIR = DATA_DIR / "output"
LOGS_DIR = DATA_DIR / "logs"
JOBS_FILE = DATA_DIR / "jobs.json"

for directory in (INPUT_DIR, FLOOR_PLANS_DIR, PHOTOS_DIR, GEOMETRY_DIR, OUTPUT_DIR, LOGS_DIR):
    directory.mkdir(parents=True, exist_ok=True)

MAX_FLOOR_PLAN_BYTES = 15 * 1024 * 1024
MAX_PHOTO_BYTES = 15 * 1024 * 1024
MAX_PHOTOS = 40
MAX_FLOORS = 5
# Storey pitch used to stack per-floor scenes in the walkthrough. Each floor is
# built independently at the origin, so the frontend offsets it vertically.
FLOOR_HEIGHT_M = 3.0
# Upper storey floor build-up (geometry_builder.FLOOR_THICKNESS) and the head
# height a walker needs under the upper slab at any point of a staircase.
SLAB_THICKNESS_M = 0.06
STAIR_HEADROOM_M = 2.0
FLOOR_LABELS = (
    "Ground floor",
    "First floor",
    "Second floor",
    "Third floor",
    "Fourth floor",
)
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def _floor_label(index: int) -> str:
    if 0 <= index < len(FLOOR_LABELS):
        return FLOOR_LABELS[index]
    return f"Floor {index + 1}"


# Validation issues that only affect how far the player can walk. A scanned
# plan with a missed doorway should still produce a walkthrough: the scene is
# structurally sound, so the route is published with navigation_available=false
# instead of discarding the whole reconstruction.
NAVIGATION_ONLY_ISSUES = {
    "room_unreachable",
    "room_navigation_target_unreachable",
    "doorway_side_no_space",
    "doorway_side_unreachable",
}
STRUCTURAL_VALIDATION_CHECKS = (
    "glb_exists",
    "glb_size_plausible",
    "glb_loadable",
    "has_meshes",
    "has_faces",
    "finite_bounds",
    "plausible_size",
    "no_degenerate_faces",
    "metadata_file",
    "asset_job_match",
    "collision_file",
    "collision_walls",
    "collision_walls_valid",
    "collision_doors_current",
    "doorway_openings_clear",
    "spawn_present",
    "spawn_walkable",
    "room_graph",
    "rooms_present",
    "navigation_graph_current",
    "photo_free_workflow",
)


def _navigation_only_failure(validation: Dict[str, Any]) -> bool:
    """True when a scene is structurally valid but parts of it are unreachable."""
    checks = validation.get("checks") or {}
    if checks.get("spawn_present") is False or checks.get("spawn_clearance") is False:
        return False
    if any(checks.get(name) is False for name in STRUCTURAL_VALIDATION_CHECKS):
        return False
    for name in ("furniture_file", "furniture_placement_valid", "furniture_collision_match"):
        if checks.get(name) is False:
            return False
    issues = (validation.get("stats") or {}).get("issues") or []
    codes = {str(issue.get("code")) for issue in issues if issue.get("code")}
    if not codes:
        return False
    return codes.issubset(NAVIGATION_ONLY_ISSUES)


def _accept_degraded_navigation(validation: Dict[str, Any]) -> Dict[str, Any]:
    issues = (validation.get("stats") or {}).get("issues") or []
    messages = [
        str(issue.get("message"))
        for issue in issues
        if issue.get("code") in NAVIGATION_ONLY_ISSUES and issue.get("message")
    ]
    accepted = dict(validation)
    accepted["status"] = "completed"
    accepted["geometry_valid"] = True
    accepted["navigation_available"] = False
    accepted["navigation_degraded"] = True
    accepted["warnings"] = list(
        dict.fromkeys(list(validation.get("warnings") or []) + messages)
    )
    return accepted


class JobStatus:
    QUEUED = "queued"
    PARSING_FLOOR_PLAN = "parsing_floor_plan"
    DETECTING_ROOMS_OPENINGS = "detecting_rooms_openings"
    VALIDATING_ROOM_LAYOUT = "validating_room_layout"
    AWAITING_ROOM_TYPES = "awaiting_room_types"
    OPTIMIZING_OPENINGS = "optimizing_openings"
    GENERATING_GEOMETRY = "generating_geometry"
    PLACING_FURNITURE = "placing_furniture"
    GENERATING_LIGHTING_MATERIALS = "generating_lighting_materials"
    VALIDATING_NAVIGATION_COLLISIONS = "validating_navigation_collisions"
    LOADING_WALKTHROUGH = "loading_walkthrough"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    # Legacy photo-workflow states: kept so pre-existing jobs stay readable.
    PREPROCESSING = "preprocessing"
    DETECTING_ROOMS = "detecting_rooms"
    VALIDATING_LAYOUT = "validating_layout"
    CLASSIFYING_PHOTOS = "classifying_photos"
    MATCHING_PHOTOS = "matching_photos"
    AWAITING_REVIEW = "awaiting_review"
    ANALYZING_PHOTOS = "analyzing_photos"
    RECONSTRUCTING = "reconstructing_images"
    BUILDING_GEOMETRY = "building_geometry"
    TEXTURING = "texturing"
    EXPORTING = "exporting"
    VALIDATING_ASSETS = "validating_assets"


STAGE_LABELS = {
    JobStatus.QUEUED: "Queued",
    JobStatus.PARSING_FLOOR_PLAN: "Parsing floor plan",
    JobStatus.DETECTING_ROOMS_OPENINGS: "Detecting rooms and openings",
    JobStatus.VALIDATING_ROOM_LAYOUT: "Checking room layout",
    JobStatus.AWAITING_ROOM_TYPES: "Confirm room types",
    JobStatus.OPTIMIZING_OPENINGS: "Optimizing doors and walkways",
    JobStatus.GENERATING_GEOMETRY: "Building the 3D house",
    JobStatus.PLACING_FURNITURE: "Arranging furniture",
    JobStatus.GENERATING_LIGHTING_MATERIALS: "Finishing materials and lighting",
    JobStatus.VALIDATING_NAVIGATION_COLLISIONS: "Testing navigation",
    JobStatus.LOADING_WALKTHROUGH: "Preparing walkthrough",
    JobStatus.COMPLETED: "Ready to explore",
    JobStatus.FAILED: "Failed",
    JobStatus.CANCELLED: "Cancelled",
    # Legacy
    JobStatus.PREPROCESSING: "Preprocessing inputs",
    JobStatus.DETECTING_ROOMS: "Detecting walls and rooms",
    JobStatus.VALIDATING_LAYOUT: "Validating layout",
    JobStatus.CLASSIFYING_PHOTOS: "Classifying room photographs",
    JobStatus.MATCHING_PHOTOS: "Matching photos to rooms",
    JobStatus.AWAITING_REVIEW: "Review photo assignments",
    JobStatus.ANALYZING_PHOTOS: "Analysing photographs",
    JobStatus.RECONSTRUCTING: "Reconstructing from images",
    JobStatus.BUILDING_GEOMETRY: "Building geometry",
    JobStatus.TEXTURING: "Texturing surfaces",
    JobStatus.EXPORTING: "Exporting scene assets",
    JobStatus.VALIDATING_ASSETS: "Validating scene assets",
}

STAGE_PROGRESS = {
    JobStatus.QUEUED: 0.0,
    JobStatus.PARSING_FLOOR_PLAN: 6.0,
    JobStatus.DETECTING_ROOMS_OPENINGS: 18.0,
    JobStatus.VALIDATING_ROOM_LAYOUT: 28.0,
    JobStatus.AWAITING_ROOM_TYPES: 34.0,
    JobStatus.OPTIMIZING_OPENINGS: 40.0,
    JobStatus.GENERATING_GEOMETRY: 48.0,
    JobStatus.PLACING_FURNITURE: 62.0,
    JobStatus.GENERATING_LIGHTING_MATERIALS: 76.0,
    JobStatus.VALIDATING_NAVIGATION_COLLISIONS: 90.0,
    JobStatus.LOADING_WALKTHROUGH: 97.0,
    JobStatus.COMPLETED: 100.0,
    # Legacy photo workflow
    JobStatus.PREPROCESSING: 5.0,
    JobStatus.DETECTING_ROOMS: 15.0,
    JobStatus.VALIDATING_LAYOUT: 28.0,
    JobStatus.CLASSIFYING_PHOTOS: 34.0,
    JobStatus.MATCHING_PHOTOS: 42.0,
    JobStatus.AWAITING_REVIEW: 46.0,
    JobStatus.ANALYZING_PHOTOS: 50.0,
    JobStatus.RECONSTRUCTING: 56.0,
    JobStatus.BUILDING_GEOMETRY: 70.0,
    JobStatus.TEXTURING: 80.0,
    JobStatus.EXPORTING: 89.0,
    JobStatus.VALIDATING_ASSETS: 95.0,
}

PARSER_STAGE_MAP = {
    "preprocessing": JobStatus.PARSING_FLOOR_PLAN,
    "detecting_rooms": JobStatus.DETECTING_ROOMS_OPENINGS,
    "validating_layout": JobStatus.VALIDATING_ROOM_LAYOUT,
}

GEOMETRY_STAGE_MAP = {
    "generating_geometry": JobStatus.GENERATING_GEOMETRY,
    "texturing": JobStatus.GENERATING_GEOMETRY,
    "placing_furniture": JobStatus.PLACING_FURNITURE,
    "generating_lighting_materials": JobStatus.GENERATING_LIGHTING_MATERIALS,
    "validating_navigation_collisions": JobStatus.VALIDATING_NAVIGATION_COLLISIONS,
    "exporting": JobStatus.LOADING_WALKTHROUGH,
    "loading_walkthrough": JobStatus.LOADING_WALKTHROUGH,
}

ROOM_TYPE_REVIEW_FILE = "room_types.json"
MAX_FURNISHING_VARIANT = 50


class RetryRequest(BaseModel):
    preprocessing: Optional[Dict[str, str]] = None


class ManualRoomInput(BaseModel):
    polygon_px: List[List[float]]


class ManualDoorwayInput(BaseModel):
    orientation: str
    center_px: List[float]
    width_px: Optional[float] = None


class ManualPlanRequest(BaseModel):
    rooms: List[ManualRoomInput]
    doorways: List[ManualDoorwayInput] = []
    wall_thickness_px: Optional[float] = None


class PhotoAssignmentInput(BaseModel):
    photo_id: str
    room_id: Optional[int] = None
    excluded: bool = False


class ConfirmAssignmentsRequest(BaseModel):
    assignments: List[PhotoAssignmentInput]
    room_types: Optional[Dict[str, str]] = None


class RoomTypeInput(BaseModel):
    room_id: int
    room_type: str
    name: Optional[str] = None


class ConfirmRoomTypesRequest(BaseModel):
    rooms: List[RoomTypeInput]
    style: Optional[str] = None
    variant: Optional[int] = None


class FurnishingRequest(BaseModel):
    style: Optional[str] = None
    variant: Optional[int] = None
    room_types: Optional[List[RoomTypeInput]] = None
    regenerate: bool = False


class RoomUpdateRequest(BaseModel):
    room_type: str
    name: Optional[str] = None


class JobResponse(BaseModel):
    job_id: str
    property_id: Optional[str] = None
    status: str
    current_stage: str
    stage_label: Optional[str] = None
    progress: float
    created_at: str
    updated_at: str
    error: Optional[str] = None
    error_code: Optional[str] = None
    failed_stage: Optional[str] = None
    project_name: Optional[str] = None
    floor_plan_filename: Optional[str] = None
    photo_count: Optional[int] = None
    num_floors: Optional[int] = None
    known_dimensions: Optional[Dict[str, float]] = None
    inputs: Optional[Dict[str, Any]] = None
    stage_records: Optional[List[Dict[str, Any]]] = None
    diagnostics: Optional[Dict[str, Any]] = None
    assets: Optional[List[Dict[str, Any]]] = None
    warnings: Optional[List[str]] = None
    limitations: Optional[List[str]] = None
    geometry_valid: Optional[bool] = None
    navigation_available: Optional[bool] = None
    scale_verified: Optional[bool] = None
    manifest_url: Optional[str] = None
    scene_url: Optional[str] = None
    review_url: Optional[str] = None
    floor_plan_url: Optional[str] = None
    diagnostics_url: Optional[str] = None
    retry_count: Optional[int] = None
    manual_outline: Optional[Dict[str, Any]] = None
    cancel_requested: Optional[bool] = None
    review_required: Optional[bool] = None
    assignments_confirmed: Optional[bool] = None
    photo_review_summary: Optional[Dict[str, Any]] = None
    room_count: Optional[int] = None
    classifier: Optional[Dict[str, Any]] = None
    room_types_url: Optional[str] = None
    room_types_confirmed: Optional[bool] = None
    room_type_review: Optional[Dict[str, Any]] = None
    room_types: Optional[List[Dict[str, Any]]] = None
    furnishing_style: Optional[str] = None
    furnishing_variant: Optional[int] = None
    furniture_count: Optional[int] = None
    furniture_url: Optional[str] = None


app = FastAPI(
    title="RealEstAI Reconstruction Service",
    version="5.0.0",
    description="Floor plan to an interactive, automatically furnished 3D walkthrough",
)

frontend_urls = os.getenv(
    "FRONTEND_URLS",
    "http://localhost:3000,http://127.0.0.1:3000,"
    "http://localhost:3001,http://127.0.0.1:3001",
).split(",")
frontend_url_regex = os.getenv("FRONTEND_URL_REGEX", "").strip() or None
app.add_middleware(
    CORSMiddleware,
    allow_origins=[url.strip() for url in frontend_urls if url.strip()],
    allow_origin_regex=frontend_url_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_JOBS_LOCK = threading.RLock()


# ----------------------------------------------------------------------
# Job persistence (atomic, lock-protected)
# ----------------------------------------------------------------------
def _read_jobs_unlocked() -> Dict[str, Dict]:
    if not JOBS_FILE.exists():
        return {}
    try:
        return json.loads(JOBS_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def load_jobs() -> Dict[str, Dict]:
    with _JOBS_LOCK:
        return _read_jobs_unlocked()


def _write_jobs_unlocked(jobs: Dict[str, Dict]):
    tmp = JOBS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(jobs, indent=2, default=str))
    tmp.replace(JOBS_FILE)


def update_job(job_id: str, **updates):
    with _JOBS_LOCK:
        jobs = _read_jobs_unlocked()
        if job_id not in jobs:
            return
        jobs[job_id].update(updates)
        jobs[job_id]["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_jobs_unlocked(jobs)


def get_job(job_id: str) -> Optional[Dict]:
    with _JOBS_LOCK:
        return _read_jobs_unlocked().get(job_id)


def log_event(job_id: str, message: str):
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    line = f"[{stamp}] {message}"
    print(f"[{job_id[:8]}] {message}")
    try:
        with open(LOGS_DIR / f"{job_id}.log", "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _room_type_review_path(job_id: str) -> Path:
    return GEOMETRY_DIR / job_id / ROOM_TYPE_REVIEW_FILE


def load_room_type_review(job_id: str) -> Optional[Dict]:
    path = _room_type_review_path(job_id)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def save_room_type_review(job_id: str, payload: Dict):
    path = _room_type_review_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.replace(path)


def _room_type_summary(review: Optional[Dict]) -> Optional[Dict]:
    if not review:
        return None
    rooms = review.get("rooms") or []
    return {
        "status": review.get("status"),
        "source": review.get("source"),
        "requires_confirmation": bool(review.get("requires_confirmation")),
        "rooms": len(rooms),
        "uncertain_rooms": [
            int(room["room_id"])
            for room in rooms
            if room.get("needs_confirmation") or room.get("room_type") == "unknown"
        ],
        "confirmed_at": review.get("confirmed_at"),
    }


def _confirmed_room_types(review: Optional[Dict]) -> List[Dict]:
    if not review:
        return []
    assignments = review.get("assignments") or []
    if assignments:
        return [
            {
                "room_id": int(entry["room_id"]),
                "name": entry.get("name"),
                "room_type": entry.get("room_type"),
                "source": "user",
            }
            for entry in assignments
        ]
    return [
        {
            "room_id": int(room["room_id"]),
            "name": room.get("name"),
            "room_type": room.get("room_type"),
            "source": room.get("source", "inferred"),
        }
        for room in review.get("rooms") or []
    ]


def _floor_room_offset(index: int) -> int:
    """Room ids are namespaced per storey so one review covers every floor."""
    return int(index) * 1000


def _floor_summaries(per_floor: List[Dict]) -> List[Dict]:
    summaries = []
    for index, plan in enumerate(per_floor):
        label = plan.get("floor_label") or _floor_label(index)
        summaries.append(
            {
                "index": index,
                "label": label,
                "source_filename": plan.get("source_filename"),
                "page_index": int(plan.get("page_index") or 0),
                "rooms": len(plan.get("rooms") or []),
                "image_dimensions": plan.get("image_dimensions"),
                "scale_pixels_per_meter": plan.get("scale_pixels_per_meter"),
                "scale_source": plan.get("scale_source"),
                "scale_verified": bool(plan.get("scale_verified")),
                "registration": plan.get("registration"),
                "confidence": plan.get("confidence"),
                "footprint_m": plan.get("footprint_m"),
                "warnings": list(plan.get("warnings") or []),
            }
        )
    return summaries


def _floor_plan_diagnostics(per_floor: List[Dict]) -> Dict:
    return {
        "status": "completed",
        "multi_floor": True,
        "floor_count": len(per_floor),
        "floors": [
            {
                "index": index,
                "label": plan.get("floor_label") or _floor_label(index),
                "status": plan.get("status"),
                "rooms": len(plan.get("rooms") or []),
                "scale_pixels_per_meter": plan.get("scale_pixels_per_meter"),
                "scale_source": plan.get("scale_source"),
                "scale_verified": bool(plan.get("scale_verified")),
                "registration": plan.get("registration"),
                "confidence": plan.get("confidence"),
                "footprint_m": plan.get("footprint_m"),
                "warnings": list(plan.get("warnings") or []),
            }
            for index, plan in enumerate(per_floor)
        ],
    }


def _stair_match_score(lower: Sequence[float], upper: Sequence[float]) -> float:
    """How strongly two sheets' stair detections describe one staircase.

    The lower sheet often draws only the flight that leaves that storey, while
    the upper sheet outlines the whole stairwell (both flights and the landing),
    so a squared IoU reports two unrelated stairs even when they align. The share
    of the smaller footprint that the larger one covers is the correct test, and
    it still separates staircase locations that do not overlap at all.
    """
    lx, lz, lw, ld = [float(value) for value in lower[:4]]
    ux, uz, uw, ud = [float(value) for value in upper[:4]]
    if min(lw, ld, uw, ud) <= 0:
        return 0.0
    overlap_w = max(0.0, min(lx + lw, ux + uw) - max(lx, ux))
    overlap_d = max(0.0, min(lz + ld, uz + ud) - max(lz, uz))
    smaller = min(lw * ld, uw * ud)
    containment = (overlap_w * overlap_d) / smaller if smaller > 0 else 0.0
    proportional = (min(lw, uw) / max(lw, uw)) * (min(ld, ud) / max(ld, ud))
    return max(proportional, containment)


def _shift_point(point: Sequence[float], dx: float, dz: float) -> List[float]:
    return [round(float(point[0]) + dx, 3), round(float(point[1]) + dz, 3)]


def _shift_rect(rect: Sequence[float], dx: float, dz: float) -> List[float]:
    return [
        round(float(rect[0]) + dx, 3),
        round(float(rect[1]) + dz, 3),
        round(float(rect[2]), 3),
        round(float(rect[3]), 3),
    ]


def _apply_storey_offset(plan: Dict, dx: float, dz: float) -> None:
    """Translate every metric coordinate in a parsed storey by (dx, dz)."""
    if abs(dx) < 1e-4 and abs(dz) < 1e-4:
        return
    for room in plan.get("rooms") or []:
        if room.get("bounds_m"):
            room["bounds_m"] = _shift_rect(room["bounds_m"], dx, dz)
        for key in ("center_m", "spawn_m"):
            if room.get(key):
                room[key] = _shift_point(room[key], dx, dz)
        if room.get("polygon_m"):
            room["polygon_m"] = [_shift_point(point, dx, dz) for point in room["polygon_m"]]
    for wall in plan.get("wall_segments") or []:
        for key in ("start_m", "end_m"):
            if wall.get(key):
                wall[key] = _shift_point(wall[key], dx, dz)
    for key in ("doorways", "windows", "openings"):
        for opening in plan.get(key) or []:
            if opening.get("center_m"):
                opening["center_m"] = _shift_point(opening["center_m"], dx, dz)
    for stair in plan.get("stairs") or []:
        if stair.get("bbox_m"):
            stair["bbox_m"] = _shift_rect(stair["bbox_m"], dx, dz)
        for key in ("bottom_m", "top_m"):
            if stair.get(key):
                stair[key] = _shift_point(stair[key], dx, dz)
        if stair.get("path_m"):
            stair["path_m"] = [_shift_point(point, dx, dz) for point in stair["path_m"]]
        if stair.get("opening_m"):
            stair["opening_m"] = _shift_rect(stair["opening_m"], dx, dz)
        for flight in stair.get("flights") or []:
            if flight.get("rect_m"):
                flight["rect_m"] = _shift_rect(flight["rect_m"], dx, dz)


def _footprint_extent_m(plan: Dict) -> Optional[tuple]:
    """Exterior width and depth of a parsed sheet in metres."""
    pixels = plan.get("footprint_px") or {}
    scale = float(plan.get("scale_pixels_per_meter") or 0.0)
    if scale <= 0 or not pixels:
        return None
    try:
        width = float(pixels["width"]) / scale
        height = float(pixels["height"]) / scale
    except (KeyError, TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def _scale_point(point: Sequence[float], factor: float) -> List[float]:
    return [round(float(point[0]) * factor, 3), round(float(point[1]) * factor, 3)]


def _scale_rect(rect: Sequence[float], factor: float) -> List[float]:
    return [round(float(value) * factor, 3) for value in rect[:4]]


def _scale_storey(plan: Dict, factor: float) -> None:
    """Multiply every metric coordinate in a parsed storey by ``factor``.

    Two sheets of one building are sometimes printed at different drawing
    scales, and each sheet's pixels-per-metre is estimated on its own. When the
    estimates disagree, the storeys cannot be aligned by translation alone: one
    sheet's metres are simply shorter than the other's. Every metric field is
    scaled so the storey keeps its internal proportions; pixel fields and
    physical constants (treads, rise, sill heights) are untouched.
    """
    if abs(factor - 1.0) < 1e-4:
        return
    for room in plan.get("rooms") or []:
        if room.get("bounds_m"):
            room["bounds_m"] = _scale_rect(room["bounds_m"], factor)
        if room.get("polygon_m"):
            room["polygon_m"] = [_scale_point(point, factor) for point in room["polygon_m"]]
        for key in ("center_m", "spawn_m"):
            if room.get(key):
                room[key] = _scale_point(room[key], factor)
        if room.get("area_m2") is not None:
            room["area_m2"] = round(float(room["area_m2"]) * factor * factor, 3)
    for wall in plan.get("wall_segments") or []:
        for key in ("start_m", "end_m"):
            if wall.get(key):
                wall[key] = _scale_point(wall[key], factor)
        if wall.get("thickness_m") is not None:
            wall["thickness_m"] = round(float(wall["thickness_m"]) * factor, 3)
    for key in ("doorways", "windows", "openings"):
        for opening in plan.get(key) or []:
            if opening.get("center_m"):
                opening["center_m"] = _scale_point(opening["center_m"], factor)
            if opening.get("width_m") is not None:
                opening["width_m"] = round(float(opening["width_m"]) * factor, 3)
    for stair in plan.get("stairs") or []:
        for key in ("bbox_m", "opening_m"):
            if stair.get(key):
                stair[key] = _scale_rect(stair[key], factor)
        for key in ("bottom_m", "top_m"):
            if stair.get(key):
                stair[key] = _scale_point(stair[key], factor)
        if stair.get("path_m"):
            stair["path_m"] = [_scale_point(point, factor) for point in stair["path_m"]]
        for key in ("run_m", "width_m", "band_width_m"):
            if stair.get(key) is not None:
                stair[key] = round(float(stair[key]) * factor, 3)
        for flight in stair.get("flights") or []:
            if flight.get("rect_m"):
                flight["rect_m"] = _scale_rect(flight["rect_m"], factor)
            for key in ("run_m", "width_m", "spacing_m"):
                if flight.get(key) is not None:
                    flight[key] = round(float(flight[key]) * factor, 3)
    footprint = plan.get("footprint_m") or {}
    if footprint.get("width") and footprint.get("height"):
        plan["footprint_m"] = {
            "width": round(float(footprint["width"]) * factor, 3),
            "height": round(float(footprint["height"]) * factor, 3),
        }
    scale = float(plan.get("scale_pixels_per_meter") or 0.0)
    if scale > 0:
        plan["scale_pixels_per_meter"] = round(scale / factor, 4)


def _normalized_centre(box: Sequence[float], extent: tuple) -> tuple:
    x, z, width, depth = [float(value) for value in box[:4]]
    return ((x + width / 2) / extent[0], (z + depth / 2) / extent[1])


def _stair_tread_spacing(stair: Dict) -> Optional[float]:
    """Median drawn tread pitch of a detected staircase, in metres."""
    spacings = sorted(
        float(flight["spacing_m"])
        for flight in stair.get("flights") or []
        if flight.get("spacing_m")
    )
    if spacings:
        return spacings[len(spacings) // 2]
    spacing = stair.get("spacing_m")
    return float(spacing) if spacing else None


def _uniform_scale_evidence(
    reference: Dict, plan: Dict, ref_extent: tuple, plan_extent: tuple
) -> Optional[Dict]:
    """Detect a storey drawn at a different print scale than the reference.

    A genuine setback preserves the reference aspect ratio only by accident, so
    the outline test alone cannot tell a smaller storey from a differently
    scaled sheet. The staircase settles it: the same physical staircase appears
    on both sheets, so its treads must measure the same distance. When one
    sheet's estimated pixels-per-metre is off, the same stair is drawn at the
    same size in pixels but is converted to a different size in metres.

    The two sheets often detect different portions of that staircase (the whole
    dog-leg below, only the arriving flight above), so shape labels and tread
    counts cannot be compared directly. A footprint that falls inside the other
    once a candidate scale is applied is the correct test.
    """
    rw, rd = ref_extent
    sw, sd = plan_extent
    if min(rw, rd, sw, sd) <= 0:
        return None
    width_factor = rw / sw
    depth_factor = rd / sd
    if min(width_factor, depth_factor) <= 0:
        return None
    uniform = max(width_factor, depth_factor) / min(width_factor, depth_factor)
    if uniform > 1.08:
        return None
    aspect_ref = rw / rd
    aspect_plan = sw / sd
    if abs(aspect_ref - aspect_plan) / max(aspect_ref, aspect_plan) > 0.03:
        return None
    outline_factor = (width_factor + depth_factor) / 2.0
    if not 0.5 <= outline_factor <= 2.0:
        return None
    best: Optional[Dict] = None
    for ref_stair in reference.get("stairs") or []:
        ref_box = ref_stair.get("bbox_m")
        if not ref_box:
            continue
        ref_centre = _normalized_centre(ref_box, ref_extent)
        ref_spacing = _stair_tread_spacing(ref_stair)
        for stair in plan.get("stairs") or []:
            box = stair.get("bbox_m")
            if not box:
                continue
            factor = outline_factor
            spacing_factor = None
            plan_spacing = _stair_tread_spacing(stair)
            if ref_spacing and plan_spacing:
                # The same physical tread is drawn on both sheets, so the ratio
                # of the two tread pitches is what one sheet's metres are worth
                # in the other's. Only trust it while it agrees with the outline
                # evidence; otherwise the two stairs are not one staircase.
                candidate = ref_spacing / plan_spacing
                if 0.8 <= candidate / outline_factor <= 1.25:
                    factor = candidate
                    spacing_factor = candidate
            # The candidate factor is exactly what makes one sheet's metres
            # comparable to the other's, so the footprints are compared after
            # scaling; before scaling the boxes of two different print scales
            # never line up.
            similarity = _stair_match_score(ref_box, _scale_rect(box, factor))
            if similarity < 0.5:
                continue
            centre = _normalized_centre(box, plan_extent)
            drift = max(abs(centre[0] - ref_centre[0]), abs(centre[1] - ref_centre[1]))
            # A detected flight that covers only one arm of a dog-leg sits at
            # that end of the larger footprint, so its centre is offset by
            # design and cannot be held to the same tolerance.
            if drift > (0.15 if similarity >= 0.7 else 0.06):
                continue
            if best is None or similarity > best["similarity"]:
                best = {
                    "factor": factor,
                    "similarity": similarity,
                    "drift": drift,
                    "spacing_factor": spacing_factor,
                }
    # A staircase that already matches at the sheets' own metres is a setback,
    # not a scale difference; translating it is the other registration paths'
    # job.
    if best is None or abs(best["factor"] - 1.0) < 0.03:
        return None
    return best


def _register_storey(reference: Dict, plan: Dict) -> List[str]:
    """Translate a storey onto the reference storey's metric grid.

    Storeys are parsed from separate sheets, so each one has its own pixel
    origin. Without registration, a stair opening cut in the upper slab would
    be placed using the lower sheet's coordinates and miss the stair. An
    offset is only applied when there is real evidence for it: an exterior
    outline drawn to the same dimensions on both sheets, a staircase that
    exists on both, or a footprint that matches closely enough to trust a
    centroid alignment. Anything else stays unregistered and is reported.

    The exterior outline is the strongest anchor because it is measured in
    metres on each sheet: when both storeys are drawn at the same size, their
    walls physically coincide and the offset is exact. A staircase covers only
    part of the plan and the two sheets often draw different portions of it
    (the departing flight below, the whole stairwell above), so its centre is
    only an approximate anchor and is used when the footprints differ.
    """
    warnings: List[str] = []
    label = plan.get("floor_label") or _floor_label(int(plan.get("floor_index") or 0))
    reference_label = reference.get("floor_label") or _floor_label(0)
    candidates: Dict[tuple, Dict[str, Any]] = {}
    for ref_stair in reference.get("stairs") or []:
        ref_box = ref_stair.get("bbox_m")
        if not ref_box:
            continue
        rx, rz, rw, rd = [float(value) for value in ref_box[:4]]
        if rw <= 0 or rd <= 0:
            continue
        for stair in plan.get("stairs") or []:
            box = stair.get("bbox_m")
            if not box:
                continue
            sx, sz, sw, sd = [float(value) for value in box[:4]]
            if sw <= 0 or sd <= 0:
                continue
            similarity = _stair_match_score(ref_box, box)
            if similarity < 0.6:
                continue
            dx = (rx + rw / 2) - (sx + sw / 2)
            dz = (rz + rd / 2) - (sz + sd / 2)
            key = (round(dx, 1), round(dz, 1))
            entry = candidates.get(key)
            if entry is None or similarity > entry["similarity"]:
                candidates[key] = {"similarity": similarity, "dx": dx, "dz": dz}

    ref_extent = _footprint_extent_m(reference)
    plan_extent = _footprint_extent_m(plan)
    same_outline = False
    footprint_ratio = 0.0
    scale_evidence: Optional[Dict] = None
    drawn_extent: Optional[tuple] = None
    if ref_extent and plan_extent:
        rw, rd = ref_extent
        sw, sd = plan_extent
        width_ratio = min(rw, sw) / max(rw, sw)
        depth_ratio = min(rd, sd) / max(rd, sd)
        footprint_ratio = width_ratio * depth_ratio
        same_outline = (
            min(width_ratio, depth_ratio) >= 0.98
            and abs(rw - sw) <= 0.35
            and abs(rd - sd) <= 0.35
        )
        if not same_outline:
            scale_evidence = _uniform_scale_evidence(
                reference, plan, ref_extent, plan_extent
            )
            if scale_evidence:
                drawn_extent = plan_extent
                _scale_storey(plan, scale_evidence["factor"])
                plan_extent = _footprint_extent_m(plan)

    method = ""
    offset: Optional[tuple] = None
    confidence = 0.0
    if same_outline:
        # Every metric coordinate on a sheet is measured from its own exterior
        # wall outline, so two sheets that draw the same outline already share
        # a frame: no translation is needed, and a staircase that is drawn only
        # partly on one sheet cannot bias the storey position.
        method = "footprint_extent"
        offset = (0.0, 0.0)
        confidence = footprint_ratio
    elif scale_evidence and plan_extent:
        # Both sheets draw the same building but at different print scales, so
        # one sheet's estimated pixels-per-metre is off. The storey has already
        # been rescaled; centre the scaled outline on the reference.
        rw, rd = ref_extent
        sw, sd = plan_extent
        method = "footprint_scale"
        offset = ((rw - sw) / 2, (rd - sd) / 2)
        confidence = footprint_ratio * scale_evidence["similarity"]
    ambiguity = len(candidates) > 1 and offset is None
    if offset is None and candidates:
        best = max(candidates.values(), key=lambda entry: entry["similarity"])
        if not ambiguity:
            method = "stair_anchor"
            offset = (best["dx"], best["dz"])
            confidence = best["similarity"]
        else:
            method = "stair_anchor_ambiguous"
            offset = (best["dx"], best["dz"])
            confidence = best["similarity"] * 0.5
    if offset is None:
        ref_footprint = reference.get("footprint_m") or {}
        footprint = plan.get("footprint_m") or {}
        rw = float(ref_footprint.get("width") or 0.0)
        rd = float(ref_footprint.get("height") or 0.0)
        sw = float(footprint.get("width") or 0.0)
        sd = float(footprint.get("height") or 0.0)
        if rw > 0 and rd > 0 and sw > 0 and sd > 0:
            width_ratio = min(rw, sw) / max(rw, sw)
            depth_ratio = min(rd, sd) / max(rd, sd)
            if min(width_ratio, depth_ratio) >= 0.9:
                method = "footprint_centroid"
                offset = ((rw - sw) / 2, (rd - sd) / 2)
                confidence = round(width_ratio * depth_ratio, 3)
    if not method:
        ref_footprint = reference.get("footprint_m") or {}
        footprint = plan.get("footprint_m") or {}
        measured = (
            f"{reference_label} measures {float(ref_footprint.get('width') or 0.0):.2f} × "
            f"{float(ref_footprint.get('height') or 0.0):.2f} m and {label} measures "
            f"{float(footprint.get('width') or 0.0):.2f} × "
            f"{float(footprint.get('height') or 0.0):.2f} m"
            if ref_footprint and footprint
            else "no usable footprint was measured on both sheets"
        )
        warnings.append(
            f"{label}: could not be registered against {reference_label}; no "
            "matching staircase or exterior footprint was found "
            f"({measured}). The storey keeps its own sheet origin, so no "
            "cross-floor slab openings are cut."
        )
        plan["registration"] = {
            "method": "none",
            "offset_m": [0.0, 0.0],
            "confidence": 0.0,
        }
        return warnings

    dx, dz = offset
    _apply_storey_offset(plan, dx, dz)
    if ambiguity:
        warnings.append(
            f"{label}: several staircases could align this storey with "
            f"{reference_label}; it was registered by exterior footprint instead "
            f"(offset {round(dx, 2)} m, {round(dz, 2)} m)."
        )
    else:
        warnings.append(
            f"{label}: registered against {reference_label} by "
            f"{method.replace('_', ' ')} (offset {round(dx, 2)} m, {round(dz, 2)} m)."
        )
    if scale_evidence and drawn_extent:
        pitch = scale_evidence.get("spacing_factor")
        evidence = (
            "its staircase is drawn at the same tread pitch, so both sheets "
            "share one drawing scale"
            if pitch
            else "it carries the same outline proportions and the same staircase "
            "in the same relative position"
        )
        warnings.append(
            f"{label}: this sheet is drawn at a different metric scale than "
            f"{reference_label} ({drawn_extent[0]:.2f} × {drawn_extent[1]:.2f} m "
            f"against {ref_extent[0]:.2f} × {ref_extent[1]:.2f} m), but {evidence}, "
            f"so the storey was scaled by {scale_evidence['factor']:.3f} to match. "
            "Measurements on this floor are approximate."
        )
    plan["registration"] = {
        "method": method,
        "offset_m": [round(dx, 3), round(dz, 3)],
        "confidence": round(float(confidence), 3),
        "reference_floor": int(reference.get("floor_index") or 0),
    }
    if scale_evidence:
        plan["registration"]["scale"] = round(scale_evidence["factor"], 4)
        plan["registration"]["scale_evidence"] = {
            "drawn_extent_m": [round(value, 3) for value in drawn_extent],
            "stair_similarity": round(scale_evidence["similarity"], 3),
            "relative_position_drift": round(scale_evidence["drift"], 3),
        }
        if scale_evidence.get("spacing_factor"):
            plan["registration"]["scale_evidence"]["tread_pitch_ratio"] = round(
                scale_evidence["spacing_factor"], 4
            )
    return warnings


def _point_in_room(x: float, z: float, room: Dict, tolerance: float = 0.0) -> bool:
    polygon = room.get("polygon_m") or []
    if len(polygon) >= 3:
        inside = False
        points = [(float(px), float(pz)) for px, pz in polygon]
        j = len(points) - 1
        for i, (xi, zi) in enumerate(points):
            xj, zj = points[j]
            if (zi > z) != (zj > z):
                cross = (xj - xi) * (z - zi) / (zj - zi) + xi
                if x < cross:
                    inside = not inside
            j = i
        if inside:
            return True
    bounds = room.get("bounds_m")
    if bounds:
        bx, bz, bw, bd = [float(value) for value in bounds[:4]]
        if (
            bx - tolerance <= x <= bx + bw + tolerance
            and bz - tolerance <= z <= bz + bd + tolerance
        ):
            return True
    return False


def _rect_contains(rect: Sequence[float], x: float, z: float) -> bool:
    rx, rz, rw, rd = [float(value) for value in rect[:4]]
    return rx <= x <= rx + rw and rz <= z <= rz + rd


def _stair_headroom(lower_stair: Dict, opening_rects: List[Sequence[float]]) -> Dict:
    """Check which part of a stair needs an opening in the upper floor slab.

    A person standing on the stair occupies STAIR_HEADROOM_M above its
    surface; every path point whose surface is close enough to the upper slab
    that the head would pass through it must sit inside a slab opening.
    """
    path = lower_stair.get("path_m") or []
    rises = lower_stair.get("path_rise") or []
    rise_m = float(lower_stair.get("rise_m") or FLOOR_HEIGHT_M)
    if len(path) < 2 or len(rises) != len(path):
        return {"required": None, "clear": True, "clearance_m": None}
    slab_underside = FLOOR_HEIGHT_M - SLAB_THICKNESS_M
    width = float(lower_stair.get("width_m") or 1.0)
    required_points = []
    min_clearance = None
    for point, fraction in zip(path, rises):
        surface = float(fraction) * rise_m
        clearance = slab_underside - surface
        if min_clearance is None or clearance < min_clearance:
            min_clearance = clearance
        if clearance < STAIR_HEADROOM_M:
            required_points.append((float(point[0]), float(point[1])))
    if not required_points:
        return {"required": None, "clear": True, "clearance_m": min_clearance}
    pad = width / 2 + 0.15
    xs = [point[0] for point in required_points]
    zs = [point[1] for point in required_points]
    required = [
        round(min(xs) - pad, 3),
        round(min(zs) - pad, 3),
        round(max(xs) - min(xs) + pad * 2, 3),
        round(max(zs) - min(zs) + pad * 2, 3),
    ]
    clear = all(
        any(_rect_contains(rect, x, z) for rect in opening_rects)
        for x, z in required_points
    )
    return {"required": required, "clear": clear, "clearance_m": min_clearance}


def _orient_stair_for_landing(stair: Dict, upper_stair: Dict) -> bool:
    """Flip a flight whose climb direction disagrees with the upper sheet.

    A straight run's tread lines look the same from either end, so the parser
    assumes the first end is the bottom. The upper sheet, however, draws the
    part of the stair that emerges through its floor slab; the end of the run
    that lies inside that drawing is the top. When the assumed top sits outside
    it while the assumed bottom sits inside, the flight is inverted.
    """
    box = upper_stair.get("bbox_m")
    bottom = stair.get("bottom_m")
    top = stair.get("top_m")
    if not box or not bottom or not top:
        return False
    bx, bz, bw, bd = [float(value) for value in box[:4]]
    if bw <= 0 or bd <= 0:
        return False
    tolerance = 0.25

    def inside(point: Sequence[float]) -> bool:
        return (
            bx - tolerance <= float(point[0]) <= bx + bw + tolerance
            and bz - tolerance <= float(point[1]) <= bz + bd + tolerance
        )

    if inside(top) or not inside(bottom):
        return False
    path = stair.get("path_m") or []
    rises = stair.get("path_rise") or []
    if len(path) >= 2 and len(rises) == len(path):
        stair["path_m"] = [list(point) for point in reversed(path)]
        stair["path_rise"] = [
            round(1.0 - float(value), 4) for value in reversed(rises)
        ]
    stair["bottom_m"], stair["top_m"] = list(top), list(bottom)
    return True


def _link_floor_stairs(per_floor: List[Dict]) -> List[str]:
    """Pair stairs that occupy the same footprint on consecutive storeys.

    Only paired stairs get real geometry and floor traversal: an unpaired
    staircase on the top storey would climb into a level that is not part of
    the reconstruction.
    """
    warnings: List[str] = []
    for lower_index in range(len(per_floor) - 1):
        upper_index = lower_index + 1
        lower = per_floor[lower_index]
        upper = per_floor[upper_index]
        lower_stairs = lower.get("stairs") or []
        upper_stairs = upper.get("stairs") or []
        used_upper = set()
        for stair in lower_stairs:
            stair.setdefault("render", False)
        for stair in upper_stairs:
            stair.setdefault("render", False)
        registration = upper.get("registration") or {}
        registered = registration.get("method") not in (None, "none")
        if not registered and (lower_stairs or upper_stairs):
            warnings.append(
                f"{upper.get('floor_label') or _floor_label(upper_index)}: staircases "
                "are not linked because this storey could not be registered against "
                "the storey below; walking them would leave the building footprint."
            )
        candidates = (
            [
                (
                    stair,
                    other,
                    _stair_match_score(
                        stair.get("bbox_m") or [], other.get("bbox_m") or []
                    ),
                )
                for stair in lower_stairs
                if not stair.get("ambiguous_width") and not stair.get("partial")
                for other in upper_stairs
                if not other.get("ambiguous_width")
            ]
            if registered
            else []
        )
        candidates.sort(key=lambda entry: entry[2], reverse=True)
        for lower_stair, upper_stair, score in candidates:
            if score < 0.45 or lower_stair.get("link_floor") is not None:
                continue
            upper_key = id(upper_stair)
            if upper_key in used_upper:
                continue
            used_upper.add(upper_key)

            if _orient_stair_for_landing(lower_stair, upper_stair):
                warnings.append(
                    f"{lower.get('floor_label') or _floor_label(lower_index)}: the "
                    "staircase climb direction was corrected so its top lands on "
                    f"{upper.get('floor_label') or _floor_label(upper_index)} where "
                    "that sheet draws the arriving treads."
                )

            # The top of the run has to land inside a real room on the upper
            # storey; otherwise walking up would put the player inside a wall
            # or outside the building.
            top_point = lower_stair.get("top_m") or []
            landing_room = None
            if len(top_point) >= 2:
                landing_room = next(
                    (
                        room
                        for room in upper.get("rooms") or []
                        if _point_in_room(
                            float(top_point[0]), float(top_point[1]), room, 0.4
                        )
                    ),
                    None,
                )

            lower_stair.update(
                {
                    "render": True,
                    "walkable": landing_room is not None,
                    "direction": "up",
                    "link_floor": upper_index,
                    "rise_m": FLOOR_HEIGHT_M,
                    "link_confidence": round(score, 3),
                    "top_landing_room": (
                        int(landing_room["id"]) if landing_room is not None else None
                    ),
                }
            )
            if landing_room is None:
                warnings.append(
                    f"{lower.get('floor_label') or _floor_label(lower_index)}: "
                    f"staircase top does not land inside a room on "
                    f"{upper.get('floor_label') or _floor_label(upper_index)}, so the "
                    "stair is drawn but not walkable."
                )
            down_stair = copy.deepcopy(lower_stair)
            down_stair.update(
                {
                    "render": False,
                    "walkable": lower_stair["walkable"],
                    "direction": "down",
                    "link_floor": lower_index,
                    "rise_m": FLOOR_HEIGHT_M,
                    "source_floor": lower_index,
                }
            )
            # The upper detection serves two links: it returns to this storey
            # and, when another storey exists above, it also climbs from it.
            # Keep it in place for the next pairing and add the return stair
            # beside it; the stair is drawn once, in the lower floor's GLB.
            if upper_index < len(per_floor) - 1:
                upper_stair["direction"] = "up"
                upper_stair["render"] = False
            upper_stairs.append(down_stair)
            opening_entries: List[Dict[str, Any]] = []
            upper_box = upper_stair.get("bbox_m") or []
            stairwell = None
            if len(upper_box) >= 4:
                ux, uz, uw, ud = [float(value) for value in upper_box[:4]]
                if uw > 0 and ud > 0:
                    # The upper sheet draws the stairwell exactly where the
                    # flight passes through its slab, so its bbox is the hole
                    # the architecture shows. Padding only absorbs the small
                    # registration tolerance between the two sheets.
                    stairwell = [
                        round(ux - 0.15, 3),
                        round(uz - 0.15, 3),
                        round(uw + 0.3, 3),
                        round(ud + 0.3, 3),
                    ]
            if stairwell is None:
                opening = lower_stair.get("opening_m")
                if opening:
                    # No stairwell drawing on the upper sheet to measure the
                    # hole; fall back to the padded footprint of the flight.
                    stairwell = [
                        round(float(opening[0]) - 0.15, 3),
                        round(float(opening[1]) - 0.15, 3),
                        round(float(opening[2]) + 0.3, 3),
                        round(float(opening[3]) + 0.3, 3),
                    ]
            if stairwell:
                opening_entries.append(
                    {
                        "id": lower_stair.get("id"),
                        "from_floor": lower_index,
                        "reason": "stairwell",
                        "rect_m": stairwell,
                    }
                )
            headroom = _stair_headroom(
                lower_stair, [entry["rect_m"] for entry in opening_entries]
            )
            if headroom["required"] and not headroom["clear"]:
                opening_entries.append(
                    {
                        "id": lower_stair.get("id"),
                        "from_floor": lower_index,
                        "reason": "headroom_repair",
                        "rect_m": headroom["required"],
                    }
                )
                warnings.append(
                    f"{lower.get('floor_label') or _floor_label(lower_index)}: "
                    "the upper slab opening did not clear the staircase headroom; "
                    "it was extended so a walker can pass under the slab."
                )
                headroom["clear"] = True
            if opening_entries:
                upper.setdefault("stair_openings", []).extend(opening_entries)
            lower_stair["headroom"] = {
                "clearance_m": (
                    round(float(headroom["clearance_m"]), 3)
                    if headroom["clearance_m"] is not None
                    else None
                ),
                "opening_clear": bool(headroom["clear"]),
            }
            warnings.append(
                f"{lower.get('floor_label') or _floor_label(lower_index)}: staircase "
                f"linked to {upper.get('floor_label') or _floor_label(upper_index)} "
                f"({lower_stair.get('treads', '?')} treads, rise {FLOOR_HEIGHT_M:.1f} m)."
            )
        # A detection on this storey that still has no direction is either a
        # staircase paired upward (kept for the storey above) or the raw
        # footprint of the run whose down copy was just created.  The latter adds
        # no traversal and would make the walker choose between two entries for
        # one flight, so it is dropped.
        down_copies = [
            stair for stair in upper_stairs if stair.get("direction") == "down"
        ]
        if down_copies:
            upper_stairs = [
                stair
                for stair in upper_stairs
                if stair.get("direction")
                or stair.get("link_floor") is not None
                or not any(
                    _stair_match_score(
                        stair.get("bbox_m") or [], other.get("bbox_m") or []
                    )
                    >= 0.45
                    for other in down_copies
                )
            ]
            upper["stairs"] = upper_stairs
        for stair in upper_stairs:
            if not stair.get("walkable"):
                warnings.append(
                    f"{upper.get('floor_label') or _floor_label(upper_index)}: a staircase "
                    "leads to a level outside this reconstruction and is left unwalkable."
                )
    return warnings


def _validate_cross_floor_navigation(
    floor_results: List[Dict], merged_graph: Dict
) -> Dict[str, Any]:
    """Verify that storeys are joined by walkable stairs in both directions.

    A one-way link would leave the player stranded on the upper storey, so an
    up-stair only counts as a floor connection when the upper storey carries
    its matching down-stair, the top of the run lands inside a real room, and
    the slab opening supplies headroom.
    """
    errors: List[str] = []
    warnings: List[str] = []
    links: List[Dict[str, Any]] = []
    stairs_by_floor: Dict[int, List[Dict]] = {
        int(result["index"]): list(result["plan"].get("stairs") or [])
        for result in floor_results
    }
    connected_floors = {0} if floor_results else set()
    for result in floor_results:
        index = int(result["index"])
        label = result.get("label") or _floor_label(index)
        for stair in stairs_by_floor.get(index, []):
            if str(stair.get("direction") or "up") != "up":
                continue
            link_floor = stair.get("link_floor")
            if link_floor is None:
                continue
            link_floor = int(link_floor)
            returns = [
                other
                for other in stairs_by_floor.get(link_floor, [])
                if str(other.get("direction")) == "down"
                and other.get("link_floor") == index
                and str(other.get("id")) == str(stair.get("id"))
            ]
            headroom = stair.get("headroom") or {}
            entry = {
                "floor": index,
                "floor_label": label,
                "link_floor": link_floor,
                "stair_id": stair.get("id"),
                "walkable": bool(stair.get("walkable")),
                "direction_round_trip": bool(returns),
                "top_landing_room": stair.get("top_landing_room"),
                "headroom_m": headroom.get("clearance_m"),
                "opening_clear": headroom.get("opening_clear"),
            }
            links.append(entry)
            if not stair.get("walkable"):
                warnings.append(
                    f"{label}: the staircase towards {_floor_label(link_floor)} is "
                    "rendered but not walkable; use the floor switcher for that storey."
                )
                continue
            if not returns:
                errors.append(
                    f"{label}: staircase climbs to {_floor_label(link_floor)} but no "
                    "return path exists on that storey, so the player would be "
                    "stranded."
                )
                continue
            if stair.get("top_landing_room") is None:
                errors.append(
                    f"{label}: staircase top does not land inside a room on "
                    f"{_floor_label(link_floor)}."
                )
                continue
            if headroom.get("opening_clear") is False:
                errors.append(
                    f"{label}: the slab opening does not clear the staircase "
                    "headroom."
                )
                continue
            connected_floors.add(link_floor)

    unconnected = [
        int(result["index"])
        for result in floor_results
        if int(result["index"]) not in connected_floors
    ]
    for index in unconnected:
        warnings.append(
            f"{_floor_label(index)}: no walkable staircase connects this storey to "
            "the ground floor; it is reachable only with the floor switcher."
        )
    cross_floor_reachable = bool(floor_results) and not unconnected and not errors
    return {
        "cross_floor_reachable": cross_floor_reachable,
        "links": links,
        "connected_floors": sorted(connected_floors),
        "unconnected_floors": unconnected,
        "spawn_room": merged_graph.get("spawn_room"),
        "reachable_rooms": len(merged_graph.get("reachable_rooms") or []),
        "errors": errors,
        "warnings": warnings,
    }


def _combine_floor_plans(per_floor: List[Dict]) -> Dict:
    """Merge individually parsed storeys into one plan for room-type review.

    Room and opening references are offset per floor so the confirmation screen
    can show a single flat list. The untouched per-floor parse results stay on
    disk; reconstruction builds each storey separately and stacks the scenes.
    """
    if not per_floor:
        raise ValueError("At least one parsed floor is required")
    footprint_widths = [
        float((plan.get("footprint_m") or {}).get("width") or 0.0) for plan in per_floor
    ]
    footprint_heights = [
        float((plan.get("footprint_m") or {}).get("height") or 0.0) for plan in per_floor
    ]
    combined: Dict[str, Any] = {
        "status": "completed",
        "multi_floor": True,
        "floor_count": len(per_floor),
        "image_dimensions": per_floor[0].get("image_dimensions"),
        "preprocessing": per_floor[0].get("preprocessing") or {},
        "deskew_deg": per_floor[0].get("deskew_deg"),
        "scale_pixels_per_meter": per_floor[0].get("scale_pixels_per_meter"),
        "scale_source": "per_floor",
        "scale_verified": all(bool(plan.get("scale_verified")) for plan in per_floor),
        "footprint_m": {
            "width": round(max(footprint_widths), 3),
            "height": round(max(footprint_heights), 3),
        },
        "rooms": [],
        "wall_segments": [],
        "doorways": [],
        "windows": [],
        "openings": [],
        "stairs": [],
        "label_hints": [],
        "warnings": [],
        "floors": [],
    }
    for index, plan in enumerate(per_floor):
        offset = _floor_room_offset(index)
        label = plan.get("floor_label") or _floor_label(index)
        combined["floors"].append(
            {
                "index": index,
                "label": label,
                "image_dimensions": plan.get("image_dimensions"),
                "scale_pixels_per_meter": plan.get("scale_pixels_per_meter"),
                "scale_source": plan.get("scale_source"),
                "scale_verified": bool(plan.get("scale_verified")),
                "registration": plan.get("registration"),
                "confidence": plan.get("confidence"),
                "footprint_m": plan.get("footprint_m"),
                "source_filename": plan.get("source_filename"),
                "page_index": int(plan.get("page_index") or 0),
                "room_ids": [
                    int(room["id"]) + offset for room in plan.get("rooms") or []
                ],
            }
        )
        for room in plan.get("rooms") or []:
            entry = copy.deepcopy(room)
            entry["local_id"] = int(room["id"])
            entry["id"] = int(room["id"]) + offset
            entry["floor"] = index
            entry["floor_label"] = label
            combined["rooms"].append(entry)
        for wall in plan.get("wall_segments") or []:
            entry = copy.deepcopy(wall)
            entry["floor"] = index
            entry["floor_label"] = label
            combined["wall_segments"].append(entry)
        for doorway in plan.get("doorways") or []:
            entry = copy.deepcopy(doorway)
            entry["floor"] = index
            entry["floor_label"] = label
            entry["rooms"] = [
                None if room_id is None else int(room_id) + offset
                for room_id in (doorway.get("rooms") or [])
            ]
            combined["doorways"].append(entry)
        for window in plan.get("windows") or []:
            entry = copy.deepcopy(window)
            entry["floor"] = index
            entry["floor_label"] = label
            room_id = window.get("room")
            if room_id is not None:
                entry["room"] = int(room_id) + offset
            combined["windows"].append(entry)
        for opening in plan.get("openings") or []:
            entry = copy.deepcopy(opening)
            entry["floor"] = index
            entry["floor_label"] = label
            if "rooms" in entry and entry["rooms"] is not None:
                entry["rooms"] = [
                    None if room_id is None else int(room_id) + offset
                    for room_id in entry["rooms"]
                ]
            if entry.get("room") is not None:
                entry["room"] = int(entry["room"]) + offset
            combined["openings"].append(entry)
        for stair in plan.get("stairs") or []:
            entry = copy.deepcopy(stair)
            entry["floor"] = index
            entry["floor_label"] = label
            combined["stairs"].append(entry)
        for hint in plan.get("label_hints") or []:
            entry = copy.deepcopy(hint)
            entry["room_id"] = int(hint["room_id"]) + offset
            entry["floor"] = index
            entry["floor_label"] = label
            combined["label_hints"].append(entry)
        for warning in plan.get("warnings") or []:
            combined["warnings"].append(f"{label}: {warning}")
    for key in ("wall_segments", "doorways", "windows", "openings"):
        for position, entry in enumerate(combined[key]):
            entry["id"] = position
    reference_footprint = per_floor[0].get("footprint_m") or {}
    ref_width = float(reference_footprint.get("width") or 0.0)
    ref_depth = float(reference_footprint.get("height") or 0.0)
    if ref_width > 0 and ref_depth > 0:
        for index, plan in enumerate(per_floor[1:], start=1):
            footprint = plan.get("footprint_m") or {}
            width = float(footprint.get("width") or 0.0)
            depth = float(footprint.get("height") or 0.0)
            if width <= 0 or depth <= 0:
                continue
            width_ratio = min(ref_width, width) / max(ref_width, width)
            depth_ratio = min(ref_depth, depth) / max(ref_depth, depth)
            if min(width_ratio, depth_ratio) < 0.88:
                label = plan.get("floor_label") or _floor_label(index)
                combined["warnings"].append(
                    f"{label}: exterior footprint {width:.2f} × {depth:.2f} m "
                    f"differs from the ground floor ({ref_width:.2f} × "
                    f"{ref_depth:.2f} m). Storeys can legitimately differ, but a "
                    "large difference can also mean the sheet was measured at a "
                    "different scale; check the registered outline in the walkthrough."
                )
    floor_confidences = [plan.get("confidence") or {} for plan in per_floor]
    overall_values = [
        float(entry["overall"])
        for entry in floor_confidences
        if entry.get("overall") is not None
    ]
    combined["confidence"] = {
        "overall": (
            round(sum(overall_values) / len(overall_values), 2)
            if overall_values
            else None
        ),
        "floors": [
            {"floor": index, "floor_label": _floor_label(index), **entry}
            for index, entry in enumerate(floor_confidences)
        ],
    }
    combined["warnings"] = list(dict.fromkeys(combined["warnings"]))
    return combined


def _validated_style(style: Optional[str], current: Optional[str] = None) -> str:
    from furniture_assets import STYLES

    value = (style or current or "modern").strip().lower()
    if value not in STYLES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported furnishing style {style!r}. "
            f"Choose one of: {', '.join(STYLES)}.",
        )
    return value


def _validated_variant(variant: Optional[int], current: Optional[int] = None) -> int:
    value = current if variant is None else variant
    try:
        value = int(value or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="variant must be an integer") from exc
    if not 0 <= value <= MAX_FURNISHING_VARIANT:
        raise HTTPException(
            status_code=400,
            detail=f"variant must be between 0 and {MAX_FURNISHING_VARIANT}",
        )
    return value


def _apply_room_type_confirmation(
    review: Dict,
    floor_plan_result: Dict,
    selections: List[Dict],
    style: str,
    variant: int,
):
    from room_types import apply_names, normalize_confirmed_types

    rooms = floor_plan_result.get("rooms") or []
    metadata = normalize_confirmed_types({"rooms": selections}, rooms)
    apply_names(metadata, rooms)
    existing = {
        int(entry["room_id"]): entry for entry in review.get("rooms") or []
    }
    updated_rooms = []
    for room_id in sorted(metadata):
        meta = metadata[room_id]
        updated_rooms.append(
            {
                **existing.get(room_id, {"room_id": room_id}),
                "room_id": room_id,
                "room_type": meta["room_type"],
                "name": meta["name"],
                "confidence": 1.0,
                "needs_confirmation": False,
                "source": "user",
                "alternatives": [],
                "reasons": ["Room type confirmed by the user."],
            }
        )
    assignments = [
        {
            "room_id": room_id,
            "room_type": meta["room_type"],
            "name": meta["name"],
        }
        for room_id, meta in sorted(metadata.items())
    ]
    return (
        {
            **review,
            "rooms": updated_rooms,
            "assignments": assignments,
            "status": "confirmed",
            "source": "user",
            "requires_confirmation": False,
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
            "style": style,
            "variant": variant,
        },
        metadata,
    )


def _public_job(job: Dict) -> Dict:
    payload = dict(job)
    payload.pop("floor_plan_path", None)
    payload.pop("floor_plan_paths", None)
    payload.pop("photo_paths", None)
    payload["job_id"] = payload.pop("id")
    payload["stage_label"] = STAGE_LABELS.get(payload.get("current_stage", ""), payload.get("current_stage"))
    payload["manifest_url"] = (
        f"/reconstructions/{payload['job_id']}/manifest"
        if payload.get("status") == JobStatus.COMPLETED
        else None
    )
    payload["scene_url"] = (
        f"/reconstructions/{payload['job_id']}/scene"
        if payload.get("status") == JobStatus.COMPLETED
        else None
    )
    payload["floor_plan_url"] = f"/reconstructions/{payload['job_id']}/floor-plan"
    payload["diagnostics_url"] = f"/reconstructions/{payload['job_id']}/diagnostics"
    has_room_types = _room_type_review_path(payload["job_id"]).is_file()
    payload["room_types_url"] = (
        f"/reconstructions/{payload['job_id']}/room-types" if has_room_types else None
    )
    has_manifest = (
        GEOMETRY_DIR / payload["job_id"] / "photo_manifest.json"
    ).is_file()
    payload["review_url"] = (
        f"/reconstructions/{payload['job_id']}/review" if has_manifest else None
    )
    if "room_type_review" not in payload or payload.get("room_type_review") is None:
        review = load_room_type_review(payload["job_id"]) if has_room_types else None
        payload["room_type_review"] = _room_type_summary(review)
    if payload.get("room_types") is None:
        payload["room_types"] = []
    payload["furniture_url"] = (
        f"/reconstructions/{payload['job_id']}/assets/furniture.json"
        if payload.get("status") == JobStatus.COMPLETED
        and (OUTPUT_DIR / payload["job_id"] / "furniture.json").is_file()
        else None
    )
    return payload


class PipelineCancelled(Exception):
    pass


class ReconstructionPipeline:
    """Orchestrates validation → parse → photos → geometry → validation."""

    def __init__(self):
        from geometry_builder import GeometryBuilder, write_manifest
        from improved_floor_plan_parser import ImprovedFloorPlanParser
        from photo_analyzer import PhotoAnalyzer
        from photogrammetry import PhotogrammetryEngine
        from scene_validator import SceneValidator

        self.parser = ImprovedFloorPlanParser()
        self.photo_analyzer = PhotoAnalyzer()
        self.photogrammetry = PhotogrammetryEngine()
        self.geometry_builder = GeometryBuilder()
        self.validator = SceneValidator()
        self.write_manifest = write_manifest

    def _check_cancelled(self, job_id: str):
        job = get_job(job_id) or {}
        if job.get("cancel_requested"):
            raise PipelineCancelled("Cancelled by user")

    def _set_stage(self, job_id: str, status: str):
        self._check_cancelled(job_id)
        job = get_job(job_id) or {}
        if job.get("status") == status:
            return
        progress = max(
            float(job.get("progress") or 0.0), STAGE_PROGRESS.get(status, 0.0)
        )
        update_job(
            job_id,
            status=status,
            current_stage=status,
            progress=progress,
            failed_stage=None,
            error_code=None,
        )
        log_event(job_id, f"{STAGE_LABELS.get(status, status)}")

    def _parser_progress(self, job_id: str):
        def callback(stage: str):
            mapped = PARSER_STAGE_MAP.get(stage)
            if mapped:
                self._set_stage(job_id, mapped)

        return callback

    def _geometry_progress(self, job_id: str):
        def callback(stage: str):
            mapped = GEOMETRY_STAGE_MAP.get(stage)
            if mapped:
                self._set_stage(job_id, mapped)

        return callback

    def _fail_job(
        self,
        job_id: str,
        failed_stage: str,
        error: str,
        error_code: Optional[str] = None,
        diagnostics: Optional[Dict] = None,
    ):
        job = get_job(job_id) or {}
        progress = float(job.get("progress") or 0.0)
        if failed_stage in STAGE_PROGRESS:
            progress = min(progress, STAGE_PROGRESS[failed_stage])
        update_job(
            job_id,
            status=JobStatus.FAILED,
            current_stage="failed",
            progress=progress,
            failed_stage=failed_stage,
            error_code=error_code,
            error=error,
            diagnostics=diagnostics if diagnostics is not None else job.get("diagnostics") or {},
        )
        log_event(job_id, f"Failed during {STAGE_LABELS.get(failed_stage, failed_stage)}: {error}")

    def _record_stage(
        self,
        job_id: str,
        stage_records: List[Dict],
        stage: str,
        status: str,
        detail: Optional[Dict] = None,
    ):
        stage_records.append(
            {
                "stage": stage,
                "status": status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **({"detail": detail} if detail else {}),
            }
        )
        update_job(job_id, stage_records=stage_records)

    @staticmethod
    def _repair_diagnostics(repair_result: Dict) -> Dict[str, Any]:
        repair_log = repair_result.get("repair_log") or {}
        normalization = repair_log.get("normalization") or {}
        attempts = repair_log.get("attempts") or []
        repairs = repair_log.get("repairs") or []
        return {
            "status": repair_log.get("status"),
            "error_code": repair_result.get("error_code"),
            "attempt_count": len(attempts),
            "repair_count": len(repairs),
            "conservative_fallback": bool(repair_log.get("conservative_fallback")),
            "normalization": {
                "valid": normalization.get("valid"),
                "repairs": (normalization.get("repairs") or [])[:40],
                "ambiguities": normalization.get("ambiguities") or [],
                "warnings": normalization.get("warnings") or [],
            },
            "repairs": repairs[-40:],
            "attempts_detail": [
                {
                    key: attempt.get(key)
                    for key in (
                        "attempt",
                        "phase",
                        "geometry_valid",
                        "navigation_available",
                        "errors",
                        "navigation",
                        "repairs",
                        "elapsed_s",
                    )
                }
                for attempt in attempts
            ],
            "unresolved": repair_log.get("unresolved") or [],
            "log_url": f"/reconstructions/{repair_log.get('job_id')}/assets/repair_log.json"
            if repair_log.get("job_id")
            else None,
        }

    def _persist_repair_artifacts(
        self,
        output_dir: Path,
        repair_result: Dict,
        validation: Optional[Dict],
    ) -> List[str]:
        """Write the developer artifacts even when the job cannot be published."""
        written: List[str] = []
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return written
        payloads = {
            "house_model.json": repair_result.get("house_model"),
            "repair_log.json": repair_result.get("repair_log"),
        }
        for name, payload in payloads.items():
            if not payload:
                continue
            try:
                (output_dir / name).write_text(json.dumps(payload, indent=2))
                written.append(name)
            except OSError:
                continue
        if validation is not None:
            try:
                (output_dir / "validation_report.json").write_text(
                    json.dumps(validation, indent=2)
                )
                written.append("validation_report.json")
            except OSError:
                pass
        return written

    async def run(
        self,
        job_id: str,
        floor_plan_path: str,
        photo_paths: List[str],
        num_floors: int,
        known_width: Optional[float],
        known_length: Optional[float],
        preprocessing: Optional[Dict] = None,
        manual_outline: Optional[Dict] = None,
    ):
        """Preparation stage: validate, parse, classify and stop for review."""
        await self.prepare(
            job_id,
            floor_plan_path,
            photo_paths,
            num_floors,
            known_width,
            known_length,
            preprocessing,
            manual_outline,
        )

    def _photo_manifest_for_job(
        self,
        job: Dict,
        job_id: str,
        photo_paths: List[str],
    ) -> Dict:
        from photo_manifest import (
            build_photo_manifest,
            load_photo_manifest,
        )

        inputs = (job.get("inputs") or {}).get("photos") or []
        stored = {Path(path).name for path in photo_paths}
        manifest = load_photo_manifest(job_id)
        if manifest and {
            photo["original"].get("stored_filename")
            for photo in manifest.get("photos", [])
        } == stored:
            return manifest
        if not inputs:
            inputs = []
            for index, raw_path in enumerate(photo_paths):
                path = Path(raw_path)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                inputs.append(
                    {
                        "original_filename": path.name,
                        "stored_filename": path.name,
                        "size_bytes": path.stat().st_size,
                        "sha256": digest,
                    }
                )
        return build_photo_manifest(
            job_id, job.get("property_id") or job_id, inputs, photo_paths
        )

    async def prepare(
        self,
        job_id: str,
        floor_plan_path: str,
        photo_paths: List[str],
        num_floors: int,
        known_width: Optional[float],
        known_length: Optional[float],
        preprocessing: Optional[Dict] = None,
        manual_outline: Optional[Dict] = None,
    ):
        import asyncio

        from photo_manifest import (
            ROOM_TYPES,
            included_photo_paths,
            save_photo_manifest,
            usable_photos,
        )
        from room_classifier import RoomClassifier
        from room_matcher import room_shells, suggest_assignments

        stage_records: List[Dict] = []
        try:
            job = get_job(job_id) or {}
            inputs = job.get("inputs") or {}

            self._set_stage(job_id, JobStatus.PREPROCESSING)
            validation = await self.parser.validate_inputs(floor_plan_path, photo_paths)
            diagnostics: Dict[str, Any] = {"input_validation": validation}
            update_job(job_id, diagnostics=diagnostics)
            if validation["errors"]:
                self._fail_job(
                    job_id,
                    JobStatus.PREPROCESSING,
                    "; ".join(validation["errors"]),
                    "invalid_inputs",
                    diagnostics,
                )
                return
            self._record_stage(
                job_id,
                stage_records,
                "input_validation",
                "completed",
                {
                    "valid_photos": validation["photos"]["valid_count"],
                    "input_photos": len(photo_paths),
                },
            )

            self._set_stage(job_id, JobStatus.DETECTING_ROOMS)
            if manual_outline:
                log_event(job_id, "Parsing user-supplied manual room outlines")
                floor_plan_result = await self.parser.parse_manual_outline(
                    job_id,
                    floor_plan_path,
                    known_width,
                    known_length,
                    manual_outline.get("rooms") or [],
                    manual_outline.get("doorways") or [],
                    manual_outline.get("wall_thickness_px"),
                    progress_callback=lambda stage: self._set_stage(job_id, stage),
                )
            else:
                floor_plan_result = await self.parser.parse_floor_plan(
                    job_id,
                    floor_plan_path,
                    known_width,
                    known_length,
                    progress_callback=lambda stage: self._set_stage(job_id, stage),
                    preprocessing=preprocessing,
                )
            self._check_cancelled(job_id)
            diagnostics["floor_plan"] = floor_plan_result
            update_job(job_id, diagnostics=diagnostics)
            if floor_plan_result.get("status") != "completed":
                self._fail_job(
                    job_id,
                    JobStatus.DETECTING_ROOMS,
                    floor_plan_result.get("error", "Floor plan parsing failed"),
                    floor_plan_result.get("error_code"),
                    diagnostics,
                )
                return
            prepared_plan_path = GEOMETRY_DIR / job_id / "floor_plan.json"
            prepared_plan_path.parent.mkdir(parents=True, exist_ok=True)
            prepared_plan_path.write_text(json.dumps(floor_plan_result, indent=2))
            self._record_stage(
                job_id,
                stage_records,
                "floor_plan_parse",
                "completed",
                {
                    "rooms": len(floor_plan_result["rooms"]),
                    "walls": len(floor_plan_result["wall_segments"]),
                    "doorways": len(floor_plan_result["doorways"]),
                    "scale_pixels_per_meter": floor_plan_result["scale_pixels_per_meter"],
                    "scale_source": floor_plan_result["scale_source"],
                    "scale_verified": bool(floor_plan_result.get("scale_verified")),
                },
            )
            log_event(
                job_id,
                f"Floor plan parsed: {len(floor_plan_result['rooms'])} rooms, "
                f"{len(floor_plan_result['wall_segments'])} walls, "
                f"{len(floor_plan_result['doorways'])} doorway(s)",
            )

            manifest = self._photo_manifest_for_job(job, job_id, photo_paths)
            ready = usable_photos(manifest)
            if not ready:
                self._fail_job(
                    job_id,
                    JobStatus.ANALYZING_PHOTOS,
                    "None of the uploaded photographs could be decoded",
                    "no_usable_photos",
                    diagnostics,
                )
                return

            self._set_stage(job_id, JobStatus.CLASSIFYING_PHOTOS)
            pending = [
                photo
                for photo in ready
                if (photo.get("classification") or {}).get("status") in {"pending", "unavailable"}
            ]
            if pending:
                classify_paths = [
                    str(INPUT_DIR / job_id / photo["original"]["stored_filename"])
                    for photo in pending
                ]
                results = await asyncio.to_thread(
                    RoomClassifier().classify_paths, classify_paths
                )
                for photo, result in zip(pending, results):
                    photo["classification"] = {
                        **result,
                        "classified_at": datetime.now(timezone.utc).isoformat(),
                    }
                log_event(
                    job_id,
                    f"Classified {len(pending)} photograph(s) with "
                    f"{results[0].get('model') if results else 'no model'}",
                )
            classifications = [
                photo.get("classification") or {} for photo in ready
            ]
            if any(item.get("status") in {"classified", "ambiguous"} for item in classifications):
                classifier_status = (
                    "completed"
                    if all(item.get("status") in {"classified", "ambiguous"} for item in classifications)
                    else "partial"
                )
            else:
                classifier_status = "unavailable"
            models = sorted(
                {item.get("model") for item in classifications if item.get("model")}
            )
            manifest["classifier"] = {
                "status": classifier_status,
                "model": models[0] if models else None,
                "labels": list(ROOM_TYPES),
                "classified_at": datetime.now(timezone.utc).isoformat(),
                "error": next(
                    (
                        item.get("error")
                        for item in classifications
                        if item.get("error")
                    ),
                    None,
                ),
            }

            self._set_stage(job_id, JobStatus.MATCHING_PHOTOS)
            rooms = room_shells(floor_plan_result)
            for photo in ready:
                photo["room_assignment"] = {
                    "room_id": None,
                    "confirmed": False,
                    "excluded": False,
                    "confirmed_at": None,
                }
            manifest["review"] = {
                "status": "pending",
                "confirmed_at": None,
                "room_types": {},
            }
            suggestions = {
                item["photo_id"]: item for item in suggest_assignments(rooms, manifest)
            }
            for photo in ready:
                suggestion = suggestions.get(photo["photo_id"]) or {}
                photo["match"] = {
                    "status": suggestion.get("status", "needs_review"),
                    "room_id": suggestion.get("room_id"),
                    "confidence": suggestion.get("confidence"),
                    "reason": suggestion.get("reason"),
                }
            save_photo_manifest(manifest)
            self._record_stage(
                job_id,
                stage_records,
                "photo_classification",
                classifier_status,
                {
                    "photos": len(ready),
                    "model": manifest["classifier"]["model"],
                    "ambiguous": sum(
                        1 for item in classifications if item.get("ambiguous")
                    ),
                },
            )
            self._record_stage(
                job_id,
                stage_records,
                "room_matching",
                "review_required",
                {
                    "rooms": len(rooms),
                    "photos": len(ready),
                    "auto_assigned": 0,
                },
            )

            from photo_manifest import match_summary

            summary = match_summary(manifest)
            diagnostics["photo_review"] = summary
            diagnostics["photos"] = {
                "total_photos": len(manifest.get("photos", [])),
                "analyzed_photos": len(ready),
                "classifier": manifest["classifier"],
                "errors": [
                    {
                        "file": photo["original"].get("original_filename"),
                        "error": "; ".join(photo["processing"].get("errors") or []),
                    }
                    for photo in manifest.get("photos", [])
                    if photo["processing"].get("status") == "rejected"
                ],
            }
            update_job(
                job_id,
                status=JobStatus.AWAITING_REVIEW,
                current_stage=JobStatus.AWAITING_REVIEW,
                progress=STAGE_PROGRESS[JobStatus.AWAITING_REVIEW],
                failed_stage=None,
                error=None,
                error_code=None,
                diagnostics=diagnostics,
                stage_records=stage_records,
                review_required=True,
                assignments_confirmed=False,
                photo_review_summary=summary,
                room_count=len(rooms),
                classifier=manifest["classifier"],
                warnings=list(floor_plan_result.get("warnings", [])),
                limitations=[],
                assets=[],
            )
            log_event(
                job_id,
                f"Awaiting photo review: {len(ready)} photo(s), {len(rooms)} room(s); "
                "no assignment is applied without user confirmation",
            )
        except PipelineCancelled:
            self._mark_cancelled(job_id)
        except Exception as exc:  # noqa: BLE001 - surface the real failure to the user
            self._mark_pipeline_error(job_id, exc)

    async def prepare_floor_plan(
        self,
        job_id: str,
        floor_plan_path: str,
        num_floors: int,
        known_width: Optional[float],
        known_length: Optional[float],
        preprocessing: Optional[Dict] = None,
        manual_outline: Optional[Dict] = None,
    ):
        """Parse the floor plan, infer room types and pause for confirmation."""
        import asyncio

        from room_types import infer_room_types

        stage_records = list((get_job(job_id) or {}).get("stage_records") or [])
        try:
            job = get_job(job_id) or {}
            self._set_stage(job_id, JobStatus.PARSING_FLOOR_PLAN)
            validation = await self.parser.validate_inputs(floor_plan_path)
            diagnostics: Dict[str, Any] = {"input_validation": validation}
            update_job(job_id, diagnostics=diagnostics)
            if validation["errors"]:
                self._fail_job(
                    job_id,
                    JobStatus.PARSING_FLOOR_PLAN,
                    "; ".join(validation["errors"]),
                    "invalid_inputs",
                    diagnostics,
                )
                return
            self._record_stage(
                job_id,
                stage_records,
                "input_validation",
                "completed",
                {
                    "floor_plan_valid": validation["floor_plan_valid"],
                    "photos_required": False,
                },
            )

            self._set_stage(job_id, JobStatus.DETECTING_ROOMS_OPENINGS)
            prepared_plan_path = GEOMETRY_DIR / job_id / "floor_plan.json"
            prepared_plan_path.parent.mkdir(parents=True, exist_ok=True)
            if manual_outline:
                log_event(job_id, "Parsing user-supplied manual room outlines")
                floor_plan_result = await self.parser.parse_manual_outline(
                    job_id,
                    floor_plan_path,
                    known_width,
                    known_length,
                    manual_outline.get("rooms") or [],
                    manual_outline.get("doorways") or [],
                    manual_outline.get("wall_thickness_px"),
                    progress_callback=self._parser_progress(job_id),
                )
                self._check_cancelled(job_id)
                if floor_plan_result.get("status") != "completed":
                    diagnostics["floor_plan"] = floor_plan_result
                    update_job(job_id, diagnostics=diagnostics)
                    self._fail_job(
                        job_id,
                        JobStatus.DETECTING_ROOMS_OPENINGS,
                        floor_plan_result.get("error", "Floor plan parsing failed"),
                        floor_plan_result.get("error_code"),
                        diagnostics,
                    )
                    return
                prepared_plan_path.write_text(json.dumps(floor_plan_result, indent=2))
                per_floor = [floor_plan_result]
            else:
                from improved_floor_plan_parser import pdf_page_count

                plan_paths = [
                    str(path)
                    for path in (job.get("floor_plan_paths") or [])
                    if Path(path).is_file()
                ]
                if not plan_paths:
                    plan_paths = [floor_plan_path]
                sources: List[Dict[str, Any]] = []
                for upload_index, path in enumerate(plan_paths):
                    if path.lower().endswith(".pdf"):
                        pages = max(1, pdf_page_count(Path(path)))
                        for page_index in range(pages):
                            sources.append(
                                {
                                    "path": path,
                                    "page_index": page_index,
                                    "upload_index": upload_index,
                                }
                            )
                    else:
                        sources.append(
                            {"path": path, "page_index": 0, "upload_index": upload_index}
                        )
                if len(sources) > MAX_FLOORS:
                    self._fail_job(
                        job_id,
                        JobStatus.PARSING_FLOOR_PLAN,
                        f"At most {MAX_FLOORS} floors can be reconstructed at once; "
                        f"{len(sources)} plan pages were supplied.",
                        "too_many_floors",
                        diagnostics,
                    )
                    return
                multi_floor = len(sources) > 1
                per_floor = []
                for index, source in enumerate(sources):
                    label = _floor_label(index)
                    source_name = Path(source["path"]).name
                    log_event(
                        job_id,
                        f"Parsing {label.lower()} ({source_name}"
                        + (
                            f", page {source['page_index'] + 1}"
                            if source_name.lower().endswith(".pdf")
                            else ""
                        )
                        + ")",
                    )
                    # Keep diagnostics for each storey in its own directory so
                    # the review screen can show the right plan per floor.
                    parser_job_id = f"{job_id}/floors/floor_{index}" if multi_floor else job_id
                    result = await self.parser.parse_floor_plan(
                        parser_job_id,
                        source["path"],
                        known_width if index == 0 else None,
                        known_length if index == 0 else None,
                        progress_callback=self._parser_progress(job_id),
                        preprocessing=preprocessing,
                        page_index=source["page_index"],
                        detect_partial_stairs=multi_floor,
                    )
                    self._check_cancelled(job_id)
                    if result.get("status") != "completed":
                        diagnostics["floor_plan"] = result
                        update_job(job_id, diagnostics=diagnostics)
                        self._fail_job(
                            job_id,
                            JobStatus.DETECTING_ROOMS_OPENINGS,
                            f"{label}: "
                            + result.get("error", "Floor plan parsing failed"),
                            result.get("error_code"),
                            diagnostics,
                        )
                        return
                    result["floor_index"] = index
                    result["floor_label"] = label
                    result["source_filename"] = source_name
                    if multi_floor:
                        if index == 0:
                            result["registration"] = {
                                "method": "reference",
                                "offset_m": [0.0, 0.0],
                                "confidence": 1.0,
                            }
                        else:
                            for message in _register_storey(per_floor[0], result):
                                log_event(job_id, message)
                                result["warnings"].append(message)
                    per_floor.append(result)
                    if multi_floor:
                        (
                            GEOMETRY_DIR
                            / job_id
                            / "floors"
                            / f"floor_{index}"
                            / "floor_plan.json"
                        ).write_text(json.dumps(result, indent=2))
                        (GEOMETRY_DIR / job_id / f"floor_plan_floor_{index}.json").write_text(
                            json.dumps(result, indent=2)
                        )
                    self._record_stage(
                        job_id,
                        stage_records,
                        "floor_plan_parse",
                        "completed",
                        {
                            "floor": index,
                            "floor_label": label,
                            "rooms": len(result["rooms"]),
                            "walls": len(result["wall_segments"]),
                            "doorways": len(result["doorways"]),
                            "windows": len(result.get("windows") or []),
                            "scale_pixels_per_meter": result["scale_pixels_per_meter"],
                            "scale_source": result["scale_source"],
                            "scale_verified": bool(result.get("scale_verified")),
                        },
                    )
                    log_event(
                        job_id,
                        f"{label} parsed: {len(result['rooms'])} rooms, "
                        f"{len(result['wall_segments'])} walls, "
                        f"{len(result['doorways'])} doorway(s), "
                        f"{len(result.get('windows') or [])} window(s)",
                    )

                if multi_floor:
                    for stair_warning in _link_floor_stairs(per_floor):
                        log_event(job_id, stair_warning)
                        per_floor[0]["warnings"].append(stair_warning)
                    for index, plan in enumerate(per_floor):
                        (
                            GEOMETRY_DIR
                            / job_id
                            / "floors"
                            / f"floor_{index}"
                            / "floor_plan.json"
                        ).write_text(json.dumps(plan, indent=2))
                        (GEOMETRY_DIR / job_id / f"floor_plan_floor_{index}.json").write_text(
                            json.dumps(plan, indent=2)
                        )
                    floor_plan_result = _combine_floor_plans(per_floor)
                    prepared_plan_path.write_text(
                        json.dumps(floor_plan_result, indent=2)
                    )
                    update_job(
                        job_id,
                        num_floors=len(per_floor),
                        floor_count=len(per_floor),
                        floors=_floor_summaries(per_floor),
                    )
                else:
                    floor_plan_result = per_floor[0]
                    prepared_plan_path.write_text(
                        json.dumps(floor_plan_result, indent=2)
                    )
                    update_job(job_id, num_floors=1, floor_count=1)
            diagnostics["floor_plan"] = (
                _floor_plan_diagnostics(per_floor) if len(per_floor) > 1 else floor_plan_result
            )
            update_job(job_id, diagnostics=diagnostics)

            self._set_stage(job_id, JobStatus.VALIDATING_ROOM_LAYOUT)
            rooms = floor_plan_result["rooms"]
            floor_by_room = {
                int(room["id"]): int(room.get("floor", 0)) for room in rooms
            }
            label_hints = floor_plan_result.get("label_hints") or []
            explicit = {
                int(hint["room_id"]): hint["room_type"]
                for hint in label_hints
                if hint.get("room_type")
            }
            label_names = {
                int(hint["room_id"]): hint["name"] for hint in label_hints if hint.get("name")
            }
            # Rooms the parser added from structural evidence (a stairwell around
            # a detected staircase) carry their type on the room itself because
            # no text label exists for them on the sheet.
            for room in rooms:
                room_id = int(room["id"])
                hint_type = room.get("room_type_hint")
                if hint_type and room_id not in explicit:
                    explicit[room_id] = hint_type
                hint_name = room.get("name_hint")
                if hint_name and room_id not in label_names:
                    label_names[room_id] = hint_name
            inference = await asyncio.to_thread(
                infer_room_types,
                rooms,
                floor_plan_result.get("doorways") or [],
                floor_plan_result.get("windows") or [],
                explicit or None,
                floor_plan_result.get("footprint_m"),
            )
            for assignment in inference.get("rooms") or []:
                room_id = int(assignment.get("room_id", -1))
                floor_index = floor_by_room.get(room_id, 0)
                assignment["floor"] = floor_index
                assignment["floor_label"] = _floor_label(floor_index)
                if room_id in label_names:
                    assignment["name"] = label_names[room_id]
                    assignment["label_text"] = label_names[room_id]
            review = {
                "schema_version": "1.0",
                "job_id": job_id,
                **inference,
                "floor_count": len(per_floor),
                "floors": _floor_summaries(per_floor),
                # The inferred types are a proposal: the user always confirms
                # them before furniture is placed.
                "requires_confirmation": True,
                "status": "pending",
                "confirmed_at": None,
                "assignments": [],
                "style": job.get("furnishing_style") or "modern",
                "variant": int(job.get("furnishing_variant") or 0),
            }
            save_room_type_review(job_id, review)
            self._record_stage(
                job_id,
                stage_records,
                "room_type_inference",
                "review_required",
                {
                    "rooms": len(rooms),
                    "uncertain_rooms": _room_type_summary(review)["uncertain_rooms"],
                    "source": inference.get("source"),
                },
            )
            diagnostics["room_types"] = {
                "source": inference.get("source"),
                "requires_confirmation": True,
            }
            update_job(
                job_id,
                status=JobStatus.AWAITING_ROOM_TYPES,
                current_stage=JobStatus.AWAITING_ROOM_TYPES,
                progress=STAGE_PROGRESS[JobStatus.AWAITING_ROOM_TYPES],
                failed_stage=None,
                error=None,
                error_code=None,
                diagnostics=diagnostics,
                stage_records=stage_records,
                review_required=True,
                assignments_confirmed=False,
                room_types_confirmed=False,
                room_types=[],
                room_type_review=_room_type_summary(review),
                room_count=len(rooms),
                warnings=list(floor_plan_result.get("warnings", [])),
                limitations=[],
                assets=[],
                furniture_count=0,
            )
            log_event(
                job_id,
                f"Awaiting room-type confirmation: {len(rooms)} room(s) detected; "
                "no furniture is placed before the user confirms the proposal",
            )
        except PipelineCancelled:
            self._mark_cancelled(job_id)
        except Exception as exc:  # noqa: BLE001 - surface the real failure to the user
            self._mark_pipeline_error(job_id, exc)

    async def reconstruct_furnished(
        self,
        job_id: str,
        style: Optional[str] = None,
        variant: Optional[int] = None,
    ):
        """Build and validate the furnished scene from confirmed room types."""
        import asyncio

        from furnishing import furnish_floor_plan
        from furniture_assets import STYLE_LABELS, STYLES
        from room_types import ROOM_TYPE_LABELS, apply_names, normalize_confirmed_types

        stage_records = list((get_job(job_id) or {}).get("stage_records") or [])
        try:
            job = get_job(job_id) or {}
            property_id = job.get("property_id") or job_id
            plan_path = GEOMETRY_DIR / job_id / "floor_plan.json"
            if not plan_path.is_file():
                self._fail_job(
                    job_id,
                    JobStatus.PARSING_FLOOR_PLAN,
                    "The prepared floor plan is missing; retry the job to parse it again",
                    "prepared_plan_missing",
                )
                return
            review = load_room_type_review(job_id)
            if not review:
                self._fail_job(
                    job_id,
                    JobStatus.AWAITING_ROOM_TYPES,
                    "Room types have not been reviewed for this job",
                    "room_types_required",
                )
                return
            if review.get("status") != "confirmed":
                self._fail_job(
                    job_id,
                    JobStatus.AWAITING_ROOM_TYPES,
                    "Room types have not been confirmed",
                    "room_types_required",
                )
                return
            floor_plan_result = json.loads(plan_path.read_text())
            rooms = floor_plan_result.get("rooms") or []
            try:
                room_metadata = normalize_confirmed_types(
                    {"rooms": review.get("assignments") or []},
                    rooms,
                    fallback=review.get("rooms"),
                )
            except ValueError as exc:
                self._fail_job(
                    job_id,
                    JobStatus.AWAITING_ROOM_TYPES,
                    str(exc),
                    "room_types_invalid",
                )
                return
            apply_names(room_metadata, rooms)
            for metadata in room_metadata.values():
                metadata["source"] = "user"

            style = (style or job.get("furnishing_style") or review.get("style") or "modern")
            if style not in STYLES:
                style = "modern"
            variant = int(
                variant
                if variant is not None
                else job.get("furnishing_variant") or review.get("variant") or 0
            )
            variant = max(0, min(variant, MAX_FURNISHING_VARIANT))
            update_job(
                job_id,
                room_types=_confirmed_room_types(review),
                room_types_confirmed=True,
                furnishing_style=style,
                furnishing_variant=variant,
            )
            self._record_stage(
                job_id,
                stage_records,
                "room_types",
                "confirmed",
                {"rooms": len(room_metadata), "source": "user"},
            )

            if floor_plan_result.get("multi_floor"):
                await self._reconstruct_multi_floor(
                    job_id,
                    job,
                    review,
                    floor_plan_result,
                    style,
                    variant,
                    stage_records,
                )
                return

            self._set_stage(job_id, JobStatus.OPTIMIZING_OPENINGS)

            from repair_engine import SceneRepairEngine

            def _plan_furnishing(
                plan, metadata, furnishing_style, furnishing_variant, allow_partial
            ):
                return furnish_floor_plan(
                    plan.get("rooms") or [],
                    metadata,
                    plan.get("doorways") or [],
                    plan.get("windows") or [],
                    furnishing_style,
                    furnishing_variant,
                    allow_partial=allow_partial,
                    stairs=plan.get("stairs") or [],
                )

            async def _furnish(
                plan, metadata, furnishing_style, furnishing_variant, allow_partial
            ):
                return await asyncio.to_thread(
                    _plan_furnishing,
                    plan,
                    metadata,
                    furnishing_style,
                    furnishing_variant,
                    allow_partial,
                )

            async def _build_scene(plan, planned_furnishing, furnishing_style):
                return await self.geometry_builder.build_geometry(
                    job_id,
                    plan,
                    {},
                    int(job.get("num_floors") or 1),
                    (job.get("known_dimensions") or {}).get("width_meters"),
                    (job.get("known_dimensions") or {}).get("length_meters"),
                    None,
                    progress_callback=self._geometry_progress(job_id),
                    photo_manifest=None,
                    room_metadata=room_metadata,
                    use_photo_floor_textures=False,
                    furnishing=planned_furnishing,
                    style=furnishing_style,
                )

            async def _validate_scene(geometry, plan, planned_furnishing):
                self._check_cancelled(job_id)
                return await self.validator.validate_scene(
                    job_id,
                    geometry,
                    photo_manifest=None,
                    floor_plan_result=plan,
                    furnishing=planned_furnishing,
                )

            def _repair_progress(event, payload):
                if event == "repair_attempt":
                    self._set_stage(job_id, JobStatus.OPTIMIZING_OPENINGS)
                    actions = ", ".join(payload.get("actions") or [])
                    log_event(
                        job_id,
                        "Automatic repair attempt "
                        f"{payload.get('attempt')}: {actions}",
                    )
                elif event == "repair_regenerate" and payload.get("rebuild"):
                    self._set_stage(job_id, JobStatus.GENERATING_GEOMETRY)
                elif event in ("repair_validate", "repair_conservative"):
                    self._set_stage(
                        job_id, JobStatus.VALIDATING_NAVIGATION_COLLISIONS
                    )

            repair_result = await SceneRepairEngine().run(
                job_id=job_id,
                plan=floor_plan_result,
                room_metadata=room_metadata,
                style=style,
                variant=variant,
                furnish=_furnish,
                build=_build_scene,
                validate=_validate_scene,
                progress=_repair_progress,
                log=lambda message: log_event(job_id, message),
                abort=lambda: bool((get_job(job_id) or {}).get("cancel_requested")),
            )
            self._check_cancelled(job_id)

            floor_plan_result = repair_result.get("plan") or floor_plan_result
            rooms = floor_plan_result.get("rooms") or rooms
            furnishing = repair_result.get("furnishing") or {}
            house_model = repair_result.get("house_model") or {}
            repair_log = repair_result.get("repair_log") or {}
            geometry_result = repair_result.get("geometry")
            validation_result = repair_result.get("validation") or {}
            if (
                geometry_result
                and (
                    not repair_result.get("ok")
                    or not validation_result.get("geometry_valid")
                )
                and _navigation_only_failure(validation_result)
            ):
                validation_result = _accept_degraded_navigation(validation_result)
                repair_result = {**repair_result, "ok": True}
                log_event(
                    job_id,
                    "Navigation is partial, but the scene is structurally valid and "
                    "will be published with unreachable rooms reported.",
                )
            if furnishing.get("variant") is not None:
                variant = int(furnishing.get("variant"))
            validation_result["scale_verified"] = bool(
                floor_plan_result.get("scale_verified")
            )
            repair_diagnostics = self._repair_diagnostics(repair_result)

            self._record_stage(
                job_id,
                stage_records,
                "furnishing_plan",
                "completed" if furnishing.get("items") else "failed",
                {
                    "style": style,
                    "variant": variant,
                    "items": len(furnishing.get("items") or []),
                    "rooms_furnished": (furnishing.get("summary") or {}).get(
                        "rooms_furnished", 0
                    ),
                    "rooms_unspecified": (furnishing.get("summary") or {}).get(
                        "rooms_unspecified", 0
                    ),
                    "repair_status": repair_log.get("status"),
                    "repair_attempts": repair_diagnostics["attempt_count"],
                },
            )
            log_event(
                job_id,
                f"Furnishing planned: {len(furnishing.get('items') or [])} item(s), "
                f"style {STYLE_LABELS.get(style, style)}, variant {variant}",
            )

            diagnostics: Dict[str, Any] = dict(job.get("diagnostics") or {})
            diagnostics["furnishing"] = {
                "style": style,
                "variant": variant,
                "summary": furnishing.get("summary"),
                "warnings": furnishing.get("warnings"),
            }
            diagnostics["repair"] = repair_diagnostics
            diagnostics["house_model"] = {
                "version": house_model.get("version"),
                "spawn": house_model.get("spawn"),
                "rooms": len(house_model.get("rooms") or []),
                "doorways": len(house_model.get("doorways") or []),
                "walls": len(house_model.get("walls") or []),
                "validation": house_model.get("validation"),
                "ambiguities": house_model.get("ambiguities") or [],
                "warnings": house_model.get("warnings") or [],
            }
            if geometry_result:
                diagnostics["geometry"] = {
                    key: geometry_result.get(key)
                    for key in (
                        "vertices_count",
                        "faces_count",
                        "collision_walls",
                        "collision_furniture",
                        "rooms_count",
                        "room_graph_edges",
                        "furniture_items",
                        "warnings",
                        "limitations",
                    )
                }
                self._record_stage(
                    job_id,
                    stage_records,
                    "geometry_build",
                    "completed",
                    {
                        "vertices": geometry_result["vertices_count"],
                        "faces": geometry_result["faces_count"],
                        "collision_walls": geometry_result["collision_walls"],
                        "collision_furniture": geometry_result["collision_furniture"],
                        "furniture_items": geometry_result["furniture_items"],
                        "primary_asset": "scene.glb",
                        "repair_status": repair_log.get("status"),
                    },
                )
                log_event(
                    job_id,
                    f"Geometry built: {geometry_result['vertices_count']} vertices, "
                    f"{geometry_result['faces_count']} faces, "
                    f"{geometry_result['furniture_items']} furniture item(s)",
                )
            else:
                self._record_stage(
                    job_id,
                    stage_records,
                    "geometry_build",
                    "failed",
                    {"error": repair_result.get("message")},
                )
            if validation_result:
                geometry_valid = bool(validation_result.get("geometry_valid"))
                self._record_stage(
                    job_id,
                    stage_records,
                    "scene_validation",
                    "completed" if geometry_valid else "failed",
                    {
                        "geometry_valid": geometry_valid,
                        "navigation_available": bool(
                            validation_result.get("navigation_available")
                        ),
                        "checks": validation_result.get("checks", {}),
                        "issues": (validation_result.get("stats") or {}).get(
                            "issues", []
                        )[:20],
                        "repair_attempts": repair_diagnostics["attempt_count"],
                    },
                )
            else:
                self._record_stage(
                    job_id,
                    stage_records,
                    "scene_validation",
                    "failed",
                    {
                        "error": (
                            "Scene validation could not run because the scene was not "
                            "generated."
                        )
                    },
                )
            update_job(job_id, diagnostics=diagnostics)

            warning_items = (
                list(floor_plan_result.get("warnings", []))
                + list(furnishing.get("warnings", []))
                + list((geometry_result or {}).get("warnings", []))
                + list(validation_result.get("warnings", []))
            )
            if repair_diagnostics["repair_count"]:
                warning_items.append(
                    f"Automatic repair applied {repair_diagnostics['repair_count']} "
                    "correction(s) before the final validation."
                )
            for ambiguity in repair_diagnostics["normalization"]["ambiguities"][:5]:
                message = ambiguity.get("message") or ambiguity.get("detail")
                if message:
                    warning_items.append(f"Structural ambiguity: {message}")
            warnings = list(dict.fromkeys(warning_items))
            limitations = list(
                dict.fromkeys((geometry_result or {}).get("limitations", []))
            )
            if validation_result.get("navigation_degraded"):
                limitations = list(
                    dict.fromkeys(
                        limitations
                        + [
                            "Some rooms stay visible but cannot be reached because a "
                            "connecting opening was not detected in the plan."
                        ]
                    )
                )
            room_payload = []
            label_map = dict(ROOM_TYPE_LABELS)
            review_rooms = {
                int(entry["room_id"]): entry for entry in review.get("rooms") or []
            }
            rooms_by_id = {int(room["id"]): room for room in rooms}
            furnishing_rooms = {
                int(entry["room_id"]): entry for entry in furnishing.get("rooms") or []
            }
            for room_id in sorted(room_metadata):
                metadata = room_metadata[room_id]
                review_entry = review_rooms.get(room_id, {})
                room = rooms_by_id.get(room_id, {})
                room_payload.append(
                    {
                        "room_id": room_id,
                        "name": metadata.get("name"),
                        "room_type": metadata.get("room_type"),
                        "room_type_label": label_map.get(metadata.get("room_type")),
                        "confidence": review_entry.get("confidence"),
                        "source": metadata.get("source", "user"),
                        "area_m2": room.get("area_m2"),
                        "bounds_m": room.get("bounds_m"),
                        "polygon": room.get("polygon"),
                        "furniture": [
                            item["id"]
                            for item in furnishing.get("items") or []
                            if int(item["room_id"]) == room_id
                        ],
                        "furnishing_status": (furnishing_rooms.get(room_id) or {}).get(
                            "status"
                        ),
                    }
                )
            concise_rooms = [
                {
                    "room_id": entry["room_id"],
                    "name": entry["name"],
                    "room_type": entry["room_type"],
                    "source": entry["source"],
                }
                for entry in room_payload
            ]

            if not repair_result.get("ok") or not validation_result.get("geometry_valid"):
                message = repair_result.get("message") or (
                    "Scene validation failed after automatic repair: "
                    + "; ".join(
                        validation_result.get("errors", ["unknown validation error"])
                    )
                )
                error_code = repair_result.get("error_code") or "scene_validation_failed"
                failed_stage = (
                    JobStatus.VALIDATING_NAVIGATION_COLLISIONS
                    if geometry_result and validation_result
                    else JobStatus.GENERATING_GEOMETRY
                )
                output_dir = Path(
                    (geometry_result or {}).get("output_dir") or (OUTPUT_DIR / job_id)
                )
                written = self._persist_repair_artifacts(
                    output_dir,
                    repair_result,
                    validation_result
                    or {
                        "status": "failed",
                        "geometry_valid": False,
                        "navigation_available": False,
                        "scale_verified": bool(floor_plan_result.get("scale_verified")),
                        "checks": {},
                        "errors": [message],
                        "warnings": warnings,
                        "stats": {},
                    },
                )
                repair_diagnostics["artifacts"] = written
                update_job(
                    job_id,
                    diagnostics={
                        **diagnostics,
                        "scene_validation": validation_result,
                        "repair": repair_diagnostics,
                        "furnishing": {
                            "style": style,
                            "variant": variant,
                            "summary": furnishing.get("summary"),
                        },
                    },
                    geometry_valid=False,
                    navigation_available=False,
                    assets=(geometry_result or {}).get("assets", []),
                    warnings=warnings,
                    limitations=limitations,
                    room_types=concise_rooms,
                    room_types_confirmed=True,
                    furniture_count=len(furnishing.get("items") or []),
                    furnishing_style=style,
                    furnishing_variant=variant,
                    error=message,
                    error_code=error_code,
                    failed_stage=failed_stage,
                    status=JobStatus.FAILED,
                    current_stage="failed",
                    progress=STAGE_PROGRESS.get(
                        failed_stage,
                        STAGE_PROGRESS[JobStatus.GENERATING_GEOMETRY],
                    ),
                )
                log_event(
                    job_id,
                    "Reconstruction failed after "
                    f"{repair_diagnostics['attempt_count']} automatic repair attempt(s): "
                    f"{message}",
                )
                return

            self._set_stage(job_id, JobStatus.LOADING_WALKTHROUGH)
            repair_diagnostics["artifacts"] = self._persist_repair_artifacts(
                Path(geometry_result["output_dir"]), repair_result, validation_result
            )
            collision = json.loads(
                (Path(geometry_result["output_dir"]) / "collision.json").read_text()
            )
            manifest_payload = {
                "schema_version": "3.0",
                "workflow": "floor_plan_only",
                "property_id": property_id,
                "job_id": job_id,
                "project_name": job.get("project_name"),
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "format": "glb",
                "primary_asset": "scene.glb",
                "assets": geometry_result["assets"],
                "scene": {
                    "bounds": geometry_result.get("geometry", {}).get("bounds"),
                    "floor_height": geometry_result["metadata"]["floor_height"],
                    "rooms": geometry_result["rooms_count"],
                    "doors": len(floor_plan_result.get("doorways") or []),
                    "windows": len(floor_plan_result.get("windows") or []),
                    "spawn": collision["spawn"],
                    "scale": geometry_result["metadata"]["scale"],
                    "approximate": not bool(floor_plan_result.get("scale_verified")),
                    "furnishing_style": style,
                    "furniture_count": len(furnishing.get("items") or []),
                },
                "method": geometry_result["metadata"]["method"],
                "room_types": room_payload,
                "rooms": room_payload,
                "room_assignments": room_payload,
                "furnishing": {
                    "style": style,
                    "style_label": furnishing.get("style_label"),
                    "variant": variant,
                    "summary": furnishing.get("summary"),
                    "limits": furnishing.get("limits"),
                    "materials": furnishing.get("materials"),
                },
                "furniture": furnishing.get("items") or [],
                "stats": {
                    "rooms": len(room_payload),
                    "furniture_items": len(furnishing.get("items") or []),
                    "collision_items": (furnishing.get("summary") or {}).get(
                        "collision_items"
                    ),
                },
                "inferred": geometry_result["metadata"].get("inferred", []),
                "provenance": {
                    "property_id": property_id,
                    "job_id": job_id,
                    "engine": {
                        "service": "RealEstAI Reconstruction Service",
                        "version": app.version,
                        "photographs_used": False,
                        "furniture": "procedural asset library + deterministic constraints",
                    },
                    "inputs": {
                        "floor_plan": (job.get("inputs") or {}).get("floor_plan"),
                        "num_floors": job.get("num_floors"),
                        "known_dimensions": job.get("known_dimensions"),
                        "room_types_confirmed": True,
                    },
                    "stages": stage_records,
                    "outputs": geometry_result["assets"],
                    "warnings": warnings,
                    "limitations": limitations,
                },
                "validation": {
                    "geometry_valid": validation_result["geometry_valid"],
                    "navigation_available": validation_result["navigation_available"],
                    "checks": validation_result.get("checks", {}),
                    "stats": validation_result.get("stats", {}),
                },
                "repair": {
                    "status": repair_diagnostics["status"],
                    "attempts": repair_diagnostics["attempt_count"],
                    "repair_count": repair_diagnostics["repair_count"],
                    "conservative_fallback": repair_diagnostics[
                        "conservative_fallback"
                    ],
                    "normalization": repair_diagnostics["normalization"],
                    "repairs": repair_diagnostics["repairs"],
                    "unresolved": repair_diagnostics["unresolved"],
                },
                "warnings": warnings,
                "limitations": limitations,
            }
            self.write_manifest(Path(geometry_result["output_dir"]), manifest_payload)
            self._record_stage(
                job_id,
                stage_records,
                "manifest",
                "written",
                {"assets": [asset["name"] for asset in geometry_result["assets"]]},
            )
            update_job(
                job_id,
                diagnostics={
                    **diagnostics,
                    "scene_validation": validation_result,
                    "repair": repair_diagnostics,
                    "furnishing": {
                        "style": style,
                        "variant": variant,
                        "summary": furnishing.get("summary"),
                        "warnings": furnishing.get("warnings"),
                    },
                },
                geometry_valid=True,
                navigation_available=bool(validation_result["navigation_available"]),
                scale_verified=bool(floor_plan_result.get("scale_verified")),
                warnings=warnings,
                limitations=limitations,
                assets=geometry_result["assets"],
                status=JobStatus.COMPLETED,
                current_stage=JobStatus.COMPLETED,
                progress=100,
                failed_stage=None,
                error_code=None,
                error=None,
                review_required=False,
                assignments_confirmed=False,
                room_count=len(rooms),
                room_types=concise_rooms,
                room_types_confirmed=True,
                room_type_review=_room_type_summary(review),
                furnishing_style=style,
                furnishing_variant=variant,
                furniture_count=len(furnishing.get("items") or []),
                stage_records=stage_records,
            )
            log_event(
                job_id,
                "Reconstruction completed: scene.glb validated "
                f"({geometry_result['faces_count']} faces, "
                f"{geometry_result['furniture_items']} furniture item(s), navigation "
                f"{'available' if validation_result['navigation_available'] else 'partial'})",
            )

        except PipelineCancelled:
            self._mark_cancelled(job_id)
        except Exception as exc:  # noqa: BLE001 - surface the real failure to the user
            self._mark_pipeline_error(job_id, exc)

    async def _reconstruct_multi_floor(
        self,
        job_id: str,
        job: Dict,
        review: Dict,
        floor_plan_result: Dict,
        style: str,
        variant: int,
        stage_records: List[Dict],
    ):
        """Build every storey separately, then publish a stacked multi-floor scene."""
        import asyncio

        from furnishing import furnish_floor_plan
        from repair_engine import SceneRepairEngine
        from room_types import apply_names, normalize_confirmed_types

        floor_entries = list(floor_plan_result.get("floors") or [])
        if not floor_entries:
            self._fail_job(
                job_id,
                JobStatus.GENERATING_GEOMETRY,
                "No parsed floors are available for this reconstruction",
                "multi_floor_plan_missing",
            )
            return
        property_id = job.get("property_id") or job_id
        output_root = OUTPUT_DIR / job_id
        output_root.mkdir(parents=True, exist_ok=True)
        known_dimensions = job.get("known_dimensions") or {}
        review_by_id = {
            int(entry["room_id"]): entry for entry in review.get("assignments") or []
        }
        review_rooms_by_id = {
            int(entry["room_id"]): entry for entry in review.get("rooms") or []
        }
        floor_results: List[Dict[str, Any]] = []
        warning_items: List[str] = []
        limitation_items: List[str] = []

        for entry in floor_entries:
            index = int(entry.get("index", 0))
            label = entry.get("label") or _floor_label(index)
            offset = _floor_room_offset(index)
            local_path = GEOMETRY_DIR / job_id / f"floor_plan_floor_{index}.json"
            if not local_path.is_file():
                self._fail_job(
                    job_id,
                    JobStatus.GENERATING_GEOMETRY,
                    f"{label}: the parsed floor plan is missing; retry the job",
                    "prepared_floor_missing",
                )
                return
            local_plan = json.loads(local_path.read_text())
            local_rooms = local_plan.get("rooms") or []
            selections = [
                {
                    "room_id": room_id - offset,
                    "room_type": meta["room_type"],
                    "name": meta.get("name"),
                }
                for room_id, meta in sorted(review_by_id.items())
                if offset <= room_id < offset + 1000
            ]
            fallback = [
                {
                    "room_id": room_id - offset,
                    "room_type": meta.get("room_type"),
                    "name": meta.get("name"),
                }
                for room_id, meta in sorted(review_rooms_by_id.items())
                if offset <= room_id < offset + 1000
            ]
            try:
                room_metadata = normalize_confirmed_types(
                    {"rooms": selections} if selections else None,
                    local_rooms,
                    fallback=fallback,
                )
            except ValueError as exc:
                self._fail_job(
                    job_id,
                    JobStatus.AWAITING_ROOM_TYPES,
                    f"{label}: {exc}",
                    "room_types_invalid",
                )
                return
            apply_names(room_metadata, local_rooms)
            for metadata in room_metadata.values():
                metadata["source"] = "user"

            floor_output = output_root / "floors" / f"floor_{index}"
            floor_output.mkdir(parents=True, exist_ok=True)

            async def _furnish(
                plan,
                metadata,
                furnishing_style,
                furnishing_variant,
                allow_partial,
            ):
                return await asyncio.to_thread(
                    furnish_floor_plan,
                    plan.get("rooms") or [],
                    metadata,
                    plan.get("doorways") or [],
                    plan.get("windows") or [],
                    furnishing_style,
                    furnishing_variant,
                    allow_partial=allow_partial,
                    stairs=plan.get("stairs") or [],
                )

            def _repair_progress(event, payload, _label=label):
                if event == "repair_attempt":
                    self._set_stage(job_id, JobStatus.OPTIMIZING_OPENINGS)
                    actions = ", ".join(payload.get("actions") or [])
                    log_event(
                        job_id,
                        f"{_label}: automatic repair attempt "
                        f"{payload.get('attempt')}: {actions}",
                    )
                elif event == "repair_regenerate" and payload.get("rebuild"):
                    self._set_stage(job_id, JobStatus.GENERATING_GEOMETRY)
                elif event in ("repair_validate", "repair_conservative"):
                    self._set_stage(
                        job_id, JobStatus.VALIDATING_NAVIGATION_COLLISIONS
                    )

            async def _build_floor(
                plan,
                planned_furnishing,
                furnishing_style,
                _output=floor_output,
                _metadata=room_metadata,
                _index=index,
            ):
                geometry = await self.geometry_builder.build_geometry(
                    job_id,
                    plan,
                    {},
                    1,
                    known_dimensions.get("width_meters") if _index == 0 else None,
                    known_dimensions.get("length_meters") if _index == 0 else None,
                    None,
                    progress_callback=self._geometry_progress(job_id),
                    photo_manifest=None,
                    room_metadata=_metadata,
                    use_photo_floor_textures=False,
                    furnishing=planned_furnishing,
                    style=furnishing_style,
                    output_dir=_output,
                )
                return geometry

            async def _validate_floor(geometry, plan, planned_furnishing):
                self._check_cancelled(job_id)
                return await self.validator.validate_scene(
                    job_id,
                    geometry,
                    photo_manifest=None,
                    floor_plan_result=plan,
                    furnishing=planned_furnishing,
                )

            log_event(job_id, f"{label}: planning furniture and geometry")
            repair_result = await SceneRepairEngine().run(
                job_id=job_id,
                plan=local_plan,
                room_metadata=room_metadata,
                style=style,
                variant=variant,
                furnish=_furnish,
                build=_build_floor,
                validate=_validate_floor,
                progress=_repair_progress,
                log=lambda message, _label=label: log_event(
                    job_id, f"{_label}: {message}"
                ),
                abort=lambda: bool((get_job(job_id) or {}).get("cancel_requested")),
            )
            self._check_cancelled(job_id)

            repaired_plan = repair_result.get("plan") or local_plan
            furnishing = repair_result.get("furnishing") or {}
            geometry_result = repair_result.get("geometry")
            validation_result = repair_result.get("validation") or {}
            if (
                geometry_result
                and (
                    not repair_result.get("ok")
                    or not validation_result.get("geometry_valid")
                )
                and _navigation_only_failure(validation_result)
            ):
                validation_result = _accept_degraded_navigation(validation_result)
                repair_result = {**repair_result, "ok": True}
                log_event(
                    job_id,
                    f"{label}: navigation is partial, but the scene is structurally valid "
                    "and will be published with unreachable rooms reported.",
                )
            repair_diagnostics = self._repair_diagnostics(repair_result)
            if (
                not repair_result.get("ok")
                or not geometry_result
                or not validation_result.get("geometry_valid")
            ):
                message = repair_result.get("message") or "; ".join(
                    validation_result.get("errors") or ["scene validation failed"]
                )
                self._persist_repair_artifacts(
                    floor_output, repair_result, validation_result
                )
                self._fail_job(
                    job_id,
                    JobStatus.VALIDATING_NAVIGATION_COLLISIONS
                    if geometry_result
                    else JobStatus.GENERATING_GEOMETRY,
                    f"{label}: {message}",
                    repair_result.get("error_code") or "scene_validation_failed",
                )
                return
            written = self._persist_repair_artifacts(
                floor_output, repair_result, validation_result
            )
            repair_diagnostics["artifacts"] = written
            floor_results.append(
                {
                    "index": index,
                    "label": label,
                    "offset": offset,
                    "y_offset": round(index * FLOOR_HEIGHT_M, 3),
                    "plan": repaired_plan,
                    "room_metadata": room_metadata,
                    "furnishing": furnishing,
                    "geometry": geometry_result,
                    "validation": validation_result,
                    "repair": repair_diagnostics,
                    "house_model": repair_result.get("house_model") or {},
                    "output_dir": floor_output,
                }
            )
            warning_items.extend(
                f"{label}: {warning}"
                for warning in (
                    list(repaired_plan.get("warnings") or [])
                    + list(furnishing.get("warnings") or [])
                    + list(geometry_result.get("warnings") or [])
                    + list(validation_result.get("warnings") or [])
                )
            )
            limitation_items.extend(
                f"{label}: {limitation}"
                for limitation in geometry_result.get("limitations") or []
            )
            if validation_result.get("navigation_degraded"):
                limitation_items.append(
                    f"{label}: some rooms stay visible but cannot be reached because a "
                    "connecting opening was not detected in the plan."
                )
            self._record_stage(
                job_id,
                stage_records,
                "geometry_build",
                "completed",
                {
                    "floor": index,
                    "floor_label": label,
                    "vertices": geometry_result["vertices_count"],
                    "faces": geometry_result["faces_count"],
                    "collision_walls": geometry_result["collision_walls"],
                    "collision_furniture": geometry_result["collision_furniture"],
                    "furniture_items": geometry_result["furniture_items"],
                    "primary_asset": f"floors/floor_{index}/scene.glb",
                    "repair_status": repair_diagnostics["status"],
                },
            )
            self._record_stage(
                job_id,
                stage_records,
                "scene_validation",
                "completed",
                {
                    "floor": index,
                    "floor_label": label,
                    "geometry_valid": bool(validation_result.get("geometry_valid")),
                    "navigation_available": bool(
                        validation_result.get("navigation_available")
                    ),
                },
            )
            log_event(
                job_id,
                f"{label} built: {geometry_result['vertices_count']} vertices, "
                f"{geometry_result['faces_count']} faces, "
                f"{geometry_result['furniture_items']} furniture item(s)",
            )

        if not floor_results:
            self._fail_job(
                job_id,
                JobStatus.GENERATING_GEOMETRY,
                "No floor could be reconstructed",
                "multi_floor_build_failed",
            )
            return

        self._set_stage(job_id, JobStatus.LOADING_WALKTHROUGH)
        merged = self._publish_multi_floor_scene(
            job_id, property_id, job, floor_results, floor_plan_result, style, variant
        )
        warning_items.extend(merged["warnings"])
        limitation_items.extend(merged["limitations"])

        self._record_stage(
            job_id,
            stage_records,
            "manifest",
            "written",
            {"assets": [asset["name"] for asset in merged["assets"]]},
        )
        floor_validations = [item.get("validation") or {} for item in floor_results]
        combined_checks: Dict[str, bool] = {}
        for validation in floor_validations:
            for key, ok in (validation.get("checks") or {}).items():
                combined_checks[key] = bool(combined_checks.get(key, True)) and bool(ok)
        staircase_summary = merged.get("stairs") or {}
        combined_checks["cross_floor_reachable"] = bool(
            staircase_summary.get("cross_floor_reachable")
        )
        combined_stats = {
            "floors": len(floor_results),
            "rooms": merged["room_count"],
            "doors": sum(
                int((validation.get("stats") or {}).get("doors") or 0)
                for validation in floor_validations
            ),
            "furniture_items": merged["furniture_count"],
            "walkable_stairs": sum(
                int(floor.get("walkable_stairs") or 0)
                for floor in merged.get("floors") or []
            ),
            "cross_floor_reachable": bool(
                staircase_summary.get("cross_floor_reachable")
            ),
        }
        scene_validation = {
            "status": "completed",
            "geometry_valid": all(
                bool(validation.get("geometry_valid"))
                for validation in floor_validations
            ),
            "navigation_available": all(
                bool(validation.get("navigation_available"))
                for validation in floor_validations
            ),
            "scale_verified": all(
                bool(item["plan"].get("scale_verified")) for item in floor_results
            ),
            "checks": combined_checks,
            "errors": [
                f"{item['label']}: {error}"
                for item in floor_results
                for error in (item["validation"].get("errors") or [])
            ],
            "warnings": merged["warnings"],
            "stats": combined_stats,
        }
        update_job(
            job_id,
            status=JobStatus.COMPLETED,
            current_stage=JobStatus.COMPLETED,
            progress=100,
            failed_stage=None,
            error=None,
            error_code=None,
            review_required=False,
            assignments_confirmed=False,
            diagnostics={
                **((get_job(job_id) or {}).get("diagnostics") or {}),
                "scene_validation": scene_validation,
                "furnishing": {
                    "style": style,
                    "variant": variant,
                    "summary": merged.get("furnishing_summary"),
                },
            },
            geometry_valid=all(bool(item["validation"].get("geometry_valid")) for item in floor_results),
            navigation_available=all(
                bool(item["validation"].get("navigation_available")) for item in floor_results
            ),
            scale_verified=all(
                bool(item["plan"].get("scale_verified")) for item in floor_results
            ),
            warnings=merged["warnings"],
            limitations=merged["limitations"],
            assets=merged["assets"],
            room_count=merged["room_count"],
            room_types=merged["room_types"],
            room_types_confirmed=True,
            room_type_review=_room_type_summary(review),
            furnishing_style=style,
            furnishing_variant=variant,
            furniture_count=merged["furniture_count"],
            floor_count=len(floor_results),
            num_floors=len(floor_results),
            floors=merged["floors"],
            stage_records=stage_records,
        )
        log_event(
            job_id,
            f"Multi-floor reconstruction completed: {len(floor_results)} storeys, "
            f"{merged['room_count']} rooms, {merged['furniture_count']} furniture item(s)",
        )

    def _publish_multi_floor_scene(
        self,
        job_id: str,
        property_id: str,
        job: Dict,
        floor_results: List[Dict[str, Any]],
        combined_plan: Dict,
        style: str,
        variant: int,
    ) -> Dict[str, Any]:
        """Merge per-floor artifacts into the root scene consumed by the frontend."""
        from furniture_assets import STYLE_LABELS
        from geometry_builder import build_asset_entries, confidence_provenance
        from room_types import ROOM_TYPE_LABELS

        output_root = OUTPUT_DIR / job_id
        floors = []
        merged_collision: Dict[str, Any] = {
            "units": "meters",
            "walls": [],
            "doors": [],
            "rooms": [],
            "furniture": [],
            "spawn": None,
            "footprint": {"width": 0.0, "height": 0.0},
            "stairs": [],
            "wall_height": None,
            "door_height": None,
            "furniture_style": style,
        }
        merged_graph: Dict[str, Any] = {
            "nodes": [],
            "edges": [],
            "spawn_room": None,
            "reachable_rooms": [],
            "connected": True,
            "navigation_available": True,
            "floors": [],
        }
        merged_furniture: List[Dict] = []
        merged_rooms: List[Dict] = []
        base_metadata: Dict[str, Any] = {}
        total_vertices = 0
        total_faces = 0
        total_doors = 0
        total_windows = 0
        total_items = 0
        warning_items: List[str] = []
        limitation_items: List[str] = []

        for result in floor_results:
            index = result["index"]
            offset = result["offset"]
            y_offset = result["y_offset"]
            floor_dir = result["output_dir"]
            collision = json.loads((floor_dir / "collision.json").read_text())
            graph = json.loads((floor_dir / "room_graph.json").read_text())
            metadata = json.loads((floor_dir / "metadata.json").read_text())
            if not base_metadata:
                base_metadata = metadata
            total_vertices += int(metadata.get("vertices") or 0)
            total_faces += int(metadata.get("faces") or 0)
            total_doors += int(metadata.get("doorways_included") or 0)
            total_windows += int(metadata.get("windows_included") or 0)
            total_items += len(result["furnishing"].get("items") or [])

            merged_collision["wall_height"] = merged_collision["wall_height"] or collision.get(
                "wall_height"
            )
            merged_collision["door_height"] = merged_collision["door_height"] or collision.get(
                "door_height"
            )
            for wall in collision.get("walls") or []:
                merged_collision["walls"].append(
                    {**wall, "floor": index, "floor_label": result["label"]}
                )
            for door in collision.get("doors") or []:
                merged_collision["doors"].append(
                    {
                        **door,
                        "rooms": [
                            None if room_id is None else int(room_id) + offset
                            for room_id in (door.get("rooms") or [])
                        ],
                        "floor": index,
                        "floor_label": result["label"],
                    }
                )
            for room in collision.get("rooms") or []:
                merged_collision["rooms"].append(
                    {
                        **room,
                        "id": int(room["id"]) + offset,
                        "floor": index,
                        "floor_label": result["label"],
                        "y_offset": y_offset,
                    }
                )
            for item in collision.get("furniture") or []:
                merged_collision["furniture"].append(
                    {
                        **item,
                        "item_id": f"f{index}_{item.get('item_id')}",
                        "room_id": int(item["room_id"]) + offset,
                        "floor": index,
                        "floor_label": result["label"],
                        "y_offset": y_offset,
                    }
                )
            for stair in collision.get("stairs") or []:
                merged_collision["stairs"].append(
                    {
                        **stair,
                        "floor": index,
                        "floor_label": result["label"],
                        "y_offset": y_offset,
                    }
                )

            for node in graph.get("nodes") or []:
                merged_graph["nodes"].append(
                    {
                        **node,
                        "id": int(node["id"]) + offset,
                        "floor": index,
                        "floor_label": result["label"],
                        "y_offset": y_offset,
                    }
                )
            for edge in graph.get("edges") or []:
                merged_graph["edges"].append(
                    {
                        **edge,
                        "from": int(edge["from"]) + offset,
                        "to": int(edge["to"]) + offset,
                        "floor": index,
                        "floor_label": result["label"],
                    }
                )
            merged_graph["reachable_rooms"].extend(
                int(room_id) + offset for room_id in graph.get("reachable_rooms") or []
            )
            merged_graph["connected"] = merged_graph["connected"] and bool(
                graph.get("connected")
            )
            merged_graph["navigation_available"] = merged_graph["navigation_available"] and bool(
                graph.get("navigation_available")
            )
            merged_graph["floors"].append(
                {
                    "index": index,
                    "label": result["label"],
                    "y_offset": y_offset,
                    "spawn_room": int(graph.get("spawn_room") or 0) + offset,
                    "connected": bool(graph.get("connected")),
                    "navigation_available": bool(graph.get("navigation_available")),
                    "reachable_rooms": [
                        int(room_id) + offset
                        for room_id in graph.get("reachable_rooms") or []
                    ],
                }
            )
            if merged_graph["spawn_room"] is None:
                spawn_room = graph.get("spawn_room")
                if spawn_room is not None:
                    merged_graph["spawn_room"] = int(spawn_room) + offset
            if merged_collision["spawn"] is None:
                spawn = dict(collision.get("spawn") or {})
                spawn_room = spawn.get("room_id")
                if spawn_room is not None:
                    spawn["room_id"] = int(spawn_room) + offset
                spawn["floor"] = index
                spawn["y_offset"] = y_offset
                merged_collision["spawn"] = spawn
            footprint = collision.get("footprint") or {}
            merged_collision["footprint"]["width"] = max(
                float(merged_collision["footprint"]["width"] or 0.0),
                float(footprint.get("width") or 0.0),
            )
            merged_collision["footprint"]["height"] = max(
                float(merged_collision["footprint"]["height"] or 0.0),
                float(footprint.get("height") or 0.0),
            )

            for item in result["furnishing"].get("items") or []:
                merged_furniture.append(
                    {
                        **item,
                        "id": f"f{index}_{item.get('id')}",
                        "room_id": int(item["room_id"]) + offset,
                        "floor": index,
                        "floor_label": result["label"],
                        "y_offset": y_offset,
                    }
                )
            rooms_by_id = {
                int(room["id"]): room for room in result["plan"].get("rooms") or []
            }
            for room_id, metadata_entry in sorted(result["room_metadata"].items()):
                room = rooms_by_id.get(room_id) or {}
                merged_rooms.append(
                    {
                        "room_id": room_id + offset,
                        "name": metadata_entry.get("name"),
                        "room_type": metadata_entry.get("room_type"),
                        "room_type_label": ROOM_TYPE_LABELS.get(
                            metadata_entry.get("room_type")
                        ),
                        "source": "user",
                        "area_m2": room.get("area_m2"),
                        "bounds_m": room.get("bounds_m"),
                        "polygon": room.get("polygon_m") or room.get("polygon"),
                        "floor": index,
                        "floor_label": result["label"],
                        "y_offset": y_offset,
                        "furniture": [
                            f"f{index}_{item.get('id')}"
                            for item in result["furnishing"].get("items") or []
                            if int(item["room_id"]) == room_id
                        ],
                    }
                )

            warning_items.extend(
                f"{result['label']}: {warning}"
                for warning in result["validation"].get("warnings") or []
            )
            limitation_items.extend(
                f"{result['label']}: {limitation}"
                for limitation in result["geometry"].get("limitations") or []
            )
            floors.append(
                {
                    "index": index,
                    "label": result["label"],
                    "y_offset": y_offset,
                    "rooms": len(result["plan"].get("rooms") or []),
                    "vertices": int(metadata.get("vertices") or 0),
                    "faces": int(metadata.get("faces") or 0),
                    "doorways": int(metadata.get("doorways_included") or 0),
                    "windows": int(metadata.get("windows_included") or 0),
                    "furniture_items": len(result["furnishing"].get("items") or []),
                    "geometry_valid": bool(
                        result["validation"].get("geometry_valid")
                    ),
                    "navigation_available": bool(
                        result["validation"].get("navigation_available")
                    ),
                    "scale": metadata.get("scale"),
                    "scale_source": result["plan"].get("scale_source"),
                    "registration": result["plan"].get("registration"),
                    "stairs": len(result["plan"].get("stairs") or []),
                    "walkable_stairs": sum(
                        1
                        for stair in result["plan"].get("stairs") or []
                        if stair.get("walkable")
                    ),
                    "spawn": collision.get("spawn"),
                    "asset_dir": f"floors/floor_{index}",
                    "model_url": f"/reconstructions/{job_id}/assets/floors/floor_{index}/scene.glb",
                }
            )

        limitation_items = list(
            dict.fromkeys(
                limitation_items
                + [
                    "Floors are stacked at a fixed 3.0 m storey height. Detected "
                    "staircases are reconstructed and walkable where they connect two "
                    "parsed storeys; ramps and lift cores are not modelled, so use the "
                    "floor switcher for those."
                ]
            )
        )

        merged_collision["footprint"] = {
            "width": round(merged_collision["footprint"]["width"], 3),
            "height": round(merged_collision["footprint"]["height"], 3),
        }
        merged_collision["rooms"].sort(key=lambda room: int(room["id"]))
        merged_graph["reachable_rooms"] = sorted(set(merged_graph["reachable_rooms"]))

        (output_root / "collision.json").write_text(
            json.dumps(merged_collision, indent=2)
        )
        (output_root / "room_graph.json").write_text(
            json.dumps(merged_graph, indent=2)
        )
        (output_root / "furniture.json").write_text(
            json.dumps(
                {
                    "status": "completed",
                    "style": style,
                    "style_label": STYLE_LABELS.get(style, style),
                    "variant": variant,
                    "items": merged_furniture,
                    "rooms": merged_rooms,
                    "summary": {
                        "rooms_total": len(merged_rooms),
                        "items_total": len(merged_furniture),
                        "floors": len(floor_results),
                    },
                    "multi_floor": True,
                },
                indent=2,
            )
        )
        house_models = [
            {
                "floor": result["index"],
                "floor_label": result["label"],
                "model": result["house_model"],
            }
            for result in floor_results
        ]
        (output_root / "house_model.json").write_text(
            json.dumps({"multi_floor": True, "floors": house_models}, indent=2)
        )

        cross_floor = _validate_cross_floor_navigation(floor_results, merged_graph)
        confidence_values = [
            float(value)
            for value in (
                (result["plan"].get("confidence") or {}).get("overall")
                for result in floor_results
            )
            if value is not None
        ]
        metadata = dict(base_metadata)
        metadata.update(
            {
                "job_id": job_id,
                "num_floors": len(floor_results),
                "floor_count": len(floor_results),
                "floor_height": base_metadata.get("floor_height"),
                "storey_height": FLOOR_HEIGHT_M,
                "rooms": len(merged_rooms),
                "vertices": total_vertices,
                "faces": total_faces,
                "doorways_included": total_doors,
                "windows_included": total_windows,
                "collision_walls": len(merged_collision["walls"]),
                "collision_furniture": len(merged_collision["furniture"]),
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "room_types": [
                    {
                        "room_id": entry["room_id"],
                        "name": entry["name"],
                        "room_type": entry["room_type"],
                        "source": "user",
                        "floor": entry["floor"],
                        "floor_label": entry["floor_label"],
                    }
                    for entry in merged_rooms
                ],
                "floors": floors,
                "furnishing": {
                    **(base_metadata.get("furnishing") or {}),
                    "style": style,
                    "style_label": STYLE_LABELS.get(style, style),
                    "variant": variant,
                    "items": len(merged_furniture),
                    "floor_variants": [
                        {
                            "floor": result["index"],
                            "label": result["label"],
                            "variant": int(
                                (result["furnishing"].get("variant") or variant)
                            ),
                            "items": len(result["furnishing"].get("items") or []),
                        }
                        for result in floor_results
                    ],
                },
                "inferred": list(
                    dict.fromkeys(
                        list(base_metadata.get("inferred") or [])
                        + [
                            "Each storey was parsed from its own plan sheet, "
                            "registered onto the ground floor's metric grid and "
                            "stacked at a fixed 3.0 m height. Staircases are real "
                            "detected geometry where a connecting storey exists; "
                            "ramps and lift cores are not modelled."
                        ]
                    )
                ),
                "stairs": {
                    "cross_floor_reachable": cross_floor["cross_floor_reachable"],
                    "links": cross_floor["links"],
                    "connected_floors": cross_floor["connected_floors"],
                    "unconnected_floors": cross_floor["unconnected_floors"],
                },
                "confidence": {
                    "overall": (
                        round(sum(confidence_values) / len(confidence_values), 2)
                        if confidence_values
                        else None
                    ),
                    "floors": [
                        {
                            "floor": result["index"],
                            "floor_label": result["label"],
                            **(result["plan"].get("confidence") or {}),
                            "provenance": confidence_provenance(
                                result["plan"].get("confidence")
                            ),
                        }
                        for result in floor_results
                    ],
                },
                "footprint_m": merged_collision["footprint"],
            }
        )
        # Point every floor at its own published sub-directory.
        metadata["method"] = dict(base_metadata.get("method") or {})
        metadata["method"]["multi_floor"] = {
            "strategy": "per-floor parse + per-floor 3D build, registered onto a "
            "shared metric grid and stacked at a fixed storey height in the viewer",
            "storey_height_m": FLOOR_HEIGHT_M,
            "scale_calibration": "per_sheet",
        }
        (output_root / "metadata.json").write_text(json.dumps(metadata, indent=2))

        root_errors = list(
            dict.fromkeys(
                [
                    f"{result['label']}: {error}"
                    for result in floor_results
                    for error in (result["validation"].get("errors") or [])
                ]
                + cross_floor["errors"]
            )
        )
        root_validation = {
            "status": "completed",
            "geometry_valid": all(
                bool(result["validation"].get("geometry_valid"))
                for result in floor_results
            ),
            "navigation_available": all(
                bool(result["validation"].get("navigation_available"))
                for result in floor_results
            ),
            "cross_floor_reachable": cross_floor["cross_floor_reachable"],
            "checks": {
                "floors_built": len(floor_results),
                "floors_valid": sum(
                    1
                    for result in floor_results
                    if result["validation"].get("geometry_valid")
                ),
                "stair_links": len(cross_floor["links"]),
                "stair_links_walkable": sum(
                    1 for link in cross_floor["links"] if link["walkable"]
                ),
                "cross_floor_reachable": cross_floor["cross_floor_reachable"],
            },
            "stairs": cross_floor["links"],
            "connected_floors": cross_floor["connected_floors"],
            "unconnected_floors": cross_floor["unconnected_floors"],
            "warnings": list(
                dict.fromkeys(warning_items + cross_floor["warnings"])
            ),
            "errors": root_errors,
            "stats": {
                "rooms": len(merged_rooms),
                "furniture_items": len(merged_furniture),
                "vertices": total_vertices,
                "faces": total_faces,
            },
        }
        warning_items = root_validation["warnings"]
        (output_root / "validation_report.json").write_text(
            json.dumps(root_validation, indent=2)
        )

        # Keep the legacy single-scene path working: scene.glb at the root is
        # the ground floor, while every storey is also published separately.
        shutil.copyfile(
            Path(floor_results[0]["output_dir"]) / "scene.glb",
            output_root / "scene.glb",
        )

        asset_names = [
            "scene.glb",
            "collision.json",
            "room_graph.json",
            "metadata.json",
            "house_model.json",
            "furniture.json",
            "validation_report.json",
        ]
        for result in floor_results:
            for name in (
                "scene.glb",
                "collision.json",
                "room_graph.json",
                "metadata.json",
                "house_model.json",
            ):
                asset_names.append(f"floors/floor_{result['index']}/{name}")
        assets = build_asset_entries(output_root, asset_names)

        manifest_payload = {
            "schema_version": "3.0",
            "workflow": "floor_plan_only",
            "multi_floor": True,
            "property_id": property_id,
            "job_id": job_id,
            "project_name": job.get("project_name"),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "format": "glb",
            "primary_asset": "scene.glb",
            "assets": assets,
            "floors": floors,
            "scene": {
                "bounds": base_metadata.get("method", {}).get("bounds"),
                "num_floors": len(floor_results),
                "floor_height": base_metadata.get("floor_height"),
                "storey_height": FLOOR_HEIGHT_M,
                "rooms": len(merged_rooms),
                "doors": total_doors,
                "windows": total_windows,
                "spawn": merged_collision["spawn"],
                "scale": base_metadata.get("scale"),
                "approximate": not all(
                    bool(result["plan"].get("scale_verified"))
                    for result in floor_results
                ),
                "furnishing_style": style,
                "furniture_count": len(merged_furniture),
            },
            "method": metadata["method"],
            "room_types": merged_rooms,
            "rooms": merged_rooms,
            "room_assignments": merged_rooms,
            "furnishing": metadata["furnishing"],
            "furniture": merged_furniture,
            "stats": {
                "rooms": len(merged_rooms),
                "furniture_items": len(merged_furniture),
                "floors": len(floor_results),
            },
            "inferred": metadata["inferred"],
            "provenance": {
                "property_id": property_id,
                "job_id": job_id,
                "engine": {
                    "service": "RealEstAI Reconstruction Service",
                    "version": app.version,
                    "photographs_used": False,
                    "furniture": "procedural asset library + deterministic constraints",
                },
                "inputs": {
                    "floor_plan": (job.get("inputs") or {}).get("floor_plan"),
                    "floor_plans": (job.get("inputs") or {}).get("floor_plans"),
                    "num_floors": len(floor_results),
                    "known_dimensions": job.get("known_dimensions"),
                    "room_types_confirmed": True,
                },
                "stages": list((get_job(job_id) or {}).get("stage_records") or []),
                "outputs": assets,
                "warnings": list(dict.fromkeys(warning_items)),
                "limitations": limitation_items,
            },
            "validation": root_validation,
            "confidence": metadata.get("confidence"),
            "stairs": metadata.get("stairs"),
            "repair": {
                "floors": [
                    {
                        "floor": result["index"],
                        "label": result["label"],
                        "status": result["repair"]["status"],
                        "attempts": result["repair"]["attempt_count"],
                        "repair_count": result["repair"]["repair_count"],
                        "conservative_fallback": result["repair"][
                            "conservative_fallback"
                        ],
                        "unresolved": result["repair"]["unresolved"],
                    }
                    for result in floor_results
                ],
            },
            "warnings": list(dict.fromkeys(warning_items)),
            "limitations": limitation_items,
        }
        self.write_manifest(output_root, manifest_payload)

        return {
            "assets": assets,
            "floors": floors,
            "room_count": len(merged_rooms),
            "stairs": metadata.get("stairs"),
            "room_types": [
                {
                    "room_id": entry["room_id"],
                    "name": entry["name"],
                    "room_type": entry["room_type"],
                    "source": "user",
                    "floor": entry["floor"],
                    "floor_label": entry["floor_label"],
                }
                for entry in merged_rooms
            ],
            "furniture_count": len(merged_furniture),
            "warnings": list(dict.fromkeys(warning_items)),
            "limitations": limitation_items,
        }

    async def reconstruct(self, job_id: str):
        """Reconstruction stage after the user has confirmed every assignment."""
        from photo_manifest import (
            apply_camera_poses,
            apply_photo_analysis,
            assignments_by_room,
            included_photo_paths,
            load_photo_manifest,
            match_summary,
            public_photo,
            save_photo_manifest,
            usable_photos,
        )
        from room_matcher import derive_room_metadata, room_shells

        stage_records = list((get_job(job_id) or {}).get("stage_records") or [])
        try:
            job = get_job(job_id) or {}
            property_id = job.get("property_id") or job_id
            inputs = job.get("inputs") or {}
            plan_path = GEOMETRY_DIR / job_id / "floor_plan.json"
            manifest = load_photo_manifest(job_id)
            if not plan_path.is_file():
                self._fail_job(
                    job_id,
                    JobStatus.PREPROCESSING,
                    "The prepared floor plan is missing; re-run photo preparation",
                    "prepared_plan_missing",
                )
                return
            if not manifest:
                self._fail_job(
                    job_id,
                    JobStatus.AWAITING_REVIEW,
                    "No photo manifest exists for this job; review photo assignments first",
                    "review_required",
                )
                return
            if (manifest.get("review") or {}).get("status") != "confirmed":
                self._fail_job(
                    job_id,
                    JobStatus.AWAITING_REVIEW,
                    "Photo assignments have not been confirmed",
                    "review_required",
                )
                return
            floor_plan_result = json.loads(plan_path.read_text())
            photo_paths = included_photo_paths(manifest)
            if not photo_paths:
                self._fail_job(
                    job_id,
                    JobStatus.ANALYZING_PHOTOS,
                    "No confirmed photographs are available for reconstruction",
                    "no_usable_photos",
                )
                return
            diagnostics: Dict[str, Any] = job.get("diagnostics") or {}

            self._set_stage(job_id, JobStatus.ANALYZING_PHOTOS)
            photo_result = await self.photo_analyzer.analyze_photos(
                job_id, photo_paths, floor_plan_result
            )
            apply_photo_analysis(manifest, photo_result)
            photo_result.pop("photos", None)  # keep job diagnostics small
            diagnostics["photos"] = photo_result
            update_job(job_id, diagnostics=diagnostics)
            self._record_stage(
                job_id,
                stage_records,
                "photo_analysis",
                "completed",
                {
                    "analysed_photos": photo_result["analyzed_photos"],
                    "texture_tiles": len(photo_result.get("textures", [])),
                    "overlap_assessment": photo_result["photogrammetry"]["assessment"],
                },
            )
            log_event(
                job_id,
                f"Photos analysed: {photo_result['analyzed_photos']} confirmed photo(s), "
                f"overlap assessment {photo_result['photogrammetry']['assessment']}",
            )

            self._set_stage(job_id, JobStatus.RECONSTRUCTING)
            photogrammetry_result = await self.photogrammetry.reconstruct(
                job_id, photo_paths, floor_plan_result
            )
            apply_camera_poses(manifest, photogrammetry_result)
            diagnostics["photogrammetry"] = {
                key: photogrammetry_result.get(key)
                for key in (
                    "status",
                    "engine",
                    "input_images",
                    "registered_images",
                    "registration_ratio",
                    "sparse_points",
                    "mean_reprojection_error_px",
                    "matched_pairs",
                    "inlier_matches",
                    "dense",
                    "warnings",
                    "errors",
                )
            }
            update_job(job_id, diagnostics=diagnostics)
            self._record_stage(
                job_id,
                stage_records,
                "photogrammetry",
                photogrammetry_result.get("status", "not_run"),
                {
                    "engine": photogrammetry_result.get("engine"),
                    "registered_images": photogrammetry_result.get("registered_images", 0),
                    "input_images": photogrammetry_result.get("input_images", 0),
                    "sparse_points": photogrammetry_result.get("sparse_points", 0),
                    "mean_reprojection_error_px": photogrammetry_result.get(
                        "mean_reprojection_error_px"
                    ),
                    "dense_status": (photogrammetry_result.get("dense") or {}).get("status"),
                    "duration_seconds": photogrammetry_result.get("duration_seconds"),
                },
            )
            log_event(
                job_id,
                "Photogrammetry: "
                f"{photogrammetry_result.get('status')} "
                f"({photogrammetry_result.get('registered_images', 0)}/"
                f"{photogrammetry_result.get('input_images', 0)} images registered, "
                f"dense {(photogrammetry_result.get('dense') or {}).get('status')})",
            )
            self._check_cancelled(job_id)

            self._set_stage(job_id, JobStatus.BUILDING_GEOMETRY)
            rooms = room_shells(floor_plan_result)
            room_metadata = derive_room_metadata(rooms, manifest)
            geometry_result = await self.geometry_builder.build_geometry(
                job_id,
                floor_plan_result,
                photo_result,
                int(job.get("num_floors") or 1),
                (job.get("known_dimensions") or {}).get("width_meters"),
                (job.get("known_dimensions") or {}).get("length_meters"),
                photogrammetry_result,
                progress_callback=lambda stage: self._set_stage(job_id, stage),
                photo_manifest=manifest,
                room_metadata=room_metadata,
                use_photo_floor_textures=bool(job.get("use_photo_floor_textures")),
            )
            diagnostics["geometry"] = {
                key: geometry_result.get(key)
                for key in (
                    "vertices_count",
                    "faces_count",
                    "collision_walls",
                    "rooms_count",
                    "room_graph_edges",
                    "textures",
                    "photogrammetry",
                    "warnings",
                    "limitations",
                )
            }
            update_job(job_id, diagnostics=diagnostics)
            self._record_stage(
                job_id,
                stage_records,
                "geometry_build",
                "completed",
                {
                    "vertices": geometry_result["vertices_count"],
                    "faces": geometry_result["faces_count"],
                    "collision_walls": geometry_result["collision_walls"],
                    "texture_sets": (geometry_result.get("textures") or {}).get("count", 0),
                    "primary_asset": "scene.glb",
                },
            )
            log_event(
                job_id,
                f"Geometry built: {geometry_result['vertices_count']} vertices, "
                f"{geometry_result['faces_count']} faces, "
                f"{(geometry_result.get('textures') or {}).get('count', 0)} room-scoped photo textures",
            )

            self._set_stage(job_id, JobStatus.VALIDATING_ASSETS)
            validation_result = await self.validator.validate_scene(
                job_id,
                geometry_result,
                photo_manifest=manifest,
                floor_plan_result=floor_plan_result,
            )
            validation_result["scale_verified"] = bool(floor_plan_result.get("scale_verified"))
            self._check_cancelled(job_id)

            warnings = list(
                dict.fromkeys(
                    floor_plan_result.get("warnings", [])
                    + photo_result.get("warnings", [])
                    + geometry_result.get("warnings", [])
                    + validation_result.get("warnings", [])
                    + [
                        f"{photo['original'].get('original_filename')}: "
                        f"{(photo.get('match') or {})['conflict']['message']}"
                        for photo in usable_photos(manifest)
                        if (photo.get("match") or {}).get("conflict")
                    ]
                )
            )
            limitations = list(dict.fromkeys(geometry_result.get("limitations", [])))
            self._record_stage(
                job_id,
                stage_records,
                "scene_validation",
                "completed" if validation_result["geometry_valid"] else "failed",
                {
                    "geometry_valid": validation_result["geometry_valid"],
                    "navigation_available": validation_result["navigation_available"],
                    "checks": validation_result.get("checks", {}),
                },
            )
            if not validation_result["geometry_valid"]:
                message = "Scene validation failed: " + "; ".join(
                    validation_result.get("errors", ["unknown validation error"])
                )
                update_job(
                    job_id,
                    diagnostics={**diagnostics, "scene_validation": validation_result},
                    geometry_valid=False,
                    navigation_available=False,
                    warnings=warnings,
                    limitations=limitations,
                    error=message,
                    error_code="scene_validation_failed",
                    failed_stage=JobStatus.VALIDATING_ASSETS,
                    status=JobStatus.FAILED,
                    current_stage="failed",
                    progress=STAGE_PROGRESS[JobStatus.VALIDATING_ASSETS],
                )
                log_event(job_id, message)
                return

            public_photos = [
                public_photo(job_id, photo) for photo in usable_photos(manifest)
            ]
            assignments = {
                str(room_id): [photo["photo_id"] for photo in photos]
                for room_id, photos in assignments_by_room(manifest).items()
            }
            manifest_payload = {
                "schema_version": "2.1",
                "property_id": property_id,
                "job_id": job_id,
                "project_name": job.get("project_name"),
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "format": "glb",
                "primary_asset": "scene.glb",
                "assets": geometry_result["assets"],
                "scene": {
                    "bounds": geometry_result.get("geometry", {}).get("bounds"),
                    "floor_height": geometry_result["metadata"]["floor_height"],
                    "rooms": geometry_result["rooms_count"],
                    "doors": len(floor_plan_result.get("doorways", [])),
                    "spawn": json.loads(
                        (Path(geometry_result["output_dir"]) / "collision.json").read_text()
                    )["spawn"],
                    "scale": geometry_result["metadata"]["scale"],
                    "approximate": not bool(floor_plan_result.get("scale_verified")),
                },
                "method": geometry_result["metadata"]["method"],
                "photogrammetry": geometry_result.get("photogrammetry"),
                "textures": geometry_result.get("textures"),
                "room_assignments": [
                    {
                        **metadata,
                        "photos": assignments.get(str(metadata["room_id"]), []),
                    }
                    for metadata in room_metadata.values()
                ],
                "photo_manifest": {
                    "schema_version": manifest.get("schema_version"),
                    "classifier": manifest.get("classifier"),
                    "review": manifest.get("review"),
                    "summary": match_summary(manifest),
                    "photos": public_photos,
                },
                "inferred": geometry_result["metadata"].get("inferred", []),
                "provenance": {
                    "property_id": property_id,
                    "job_id": job_id,
                    "engine": {
                        "service": "RealEstAI Reconstruction Service",
                        "version": app.version,
                        "photogrammetry": photogrammetry_result.get("engine"),
                        "room_classifier": manifest.get("classifier", {}).get("model"),
                    },
                    "inputs": inputs,
                    "stages": stage_records,
                    "outputs": geometry_result["assets"],
                    "warnings": warnings,
                    "limitations": limitations,
                },
                "validation": {
                    "geometry_valid": validation_result["geometry_valid"],
                    "navigation_available": validation_result["navigation_available"],
                    "checks": validation_result.get("checks", {}),
                    "stats": validation_result.get("stats", {}),
                },
                "warnings": warnings,
                "limitations": limitations,
            }
            self.write_manifest(Path(geometry_result["output_dir"]), manifest_payload)
            self._record_stage(
                job_id,
                stage_records,
                "manifest",
                "written",
                {"assets": [asset["name"] for asset in geometry_result["assets"]]},
            )

            update_job(
                job_id,
                diagnostics={**diagnostics, "scene_validation": validation_result},
                geometry_valid=True,
                navigation_available=bool(validation_result["navigation_available"]),
                scale_verified=bool(floor_plan_result.get("scale_verified")),
                warnings=warnings,
                limitations=limitations,
                assets=geometry_result["assets"],
                status=JobStatus.COMPLETED,
                current_stage=JobStatus.COMPLETED,
                progress=100,
                failed_stage=None,
                error_code=None,
                error=None,
                review_required=False,
                assignments_confirmed=True,
                photo_review_summary=match_summary(manifest),
                room_count=len(rooms),
                stage_records=stage_records,
            )
            log_event(
                job_id,
                "Reconstruction completed: scene.glb validated "
                f"({geometry_result['faces_count']} faces, navigation "
                f"{'available' if validation_result['navigation_available'] else 'partial'})",
            )

        except PipelineCancelled:
            self._mark_cancelled(job_id)
        except Exception as exc:  # noqa: BLE001 - surface the real failure to the user
            self._mark_pipeline_error(job_id, exc)

    def _mark_cancelled(self, job_id: str):
        job = get_job(job_id) or {}
        update_job(
            job_id,
            status=JobStatus.CANCELLED,
            current_stage="cancelled",
            progress=float(job.get("progress") or 0.0),
            error="Reconstruction cancelled by user",
            error_code="cancelled",
            failed_stage=None,
        )
        log_event(job_id, "Reconstruction cancelled")

    def _mark_pipeline_error(self, job_id: str, exc: Exception):
        import traceback

        detail = f"{exc}"
        log_event(job_id, f"Reconstruction failed: {detail}")
        log_event(job_id, traceback.format_exc())
        job = get_job(job_id) or {}
        failed_stage = job.get("current_stage")
        if failed_stage in (None, "failed", "cancelled", JobStatus.COMPLETED):
            failed_stage = JobStatus.PARSING_FLOOR_PLAN
        progress = float(job.get("progress") or 0.0)
        if failed_stage in STAGE_PROGRESS:
            progress = min(progress, STAGE_PROGRESS[failed_stage])
        update_job(
            job_id,
            status=JobStatus.FAILED,
            current_stage="failed",
            failed_stage=failed_stage,
            error_code="pipeline_error",
            error=detail,
            progress=progress,
            diagnostics={**(job.get("diagnostics") or {}), "error": detail},
        )


_pipeline: Optional[ReconstructionPipeline] = None


def get_pipeline() -> ReconstructionPipeline:
    global _pipeline
    if _pipeline is None:
        _pipeline = ReconstructionPipeline()
    return _pipeline


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------
@app.get("/")
async def root():
    return {
        "service": "RealEstAI Reconstruction Service",
        "version": app.version,
        "status": "operational",
        "jobs": len(load_jobs()),
    }


@app.get("/health")
async def health_check():
    import cv2
    import numpy
    import trimesh

    try:
        import pdf2image

        pdf2image_version = getattr(pdf2image, "__version__", "installed")
    except ImportError:
        pdf2image_version = None
    try:
        import mapbox_earcut

        earcut_version = getattr(mapbox_earcut, "__version__", "installed")
    except ImportError:
        earcut_version = None
    try:
        from photogrammetry import probe_pycolmap

        colmap = probe_pycolmap()
        pycolmap_version = colmap.get("version")
        colmap_cuda = bool(colmap.get("cuda"))
    except ImportError:
        pycolmap_version = None
        colmap_cuda = False
    try:
        import torch
        import transformers

        classifier_available = True
        classifier_versions = {
            "torch": torch.__version__,
            "transformers": transformers.__version__,
        }
    except ImportError:
        classifier_available = False
        classifier_versions = {}
    try:
        from furniture_assets import ASSETS, STYLES

        furnishing = {
            "asset_library_size": len(ASSETS),
            "styles": list(STYLES),
            "requires_external_vision_api": False,
        }
    except ImportError:
        furnishing = {}

    poppler = shutil.which("pdftoppm") is not None
    try:
        import pymupdf  # noqa: F401

        pymupdf_version = getattr(pymupdf, "__version__", "installed")
    except ImportError:
        pymupdf_version = None
    return {
        "status": "healthy",
        "dependencies": {
            "opencv": cv2.__version__,
            "numpy": numpy.__version__,
            "trimesh": trimesh.__version__,
            "mapbox_earcut": earcut_version,
            "pdf2image": pdf2image_version,
            "poppler": poppler,
            "pymupdf": pymupdf_version,
            "pdf_floor_plans": bool(
                (pdf2image_version and poppler) or pymupdf_version
            ),
            "pycolmap": pycolmap_version,
            "photogrammetry_available": pycolmap_version is not None,
            "photogrammetry_cuda": colmap_cuda,
            "dense_mvs_available": colmap_cuda,
            "room_classifier_available": classifier_available,
            "room_classifier": classifier_versions,
            "furnishing": furnishing,
        },
        "workspace": {
            "input_dir": str(INPUT_DIR),
            "geometry_dir": str(GEOMETRY_DIR),
            "output_dir": str(OUTPUT_DIR),
            "logs_dir": str(LOGS_DIR),
        },
    }


def _safe_stem(name: str) -> str:
    stem = Path(name or "photo").stem
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:60]
    return cleaned or "photo"


def _review_manifest(job_id: str):
    from photo_manifest import load_photo_manifest

    manifest = load_photo_manifest(job_id)
    if manifest is None:
        raise HTTPException(
            status_code=409,
            detail="Photo manifest is not available for this job yet",
        )
    return manifest


def _review_floor_plan(job_id: str) -> Dict:
    path = GEOMETRY_DIR / job_id / "floor_plan.json"
    if not path.is_file():
        raise HTTPException(
            status_code=409,
            detail="The floor plan has not been prepared for this job yet",
        )
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Prepared floor plan is malformed: {exc}"
        ) from exc


def _review_payload(job: Dict, manifest: Dict, floor_plan_result: Dict) -> Dict:
    from room_matcher import build_review_payload

    return build_review_payload(job, floor_plan_result, manifest)


async def _refresh_manifest_classification(job_id: str, manifest: Dict, photos: List[Dict]):
    import asyncio

    from photo_manifest import ROOM_TYPES, save_photo_manifest
    from room_classifier import RoomClassifier

    if not photos:
        return
    paths = [
        str(INPUT_DIR / job_id / photo["original"]["stored_filename"])
        for photo in photos
    ]
    results = await asyncio.to_thread(RoomClassifier().classify_paths, paths)
    classified_at = datetime.now(timezone.utc).isoformat()
    for photo, result in zip(photos, results):
        photo["classification"] = {**result, "classified_at": classified_at}
    ready = [
        photo
        for photo in manifest.get("photos", [])
        if photo.get("processing", {}).get("status") == "ready"
    ]
    statuses = [(photo.get("classification") or {}).get("status") for photo in ready]
    if any(status in {"classified", "ambiguous"} for status in statuses):
        classifier_status = (
            "completed"
            if all(status in {"classified", "ambiguous"} for status in statuses)
            else "partial"
        )
    else:
        classifier_status = "unavailable"
    models = sorted(
        {
            (photo.get("classification") or {}).get("model")
            for photo in ready
            if (photo.get("classification") or {}).get("model")
        }
    )
    manifest["classifier"] = {
        "status": classifier_status,
        "model": models[0] if models else None,
        "labels": list(ROOM_TYPES),
        "classified_at": classified_at,
        "error": next(
            (
                (photo.get("classification") or {}).get("error")
                for photo in ready
                if (photo.get("classification") or {}).get("error")
            ),
            None,
        ),
    }
    save_photo_manifest(manifest)


def _write_review_upload(job_id: str, upload: UploadFile, prefix: str) -> Dict:
    ext = Path(upload.filename or "photo").suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported photo format '{ext}'. Allowed: PNG, JPG, JPEG",
        )
    original_name = upload.filename or f"{prefix}{ext}"
    target = INPUT_DIR / job_id / f"{prefix}_{_safe_stem(original_name)}{ext}"
    size = 0
    digest = hashlib.sha256()
    with open(target, "wb") as handle:
        for chunk in iter(lambda: upload.file.read(1024 * 1024), b""):
            size += len(chunk)
            if size > MAX_PHOTO_BYTES:
                target.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=400,
                    detail=f"Photo {original_name} is larger than "
                    f"{MAX_PHOTO_BYTES // (1024 * 1024)} MB",
                )
            digest.update(chunk)
            handle.write(chunk)
    if size == 0:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Photo {original_name} is empty")
    return {
        "path": str(target),
        "stored_filename": target.name,
        "original_filename": original_name,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }


@app.post("/reconstructions", response_model=JobResponse, status_code=201)
async def create_reconstruction(
    background_tasks: BackgroundTasks,
    project_name: str = Form(...),
    floor_plan: Optional[UploadFile] = File(None),
    floor_plans: Optional[List[UploadFile]] = File(None),
    num_floors: int = Form(1),
    known_width: Optional[float] = Form(None),
    known_length: Optional[float] = Form(None),
    style: str = Form("modern"),
    property_id: Optional[str] = Form(None),
    photos: Optional[List[UploadFile]] = File(None),
):
    project_name = project_name.strip()
    if not project_name:
        raise HTTPException(status_code=400, detail="Project name is required")
    property_id = (property_id or "").strip()
    if not property_id:
        property_id = f"prop-{uuid.uuid4().hex[:12]}"
    if len(property_id) > 120:
        raise HTTPException(status_code=400, detail="Property ID must be 120 characters or fewer")
    if num_floors < 1 or num_floors > MAX_FLOORS:
        raise HTTPException(
            status_code=400,
            detail=f"Number of floors must be between 1 and {MAX_FLOORS}",
        )
    if known_width is not None and not (2 <= known_width <= 100):
        raise HTTPException(status_code=400, detail="Known width must be between 2 and 100 metres")
    if known_length is not None and not (2 <= known_length <= 100):
        raise HTTPException(status_code=400, detail="Known length must be between 2 and 100 metres")
    style = _validated_style(style)
    ignored_photos = len(photos or [])

    uploads = [
        upload
        for upload in ([floor_plan] if floor_plan is not None else []) + list(floor_plans or [])
        if upload is not None and (upload.filename or "").strip()
    ]
    if not uploads:
        raise HTTPException(status_code=400, detail="A floor plan is required")
    if len(uploads) > MAX_FLOORS:
        raise HTTPException(
            status_code=400,
            detail=f"At most {MAX_FLOORS} floor plans can be reconstructed at once",
        )

    allowed_plan = {".png", ".jpg", ".jpeg", ".pdf"}
    for upload in uploads:
        plan_ext = Path(upload.filename or "floor_plan").suffix.lower()
        if plan_ext not in allowed_plan:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported floor plan format '{plan_ext}'. "
                "Allowed: PNG, JPG, JPEG, PDF",
            )

    job_id = str(uuid.uuid4())
    job_dir = INPUT_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    stored_plans: List[Dict[str, Any]] = []
    try:
        for index, upload in enumerate(uploads):
            plan_ext = Path(upload.filename or "floor_plan").suffix.lower()
            stored_path = job_dir / f"floor_plan_{index}{plan_ext}"
            saved = 0
            plan_digest = hashlib.sha256()
            with open(stored_path, "wb") as handle:
                for chunk in iter(lambda: upload.file.read(1024 * 1024), b""):
                    saved += len(chunk)
                    if saved > MAX_FLOOR_PLAN_BYTES:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"{upload.filename or 'Floor plan'} is too large. "
                                f"Maximum {MAX_FLOOR_PLAN_BYTES // (1024 * 1024)} MB per floor"
                            ),
                        )
                    plan_digest.update(chunk)
                    handle.write(chunk)
            if stored_path.stat().st_size == 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"{upload.filename or 'Floor plan'} is empty",
                )
            stored_plans.append(
                {
                    "floor_index": index,
                    "floor_label": _floor_label(index),
                    "original_filename": upload.filename,
                    "stored_filename": stored_path.name,
                    "path": str(stored_path),
                    "size_bytes": stored_path.stat().st_size,
                    "sha256": plan_digest.hexdigest(),
                }
            )
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Failed to store uploads: {exc}") from exc

    floor_plan_path = Path(stored_plans[0]["path"])
    known_dimensions = {}
    if known_width:
        known_dimensions["width_meters"] = known_width
    if known_length:
        known_dimensions["length_meters"] = known_length
    inputs = {
        "property_id": property_id,
        "floor_plan": {
            "original_filename": stored_plans[0]["original_filename"],
            "stored_filename": stored_plans[0]["stored_filename"],
            "size_bytes": stored_plans[0]["size_bytes"],
            "sha256": stored_plans[0]["sha256"],
        },
        "floor_plans": [
            {key: value for key, value in plan.items() if key != "path"}
            for plan in stored_plans
        ],
        "photos": [],
        "photos_ignored": ignored_photos,
        "num_floors": len(stored_plans),
        "known_dimensions": known_dimensions,
    }

    now = datetime.now(timezone.utc).isoformat()
    job = {
        "id": job_id,
        "property_id": property_id,
        "status": JobStatus.QUEUED,
        "current_stage": JobStatus.QUEUED,
        "progress": 0.0,
        "created_at": now,
        "updated_at": now,
        "error": None,
        "project_name": project_name,
        "floor_plan_filename": stored_plans[0]["original_filename"],
        "floor_plan_filenames": [plan["original_filename"] for plan in stored_plans],
        "photo_count": 0,
        "num_floors": len(stored_plans),
        "floor_count": len(stored_plans),
        "known_dimensions": known_dimensions,
        "inputs": inputs,
        "stage_records": [],
        "diagnostics": {},
        "assets": [],
        "warnings": [],
        "limitations": [],
        "retry_count": 0,
        "cancel_requested": False,
        "floor_plan_path": str(floor_plan_path),
        "floor_plan_paths": [plan["path"] for plan in stored_plans],
        "photo_paths": [],
        "review_required": True,
        "assignments_confirmed": False,
        "photo_review_summary": None,
        "classifier": None,
        "use_photo_floor_textures": False,
        "room_types": [],
        "room_types_confirmed": False,
        "room_type_review": None,
        "furnishing_style": style,
        "furnishing_variant": 0,
        "furniture_count": 0,
    }
    with _JOBS_LOCK:
        jobs = _read_jobs_unlocked()
        jobs[job_id] = job
        _write_jobs_unlocked(jobs)
    log_event(
        job_id,
        f"Job created for '{project_name}' (floor-plan-only, "
        f"{len(stored_plans)} floor plan(s), style {style})"
        + (
            f"; {ignored_photos} photo(s) were supplied but are not required and "
            "were not stored"
            if ignored_photos
            else ""
        ),
    )

    background_tasks.add_task(
        get_pipeline().prepare_floor_plan,
        job_id,
        str(floor_plan_path),
        len(stored_plans),
        known_width,
        known_length,
    )
    return _public_job(job)


@app.get("/reconstructions", response_model=List[JobResponse])
async def list_reconstructions(status: Optional[str] = None, limit: int = 50):
    jobs = sorted(load_jobs().values(), key=lambda item: item.get("created_at", ""), reverse=True)
    if status:
        jobs = [job for job in jobs if job.get("status") == status]
    summaries = []
    for job in jobs[: max(1, min(limit, 200))]:
        payload = _public_job(job)
        payload["diagnostics"] = None
        payload["assets"] = None
        summaries.append(payload)
    return summaries


@app.get("/reconstructions/{job_id}", response_model=JobResponse)
async def get_reconstruction_status(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _public_job(job)


@app.post("/reconstructions/{job_id}/cancel", response_model=JobResponse)
async def cancel_reconstruction(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") in TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409, detail=f"Job already {job.get('status')} and cannot be cancelled"
        )
    update_job(job_id, cancel_requested=True)
    if job.get("status") in {
        JobStatus.AWAITING_ROOM_TYPES,
        JobStatus.AWAITING_REVIEW,
    }:
        update_job(
            job_id,
            status=JobStatus.CANCELLED,
            current_stage="cancelled",
            error="Reconstruction cancelled by user",
            error_code="cancelled",
        )
    log_event(job_id, "Cancellation requested")
    return _public_job(get_job(job_id) or job)


@app.post("/reconstructions/{job_id}/retry", response_model=JobResponse)
async def retry_reconstruction(
    job_id: str,
    background_tasks: BackgroundTasks,
    request: Optional[RetryRequest] = None,
):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    retryable = job.get("status") in {"failed", "cancelled"} or (
        job.get("status") == JobStatus.COMPLETED
        and job.get("navigation_available") is False
    )
    if not retryable:
        raise HTTPException(
            status_code=409,
            detail="Only failed, cancelled or partially navigable jobs can be retried",
        )
    preprocessing = request.preprocessing if request else None
    if preprocessing:
        unknown = set(preprocessing) - {"wall_polarity", "sealing"}
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown preprocessing option(s): {', '.join(sorted(unknown))}",
            )
        if preprocessing.get("wall_polarity", "auto") not in {"auto", "dark", "light"}:
            raise HTTPException(
                status_code=400,
                detail="wall_polarity must be one of auto, dark, light",
            )
        if preprocessing.get("sealing", "auto") not in {"auto", "minimal", "aggressive"}:
            raise HTTPException(
                status_code=400,
                detail="sealing must be one of auto, minimal, aggressive",
            )
    floor_plan_path = job.get("floor_plan_path")
    if not floor_plan_path or not Path(floor_plan_path).exists():
        raise HTTPException(
            status_code=409,
            detail="The original floor plan is no longer available; create a new reconstruction",
        )
    from photo_manifest import load_photo_manifest

    photo_manifest = load_photo_manifest(job_id)
    prepared_plan = (GEOMETRY_DIR / job_id / "floor_plan.json").is_file()
    review = load_room_type_review(job_id)
    resume_furnished = bool(
        review
        and review.get("status") == "confirmed"
        and prepared_plan
        and not preprocessing
    )
    legacy_resume = bool(
        not review
        and job.get("assignments_confirmed")
        and photo_manifest
        and (photo_manifest.get("review") or {}).get("status") == "confirmed"
        and prepared_plan
        and not preprocessing
        and all(Path(path).exists() for path in (job.get("photo_paths") or []))
    )
    is_legacy = bool(photo_manifest) or bool(job.get("photo_paths"))
    update_job(
        job_id,
        status=JobStatus.QUEUED,
        current_stage=JobStatus.QUEUED,
        progress=0.0,
        error=None,
        error_code=None,
        failed_stage=None,
        diagnostics={},
        assets=[],
        warnings=[],
        limitations=[],
        cancel_requested=False,
        retry_preprocessing=preprocessing or {},
        retry_count=int(job.get("retry_count") or 0) + 1,
        review_required=not (resume_furnished or legacy_resume),
        assignments_confirmed=legacy_resume,
        room_types_confirmed=bool(resume_furnished),
        furniture_count=0 if not resume_furnished else job.get("furniture_count", 0),
    )
    log_event(
        job_id,
        "Retry requested (furnished reconstruction)"
        if resume_furnished
        else "Retry requested (legacy reconstruction)"
        if legacy_resume
        else "Retry requested (re-parse floor plan)",
    )
    if resume_furnished:
        background_tasks.add_task(
            get_pipeline().reconstruct_furnished,
            job_id,
            job.get("furnishing_style"),
            job.get("furnishing_variant"),
        )
    elif legacy_resume:
        background_tasks.add_task(get_pipeline().reconstruct, job_id)
    elif is_legacy:
        background_tasks.add_task(
            get_pipeline().run,
            job_id,
            floor_plan_path,
            job.get("photo_paths") or [],
            int(job.get("num_floors") or 1),
            (job.get("known_dimensions") or {}).get("width_meters"),
            (job.get("known_dimensions") or {}).get("length_meters"),
            preprocessing,
            job.get("manual_outline"),
        )
    else:
        background_tasks.add_task(
            get_pipeline().prepare_floor_plan,
            job_id,
            floor_plan_path,
            int(job.get("num_floors") or 1),
            (job.get("known_dimensions") or {}).get("width_meters"),
            (job.get("known_dimensions") or {}).get("length_meters"),
            preprocessing,
            job.get("manual_outline"),
        )
    return _public_job(get_job(job_id) or job)


@app.post("/reconstructions/{job_id}/manual-plan", response_model=JobResponse)
async def submit_manual_plan(
    job_id: str,
    request: ManualPlanRequest,
    background_tasks: BackgroundTasks,
):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    correctable = job.get("status") in {"failed", "cancelled"} or (
        job.get("status") == JobStatus.COMPLETED
        and job.get("navigation_available") is False
    )
    if not correctable:
        raise HTTPException(
            status_code=409,
            detail="Manual correction is only available for failed, cancelled or "
            "partially navigable jobs",
        )
    floor_plan_path = job.get("floor_plan_path")
    if not floor_plan_path or not Path(floor_plan_path).exists():
        raise HTTPException(
            status_code=409,
            detail="The original floor plan is no longer available; create a new reconstruction",
        )
    if not request.rooms:
        raise HTTPException(status_code=400, detail="At least one room outline is required")
    if len(request.rooms) > 40:
        raise HTTPException(status_code=400, detail="At most 40 room outlines are allowed")
    doorway_payload = []
    for doorway in request.doorways:
        if doorway.orientation not in {"horizontal", "vertical"}:
            raise HTTPException(
                status_code=400,
                detail="Doorway orientation must be horizontal or vertical",
            )
        if len(doorway.center_px) != 2:
            raise HTTPException(
                status_code=400,
                detail="Doorway center_px must contain two coordinates",
            )
        doorway_payload.append(
            {
                "orientation": doorway.orientation,
                "center_px": [float(value) for value in doorway.center_px],
                "width_px": doorway.width_px,
            }
        )
    manual_outline = {
        "rooms": [
            {"polygon_px": [[float(x), float(y)] for x, y in room.polygon_px]}
            for room in request.rooms
        ],
        "doorways": doorway_payload,
        "wall_thickness_px": request.wall_thickness_px,
    }
    update_job(
        job_id,
        status=JobStatus.QUEUED,
        current_stage=JobStatus.QUEUED,
        progress=0.0,
        error=None,
        error_code=None,
        failed_stage=None,
        diagnostics={},
        assets=[],
        warnings=[],
        limitations=[],
        cancel_requested=False,
        manual_outline=manual_outline,
        retry_preprocessing={},
        retry_count=int(job.get("retry_count") or 0) + 1,
        review_required=True,
        assignments_confirmed=False,
        photo_review_summary=None,
        room_types=[],
        room_types_confirmed=False,
        room_type_review=None,
        furniture_count=0,
    )
    log_event(job_id, "Manual room-outline correction submitted")
    background_tasks.add_task(
        get_pipeline().prepare_floor_plan,
        job_id,
        floor_plan_path,
        int(job.get("num_floors") or 1),
        (job.get("known_dimensions") or {}).get("width_meters"),
        (job.get("known_dimensions") or {}).get("length_meters"),
        None,
        manual_outline,
    )
    return _public_job(get_job(job_id) or job)


@app.get("/reconstructions/{job_id}/room-types")
async def get_room_types(job_id: str):
    from room_types import ROOM_TYPE_LABELS, ROOM_TYPES

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    review = load_room_type_review(job_id)
    if not review:
        raise HTTPException(
            status_code=409,
            detail="Room types are not available for this job yet",
        )
    floor_plan_result = _review_floor_plan(job_id)
    rooms_by_id = {
        int(room["id"]): room for room in floor_plan_result.get("rooms") or []
    }
    rooms = []
    for entry in review.get("rooms") or []:
        room_id = int(entry["room_id"])
        room = rooms_by_id.get(room_id) or {}
        rooms.append(
            {
                **entry,
                "area_m2": room.get("area_m2"),
                "bounds_m": room.get("bounds_m"),
                "polygon_m": room.get("polygon_m") or room.get("polygon"),
                "bounds_px": room.get("bounds_px"),
                "center_px": room.get("center_px"),
                "polygon_px": room.get("polygon_px"),
            }
        )
    labels = review.get("room_type_labels") or ROOM_TYPE_LABELS
    floors = []
    for entry in floor_plan_result.get("floors") or []:
        index = int(entry.get("index", 0))
        floors.append(
            {
                **entry,
                "preview_url": (
                    f"/reconstructions/{job_id}/floor-plans/{index}/preview"
                ),
                "normalized_plan_url": (
                    f"/reconstructions/{job_id}/floor-plans/{index}/preview"
                ),
            }
        )
    return {
        "job_id": job_id,
        "status": review.get("status"),
        "job_status": job.get("status"),
        "confirmed_at": review.get("confirmed_at"),
        "requires_confirmation": bool(review.get("requires_confirmation")),
        "source": review.get("source"),
        "notes": review.get("notes"),
        "multi_floor": bool(floor_plan_result.get("multi_floor")),
        "floor_count": len(floors) or 1,
        "floors": floors,
        "footprint_m": floor_plan_result.get("footprint_m") or review.get("footprint_m"),
        "footprint_px": floor_plan_result.get("footprint_px"),
        "image_dimensions": floor_plan_result.get("image_dimensions"),
        "scale_pixels_per_meter": floor_plan_result.get("scale_pixels_per_meter"),
        "rooms": rooms,
        "assignments": review.get("assignments") or [],
        "labels": [
            {"value": room_type, "label": labels.get(room_type, room_type)}
            for room_type in ROOM_TYPES
        ],
        "style": review.get("style") or job.get("furnishing_style"),
        "variant": review.get("variant") or job.get("furnishing_variant") or 0,
        "floor_plan_url": f"/reconstructions/{job_id}/floor-plan",
        "normalized_floor_plan_url": f"/reconstructions/{job_id}/diagnostics/floor_plan_normalized.png",
    }


def _queue_furnished_rebuild(
    job_id: str,
    background_tasks: BackgroundTasks,
    style: str,
    variant: int,
):
    update_job(
        job_id,
        status=JobStatus.QUEUED,
        current_stage=JobStatus.QUEUED,
        progress=0.0,
        error=None,
        error_code=None,
        failed_stage=None,
        assets=[],
        warnings=[],
        limitations=[],
        cancel_requested=False,
        review_required=False,
        room_types_confirmed=True,
        furnishing_style=style,
        furnishing_variant=variant,
        geometry_valid=None,
        navigation_available=None,
    )
    background_tasks.add_task(
        get_pipeline().reconstruct_furnished, job_id, style, variant
    )


def _review_is_editable(job: Dict) -> bool:
    return job.get("status") in {
        JobStatus.AWAITING_ROOM_TYPES,
        JobStatus.COMPLETED,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
    }


@app.post("/reconstructions/{job_id}/room-types", response_model=JobResponse)
async def confirm_room_types(
    job_id: str,
    request: ConfirmRoomTypesRequest,
    background_tasks: BackgroundTasks,
):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not _review_is_editable(job):
        raise HTTPException(
            status_code=409,
            detail=f"Room types cannot be changed while the job is {job.get('status')}",
        )
    review = load_room_type_review(job_id)
    if not review:
        raise HTTPException(
            status_code=409,
            detail="No room-type review exists for this job; parse the floor plan first",
        )
    floor_plan_result = _review_floor_plan(job_id)
    style = _validated_style(
        request.style, job.get("furnishing_style") or review.get("style")
    )
    variant = _validated_variant(
        request.variant,
        job.get("furnishing_variant")
        if job.get("furnishing_variant") is not None
        else review.get("variant"),
    )
    try:
        confirmed, _ = _apply_room_type_confirmation(
            review,
            floor_plan_result,
            [entry.model_dump() for entry in request.rooms],
            style,
            variant,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_room_type_review(job_id, confirmed)
    job = get_job(job_id) or job
    update_job(
        job_id,
        room_types=_confirmed_room_types(confirmed),
        room_types_confirmed=True,
        room_type_review=_room_type_summary(confirmed),
        room_count=len(confirmed.get("rooms") or []),
    )
    log_event(
        job_id,
        f"Room types confirmed for {len(confirmed.get('rooms') or [])} room(s); "
        f"style {style}, variant {variant}",
    )
    _queue_furnished_rebuild(job_id, background_tasks, style, variant)
    return _public_job(get_job(job_id) or job)


@app.post("/reconstructions/{job_id}/furnishings", response_model=JobResponse)
async def regenerate_furnishings(
    job_id: str,
    request: FurnishingRequest,
    background_tasks: BackgroundTasks,
):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not _review_is_editable(job):
        raise HTTPException(
            status_code=409,
            detail=f"Furnishings cannot be changed while the job is {job.get('status')}",
        )
    review = load_room_type_review(job_id)
    if not review:
        raise HTTPException(
            status_code=409,
            detail="No room-type review exists for this job; parse the floor plan first",
        )
    floor_plan_result = _review_floor_plan(job_id)
    style = _validated_style(
        request.style, job.get("furnishing_style") or review.get("style")
    )
    current_variant = (
        job.get("furnishing_variant")
        if job.get("furnishing_variant") is not None
        else review.get("variant") or 0
    )
    if request.regenerate and request.variant is None:
        variant = (int(current_variant) + 1) % (MAX_FURNISHING_VARIANT + 1)
    else:
        variant = _validated_variant(request.variant, current_variant)
    if request.room_types:
        try:
            review, _ = _apply_room_type_confirmation(
                review,
                floor_plan_result,
                [entry.model_dump() for entry in request.room_types],
                style,
                variant,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif review.get("status") != "confirmed":
        raise HTTPException(
            status_code=409,
            detail="Confirm room types before regenerating furnishing",
        )
    else:
        review = {**review, "style": style, "variant": variant}
    save_room_type_review(job_id, review)
    update_job(
        job_id,
        room_types=_confirmed_room_types(review),
        room_types_confirmed=review.get("status") == "confirmed",
        room_type_review=_room_type_summary(review),
    )
    log_event(
        job_id,
        f"Furnishing regeneration requested (style {style}, variant {variant})",
    )
    _queue_furnished_rebuild(job_id, background_tasks, style, variant)
    return _public_job(get_job(job_id) or job)


@app.patch("/reconstructions/{job_id}/rooms/{room_id}", response_model=JobResponse)
async def update_room_type(
    job_id: str,
    room_id: int,
    request: RoomUpdateRequest,
    background_tasks: BackgroundTasks,
):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not _review_is_editable(job):
        raise HTTPException(
            status_code=409,
            detail=f"Room types cannot be changed while the job is {job.get('status')}",
        )
    review = load_room_type_review(job_id)
    if not review:
        raise HTTPException(
            status_code=409,
            detail="No room-type review exists for this job; parse the floor plan first",
        )
    floor_plan_result = _review_floor_plan(job_id)
    room_ids = {int(room["id"]) for room in floor_plan_result.get("rooms") or []}
    if room_id not in room_ids:
        raise HTTPException(status_code=404, detail="Room not found in this floor plan")
    selections = review.get("assignments") or [
        {
            "room_id": int(entry["room_id"]),
            "room_type": entry.get("room_type"),
            "name": entry.get("name"),
        }
        for entry in review.get("rooms") or []
    ]
    if not selections:
        raise HTTPException(
            status_code=409, detail="No room-type selection exists for this job"
        )
    selections = [
        {
            "room_id": int(entry["room_id"]),
            "room_type": entry.get("room_type"),
            "name": entry.get("name"),
        }
        for entry in selections
    ]
    matched = False
    for entry in selections:
        if int(entry["room_id"]) == room_id:
            entry["room_type"] = request.room_type
            if request.name is not None:
                entry["name"] = request.name
            matched = True
            break
    if not matched:
        raise HTTPException(status_code=404, detail="Room not found in this review")
    style = _validated_style(
        None, job.get("furnishing_style") or review.get("style")
    )
    variant = _validated_variant(
        None,
        job.get("furnishing_variant")
        if job.get("furnishing_variant") is not None
        else review.get("variant"),
    )
    try:
        confirmed, _ = _apply_room_type_confirmation(
            review, floor_plan_result, selections, style, variant
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_room_type_review(job_id, confirmed)
    update_job(
        job_id,
        room_types=_confirmed_room_types(confirmed),
        room_types_confirmed=True,
        room_type_review=_room_type_summary(confirmed),
    )
    log_event(
        job_id,
        f"Room {room_id} changed to {request.room_type}; rebuild requested",
    )
    _queue_furnished_rebuild(job_id, background_tasks, style, variant)
    return _public_job(get_job(job_id) or job)


@app.get("/reconstructions/{job_id}/manifest")
async def get_manifest(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail=f"Manifest not available. Job status: {job.get('status')}",
        )
    manifest_path = OUTPUT_DIR / job_id / "manifest.json"
    if not manifest_path.exists():
        raise HTTPException(
            status_code=409,
            detail=f"No manifest available. Job status: {job.get('status')}",
        )
    return json.loads(manifest_path.read_text())


@app.get("/reconstructions/{job_id}/scene")
async def get_scene_metadata(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail=f"Scene not available. Job status: {job.get('status')} "
            f"({job.get('progress', 0):.0f}%)",
        )
    output_dir = OUTPUT_DIR / job_id
    furniture = None
    furniture_path = output_dir / "furniture.json"
    if furniture_path.is_file():
        try:
            furniture = json.loads(furniture_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Furniture layout is malformed: {exc}",
            ) from exc
    try:
        collision = json.loads((output_dir / "collision.json").read_text())
        room_graph = json.loads((output_dir / "room_graph.json").read_text())
        metadata = json.loads((output_dir / "metadata.json").read_text())
        manifest = json.loads((output_dir / "manifest.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Scene assets are missing or malformed: {exc}",
        ) from exc
    floors = []
    for entry in metadata.get("floors") or []:
        index = int(entry.get("index", 0))
        floor_dir = output_dir / "floors" / f"floor_{index}"
        try:
            floor_collision = json.loads((floor_dir / "collision.json").read_text())
            floor_graph = json.loads((floor_dir / "room_graph.json").read_text())
            floor_metadata = json.loads((floor_dir / "metadata.json").read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=500,
                detail=(
                    f"{entry.get('label') or _floor_label(index)} is listed in the "
                    f"manifest but its scene assets are missing or malformed: {exc}"
                ),
            ) from exc
        floors.append(
            {
                "index": index,
                "label": entry.get("label") or _floor_label(index),
                "y_offset": entry.get("y_offset", round(index * FLOOR_HEIGHT_M, 3)),
                "model_url": (
                    f"/reconstructions/{job_id}/assets/floors/floor_{index}/scene.glb"
                ),
                "collision": floor_collision,
                "room_graph": floor_graph,
                "metadata": floor_metadata,
            }
        )
    return {
        "job_id": job_id,
        "property_id": job.get("property_id"),
        "workflow": manifest.get("workflow") or "photo_assisted",
        "model_url": f"/reconstructions/{job_id}/assets/scene.glb",
        "collision": collision,
        "room_graph": room_graph,
        "metadata": metadata,
        "manifest": manifest,
        "floors": floors,
        "num_floors": len(floors) or int(metadata.get("num_floors") or 1),
        "floor_height": metadata.get("storey_height") or FLOOR_HEIGHT_M,
        "room_types": manifest.get("room_types") or metadata.get("room_types") or [],
        "room_assignments": manifest.get("room_assignments", []),
        "furniture": (furniture or {}).get("items") or [],
        "furnishing": manifest.get("furnishing"),
        "validation": manifest.get("validation"),
        "confidence": manifest.get("confidence") or metadata.get("confidence"),
        "stairs": metadata.get("stairs"),
        "photo_manifest": manifest.get("photo_manifest"),
    }


@app.get("/reconstructions/{job_id}/review")
async def get_photo_review(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    manifest = _review_manifest(job_id)
    floor_plan_result = _review_floor_plan(job_id)
    return _review_payload(job, manifest, floor_plan_result)


@app.post("/reconstructions/{job_id}/confirm-assignments", response_model=JobResponse)
async def confirm_photo_assignments(
    job_id: str,
    request: ConfirmAssignmentsRequest,
    background_tasks: BackgroundTasks,
):
    from photo_manifest import match_summary, save_photo_manifest
    from room_matcher import AssignmentError, apply_assignments, room_shells

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != JobStatus.AWAITING_REVIEW:
        raise HTTPException(
            status_code=409,
            detail=f"Photo assignments cannot be confirmed while the job is "
            f"{job.get('status')}",
        )
    manifest = _review_manifest(job_id)
    floor_plan_result = _review_floor_plan(job_id)
    rooms = room_shells(floor_plan_result)
    try:
        apply_assignments(
            manifest,
            rooms,
            [assignment.model_dump() for assignment in request.assignments],
            request.room_types,
        )
    except AssignmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_photo_manifest(manifest)
    summary = match_summary(manifest)
    diagnostics = dict(job.get("diagnostics") or {})
    diagnostics["photo_review"] = summary
    update_job(
        job_id,
        status=JobStatus.QUEUED,
        current_stage=JobStatus.QUEUED,
        progress=STAGE_PROGRESS[JobStatus.MATCHING_PHOTOS],
        error=None,
        error_code=None,
        failed_stage=None,
        review_required=False,
        assignments_confirmed=True,
        photo_review_summary=summary,
        classifier=manifest.get("classifier"),
        diagnostics=diagnostics,
        cancel_requested=False,
    )
    log_event(
        job_id,
        f"Photo assignments confirmed by user: {summary['assigned']} assigned, "
        f"{summary['excluded']} excluded",
    )
    background_tasks.add_task(get_pipeline().reconstruct, job_id)
    return _public_job(get_job(job_id) or job)


@app.get("/reconstructions/{job_id}/photos/{photo_id}/{variant}")
async def get_reconstruction_photo(job_id: str, photo_id: str, variant: str):
    from photo_manifest import photo_by_id, photo_variant_path

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    manifest = _review_manifest(job_id)
    photo = photo_by_id(manifest, photo_id)
    if photo is None or photo.get("job_id") != job_id:
        raise HTTPException(status_code=404, detail="Photograph not found for this job")
    try:
        path = photo_variant_path(job_id, photo, variant)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Photo variant not found") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Photo file is missing")
    media_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
    return FileResponse(path, media_type=media_types.get(path.suffix.lower()))


@app.delete("/reconstructions/{job_id}/photos/{photo_id}")
async def remove_review_photo(job_id: str, photo_id: str):
    from photo_manifest import exclude_photo, match_summary

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != JobStatus.AWAITING_REVIEW:
        raise HTTPException(
            status_code=409,
            detail="Photographs can only be removed during assignment review",
        )
    manifest = _review_manifest(job_id)
    if exclude_photo(manifest, photo_id) is None:
        raise HTTPException(status_code=404, detail="Photograph not found for this job")
    floor_plan_result = _review_floor_plan(job_id)
    update_job(
        job_id,
        photo_review_summary=match_summary(manifest),
        assignments_confirmed=False,
        review_required=True,
    )
    log_event(job_id, f"Photograph {photo_id} excluded from the walkthrough")
    return _review_payload(get_job(job_id) or job, manifest, floor_plan_result)


@app.post("/reconstructions/{job_id}/photos")
async def add_review_photo(job_id: str, photo: UploadFile = File(...)):
    from photo_manifest import add_photo_to_manifest, match_summary

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != JobStatus.AWAITING_REVIEW:
        raise HTTPException(
            status_code=409,
            detail="Photographs can only be added during assignment review",
        )
    manifest = _review_manifest(job_id)
    ready = sum(
        1
        for item in manifest.get("photos", [])
        if item.get("processing", {}).get("status") == "ready"
    )
    if ready >= MAX_PHOTOS:
        raise HTTPException(
            status_code=400, detail=f"At most {MAX_PHOTOS} photographs are allowed"
        )
    upload = _write_review_upload(job_id, photo, f"review_{uuid.uuid4().hex[:8]}")
    entry = add_photo_to_manifest(
        manifest,
        upload["path"],
        upload["original_filename"],
        upload["sha256"],
    )
    if entry.get("processing", {}).get("status") != "ready":
        raise HTTPException(
            status_code=400,
            detail="The added photograph could not be decoded: "
            + "; ".join(entry.get("processing", {}).get("errors") or []),
        )
    await _refresh_manifest_classification(job_id, manifest, [entry])
    floor_plan_result = _review_floor_plan(job_id)
    update_job(
        job_id,
        photo_review_summary=match_summary(manifest),
        classifier=manifest.get("classifier"),
        assignments_confirmed=False,
        review_required=True,
    )
    return _review_payload(get_job(job_id) or job, manifest, floor_plan_result)


@app.post("/reconstructions/{job_id}/photos/{photo_id}/replace")
async def replace_review_photo(
    job_id: str, photo_id: str, photo: UploadFile = File(...)
):
    from photo_manifest import (
        match_summary,
        photo_by_id,
        replace_photo_in_manifest,
    )

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != JobStatus.AWAITING_REVIEW:
        raise HTTPException(
            status_code=409,
            detail="Photographs can only be replaced during assignment review",
        )
    manifest = _review_manifest(job_id)
    existing = photo_by_id(manifest, photo_id)
    if existing is None or existing.get("job_id") != job_id:
        raise HTTPException(status_code=404, detail="Photograph not found for this job")
    upload = _write_review_upload(
        job_id, photo, f"photo_{photo_id}_{uuid.uuid4().hex[:8]}"
    )
    entry = replace_photo_in_manifest(
        manifest,
        photo_id,
        upload["stored_filename"],
        upload["original_filename"],
        upload["sha256"],
    )
    if entry.get("processing", {}).get("status") != "ready":
        raise HTTPException(
            status_code=400,
            detail="The replacement photograph could not be decoded: "
            + "; ".join(entry.get("processing", {}).get("errors") or []),
        )
    await _refresh_manifest_classification(job_id, manifest, [entry])
    floor_plan_result = _review_floor_plan(job_id)
    update_job(
        job_id,
        photo_review_summary=match_summary(manifest),
        classifier=manifest.get("classifier"),
        assignments_confirmed=False,
        review_required=True,
    )
    return _review_payload(get_job(job_id) or job, manifest, floor_plan_result)


@app.get("/reconstructions/{job_id}/floor-plan")
async def get_floor_plan_preview(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    plan_path = job.get("floor_plan_path")
    if not plan_path or not Path(plan_path).is_file():
        raise HTTPException(
            status_code=409,
            detail="The original floor plan is no longer available for this job",
        )
    media_types = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".pdf": "application/pdf",
    }
    suffix = Path(plan_path).suffix.lower()
    return FileResponse(plan_path, media_type=media_types.get(suffix))


@app.get("/reconstructions/{job_id}/floor-plans/{floor_index}/preview")
async def get_floor_plan_floor_preview(job_id: str, floor_index: int):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if floor_index < 0:
        raise HTTPException(status_code=404, detail="Floor plan preview not available")
    candidates = [
        GEOMETRY_DIR
        / job_id
        / "floors"
        / f"floor_{floor_index}"
        / "floor_plan_normalized.png",
    ]
    if floor_index == 0:
        candidates.append(GEOMETRY_DIR / job_id / "floor_plan_normalized.png")
    for path in candidates:
        if path.is_file():
            return FileResponse(path, media_type="image/png")

    source = None
    plan_path = GEOMETRY_DIR / job_id / "floor_plan.json"
    if plan_path.is_file():
        try:
            plan = json.loads(plan_path.read_text())
            for entry in plan.get("floors") or []:
                if int(entry.get("index", -1)) == floor_index:
                    source = entry
                    break
        except (OSError, json.JSONDecodeError):
            source = None
    uploads = [
        Path(path)
        for path in (
            job.get("floor_plan_paths")
            or ([job.get("floor_plan_path")] if job.get("floor_plan_path") else [])
        )
        if path and Path(path).is_file()
    ]
    if source is not None and source.get("source_filename"):
        upload = next(
            (path for path in uploads if path.name == source["source_filename"]),
            None,
        )
    else:
        upload = uploads[floor_index] if floor_index < len(uploads) else None
    if upload is None:
        raise HTTPException(status_code=404, detail="Floor plan preview not available")
    suffix = upload.suffix.lower()
    if suffix == ".pdf":
        page = int((source or {}).get("page_index") or 0)
        raster = upload.parent / f"{upload.stem}_page{page + 1}.png"
        if raster.is_file():
            return FileResponse(raster, media_type="image/png")
        raise HTTPException(
            status_code=404,
            detail="The PDF page has not been rasterised yet; wait for parsing to finish",
        )
    media_types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
    return FileResponse(upload, media_type=media_types.get(suffix))


@app.get("/reconstructions/{job_id}/diagnostics")
async def get_reconstruction_diagnostics(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    diagnostics_dir = GEOMETRY_DIR / job_id
    artifacts = []
    for name in (
        "floor_plan_normalized.png",
        "walls_mask.png",
        "barrier.png",
        "barrier_overlay.png",
        "walls_detected.png",
        "rooms_detected.png",
        "openings_detected.png",
        "segmentation_attempts.png",
        "segmentation.json",
        "parse_failure.json",
    ):
        path = diagnostics_dir / name
        if path.is_file():
            artifacts.append(
                {
                    "name": name,
                    "url": f"/reconstructions/{job_id}/diagnostics/{name}",
                    "type": path.suffix.lstrip("."),
                    "size_bytes": path.stat().st_size,
                }
            )
    failure_report = None
    parse_failure_path = diagnostics_dir / "parse_failure.json"
    if parse_failure_path.is_file():
        try:
            failure_report = json.loads(parse_failure_path.read_text())
        except (OSError, json.JSONDecodeError):
            failure_report = None
    output_dir = OUTPUT_DIR / job_id
    for name in ("house_model.json", "repair_log.json", "validation_report.json"):
        path = output_dir / name
        if not path.is_file():
            continue
        artifacts.append(
            {
                "name": name,
                "url": f"/reconstructions/{job_id}/assets/{name}",
                "type": path.suffix.lstrip("."),
                "size_bytes": path.stat().st_size,
            }
        )
    repair_log = None
    repair_log_path = output_dir / "repair_log.json"
    if repair_log_path.is_file():
        try:
            repair_log = json.loads(repair_log_path.read_text())
        except (OSError, json.JSONDecodeError):
            repair_log = None
    floor_plan = (job.get("diagnostics") or {}).get("floor_plan") or {}
    correctable = job.get("status") in {"failed", "cancelled"} or (
        job.get("status") == JobStatus.COMPLETED
        and job.get("navigation_available") is False
    )
    return {
        "job_id": job_id,
        "status": job.get("status"),
        "error": job.get("error"),
        "error_code": job.get("error_code"),
        "failed_stage": job.get("failed_stage"),
        "floor_plan_url": f"/reconstructions/{job_id}/floor-plan",
        "preprocessing": {
            "used": floor_plan.get("preprocessing") or job.get("retry_preprocessing") or {},
            "options": [
                {
                    "wall_polarity": "auto",
                    "sealing": "auto",
                    "label": "Automatic (re-run with default analysis)",
                },
                {
                    "wall_polarity": "dark",
                    "sealing": "auto",
                    "label": "Dark wall lines on a light background",
                },
                {
                    "wall_polarity": "light",
                    "sealing": "auto",
                    "label": "Light wall lines on a dark background",
                },
                {
                    "wall_polarity": "auto",
                    "sealing": "aggressive",
                    "label": "Stronger gap closing (more enclosed)",
                },
                {
                    "wall_polarity": "auto",
                    "sealing": "minimal",
                    "label": "Minimal gap closing (preserve wide openings)",
                },
            ],
        },
        "parser": {
            key: floor_plan.get(key)
            for key in (
                "status",
                "error",
                "error_code",
                "warnings",
                "attempts",
                "wall_pixel_ratio",
                "segmentation",
                "mask",
            )
            if key in floor_plan
        },
        "failure_report": failure_report,
        "room_type_review": job.get("room_type_review")
        or _room_type_summary(load_room_type_review(job_id)),
        "room_types_confirmed": bool(job.get("room_types_confirmed")),
        "furnishing_style": job.get("furnishing_style"),
        "furniture_count": job.get("furniture_count"),
        "photo_review": (job.get("diagnostics") or {}).get("photo_review")
        or job.get("photo_review_summary"),
        "repair": (job.get("diagnostics") or {}).get("repair") or repair_log,
        "house_model": (job.get("diagnostics") or {}).get("house_model"),
        "artifacts": artifacts,
        "correction_supported": True,
        "manual_plan_supported": correctable,
        "manual_outline": job.get("manual_outline"),
        "retry_supported": correctable,
    }


@app.get("/reconstructions/{job_id}/diagnostics/{artifact_name}")
async def get_reconstruction_diagnostic_artifact(job_id: str, artifact_name: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    diagnostics_dir = (GEOMETRY_DIR / job_id).resolve()
    candidate = (diagnostics_dir / artifact_name).resolve()
    if not candidate.is_relative_to(diagnostics_dir) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Diagnostic artifact not found")
    media_types = {
        ".png": "image/png",
        ".json": "application/json",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }
    return FileResponse(candidate, media_type=media_types.get(candidate.suffix.lower()))


@app.get("/reconstructions/{job_id}/assets")
async def list_reconstruction_assets(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job_output_dir = OUTPUT_DIR / job_id
    if not job_output_dir.exists():
        return {"job_id": job_id, "assets": []}
    assets = []
    for file_path in sorted(job_output_dir.rglob("*")):
        if file_path.is_file() and file_path.name != "manifest.json.tmp":
            assets.append(
                {
                    "name": file_path.name,
                    "size": file_path.stat().st_size,
                    "type": file_path.suffix,
                }
            )
    return {"job_id": job_id, "assets": assets}


@app.get("/reconstructions/{job_id}/assets/{asset_name:path}")
async def get_reconstruction_asset(job_id: str, asset_name: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job_output_dir = (OUTPUT_DIR / job_id).resolve()
    candidate = (job_output_dir / asset_name).resolve()
    if not candidate.is_relative_to(job_output_dir) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    media_types = {
        ".glb": "model/gltf-binary",
        ".json": "application/json",
        ".ply": "model/ply",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }
    return FileResponse(candidate, media_type=media_types.get(candidate.suffix.lower()))


@app.get("/reconstructions/{job_id}/report")
async def get_reconstruction_report(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    report_path = OUTPUT_DIR / job_id / "validation_report.json"
    validation = None
    if report_path.exists():
        try:
            validation = json.loads(report_path.read_text())
        except json.JSONDecodeError:
            validation = None
    return {
        "job_id": job_id,
        "property_id": job.get("property_id"),
        "project_name": job.get("project_name"),
        "status": job.get("status"),
        "progress": job.get("progress"),
        "floor_plan_filename": job.get("floor_plan_filename"),
        "photo_count": job.get("photo_count"),
        "inputs": job.get("inputs"),
        "stage_records": job.get("stage_records"),
        "diagnostics": job.get("diagnostics", {}),
        "warnings": job.get("warnings", []),
        "limitations": job.get("limitations", []),
        "geometry_valid": job.get("geometry_valid"),
        "navigation_available": job.get("navigation_available"),
        "scale_verified": job.get("scale_verified"),
        "room_types": job.get("room_types") or [],
        "room_types_confirmed": bool(job.get("room_types_confirmed")),
        "furnishing_style": job.get("furnishing_style"),
        "furnishing_variant": job.get("furnishing_variant"),
        "furniture_count": job.get("furniture_count"),
        "validation": validation,
        "error": job.get("error"),
        "error_code": job.get("error_code"),
        "failed_stage": job.get("failed_stage"),
        "diagnostics_url": f"/reconstructions/{job_id}/diagnostics",
    }


@app.get("/reconstructions/{job_id}/logs")
async def get_job_logs(job_id: str, tail: int = 60):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    log_path = LOGS_DIR / f"{job_id}.log"
    if not log_path.exists():
        return {"job_id": job_id, "lines": []}
    lines = log_path.read_text(encoding="utf-8").splitlines()
    return {"job_id": job_id, "lines": lines[-max(1, min(tail, 500)):]}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8002)
