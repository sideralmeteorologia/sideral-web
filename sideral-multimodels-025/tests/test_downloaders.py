import requests
import pytest

from sideral_multimodels_025.providers import downloaders


def test_icon_v1_url_uses_dwd_v1_layout_and_encoded_cycle():
    assert downloaders.icon_v1_url("T_2M", "20261205", "00", 6) == (
        "https://opendata.dwd.de/weather/nwp/v1/m/icon/p/T_2M/"
        "r/2026-12-05T00%3A00/s/PT006H00M.grib2"
    )


def test_icon_grid_candidates_use_latest_common_cycle_not_future(monkeypatch):
    def directory_files(_session, url):
        if url.endswith("/CLAT/r/"):
            return [
                "../",
                "2026-12-03T18:00/",
                "2026-12-04T00:00/",
                "2026-12-04T06:00/",
                "2026-12-04T12:00/",
                "2026-12-05T06:00/",
            ]
        if url.endswith("/CLON/r/"):
            return [
                "../",
                "2026-12-03T18:00/",
                "2026-12-04T00:00/",
                "2026-12-04T06:00/",
                "2026-12-04T12:00/",
            ]
        raise AssertionError(f"URL inesperada: {url}")

    monkeypatch.setattr(downloaders, "_directory_files", directory_files)
    candidates = downloaders._icon_grid_run_candidates(
        object(), "20261205", "00", {}
    )

    assert candidates == [
        ("20261204", "12"),
        ("20261204", "06"),
        ("20261204", "00"),
        ("20261203", "18"),
    ]


def test_download_icon_grid_falls_back_when_latest_cycle_has_incomplete_pair(
    tmp_path, monkeypatch
):
    candidates = [("20261204", "12"), ("20261204", "06")]
    calls = []

    monkeypatch.setattr(
        downloaders,
        "_icon_grid_run_candidates",
        lambda *_args, **_kwargs: candidates,
    )

    def icon_field(_session, param, _date, cycle, _lead, _cache):
        calls.append((param, cycle))
        if cycle == "12" and param == "CLON":
            raise RuntimeError("HTTP 404: arquivo CLON ausente")
        return (param.encode("ascii") + b"-") * 40

    monkeypatch.setattr(downloaders, "_icon_v1_field", icon_field)

    downloaders._download_icon_grid(
        object(), "20261205", "00", tmp_path, {}
    )

    assert calls == [
        ("CLAT", "12"),
        ("CLON", "12"),
        ("CLAT", "06"),
        ("CLON", "06"),
    ]
    grid_path = downloaders.icon_grid_path(tmp_path, "20261205", "00")
    assert grid_path.is_file()
    assert grid_path.stat().st_size > 100
    assert b"CLAT-" in grid_path.read_bytes()
    assert b"CLON-" in grid_path.read_bytes()


def test_get_does_not_retry_permanent_http_404(monkeypatch):
    class Response:
        status_code = 404
        url = "https://example.invalid/missing"

        def raise_for_status(self):
            raise requests.HTTPError("404 Not Found", response=self)

    class Session:
        calls = 0

        def get(self, *_args, **_kwargs):
            self.calls += 1
            return Response()

    session = Session()
    monkeypatch.setattr(
        downloaders.time,
        "sleep",
        lambda *_args, **_kwargs: pytest.fail("HTTP 404 não deve gerar retry"),
    )

    with pytest.raises(RuntimeError, match="HTTP 404"):
        downloaders._get(session, "https://example.invalid/missing")

    assert session.calls == 1


def test_icon_grid_candidates_decode_dwd_percent_encoded_cycle_names(monkeypatch):
    listings = {
        "/CLAT/r/": [
            "../",
            "2026-12-05T18%3A00/",
            "2026-12-06T00%3A00/",
            "2026-12-06T06%3A00/",
        ],
        "/CLON/r/": [
            "../",
            "2026-12-05T18%3A00/",
            "2026-12-06T00%3A00/",
        ],
    }

    def directory_files(_session, url):
        for suffix, entries in listings.items():
            if url.endswith(suffix):
                return entries
        raise AssertionError(f"URL inesperada: {url}")

    monkeypatch.setattr(downloaders, "_directory_files", directory_files)
    candidates = downloaders._icon_grid_run_candidates(
        object(), "20261206", "00", {}
    )

    # A rodada futura 06Z é ignorada; 00Z e 18Z são reconhecidas após unquote.
    assert candidates == [
        ("20261206", "00"),
        ("20261205", "18"),
    ]
