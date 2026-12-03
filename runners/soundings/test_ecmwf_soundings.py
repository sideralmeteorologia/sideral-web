#!/usr/bin/env python3
"""Testes sem rede do coletor de sondagens ECMWF."""
from __future__ import annotations
import sys, tempfile, unittest
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ecmwf_soundings as es
import sounding_pack as sp


class EcmwfSoundingsTest(unittest.TestCase):
    def test_region_indices_on_global_quarter_degree_grid(self):
        rows, cols, lats, lons = es.region_indices(90.0, -180.0, -0.25, 0.25, 721, 1440)
        self.assertEqual(lats[0], 15.0); self.assertEqual(lats[-1], -60.0)
        self.assertEqual(lons[0], -95.0); self.assertEqual(lons[-1], -25.0)
        self.assertEqual(rows.size, 151); self.assertEqual(cols.size, 141)
        self.assertTrue(np.allclose(np.diff(lats), -0.5)); self.assertTrue(np.allclose(np.diff(lons), 0.5))
        # Grade com longitude 0..359.75 dá o mesmo recorte.
        _, _, _, lons2 = es.region_indices(90.0, 0.0, -0.25, 0.25, 721, 1440)
        self.assertTrue(np.allclose(lons2, lons))

    def _fields(self, n, ps):
        f = {("sp", 0): np.full(n, ps * 100.0), ("2t", 0): np.full(n, 300.0), ("2d", 0): np.full(n, 290.0),
             ("10u", 0): np.full(n, 3.0), ("10v", 0): np.full(n, -4.0)}
        for k, lev in enumerate(es.LEVELS):
            f[("gh", lev)] = np.full(n, 110.0 + 1000.0 * k)
            f[("t", lev)] = np.full(n, 300.0 - 6.0 * k)
            f[("q", lev)] = np.full(n, 0.012)
            f[("u", lev)] = np.full(n, float(k)); f[("v", lev)] = np.full(n, 1.0)
        return f

    def test_levels_below_ground_are_removed(self):
        levels, surface = es.build_hour(self._fields(4, 900.0))
        self.assertTrue(np.isnan(levels["t"][0]).all())     # 1000 hPa abaixo do terreno
        self.assertTrue(np.isnan(levels["t"][1]).all())     # 925 hPa também
        self.assertFalse(np.isnan(levels["t"][2]).any())    # 850 hPa existe
        # zs entre gh(925)=1110 e gh(850)=2110, mais perto de 925 em log(p).
        self.assertTrue(1110 < surface["zs"][0] < 2110)
        # Td de q=12 g/kg a 850 hPa: e≈16,3 hPa -> ~14,3 °C (Bolton).
        self.assertAlmostEqual(levels["td"][2][0], 14.3, delta=0.1)

    def test_surface_below_1000_extrapolates(self):
        _, surface = es.build_hour(self._fields(2, 1013.0))
        self.assertLess(surface["zs"][0], 110.0)
        self.assertGreater(surface["zs"][0], -100.0)

    def test_writer_roundtrip_with_missing_levels(self):
        levels, surface = es.build_hour(self._fields(3, 900.0))
        with tempfile.TemporaryDirectory() as tmp:
            w = sp.SoundingWriter(Path(tmp) / "s.bin", np.zeros(3), np.zeros(3), len(es.LEVELS), 1, {})
            w.add_hour(0, "x", levels, surface); w.close()
            _, rec = sp.read_point(Path(tmp) / "s.bin", 1)
            base = len(sp.SFC_VARS)
            self.assertEqual(rec[0, base], sp.MISSING)          # p em 1000 hPa ausente
            self.assertEqual(rec[0, base + 2], 8500)            # p em 850 hPa


if __name__ == "__main__":
    unittest.main()


class EcmwfGribDecodeTest(unittest.TestCase):
    def test_decode_synthetic_grib2(self):
        try:
            import eccodes
        except Exception:
            self.skipTest("ecCodes indisponível")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.grib2"
            with path.open("wb") as out:
                for short, level, tol, value in (("t", 850, "isobaricInhPa", 280.0), ("sp", 0, "surface", 95000.0)):
                    gid = eccodes.codes_grib_new_from_samples("GRIB2")
                    eccodes.codes_set(gid, "gridType", "regular_ll")
                    eccodes.codes_set(gid, "Ni", 1440); eccodes.codes_set(gid, "Nj", 721)
                    eccodes.codes_set(gid, "latitudeOfFirstGridPointInDegrees", 90.0)
                    eccodes.codes_set(gid, "longitudeOfFirstGridPointInDegrees", -180.0)
                    eccodes.codes_set(gid, "latitudeOfLastGridPointInDegrees", -90.0)
                    eccodes.codes_set(gid, "longitudeOfLastGridPointInDegrees", 179.75)
                    eccodes.codes_set(gid, "iDirectionIncrementInDegrees", 0.25)
                    eccodes.codes_set(gid, "jDirectionIncrementInDegrees", 0.25)
                    eccodes.codes_set(gid, "jScansPositively", 0)
                    eccodes.codes_set(gid, "typeOfLevel", tol)
                    if level:
                        eccodes.codes_set(gid, "level", level)
                    eccodes.codes_set(gid, "shortName", short)
                    lat = np.repeat(np.linspace(90, -90, 721), 1440)
                    eccodes.codes_set_values(gid, value + lat * 0.1)
                    eccodes.codes_write(gid, out)
                    eccodes.codes_release(gid)
            cache = {}
            fields = es.decode(path, cache)
            self.assertIn(("t", 850), fields); self.assertIn(("sp", 0), fields)
            self.assertEqual(fields[("t", 850)].size, 151 * 141)
            j = int(np.argmin(np.abs(cache["lat"] + 25.0) + np.abs(cache["lon"] + 50.0)))
            self.assertAlmostEqual(cache["lat"][j], -25.0); self.assertAlmostEqual(cache["lon"][j], -50.0)
            self.assertAlmostEqual(fields[("t", 850)][j], 280.0 - 2.5, delta=0.05)
