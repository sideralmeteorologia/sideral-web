from pathlib import Path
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
    capped = (10 ** (53 / 10) / 300.0) ** (1 / 1.4)   # 70 dBZ é núcleo convectivo: Z=300R^1,4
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


# --- variáveis novas -------------------------------------------------------

def test_higher_thresholds_echo_tops_and_h45():
    dbz, levels = _column([55, 50, 40, 20], [2, 3, 4, 5])
    p = calculate_products(dbz, levels)
    assert abs(p["ET30"][0][0, 0] - 4.5) < 1e-5          # 40 em 4 km, 20 em 5 km -> 30 em 4,5
    assert abs(p["H45"][0][0, 0] - 3.5) < 1e-5           # 50 em 3 km, 40 em 4 km -> 45 em 3,5
    assert p["ET50"][0][0, 0] == 3                        # 50 exato em 3 km, nível de cima 40
    weak = calculate_products(*_column([30, 20, 10, 5], [2, 3, 4, 5]))
    assert weak["H45"][0][0, 0] == 0 and weak["ET50"][0][0, 0] == 0


def test_poh_follows_wsr88d_table():
    from process_cappi_products import poh_from_delta_h
    assert list(poh_from_delta_h(np.array([1.0, 1.625, 2.925, 5.5, 8.0]))) == [0, 0, 50, 100, 100]
    levels_km = list(range(2, 17))
    values = [55.0 if h <= 7 else 30.0 for h in levels_km]   # H45 ~7,5 km
    dbz, levels = _column(values, levels_km)
    p = calculate_products(dbz, levels)                       # H0 = 4 km -> dH ~3,5 km
    assert p["POH"][0][0, 0] == 60
    assert p["POH"][4]["environmentalIsothermsAssumed"] is True


def test_layer_composite_reflectivity():
    levels_km = list(range(2, 17))
    values = [10.0] * 15
    values[levels_km.index(5)] = 42.0
    values[levels_km.index(9)] = 33.0
    values[levels_km.index(12)] = 25.0
    p = calculate_products(*_column(values, levels_km))
    assert p["LCR_BAIXA"][0][0, 0] == 42 and p["LCR_MEDIA"][0][0, 0] == 33 and p["LCR_ALTA"][0][0, 0] == 25


def test_accumulation_intervals_cap_gaps():
    from datetime import datetime, timedelta, timezone
    from process_cappi_products import accumulation_intervals
    end = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    times = [end - timedelta(minutes=m) for m in (70, 60, 50, 40, 10, 0)]
    w = accumulation_intervals(times, end, 60, max_gap_min=15)
    # 70: fora; 60: só a borda; 50, 40: 10 min; 10: lacuna de 30 -> 15; 0: 10 min
    assert w == [0.0, 0.0, 10.0, 10.0, 15.0, 10.0]


def test_rain_accumulation_integrates_rate_over_time(tmp_path, monkeypatch):
    import xarray as xr
    from datetime import datetime, timedelta, timezone
    import process_cappi_products as P
    lat, lon = np.linspace(-27.0, -26.89, 12), np.linspace(-52.6, -52.49, 12)
    end = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    items = []
    for m in range(0, 70, 10):
        t = end - timedelta(minutes=m)
        items.append({"id": f"scan{m}", "properties": {"datetime": t.isoformat()},
                      "assets": {"cappi15l": {"href": f"https://x/{m}.nc"}}})
    items.sort(key=P.item_time)
    data = np.full((1, 15, 12, 12), 35.0, dtype=np.float32)
    data[:, :, 5, 5] = np.nan
    ds = xr.Dataset({"dbz": (("time", "sfc", "lat", "lon"), data)},
                    coords={"sfc": ("sfc", np.arange(2, 17, dtype=float), {"units": "km"}), "lat": lat, "lon": lon})
    path = tmp_path / "x.nc"
    ds.to_netcdf(path)
    payload = path.read_bytes()
    monkeypatch.setattr(P, "get_bytes", lambda url: payload)
    acc = P.rain_accumulations("chapeco", items, lat, lon, cache_dir=tmp_path / "cache")
    rate = (10 ** 3.5 / 200.0) ** (1 / 1.6)
    one_h = acc["CHUVA_1H"]
    assert abs(one_h[0][0, 0] - rate) < 1e-3                 # 6 intervalos de 10 min = 1 h
    assert one_h[0][5, 5] == NODATA
    assert one_h[4]["timeCoverage"] == 1.0
    assert acc["CHUVA_24H"][4]["timeCoverage"] < 0.1
    assert len(list((tmp_path / "cache").iterdir())) == 7     # cache reaproveitável


