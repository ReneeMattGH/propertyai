"""Regression coverage for Level 3.10 drawing-derived room reconstruction."""

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from shapely.geometry import Polygon

from multi_model.fusion.information_fusion import InformationFusionEngine, _clean_polygon, _match_room_label
from multi_model.pipeline import CrestonReconstructionPipeline
from multi_model.representation import Door, Project, Room, Storey, Vector2D, Wall, Window
from multi_model.representation.provenance import ExtractionMethod, ProvenanceRecord, VerificationStatus
from multi_model.services.geometry_reconstruction import ArchitecturalGeometryEngine
from multi_model.services.ocr_extraction import (
    ArchitecturalOCRExtractionService,
    ExtractedDimension,
    RawOCRText,
)
from multi_model.services.scale_calibration import (
    CalibratedFootprint,
    extract_floor_plan_regions,
    extract_line_preserving_wall_crop,
)
from multi_model.services.validation_service import MultiTierValidationService


PLANS_DIR = Path(__file__).resolve().parents[2] / "benchmark" / "plans"
PLAN_CASES = {
    "plan_02_real_user_door_gaps.png": {
        "Bathroom": (294.7, 137.1),
        "Bedroom 2": (113.5, 165.5),
        "Kitchen": (113.5, 361.5),
        "Living Room": (277.2, 395.0),
        "Bedroom 1": (115.0, 553.0),
        "Entrance": (275.0, 589.0),
    },
    "plan_03_residential_suite.png": {
        "Bathroom": (327.2, 91.7),
        "Bedroom 2": (124.0, 123.0),
        "Kitchen": (123.8, 343.0),
        "Living Room": (308.0, 381.2),
        "Bedroom 1": (126.0, 558.7),
        "Entrance": (303.8, 599.8),
    },
}


MULTI_FLOOR_OCR_CASES = [
    (
        "plan_04_real_estate_screen.png",
        0,
        [
            [
                ("KITCHEN", 0.995, [(258.0, 229.0), (380.3, 232.0), (379.7, 254.7), (257.3, 251.3)]),
                ("DINING", 0.998, [(273.0, 260.3), (371.3, 260.3), (371.3, 281.0), (273.0, 281.0)]),
            ],
            [("STORE", 0.999, [(81.7, 437.7), (107.3, 437.7), (107.3, 526.0), (81.7, 526.0)])],
            [("WC", 0.806, [(250.0, 498.0), (303.0, 498.0), (303.0, 525.0), (250.0, 525.0)])],
            [("STORE", 0.879, [(495.3, 499.7), (577.3, 499.7), (577.3, 523.3), (495.3, 523.3)])],
            [("LOUNGE", 0.998, [(216.0, 786.0), (336.0, 788.0), (336.0, 816.0), (215.0, 814.0)])],
        ],
    ),
    (
        "plan_04_real_estate_screen.png",
        1,
        [
            [("BRRROOO2", 0.611, [(139.0, 232.0), (298.3, 232.0), (298.3, 252.3), (139.0, 252.3)])],
            [("ROOM3", 0.994, [(458.3, 232.0), (573.7, 232.0), (573.7, 251.7), (458.3, 251.7)])],
            [("BATH", 0.742, [(133.0, 526.0), (191.0, 526.0), (191.0, 545.3), (133.0, 545.3)])],
            [("HALL", 0.974, [(338.0, 497.0), (407.0, 497.0), (407.0, 526.0), (338.0, 526.0)])],
            [("STORE", 0.999, [(499.3, 731.3), (581.0, 731.3), (581.0, 751.3), (499.3, 751.3)])],
            [("BEDROOM 1", 0.946, [(231.7, 861.3), (388.7, 861.3), (388.7, 882.7), (231.7, 882.7)])],
            [("W", 0.833, [(560.3, 893.0), (592.0, 893.0), (592.0, 916.3), (560.3, 916.3)])],
        ],
    ),
    (
        "plan_05_house_layout.png",
        0,
        [
            [
                ("KITCHEN/", 0.983, [(193.0, 173.0), (287.0, 173.0), (287.0, 193.0), (193.0, 193.0)]),
                ("DINING", 0.998, [(201.0, 194.0), (280.0, 194.0), (280.0, 215.0), (201.0, 215.0)]),
            ],
            [("STORE", 0.999, [(64.0, 329.0), (82.3, 329.0), (82.3, 393.0), (64.0, 393.0)])],
            [("WC", 0.705, [(189.0, 374.0), (225.0, 374.0), (225.0, 391.0), (189.0, 391.0)])],
            [("STORE", 0.999, [(369.0, 373.7), (431.3, 374.3), (431.0, 392.0), (368.7, 391.3)])],
            [("LOUNGE", 0.998, [(164.0, 588.0), (251.0, 588.0), (251.0, 608.0), (164.0, 608.0)])],
        ],
    ),
    (
        "plan_05_house_layout.png",
        1,
        [
            [("BEDROOM2", 0.995, [(132.3, 175.3), (249.0, 175.3), (249.0, 190.0), (132.3, 190.0)])],
            [("BEDROOM 3", 0.943, [(337.0, 175.3), (454.0, 175.3), (454.0, 190.0), (337.0, 190.0)])],
            [("ATHROOM", 0.991, [(134.0, 392.0), (241.0, 392.0), (241.0, 412.0), (134.0, 412.0)])],
            [("HALL", 0.998, [(280.0, 374.0), (328.0, 374.0), (328.0, 392.0), (280.0, 392.0)])],
            [("STORE", 0.999, [(397.7, 544.7), (460.0, 544.7), (460.0, 561.3), (397.7, 561.3)])],
            [("BEDROOM1", 0.991, [(200.0, 642.0), (319.0, 642.0), (319.0, 659.0), (200.0, 659.0)])],
            [("W", 0.872, [(443.0, 665.0), (468.3, 665.0), (468.3, 683.0), (443.0, 683.0)])],
        ],
    ),
]


