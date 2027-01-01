import os
import subprocess
import sys
import tempfile
import unittest

import netCDF4
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import reset_hailcast_timer  # noqa: E402


class ResetHailcastTimerTest(unittest.TestCase):
    def make(self, path, with_timer=True, name="HAILDTACTTIME"):
        with netCDF4.Dataset(path, "w") as ds:
            ds.createDimension("Time", None)
            ds.createDimension("south_north", 3)
            ds.createDimension("west_east", 4)
            other = ds.createVariable("HAILCAST_WDUR", "f4", ("Time", "south_north", "west_east"))
            other[0] = np.full((3, 4), 120.0)
            if with_timer:
                # Nome real no wrfrst do WRF 4.8 (conferido no checkpoint de 01/01/2027).
                v = ds.createVariable(name, "f4", ("Time", "south_north", "west_east"))
                v[0] = np.full((3, 4), 10860.0)

    def test_zeroes_timer_and_keeps_other_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wrfrst_d01_2027-01-01_00:00:00")
            self.make(path)
            self.assertEqual(reset_hailcast_timer.reset(path), 10860.0)
            with netCDF4.Dataset(path) as ds:
                self.assertEqual(float(ds["HAILDTACTTIME"][:].max()), 0.0)
                self.assertEqual(float(ds["HAILCAST_WDUR"][:].min()), 120.0)

    def test_lowercase_name_also_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wrfrst")
            self.make(path, name="haildtacttime")
            self.assertEqual(reset_hailcast_timer.reset(path), 10860.0)

    def test_missing_timer_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wrfrst")
            self.make(path, with_timer=False)
            out = subprocess.run([sys.executable, os.path.join(HERE, "reset_hailcast_timer.py"), path],
                                 capture_output=True, text=True, check=True)
            self.assertIn("nada a zerar", out.stdout)


if __name__ == "__main__":
    unittest.main()
