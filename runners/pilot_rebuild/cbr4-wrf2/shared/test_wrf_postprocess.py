#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

from test_wrf_vertical_profile import WRFVerticalProfileTest


class WRFPostprocessIntegrationTest(unittest.TestCase):
    def test_synthetic_wrfout_produces_json_grid_vertical_profile_and_npz(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wrf-postprocess-test-") as directory:
            root = Path(directory)
            wrfout = root / "wrfout_d01_2026-11-30_00:00:00"
            output = root / "products"
            WRFVerticalProfileTest()._make_wrfout(wrfout)

            with Dataset(wrfout, "a") as ds:
                ds.setncattr("DX", 4000.0)
                ds.setncattr("DY", 4000.0)
                reflectivity = ds.createVariable(
                    "REFL_10CM",
                    "f4",
                    ("Time", "bottom_top", "south_north", "west_east"),
                )
                reflectivity[:] = np.full((1, 3, 2, 3), 18.0, dtype=np.float32)

            env = os.environ.copy()
            env.update({
                "WRF_E_WE": "4",
                "WRF_E_SN": "3",
                "WRF_DX_METERS": "4000",
                "WRF_DY_METERS": "4000",
                "WRF_TARGET_RESOLUTION_KM": "4",
                "WRF_PRODUCT_MODEL": "WRF TEST 4 KM",
                "WRF_PRODUCT_KEY": "wrf_test_4km",
                "SOURCE_MODEL": "icon",
                "MODEL_VARIANT": "wrf",
                "WRF_APPROX_LON_MIN": "-46",
                "WRF_APPROX_LON_MAX": "-44",
                "WRF_APPROX_LAT_MIN": "-26",
                "WRF_APPROX_LAT_MAX": "-24",
            })
            script = Path(__file__).with_name("postprocess.py")
            subprocess.run(
                [sys.executable, str(script), str(wrfout), "--output-dir", str(output)],
                check=True,
                env=env,
                capture_output=True,
                text=True,
            )

            metadata_path = output / "metadata.json"
            grid_path = output / "grid.json"
            profile_path = output / "vertical-f000.npz"
            catalog_path = Path(__file__).resolve().parents[1] / "catalogs" / "wrf.json"
            shutil.copy2(catalog_path, output / "variable_catalog.json")

            for path in (metadata_path, grid_path, profile_path, output / "variable_catalog.json"):
                self.assertTrue(path.is_file(), str(path))
                self.assertGreater(path.stat().st_size, 0, str(path))

            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(metadata["model"], "WRF TEST 4 KM")
            self.assertEqual(metadata["modelKey"], "wrf_test_4km")
            self.assertEqual(metadata["modelVariant"], "wrf")
            self.assertEqual(metadata["sourceModel"], "ICON")
            self.assertEqual(metadata["resolutionKm"], 4)
            self.assertEqual(metadata["nativeReflectivity"], "REFL_10CM")
            self.assertEqual(metadata["domain"]["e_we"], 4)
            self.assertEqual(metadata["domain"]["e_sn"], 3)
            self.assertEqual(metadata["domain"]["massGrid"], {"west_east": 3, "south_north": 2})
            self.assertEqual(metadata["domain"]["approxLon"], [-46.0, -44.0])
            self.assertEqual(metadata["domain"]["approxLat"], [-26.0, -24.0])
            self.assertEqual(metadata["frameCount"], 1)
            self.assertEqual(len(metadata["frames"]), 1)
            self.assertEqual(metadata["frames"][0]["shape"], [2, 3])
            self.assertIn("severeDiagnostics", metadata)
            self.assertEqual(len(metadata["severeDiagnostics"]["fields"]), 35)

            grid = json.loads(grid_path.read_text(encoding="utf-8"))
            self.assertEqual(grid["shape"], [2, 3])
            self.assertEqual(grid["modelKey"], "wrf_test_4km")

            npz_path = output / metadata["frames"][0]["product"]
            self.assertTrue(npz_path.is_file())
            with np.load(npz_path, allow_pickle=False) as frame:
                self.assertTrue(np.allclose(frame["reflectivity_native_dbz"], 18.0))
                self.assertTrue(np.allclose(frame["reflectivity_composite_dbz"], 18.0))
                for key in ("wind10_ms", "t2_c", "td2_c", "rh2_pct", "severe_sbcape"):
                    self.assertIn(key, frame.files)


if __name__ == "__main__":
    unittest.main(verbosity=2)
