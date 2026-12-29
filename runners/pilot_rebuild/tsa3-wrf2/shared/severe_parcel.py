#!/usr/bin/env python3
"""Parcelas e índices de tempo severo do TSA WRF 3 km.

A parcela sobe por pseudoadiabática de verdade (theta-e constante, com temperatura virtual),
em vez da taxa fixa de 6 K/km usada nos outros WRF. Tudo trabalha em colunas (nível, coluna)
e em blocos de linhas, para caber na memória do runner com a grade de 800 x 680.

Convenções: SRH mantém o sinal do módulo principal (negativo = ciclônico no Hemisfério Sul).
A helicidade da corrente ascendente sai positiva quando a rotação é ciclônica nos dois
hemisférios, porque o UP_HELI_MAX do WRF só guarda valores positivos e perde a do Sul.
"""
from __future__ import annotations

import numpy as np

from extract_wrf_severe_core import CP, G, K, RD, interp, lcl, qs, td, thetae

BLOCK_ROWS = 32
EXTRA_FIELDS = ("effectiveBulkShear", "effectiveSrh", "stpEffective", "ship", "dcape",
                "lapseRate03", "lapseRate700500")

# T(p, theta-e) de ar saturado: a tabela evita iterar coluna a coluna.
_LNP = np.linspace(np.log(4000.0), np.log(108000.0), 240)
_TE = np.arange(200.0, 480.01, 0.5)
_TABLE: np.ndarray | None = None


def _table() -> np.ndarray:
    global _TABLE
    if _TABLE is None:
        t = np.arange(181.0, 325.0, 0.1)
        out = np.empty((_LNP.size, _TE.size))
        for i, p in enumerate(np.exp(_LNP)):
            te = thetae(t, qs(np.full_like(t, p), t), np.full_like(t, p))
            # qs é limitado perto da ebulição; só o trecho crescente é físico.
            stop = int(np.argmax(np.diff(te) <= 0)) + 1 if (np.diff(te) <= 0).any() else te.size
            out[i] = np.interp(_TE, te[:stop], t[:stop])
        _TABLE = out
    return _TABLE


def saturated_temperature(p: np.ndarray, te: np.ndarray) -> np.ndarray:
    """Temperatura do ar saturado com theta-e `te` na pressão `p` (interpolação bilinear)."""
    p, te = np.broadcast_arrays(np.asarray(p, float), np.asarray(te, float))
    ok = np.isfinite(p) & np.isfinite(te) & (p > 0)
    x = (np.log(np.where(ok, p, 1e5)) - _LNP[0]) / (_LNP[1] - _LNP[0])
    y = (np.where(ok, te, 300.0) - _TE[0]) / (_TE[1] - _TE[0])
    x, y = np.clip(x, 0, _LNP.size - 1.000001), np.clip(y, 0, _TE.size - 1.000001)
    i, j = x.astype(int), y.astype(int)
    fx, fy = x - i, y - j
    t = _table()
    out = ((1 - fx) * ((1 - fy) * t[i, j] + fy * t[i, j + 1])
           + fx * ((1 - fy) * t[i + 1, j] + fy * t[i + 1, j + 1]))
    return np.where(ok, out, np.nan)


