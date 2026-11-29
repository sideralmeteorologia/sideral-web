#!/usr/bin/env python3
from __future__ import annotations
import unittest
from sul_grid import validate_wrf_grid

class FakeDimension:
    def __init__(self, size: int): self.size = size
    def __len__(self): return self.size

class FakeDataset:
    def __init__(self, *, west_east=270, south_north=334, west_east_stag=271, south_north_stag=335, dx=4000, dy=4000):
        self.dimensions = {'west_east':FakeDimension(west_east),'south_north':FakeDimension(south_north),'west_east_stag':FakeDimension(west_east_stag),'south_north_stag':FakeDimension(south_north_stag)}
        self.DX = dx
        self.DY = dy

class FakeArray:
    def __init__(self, shape): self.shape = shape

class SulGridTests(unittest.TestCase):
    def test_accepts_wrf_mass_and_staggered_dimensions(self):
        result = validate_wrf_grid(FakeDataset(), FakeArray((334,270)), FakeArray((334,270)), expected_e_we=271, expected_e_sn=335)
        self.assertEqual((result['mass_nx'], result['mass_ny']), (270,334))
        self.assertEqual((result['staggered_nx'], result['staggered_ny']), (271,335))
        self.assertEqual((result['dx_m'], result['dy_m']), (4000,4000))

    def test_rejects_wrong_mass_grid(self):
        with self.assertRaisesRegex(RuntimeError, 'grade de massa incorreta'):
            validate_wrf_grid(FakeDataset(west_east=271), FakeArray((334,270)), FakeArray((334,270)), expected_e_we=271, expected_e_sn=335)

    def test_rejects_wrong_staggered_grid(self):
        with self.assertRaisesRegex(RuntimeError, 'grade escalonada incorreta'):
            validate_wrf_grid(FakeDataset(west_east_stag=270), FakeArray((334,270)), FakeArray((334,270)), expected_e_we=271, expected_e_sn=335)

    def test_rejects_wrong_physical_resolution(self):
        with self.assertRaisesRegex(RuntimeError, 'DX/DY incorretos'):
            validate_wrf_grid(FakeDataset(dx=3000), FakeArray((334,270)), FakeArray((334,270)), expected_e_we=271, expected_e_sn=335)

if __name__ == '__main__': unittest.main()