def _annotation(text: str, center: tuple[float, float]) -> RawOCRText:
    x, y = center
    return RawOCRText(
        text=text,
        confidence=0.99,
        bbox=[(x - 20, y - 5), (x + 20, y - 5), (x + 20, y + 5), (x - 20, y + 5)],
    )


def _ocr_fixture(text: str, confidence: float, bbox: list[tuple[float, float]]) -> RawOCRText:
    return RawOCRText(text=text, confidence=confidence, bbox=bbox)


@pytest.mark.parametrize("filename,label_centers", PLAN_CASES.items())
def test_plans_02_and_03_yield_six_labelled_drawing_polygons(filename, label_centers):
    image_path = PLANS_DIR / filename
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    assert image is not None

    annotations = [_annotation(text, center) for text, center in label_centers.items()]
    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        85.0,
        source_doc=str(image_path),
        ocr_annotations=annotations,
    )

    assert len(rooms) == 6
    assert {room.name for room in rooms} == set(label_centers)
    for room in rooms:
        assert len(room.polygon) >= 3
        assert room.area_m2 >= 1.0
        assert all(np.isfinite(value) for point in room.polygon for value in point)
        assert "Parametric room boundary" not in (room.provenance.notes or "")
        assert room.provenance.source_document == str(image_path)

        contour = np.array(
            [[round(x * 85.0), round(y * 85.0)] for x, y in room.polygon],
            dtype=np.int32,
        )
        center = label_centers[room.name]
        assert cv2.pointPolygonTest(contour, center, False) >= 0


def test_plan_01_grouped_door_evidence_restores_six_labelled_polygons():
    image_path = PLANS_DIR / "plan_01_creston_villa_12x9.png"
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    assert image is not None
    label_centers = {
        "Living Room": (420.0, 332.0),
        "Kitchen": (1020.0, 251.5),
        "Dining": (1020.0, 562.0),
        "Master Bedroom": (420.25, 781.0),
        "Bedroom 2": (895.5, 862.0),
        "Bathroom": (1185.5, 861.8325),
    }
    opening_spans_px = [
        ((731.0, 816.0), (731.0, 896.0)),
        ((731.0, 236.0), (731.0, 322.0)),
        ((1130.0, 412.5), (1221.0, 412.5)),
        ((320.0, 112.0), (399.0, 112.0)),
        ((205.0, 571.5), (299.0, 571.5)),
        ((1125.0, 730.0), (1222.0, 730.0)),
        ((822.0, 730.0), (919.0, 730.0)),
        ((731.0, 456.0), (731.0, 534.0)),
    ]
    ppm = 85.0
    openings = [
        SimpleNamespace(
            kind="door",
            is_uncertain=False,
            span_m=(Vector2D(start[0] / ppm, start[1] / ppm), Vector2D(end[0] / ppm, end[1] / ppm)),
        )
        for start, end in opening_spans_px
    ]
    accepted_spans = []

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        ppm,
        source_doc=str(image_path),
        detected_openings=openings,
        ocr_annotations=[_annotation(text, center) for text, center in label_centers.items()],
        accepted_door_span_output=accepted_spans,
    )

    assert len(accepted_spans) > 2
    assert len(rooms) == 6
    assert {room.name for room in rooms} == set(label_centers)
    for room in rooms:
        contour = np.array(
            [[round(x * ppm), round(y * ppm)] for x, y in room.polygon],
            dtype=np.int32,
        )
        assert cv2.pointPolygonTest(contour, label_centers[room.name], False) >= 0
        _assert_room_record(room, str(image_path))


@pytest.mark.parametrize(
    "text,expected",
    [
        ("ATHROOM", ("Bathroom", "bathroom")),
        ("BATH", ("Bathroom", "bathroom")),
        ("BROOOOO2", ("Bedroom 2", "bedroom")),
        ("BRRROOO3", ("Bedroom 3", "bedroom")),
        ("ROOM3", ("Bedroom 3", "bedroom")),
        ("BEDROOM1", ("Bedroom 1", "bedroom")),
        ("W", ("W", "general")),
        ("3 BEDROOM VILLA", None),
        ("BEDROOM VILLA", None),
        ("GROUND FLOOR PLAN", None),
        ("2 BEDROOM RESIDENCE", None),
        ("BEDROOM DETAIL", None),
        ("3BEDROOMVILLA", None),
    ],
)
def test_room_label_normalization_preserves_narrow_ocr_variants(text, expected):
    assert _match_room_label(text) == expected


def test_small_labelled_room_is_retained_but_unlabelled_sliver_is_not():
    points = [(100, 100), (170, 100), (170, 170), (100, 170)]
    image = _outlined_plan([points])

    labelled = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="small_store.png",
        ocr_annotations=[_annotation("STORE", (135, 135))],
    )
    unlabelled = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="small_store.png",
    )

    assert len(labelled) == 1
    assert labelled[0].name == "STORE"
    assert 0.0 < labelled[0].area_m2 < 1.0
    _assert_room_record(labelled[0], "small_store.png")
    assert unlabelled == []


