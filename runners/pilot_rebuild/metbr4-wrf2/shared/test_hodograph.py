#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from hodograph import HODO_HEIGHTS_M, compute_hodographs, thinned_indices
from test_wrf_vertical_profile import WRFVerticalProfileTest


class HodographTest(unittest.TestCase):
    def test_thinned_indices_center_each_block(self) -> None:
        self.assertEqual(thinned_indices(25, 10).tolist(), [5, 15])
        self.assertEqual(thinned_indices(3, 1).tolist(), [0, 1, 2])

    def test_synthetic_wrfout_produces_hodograph_arrays(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wrf-hodo-test-") as directory:
            wrfout = Path(directory) / "wrfout_d01_2026-11-30_00:00:00"
            WRFVerticalProfileTest()._make_wrfout(wrfout)
            out = compute_hodographs(wrfout, target_km=0.001)
            levels = len(HODO_HEIGHTS_M)
            ny, nx = out["hodo_lat"].shape
            self.assertEqual(out["hodo_u_ms"].shape, (levels, ny, nx))
            self.assertEqual(out["hodo_v_ms"].shape, (levels, ny, nx))
            self.assertEqual(out["hodo_storm_u_ms"].shape, (ny, nx))
            # 0 m é o vento a 10 m: sempre finito.
            self.assertTrue(np.isfinite(out["hodo_u_ms"][0]).all())
            self.assertTrue(np.isfinite(out["hodo_v_ms"][0]).all())


if __name__ == "__main__":
    unittest.main()
