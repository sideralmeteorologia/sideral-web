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


# --- valores de referência calculados à mão -------------------------------

def _column(values, levels_km):
    levels = np.asarray(levels_km, dtype=float) * 1000
    dbz = np.asarray(values, dtype=np.float32).reshape(-1, 1, 1)
    return dbz, levels


def test_echo_top_interpolates_to_threshold():
    dbz, levels = _column([40, 30, 10], [2, 3, 4])
    et = calculate_products(dbz, levels)["ET"][0][0, 0]
    # 30 dBZ em 3 km, 10 dBZ em 4 km: 18 dBZ fica a 60% do caminho.
    assert abs(et - 3.6) < 1e-5


def test_echo_top_without_data_above_stays_at_level():
    dbz, levels = _column([40, 30, NODATA], [2, 3, 4])
    assert calculate_products(dbz, levels)["ET"][0][0, 0] == 3


def test_rain_rate_uses_lowest_level_and_hail_cap():
    a, b = 200.0, 1.6
    capped = (10 ** (53 / 10) / a) ** (1 / b)
    dbz, levels = _column([70, 20, 20], [2, 3, 4])
    rr = calculate_products(dbz, levels)["RR"][0][0, 0]
    assert abs(rr - capped) / capped < 1e-5          # ~100 mm/h, não ~865 mm/h
    dbz, levels = _column([35, 50, 20], [2, 3, 4])
    rr = calculate_products(dbz, levels)["RR"][0][0, 0]
    assert abs(rr - (10 ** 3.5 / a) ** (1 / b)) < 1e-3  # usa 2 km, não 3 km
    dbz, levels = _column([5, 5, 5], [2, 3, 4])
    assert calculate_products(dbz, levels)["RR"][0][0, 0] == 0


def test_rain_rate_tropical_relation_for_northeast_coast():
    dbz, levels = _column([40, 30, 20], [2, 3, 4])
    rr = calculate_products(dbz, levels, radar="natal")["RR"][0][0, 0]
    assert abs(rr - (10 ** 4 / 250.0) ** (1 / 1.2)) < 1e-3


def test_vil_caps_reflectivity_at_56_dbz():
    hail = calculate_products(*_column([70, 70], [2, 3]))["VIL"][0][0, 0]
    cap = calculate_products(*_column([56, 56], [2, 3]))["VIL"][0][0, 0]
    assert abs(hail - cap) < 1e-6
    expected = 3.44e-6 * (10 ** 5.6) ** (4 / 7) * 1000  # kg/m2 em 1 km
    assert abs(cap - expected) / expected < 1e-5


def _witt_reference(dbz_values, levels_km, h0, h20):
    shi = 0.0
    for i in range(len(levels_km) - 1):
        def flux(z):
            return 5e-6 * 10 ** (0.084 * z) * min(max((z - 40) / 10, 0), 1)
        def wt(h):
            return min(max((h - h0) / (h20 - h0), 0), 1)
        shi += 0.1 * 0.5 * (wt(levels_km[i]) * flux(dbz_values[i]) +
                            wt(levels_km[i + 1]) * flux(dbz_values[i + 1])) * 1000 * (levels_km[i + 1] - levels_km[i])
    mesh = 2.54 * shi ** 0.5
    posh = round(min(max(29 * np.log(shi / max(57.5 * h0 - 121, 20)) + 50, 0), 100) / 10) * 10
    return mesh, posh


def test_mesh_posh_match_witt_1998_reference():
    levels_km = list(range(2, 17))
    values = [55.0 if h <= 12 else NODATA for h in levels_km]
    dbz, levels = _column(values, levels_km)
    products = calculate_products(dbz, levels)
    mesh, posh = _witt_reference(values[:11], levels_km[:11], 4.0, 7.0)
    assert abs(products["MESH"][0][0, 0] - mesh) < 1e-3
    assert products["POSH"][0][0, 0] == posh


def test_isotherm_override_changes_posh_and_is_flagged():
    levels_km = list(range(2, 17))
    values = [55.0 if h <= 12 else NODATA for h in levels_km]
    dbz, levels = _column(values, levels_km)
    default = calculate_products(dbz, levels)
    tropical = calculate_products(dbz, levels, isotherms_km=(4.8, 8.3))
    assert tropical["POSH"][0][0, 0] < default["POSH"][0][0, 0]
    assert default["POSH"][4]["environmentalIsothermsAssumed"] is True
    assert tropical["POSH"][4]["environmentalIsothermsAssumed"] is False


def test_index_level_coordinate_is_not_read_as_km(tmp_path):
    import xarray as xr
    from process_cappi_products import load_cappi15l
    data = np.full((1, 15, 2, 2), 30.0, dtype=np.float32)
    ds = xr.Dataset({"dbz": (("time", "sfc", "lat", "lon"), data)},
                    coords={"sfc": np.arange(15), "lat": [-27.0, -26.9], "lon": [-52.6, -52.5]})
    path = tmp_path / "cappi.nc"
    ds.to_netcdf(path)
    _, levels, _, _, source = load_cappi15l(path.read_bytes())
    assert levels[0] == 2000 and levels[-1] == 16000
    assert source["levelsAssumed"] is True


def test_map_png_is_opaque_and_full_size(tmp_path):
    from PIL import Image
    from radar_map import render_radar_map
    lat = np.linspace(-29.3, -24.8, 60)
    lon = np.linspace(-55.1, -50.1, 60)
    grid = np.full((60, 60), NODATA, dtype=np.float32)
    grid[20:40, 20:40] = 45.0
    path = render_radar_map(tmp_path / "chapeco_composta_mapa.png", grid, lat, lon,
                            product="COMPOSTA", unit="dBZ", radar="chapeco",
                            timestamp="202612092312", site=(-27.04, -52.60), status="DERIVED",
                            sites=[{"name": "chapeco", "lat": -27.04, "lon": -52.60}])
    with Image.open(path) as image:
        assert image.size == (1400, 815)
        rgba = np.asarray(image.convert("RGBA"))
    assert rgba[..., 3].min() == 255
    assert rgba[300:500, 500:900, :3].max() > 200   # eco desenhado
