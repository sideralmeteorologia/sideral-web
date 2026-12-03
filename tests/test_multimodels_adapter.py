import unittest

from backend.v3 import multimodels_adapter as M


class MultimodelsAdapterTests(unittest.TestCase):
    def test_routes(self):
        self.assertTrue(M.handles("global", "multimodels-data"))
        self.assertFalse(M.handles("sideral", "multimodels-data"))
        self.assertTrue(M._FORECAST.fullmatch("runs/2026120212/sudeste_brasil/forecast/f006.json"))
        self.assertTrue(M._REGION_MANIFEST.fullmatch("runs/2026120212/sul_brasil/manifest.json"))

    def test_regions_inside_crop(self):
        w, s, e, n = M.SA_BOUNDS
        for _, _, (rw, rs, re_, rn) in M.REGIONS:
            self.assertTrue(w <= rw - M.MARGIN and e >= re_ + M.MARGIN and s <= rs - M.MARGIN and n >= rn + M.MARGIN)

    def test_unknown_path_404(self):
        self.assertEqual(M.fetch("runs/2026120212/marte/forecast/f006.json").status, 404)


if __name__ == "__main__":
    unittest.main()
