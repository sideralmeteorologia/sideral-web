import json
import numpy as np
import pytest

from sideral_multimodels_025.processing import _precip_steps, _to_canonical_units


def test_precip_step_range_parsing():
    assert _precip_steps({"GRIB_stepRange": "6-12"}, 12) == (6.0, 12.0)
    assert _precip_steps({"GRIB_startStep": 0, "GRIB_endStep": 18}, 18) == (0.0, 18.0)


def test_temperature_and_pressure_units():
    temp = _to_canonical_units(np.array([273.15, 293.15]), "t2m", "K")
    np.testing.assert_allclose(temp, [0.0, 20.0], atol=1e-5)
    pressure = _to_canonical_units(np.array([100000.0]), "msl", "Pa")
    np.testing.assert_allclose(pressure, [1000.0])


def test_common_model_surface_field_aliases():
    from sideral_multimodels_025.processing import _canonical_field

    assert _canonical_field("2t", {}) == "t2m"
    assert _canonical_field("2d", {}) == "d2m"
    assert _canonical_field("10u", {}) == "u10"
    assert _canonical_field("10v", {}) == "v10"
    assert _canonical_field("prmsl", {}) == "msl"
    assert _canonical_field("unknown_field", {}) is None


def test_icon_downloader_skips_leads_beyond_native_horizon_without_network(monkeypatch, tmp_path):
    from sideral_multimodels_025.providers import downloaders

    monkeypatch.setattr(downloaders, "_session", lambda: None)
    downloaders.download_icon("20261026", "06", [126, 132, 138, 144], tmp_path)
    assert not (tmp_path / "icon" / "2026102606").exists()


def test_matrix_json_writer_never_emits_nan_or_infinity(tmp_path):
    from sideral_multimodels_025.processing import _write_matrix_json

    path = tmp_path / "matrix.json"
    matrix = np.array([[1.25, np.nan], [3.5, np.inf]], dtype=np.float32)
    with path.open("w", encoding="utf-8") as stream:
        _write_matrix_json(stream, matrix)
    parsed = json.loads(path.read_text(encoding="utf-8"))
    assert parsed == [[1.25, None], [3.5, None]]


def test_icon_v1_urls_follow_dwd_open_data_layout():
    from sideral_multimodels_025.providers import downloaders

    assert downloaders.icon_v1_url("T_2M", "20261205", "06", 6) == (
        "https://opendata.dwd.de/weather/nwp/v1/m/icon/p/T_2M/r/2026-12-05T06%3A00/s/PT006H00M.grib2"
    )
    assert downloaders.icon_v1_url("CLAT", "20261205", "18", 0).endswith("/CLAT/r/2026-12-05T18%3A00/s/PT000H00M.grib2")