def test_verified_door_evidence_bypasses_semantic_gap_fallback(monkeypatch):
    def unexpected_fallback(*args, **kwargs):
        raise AssertionError("Semantic gap fallback must not run when a verified door span exists")

    monkeypatch.setattr(
        "multi_model.fusion.information_fusion._semantically_seal_wall_gaps",
        unexpected_fallback,
    )
    image = _two_room_plan_with_door_gap()
    opening = SimpleNamespace(
        kind="door",
        is_uncertain=False,
        span_m=(Vector2D(2.8, 2.0), Vector2D(2.8, 2.6)),
    )

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="verified_door.png",
        detected_openings=[opening],
        ocr_annotations=[
            _annotation("Living Room", (180, 230)),
            _annotation("Kitchen", (380, 230)),
        ],
    )

    assert {room.name for room in rooms} == {"Living Room", "Kitchen"}
    assert all("gap_sealing" not in room.uncertainty for room in rooms)


def test_room_label_outside_core_crop_expands_extraction_bounds():
    image = _outlined_plan([
        [(100, 100), (500, 100), (500, 500), (100, 500)],
    ])
    _, base_offset = extract_line_preserving_wall_crop(image)
    _, expanded_offset = extract_line_preserving_wall_crop(
        image,
        required_boxes=[[(550, 550), (590, 590)]],
    )

    assert expanded_offset[0] + expanded_offset[2] > base_offset[0] + base_offset[2]
    assert expanded_offset[1] + expanded_offset[3] > base_offset[1] + base_offset[3]


def _two_room_plan_with_door_gap():
    image = np.full((650, 700, 3), 255, dtype=np.uint8)
    cv2.rectangle(image, (80, 80), (480, 380), (0, 0, 0), 6)
    cv2.line(image, (280, 80), (280, 200), (0, 0, 0), 6)
    cv2.line(image, (280, 260), (280, 380), (0, 0, 0), 6)
    return image


def _two_room_annotations():
    return [
        _annotation("Living Room", (180, 230)),
        _annotation("Kitchen", (380, 230)),
    ]


def test_irrelevant_segmentation_door_cannot_suppress_semantic_gap_fallback():
    polygon = SimpleNamespace(
        class_name="door",
        polygon=[(120, 120), (150, 120), (150, 150), (120, 150)],
        confidence=0.99,
        area_pixels=900,
    )

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        _two_room_plan_with_door_gap(),
        100.0,
        source_doc="irrelevant_segmentation.png",
        polygons=[polygon],
        ocr_annotations=_two_room_annotations(),
    )

    assert {room.name for room in rooms} == {"Living Room", "Kitchen"}
    assert all(
        room.uncertainty["boundary_evidence"]["accepted_segmentation_door_polygon_count"] == 0
        and room.uncertainty["boundary_evidence"]["rejected_segmentation_door_polygon_count"] == 1
        for room in rooms
    )
    assert all(room.uncertainty["gap_sealing"]["accepted_span_count"] > 0 for room in rooms)


def test_valid_segmentation_door_must_improve_semantic_separation():
    image = _two_room_plan_with_door_gap()
    polygon = SimpleNamespace(
        class_name="door",
        polygon=[(274, 194), (286, 194), (286, 266), (274, 266)],
        confidence=0.99,
        area_pixels=864,
    )

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="valid_segmentation.png",
        polygons=[polygon],
        ocr_annotations=_two_room_annotations(),
    )

    assert {room.name for room in rooms} == {"Living Room", "Kitchen"}
    assert all(
        room.uncertainty["boundary_evidence"]["accepted_segmentation_door_polygon_count"] == 1
        and room.uncertainty["boundary_evidence"]["rejected_segmentation_door_polygon_count"] == 0
        and "gap_sealing" not in room.uncertainty
        for room in rooms
    )


def test_segmentation_door_swing_area_does_not_carve_into_room():
    polygon = SimpleNamespace(
        class_name="door",
        polygon=[(286, 194), (294, 210), (310, 230), (294, 266), (286, 266)],
        confidence=0.99,
        area_pixels=1200,
    )

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        _two_room_plan_with_door_gap(),
        100.0,
        source_doc="door_swing.png",
        polygons=[polygon],
        ocr_annotations=_two_room_annotations(),
    )

    kitchen = next(room for room in rooms if room.name == "Kitchen")
    expected = Polygon([(2.85, 0.85), (4.75, 0.85), (4.75, 3.75), (2.85, 3.75)])
    assert Polygon(kitchen.polygon).area >= expected.area * 0.985
    assert kitchen.uncertainty["boundary_evidence"]["accepted_segmentation_door_polygon_count"] == 1


