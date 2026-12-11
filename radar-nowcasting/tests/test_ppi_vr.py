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
    assert meta["azimuthCount"] == 2
    assert meta["gateCount"] == 3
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


def test_resample_uses_catalog_bounds_mercator_geometry():
    import numpy as np
    from ppi_vr import resample_ppi_to_polar, merc_mid_lat, _merc_y
    west, south, east, north = -46.0, -24.7, -40.6, -20.2   # ~ Pico do Couto, ±270 km
    size = 1080
    img = np.zeros((size, size, 4), dtype=np.uint8)
    lat0, lon0 = merc_mid_lat(south, north), (west + east) / 2

    def put(lat, lon, color):
        x = int(round((lon - west) / (east - west) * size - 0.5))
        y = int(round((_merc_y(north) - _merc_y(lat)) / (_merc_y(north) - _merc_y(south)) * size - 0.5))
        img[y - 2:y + 3, x - 2:x + 3] = color

    km_lon = 111.32 * np.cos(np.radians(lat0))
    put(lat0, lon0 + 100 / km_lon, (255, 0, 0, 255))        # 100 km a leste
    put(lat0 - 150 / 111.32, lon0, (0, 0, 255, 255))         # 150 km ao sul
    polar, meta = resample_ppi_to_polar(img, bounds=(west, south, east, north))
    assert not meta["rangeAssumed"] and 240 < meta["rangeMaxKm"] < 260
    step = meta["gateSpacingKm"]
    red = np.argwhere(polar[..., 0] == 255)
    blue = np.argwhere(polar[..., 2] == 255)
    az_r, g_r = red.mean(axis=0)
    az_b, g_b = blue.mean(axis=0)
    assert abs(az_r - 90) <= 1 and abs((g_r + 0.5) * step - 100) < 2
    assert abs(az_b - 180) <= 1 and abs((g_b + 0.5) * step - 150) < 2
    # vizinho mais próximo: nenhuma cor misturada na borda dos pontos
    colors = {tuple(c) for c in polar.reshape(-1, 4)}
    assert colors <= {(0, 0, 0, 0), (255, 0, 0, 255), (0, 0, 255, 255)}


def test_resample_rejects_incoherent_bounds():
    import numpy as np
    import pytest
    from ppi_vr import resample_ppi_to_polar
    img = np.zeros((100, 100, 4), dtype=np.uint8)
    with pytest.raises(ValueError):
        # o que o bug do workflow produzia: sinal do oeste perdido
        resample_ppi_to_polar(img, bounds=(45.76, -24.70, -40.83, -20.20))