def parcel(p, t, q, z, p0, t0, q0, z0):
    """CAPE, CIN e nível de equilíbrio (m, mesma referência de z) da parcela (p0, t0, q0, z0).

    p, t, q, z: (nível, ...); parcela: (...). CAPE soma as camadas positivas acima do NCL;
    CIN é a energia negativa abaixo da maior camada positiva.
    """
    p, t, q, z = (np.asarray(a, float) for a in (p, t, q, z))
    p0, t0, q0, z0 = (np.asarray(a, float) for a in (p0, t0, q0, z0))
    valid = np.isfinite(p0) & np.isfinite(t0) & np.isfinite(q0) & np.isfinite(z0) & (q0 > 0)
    _, tl = lcl(t0, q0, p0)
    pl = p0 * (tl / t0) ** (CP / RD)
    te0 = thetae(t0, q0, p0)
    cape, cin, neg = (np.zeros(p0.shape) for _ in range(3))
    run, best = np.zeros(p0.shape), np.zeros(p0.shape)
    neg_at_run = np.zeros(p0.shape)
    el = np.full(p0.shape, np.nan)
    layers = np.zeros(p0.shape, int)
    zb, bb = z0.copy(), np.zeros(p0.shape)
    for k in range(p.shape[0]):
        use = valid & np.isfinite(p[k]) & np.isfinite(t[k]) & np.isfinite(q[k]) & (z[k] > zb) & (p[k] < p0)
        if not use.any():
            continue
        sat = p[k] <= pl
        tp = np.where(sat, saturated_temperature(p[k], te0), t0 * (p[k] / p0) ** K)
        qp = np.where(sat, qs(p[k], tp), q0)
        tve = t[k] * (1 + 0.61 * q[k])
        b = G * (tp * (1 + 0.61 * qp) - tve) / tve
        use &= np.isfinite(b)
        dz = np.where(use, z[k] - zb, 0.0)
        b1 = np.where(use, b, 0.0)
        # Área exata de cada sinal quando o empuxo é linear na camada.
        den = np.abs(bb) + np.abs(b1)
        cross = (bb * b1) < 0
        frac = np.divide(np.abs(bb), den, out=np.zeros_like(den), where=den > 0)
        first, second = 0.5 * bb * frac * dz, 0.5 * b1 * (1 - frac) * dz
        whole = 0.5 * (bb + b1) * dz
        pos = np.where(cross, np.maximum(first, 0) + np.maximum(second, 0), np.maximum(whole, 0))
        down = np.where(cross, np.minimum(first, 0) + np.minimum(second, 0), np.minimum(whole, 0))
        pos = np.where(sat, pos, 0.0)          # empuxo seco perto do chão não é CAPE
        starts = use & (pos > 0) & (run == 0)
        # Se a camada começa negativa e termina positiva, a parte negativa vem antes da subida livre.
        neg_at_run = np.where(starts, neg + np.where(b1 > 0, down, 0.0), neg_at_run)
        neg += np.where(use, down, 0.0)
        cape += np.where(use, pos, 0.0)
        run = np.where(use, np.where(pos > 0, run + pos, 0.0), run)
        better = use & (run > best)
        top = np.where(cross & (b1 < 0), zb + frac * dz, z[k])
        el = np.where(better, top, el)
        cin = np.where(better, neg_at_run, cin)
        best = np.where(better, run, best)
        run = np.where(use & (b1 <= 0), 0.0, run)
        zb, bb = np.where(use, z[k], zb), np.where(use, b1, bb)
        layers += use
    ok = valid & (layers >= 3)
    cin = np.where(best > 0, cin, neg)
    return (np.where(ok, np.clip(cape, 0, 10000), np.nan), np.where(ok, np.clip(cin, -1000, 0), np.nan),
            np.where(ok & (best > 0), el, np.nan))


def parcel_blocks(p, t, q, z, p0, t0, q0, z0):
    """`parcel` sobre (nível, y, x), em blocos de linhas."""
    out = [np.full(np.shape(p0), np.nan) for _ in range(3)]
    for a in range(0, np.shape(p0)[0], BLOCK_ROWS):
        s = slice(a, a + BLOCK_ROWS)
        for dst, src in zip(out, parcel(p[:, s], t[:, s], q[:, s], z[:, s], p0[s], t0[s], q0[s], z0[s])):
            dst[s] = src
    return out


def _at(zc, a, target):
    """Interpola a(nível, coluna) na altura `target`(coluna)."""
    n = zc.shape[0]
    hi = np.clip((zc < target[None]).sum(0), 1, n - 1)
    col = np.arange(zc.shape[1])
    z0, z1, a0, a1 = zc[hi - 1, col], zc[hi, col], a[hi - 1, col], a[hi, col]
    f = np.clip(np.divide(target - z0, z1 - z0, out=np.zeros_like(target), where=(z1 - z0) > 0), 0, 1)
    return a0 + f * (a1 - a0)


