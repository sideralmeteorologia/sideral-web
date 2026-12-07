import struct
import numpy as np
from doppler_products import OUT_HEADER, OUT_MAGIC, NODATA, derive, write_product


def test_derive_returns_four_image_derived_diagnostics():
    n, gates = 360, 80
    theta = np.arange(n)[:, None] * 2 * np.pi / n
    radius = np.arange(gates)[None, :]
    vr = 12 * np.sin(theta) * np.exp(-radius / 100)
    meta = {"rangeMaxKm": 250.0, "gateSpacingKm": 250.0 / gates,
            "timestamp": "202612071500", "station": "PICO_DO_COUTO"}
    products = derive(vr.astype(np.float32), meta)
    assert set(products) == {"NROT", "SHEAR", "DIVERGENCIA", "VROT"}
    for grid, unit, method in products.values():
        assert grid.shape == vr.shape
        assert np.isfinite(grid).any()
        assert unit and method


def test_product_binary_has_valid_header_and_payload(tmp_path):
    meta = {"timestamp": "202612071500", "station": "PICO_DO_COUTO"}
    grid = np.array([[1.0, np.nan], [2.0, 3.0]], dtype=np.float32)
    path = tmp_path / "sample.bin"
    write_product(path, grid, meta, "NROT", "1", "normalized")
    raw = path.read_bytes()
    fields = OUT_HEADER.unpack(raw[:OUT_HEADER.size])
    assert fields[0] == OUT_MAGIC
    assert fields[1] == 1
    assert fields[2] == OUT_HEADER.size
    assert fields[3:5] == (2, 2)
    restored = np.frombuffer(raw, dtype="<f4", offset=OUT_HEADER.size).reshape(2, 2)
    assert restored[0, 1] == NODATA
