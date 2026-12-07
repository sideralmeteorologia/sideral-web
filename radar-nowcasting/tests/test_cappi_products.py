import numpy as np
from process_cappi_products import HEADER, MAGIC, NODATA, calculate_products, decode_bin, encode_bin


def test_binary_header_and_roundtrip():
    grid = np.array([[10, 20], [NODATA, 40]], dtype=np.float32)
    data = encode_bin(grid, "202612071500", "macae", "CREF", "dBZ", "DERIVED", -1,
                      np.array([-23., -22.]), np.array([-42., -41.]))
    assert len(data) == HEADER.size + 16
    assert data[:8] == MAGIC
    np.testing.assert_array_equal(decode_bin(data), grid)


def test_vertical_products():
    levels = np.array([2000, 3000, 4000, 5000], dtype=float)
    dbz = np.array([
        [[20., 10.], [NODATA, 25.]],
        [[30., 15.], [NODATA, 35.]],
        [[40., 20.], [NODATA, 45.]],
        [[25., 18.], [NODATA, 30.]],
    ], dtype=np.float32)
    products = calculate_products(dbz, levels)
    assert products["CREF"][0][0, 0] == 40
    assert products["COMPOSTA"][0][0, 0] == 40
    assert "MESH" in products and "POSH" in products
    assert products["MESH"][1] == "mm"
    assert products["POSH"][1] == "%"
    assert products["MESH"][0][0, 0] >= 0
    assert 0 <= products["POSH"][0][0, 0] <= 100
    np.testing.assert_array_equal(products["COMPOSTA"][0], products["CREF"][0])
    assert products["ET"][0][0, 0] == 5
    assert products["ET"][0][0, 1] == 5
    assert products["ET"][0][1, 0] == NODATA
    assert products["VIL"][0][0, 0] > 0
    assert products["VILD"][1] == "g/m3"
    assert products["RR"][1] == "mm/h"
    assert products["Z_02KM"][1] == "dBZ"


def test_vil_does_not_bridge_missing_vertical_level():
    levels = np.array([2000, 3000, 4000], dtype=float)
    dbz = np.full((3, 2, 2), NODATA, dtype=np.float32)
    dbz[:, 0, 0] = [25, 30, 35]
    dbz[0, 0, 1], dbz[2, 0, 1] = 25, 35
    products = calculate_products(dbz, levels)
    assert products["VIL"][0][0, 0] > 0
    assert products["VIL"][0][0, 1] == NODATA


def test_png_zero_values_are_transparent(tmp_path):
    from PIL import Image
    from process_cappi_products import render_png
    grid = np.array([[0.0, 25.0], [NODATA, 40.0]], dtype=np.float32)
    path = tmp_path / "zero-transparent.png"
    render_png(grid, np.array([-23.0, -22.0]), np.array([-42.0, -41.0]),
               "macae", "COMPOSTA", "202612071500", "dBZ", "DERIVED",
               {"method": "test"}, path)
    with Image.open(path) as image:
        assert image.mode == "RGBA"
        alpha = np.asarray(image.getchannel("A"))
        assert np.any(alpha == 0)