def test_irrelevant_detected_door_span_cannot_suppress_semantic_gap_fallback():
    opening = SimpleNamespace(
        kind="door",
        is_uncertain=False,
        span_m=(Vector2D(1.2, 2.0), Vector2D(1.8, 2.0)),
    )

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        _two_room_plan_with_door_gap(),
        100.0,
        source_doc="irrelevant_detected_door.png",
        detected_openings=[opening],
        ocr_annotations=_two_room_annotations(),
        source_crop_px=(100, 200, 700, 650),
    )

    assert {room.name for room in rooms} == {"Living Room", "Kitchen"}
    assert all(
        room.uncertainty["boundary_evidence"]["accepted_detected_door_span_count"] == 0
        and room.uncertainty["boundary_evidence"]["rejected_detected_door_span_count"] == 1
        for room in rooms
    )
    assert all(room.uncertainty["gap_sealing"]["accepted_span_count"] > 0 for room in rooms)
    assert all(
        room.uncertainty["gap_sealing"]["coordinate_frame"] == "source_image_pixels"
        and room.uncertainty["gap_sealing"]["source_crop_px"] == [100, 200, 700, 650]
        and all(span["start"][0] >= 100 and span["start"][1] >= 200 for span in room.uncertainty["gap_sealing"]["accepted_spans_px"])
        for room in rooms
    )


def test_rejected_detected_door_is_not_serialized_as_an_opening(monkeypatch):
    engine = InformationFusionEngine()
    room = Room(
        id="room_01",
        name="Living Room",
        room_type="living_room",
        polygon=[(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)],
        area_m2=4.0,
        space_labels=["Living Room"],
        dimension_estimate_m={"width_m": 2.0, "length_m": 2.0, "basis": "minimum_rotated_rectangle", "confidence": 0.5},
        uncertainty={"limitations": []},
        provenance=ProvenanceRecord(source_document="openings.png", confidence=0.5),
    )
    monkeypatch.setattr(
        engine,
        "_extract_authentic_rooms_from_drawing",
        lambda *args, **kwargs: [room],
    )
    provenance = ProvenanceRecord(source_document="openings.png", confidence=0.9)
    door = SimpleNamespace(
        kind="door",
        is_uncertain=False,
        position_m=Vector2D(1.0, 1.0),
        width_m=0.9,
        hosting_wall_id=None,
        provenance=provenance,
    )
    window = SimpleNamespace(
        kind="window",
        is_uncertain=False,
        position_m=Vector2D(1.0, 0.0),
        width_m=1.2,
        hosting_wall_id=None,
        provenance=provenance,
    )

    project = engine.fuse(
        image_input=np.full((100, 100, 3), 255, dtype=np.uint8),
        scale_pixels_per_metre=100.0,
        source_doc="openings.png",
        detected_openings=[door, window],
    )
    storey = next(iter(next(iter(project.buildings.values())).storeys.values()))

    assert not storey.doors
    assert len(storey.windows) == 1


def test_detected_opening_positions_use_the_room_coordinate_frame():
    storey = Storey(id="storey_01", name="Ground Floor")
    storey.walls["wall_01"] = Wall(
        id="wall_01",
        start=Vector2D(0.0, 0.5),
        end=Vector2D(3.0, 0.5),
        thickness=0.15,
        height=2.8,
    )
    opening = SimpleNamespace(
        kind="door",
        is_uncertain=False,
        position_m=Vector2D(2.0, 1.0),
        width_m=0.9,
        hosting_wall_id=None,
        provenance=ProvenanceRecord(source_document="openings.png", confidence=0.9),
    )
    InformationFusionEngine()._fuse_openings(
        storey,
        None,
        [opening],
        "openings.png",
        accepted_door_spans=[opening],
    )

    door = next(iter(storey.doors.values()))
    assert door.position.x == pytest.approx(2.0)
    assert door.position.y == pytest.approx(1.0)
    assert door.wall_id == "wall_01"


def test_unlabelled_fixture_enclave_is_not_emitted_as_room():
    image = _outlined_plan([
        [(100, 100), (600, 100), (600, 600), (100, 600)],
        [(250, 100), (400, 100), (400, 250), (250, 250)],
    ])

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="fixture_enclave.png",
        ocr_annotations=[_annotation("Living Room", (180, 180))],
    )

    assert len(rooms) == 1
    assert rooms[0].name == "Living Room"


def test_adjacent_unlabelled_room_outside_labelled_polygon_is_retained():
    image = _outlined_plan([
        [(80, 80), (280, 80), (280, 380), (80, 380)],
        [(280, 280), (400, 280), (400, 400), (280, 400)],
    ])
    dimension = ExtractedDimension(
        raw_text="1.2m x 1.2m",
        value_metres=1.2,
        unit_detected="m",
        confidence=0.96,
        bbox=[(320, 330), (360, 330), (360, 350), (320, 350)],
        secondary_value_metres=1.2,
        secondary_unit_detected="m",
    )

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        dimensions=[dimension],
        source_doc="adjacent_unlabelled.png",
        ocr_annotations=[_annotation("Living Room", (180, 230))],
    )

    assert len(rooms) == 2
    assert {room.name for room in rooms} == {"Living Room", "Room 2"}
    small_room = next(room for room in rooms if room.name == "Room 2")
    assert 1.0 <= small_room.area_m2 < 1.5
    assert small_room.dimension_estimate_m["basis"] == "ocr_dimension"
    _assert_room_record(small_room, "adjacent_unlabelled.png")


def test_blank_unlabelled_adjacent_enclosure_is_not_fabricated_as_a_room():
    image = _outlined_plan([
        [(80, 80), (280, 80), (280, 380), (80, 380)],
        [(280, 80), (480, 80), (480, 380), (280, 380)],
    ])

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="unverified_adjacent.png",
        ocr_annotations=[_annotation("Living Room", (180, 230))],
    )

    assert [room.name for room in rooms] == ["Living Room"]


