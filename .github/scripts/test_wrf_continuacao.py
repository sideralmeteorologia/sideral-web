#!/usr/bin/env python3
"""Continuação WRF1 -> WRF2 com artefatos pequenos: nomes, horas, chuva e contrato ICON."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import wrf_continuacao as W

ROOT = HERE.parents[1]
# tsa3 fora: o WRF1 do TSA vai só até F024 e o WRF2 dele está desligado (01/01/2027).
PRODUCTS = ("cbr4", "cim4", "cim5", "cim8", "metbr4", "sudeste4", "sudeste5", "tarc3")
INIT = dt.datetime(2026, 12, 22, 6)
NY, NX = 5, 7


def rain(hour: int) -> np.ndarray:
    return np.full((NY, NX), hour * 1.5, np.float32) + np.arange(NX, dtype=np.float32)


class ContinuationTest(unittest.TestCase):
    def test_every_pair_can_be_continued(self) -> None:
        for base in PRODUCTS:
            cfg = W.profile(ROOT, f"{base}-wrf2")
            W.same_grid(cfg, W.profile(ROOT, base))
            p = W.plan(cfg)
            self.assertEqual(p["start"], p["hours"] - 24)
            self.assertEqual(len(p["base_segments"]) * 3, p["start"])

    def test_products_and_state(self) -> None:
        base, product = "metbr4", "metbr4-wrf2"
        cfg = W.profile(ROOT, product)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            segments = [7, *W.plan(cfg)["base_segments"]]
            for seg in segments:
                folder = tmp / "in" / f"wrf-{base}-products-{seg}-1" / f"{base}_products_{seg}"
                (folder / "cells3d").mkdir(parents=True)
                (folder / "soundings").mkdir()
                frames = []
                for hour in range(seg * 3 + 1, seg * 3 + 4):          # o WRF não grava a hora do restart
                    t = INIT + dt.timedelta(hours=hour)
                    name = f"{t:%Y%m%d_%H%M%S}.npz"
                    np.savez_compressed(folder / name, rainc_mm=np.zeros((NY, NX), np.float32), rainnc_mm=rain(hour), rain_total_mm=rain(hour),
                                        graupelnc_mm=np.zeros((NY, NX), np.float32), t2_c=np.full((NY, NX), hour, np.float32))
                    (folder / "cells3d" / f"{t:%Y%m%d_%H%M%S}.bin").write_bytes(b"x")
                    (folder / "soundings" / f"{t:%Y%m%dT%H%M%SZ}.npz").write_bytes(b"s")
                    frames.append({"time": f"{t:%Y-%m-%d_%H:%M:%S}", "product": name})
                (folder / "grid.json").write_text(json.dumps({"model": "METBR WRF 4 KM", "modelKey": "metbr_wrf_4km", "modelVariant": "wrf", "nx": NX}))
                (folder.parent / f"{base}-products-{seg}.json").write_text(json.dumps({"model": "METBR WRF 4 KM", "modelKey": "metbr_wrf_4km", "modelVariant": "wrf", "frames": frames,
                                                                                     "severeDiagnostics": {"frames": [{"time": f["time"]} for f in frames]}}))
            end = INIT + dt.timedelta(hours=42)
            restart = tmp / f"{base}-restart-42-wrfrst_d01_{end:%Y-%m-%d_%H:%M:%S}"
            with Dataset(restart, "w") as ds:
                for name, size in (("Time", None), ("south_north", NY), ("west_east", NX)):
                    ds.createDimension(name, size)
                for name, value in (("RAINC", 0 * rain(0)), ("RAINNC", rain(42)), ("GRAUPELNC", 0 * rain(0)), ("T2", rain(1))):
                    ds.createVariable(name, "f4", ("Time", "south_north", "west_east"))[0] = value
            others = {f"{base}-namelist.input": "&time_control\n/\n", f"{base}-boundary-4km-wrfbdy_d01": "bdy",
                      f"{base}-run.env": "RUN_DATE=20261222\nRUN_CYCLE=06\nSOURCE_MODEL=icon\nMODEL_VARIANT=wrf\nWRF2_TOMORROW=0\nICON_SOURCE_DATE=20261222\nICON_SOURCE_CYCLE=06\nICON_OFFSET_HOURS=0\n"}
            tar = tmp / f"{base}-checkpoint-f42.tar"
            with tarfile.open(tar, "w") as tf:
                tf.add(restart, arcname=restart.name)
                for name, text in others.items():
                    (tmp / name).write_text(text)
                    tf.add(tmp / name, arcname=name)
            subprocess.run([sys.executable, str(HERE / "wrf_continuacao.py"), "montar", "--product", product, "--artifacts", str(tmp / "in"),
                            "--checkpoint", str(tar), "--output-dir", str(tmp / "out")], check=True, capture_output=True, text=True)

            out = tmp / "out"
            first = json.loads((out / f"{product}-products-0.json").read_text())
            self.assertEqual((first["model"], first["modelKey"], first["modelVariant"]), ("METBR WRF2 4 KM", "metbr_wrf2_4km", "wrf2"))
            self.assertEqual([f["time"][-8:-6] for f in first["frames"]], ["06", "07", "08", "09"])
            self.assertEqual(first["frames"][0]["time"], "2026-12-23_06:00:00")
            self.assertEqual([d["time"] for d in first["severeDiagnostics"]["frames"]], [f["time"] for f in first["frames"]])
            self.assertTrue((out / f"{product}_products_0" / "soundings" / "20261223T060000Z.npz").is_file())
            self.assertTrue((out / f"{product}_products_0" / "cells3d" / "20261223_060000.bin").is_file())
            total = sum(len(json.loads(p.read_text())["frames"]) for p in out.glob(f"{product}-products-*.json"))
            self.assertEqual(total, W.plan(cfg)["start"] + 1)
            self.assertEqual(json.loads((out / f"{product}_products_0" / "grid.json").read_text())["modelKey"], "metbr_wrf2_4km")
            self.assertEqual(len(list(out.glob(f"{product}-products-*.json"))), 6)
            self.assertFalse(list(out.rglob("*.tmp.npz")))
            with np.load(out / f"{product}_products_0" / "20261223_060000.npz") as z:
                self.assertEqual(float(z["rain_total_mm"].max()), 0)
                self.assertEqual(float(z["t2_c"][0, 0]), 24)
            with np.load(out / f"{product}_products_5" / "20261224_000000.npz") as z:
                np.testing.assert_allclose(z["rain_total_mm"], 18 * 1.5)
            self.assertTrue((out / f"{product}_products_5" / "cells3d" / "20261224_000000.bin").is_file())

            got = tmp / "got"
            got.mkdir()
            with tarfile.open(out / f"{product}-checkpoint-f18.tar") as tf:
                tf.extractall(got, filter="data")
            env = W.read_env(got / f"{product}-run.env")
            self.assertEqual((env["RUN_DATE"], env["RUN_CYCLE"], env["ICON_SOURCE_DATE"], env["ICON_OFFSET_HOURS"], env["WRF2_TOMORROW"]), ("20261223", "06", "20261222", "24", "1"))
            with Dataset(got / f"{product}-restart-18-wrfrst_d01_2026-12-24_00:00:00") as ds:
                np.testing.assert_allclose(ds["RAINNC"][0], 18 * 1.5)      # segue do mesmo valor do último quadro copiado
                np.testing.assert_allclose(ds["T2"][0], rain(1))
            self.assertEqual({p.name for p in got.iterdir()}, {f"{product}-namelist.input", f"{product}-boundary-4km-wrfbdy_d01", f"{product}-run.env",
                                                               f"{product}-restart-18-wrfrst_d01_2026-12-24_00:00:00"})

    def test_icon_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "icon-cache.env"
            manifest.write_text("ICON_SOURCE_DATE=20261222\nICON_SOURCE_CYCLE=06\nICON_OFFSET_HOURS=0\nSHA256_F000=x\n")
            text = subprocess.run([sys.executable, str(HERE / "wrf_continuacao.py"), "icon-env", "--product", "sudeste4-wrf2", "--manifest", str(manifest)],
                                  check=True, capture_output=True, text=True).stdout
        env = dict(line.split("=", 1) for line in text.split())
        self.assertEqual((env["FORCE_RUN_DATE"], env["FORCE_RUN_CYCLE"], env["ICON_OFFSET_HOURS"], env["WRF_START_HOUR"], env["WRF_END_HOUR"]), ("20261223", "06", "24", "24", "48"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
