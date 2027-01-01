"""Testes sem rede do conversor do ECMWF IFS (ecmwf/ecmwf_levels.py)."""
import datetime as dt
import gzip
import importlib.util
import io
import struct
import unittest
from pathlib import Path

import numpy as np

spec = importlib.util.spec_from_file_location("ecmwf_levels", Path(__file__).resolve().parents[1] / "ecmwf" / "ecmwf_levels.py")
el = importlib.util.module_from_spec(spec)
spec.loader.exec_module(el)


def fake_index():
    out, off = [], 0
    for lev in el.LEVELS_HPA + [10]:
        for p in list(el.PL) + ["w", "z"]:
            out.append({"param": p, "levtype": "pl", "levelist": str(lev), "_offset": off, "_length": 100}); off += 100
    for p in list(el.SFC) + ["tp", "lsm"]:
        out.append({"param": p, "levtype": "sfc", "_offset": off, "_length": 100}); off += 100
    return out


def fields(ny=3, nx=4):
    got = {}
    for i, lev in enumerate(el.LEVELS_HPA):
        got["gh", lev] = np.full((ny, nx), 100.0 + 1500 * i)
        got["t", lev] = np.full((ny, nx), 290.0 - 5 * i)
        got["u", lev] = np.ones((ny, nx)); got["v", lev] = np.ones((ny, nx))
        got["q", lev] = np.full((ny, nx), 0.01 / (i + 1))
    for p, v in {"2t": 300.0, "2d": 290.0, "10u": 1.0, "10v": 2.0, "sp": 100000.0, "msl": 101300.0, "z": 9806.65}.items():
        got[p, 0] = np.full((ny, nx), v)
    return got


class EcmwfLevels(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(el.step_name(dt.datetime(2027, 1, 1, 12), 6), "20270101/12z/ifs/0p25/oper/20270101120000-6h-oper-fc")
        self.assertIn("/scda/", el.step_name(dt.datetime(2027, 1, 1, 18), 6))

    def test_wanted_picks_only_needed_fields(self):
        w = el.wanted(fake_index())
        self.assertEqual(len(w), len(el.PL) * len(el.LEVELS_HPA) + len(el.SFC))
        self.assertNotIn("10", {e.get("levelist") for e in w})
        self.assertEqual(len(el.wanted(fake_index(), pl=False, sfc=("lsm",))), 1)
        with self.assertRaises(RuntimeError):
            el.wanted(fake_index()[:-5])

    def test_ranges_merge(self):
        self.assertEqual(el.ranges([{"_offset": 0, "_length": 10}, {"_offset": 20, "_length": 5}]), [(0, 25)])
        far = el.MERGE_GAP + 100
        self.assertEqual(len(el.ranges([{"_offset": 0, "_length": 10}, {"_offset": far, "_length": 5}])), 2)

    def test_records_and_wps_format(self):
        recs = list(el.records(fields()))
        names = [(n, l) for n, l, _ in recs]
        self.assertIn(("SOILHGT", el.SFC_LEVEL), names)
        self.assertIn(("GHT", 5000.0), names)
        self.assertEqual(len(recs), 7 + len(el.PL) * len(el.LEVELS_HPA))
        soil = dict(((n, l), v) for n, l, v in recs)["SOILHGT", el.SFC_LEVEL]
        self.assertTrue(np.allclose(soil, 1000.0))
        q2 = dict(((n, l), v) for n, l, v in recs)["SPECHUMD", el.SFC_LEVEL]
        self.assertTrue(0.010 < q2.mean() < 0.013)
        blob = el.wps_field("TT", 85000.0, np.arange(12.0).reshape(3, 4), dt.datetime(2027, 1, 1, 18), 6, -62.0, -37.0, 0.25)
        f = io.BytesIO(blob)
        def rec():
            n = struct.unpack(">i", f.read(4))[0]; d = f.read(n); f.read(4); return d
        self.assertEqual(struct.unpack(">i", rec())[0], 5)
        head = rec()
        self.assertEqual(struct.unpack(">fiii", head[-16:]), (85000.0, 4, 3, 0))
        self.assertEqual(struct.unpack(">fffff", rec()[8:])[:4], (-37.0, -62.0, 0.25, 0.25))
        rec()
        self.assertTrue(np.array_equal(np.frombuffer(rec(), ">f4").reshape(3, 4), np.arange(12.0).reshape(3, 4)))

    def test_records_reject_inverted_heights(self):
        got = fields()
        got["gh", 500] = np.full((3, 4), 0.0)
        with self.assertRaises(RuntimeError):
            list(el.records(got))


if __name__ == "__main__":
    unittest.main()
