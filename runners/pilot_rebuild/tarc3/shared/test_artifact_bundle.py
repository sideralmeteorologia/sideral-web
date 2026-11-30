#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).with_name("artifact_bundle.py")
SPEC = importlib.util.spec_from_file_location("pilot_artifact_bundle", SOURCE)
assert SPEC and SPEC.loader
BUNDLE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUNDLE)

class ArtifactBundleTests(unittest.TestCase):
    def test_checkpoint_round_trip_keeps_exact_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            product = "fixture"
            runner = root / "runners" / "pilot_rebuild" / product
            runner.mkdir(parents=True)
            (runner / "profile.env").write_text("WRF_TARGET_RESOLUTION_KM='4'\n", encoding="utf-8")

            previous = {
                f"{product}-restart-3-wrfrst_d01_2026-11-30_03:00:00": b"native restart bytes",
                f"{product}-namelist.input": b"&time_control\n/\n",
                f"{product}-boundary-4km-wrfbdy_d01": b"boundary bytes",
                f"{product}-run.env": b"RUN_DATE=20261130\nRUN_CYCLE=00\n",
            }
            for name, payload in previous.items():
                (root / name).write_bytes(payload)

            old_workspace = os.environ.get("GITHUB_WORKSPACE")
            old_product = os.environ.get("WRF_PRODUCT_ID")
            os.environ["GITHUB_WORKSPACE"] = str(root)
            os.environ["WRF_PRODUCT_ID"] = product
            try:
                BUNDLE.checkpoint(type("Args", (), {"end_hour": 3})())
                archive = root / f"{product}-checkpoint-f3.tar"
                self.assertTrue(archive.is_file())
                self.assertGreater(archive.stat().st_size, 0)

                target = root / f"{product}_restart_input"
                target.mkdir()
                BUNDLE.extract(type("Args", (), {"archive": str(archive), "end_hour": 3})())
                for name, payload in previous.items():
                    self.assertEqual((target / name).read_bytes(), payload)
            finally:
                if old_workspace is None:
                    os.environ.pop("GITHUB_WORKSPACE", None)
                else:
                    os.environ["GITHUB_WORKSPACE"] = old_workspace
                if old_product is None:
                    os.environ.pop("WRF_PRODUCT_ID", None)
                else:
                    os.environ["WRF_PRODUCT_ID"] = old_product

    def test_diagnostics_excludes_forecast_binary_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            product = "fixture"
            runner = root / "runners" / "pilot_rebuild" / product
            runner.mkdir(parents=True)
            (runner / "profile.env").write_text("WRF_TARGET_RESOLUTION_KM='4'\n", encoding="utf-8")
            work = root / "wrf_work"
            work.mkdir()
            (work / "rsl.error.0000").write_text("SUCCESS COMPLETE WRF\n", encoding="utf-8")
            (work / "namelist.input").write_text("&time_control\n/\n", encoding="utf-8")
            (work / "wrfout_d01_2026-11-30_03:00:00").write_bytes(b"x" * (1024 * 1024))
            (work / "met_em.d01.2026-11-30_03:00:00.nc").write_bytes(b"nc")
            (work / "raw.grib2").write_bytes(b"grib")
            old_workspace = os.environ.get("GITHUB_WORKSPACE")
            old_product = os.environ.get("WRF_PRODUCT_ID")
            os.environ["GITHUB_WORKSPACE"] = str(root)
            os.environ["WRF_PRODUCT_ID"] = product
            try:
                BUNDLE.diagnostics(type("Args", (), {})())
                archive = root / f"{product}-diagnostics-failure.tar"
                with tarfile.open(archive, "r:") as tf:
                    names = set(tf.getnames())
                self.assertIn("wrf_work/rsl.error.0000", names)
                self.assertIn("wrf_work/namelist.input", names)
                self.assertFalse(any("wrfout_d01_" in name for name in names))
                self.assertFalse(any(name.endswith(".nc") for name in names))
                self.assertFalse(any(name.endswith(".grib2") for name in names))
            finally:
                if old_workspace is None: os.environ.pop("GITHUB_WORKSPACE", None)
                else: os.environ["GITHUB_WORKSPACE"] = old_workspace
                if old_product is None: os.environ.pop("WRF_PRODUCT_ID", None)
                else: os.environ["WRF_PRODUCT_ID"] = old_product

    def test_rejects_path_traversal_in_checkpoint_tar(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "malicious.tar"
            with tarfile.open(archive, "w") as tf:
                info = tarfile.TarInfo("../outside")
                payload = b"not allowed"
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            with tarfile.open(archive, "r:") as tf:
                with self.assertRaises(RuntimeError):
                    BUNDLE.safe_members(tf)

if __name__ == "__main__":
    unittest.main()