def test_map_draws_zero_in_gray(tmp_path):
    from PIL import Image
    from radar_map import render_radar_map
    lat = np.linspace(-29.3, -24.8, 60)
    lon = np.linspace(-55.1, -50.1, 60)
    grid = np.full((60, 60), NODATA, dtype=np.float32)
    grid[10:50, 10:50] = 0.0
    grid[25:35, 25:35] = 40.0
    path = render_radar_map(tmp_path / "chapeco_mesh_mapa.png", grid, lat, lon,
                            product="MESH", unit="mm", radar="chapeco",
                            timestamp="202612092312", site=(-27.04, -52.60), status="ESTIMATED")
    rgb = np.asarray(Image.open(path).convert("RGB")).astype(int)
    patch = rgb[520:600, 600:800]  # dentro da área zero, longe do núcleo
    assert 40 < patch.mean() < 160 and np.ptp(patch.mean(axis=(0, 1))) < 40  # cinza, não preto



# --- controle de qualidade -------------------------------------------------

def _qc_grid(n=121):
    lat = np.linspace(-28.0, -26.0, n)
    lon = np.linspace(-53.6, -51.4, n)
    dbz = np.full((3, n, n), NODATA, dtype=np.float32)
    return dbz, lat, lon


def test_qc_removes_speckle_and_keeps_storm():
    from process_cappi_products import quality_control
    dbz, lat, lon = _qc_grid()
    dbz[:, 40:60, 40:60] = 40.0          # tempestade 20x20 km
    dbz[2, 100, 100] = 55.0              # pixel isolado em altura
    dbz[2, 10:12, 10] = 50.0             # par isolado
    out, stats = quality_control(dbz, lat, lon)
    assert np.all(out[:, 42:58, 42:58] == 40.0)
    assert out[2, 100, 100] == NODATA and np.all(out[2, 10:12, 10] == NODATA)
    assert stats["removedSpecklePixels"] >= 3 and stats["spokeAzimuthsDeg"] == []


def test_qc_removes_interference_spoke_only():
    from process_cappi_products import quality_control
    dbz, lat, lon = _qc_grid()
    c = 60
    dbz[:, c - 50:c - 8, c - 1:c + 2] = 20.0   # raio reto (lat crescente: aponta para o sul), 3 px
    dbz[:, 70:95, 70:95] = 35.0                 # chuva real a sudeste
    out, stats = quality_control(dbz, lat, lon)
    assert 180 in stats["spokeAzimuthsDeg"]
    assert all(170 <= a <= 190 for a in stats["spokeAzimuthsDeg"])
    assert np.all(out[:, c - 50:c - 8, c] == NODATA)
    assert np.all(out[:, 75:90, 75:90] == 35.0)


def test_hail_core_without_low_echo_is_rejected():
    levels_km = list(range(2, 17))
    values = [20.0] * 15
    values[levels_km.index(12)] = 55.0       # núcleo só em 12 km
    p = calculate_products(*_column(values, levels_km))
    assert p["H45"][0][0, 0] == 0 and p["ET50"][0][0, 0] == 0 and p["POH"][0][0, 0] == 0


def test_stale_scan_is_not_published(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import pytest
    import process_cappi_products as P
    item = {"id": "macae_old", "properties": {"datetime": "2026-12-08T20:45:00Z"},
            "assets": {"cappi15l": {"href": "https://x/old.nc"}}}
    monkeypatch.setattr(P, "multilevel_items", lambda radar: [item])
    with pytest.raises(RuntimeError, match="não é publicado"):
        P.process_one("macae", tmp_path, now=datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc))



# --- confiança média: chuva, isotermas e pluviômetros ------------------------

def test_steiner_separates_core_from_stratiform():
    from process_cappi_products import convective_mask
    z = np.full((60, 60), 25.0)
    z[28:32, 28:32] = 45.0                  # núcleo convectivo
    conv = convective_mask(z, np.ones_like(z, dtype=bool))
    assert conv[30, 30] and conv[27, 30]    # núcleo + raio de expansão
    assert not conv[5, 5]                   # estratiforme uniforme