@pytest.mark.parametrize("filename,floor_index,label_groups", MULTI_FLOOR_OCR_CASES)
def test_dark_multi_floor_drawings_preserve_labelled_spaces(filename, floor_index, label_groups):
    image_path = PLANS_DIR / filename
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    assert image is not None
    crop, _ = extract_floor_plan_regions(image)[floor_index]
    annotations = [
        _ocr_fixture(text, confidence, bbox)
        for group in label_groups
        for text, confidence, bbox in group
    ]

    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        crop,
        85.0,
        source_doc=str(image_path),
        ocr_annotations=annotations,
    )

    assert len(rooms) == len(label_groups)
    actual_labels = Counter(
        frozenset(label.casefold() for label in room.space_labels)
        for room in rooms
    )
    expected_labels = Counter(
        frozenset(_match_room_label(text)[0].casefold() for text, _, _ in group)
        for group in label_groups
    )
    assert actual_labels == expected_labels

    used_room_ids = set()
    for group in label_groups:
        expected = {_match_room_label(text)[0].casefold() for text, _, _ in group}
        centers = []
        for _, _, bbox in group:
            xs = [point[0] for point in bbox]
            ys = [point[1] for point in bbox]
            centers.append((sum(xs) / len(xs), sum(ys) / len(ys)))
        candidates = []
        for room in rooms:
            if room.id in used_room_ids or not expected.issubset(
                {label.casefold() for label in room.space_labels}
            ):
                continue
            contour = np.array(
                [[round(x * 85.0), round(y * 85.0)] for x, y in room.polygon],
                dtype=np.int32,
            )
            if all(cv2.pointPolygonTest(contour, center, False) >= 0 for center in centers):
                candidates.append(room)
        assert candidates
        used_room_ids.add(candidates[0].id)
    assert len(used_room_ids) == len(rooms)

    for room in rooms:
        _assert_room_record(room, str(image_path))
        gap_sealing = room.uncertainty["gap_sealing"]
        assert gap_sealing["method"] == "ocr_validated_wall_gap_sealing"
        assert gap_sealing["accepted_span_count"] > 0
        assert len(gap_sealing["accepted_spans_px"]) == gap_sealing["accepted_span_count"]
        assert gap_sealing["opening_locations_verified"] is False
        assert gap_sealing["evaluation_dimensions_used"] is False
        assert "candidate opening locations remain unverified" in room.provenance.notes


def test_ocr_retains_room_labels_separately_from_dimensions(monkeypatch):
    service = ArchitecturalOCRExtractionService()
    service.initialize()
    monkeypatch.setattr(
        service,
        "_detect_text_boxes",
        lambda _: [
            RawOCRText("Living Room", 0.97, [(10, 10), (80, 10), (80, 25), (10, 25)]),
            RawOCRText("5.0m", 0.99, [(10, 40), (50, 40), (50, 55), (10, 55)]),
        ],
    )

    dimensions = service.execute(np.ones((100, 200, 3), dtype=np.uint8) * 255)

    assert [dimension.raw_text for dimension in dimensions] == ["5.0m"]
    assert [item.text for item in service.last_raw_texts] == ["Living Room", "5.0m"]


def _outlined_plan(polygons):
    image = np.full((650, 700, 3), 255, dtype=np.uint8)
    for points in polygons:
        cv2.polylines(image, [np.array(points, dtype=np.int32)], True, (0, 0, 0), 6)
    return image


def _assert_room_record(room, source_document):
    polygon = Polygon(room.polygon)
    assert polygon.is_valid
    assert polygon.area > 0.0
    assert room.area_m2 == pytest.approx(polygon.area, abs=0.0002)
    assert room.provenance.source_document == source_document
    assert room.provenance.status == VerificationStatus.AI_INFERRED
    assert room.provenance.confidence > 0.0
    assert room.dimension_estimate_m["width_m"] > 0.0
    assert room.dimension_estimate_m["length_m"] > 0.0
    assert room.dimension_estimate_m["confidence"] >= 0.0
    assert room.uncertainty["scale_source"]
    assert room.uncertainty["scale_confidence"] >= 0.0
    assert room.uncertainty["geometry_confidence"] > 0.0
    assert room.uncertainty["dimension_basis"] == room.dimension_estimate_m["basis"]
    assert isinstance(room.uncertainty["limitations"], list)


@pytest.mark.parametrize(
    "points,label,center",
    [
        ([(80, 80), (480, 80), (480, 380), (80, 380)], "Living Room", (280, 230)),
        ([(80, 80), (480, 80), (480, 250), (280, 250), (280, 480), (80, 480)], "Kitchen", (180, 300)),
        ([(100, 80), (220, 80), (220, 580), (100, 580)], "Corridor", (160, 330)),
        ([(80, 120), (330, 80), (500, 220), (420, 480), (140, 520)], "Office", (300, 300)),
    ],
    ids=["rectangular", "l-shaped", "corridor", "irregular"],
)
def test_room_shapes_keep_real_polygons_dimensions_and_uncertainty(points, label, center):
    image = _outlined_plan([points])
    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        image,
        100.0,
        source_doc="shape_test.png",
        ocr_annotations=[_annotation(label, center)],
    )

    assert len(rooms) == 1
    room = rooms[0]
    assert room.name == label
    assert len(room.polygon) >= 4
    assert room.dimension_estimate_m["basis"] == "minimum_rotated_rectangle"
    _assert_room_record(room, "shape_test.png")
    if label in {"Kitchen", "Office"}:
        assert any("irregular boundary" in item for item in room.uncertainty["limitations"])


