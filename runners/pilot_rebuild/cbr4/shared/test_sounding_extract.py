#!/usr/bin/env python3
"""Fixture WRFOUT pequena: extrai sondagens por horário e junta em soundings.bin."""
from __future__ import annotations
import tempfile, unittest
from pathlib import Path
import numpy as np
from netCDF4 import Dataset
from extract_wrf_severe_core import G
import sounding_extract as se
import sounding_pack as sp


def make_wrfout(path: Path, stamp: str, warm: float, w: float | None = None) -> None:
    ny, nx, nz = 7, 8, 5
    with Dataset(path, "w", format="NETCDF4") as ds:
        for name, size in (("Time", 1), ("DateStrLen", 19), ("bottom_top", nz), ("bottom_top_stag", nz + 1),
                           ("south_north", ny), ("south_north_stag", ny + 1), ("west_east", nx), ("west_east_stag", nx + 1)):
            ds.createDimension(name, size)
        ds.createVariable("Times", "S1", ("Time", "DateStrLen"))[0, :] = np.asarray(list(stamp), dtype="S1")
        def f(name, dims, values):
            ds.createVariable(name, "f4", dims)[:] = values
        yy, xx = np.mgrid[0:ny, 0:nx]
        f("XLAT", ("Time", "south_north", "west_east"), (-25 - 0.04 * yy)[None])
        f("XLONG", ("Time", "south_north", "west_east"), (-50 + 0.04 * xx)[None])
        f("HGT", ("Time", "south_north", "west_east"), np.full((1, ny, nx), 200.0))
        pb = np.stack([np.full((ny, nx), p) for p in (95000., 85000., 70000., 50000., 9000.)])[None]
        f("P", ("Time", "bottom_top", "south_north", "west_east"), np.zeros_like(pb))
        f("PB", ("Time", "bottom_top", "south_north", "west_east"), pb)
        f("T", ("Time", "bottom_top", "south_north", "west_east"), np.full_like(pb, warm))
        f("QVAPOR", ("Time", "bottom_top", "south_north", "west_east"), np.full_like(pb, 0.008))
        phb = np.stack([np.full((ny, nx), k * 1500.0 * G) for k in range(nz + 1)])[None]
        f("PH", ("Time", "bottom_top_stag", "south_north", "west_east"), np.zeros_like(phb))
        f("PHB", ("Time", "bottom_top_stag", "south_north", "west_east"), phb)
        f("U", ("Time", "bottom_top", "south_north", "west_east_stag"), np.full((1, nz, ny, nx + 1), 10.0))
        f("V", ("Time", "bottom_top", "south_north_stag", "west_east"), np.full((1, nz, ny + 1, nx), 0.0))
        if w is not None:
            f("W", ("Time", "bottom_top_stag", "south_north", "west_east"), np.full((1, nz + 1, ny, nx), w))
        f("COSALPHA", ("Time", "south_north", "west_east"), np.zeros((1, ny, nx)))
        f("SINALPHA", ("Time", "south_north", "west_east"), np.ones((1, ny, nx)))
        for name, val in (("U10", 4.0), ("V10", 0.0), ("T2", 293.15), ("Q2", 0.01), ("PSFC", 96000.0)):
            f(name, ("Time", "south_north", "west_east"), np.full((1, ny, nx), val))


class SoundingExtractTest(unittest.TestCase):
    def test_hours_merge_into_point_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for i, (stamp, warm) in enumerate((("2026-12-03_01:00:00", 2.0), ("2026-12-03_00:00:00", 0.0))):
                make_wrfout(tmp / f"wrfout_{i}", stamp, warm, w=1.0 if i == 1 else None)
                se.write_hour(tmp / f"wrfout_{i}", tmp / "products", stride=3)
            files = sorted((tmp / "products" / "soundings").glob("*.npz"))
            self.assertEqual(len(files), 2)
            info = se.build_file(files, tmp / "soundings.bin", {"product": "teste"})
            self.assertEqual(info["npoints"], 3 * 3)
            self.assertEqual(info["hours"], [0, 1])
            self.assertEqual(info["nlev"], 5)  # 90 hPa é o primeiro abaixo de 95
            header, rec = sp.read_point(tmp / "soundings.bin", 4)
            self.assertEqual(header["validTimes"][0], "2026-12-03T00:00:00Z")
            base = len(sp.SFC_VARS); nlev = header["nlev"]
            p = rec[0, base:base + nlev] / 10
            self.assertAlmostEqual(p[0], 950.0, places=1)
            t0 = rec[0, base + 2 * nlev] / 10; t1 = rec[1, base + 2 * nlev] / 10
            self.assertAlmostEqual(t1 - t0, 2.0 * (950 / 1000) ** 0.2859, delta=0.15)
            # COSALPHA=0, SINALPHA=1: vento de grade u=10 vira v=+10 relativo à Terra.
            u = rec[0, base + 4 * nlev] / 10; v = rec[0, base + 5 * nlev] / 10
            self.assertAlmostEqual(u, 0.0, places=1); self.assertAlmostEqual(v, 10.0, places=1)
            self.assertAlmostEqual(rec[0, sp.SFC_VARS.index("ps")] / 10, 960.0, places=1)
            self.assertAlmostEqual(rec[0, sp.SFC_VARS.index("zs")], 200)
            # ω = −ρ g w: w = 1 m/s em 950 hPa (T ≈ 296 K) dá ≈ −11 Pa/s; o horário sem W fica ausente.
            om = base + sp.LEVEL_VARS.index("omega") * nlev
            rho = 95000 / (287.04 * (300 * 0.95 ** 0.2857) * (1 + 0.61 * 0.008))
            self.assertAlmostEqual(rec[0, om] / 100, -rho * G, delta=0.05)
            self.assertEqual(rec[1, om], sp.MISSING)


if __name__ == "__main__":
    unittest.main()
