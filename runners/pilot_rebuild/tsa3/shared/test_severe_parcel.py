#!/usr/bin/env python3
"""Parcelas e índices do TSA contra a sondagem de Weisman e Klemp (1982) e casos de sinal conhecido."""
from __future__ import annotations

import unittest

import numpy as np

import severe_parcel as sp
from extract_wrf_severe_core import CP, G, RD, qs


def weisman_klemp(qv0: float = 0.014, nz: int = 60, top: float = 18000.0):
    """Sondagem analítica clássica de supercélula; devolve p (Pa), T (K), q (kg/kg) e z (m)."""
    z = np.linspace(50.0, top, nz)
    fine = np.arange(0.0, top + 1, 10.0)
    ztr, thtr, ttr = 12000.0, 343.0, 213.0
    theta = np.where(fine <= ztr, 300 + (thtr - 300) * (fine / ztr) ** 1.25, thtr * np.exp(G / (CP * ttr) * (fine - ztr)))
    rh = np.where(fine <= ztr, 1 - 0.75 * (fine / ztr) ** 1.25, 0.25)
    q, pi = np.zeros_like(fine), np.empty_like(fine)
    for _ in range(4):                               # pressão hidrostática com temperatura virtual
        thv = theta * (1 + 0.61 * q)
        pi[0] = 1.0
        pi[1:] = 1.0 - np.cumsum(G / (CP * 0.5 * (thv[1:] + thv[:-1])) * np.diff(fine))
        p = 1e5 * pi ** (CP / RD)
        q = np.minimum(rh * qs(p, theta * pi), qv0)
    t = theta * pi
    return tuple(np.interp(z, fine, a) for a in (p, t, q)) + (z,), (p[0], t[0], q[0], 0.0)


def column(values, n=2):
    return np.repeat(np.asarray(values, float)[:, None], n, 1)


class SevereParcelTest(unittest.TestCase):
    def setUp(self) -> None:
        (self.p, self.t, self.q, self.z), self.sfc = weisman_klemp()

    def test_saturated_temperature_inverts_theta_e(self) -> None:
        for p, t in ((95000.0, 295.0), (50000.0, 262.0), (25000.0, 225.0)):
            te = sp.thetae(t, qs(p, t), p)
            self.assertAlmostEqual(float(sp.saturated_temperature(p, te)), t, delta=0.1)

    def test_weisman_klemp_cape(self) -> None:
        # O artigo dá cerca de 2200 J/kg para 14 g/kg.
        s = [np.full(2, v) for v in self.sfc]
        cape, cin, el = sp.parcel(column(self.p), column(self.t), column(self.q), column(self.z), *s)
        self.assertGreater(cape[0], 1800); self.assertLess(cape[0], 2700)
        self.assertLessEqual(cin[0], 0); self.assertGreater(cin[0], -80)
        self.assertGreater(el[0], 10000); self.assertLess(el[0], 13500)
        dry, _, none = sp.parcel(column(self.p), column(self.t), column(self.q * 0.2), column(self.z), s[0], s[1], s[2] * 0.2, s[3])
        self.assertLess(dry[0], 50)

    def _indices(self, lat: float, turn: float):
        n = 3
        u = column(np.clip(self.z / 6000, 0, 1) * 30, n)
        v = column(turn * 12 * np.sin(np.clip(self.z / 3000, 0, 1) * np.pi / 2), n)
        full = lambda x: np.full(n, float(x))
        P, T, Q, Z = (column(a, n) for a in (self.p, self.t, self.q, self.z))
        ps, ts, qs0, zs = (full(a) for a in self.sfc)
        c, i, el = sp.parcel(P, T, Q, Z, ps, ts, qs0, zs)
        shape = lambda a: a.reshape(a.shape[0], 1, n)
        two = dict(psfc=ps, t2=ts, hgt=full(0), u10=full(0), v10=full(0), su=full(12), sv=full(4 * turn), mlcape=c, mlcin=i,
                   lclh=full(900), sh06=full(30), mup=ps, mut=ts, muq=qs0, muz=zs, mucape=c, muel=el, lat=full(lat))
        return sp.severe_extras(*(shape(a) for a in (P, T, Q, Z, u, v)), {k: a[None] for k, a in two.items()})

    def test_effective_layer_indices_mirror_between_hemispheres(self) -> None:
        south, north = self._indices(-28, 1.0), self._indices(28, -1.0)
        for name in sp.EXTRA_FIELDS:
            self.assertTrue(np.isfinite(south[name]).all(), name)
        self.assertAlmostEqual(south["effectiveSrh"][0, 0], -north["effectiveSrh"][0, 0], places=6)
        self.assertAlmostEqual(south["stpEffective"][0, 0], north["stpEffective"][0, 0], places=6)
        self.assertGreater(south["effectiveBulkShear"][0, 0], 10)
        self.assertGreater(south["ship"][0, 0], 0.3); self.assertLess(south["ship"][0, 0], 6)
        self.assertGreater(south["dcape"][0, 0], 200); self.assertLess(south["dcape"][0, 0], 2000)
        self.assertGreater(south["lapseRate700500"][0, 0], 4); self.assertLess(south["lapseRate700500"][0, 0], 9.8)

    def test_stable_air_has_no_effective_layer(self) -> None:
        n = 2
        P, T, Q, Z = (column(a, n) for a in (self.p, np.full_like(self.t, 285.0), self.q * 0.1, self.z))
        base, top = sp.effective_layer(P, T, Q, Z, np.full(n, 1e5), np.zeros(n))
        self.assertTrue(np.isnan(base).all() and np.isnan(top).all())

    def test_updraft_helicity_is_positive_for_cyclonic_rotation(self) -> None:
        y, x = np.mgrid[-5:6, -5:6] * 3000.0
        z = np.arange(100.0, 8000.0, 400.0)[:, None, None] * np.ones((1, 11, 11))
        w = np.full_like(z, 10.0)
        spin = 0.005                                          # vorticidade = 2 * spin
        for lat, turn in ((-28.0, -1.0), (28.0, 1.0)):
            u, v = -turn * spin * y * np.ones_like(z), turn * spin * x * np.ones_like(z)
            low, mid = sp.cyclonic_updraft_helicity(z, u, v, w, np.full((11, 11), lat), 3000.0, 3000.0)
            self.assertAlmostEqual(mid[5, 5], 10 * 2 * spin * 3000, delta=1.0)
            self.assertGreater(low[5, 5], 280)


if __name__ == "__main__":
    unittest.main(verbosity=2)