def test_clear_air_shallow_weak_echo_is_not_rain():
    from process_cappi_products import rain_rate
    shallow = np.array([18.0, NODATA, NODATA], dtype=np.float32).reshape(3, 1, 1)
    deep = np.array([18.0, 17.0, NODATA], dtype=np.float32).reshape(3, 1, 1)
    levels = np.array([2000.0, 3000.0, 4000.0])
    assert rain_rate(shallow, levels)[0][0, 0] == 0
    assert rain_rate(deep, levels)[0][0, 0] > 0


def test_isotherm_heights_from_profile():
    from isotherms import isotherm_heights_km
    z = np.array([100, 800, 1500, 3100, 4400, 5800, 7500, 9600])
    t = np.array([28, 22, 17, 8, 0.5, -7, -18, -33])
    h0, h20 = isotherm_heights_km(z, t)
    assert abs(h0 - (4.4 + 1.4 * 0.5 / 7.5)) < 0.01
    assert abs(h20 - (7.5 + 2.1 * 2 / 15)) < 0.01


def test_snd1_roundtrip_reader(tmp_path):
    import sys
    from datetime import datetime, timezone
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runners" / "soundings"))
    from sounding_pack import SoundingWriter
    from isotherms import PartedFile, Soundings, isotherm_heights_km
    lat, lon = np.array([-27.0, -27.0]), np.array([-52.75, -52.5])
    nlev = 5
    w = SoundingWriter(tmp_path / "s.bin", lat, lon, nlev, 2, {"initTime": "2026-12-10T00:00:00Z"})
    for h, shift in ((12, 0.0), (15, 1.0)):
        levels = {"z": np.tile(np.array([500, 2000, 4000, 6000, 9000.0])[:, None], (1, 2)),
                  "t": np.tile(np.array([25, 15, 3 + shift, -10, -30.0])[:, None], (1, 2))}
        w.add_hour(h, f"2026-12-10T{h:02d}:00:00Z", levels, {})
    w.close()
    data = (tmp_path / "s.bin").read_bytes()
    cut = len(data) // 2
    parts = {"a": data[:cut], "b": data[cut:]}
    fetch = lambda url, a=None, b=None: parts[url][a:b + 1]
    snd = Soundings(PartedFile([("a", cut), ("b", len(data) - cut)], fetch), {"initTime": "2026-12-10T00:00:00Z"})
    z, t, valid, point = snd.profile(-27.0, -52.55, datetime(2026, 12, 10, 14, 50, tzinfo=timezone.utc))
    assert valid.hour == 15 and point == (-27.0, -52.5)
    assert np.allclose(t, [25, 15, 4, -10, -30])
    h0, _ = isotherm_heights_km(z, t)
    assert abs(h0 - (4.0 + 2.0 * 4 / 14)) < 0.01


def test_gauge_bias_applied_only_when_it_helps():
    from datetime import datetime, timezone
    import gauges
    lat = np.linspace(-28.0, -26.0, 201)
    lon = np.linspace(-53.6, -51.6, 201)
    grid = np.full((201, 201), 10.0, dtype=np.float32)
    end = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    rows = [{"id": k, "network": "CEMADEN", "lat": -27.0 + dy, "lon": -52.6 + dx, "rain1h": None,
             "rain24h": 20.0 + 0.5 * k, "observedAt": end}
            for k, (dy, dx) in enumerate([(0.3, 0), (-0.3, 0), (0, 0.4), (0, -0.4), (0.5, 0.5), (-0.5, -0.5)])]
    out, meta = gauges.adjust("CHUVA_24H", grid, lat, lon, (-27.0, -52.6), end, rows)
    assert meta["applied"] and 2.0 < meta["bias"] < 2.4 and meta["pairs"] == 6
    assert abs(float(out[100, 100]) - 10.0 * meta["bias"]) < 1e-4
    few, meta2 = gauges.adjust("CHUVA_24H", grid, lat, lon, (-27.0, -52.6), end, rows[:3])
    assert not meta2["applied"] and np.array_equal(few, grid)


