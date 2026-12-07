from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ppi_vr import (
    HEADER, MAGIC, NODATA, VALUE_SCALE, classify_rgba,
    decode_binary, encode_binary, parse_legend, resample_ppi_to_polar,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load_legend():
    return json.loads((FIXTURES / "legend.json").read_text(encoding="utf-8"))


def test_legend_has_twenty_classes_and_null_unit():
    parsed = parse_legend(load_legend())
    assert len(parsed) == 20
    assert parsed[0]["value"] == -50.0
    assert parsed[-1]["value"] == 45.0
    assert parsed[10]["value"] == 0.0


def test_binary_header_and_roundtrip():
    grid = np.array([[-500, -250, 0], [150, 450, NODATA]], dtype=np.int16)
    packed = encode_binary(grid, "202612071610")
    assert len(packed) == HEADER.size + grid.size * 2
    assert packed[:8] == MAGIC
    meta, restored = decode_binary(packed)
    assert meta["version"] == 2
    assert meta["headerBytes"] == 80
    assert meta["width"] == 3
    assert meta["height"] == 2
    assert meta["dtype"] == "int16-le"
    assert meta["valueScale"] == VALUE_SCALE
    assert meta["unitCode"] == 0
    assert meta["azimuthCount"] == 3
    assert meta["gateCount"] == 2
    assert meta["timestamp"] == "202612071610"
    assert np.array_equal(restored, grid)


def test_classifier_keeps_transparency_as_nodata():
    legend = parse_legend(load_legend())
    rgba = np.zeros((1, 3, 4), dtype=np.uint8)
    rgba[0, 0] = [*legend[0]["rgb"], 255]
    rgba[0, 1] = [*legend[10]["rgb"], 255]
    rgba[0, 2] = [0, 0, 0, 0]
    grid, qc = classify_rgba(rgba, legend)
    assert int(grid[0, 0]) == -500
    assert int(grid[0, 1]) == 0
    assert int(grid[0, 2]) == NODATA
    assert qc["classifiedPixels"] == 2


def test_intermediate_color_is_interpolated():
    legend = parse_legend(load_legend())
    first = np.array(legend[9]["rgb"], dtype=np.float32)
    second = np.array(legend[10]["rgb"], dtype=np.float32)
    middle = np.rint((first + second) / 2).astype(np.uint8)
    rgba = np.array([[[*middle, 255]]], dtype=np.uint8)
    grid, _ = classify_rgba(rgba, legend)
    assert abs(int(grid[0, 0]) - (-25)) <= 2


def test_binary_rejects_truncated_payload():
    grid = np.zeros((2, 2), dtype=np.int16)
    packed = encode_binary(grid, "202612071610")
    try:
        decode_binary(packed[:-1])
    except ValueError as exc:
        assert "Tamanho BIN incorreto" in str(exc)
    else:
        raise AssertionError("BIN truncado deveria falhar")


def test_invalid_timestamp_is_rejected():
    try:
        encode_binary(np.zeros((1, 1), dtype=np.int16), "bad")
    except ValueError as exc:
        assert "YYYYMMDDHHMM" in str(exc)
    else:
        raise AssertionError("timestamp inválido deveria falhar")


def test_polar_resampling_has_360_azimuths_and_radial_gates():
    image = np.zeros((101, 101, 4), dtype=np.uint8)
    image[:, :, 3] = 255
    polar, meta = resample_ppi_to_polar(image)
    assert polar.shape == (360, 50, 4)
    assert meta["azimuthCount"] == 360
    assert meta["azimuthStepDeg"] == 1.0
    assert meta["gateCount"] == 50
    assert meta["elevationSweep"] == 1
    assert meta["nativeGates"] is False
