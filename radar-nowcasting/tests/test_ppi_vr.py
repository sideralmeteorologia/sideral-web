from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from ppi_vr import NODATA, build_document, classify_rgba, parse_legend

FIXTURES = Path(__file__).parent / "fixtures"


def load_legend():
    return json.loads((FIXTURES / "legend.json").read_text(encoding="utf-8"))


def test_legend_has_twenty_classes_and_null_unit():
    parsed = parse_legend(load_legend())
    assert len(parsed) == 20
    assert parsed[0]["value"] == -50.0
    assert parsed[-1]["value"] == 45.0
    assert parsed[10]["value"] == 0.0


def test_classifier_maps_known_color_and_transparent_nodata():
    legend = parse_legend(load_legend())
    palette = np.array([entry["rgb"] for entry in legend], dtype=np.uint8)
    rgba = np.zeros((1, 3, 4), dtype=np.uint8)
    rgba[0, 0] = [*palette[0], 255]
    rgba[0, 1] = [*palette[10], 255]
    rgba[0, 2] = [0, 0, 0, 0]
    grid, qc = classify_rgba(rgba, legend)
    assert int(grid[0, 0]) == -500
    assert int(grid[0, 1]) == 0
    assert int(grid[0, 2]) == NODATA
    assert qc["classifiedPixels"] == 2


def test_intermediate_color_is_interpolated_between_legend_classes():
    legend = parse_legend(load_legend())
    first = np.array(legend[9]["rgb"], dtype=np.float32)
    second = np.array(legend[10]["rgb"], dtype=np.float32)
    middle = np.rint((first + second) / 2).astype(np.uint8)
    rgba = np.array([[[*middle, 255]]], dtype=np.uint8)
    grid, _ = classify_rgba(rgba, legend)
    assert abs(int(grid[0, 0]) - (-25)) <= 2


def test_build_document_preserves_grid_and_marks_georef_pending():
    legend_payload = load_legend()
    palette = np.array([entry["rgb"] for entry in parse_legend(legend_payload)], dtype=np.uint8)
    rgba = np.zeros((4, 5, 4), dtype=np.uint8)
    rgba[:, :4, :] = [*palette[9], 255]
    rgba[:, 4, :] = [0, 0, 0, 0]
    import io
    buffer = io.BytesIO()
    Image.fromarray(rgba).save(buffer, format="PNG")
    doc = build_document(
        buffer.getvalue(), legend_payload, "202612071610",
        "fixture://sample.png", "fixture://legend.json",
    )
    assert doc["grid"]["width"] == 5
    assert doc["grid"]["height"] == 4
    assert doc["qualityControl"]["classifiedPixels"] == 16
    assert doc["georeferencing"]["status"] == "not_calibrated"
    assert doc["product"]["unit"] is None


def test_invalid_timestamp_is_rejected():
    legend = load_legend()
    rgba = np.zeros((1, 1, 4), dtype=np.uint8)
    rgba[0, 0] = [*parse_legend(legend)[0]["rgb"], 255]
    import io
    buffer = io.BytesIO()
    Image.fromarray(rgba).save(buffer, format="PNG")
    try:
        build_document(
            buffer.getvalue(), legend, "bad",
            "fixture://image.png", "fixture://legend.json",
        )
    except ValueError as exc:
        assert "YYYYMMDDHHMM" in str(exc)
    else:
        raise AssertionError("timestamp inválido deveria falhar")
