"""Conversor dos níveis próprios do ICON: formato do WPS, regrade e checagens."""
import datetime as dt
import importlib.util
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

SPEC = importlib.util.spec_from_file_location("icon_model_levels", Path(__file__).resolve().parents[1] / "icon" / "icon_model_levels.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)
RUN = dt.datetime(2026, 12, 23, 6)


def read(blob):
    """Leitor independente do formato intermediário do WPS."""
    recs, i = [], 0
    while i < len(blob):
        n = struct.unpack(">i", blob[i:i + 4])[0]
        assert struct.unpack(">i", blob[i + 4 + n:i + 8 + n])[0] == n
        recs.append(blob[i + 4:i + 4 + n])
        i += n + 8
    for k in range(0, len(recs), 5):
        v, h, g, w, d = recs[k:k + 5]
        assert struct.unpack(">i", v)[0] == 5 and len(h) == 24 + 4 + 32 + 9 + 25 + 46 + 16
        level, nx, ny, proj = struct.unpack(">fiii", h[-16:])
        yield h[:24].decode().strip(), h[60:69].decode().strip(), level, proj, struct.unpack(">fffff", g[8:]), np.frombuffer(d, ">f4").reshape(ny, nx)


def fake_load(url, param, grid):
    level = int(url.split("/lv1/")[1].split("/")[0]) if "/lv1/" in url else 120
    z = (120 - level) * 300.0
    value = {"T": 300 - z / 200, "U": 5, "V": -3, "QV": 0.015 * np.exp(-z / 2500), "P": 99000 * np.exp(-z / 8000),
             "T_2M": 301, "RELHUM_2M": 60, "U_10M": 2, "V_10M": 1, "PS": 100000, "PMSL": 101300}[param]
    return np.full(grid.shape, float(value))


class ModelLevelsTest(unittest.TestCase):
    def grid(self):
        g = M.Regrid.__new__(M.Regrid)
        g.shape = (3, 4)
        return g

    def fields(self):
        hhl = np.stack([np.full((3, 4), (121 - k) * 300.0 + 50) for k in range(1, 122)])
        with mock.patch.object(M, "load", fake_load):
            return list(M.records(RUN, 27, self.grid(), hhl, 2))

    def test_todos_os_campos_em_todos_os_niveis(self):
        by = {}
        for name, level, _ in self.fields():
            by.setdefault(name, set()).add(level)
        for name in ("TT", "UU", "VV", "SPECHUMD"):
            self.assertEqual(by[name], {M.SFC, *map(float, M.LEVELS)})
        for name in ("GHT", "PRESSURE"):
            self.assertEqual(by[name], set(map(float, M.LEVELS)))
        self.assertEqual(len(M.LEVELS), 75)

    def test_arquivo_do_wps(self):
        v = np.arange(12.0).reshape(3, 4)
        date, name, level, proj, geo, got = next(read(M.wps_field("TT", 120.0, v, RUN + dt.timedelta(hours=27), 27, -60.5, -37.0, 0.125, 0.125)))
        self.assertEqual((date, name, level, proj), ("2026-12-24_09:00:00", "TT", 120.0, 0))
        np.testing.assert_allclose(geo[:4], (-37.0, -60.5, 0.125, 0.125))
        np.testing.assert_array_equal(got, v)

    def test_niveis_trocados_sao_recusados(self):
        with mock.patch.object(M, "LEVELS", list(reversed(M.LEVELS))), self.assertRaises(RuntimeError):
            self.fields()

    def test_topo_baixo_demais_e_recusado(self):
        with mock.patch.object(M, "LEVELS", M.LEVELS[:60]), self.assertRaises(RuntimeError):
            self.fields()

    def test_umidade_da_superficie(self):
        self.assertAlmostEqual(float(M.specific_humidity(np.array(303.15), np.array(100.0), np.array(101325.0))), 0.0264, places=3)

    def test_regrade_faz_media_ponderada(self):
        from netCDF4 import Dataset
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "w.nc"
            with Dataset(p, "w") as d:
                for n, z in (("src_grid_size", 5), ("num_links", 3), ("num_wgts", 1)):
                    d.createDimension(n, z)
                d.createVariable("src_address", "i4", ("num_links",))[:] = [2, 5, 4]
                d.createVariable("dst_address", "i4", ("num_links",))[:] = [1, 1, 2]
                d.createVariable("remap_matrix", "f8", ("num_links", "num_wgts"))[:] = [[0.25], [0.75], [1.0]]
            np.testing.assert_allclose(M.Regrid(p, 2, 1)(np.array([0.0, 4, 0, 7, 8])), [[7.0, 7.0]])


if __name__ == "__main__":
    unittest.main()