def test_open_plan_labels_share_one_polygon_without_fabricated_partitions():
    points = [(80, 80), (480, 80), (480, 380), (80, 380)]
    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        _outlined_plan([points]),
        100.0,
        source_doc="open_plan.png",
        ocr_annotations=[
            _annotation("Living Room", (200, 230)),
            _annotation("Dining Room", (360, 230)),
        ],
    )

    assert len(rooms) == 1
    assert rooms[0].space_labels == ["Living Room", "Dining Room"]
    assert any("no partition was fabricated" in item for item in rooms[0].uncertainty["limitations"])
    _assert_room_record(rooms[0], "open_plan.png")


def test_ocr_room_dimensions_are_used_only_when_their_text_center_is_inside():
    points = [(80, 80), (480, 80), (480, 380), (80, 380)]
    dimension = ExtractedDimension(
        raw_text="4.0m x 3.0m",
        value_metres=4.0,
        unit_detected="m",
        confidence=0.96,
        bbox=[(260, 220), (300, 220), (300, 240), (260, 240)],
        secondary_value_metres=3.0,
        secondary_unit_detected="m",
    )
    calibration = SimpleNamespace(
        scale_source="ocr_dimension_in_drawing",
        provenance=ProvenanceRecord(confidence=0.92),
        footprint_polygon_px=None,
    )
    rooms = InformationFusionEngine()._extract_authentic_rooms_from_drawing(
        _outlined_plan([points]),
        100.0,
        dimensions=[dimension],
        source_doc="dimensioned_room.png",
        calibrated_footprint=calibration,
        ocr_annotations=[_annotation("Living Room", (200, 230))],
    )

    assert len(rooms) == 1
    assert rooms[0].dimension_estimate_m == {
        "width_m": 4.0,
        "length_m": 3.0,
        "basis": "ocr_dimension",
        "raw_text": "4.0m x 3.0m",
        "confidence": 0.96,
    }
    assert rooms[0].uncertainty["scale_source"] == "ocr_dimension_in_drawing"
    assert rooms[0].uncertainty["scale_confidence"] == 0.92


def test_adjacent_rooms_share_one_merged_wall_centerline():
    storey = Storey(id="storey_01")
    storey.rooms["room_01"] = Room(
        id="room_01",
        name="Living Room",
        room_type="living_room",
        polygon=[(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)],
    )
    storey.rooms["room_02"] = Room(
        id="room_02",
        name="Kitchen",
        room_type="kitchen",
        polygon=[(4.0, 0.0), (8.0, 0.0), (8.0, 3.0), (4.0, 3.0)],
    )

    InformationFusionEngine()._fuse_walls(storey, None, 100.0, "adjacent_rooms.png")

    assert len(storey.walls) == 5
    shared = [wall for wall in storey.walls.values() if wall.wall_type == "interior"]
    assert len(shared) == 1
    assert shared[0].start.x == pytest.approx(4.0)
    assert shared[0].end.x == pytest.approx(4.0)
    assert shared[0].start.y == pytest.approx(0.0)
    assert shared[0].end.y == pytest.approx(3.0)
    assert "room_01, room_02" in shared[0].provenance.notes


def test_room_reliability_fields_survive_cbr_json_roundtrip():
    room = Room(
        id="room_01",
        name="Living Room",
        room_type="living_room",
        polygon=[(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)],
        area_m2=12.0,
        space_labels=["Living Room", "Dining Room"],
        dimension_estimate_m={
            "width_m": 4.0,
            "length_m": 3.0,
            "basis": "ocr_dimension",
            "raw_text": "4.0m x 3.0m",
            "confidence": 0.96,
        },
        uncertainty={
            "scale_source": "ocr_dimension_in_drawing",
            "scale_confidence": 0.92,
            "geometry_confidence": 0.86,
            "dimension_basis": "ocr_dimension",
            "limitations": ["Multiple OCR labels share one open-plan polygon; no partition was fabricated."],
        },
        provenance=ProvenanceRecord(
            status=VerificationStatus.AI_INFERRED,
            method=ExtractionMethod.GEOMETRIC_INFERENCE,
            source_document="roundtrip.png",
            confidence=0.86,
        ),
    )

    restored = Room.from_dict(json.loads(json.dumps(room.to_dict())))

    assert restored.to_dict() == room.to_dict()


def test_invalid_polygon_recovery_is_explicit_and_retains_positive_area():
    points, repair = _clean_polygon([(0.0, 0.0), (4.0, 0.0), (0.0, 3.0), (4.0, 3.0)])

    assert repair == "buffer(0); largest recoverable polygon retained"
    assert Polygon(points).is_valid
    assert Polygon(points).area > 0.0


@pytest.mark.parametrize(
    "filename",
    ["plan_04_real_estate_screen.png", "plan_05_house_layout.png"],
)
def test_documented_multi_floor_drawings_separate_into_disjoint_regions(filename):
    image_path = PLANS_DIR / filename
    image = cv2.imread(str(image_path))
    assert image is not None

    regions = extract_floor_plan_regions(image)

    assert len(regions) == 2
    first, second = regions
    assert first[0].size > 0 and second[0].size > 0
    assert first[1][0] + first[1][2] <= second[1][0]
    assert first[1] != second[1]