def effective_layer(p, t, q, z, psfc, mucape):
    """Base e topo (m, mesma referência de z) da camada efetiva: CAPE >= 100 e CIN >= -250 J/kg.

    Parcelas dos 300 hPa mais baixos, de baixo para cima, até a primeira que falha.
    Entradas em (nível, coluna). Sem camada: NaN.
    """
    n = p.shape[1]
    base, top = np.full(n, np.nan), np.full(n, np.nan)
    live = np.flatnonzero(np.isfinite(mucape) & (mucape >= 100))
    for k in range(p.shape[0]):
        live = live[p[k, live] >= psfc[live] - 30000.0]
        if not live.size:
            break
        c, i, _ = parcel(p[k:, live], t[k:, live], q[k:, live], z[k:, live],
                         p[k, live], t[k, live], q[k, live], z[k, live])
        good = (c >= 100) & (i >= -250)
        new = good & np.isnan(base[live])
        base[live[new]] = z[k, live[new]]
        top[live[good]] = z[k, live[good]]
        live = live[good | np.isnan(base[live])]    # a camada termina na primeira falha
    return base, top


def downdraft_cape(p, t, q, z, psfc, hgt):
    """DCAPE: desce saturada, do menor theta-e dos 400 hPa mais baixos até o chão."""
    te = thetae(t, q, p)
    mask = np.isfinite(te) & (p >= psfc[None] - 40000.0)
    src = np.argmin(np.where(mask, te, np.inf), 0)
    col = np.arange(p.shape[1])
    ok = mask.any(0) & np.isfinite(psfc)
    te0, zsrc = te[src, col], z[src, col]
    tp = saturated_temperature(p, te0[None])
    tve = t * (1 + 0.61 * q)
    b = G * (tve - tp * (1 + 0.61 * qs(p, tp))) / tve     # positivo quando a parcela é mais fria
    total = b[0] * np.maximum(z[0] - hgt, 0) * (src > 0)
    for k in range(p.shape[0] - 1):
        inside = z[k + 1] <= zsrc
        total = total + np.where(inside, 0.5 * (b[k] + b[k + 1]) * (z[k + 1] - z[k]), 0.0)
    return np.where(ok, np.clip(total, 0, 4000), np.nan)


def _column_indices(p, t, q, z, u, v, psfc, t2, hgt, u10, v10, su, sv, mlcape, mlcin, lclh, sh06, mup, mut, muq, muz, mucape, muel, lat):
    """Índices em colunas (nível, coluna)."""
    n = p.shape[1]
    out = {name: np.full(n, np.nan) for name in EXTRA_FIELDS}
    ok = np.isfinite(mucape) & np.isfinite(psfc) & np.isfinite(sh06)
    base, top = effective_layer(p, t, q, z, psfc, mucape)
    has = np.isfinite(base) & np.isfinite(muel)
    zagl = z - hgt[None]
    zz = np.concatenate([np.full((1, n), 10.0), np.maximum(zagl, 10.001 + np.arange(z.shape[0])[:, None] * 1e-3)])
    uu, vv = np.concatenate([u10[None], u]), np.concatenate([v10[None], v])
    b, tp = np.where(has, base - hgt, 0.0), np.where(has, top - hgt, 0.0)
    ground = base <= z[0] + 1.0                          # a camada começa no primeiro nível do modelo
    b = np.where(ground, 10.0, b)
    # Cisalhamento efetivo: da base até metade da altura entre a base e o nível de equilíbrio.
    half = b + 0.5 * np.maximum(np.where(has, muel - hgt, 0.0) - b, 0.0)
    out["effectiveBulkShear"] = np.where(has & ok, np.hypot(_at(zz, uu, half) - _at(zz, uu, b), _at(zz, vv, half) - _at(zz, vv, b)), np.nan)
    srh = np.zeros(n)
    ua, va = _at(zz, uu, b), _at(zz, vv, b)
    for f in np.linspace(0, 1, 21)[1:]:
        h = b + f * np.maximum(tp - b, 0.0)
        ub, vb = _at(zz, uu, h), _at(zz, vv, h)
        srh += (ub - su) * (va - sv) - (ua - su) * (vb - sv)
        ua, va = ub, vb
    out["effectiveSrh"] = np.where(has & ok, srh, np.nan)

    cyc = np.maximum(np.where(lat < 0, -srh, srh), 0.0)
    es = out["effectiveBulkShear"]
    shear = np.where(es < 12.5, 0.0, np.where(es > 30, 1.5, es / 20))
    stp = (mlcape / 1500 * np.clip((2000 - lclh) / 1000, 0, 1) * cyc / 150 * shear * np.clip((200 + mlcin) / 150, 0, 1))
    calc = ok & np.isfinite(mlcape) & np.isfinite(mlcin) & np.isfinite(lclh)
    # Sem camada efetiva junto ao chão o índice vale zero por definição (não é dado ausente).
    out["stpEffective"] = np.where(calc, np.where(has & ground, np.clip(stp, 0, 20), 0.0), np.nan)

    t700, t500 = (_level(p, t, x) for x in (70000.0, 50000.0))
    z700, z500 = (_level(p, z, x) for x in (70000.0, 50000.0))
    lr75 = (t700 - t500) / (z500 - z700) * 1000
    out["lapseRate700500"] = lr75
    out["lapseRate03"] = (t2 - _at(zagl, t, np.full(n, 3000.0))) / 3.0

    below = t > 273.15
    k = np.clip(below.shape[0] - np.argmax(below[::-1], 0), 1, below.shape[0] - 1)
    col = np.arange(n)
    ta, tb, za, zb = t[k - 1, col], t[k, col], zagl[k - 1, col], zagl[k, col]
    fzl = za + np.clip(np.divide(ta - 273.15, ta - tb, out=np.zeros(n), where=(ta - tb) > 1e-6), 0, 1) * (zb - za)
    fzl = np.where(below.any(0), np.maximum(fzl, 0), 0.0)
    ship = (mucape * np.clip(muq * 1000, 11.0, 13.6) * lr75 * np.maximum(273.15 - t500, 5.5) * np.clip(sh06, 7, 27)) / 42e6
    ship = ship * np.minimum(mucape / 1300, 1) * np.clip(lr75 / 5.8, 0, 1) * np.minimum(fzl / 2400, 1)
    out["ship"] = np.where(ok & np.isfinite(lr75) & np.isfinite(muq), np.clip(ship, 0, 20), np.nan)
    out["dcape"] = downdraft_cape(p, t, q, z, psfc, hgt)
    return out


