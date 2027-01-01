#!/usr/bin/env python3
"""Publicação hora a hora: monta a parcial com o segmento atual pela metade."""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_publish  # noqa: E402

BASE = dt.datetime(2026, 12, 30, 18)


def profile(runner: Path) -> dict[str, str]:
    values = {}
    for line in (runner / "profile.env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k] = v.strip().strip("'\"")
    return values


class LivePublishTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = HERE.parent
        self.product = self.runner.name
        self.variant = "wrf2" if self.product.endswith("-wrf2") else "wrf"
        self.cfg = profile(self.runner)
        self.seg = int(self.cfg.get("WRF_SEGMENT_HOURS") or 3)
        self.tmp = Path(tempfile.mkdtemp(prefix="live-test-"))
        ws_runner = self.tmp / "ws" / "runners" / "pilot_rebuild" / self.product
        (ws_runner / "catalogs").mkdir(parents=True)
        shutil.copy2(self.runner / "profile.env", ws_runner / "profile.env")
        shutil.copy2(self.runner / "catalogs" / f"{self.variant}.json", ws_runner / "catalogs" / f"{self.variant}.json")
        self.env = mock.patch.dict(os.environ, {
            "WRF_PRODUCT_ID": self.product, "GITHUB_WORKSPACE": str(self.tmp / "ws"), "MODEL_VARIANT": self.variant})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def meta(self, hours: list[int], folder: Path, soundings: bool) -> dict:
        e_we, e_sn = int(self.cfg["WRF_E_WE"]), int(self.cfg["WRF_E_SN"])
        frames, severe = [], []
        for h in hours:
            t = BASE + dt.timedelta(hours=h)
            name = f"{t:%Y%m%d_%H%M%S}.npz"
            np.savez_compressed(folder / name, fixture=np.asarray([h]))
            (folder / "cells3d").mkdir(exist_ok=True)
            (folder / "cells3d" / name.replace(".npz", ".bin")).write_bytes(b"C3D1" + bytes([h]))
            if soundings:
                snd = folder / "soundings"
                snd.mkdir(exist_ok=True)
                n = 6
                np.savez_compressed(
                    snd / f"{t:%Y%m%dT%H%M%SZ}.npz", lat=np.linspace(-26, -25, n).astype(np.float32),
                    lon=np.linspace(-50, -49, n).astype(np.float32), valid_time=np.asarray(f"{t:%Y-%m-%dT%H:%M:%SZ}"),
                    stride=np.asarray(3), shape=np.asarray([2, 3]),
                    lv_p=np.tile(np.asarray([9500, 8500, 5000, 900], np.int16)[:, None], (1, n)))
            stamp = f"{t:%Y-%m-%d_%H:%M:%S}"
            frames.append({"time": stamp, "product": name, "shape": [e_sn - 1, e_we - 1]})
            severe.append({"time": stamp, "available": ["stp"], "unavailable": []})
        return {"model": self.cfg["WRF_PRODUCT_MODEL"], "modelKey": self.cfg["WRF_PRODUCT_KEY"],
                "modelVariant": self.variant, "sourceModel": "ICON", "nativeReflectivity": "REFL_10CM",
                "resolutionKm": int(self.cfg["WRF_TARGET_RESOLUTION_KM"]),
                "domain": {"e_we": e_we, "e_sn": e_sn, "dx_m": int(self.cfg["WRF_DX_METERS"]),
                           "dy_m": int(self.cfg["WRF_DY_METERS"])},
                "frames": frames, "products": {"stp": "x"},
                "severeDiagnostics": {"fields": {"stp": {"availableFrames": len(hours)}},
                                      "methods": {"stp": "m"}, "frames": severe}}

    def previous_segment(self) -> Path:
        prev = self.tmp / "previous" / "seg0"
        folder = prev / f"{self.product}_products_0"
        folder.mkdir(parents=True)
        (folder / "grid.json").write_text("{}")
        np.savez_compressed(folder / "vertical-f000.npz", x=np.zeros(1))
        (prev / f"{self.product}-products-0.json").write_text(json.dumps(self.meta(list(range(self.seg + 1)), folder, True)))
        return prev.parent

    def watcher(self, hours: list[int], prev: Path | None) -> live_publish.Watcher:
        args = argparse.Namespace(watch_dir=str(self.tmp / "run"), init=f"{BASE:%Y%m%d%H}", start_hour=self.seg, end_hour=2 * self.seg,
                                  segment_index=1, work=str(self.tmp / "work"), prev_artifacts=str(prev or ""),
                                  include_start=False, dry_run=True)
        w = live_publish.Watcher(args)
        for h in hours:
            t = BASE + dt.timedelta(hours=h)
            hour_dir = w.hours_dir / f"{t:%Y%m%d%H}"
            hour_dir.mkdir(parents=True)
            (hour_dir / "metadata.json").write_text(json.dumps(self.meta([h], hour_dir, False)))
            w.done[t] = Path("x")
        return w

    def merged_meta(self, w: live_publish.Watcher) -> dict | None:
        with redirect_stdout(io.StringIO()):
            w.publish()
        path = w.work / "merged" / "metadata.json"
        return json.loads(path.read_text()) if path.is_file() else None

    def test_window_skips_first_and_last_hour_of_restart(self) -> None:
        w = self.watcher([], None)
        s = self.seg
        self.assertFalse(w.wanted(BASE + dt.timedelta(hours=s)))
        for h in range(s + 1, 2 * s):
            self.assertTrue(w.wanted(BASE + dt.timedelta(hours=h)))
        self.assertFalse(w.wanted(BASE + dt.timedelta(hours=2 * s)))

    def test_partial_with_half_segment(self) -> None:
        s = self.seg
        meta = self.merged_meta(self.watcher([s + 1, s + 2], self.previous_segment()))
        self.assertIsNotNone(meta)
        self.assertEqual(meta["frameCount"], s + 3)
        self.assertTrue(meta["partial"])
        self.assertEqual(meta["availableForecastHours"], s + 2)
        # Sondagens só dos segmentos fechados: o arquivo sai igual ao já publicado.
        self.assertEqual(len(meta["soundings"]["hours"]), s + 1)
        self.assertEqual(len(meta["cells3d"]["frames"]), s + 3)

    def test_gap_is_refused(self) -> None:
        w = self.watcher([self.seg + 2], self.previous_segment())
        out = io.StringIO()
        with redirect_stdout(out):
            w.publish()
        self.assertFalse((w.work / "merged" / "metadata.json").is_file())
        self.assertIn("buracos", out.getvalue())

    def test_combine_metadata_counts(self) -> None:
        w = self.watcher([4, 5], None)
        metas = [json.loads((w.hours_dir / f"{BASE + dt.timedelta(hours=h):%Y%m%d%H}" / "metadata.json").read_text())
                 for h in (5, 4)]
        combined = live_publish.combine_metadata(metas)
        self.assertEqual([f["time"][-8:-6] for f in combined["frames"]], ["22", "23"])
        self.assertEqual(combined["severeDiagnostics"]["fields"]["stp"]["availableFrames"], 2)
        self.assertEqual(len(combined["severeDiagnostics"]["frames"]), 2)


if __name__ == "__main__":
    unittest.main()