def test_stacked_floor_crops_do_not_overlap_when_the_gap_is_narrow():
    image = _outlined_plan([
        [(50, 50), (250, 50), (250, 250), (50, 250)],
        [(50, 270), (250, 270), (250, 470), (50, 470)],
    ])

    regions = extract_floor_plan_regions(image)

    assert len(regions) == 2
    first, second = regions
    assert first[1][1] + first[1][3] <= second[1][1]
    assert first[1][1] <= 50 and first[1][1] + first[1][3] >= 250
    assert second[1][1] <= 270 and second[1][1] + second[1][3] >= 470


def test_floor_identity_uses_ocr_labels_before_input_order():
    pipeline = CrestonReconstructionPipeline.__new__(CrestonReconstructionPipeline)
    ground = [_annotation("GROUND FLOOR", (10, 10))]
    first = [_annotation("First Floor", (10, 10))]

    assert pipeline._floor_identity(ground, 1) == ("Ground Floor", 0, "ocr_floor_label")
    assert pipeline._floor_identity(first, 0) == ("First Floor", 1, "ocr_floor_label")
    assert pipeline._floor_identity([_annotation("GROUNDELOOR", (10, 10))], 1) == (
        "Ground Floor", 0, "ocr_floor_label_normalized"
    )
    assert pipeline._floor_identity([_annotation("FIRSTELOOR", (10, 10))], 0) == (
        "First Floor", 1, "ocr_floor_label_normalized"
    )
    assert pipeline._floor_identity([_annotation("FLOOR 10", (10, 10))], 9) == (
        "Floor 10", 9, "inferred_input_order"
    )
    assert pipeline._floor_identity([_annotation("FLOOR 11", (10, 10))], 10) == (
        "Floor 11", 10, "inferred_input_order"
    )
    assert pipeline._floor_identity([], 1) == ("Floor 2", 1, "inferred_input_order")


