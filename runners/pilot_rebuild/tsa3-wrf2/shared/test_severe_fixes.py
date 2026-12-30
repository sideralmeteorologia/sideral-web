#!/usr/bin/env python3
"""Rajada UPP, campos derivados, sinal da helicidade e borda nula do TSA."""
from __future__ import annotations
import os, sys, unittest
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract_wrf_severe_core as core


class UppGust(unittest.TestCase):
    def test_mixes_pbl_top_wind(self):
        z = np.array([10., 500., 1000., 2000.])[:, None, None] * np.ones((1, 2, 2))
        u = np.array([5., 10., 20., 30.])[:, None, None] * np.ones((1, 2, 2)); v = np.zeros_like(u)
        g = core.upp_gust(z, u, v, np.full((2, 2), 5.), np.zeros((2, 2)), np.full((2, 2), 1000.))
        # topo da CLP a 1000 m: 20 m/s; 5 + (20 - 5) * (1 - 0.5) = 12.5
        np.testing.assert_allclose(g, 12.5)

    def test_never_below_10m_wind(self):
        z = np.array([10., 500., 1000.])[:, None, None] * np.ones((1, 1, 1))
        u = np.array([8., 2., 1.])[:, None, None] * np.ones((1, 1, 1))
        g = core.upp_gust(z, u, np.zeros_like(u), np.full((1, 1), 8.), np.zeros((1, 1)), np.full((1, 1), 800.))
        np.testing.assert_allclose(g, 8.)


class Fixture(unittest.TestCase):
    """compute() num wrfout sintético mínimo: confere borda, sinal e campos derivados."""

    def dataset(self):
        import xarray as xr
        nz, ny, nx = 6, 30, 32
        eta = np.linspace(1, 0, nz + 1)
        p = np.linspace(97000, 20000, nz)[:, None, None] * np.ones((1, ny, nx))
        ph = (np.linspace(0, 12000, nz + 1)[:, None, None] * np.ones((1, ny, nx))) * 9.80665
        t = 300 + np.linspace(0, 40, nz)[:, None, None] * np.ones((1, ny, nx))
        lat = np.linspace(-34, -22, ny)[:, None] * np.ones((1, nx)); lon = np.ones((ny, 1)) * np.linspace(-58, -47, nx)
        def v(a, dims): return (("Time",) + dims, a[None].astype("f4"))
        uh = np.full((ny, nx), -150.)
        d = {"XLAT": v(lat, ("south_north", "west_east")), "XLONG": v(lon, ("south_north", "west_east")),
             "T2": v(np.full((ny, nx), 303.), ("south_north", "west_east")), "Q2": v(np.full((ny, nx), .016), ("south_north", "west_east")),
             "PSFC": v(np.full((ny, nx), 98000.), ("south_north", "west_east")), "HGT": v(np.zeros((ny, nx)), ("south_north", "west_east")),
             "U10": v(np.full((ny, nx), 4.), ("south_north", "west_east")), "V10": v(np.zeros((ny, nx)), ("south_north", "west_east")),
             "PBLH": v(np.full((ny, nx), 1500.), ("south_north", "west_east")), "UP_HELI_MAX": v(uh, ("south_north", "west_east")),
             "P": v(p, ("bottom_top", "south_north", "west_east")), "PB": v(np.zeros_like(p), ("bottom_top", "south_north", "west_east")),
             "T": v(t - 300, ("bottom_top", "south_north", "west_east")), "QVAPOR": v(np.full_like(p, .01) * np.linspace(1, .01, nz)[:, None, None], ("bottom_top", "south_north", "west_east")),
             "QGRAUP": v(np.full_like(p, 1e-3), ("bottom_top", "south_north", "west_east")),
             "PH": v(ph, ("bottom_top_stag", "south_north", "west_east")), "PHB": v(np.zeros_like(ph), ("bottom_top_stag", "south_north", "west_east")),
             "W": v(np.full((nz + 1, ny, nx), 2.), ("bottom_top_stag", "south_north", "west_east")),
             "U": v(np.linspace(4, 25, nz)[:, None, None] * np.ones((1, ny, nx + 1)), ("bottom_top", "south_north", "west_east_stag")),
             "V": v(np.zeros((nz, ny + 1, nx)), ("bottom_top", "south_north_stag", "west_east")),
             "ZNW": (("Time", "bottom_top_stag"), eta[None].astype("f4"))}
        return xr.Dataset(d, attrs={"DX": 3000., "DY": 3000.})

    def test_fixes(self):
        os.environ.update(WRF_SEVERE_EDGE_POINTS="5", WRF_UH_SIGNED="1")
        ds = self.dataset()
        out, variables, *_ = core.compute(ds, np.arange(30), np.arange(32))
        for f in ("windGust10m", "graupelColumnIntegral", "columnMeanVerticalVelocity", "updraftHelicityMax"):
            self.assertEqual(variables[f]["status"], "available", f)
        self.assertTrue(np.all(np.isnan(out["updraftHelicityMax"][:5])) and np.all(np.isnan(out["mslp"][:, -5:])))
        np.testing.assert_allclose(out["updraftHelicityMax"][5:-5, 5:-5], 150.)       # ciclônico no HS vira positivo
        np.testing.assert_allclose(out["columnMeanVerticalVelocity"][5:-5, 5:-5], 2.)
        self.assertTrue(np.all(out["graupelColumnIntegral"][5:-5, 5:-5] > 0))
        self.assertTrue(np.all(out["windGust10m"][5:-5, 5:-5] >= 4.))


if __name__ == "__main__":
    unittest.main()
