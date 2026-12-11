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

    def test_ecmwf_brazil_box_at_quarter_degree(self):
        rows, cols, lats, lons = es.region_indices(90.0, -180.0, -0.25, 0.25, 721, 1440, es.ECMWF_BOX, es.ECMWF_STEP)
        self.assertEqual((rows.size, cols.size), (173, 177))
        self.assertEqual((lats[0], lats[-1], lons[0], lons[-1]), (7.0, -36.0, -76.0, -32.0))
        self.assertTrue(np.allclose(np.diff(lons), 0.25))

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


class EcmwfOmegaTest(unittest.TestCase):
    def _fields(self, with_w):
        n = 3
        f = {("sp", 0): np.full(n, 95000.0), ("2t", 0): np.full(n, 300.0), ("2d", 0): np.full(n, 290.0),
             ("10u", 0): np.zeros(n), ("10v", 0): np.zeros(n)}
        for k, lev in enumerate(es.LEVELS):
            f[("gh", lev)] = np.full(n, 100.0 + 300.0 * k); f[("t", lev)] = np.full(n, 290.0 - 3 * k)
            f[("q", lev)] = np.full(n, 0.005); f[("u", lev)] = np.zeros(n); f[("v", lev)] = np.zeros(n)
            if with_w:
                f[("w", lev)] = np.full(n, -0.5)
        return f

    def test_omega_present_and_optional(self):
        levels, _ = es.build_hour(self._fields(True))
        k = es.LEVELS.index(500)
        self.assertTrue(np.allclose(levels["omega"][k], -0.5))
        self.assertTrue(np.all(np.isnan(levels["omega"][0])))            # 1000 hPa abaixo do terreno (950 hPa)
        levels, _ = es.build_hour(self._fields(False))
        self.assertTrue(np.all(np.isnan(levels["omega"])))


class EcmwfRangeDownloadTest(unittest.TestCase):
    def _index(self):
        lines, off = [], 0
        for param in ("t", "u", "v", "gh", "q", "w", "vo"):
            for lev in es.LEVELS + [10]:
                lines.append({"levtype": "pl", "param": param, "levelist": str(lev), "_offset": off, "_length": 1000}); off += 1000
        for param in ("sp", "2t", "2d", "10u", "10v", "msl", "tp"):
            lines.append({"levtype": "sfc", "param": param, "_offset": off, "_length": 500}); off += 500
        return "\n".join(__import__("json").dumps(l) for l in lines) + "\n", off

    def test_selects_only_needed_fields(self):
        text, _ = self._index()
        chosen = es.wanted_entries(es.parse_index(text))
        self.assertEqual(len(chosen), (len(es.PL_PARAMS) + len(es.OPTIONAL_PL)) * len(es.LEVELS) + len(es.SFC_PARAMS))
        self.assertTrue(any(e["param"] == "w" for e in chosen))          # ω entra quando o índice traz
        self.assertFalse(any(e["param"] in ("vo", "msl", "tp") for e in chosen))
        self.assertFalse(any(e.get("levelist") == "10" for e in chosen))

    def test_ranges_are_merged_and_messages_extracted(self):
        text, total = self._index()
        blob = bytes(i % 251 for i in range(total))
        chosen = es.wanted_entries(es.parse_index(text))
        ranges = es.merge_ranges(chosen)
        self.assertLessEqual(len(ranges), 3)               # poucos pedidos em vez de ~70
        chunks = [(a, blob[a:b]) for a, b in ranges]
        out = es.extract_messages(chunks, chosen)
        expected = b"".join(blob[e["_offset"]:e["_offset"] + e["_length"]] for e in sorted(chosen, key=lambda e: e["_offset"]))
        self.assertEqual(out, expected)

    def test_far_apart_fields_stay_separate(self):
        entries = [{"_offset": 0, "_length": 10}, {"_offset": 10 * 1024 * 1024, "_length": 10}]
        self.assertEqual(len(es.merge_ranges(entries)), 2)

    def test_step_name_matches_open_data_layout(self):
        import datetime as dt
        self.assertEqual(es.step_name(dt.datetime(2026, 12, 3, 12), 24),
                         "20261203/12z/ifs/0p25/oper/20261203120000-24h-oper-fc")


