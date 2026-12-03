"""Adaptador das publicações sideral-web (sem rede: arquivos lógicos simulados)."""
from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.v3 import data_proxy, release_adapter as ra


def _npz(ny=3, nx=4):
    lat, lon = np.meshgrid(np.linspace(-30, -28, ny), np.linspace(-55, -52, nx), indexing="ij")
    buf = io.BytesIO()
    np.savez(buf, lat=lat.astype("f4"), lon=lon.astype("f4"),
             reflectivity_native_dbz=np.full((ny, nx), 20.0, "f4"),
             reflectivity_composite_dbz=np.full((ny, nx), 35.0, "f4"),
             u10_ms=np.full((ny, nx), 3.0, "f4"), v10_ms=np.full((ny, nx), -4.0, "f4"),
             wind10_ms=np.full((ny, nx), 5.0, "f4"), wind10_dir_deg=np.full((ny, nx), 323.13, "f4"),
             t2_c=np.full((ny, nx), 25.25, "f4"), rain_total_mm=np.array([[0, 1, np.nan, 3]] * ny, "f4")[:, :nx],
             severe_mucapeWrf2=np.full((ny, nx), 1500.0, "f4"), severe_windGust10m=np.full((ny, nx), np.nan, "f4"),
             severe_dewpoint2m=np.full((ny, nx), 9.0, "f4"))
    return buf.getvalue()


META = {
    "model": "CIM WRF 4 KM", "modelKey": "cim_wrf_4km", "resolutionKm": 4, "sourceModel": "ICON",
    "domain": {"approxLon": [-63.6, -41.8], "approxLat": [-35.6, -19.4]},
    "frames": [
        {"time": "2026-12-02_00:00:00", "product": "frames/20261202_000000.npz", "shape": [3, 4],
         "grid": {"dx_m": 4000, "dy_m": 4000}, "variables": ["lat", "lon", "t2_c", "severe_mucapeWrf2"]},
        {"time": "2026-12-02_01:00:00", "product": "frames/20261202_010000.npz", "shape": [3, 4],
         "grid": {"dx_m": 4000, "dy_m": 4000}, "variables": ["lat", "lon", "t2_c"]},
    ],
}
FILES = {"metadata.json": json.dumps(META).encode(), "frames/20261202_000000.npz": _npz(), "frames/20261202_010000.npz": _npz()}
MANIFEST = {"publishedAt": "2026-12-02T03:00:00Z", "_index": {k: {"path": k, "sha256": str(len(v))} for k, v in FILES.items()}}


class Aliases(unittest.TestCase):
    def test_legacy_branches_map_to_current_products(self):
        self.assertEqual(ra.product_for("sideral", "cim-wrf-4km-data"), "cim-wrf-5km-icon")
        self.assertEqual(ra.product_for("sideral", "cim-wrf-3km-icon-data"), "cim-wrf-8km-icon")
        self.assertEqual(ra.product_for("sideral", "sideral-data-cim-wrf-4km-icon-latest"), "cim-wrf-4km-icon")
        self.assertEqual(ra.product_for("global", "nwp-data"), "global-nwp")
        self.assertIsNone(ra.product_for("sideral", "wrf-data"))
        # Brasil 21 km GFS não tem publicação atual: não pode servir dados do ICON.
        self.assertIsNone(ra.product_for("sideral", "wrf-brasil-12km-data"))
        self.assertEqual(ra.product_for("sideral", "wrf-brasil-21km-icon-data"), "brasil-wrf-21km-wrf-icon")
        self.assertIsNone(ra.product_for("sideral", "sideral-data-desconhecido-latest"))

    def test_camel_names(self):
        self.assertEqual(ra.camel("reflectivity_native_dbz"), "reflectivityDbz")
        self.assertEqual(ra.camel("wind10_dir_deg"), "wind10DirDeg")
        self.assertEqual(ra.camel("severe_mucapeWrf2"), "mucapeWrf2")


class WrfContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(ra, "CACHE_DIR", Path(self.tmp.name)),
            patch.object(ra, "manifest", lambda product: MANIFEST),
            patch.object(ra, "logical_file", lambda product, path: FILES[path]),
        ]
        for p in self.patches:
            p.start()
        ra._mem.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_metadata_lists_legacy_frame_names(self):
        result = data_proxy.fetch("sideral", "sideral-data-cim-wrf-4km-icon-latest/metadata.json")
        meta = json.loads(result.body)
        self.assertEqual(result.status, 200)
        self.assertEqual(meta["initTime"], "2026-12-02T00:00:00Z")
        self.assertEqual([f["file"] for f in meta["frames"]], ["frames/f000.json.gz", "frames/f001.json.gz"])
        self.assertEqual(meta["grid"], {"nx": 4, "ny": 3})
        self.assertEqual(meta["displayBoundingBox"]["west"], -63.6)

    def test_frame_has_fields_units_and_identity_checked_by_pages(self):
        result = data_proxy.fetch("sideral", "sideral-data-cim-wrf-4km-icon-latest/frames/f001.json.gz")
        frame = json.loads(gzip.decompress(result.body))
        f = frame["fields"]
        self.assertEqual((frame["model"], frame["forecastHour"], frame["reflectivitySource"]), ("icon", 1, "REFL_10CM_NATIVE"))
        self.assertEqual(frame["initTime"], "2026-12-02T00:00:00Z")
        self.assertEqual(len(f["lat"]), 12)
        self.assertEqual(f["reflectivity"][0], 35.0)          # composta
        self.assertEqual(f["reflectivityDbz"][0], 20.0)       # nível mais baixo
        self.assertAlmostEqual(f["windSpeed"][0], 18.0)       # km/h para o renderizador antigo
        self.assertEqual(f["mucape"][0], 1500.0)
        self.assertIsNone(f["rainTotalMm"][2])                # NaN vira null
        self.assertNotIn("windGust10m", f)                    # campo só com NaN é omitido
        self.assertNotIn("dewpoint2m_dup", f)

    def test_unknown_frame_is_404(self):
        self.assertEqual(data_proxy.fetch("sideral", "sideral-data-cim-wrf-4km-icon-latest/frames/f099.json.gz").status, 404)


class GlobalManifest(unittest.TestCase):
    def test_relative_download_urls_are_removed(self):
        raw = {"validities": [{"file": "F000.json.gz", "files": ["F000.json.gz"],
                               "download_urls": ["data/x/F000.json.gz"], "download_url": "data/x/F000.json.gz"}],
               "download_base_url": "data/x", "file_urls": {"F000.json.gz": "data/x/F000.json.gz"}}
        with patch.object(ra, "logical_file", lambda product, path: json.dumps(raw).encode()):
            result = data_proxy.fetch("global", "nwp-data/data/x/south_america/manifest.json")
        clean = json.loads(result.body)
        self.assertEqual(result.status, 200)
        self.assertNotIn("download_urls", clean["validities"][0])
        self.assertNotIn("download_base_url", clean)
        self.assertEqual(clean["validities"][0]["files"], ["F000.json.gz"])


if __name__ == "__main__":
    unittest.main()


class HodographAdapterTests(unittest.TestCase):
    def test_interp_heights_linear(self):
        import numpy as np
        from backend.v3 import release_adapter as A
        z = np.array([[[0.0]], [[1000.0]], [[3000.0]]])
        v = np.array([[[0.0]], [[10.0]], [[30.0]]])
        out = A._interp_heights(z, v, [500.0, 2000.0, 9000.0])
        self.assertAlmostEqual(out[0, 0, 0], 5.0)
        self.assertAlmostEqual(out[1, 0, 0], 20.0)
        self.assertTrue(np.isnan(out[2, 0, 0]))

    def test_hodo_keys_not_listed_as_variables(self):
        from backend.v3 import release_adapter as A
        self.assertTrue(A._frame_has_hodograph({"variables": ["lat", "hodo_u_ms"]}))
        self.assertFalse(A._frame_has_hodograph({"variables": ["lat"]}))


class FrameFieldFilterTests(unittest.TestCase):
    def test_parse_fields(self):
        from backend.v3 import release_adapter as A
        self.assertIsNone(A.parse_fields(""))
        self.assertEqual(A.parse_fields("b,a,a, ../x"), ("a", "b"))

    def test_unknown_field_returns_full_frame(self):
        import numpy as np
        from backend.v3 import release_adapter as A
        fields = {n: np.zeros(2) for n in ("lat", "lon", "u10Ms", "reflectivity", "t2C")}
        self.assertEqual(set(A._select_fields(fields, ("reflectivity",))), {"lat", "lon", "u10Ms", "reflectivity"})
        self.assertEqual(set(A._select_fields(fields, ("nada",))), set(fields))


class BinaryFrameTests(unittest.TestCase):
    def test_bin_field_roundtrip(self):
        import numpy as np
        from backend.v3 import release_adapter as A
        ny, nx = 3, 4
        values = np.array([[1.25, 2.5, np.nan, 4.0], [10, 11, 12, 13], [-5, -4.75, -4.5, 100]], dtype=float)
        info, blob = A._bin_field(values.ravel(), ny, nx, 2)
        mask = np.unpackbits(np.frombuffer(blob[:info["nanBytes"]], np.uint8))[: ny * nx].astype(bool)
        body = blob[info["nanBytes"]:]
        first = np.frombuffer(body[: 4 * ny], "<i4")
        delta = np.frombuffer(body[4 * ny:], "<i2" if info["delta"] == "i2" else "<i4").reshape(ny, nx - 1)
        out = np.concatenate([first[:, None], delta], axis=1).cumsum(axis=1) / 100.0
        out = out.ravel(); out[mask] = np.nan
        np.testing.assert_allclose(out, values.ravel(), equal_nan=True)
