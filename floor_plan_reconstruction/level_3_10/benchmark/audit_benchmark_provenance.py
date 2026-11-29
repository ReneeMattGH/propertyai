"""Rebuild the Level 3.10 Phase 1 provenance audit from files and recorded visual findings."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

AUDIT_DIR = Path(__file__).resolve().parent
RECONSTRUCTION_DIR = AUDIT_DIR.parents[1]
WORKSPACE_DIR = RECONSTRUCTION_DIR.parents[1]
LEGACY_FILE = RECONSTRUCTION_DIR / "benchmark" / "ground_truth.json"
PLANS_DIR = RECONSTRUCTION_DIR / "benchmark" / "plans"
OUTPUT_FILE = AUDIT_DIR / "provenance_audit.json"

sys.path.insert(0, str(RECONSTRUCTION_DIR))
from multi_model.services.scale_calibration import extract_structural_wall_crop


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def confidence(level: str, rationale: str) -> dict[str, str]:
    return {"level": level, "rationale": rationale}


def dimension(raw: str, scope: str, width_m: float | None = None,
              length_m: float | None = None, area_m2: float | None = None,
              basis: str = "visible drawing annotation") -> dict[str, Any]:
    return {
        "raw": raw,
        "scope": scope,
        "normalized": {"width_m": width_m, "length_m": length_m, "area_m2": area_m2},
        "basis": basis,
    }


def discrepancy(field: str, legacy_value: Any, observed_value: Any,
                status: str, explanation: str) -> dict[str, Any]:
    return {
        "field": field,
        "legacy_value": legacy_value,
        "observed_value": observed_value,
        "status": status,
        "explanation": explanation,
    }


def floor(floor_id: str, spaces: list[str], crop_px: list[int],
          dimensions: list[dict[str, Any]], ambiguities: list[str]) -> dict[str, Any]:
    return {
        "id": floor_id,
        "spaces": spaces,
        "space_count": len(spaces),
        "manual_crop_px": crop_px,
        "dimensions": dimensions,
        "ambiguities": ambiguities,
    }


OBSERVATIONS: dict[str, dict[str, Any]] = {
    "plan_01": {
        "classification": "synthetic_metric_single_floor",
        "original_source": {
            "status": "verified_local_synthetic",
            "creator_or_uploader": "Creston Labs local development",
            "evidence": [
                "Byte-for-byte identical to .audit/crestion-test-plan-12x9.png.",
                ".audit/make_plan.py defines this exact 12 m x 9 m six-room drawing.",
            ],
        },
        "units": "metric",
        "floor_count": 1,
        "footprint_geometry": "rectangular",
        "floors": [floor(
            "ground",
            ["Living Room", "Kitchen", "Dining", "Master Bedroom", "Bedroom 2", "Bathroom"],
            [98, 98, 1225, 925],
            [
                dimension("6.2 x 4.6 m", "Living Room", 6.2, 4.6),
                dimension("5.8 x 3.0 m", "Kitchen", 5.8, 3.0),
                dimension("5.8 x 3.2 m", "Dining", 5.8, 3.2),
                dimension("6.2 x 4.4 m", "Master Bedroom", 6.2, 4.4),
                dimension("3.3 x 2.8 m", "Bedroom 2", 3.3, 2.8),
                dimension("2.5 x 2.8 m", "Bathroom", 2.5, 2.8),
                dimension(
                    "Ground floor - 12.0 m x 9.0 m overall - scale 1:100",
                    "overall", 12.0, 9.0,
                    basis="drawing header; nominal values independently confirmed by generator source",
                ),
            ],
            ["The MAIN ENTRANCE caption overlaps part of the overall-dimension header."],
        )],
        "physical_footprint": {
            "width_m": 12.0, "length_m": 9.0, "bounding_area_m2": 108.0,
            "basis": "generator geometry and nominal overall annotation",
        },
        "room_count_convention": "Six named enclosed rooms.",
        "discrepancies": [
            discrepancy("provenance", "real_drafted_plan", "synthetic local fixture", "contradicted",
                        "Exact pixel identity with the locally generated fixture disproves the real-plan claim."),
            discrepancy("text_annotations", "12.0 x 9.0 m", "Header partly overlapped; generator confirms the nominal value", "qualified",
                        "The numeric claim is supported, but the annotation is not cleanly visible as a standalone string."),
        ],
        "confidence": {
            "geometry": confidence("high", "Clean synthetic geometry and generator source are available."),
            "dimensions": confidence("high", "Overall and room dimensions are printed and generator-confirmed."),
            "rooms": confidence("high", "Six generator-defined rooms have clear labels."),
            "openings": confidence("low", "Legacy wall, door, and window counts have not been independently annotated."),
            "provenance": confidence("high", "Synthetic origin is proven by exact identity and generator source."),
        },
    },
    "plan_02": {
        "classification": "single_floor_units_missing_duplicate_source",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": [
                "PNG EXIF/XMP UserComment is Screenshot.",
                "SIFT/homography matches plan_03 as the same source layout at a different crop and resolution.",
                "No source URL, property record, or original upload is recorded.",
            ],
        },
        "units": "not stated",
        "floor_count": 1,
        "footprint_geometry": "single-floor layout; independent boundary annotation pending",
        "floors": [floor(
            "ground",
            ["Bedroom 2", "Bathroom", "Kitchen", "Living Room", "Bedroom 1", "Entrance"],
            [7, 62, 368, 650],
            [],
            [
                "No physical dimensions or scale statement are visible.",
                "Entrance is a labelled space but is not a habitable room.",
            ],
        )],
        "physical_footprint": None,
        "room_count_convention": "Five habitable rooms plus one labelled Entrance space.",
        "discrepancies": [
            discrepancy("dimensions_m", {"width": 6.5, "length": 13.3}, None, "unsupported",
                        "No visible annotation or source record supports these physical dimensions."),
            discrepancy("room_count", 4, 6, "contradicted",
                        "The drawing contains five habitable rooms plus Entrance; the legacy four-room convention is undocumented."),
            discrepancy("rooms", ["Living Room", "Bedroom", "Kitchen", "Bathroom"],
                        ["Bedroom 2", "Bathroom", "Kitchen", "Living Room", "Bedroom 1", "Entrance"],
                        "incomplete", "Legacy names omit Bedroom 1 and Entrance and merge the two bedrooms."),
            discrepancy("independence", "real_user_upload_production", "same source layout as plan_03", "contradicted",
                        "The files are not independent drawings despite different resolutions and crops."),
        ],
        "confidence": {
            "geometry": confidence("medium", "One layout is visible, but pixel boundaries have not been independently annotated."),
            "dimensions": confidence("none", "No physical scale evidence is visible."),
            "rooms": confidence("medium", "Six labels are legible; the Entrance counting convention is explicit here."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "Screenshot metadata exists, but the original production upload cannot be verified."),
        },
    },
    "plan_03": {
        "classification": "single_floor_units_missing_duplicate_source",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": [
                "SIFT/homography matches plan_02 as the same source layout at a different crop and resolution.",
                "No source URL, property record, or original upload is recorded.",
            ],
        },
        "units": "not stated",
        "floor_count": 1,
        "footprint_geometry": "single-floor layout; independent boundary annotation pending",
        "floors": [floor(
            "ground",
            ["Bedroom 2", "Bathroom", "Kitchen", "Living Room", "Bedroom 1", "Entrance"],
            [4, 7, 414, 732],
            [],
            [
                "No physical dimensions or scale statement are visible.",
                "Entrance is a labelled space but is not a habitable room.",
            ],
        )],
        "physical_footprint": None,
        "room_count_convention": "Five habitable rooms plus one labelled Entrance space.",
        "discrepancies": [
            discrepancy("dimensions_m", {"width": 7.11, "length": 11.53}, None, "unsupported",
                        "No visible annotation or source record supports these physical dimensions."),
            discrepancy("room_count", 6, 6, "coincidental_match_with_wrong_convention",
                        "Six is reached only by including Entrance; the legacy room list describes different spaces."),
            discrepancy("rooms", ["Living Area", "Kitchen", "Master Bedroom", "Bedroom 2", "Ensuite", "Main Bathroom"],
                        ["Bedroom 2", "Bathroom", "Kitchen", "Living Room", "Bedroom 1", "Entrance"],
                        "contradicted", "The visible labels do not match the legacy names."),
            discrepancy("independence", "real_production_suite", "same source layout as plan_02", "contradicted",
                        "The files are not independent drawings despite different resolutions and crops."),
        ],
        "confidence": {
            "geometry": confidence("medium", "One layout is visible, but pixel boundaries have not been independently annotated."),
            "dimensions": confidence("none", "No physical scale evidence is visible."),
            "rooms": confidence("medium", "Six labels are legible; the Entrance counting convention is explicit here."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "The production-suite claim has no source record and the layout duplicates plan_02."),
        },
    },
    "plan_04": {
        "classification": "two_floor_composite_units_missing_duplicate_source",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": [
                "PNG EXIF/XMP UserComment is Screenshot.",
                "SIFT/homography matches plan_05 as the same two-floor source layout.",
                "No listing URL or source document is recorded.",
            ],
        },
        "units": "not stated",
        "floor_count": 2,
        "footprint_geometry": "two floor plans side by side; each floor requires separate evaluation",
        "floors": [
            floor(
                "ground_left",
                ["Kitchen/Dining", "Store", "WC", "Store", "Lounge"],
                [166, 128, 618, 1047],
                [],
                ["Store appears twice and must remain two distinct spaces.", "No physical dimensions are visible."],
            ),
            floor(
                "first_right",
                ["Bedroom 2", "Bedroom 3", "Bathroom", "Hall", "Store", "Bedroom 1", "W"],
                [869, 128, 620, 1051],
                [],
                ["W is an unexplained abbreviation or partial label.", "No physical dimensions are visible."],
            ),
        ],
        "physical_footprint": None,
        "room_count_convention": "Twelve labelled spaces across two floors; five on the left and seven on the right.",
        "discrepancies": [
            discrepancy("floor_count", 1, 2, "contradicted",
                        "The image contains ground-floor and first-floor plans, not one building footprint."),
            discrepancy("dimensions_m", {"width": 14.5, "length": 11.2}, None, "unsupported",
                        "No dimensions are visible and the two floor widths must not be combined."),
            discrepancy("room_count", 5, 12, "contradicted",
                        "The legacy count covers only the left floor and omits its separate stores."),
            discrepancy("rooms", ["Open Living", "Kitchen/Dining", "Master Bedroom", "Guest Bedroom", "Bathroom"],
                        "Five left-floor spaces and seven right-floor spaces", "contradicted",
                        "Legacy names collapse two floors and do not match the visible labels."),
            discrepancy("independence", "real_estate_listing_capture", "same source layout as plan_05", "contradicted",
                        "No listing source is recorded and the image duplicates another benchmark layout."),
        ],
        "confidence": {
            "geometry": confidence("medium", "Two layouts are visible; per-floor polygons require independent annotation."),
            "dimensions": confidence("none", "No physical scale evidence is visible."),
            "rooms": confidence("medium", "Twelve labels are visible, but W is ambiguous and store labels repeat."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "The listing-capture claim lacks a source record and the layout duplicates plan_05."),
        },
    },
    "plan_05": {
        "classification": "two_floor_composite_units_missing_duplicate_source",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": [
                "PNG EXIF/XMP UserComment is Screenshot.",
                "SIFT/homography matches plan_04 as the same two-floor source layout.",
                "No source document or property record is recorded.",
            ],
        },
        "units": "not stated",
        "floor_count": 2,
        "footprint_geometry": "two floor plans side by side; each floor requires separate evaluation",
        "floors": [
            floor(
                "ground_left",
                ["Kitchen/Dining", "Store", "WC", "Store", "Lounge"],
                [109, 92, 458, 776],
                [],
                ["Store appears twice and must remain two distinct spaces.", "No physical dimensions are visible."],
            ),
            floor(
                "first_right",
                ["Bedroom 2", "Bedroom 3", "Bathroom", "Hall", "Store", "Bedroom 1", "W"],
                [629, 91, 460, 780],
                [],
                ["W is an unexplained abbreviation or partial label.", "No physical dimensions are visible."],
            ),
        ],
        "physical_footprint": None,
        "room_count_convention": "Twelve labelled spaces across two floors; five on the left and seven on the right.",
        "discrepancies": [
            discrepancy("floor_count", 1, 2, "contradicted",
                        "The image contains ground-floor and first-floor plans, not one building footprint."),
            discrepancy("dimensions_m", {"width": 13.8, "length": 10.7}, None, "unsupported",
                        "No dimensions are visible and the two floor widths must not be combined."),
            discrepancy("room_count", 5, 12, "contradicted",
                        "The legacy count covers only part of one floor."),
            discrepancy("rooms", ["Living Room", "Kitchen/Meals", "Master Bed", "Bed 2", "Bath"],
                        "Five left-floor spaces and seven right-floor spaces", "contradicted",
                        "Legacy names collapse two floors and do not match the visible labels."),
            discrepancy("independence", "real_architectural_house_capture", "same source layout as plan_04", "contradicted",
                        "No source record exists and the image duplicates another benchmark layout."),
        ],
        "confidence": {
            "geometry": confidence("medium", "Two layouts are visible; per-floor polygons require independent annotation."),
            "dimensions": confidence("none", "No physical scale evidence is visible."),
            "rooms": confidence("medium", "Twelve labels are visible, but W is ambiguous and store labels repeat."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "The capture claim lacks a source record and the layout duplicates plan_04."),
        },
    },
    "plan_06": {
        "classification": "synthetic_metric_single_floor",
        "original_source": {
            "status": "verified_local_synthetic",
            "creator_or_uploader": "Creston Labs local development",
            "evidence": [
                "Dark-wall-mask IoU is 1.0 against create_test_floor_plan.py output.",
                "The generator explicitly identifies this as a synthetic development fixture.",
            ],
        },
        "units": "metric",
        "floor_count": 1,
        "footprint_geometry": "rectangular",
        "floors": [floor(
            "ground",
            ["Kitchen", "Bedroom", "Living Room", "Bath"],
            [59, 59, 883, 663],
            [dimension("12 m", "overall width", 12.0), dimension("9 m", "overall length", length_m=9.0)],
            ["Minor raster changes distinguish this file from the current generator output, but the structural mask is identical."],
        )],
        "physical_footprint": {
            "width_m": 12.0, "length_m": 9.0, "bounding_area_m2": 108.0,
            "basis": "visible overall dimensions and generator geometry",
        },
        "room_count_convention": "Four named rooms.",
        "discrepancies": [
            discrepancy("dimensions_m", {"width": 10.0, "length": 8.0}, {"width": 12.0, "length": 9.0}, "contradicted",
                        "The drawing visibly states 12 m and 9 m; the generator uses the same nominal footprint."),
            discrepancy("provenance", "standard_architectural_loop", "synthetic local fixture", "contradicted",
                        "The matching local generator proves synthetic origin; no external source is recorded."),
        ],
        "confidence": {
            "geometry": confidence("high", "Clean synthetic geometry and a matching generator are available."),
            "dimensions": confidence("high", "Visible overall dimensions agree with generator geometry."),
            "rooms": confidence("high", "Four rooms are clearly labelled and generator-defined."),
            "openings": confidence("low", "Legacy opening counts have not been independently annotated."),
            "provenance": confidence("high", "Synthetic origin is proven by matching generator structure."),
        },
    },
    "plan_07": {
        "classification": "single_floor_metric_ambiguous_space",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": ["No useful embedded provenance metadata or source record is present."],
        },
        "units": "metric",
        "floor_count": 1,
        "footprint_geometry": "rectangular with an unlabeled lower-left space",
        "floors": [floor(
            "ground",
            ["Living Room", "Kitchen", "Bedroom", "Bath", "Unlabeled lower-left space"],
            [47, 47, 707, 507],
            [dimension("10 m", "overall width", 10.0), dimension("8 m", "overall length", length_m=8.0)],
            ["The lower-left enclosed area has no visible label or confirmed room function."],
        )],
        "physical_footprint": {
            "width_m": 10.0, "length_m": 8.0, "bounding_area_m2": 80.0,
            "basis": "visible overall dimensions",
        },
        "room_count_convention": "Four named rooms plus one plausible unlabeled enclosed space.",
        "discrepancies": [
            discrepancy("dimensions_m", {"width": 8.0, "length": 6.0}, {"width": 10.0, "length": 8.0}, "contradicted",
                        "Visible overall annotations contradict the legacy dimensions."),
            discrepancy("room_count", 3, 5, "contradicted",
                        "Four named spaces and an additional enclosed lower-left space are visible."),
            discrepancy("rooms", ["Studio Living", "Bedroom", "Bathroom"],
                        ["Living Room", "Kitchen", "Bedroom", "Bath", "Unlabeled lower-left space"],
                        "incomplete", "Legacy metadata omits Kitchen and the unlabeled space and renames Living Room."),
            discrepancy("window_count", 3, "not independently visible", "unsupported",
                        "No unambiguous window symbols were identified during visual review."),
        ],
        "confidence": {
            "geometry": confidence("medium", "The overall boundary is clear; the lower-left space needs independent annotation."),
            "dimensions": confidence("high", "Overall dimensions are visible and consistent with the drawing."),
            "rooms": confidence("medium", "Four labels are clear; the fifth space has no label."),
            "openings": confidence("low", "Legacy door and window counts are unverified."),
            "provenance": confidence("low", "No external origin is recorded."),
        },
    },
    "plan_08": {
        "classification": "single_floor_imperial_documented",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": ["No useful embedded provenance metadata or source record is present."],
        },
        "units": "imperial",
        "floor_count": 1,
        "footprint_geometry": "rectangular",
        "floors": [floor(
            "ground",
            ["Utility", "Kitchen", "Bedroom 3", "Bedroom 2", "Toilet 2", "Toilet 1", "Dining",
             "Living Room", "Foyer", "Porch", "Bedroom 1"],
            [268, 68, 1007, 723],
            [
                dimension("50'-0\" x 40'-0\"", "overall", 15.24, 12.192,
                          basis="exact imperial conversion: 1 ft = 0.3048 m"),
                dimension("1420 SQ.FT.", "printed built-up area", area_m2=131.9223168,
                          basis="exact imperial conversion: 1 ft² = 0.09290304 m²"),
                dimension("6'-0\" x 8'-0\"", "Utility", 1.8288, 2.4384),
                dimension("12'-0\" x 8'-0\"", "Kitchen", 3.6576, 2.4384),
                dimension("10'-0\" x 11'-0\"", "Bedroom 3", 3.048, 3.3528),
                dimension("12'-0\" x 11'-0\"", "Bedroom 2", 3.6576, 3.3528),
                dimension("8'-0\" x 5'-0\"", "Toilet 2", 2.4384, 1.524),
                dimension("8'-0\" x 5'-0\"", "Toilet 1", 2.4384, 1.524),
                dimension("14'-0\" x 10'-0\"", "Dining", 4.2672, 3.048),
                dimension("14'-0\" x 12'-0\"", "Living Room", 4.2672, 3.6576),
                dimension("6'-0\" x 10'-0\"", "Foyer", 1.8288, 3.048),
                dimension("10'-0\" x 6'-0\"", "Porch", 3.048, 1.8288),
                dimension("14'-0\" x 11'-0\"", "Bedroom 1", 4.2672, 3.3528),
            ],
            [
                "Bedroom 1 is printed as 14'-0\" x 11'-0\"; preserve this value rather than silently correcting it.",
                "The 50 ft x 40 ft outer rectangle is 2000 sq ft, while the printed built-up area is 1420 sq ft; these are different scopes.",
                "Porch is a labelled semi-outdoor space and must not be silently counted as an enclosed room.",
            ],
        )],
        "physical_footprint": {
            "width_m": 15.24, "length_m": 12.192, "bounding_area_m2": 185.80608,
            "printed_built_up_area_m2": 131.9223168,
            "basis": "exact conversion of visible 50'-0\" x 40'-0\" and 1420 SQ.FT. annotations",
        },
        "room_count_convention": "Eleven labelled spaces, including Porch; enclosed-room count depends on an explicit Porch policy.",
        "discrepancies": [
            discrepancy("units", "metric dimensions_m", "imperial drawing annotations", "omitted",
                        "The original feet/inches and square-foot values must be preserved alongside metre conversions."),
            discrepancy("dimensions_m", {"width": 18.0, "length": 12.0}, {"width": 15.24, "length": 12.192}, "contradicted",
                        "The visible overall annotation converts to 15.24 m x 12.192 m, not the legacy values."),
            discrepancy("room_count", 6, 11, "contradicted",
                        "Eleven labelled spaces are visible, including two toilets, foyer, and porch."),
            discrepancy("rooms", ["Great Room", "Gourmet Kitchen", "Master Suite", "Guest Suite", "Spa Bath", "Terrace"],
                        "Eleven differently named labelled spaces", "contradicted",
                        "Legacy names do not correspond to the visible drawing."),
        ],
        "confidence": {
            "geometry": confidence("medium", "A clear single-floor layout is visible; independent polygon annotation is pending."),
            "dimensions": confidence("medium", "Overall and room dimensions are explicit, but Bedroom 1's printed value is unusual and area scope differs."),
            "rooms": confidence("medium", "Eleven labels are legible; Porch requires a counting policy."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "No external origin is recorded."),
        },
    },
    "plan_09": {
        "classification": "single_floor_metric_l_shaped",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": ["No useful embedded provenance metadata or source record is present."],
        },
        "units": "metric",
        "floor_count": 1,
        "footprint_geometry": "L-shaped",
        "floors": [floor(
            "ground",
            ["Living Room", "Kitchen", "Master Bedroom", "Bedroom 2", "Bathroom"],
            [74, 74, 953, 753],
            [dimension("11.0 m x 9.0 m", "overall bounding extents", 11.0, 9.0)],
            ["The 11 m x 9 m values describe bounding extents, not rectangular floor area."],
        )],
        "physical_footprint": {
            "width_m": 11.0, "length_m": 9.0, "bounding_area_m2": None,
            "basis": "visible overall bounding extents; L-shaped area requires polygon annotation",
        },
        "room_count_convention": "Five named rooms.",
        "discrepancies": [
            discrepancy("provenance", "reentrant_l_shaped_duplex", "one-floor L-shaped plan", "contradicted",
                        "Only one floor is represented; the duplex label is unsupported."),
            discrepancy("window_count", 4, "not independently visible", "unsupported",
                        "No unambiguous window symbols were identified during visual review."),
        ],
        "confidence": {
            "geometry": confidence("high", "The L-shaped boundary and five rooms are clearly drawn."),
            "dimensions": confidence("high", "Overall extents are visible; area is deliberately not inferred from the bounding rectangle."),
            "rooms": confidence("high", "Five room labels are clear."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "No external origin is recorded and the duplex claim is false."),
        },
    },
    "plan_10": {
        "classification": "single_floor_metric_commercial",
        "original_source": {
            "status": "unknown_external_source",
            "creator_or_uploader": None,
            "evidence": ["No useful embedded provenance metadata or source record is present."],
        },
        "units": "metric",
        "floor_count": 1,
        "footprint_geometry": "rectangular",
        "floors": [floor(
            "ground",
            ["Executive Office", "Conference Room", "Office A", "Corridor", "Office B", "Office C", "Breakroom"],
            [74, 74, 1103, 703],
            [dimension("15.0 m x 10.2 m", "overall", 15.0, 10.2)],
            [],
        )],
        "physical_footprint": {
            "width_m": 15.0, "length_m": 10.2, "bounding_area_m2": 153.0,
            "basis": "visible overall dimensions",
        },
        "room_count_convention": "Seven named spaces, including Corridor.",
        "discrepancies": [
            discrepancy("window_count", 6, "not independently visible", "unsupported",
                        "No unambiguous window symbols were identified during visual review."),
        ],
        "confidence": {
            "geometry": confidence("high", "The rectangular boundary and seven spaces are clearly drawn."),
            "dimensions": confidence("high", "Overall dimensions are visible."),
            "rooms": confidence("high", "Seven labels are clear, including Corridor."),
            "openings": confidence("low", "Legacy opening counts are unverified."),
            "provenance": confidence("low", "No external origin is recorded."),
        },
    },
}


def image_metadata(path: Path) -> dict[str, Any]:
    with Image.open(path) as image:
        exif = image.getexif()
        user_comment = exif.get(37510)
        if isinstance(user_comment, bytes):
            user_comment = user_comment.decode("utf-8", errors="replace").rstrip("\x00")
        xmp = image.info.get("XML:com.adobe.xmp")
        return {
            "format": image.format,
            "dpi": list(image.info.get("dpi", ())),
            "exif_user_comment": user_comment,
            "xmp_present": xmp is not None,
            "xmp_sha256": hashlib.sha256(xmp.encode("utf-8")).hexdigest() if isinstance(xmp, str) else None,
            "png_text_keys": sorted(key for key in image.info if isinstance(key, str)),
        }


def structural_bbox(image: np.ndarray) -> list[int]:
    _, bbox = extract_structural_wall_crop(image)
    if bbox is None:
        raise RuntimeError("Structural wall crop could not be measured")
    return [int(value) for value in bbox]


def duplicate_evidence(first: np.ndarray, second: np.ndarray) -> dict[str, Any]:
    sift = cv2.SIFT_create()
    keypoints_first, descriptors_first = sift.detectAndCompute(first, None)
    keypoints_second, descriptors_second = sift.detectAndCompute(second, None)
    if descriptors_first is None or descriptors_second is None:
        raise RuntimeError("SIFT descriptors unavailable")
    matches = cv2.BFMatcher().knnMatch(descriptors_first, descriptors_second, k=2)
    ratio_matches = [pair[0] for pair in matches if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
    if len(ratio_matches) < 4:
        return {
            "keypoints_first": len(keypoints_first),
            "keypoints_second": len(keypoints_second),
            "ratio_matches": len(ratio_matches),
            "homography_inliers": 0,
        }
    source = np.float32([keypoints_first[match.queryIdx].pt for match in ratio_matches]).reshape(-1, 1, 2)
    destination = np.float32([keypoints_second[match.trainIdx].pt for match in ratio_matches]).reshape(-1, 1, 2)
    homography, mask = cv2.findHomography(source, destination, cv2.RANSAC, 5.0)
    inliers = int(mask.sum()) if mask is not None else 0
    return {
        "method": "SIFT ratio test at 0.75 followed by RANSAC homography at 5 px",
        "keypoints_first": len(keypoints_first),
        "keypoints_second": len(keypoints_second),
        "ratio_matches": len(ratio_matches),
        "homography_inliers": inliers,
        "homography_valid": bool(homography is not None and inliers >= 8),
    }


def generate_plan_06_fixture(directory: Path) -> Path:
    generator_path = RECONSTRUCTION_DIR / "create_test_floor_plan.py"
    spec = importlib.util.spec_from_file_location("level_3_10_fixture_generator", generator_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load synthetic fixture generator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = directory / "plan_06_generated.png"
    module.create_test_floor_plan(str(output))
    return output


def main() -> None:
    legacy = json.loads(LEGACY_FILE.read_text(encoding="utf-8"))
    images: dict[str, np.ndarray] = {}
    audited_plans: dict[str, dict[str, Any]] = {}

    for plan_id, legacy_claims in legacy["plans"].items():
        path = PLANS_DIR / legacy_claims["filename"]
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError(f"Could not read {path}")
        images[plan_id] = image
        observed = OBSERVATIONS[plan_id]
        for floor_record in observed["floors"]:
            x, y, width, height = floor_record["manual_crop_px"]
            crop = image[y:y + height, x:x + width]
            if crop.shape[0] != height or crop.shape[1] != width:
                raise RuntimeError(f"Invalid manual floor crop for {plan_id}/{floor_record['id']}")
            floor_record["structural_bbox_px"] = structural_bbox(crop)
        audited_plans[plan_id] = {
            "legacy_claims": legacy_claims,
            "file_evidence": {
                "path": str(path.relative_to(WORKSPACE_DIR)),
                "sha256": sha256(path),
                "resolution_px": [int(image.shape[1]), int(image.shape[0])],
                "embedded_metadata": image_metadata(path),
                "whole_image_structural_bbox_px": structural_bbox(image),
            },
            "observed_evidence": observed,
        }

    plan_01_reference = WORKSPACE_DIR / ".audit" / "crestion-test-plan-12x9.png"
    reference_01 = cv2.imread(str(plan_01_reference), cv2.IMREAD_COLOR)
    if reference_01 is None:
        raise RuntimeError("Plan 01 generator reference is missing")
    audited_plans["plan_01"]["synthetic_identity_check"] = {
        "reference_path": str(plan_01_reference.relative_to(WORKSPACE_DIR)),
        "reference_sha256": sha256(plan_01_reference),
        "same_shape": reference_01.shape == images["plan_01"].shape,
        "max_absolute_channel_difference": int(np.abs(reference_01.astype(np.int16) - images["plan_01"].astype(np.int16)).max()),
        "identical_pixels": bool(np.array_equal(reference_01, images["plan_01"])),
    }

    with tempfile.TemporaryDirectory(prefix="level_3_10_fixture_") as temporary_directory:
        generated_06_path = generate_plan_06_fixture(Path(temporary_directory))
        generated_06 = cv2.imread(str(generated_06_path), cv2.IMREAD_COLOR)
        if generated_06 is None or generated_06.shape != images["plan_06"].shape:
            raise RuntimeError("Plan 06 generated fixture shape mismatch")
        difference = np.abs(generated_06.astype(np.int16) - images["plan_06"].astype(np.int16))
        actual_mask = (cv2.cvtColor(images["plan_06"], cv2.COLOR_BGR2GRAY) < 128).astype(np.uint8)
        generated_mask = (cv2.cvtColor(generated_06, cv2.COLOR_BGR2GRAY) < 128).astype(np.uint8)
        intersection = int(np.logical_and(actual_mask, generated_mask).sum())
        union = int(np.logical_or(actual_mask, generated_mask).sum())
        audited_plans["plan_06"]["synthetic_identity_check"] = {
            "generator_path": "propertyai/floor_plan_reconstruction/create_test_floor_plan.py",
            "same_shape": True,
            "mean_absolute_channel_difference": float(difference.mean()),
            "changed_pixel_percent": float(np.any(difference != 0, axis=2).mean() * 100.0),
            "actual_dark_pixels": int(actual_mask.sum()),
            "generated_dark_pixels": int(generated_mask.sum()),
            "dark_wall_mask_iou": intersection / union,
        }

    duplicate_pairs = {
        "plan_02_plan_03": duplicate_evidence(images["plan_02"], images["plan_03"]),
        "plan_04_plan_05": duplicate_evidence(images["plan_04"], images["plan_05"]),
    }

    supported_dimensions = [
        plan_id for plan_id, record in audited_plans.items()
        if record["observed_evidence"]["physical_footprint"] is not None
    ]
    audit = {
        "schema_version": "1.0.0",
        "audit_name": "Creston Labs Level 3.10 Phase 1 Benchmark Provenance Audit",
        "audit_date": "2026-11-29",
        "status": "completed",
        "purpose": "Preserve legacy claims while recording independently observed evidence and contradictions.",
        "legacy_manifest": {
            "path": str(LEGACY_FILE.relative_to(WORKSPACE_DIR)),
            "sha256": sha256(LEGACY_FILE),
            "benchmark_name": legacy["benchmark_name"],
            "created_at": legacy["created_at"],
            "modified_by_audit": False,
        },
        "method": {
            "visual_review": "All ten original drawings were inspected for floor count, labels, dimensions, and visible symbols.",
            "file_checks": "Resolution, SHA-256, PNG/EXIF/XMP metadata, structural bounding boxes, synthetic identity, and SIFT/homography duplicate checks.",
            "structural_bbox_note": "Algorithmic structural-wall bounds are measurements, not independently annotated architectural ground truth.",
            "opening_note": "Door and window ground truth was not independently counted in Phase 1; legacy counts remain unverified.",
            "external_source_note": "No external source URL, property record, or original upload was available for verification.",
        },
        "summary": {
            "file_count": len(audited_plans),
            "distinct_source_layouts": 8,
            "synthetic_fixtures": ["plan_01", "plan_06"],
            "duplicate_source_pairs": [["plan_02", "plan_03"], ["plan_04", "plan_05"]],
            "two_floor_composites": ["plan_04", "plan_05"],
            "imperial_drawings": ["plan_08"],
            "physical_dimensions_supported": supported_dimensions,
            "physical_dimensions_unsupported": ["plan_02", "plan_03", "plan_04", "plan_05"],
            "external_origins_verified": [],
            "legacy_resolution_claims_confirmed": sum(
                record["legacy_claims"]["resolution"] == record["file_evidence"]["resolution_px"]
                for record in audited_plans.values()
            ),
            "verdict": "The legacy set is not ten independent real drawings. It contains two synthetic fixtures, two duplicate-source pairs, two two-floor composites, unsupported dimensions, and unverifiable external provenance.",
        },
        "duplicate_source_evidence": duplicate_pairs,
        "plans": audited_plans,
    }

    OUTPUT_FILE.write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "output": str(OUTPUT_FILE),
        "plans": len(audited_plans),
        "distinct_source_layouts": audit["summary"]["distinct_source_layouts"],
        "synthetic_fixtures": audit["summary"]["synthetic_fixtures"],
        "duplicate_pairs": list(duplicate_pairs),
        "legacy_manifest_sha256": audit["legacy_manifest"]["sha256"],
    }, indent=2))


if __name__ == "__main__":
    main()
