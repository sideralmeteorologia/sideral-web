#!/usr/bin/env python3
"""Small deterministic WRFOUT fixture test for the shared Skew-T profile exporter."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

from extract_wrf_severe_core import G
from wrf_vertical_profile import write_profile_outputs


class WRFVerticalProfileTest(unittest.TestCase):
    def _make_wrfout(self, path: Path) -> None:
        ny, nx, nz = 2, 3, 3
        with Dataset(path, "w", format="NETCDF4") as ds:
            ds.createDimension("Time", 1)
            ds.createDimension("DateStrLen", 19)
            ds.createDimension("bottom_top", nz)
            ds.createDimension("bottom_top_stag", nz + 1)
            ds.createDimension("south_north", ny)
            ds.createDimension("south_north_stag", ny + 1)
            ds.createDimension("west_east", nx)
            ds.createDimension("west_east_stag", nx + 1)

            times = ds.createVariable("Times", "S1", ("Time", "DateStrLen"))
            times[0, :] = np.asarray(list("2026-11-30_00:00:00"), dtype="S1")

            def field(name: str, dimensions: tuple[str, ...], values: np.ndarray) -> None:
                variable = ds.createVariable(name, "f4", dimensions)
                variable[:] = values

            latitude = np.asarray(
                [[-25.0, -25.1, -25.2], [-25.3, -25.4, -25.5]], dtype=np.float32
            )[None, :, :]
            longitude = np.asarray(
                [[-45.0, -44.9, -44.8], [-44.7, -44.6, -44.5]], dtype=np.float32
            )[None, :, :]
            terrain = np.full((1, ny, nx), 100.0, dtype=np.float32)

            field("XLAT", ("Time", "south_north", "west_east"), latitude)
            field("XLONG", ("Time", "south_north", "west_east"), longitude)
            field("HGT", ("Time", "south_north", "west_east"), terrain)

            pressure_perturbation = np.zeros((1, nz, ny, nx), dtype=np.float32)
            pressure_perturbation[:, 1, :, :] = -20000.0
            pressure_perturbation[:, 2, :, :] = -40000.0
            pressure_base = np.full((1, nz, ny, nx), 100000.0, dtype=np.float32)
            field("P", ("Time", "bottom_top", "south_north", "west_east"), pressure_perturbation)
            field("PB", ("Time", "bottom_top", "south_north", "west_east"), pressure_base)
            field("T", ("Time", "bottom_top", "south_north", "west_east"), np.zeros_like(pressure_base))

            qvapor = np.empty((1, nz, ny, nx), dtype=np.float32)
            qvapor[:, 0, :, :] = 0.010
            qvapor[:, 1, :, :] = 0.006
            qvapor[:, 2, :, :] = 0.003
            field("QVAPOR", ("Time", "bottom_top", "south_north", "west_east"), qvapor)

            geopotential = np.zeros((1, nz + 1, ny, nx), dtype=np.float32)
            geopotential_base = np.empty_like(geopotential)
            for level in range(nz + 1):
                geopotential_base[:, level, :, :] = level * 1000.0 * G
            field("PH", ("Time", "bottom_top_stag", "south_north", "west_east"), geopotential)
            field("PHB", ("Time", "bottom_top_stag", "south_north", "west_east"), geopotential_base)

            u_stag = np.full((1, nz, ny, nx + 1), 5.0, dtype=np.float32)
            v_stag = np.full((1, nz, ny + 1, nx), 2.0, dtype=np.float32)
            field("U", ("Time", "bottom_top", "south_north", "west_east_stag"), u_stag)
            field("V", ("Time", "bottom_top", "south_north_stag", "west_east"), v_stag)

            surface_shape = (1, ny, nx)
            field("U10", ("Time", "south_north", "west_east"), np.full(surface_shape, 5.0, dtype=np.float32))
            field("V10", ("Time", "south_north", "west_east"), np.full(surface_shape, 2.0, dtype=np.float32))
            field("T2", ("Time", "south_north", "west_east"), np.full(surface_shape, 290.0, dtype=np.float32))
            field("Q2", ("Time", "south_north", "west_east"), np.full(surface_shape, 0.008, dtype=np.float32))
            field("PSFC", ("Time", "south_north", "west_east"), np.full(surface_shape, 100000.0, dtype=np.float32))
            field("COSALPHA", ("Time", "south_north", "west_east"), np.ones(surface_shape, dtype=np.float32))
            field("SINALPHA", ("Time", "south_north", "west_east"), np.zeros(surface_shape, dtype=np.float32))

    def test_writes_native_grid_and_three_dimensional_profile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wrf-profile-test-") as directory:
            root = Path(directory)
            wrfout = root / "wrfout_d01_2026-11-30_00:00:00"
            output = root / "products"
            self._make_wrfout(wrfout)

            grid_path, profile_path = write_profile_outputs(
                wrfout,
                output,
                model="WRF TEST 4 KM",
                model_key="wrf_test_4km",
                model_variant="wrf",
                resolution_km=4,
            )

            self.assertTrue(grid_path.is_file())
            self.assertTrue(profile_path.is_file())

            grid = json.loads(grid_path.read_text(encoding="utf-8"))
            self.assertEqual(grid["shape"], [2, 3])
            self.assertEqual(grid["modelKey"], "wrf_test_4km")
            self.assertEqual(len(grid["latitude"]), 6)
            self.assertEqual(len(grid["longitude"]), 6)
            self.assertEqual(grid["validTime"], "2026-11-30T00:00:00Z")

            with np.load(profile_path, allow_pickle=False) as profile:
                expected_shape = (3, 2, 3)
                for name in (
                    "pressure_pa",
                    "temperature_k",
                    "temperature_c",
                    "dewpoint_c",
                    "relative_humidity_pct",
                    "height_agl_m",
                    "u_ms",
                    "v_ms",
                    "wind_speed_ms",
                ):
                    self.assertEqual(profile[name].shape, expected_shape, name)
                    self.assertTrue(np.isfinite(profile[name]).any(), name)
                self.assertTrue(np.allclose(profile["u_ms"], 5.0))
                self.assertTrue(np.allclose(profile["v_ms"], 2.0))
                self.assertTrue(np.allclose(profile["wind_speed_ms"], np.sqrt(29.0)))
                self.assertTrue(np.allclose(profile["height_agl_m"][:, 0, 0], [400.0, 1400.0, 2400.0]))
                self.assertEqual(str(profile["valid_time"].item()), "2026-11-30T00:00:00Z")


if __name__ == "__main__":
    unittest.main(verbosity=2)
