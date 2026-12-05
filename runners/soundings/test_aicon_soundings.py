#!/usr/bin/env python3
"""Testes sem rede do coletor de sondagens AICON."""
from __future__ import annotations

import http.server
import sys
import threading
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aicon_soundings as ac  # noqa: E402


def isa_p(z):
    return 1013.25 * (1 - np.asarray(z, dtype=float) / 44330.8) ** (1 / 0.190263)


class RemapTest(unittest.TestCase):
    def test_target_grid_parse(self):
        g = ac.parse_target_grid("gridtype = lonlat\nxsize    = 1440\nysize = 721\nxfirst = -180\nxinc = 0.25\nyfirst = -90\nyinc = 0.25\n")
        self.assertEqual(g, {"xsize": 1440, "ysize": 721, "xfirst": -180.0, "xinc": 0.25, "yfirst": -90.0, "yinc": 0.25})

    def test_scrip_weights_applied_only_on_region(self):
        grid = {"xsize": 720, "ysize": 361, "xfirst": -180.0, "xinc": 0.5, "yfirst": -90.0, "yinc": 0.5}
        n = grid["xsize"] * grid["ysize"]
        jj, ii = np.divmod(np.arange(n), grid["xsize"])
        dlat = grid["yfirst"] + jj * grid["yinc"]
        dlon = grid["xfirst"] + ii * grid["xinc"]
        # "Malha nativa" = 2 células por ponto de destino, cada uma com peso 0,5 (média).
        src_vals = np.empty(2 * n)
        src_vals[0::2] = dlat * 10 + dlon
        src_vals[1::2] = dlat * 10 + dlon + 2.0
        src = np.concatenate([np.arange(0, 2 * n, 2), np.arange(1, 2 * n, 2)]) + 1
        dst = np.concatenate([np.arange(n), np.arange(n)]) + 1
        w = np.full((2 * n, 1), 0.5)
        lat, lon = ac.region_points()
        r = ac.Remapper(src, dst, w, grid, lat, lon)
        out = r.apply(src_vals)
        np.testing.assert_allclose(out, lat * 10 + lon + 1.0)
        self.assertEqual(out.size, 151 * 141)
        self.assertLess(r.src.size, src.size / 10)                  # só os vínculos da região

    def test_missing_weights_are_detected(self):
        grid = {"xsize": 720, "ysize": 361, "xfirst": -180.0, "xinc": 0.5, "yfirst": -90.0, "yinc": 0.5}
        lat, lon = ac.region_points()
        with self.assertRaises(RuntimeError):
            ac.Remapper(np.array([1]), np.array([1]), np.array([1.0]), grid, lat, lon)


class PhysicsTest(unittest.TestCase):
    def test_surface_height_from_pmsl_and_ps(self):
        z = np.array([0.0, 1000.0, 2500.0])
        got = ac.surface_height(np.full(3, 1013.25), isa_p(z), 15.0 - 0.0065 * z)
        np.testing.assert_allclose(got, z, atol=12)

    def test_levels_sorted_bottom_up_with_isa_heights(self):
        zl = np.linspace(9000, 200, 13)                              # nível 1 no topo, como no ICON
        n = 2
        lv = {"p": np.tile(isa_p(zl)[:, None] * 100, (1, n)), "t": np.tile((288.15 - 0.0065 * zl)[:, None], (1, n)),
              "q": np.full((13, n), 1e-6), "u": np.zeros((13, n)), "v": np.ones((13, n))}
        sf = {"ps": np.full(n, 1013.25 * 100), "pmsl": np.full(n, 1013.25 * 100), "t2": np.full(n, 288.15),
              "rh2": np.full(n, 70.0), "u10": np.zeros(n), "v10": np.zeros(n)}
        levels, surface, nlev = ac.build_hour(lv, sf)
        self.assertEqual(nlev, 13)
        self.assertTrue(np.all(np.diff(levels["p"][:, 0]) < 0))   # do chão para cima
        np.testing.assert_allclose(levels["z"][:, 0], zl[::-1], rtol=0.006)
        self.assertAlmostEqual(surface["zs"][0], 0.0, delta=1)
        self.assertLess(surface["td2"][0], surface["t2"][0])

    def test_analysis_without_pmsl_uses_reference_terrain(self):
        # AICON não publica PMSL em PT000H: o terreno vem de outro passo.
        zl = np.linspace(9000, 200, 13)
        n = 2
        lv = {"p": np.tile(isa_p(zl)[:, None] * 100, (1, n)), "t": np.tile((288.15 - 0.0065 * zl)[:, None], (1, n)),
              "q": np.full((13, n), 1e-6), "u": np.zeros((13, n)), "v": np.ones((13, n))}
        sf = {"ps": np.full(n, 1013.25 * 100), "t2": np.full(n, 288.15),
              "rh2": np.full(n, 70.0), "u10": np.zeros(n), "v10": np.zeros(n)}
        _, surface, _ = ac.build_hour(lv, sf, np.array([0.0, 5.0]))
        np.testing.assert_allclose(surface["zs"], [0.0, 5.0])
        with self.assertRaises(RuntimeError):
            ac.build_hour(lv, sf)


class DiscoveryTest(unittest.TestCase):
    def test_level_roots_follow_listings(self):
        tree = {
            "/T/": ["lvt1/"], "/T/lvt1/": ["150/"], "/T/lvt1/150/": ["lv1/"],
            "/T/lvt1/150/lv1/": ["1/", "10/", "2/"], "/T/lvt1/150/lv1/1/": ["r/"], "/T/lvt1/150/lv1/2/": ["r/"],
            "/T/lvt1/150/lv1/10/": ["r/"], "/PS/": ["r/"],
            "/PS/r/": ["2026-12-03T18%3A00/", "2026-12-04T00%3A00/"],
        }

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                entries = tree.get(self.path)
                if entries is None:
                    self.send_response(404); self.end_headers(); return
                body = ("<html><a href=\"../\">../</a>" + "".join(f'<a href="{e}">{e}</a>' for e in entries) + "</html>").encode()
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = ac.BASE
        try:
            ac.BASE = f"http://127.0.0.1:{srv.server_port}"
            d = ac.Dwd()
            t = d.level_roots("T")
            ps = d.level_roots("PS")
            runs = d.listing(ps[0][1] + "/r")
        finally:
            ac.BASE = old
            srv.shutdown()
        self.assertEqual([lab for lab, _ in t], ["lvt1/150/lv1/1", "lvt1/150/lv1/2", "lvt1/150/lv1/10"])
        self.assertEqual(len(ps), 1)
        self.assertEqual(runs, ["2026-12-03T18:00/", "2026-12-04T00:00/"])     # %3A decodificado
        self.assertTrue(ps[0][1].endswith("/PS"))
        self.assertEqual(ac.step_file(ps[0][1], "2026-12-04T00:00", 6).split("/PS/")[1], "r/2026-12-04T00%3A00/s/PT006H00M.grib2")


if __name__ == "__main__":
    unittest.main()