def _level(p, a, target):
    return interp(p[:, None, :], a[:, None, :], target, True)[0]


def severe_extras(p, t, q, z, u, v, two_d: dict) -> dict:
    """Índices da camada efetiva, SHIP, DCAPE e lapse rates em (y, x), por blocos de linhas."""
    shape = p.shape[1:]
    out = {name: np.full(shape, np.nan) for name in EXTRA_FIELDS}
    for a in range(0, shape[0], BLOCK_ROWS):
        s = slice(a, min(a + BLOCK_ROWS, shape[0]))
        part = [x[:, s].reshape(p.shape[0], -1) for x in (p, t, q, z, u, v)]
        flat = {k: np.asarray(x[s], float).reshape(-1) for k, x in two_d.items()}
        with np.errstate(invalid="ignore", divide="ignore"):
            res = _column_indices(*part, **flat)
        for name in EXTRA_FIELDS:
            out[name][s] = res[name].reshape(s.stop - a, shape[1])
    return out


def cyclonic_updraft_helicity(zagl, u, v, w, lat, dx, dy, layers=((0.0, 3000.0), (2000.0, 5000.0))):
    """Integral de max(w, 0) * vorticidade ciclônica (m2/s2) em cada camada; valor do instante."""
    sign = np.where(lat < 0, -1.0, 1.0)
    out = [np.zeros(lat.shape) for _ in layers]
    prev = None
    for k in range(zagl.shape[0]):
        zeta = np.gradient(v[k], dx, axis=1) - np.gradient(u[k], dy, axis=0)
        cur = (zagl[k], np.maximum(w[k], 0) * zeta * sign)
        if prev is not None:
            for dst, (lo, hi) in zip(out, layers):
                depth = np.clip(cur[0], lo, hi) - np.clip(prev[0], lo, hi)
                dst += 0.5 * (cur[1] + prev[1]) * depth
        else:
            for dst, (lo, hi) in zip(out, layers):
                dst += 0.5 * cur[1] * (np.clip(cur[0], lo, hi) - lo)
        prev = cur
    return out