class EcmwfMirrorFallbackTest(unittest.TestCase):
    def test_falls_back_to_next_mirror_and_decodes(self):
        try:
            import eccodes, requests  # noqa: F401
        except Exception:
            self.skipTest("ecCodes/requests indisponíveis")
        import datetime as dt, http.server, json, threading
        run = dt.datetime(2026, 12, 3, 0)
        name = es.step_name(run, 0)
        # GRIB2 sintético com todos os campos pedidos + um extra que não deve ser baixado.
        msgs, index, off = [], [], 0
        fields = [("pl", p, l) for p in es.PL_PARAMS for l in es.LEVELS] + [("sfc", p, 0) for p in es.SFC_PARAMS] + [("pl", "vo", 500)]
        for levtype, param, lev in fields:
            gid = eccodes.codes_grib_new_from_samples("GRIB2")
            for k, v in (("gridType", "regular_ll"), ("Ni", 1440), ("Nj", 721), ("latitudeOfFirstGridPointInDegrees", 90.0),
                         ("longitudeOfFirstGridPointInDegrees", -180.0), ("latitudeOfLastGridPointInDegrees", -90.0),
                         ("longitudeOfLastGridPointInDegrees", 179.75), ("iDirectionIncrementInDegrees", 0.25),
                         ("jDirectionIncrementInDegrees", 0.25), ("jScansPositively", 0)):
                eccodes.codes_set(gid, k, v)
            eccodes.codes_set(gid, "typeOfLevel", "isobaricInhPa" if levtype == "pl" else "surface")
            if lev:
                eccodes.codes_set(gid, "level", lev)
            eccodes.codes_set(gid, "shortName", param if param != "w" else "w")
            eccodes.codes_set_values(gid, np.full(721 * 1440, 1.0))
            raw = eccodes.codes_get_message(gid); eccodes.codes_release(gid)
            entry = {"levtype": levtype, "param": param, "_offset": off, "_length": len(raw)}
            if levtype == "pl":
                entry["levelist"] = str(lev)
            index.append(entry); msgs.append(raw); off += len(raw)
        files = {f"/{name}.index": "\n".join(json.dumps(e) for e in index).encode(), f"/{name}.grib2": b"".join(msgs)}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.server.fail:
                    self.send_response(503); self.end_headers(); return
                body = files.get(self.path)
                if body is None:
                    self.send_response(404); self.end_headers(); return
                rng = self.headers.get("Range")
                if rng:
                    a, b = map(int, rng.replace("bytes=", "").split("-")); body = body[a:b + 1]; self.send_response(206)
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        servers = []
        for fail in (True, False):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler); srv.fail = fail
            threading.Thread(target=srv.serve_forever, daemon=True).start(); servers.append(srv)
        old = dict(es.MIRRORS); old_sleep = es.time.sleep
        try:
            es.MIRRORS.clear()
            es.MIRRORS.update({"ruim": f"http://127.0.0.1:{servers[0].server_port}", "bom": f"http://127.0.0.1:{servers[1].server_port}"})
            es.time.sleep = lambda s: None
            data = es.Downloader(["ruim", "bom"]).fetch_step(run, 0)
        finally:
            es.MIRRORS.clear(); es.MIRRORS.update(old); es.time.sleep = old_sleep
            for srv in servers: srv.shutdown()
        self.assertEqual(len(data), sum(len(m) for m in msgs[:-1]))   # o campo extra não veio
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f.grib2"; path.write_bytes(data)
            decoded = es.decode(path, {})
        self.assertEqual(len(decoded), len(es.PL_PARAMS) * len(es.LEVELS) + len(es.SFC_PARAMS))
