#!/usr/bin/env python3
"""Volume 3D: extração de um WRFOUT sintético com uma tempestade, leitura de volta e tamanho."""
from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cells3d

NZ, NY, NX, DX = 30, 50, 70, 4000.0
CY, CX = 22, 31


def _wrfout(path: Path) -> None:
    y, x = np.mgrid[0:NY, 0:NX].astype(np.float32)
    terrain = 200 + 5 * x
    zf = terrain + np.linspace(0, 1, NZ + 1)[:, None, None] ** 1.3 * (20000 - terrain)
    z = (zf[1:] + zf[:-1]) / 2
    r2 = ((x - CX) ** 2 + (y - CY) ** 2) / 9.0
    top = np.clip((13000 - z) / 3000, 0, 1)
    dbz = -30 + 95 * np.exp(-r2 / 2) * top
    w = np.zeros((NZ + 1, NY, NX), np.float32)
    w[1:-1] = 25 * np.exp(-r2) * np.sin(np.pi * np.clip(zf[1:-1] / 14000, 0, 1))
    spin = -12 * np.exp(-r2)                             # ciclônica no hemisfério sul: vorticidade negativa
    u, v = np.zeros((NZ, NY, NX + 1), np.float32), np.zeros((NZ, NY + 1, NX), np.float32)
    u[:, :, :NX] = -spin * (y - CY) / 3
    v[:, :NY] = spin * (x - CX) / 3
    with Dataset(path, "w") as ds:
        for name, size in (("Time", None), ("DateStrLen", 19), ("bottom_top", NZ), ("bottom_top_stag", NZ + 1), ("south_north", NY),
                           ("south_north_stag", NY + 1), ("west_east", NX), ("west_east_stag", NX + 1)):
            ds.createDimension(name, size)
        ds.DX = ds.DY = DX
        flat, mass = ("south_north", "west_east"), ("bottom_top", "south_north", "west_east")
        stag = ("bottom_top_stag", "south_north", "west_east")
        ds.createVariable("Times", "S1", ("Time", "DateStrLen"))[0] = np.array(list("2026-12-22_18:00:00"), "S1")
        for name, dims, a in (("XLAT", flat, -28 + y * .036), ("XLONG", flat, -55 + x * .041), ("HGT", flat, terrain),
                              ("PH", stag, zf * 0), ("PHB", stag, zf * 9.81), ("W", stag, w), ("REFL_10CM", mass, dbz),
                              ("U", ("bottom_top", "south_north", "west_east_stag"), u), ("V", ("bottom_top", "south_north_stag", "west_east"), v),
                              ("QCLOUD", mass, 1e-3 * np.exp(-r2) * top), ("QGRAUP", mass, 4e-3 * np.exp(-r2) * top)):
            ds.createVariable(name, "f4", ("Time",) + dims)[0] = a


class Cells3dTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "wrfout"
            _wrfout(src)
            out = cells3d.write_hour(src, tmp, "20261222_180000")
            self.assertEqual(out, Path(tmp) / "cells3d" / "20261222_180000.bin")
            data = out.read_bytes()
        head, vol, terrain = cells3d.read_file(data)
        self.assertEqual((head["time"], head["nx"], head["ny"], head["dx"]), ("2026-12-22T18:00:00Z", NX, NY, DX))
        k, j, i = np.unravel_index(np.argmax(vol["dbz"]), vol["dbz"].shape)
        self.assertLessEqual(max(abs(j - CY), abs(i - CX)), 1)
        self.assertAlmostEqual(float(vol["dbz"].max()), 65, delta=2)
        self.assertAlmostEqual(float(vol["w"].max()), 25, delta=1.5)
        self.assertAlmostEqual(k * head["dz"] / 1000, 0, delta=10)
        self.assertLess(float(vol["vor"][10, CY, CX]), -1.5)
        self.assertAlmostEqual(int(terrain[CY, CX]), 200 + 5 * CX, delta=1)
        # sem eco longe da tempestade: bloco vazio e arquivo pequeno
        self.assertEqual(float(vol["dbz"][:, :, -4:].max()), 0)
        self.assertLess(len(data), 200_000)
        cell = head["cells"][0]
        self.assertAlmostEqual(cell["lat"], -28 + CY * .036, delta=.05)
        self.assertAlmostEqual(cell["lon"], -55 + CX * .041, delta=.05)
        self.assertLess(cell["rot"], 0)
        geo = head["geo"]
        self.assertEqual((geo["w"], geo["h"], len(geo["lat"])), (6, 5, 30))
        self.assertEqual((geo["lat"][-1], geo["lon"][-1]), (round(1000 * (-28 + (NY - 1) * .036)), round(1000 * (-55 + (NX - 1) * .041))))
        over = head["ov"]
        self.assertEqual(len(base64.b64decode(over["b"])), over["w"] * over["h"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
