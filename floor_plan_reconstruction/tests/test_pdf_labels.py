"""Room labels from a PDF text layer drive room names and types, and their
stated sizes are compared with the measured rooms without changing them."""
from __future__ import annotations

import pytest

from pdf_labels import extract_room_labels, parse_stated_size, room_type_for_label
from room_types import infer_room_types


def test_stated_sizes_parse_in_feet_metres_and_millimetres():
    feet = parse_stated_size("17'0\"X16'0\"")
    assert feet["unit"] == "ft-in"
    assert feet["a_m"] == pytest.approx(5.182, abs=1e-3)
    assert feet["b_m"] == pytest.approx(4.877, abs=1e-3)
    assert parse_stated_size("8'0\"X4'9\"")["b_m"] == pytest.approx(1.448, abs=1e-3)
    assert parse_stated_size("3.5 x 4.2") == {"text": "3.5 x 4.2", "unit": "m", "a_m": 3.5, "b_m": 4.2}
    assert parse_stated_size("3500 X 4200")["a_m"] == 3.5
    assert parse_stated_size("MASTER BED") is None
    assert parse_stated_size("41'-6\"") is None  # a single overall dimension is not a room size


def test_label_words_map_to_room_types():
    assert room_type_for_label("MASTER BED") == "bedroom"
    assert room_type_for_label("TOILET") == "bathroom"
    assert room_type_for_label("DRESS") == "unknown"
    assert room_type_for_label("KITCHEN") == "kitchen"
    assert room_type_for_label("LIVING") == "living_room"
    assert room_type_for_label("BALCONY") == "balcony"
    assert room_type_for_label("POOJA") is None
    assert room_type_for_label("HIGH ROOF") is None


def _room(room_id, x, y, w, h, ppm=100.0):
    return {
        "id": room_id,
        "polygon_px": [[x, y], [x + w, y], [x + w, y + h], [x, y + h]],
        "bounds_px": [x, y, w, h],
        "area_px": w * h,
        "fill_ratio": 1.0,
        "area_m2": round(w * h / ppm / ppm, 3),
        "bounds_m": [x / ppm, y / ppm, w / ppm, h / ppm],
        "center_px": [x + w / 2, y + h / 2],
    }


def _label(text, cx, cy, size=None):
    return {
        "text": text,
        "room_type": room_type_for_label(text),
        "center_px": [cx, cy],
        "stated_size": parse_stated_size(size) if size else None,
    }


def test_labels_name_rooms_and_report_size_differences():
    rooms = [
        _room(0, 0, 0, 500, 480),      # 5.0 x 4.8 m, close to 17'x16'
        _room(1, 500, 0, 600, 330),    # kitchen and dining merged into one room
        _room(2, 0, 480, 230, 150),    # unlabelled small room
    ]
    labels = [
        _label("MASTER BED", 250, 240, "17'0\"X16'0\""),
        _label("KITCHEN", 650, 150, "11'0\"X11'0\""),
        _label("DINING", 950, 150, "11'3\"X11'0\""),
        _label("HIGH ROOF", 3000, 3000),  # no type, no size: ignored
        _label("GYM ROOM", 4000, 4000, "15'9\"X11'0\""),  # usable but outside every room
    ]
    result = infer_room_types(rooms, drawing_labels=labels)
    by_id = {room["room_id"]: room for room in result["rooms"]}

    bed = by_id[0]
    assert (bed["name"], bed["room_type"], bed["source"]) == ("Master Bed", "bedroom", "drawing_label")
    assert bed["needs_confirmation"] is False
    assert bed["size_check"]["stated_m"] == [4.88, 5.18]
    assert bed["size_check"]["measured_m"] == [4.8, 5.0]

    merged = by_id[1]
    assert merged["source"] == "drawing_label"
    assert merged["needs_confirmation"] is True
    assert set(merged["drawing_labels"]) == {"KITCHEN", "DINING"}
    assert any("wall between them" in reason for reason in merged["reasons"])

    assert by_id[2]["source"] == "inferred"
    assert result["drawing_labels"]["used"] == 2
    assert [item["text"] for item in result["drawing_labels"]["unplaced"]] == ["GYM ROOM"]
    assert result["requires_confirmation"] is True


def test_room_far_from_its_stated_size_needs_confirmation():
    rooms = [_room(0, 0, 0, 500, 640)]  # long side 6.4 m against a stated 5.18 m
    result = infer_room_types(rooms, drawing_labels=[_label("MASTER BED", 250, 300, "17'0\"X16'0\"")])
    room = result["rooms"][0]
    assert room["needs_confirmation"] is True
    assert room["size_check"]["side_difference_pct"] > 15


def test_repeated_labels_are_numbered_and_unknown_types_keep_their_name():
    rooms = [_room(0, 0, 0, 240, 150), _room(1, 300, 0, 240, 145), _room(2, 600, 0, 120, 150)]
    labels = [
        _label("TOILET", 120, 75, "8'0\"X5'0\""),
        _label("TOILET", 420, 70, "8'0\"X4'9\""),
        _label("POOJA", 660, 75, "4'0\"X5'0\""),
    ]
    names = {room["room_id"]: (room["name"], room["room_type"]) for room in infer_room_types(rooms, drawing_labels=labels)["rooms"]}
    assert names == {0: ("Toilet 1", "bathroom"), 1: ("Toilet 2", "bathroom"), 2: ("Pooja", "unknown")}


def test_without_labels_behaviour_is_unchanged():
    rooms = [_room(0, 0, 0, 500, 480)]
    result = infer_room_types(rooms)
    assert result["rooms"][0]["source"] == "inferred"
    assert result["drawing_labels"] == {"used": 0, "unplaced": []}
    assert "no machine-readable room labels" in result["notes"]


def test_extracts_labels_from_a_pdf_text_layer_in_raster_pixels(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    pdf = tmp_path / "plan.pdf"
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((300, 170), "MASTER BED", fontsize=7)
    page.insert_text((300, 179), "17'0\"X16'0\"", fontsize=7)
    page.insert_text((200, 470), "GROUND FLOOR  PLAN", fontsize=9)
    page.insert_text((480, 280), "45'", fontsize=7)
    document.save(pdf)
    document.close()

    result = extract_room_labels(pdf, [1653, 2339])
    assert result["skipped_reason"] is None
    assert [label["text"] for label in result["labels"]] == ["MASTER BED"]
    label = result["labels"][0]
    assert label["room_type"] == "bedroom"
    assert label["stated_size"]["text"] == "17'0\"X16'0\""
    # 200 ppi raster of an A4 page: x ~ (300 + half the text width) * 200/72.
    assert 830 < label["center_px"][0] < 960
    assert 440 < label["center_px"][1] < 480

    assert extract_room_labels(pdf, [1653, 2339], deskew_deg=1.5)["skipped_reason"] == "raster_deskewed"
    assert extract_room_labels(tmp_path / "plan.png", [10, 10])["skipped_reason"] == "not_pdf"
