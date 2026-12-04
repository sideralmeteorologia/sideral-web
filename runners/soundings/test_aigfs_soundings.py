#!/usr/bin/env python3
"""Testes sem rede do coletor de sondagens AIGFS."""
from __future__ import annotations

import http.server
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aigfs_soundings as ag  # noqa: E402
import ecmwf_soundings as es  # noqa: E402


def isa_height(p_hpa):
    """Altura (m) da atmosfera padrão na troposfera, para testar a interpolação."""
    return 44330.8 * (1 - (np.asarray(p_hpa, dtype=float) / 1013.25) ** 0.190263)


PRES_IDX = "\n".join(
    f"{i + 1}:{i * 1000}:d=2026120400:{var}:{lev} mb:anl:"
    for i, (var, lev) in enumerate([(v, l) for v in ("HGT", "SPFH", "TMP", "UGRD", "VGRD", "VVEL") for l in es.LEVELS])
) + "\n"
SFC_IDX = ("1:0:d=2026120400:UGRD:10 m above ground:6 hour fcst:\n2:500:d=2026120400:VGRD:10 m above ground:6 hour fcst:\n"
           "3:1000:d=2026120400:TMP:2 m above ground:6 hour fcst:\n4:1500:d=2026120400:PRMSL:mean sea level:6 hour fcst:\n"
           "5:2000:d=2026120400:APCP:surface:0-6 hour acc fcst:\n6:2500:d=2026120400:APCP:surface:0-6 hour acc fcst:\n")


class AigfsIndexTest(unittest.TestCase):
    def test_pres_selection_skips_vvel(self):
        rows = ag.parse_wgrib2_idx(PRES_IDX)
        chosen = ag.select_pres(rows)
        self.assertEqual(len(chosen), 5 * len(es.LEVELS))
        self.assertNotIn("VVEL", {r["var"] for r, _ in chosen})
        self.assertEqual(chosen[0][1], ("gh", es.LEVELS[0]))
        self.assertIsNone(rows[-1]["_length"])               # último registro: até o fim do arquivo
        self.assertEqual(rows[0]["_length"], 1000)

    def test_sfc_selection(self):
        keys = [k for _, k in ag.select_sfc(ag.parse_wgrib2_idx(SFC_IDX))]
        self.assertEqual(keys, [("10u", 0), ("10v", 0), ("2t", 0), ("prmsl", 0)])


class AigfsPhysicsTest(unittest.TestCase):
    def _fields(self, n, q=0.01):
        f = {("prmsl", 0): np.full(n, 101325.0), ("2t", 0): np.full(n, 300.0), ("10u", 0): np.full(n, 2.0), ("10v", 0): np.full(n, -3.0)}
        for lev in es.LEVELS:
            f[("gh", lev)] = np.full(n, float(isa_height(lev)))
            f[("t", lev)] = np.full(n, 288.15 - 0.0065 * isa_height(lev))
            f[("q", lev)] = np.full(n, q)
            f[("u", lev)] = np.full(n, 5.0); f[("v", lev)] = np.full(n, 1.0)
        return f

    def test_surface_pressure_matches_standard_atmosphere(self):
        zs = np.array([0.0, 500.0, 1500.0, 3800.0, -20.0])
        levels, surface = ag.build_hour(self._fields(zs.size), zs)
        expected = 1013.25 * (1 - zs / 44330.8) ** (1 / 0.190263)
        np.testing.assert_allclose(surface["ps"], expected, rtol=0.004)
        # 1000 hPa abaixo do terreno em 500 m; 850 hPa (~1457 m) abaixo do terreno a 1500 m.
        self.assertTrue(np.isnan(levels["t"][es.LEVELS.index(1000), 1]))
        self.assertTrue(np.isnan(levels["t"][es.LEVELS.index(850), 2]))
        self.assertFalse(np.isnan(levels["t"][es.LEVELS.index(850), 1]))

    def test_dewpoint_estimated_from_lowest_humidity(self):
        zs = np.array([0.0])
        _, surface = ag.build_hour(self._fields(1, q=0.012), zs)
        self.assertAlmostEqual(surface["td2"][0], float(es.dewpoint_c(0.012, surface["ps"][0])), places=6)
        # Td nunca acima da temperatura.
        _, dry = ag.build_hour({**self._fields(1, q=0.05), ("2t", 0): np.array([280.0])}, zs)
        self.assertLessEqual(dry["td2"][0], 280.0 - 273.15)


class AigfsRangeFetchTest(unittest.TestCase):
    def test_fetch_records_with_open_ended_last_record(self):
        blob = bytes(i % 253 for i in range(3000))
        idx = "1:0:d=x:UGRD:10 m above ground:f:\n2:1000:d=x:TMP:2 m above ground:f:\n3:2000:d=x:PRMSL:mean sea level:f:\n"

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                body = idx.encode() if self.path.endswith(".idx") else blob
                rng = self.headers.get("Range")
                if rng and not self.path.endswith(".idx"):
                    a, b = rng.replace("bytes=", "").split("-")
                    body = body[int(a):(int(b) + 1 if b else None)]
                    self.send_response(206)
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = ag.time.sleep
        try:
            ag.time.sleep = lambda s: None
            h = ag.Http()
            url = f"http://127.0.0.1:{srv.server_port}/f.grib2"
            rows = ag.parse_wgrib2_idx(h.get(url + ".idx").decode())
            chosen = [(r, (r["var"], 0)) for r in rows if r["var"] in ("UGRD", "PRMSL")]
            data, keys = h.fetch_records(url, chosen)
        finally:
            ag.time.sleep = old
            srv.shutdown()
        self.assertEqual(keys, [("UGRD", 0), ("PRMSL", 0)])
        self.assertEqual(data, blob[0:1000] + blob[2000:])


if __name__ == "__main__":
    unittest.main()