def test_gauge_time_uses_age_minutes_not_text_timezone(monkeypatch):
    import io
    import json as _json
    from datetime import datetime, timezone
    import gauges
    payload = {"updatedAt": "2026-12-10T18:00:00Z", "stations": [
        {"id": "C1", "network": "CEMADEN", "lat": -27.0, "lon": -52.0, "observedAt": "2026-12-10T14:50:00",
         "ageMinutes": 10, "rain1h": 2.0, "rain24h": 30.0},
        {"id": "C2", "network": "CEMADEN", "lat": -27.1, "lon": -52.1, "observedAt": "2026-12-10T14:40:00",
         "ageMinutes": None, "rain1h": 1.0, "rain24h": 10.0},
        {"id": "A1", "network": "ANA", "lat": -27.2, "lon": -52.2, "observedAt": None,
         "ageMinutes": None, "rain1h": None, "rain24h": None},
        {"id": "C3", "network": "CEMADEN", "lat": -27.3, "lon": -52.3, "observedAt": None,
         "ageMinutes": None, "rain1h": 0.0, "rain24h": 12.4}]}
    monkeypatch.setattr(gauges, "_CACHE", {})
    monkeypatch.setattr(gauges, "urlopen", lambda req, timeout=0: io.BytesIO(_json.dumps(payload).encode()))
    rows = gauges.fetch_gauges()
    assert [r["id"] for r in rows] == ["C1", "C2", "C3"]
    assert rows[0]["observedAt"] == datetime(2026, 12, 10, 17, 50, tzinfo=timezone.utc)
    assert rows[1]["observedAt"] == datetime(2026, 12, 10, 17, 40, tzinfo=timezone.utc)  # texto sem fuso = BRT
    assert rows[2]["observedAt"] == datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)  # retrato do backend
    assert rows[2]["timeSource"] == "snapshot"
    assert gauges._CACHE["stats"] == {"stations": 4, "network": 4, "withRain": 3, "withTime": 2, "snapshotTime": 1}


def test_daily_bias_reaches_hourly_and_rr(tmp_path, monkeypatch):
    """Sem pares de 1 h, o viés de 24 h corrige CHUVA_1H e RR."""
    from datetime import datetime, timezone
    import process_cappi_products as P
    import gauges
    lat = np.linspace(-28.0, -26.0, 201)
    lon = np.linspace(-53.6, -51.6, 201)
    end = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    data = np.full((15, 201, 201), 35.0, dtype=np.float32)
    levels = np.arange(2000, 17000, 1000.0)
    item = {"id": "x", "properties": {"datetime": end.isoformat()}, "assets": {"cappi15l": {"href": "https://x/a.nc"}}}
    monkeypatch.setattr(P, "multilevel_items", lambda radar: [item])
    monkeypatch.setattr(P, "_cached_cappi", lambda it, cache: b"")
    monkeypatch.setattr(P, "load_cappi15l", lambda payload: (data, levels, lat, lon, {}))
    monkeypatch.setattr(P, "render_png", lambda *a, **k: None)
    acc = {"CHUVA_1H": (np.full((201, 201), 4.0, np.float32), "mm", "ESTIMATED", -1.0, {"method": "x"}),
           "CHUVA_24H": (np.full((201, 201), 10.0, np.float32), "mm", "ESTIMATED", -1.0, {"method": "x"})}
    monkeypatch.setattr(P, "rain_accumulations", lambda *a, **k: {k2: v for k2, v in acc.items()})
    rows = [{"id": k, "network": "CEMADEN", "lat": -27.0 + dy, "lon": -52.6 + dx, "rain1h": None,
             "rain24h": 20.0, "observedAt": end, "timeSource": "snapshot"}
            for k, (dy, dx) in enumerate([(0.3, 0), (-0.3, 0), (0, 0.4), (0, -0.4), (0.5, 0.5), (-0.5, -0.5)])]
    monkeypatch.setattr(gauges, "fetch_gauges", lambda: rows)
    rr_before = P.rain_rate(data, levels, "chapeco")[0][100, 100]
    summary, d = P.process_one("chapeco", tmp_path, isotherms_km=(4.5, 7.8), cache_dir=None,
                               now=end, use_soundings=False)
    adj = summary["accumulation"]
    assert adj["CHUVA_24H"]["gaugeAdjustment"]["applied"]
    assert adj["CHUVA_1H"]["gaugeAdjustment"]["biasFrom"] == "CHUVA_24H"
    bias = adj["CHUVA_24H"]["gaugeAdjustment"]["bias"]
    assert abs(bias - 2.0) < 0.05
    rr = P.decode_bin((tmp_path / "chapeco_rr_202612101500.bin").read_bytes())
    assert abs(float(rr[100, 100]) - rr_before * bias) < 1e-3