def test_multi_floor_pipeline_assembles_storeys_and_unique_geometry(tmp_path, monkeypatch):
    input_path = tmp_path / "floor_plan.png"
    assert cv2.imwrite(str(input_path), np.full((20, 22, 3), 255, dtype=np.uint8))
    region_specs = [
        (np.full((10, 10, 3), 10, dtype=np.uint8), (0, 0, 10, 10)),
        (np.full((12, 12, 3), 11, dtype=np.uint8), (10, 0, 12, 12)),
    ]
    monkeypatch.setattr(
        "multi_model.pipeline.extract_floor_plan_regions",
        lambda _: region_specs,
    )

    ocr_service = SimpleNamespace(last_raw_texts=[])
    fused_calls = []

    def fake_fuse(self, **kwargs):
        marker = int(kwargs["image_input"][0, 0, 0])
        floor_name = "Ground Floor" if marker == 10 else "First Floor"
        height = 2.8 if marker == 10 else 3.2
        project = Project(id=self.project_id, name=self.project_name)
        storey = project.get_or_create_primary_storey()
        room = Room(
            id="room_01",
            name=f"{floor_name} Room",
            room_type="living_room",
            polygon=[(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)],
            ceiling_height=height,
            space_labels=[f"{floor_name} Room"],
            dimension_estimate_m={
                "width_m": 4.0,
                "length_m": 3.0,
                "basis": "minimum_rotated_rectangle",
                "confidence": 0.3,
            },
            uncertainty={
                "scale_source": "provided_scale_prior",
                "scale_confidence": 0.35,
                "geometry_confidence": 0.86,
                "dimension_basis": "minimum_rotated_rectangle",
                "limitations": ["Physical scale is uncalibrated or low confidence; metric geometry is uncertain."],
            },
            provenance=ProvenanceRecord(
                status=VerificationStatus.AI_INFERRED,
                method=ExtractionMethod.GEOMETRIC_INFERENCE,
                source_document=kwargs["source_doc"],
                confidence=0.86,
            ),
        )
        room.calculate_area()
        storey.rooms[room.id] = room
        storey.walls["wall_001"] = Wall(
            id="wall_001",
            start=Vector2D(0.0, 0.0),
            end=Vector2D(4.0, 0.0),
            thickness=0.15,
            height=height,
        )
        fused_calls.append(kwargs)
        return project

    monkeypatch.setattr(InformationFusionEngine, "fuse", fake_fuse)

    class FloorOrchestrator:
        def __init__(self):
            self.calls = []
            self.geometry = ArchitecturalGeometryEngine()
            self.geometry.initialize()
            self.validation = MultiTierValidationService()
            self.validation.initialize()
            self.geometry_result = None

        def execute_service(self, name, *args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name == "architectural_understanding":
                return None
            if name == "drawing_segmentation":
                return SimpleNamespace(polygons=[])
            if name == "ocr_extraction":
                marker = int(args[0][0, 0, 0])
                label = "Ground Floor" if marker == 10 else "First Floor"
                ocr_service.last_raw_texts = [_annotation(label, (5, 5))]
                return []
            if name == "scale_calibration":
                return CalibratedFootprint(
                    footprint_bbox_px={"x": 0, "y": 0, "width": 10, "height": 10},
                    footprint_polygon_px=[(0, 0), (9, 0), (9, 9), (0, 9)],
                    calibrated_ppm=100.0,
                    width_m=4.0,
                    length_m=3.0,
                    area_m2=12.0,
                    scale_source="provided_scale_prior",
                    provenance=ProvenanceRecord(
                        status=VerificationStatus.AI_INFERRED,
                        method=ExtractionMethod.GEOMETRIC_INFERENCE,
                        source_document=kwargs["source_doc"],
                        confidence=0.35,
                    ),
                )
            if name == "opening_detection":
                return []
            if name == "geometry_reconstruction":
                self.geometry_result = self.geometry.execute(*args, **kwargs)
                return self.geometry_result
            if name == "visual_intelligence":
                return {}
            if name == "validation_service":
                return self.validation.execute(*args, **kwargs)
            raise AssertionError(f"Unexpected service: {name}")

        def get_telemetry(self):
            return [{"service_name": name} for name, _, _ in self.calls]

    pipeline = CrestonReconstructionPipeline.__new__(CrestonReconstructionPipeline)
    pipeline.ocr_service = ocr_service
    pipeline.orchestrator = FloorOrchestrator()

    result = pipeline.run(
        [input_path],
        tmp_path / "output",
        project_id="proj_multi_floor",
        project_name="Multi Floor Test",
        scale_pixels_per_metre=100.0,
        client_confirmed_dimensions=None,
    )

    building = result.project.get_primary_building()
    storeys = list(building.storeys.values())
    assert [storey.name for storey in storeys] == ["Ground Floor", "First Floor"]
    assert [storey.elevation for storey in storeys] == pytest.approx([0.0, 2.8])
    assert [storey.height for storey in storeys] == pytest.approx([2.8, 3.2])
    assert all(storey.provenance.confidence == 0.75 for storey in storeys)
    assert all("ocr_floor_label" in storey.provenance.notes for storey in storeys)
    assert result.summary["floor_region_count"] == 2
    assert result.summary["storeys"] == 2
    assert result.summary["calibrated_footprint"] is None
    assert [record["crop_px"] for record in result.summary["calibrated_footprints"]] == [
        [0, 0, 10, 10],
        [10, 0, 12, 12],
    ]
    assert all(call["client_confirmed_dimensions"] is None for call in fused_calls)
    assert all(
        kwargs["client_confirmed_dimensions"] is None
        for name, _, kwargs in pipeline.orchestrator.calls
        if name == "scale_calibration"
    )

    scene = pipeline.orchestrator.geometry_result.scene
    node_names = list(scene.graph.nodes_geometry)
    assert len(node_names) == len(set(node_names)) == 6
    assert sum(name.startswith("bldg_01__storey_01__") for name in node_names) == 3
    assert sum(name.startswith("bldg_01__storey_02__") for name in node_names) == 3
    collision_ids = [box["id"] for box in pipeline.orchestrator.geometry_result.collision_boxes]
    assert len(collision_ids) == len(set(collision_ids)) == 2
    assert result.validation_report.is_valid
    assert Path(result.glb_path).exists()
    saved = json.loads(Path(result.cbr_json_path).read_text(encoding="utf-8"))
    assert len(saved["buildings"]["bldg_01"]["storeys"]) == 2


def test_wall_mesh_contains_real_door_and_window_voids():
    storey = Storey(id="storey_01", name="Ground Floor")
    wall = Wall(
        id="wall_01",
        start=Vector2D(0.0, 0.0),
        end=Vector2D(4.0, 0.0),
        thickness=0.15,
        height=2.8,
        openings=["door_01", "window_01"],
    )
    storey.walls[wall.id] = wall
    storey.doors["door_01"] = Door(
        id="door_01",
        position=Vector2D(2.0, 0.0),
        width=0.9,
        height=2.1,
        wall_id=wall.id,
    )
    storey.windows["window_01"] = Window(
        id="window_01",
        position=Vector2D(3.2, 0.0),
        width=1.2,
        height=1.4,
        sill_height=0.9,
        wall_id=wall.id,
    )

    mesh, bounds = ArchitecturalGeometryEngine()._build_wall_mesh(wall, storey, 0.0)

    assert mesh.is_watertight
    assert len(mesh.faces) > 12
    assert mesh.volume == pytest.approx(4.0 * 0.15 * 2.8 - (0.9 * 2.1 + 1.2 * 1.4) * 0.15)
    assert bounds["bounds"][0] == pytest.approx([0.0, -0.075, 0.0])
    assert bounds["bounds"][1] == pytest.approx([4.0, 0.075, 2.8])


def test_multi_floor_input_rejects_unscoped_client_dimensions(tmp_path, monkeypatch):
    input_path = tmp_path / "floor_plan.png"
    assert cv2.imwrite(str(input_path), np.full((20, 20, 3), 255, dtype=np.uint8))
    monkeypatch.setattr(
        "multi_model.pipeline.extract_floor_plan_regions",
        lambda _: [
            (np.full((10, 10, 3), 255, dtype=np.uint8), (0, 0, 10, 10)),
            (np.full((10, 10, 3), 255, dtype=np.uint8), (10, 0, 10, 10)),
        ],
    )
    pipeline = CrestonReconstructionPipeline.__new__(CrestonReconstructionPipeline)

    with pytest.raises(ValueError, match="scoped to one floor"):
        pipeline.run(
            [input_path],
            tmp_path / "output",
            client_confirmed_dimensions={"width": 8.0, "length": 6.0},
        )
