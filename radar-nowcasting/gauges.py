#!/usr/bin/env python3
"""Ajuste da chuva acumulada do radar pelos pluviômetros (viés médio, MFB).

Pluviômetros: backend Sideral (/api/estacoes/sideral), redes CEMADEN, ANA e INMET,
campos rain1h e rain24h. Para cada radar e janela, pares (pluviômetro, média 3x3
do radar no pixel) com os dois acima do limiar dão o fator B = soma(pluv) /
soma(radar), aplicado ao campo inteiro. Uma validação cruzada deixa-um-fora mede
se o ajuste reduz o erro; se não reduz, o campo fica sem ajuste.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.request import Request, urlopen

import numpy as np

BACKEND_URL = "https://sideral-backend.onrender.com/api/estacoes/sideral"
NETWORKS = ("CEMADEN", "ANA", "INMET")
WINDOWS = {"CHUVA_1H": ("rain1h", 0.5, 20.0), "CHUVA_24H": ("rain24h", 1.0, 60.0)}  # campo, limiar mm, defasagem máx. min
MIN_PAIRS = 5
BIAS_RANGE = (0.33, 3.0)
MIN_RANGE_KM, MAX_RANGE_KM = 10.0, 200.0
NODATA = -9999.0

_CACHE: dict = {}


def fetch_gauges(url: str = BACKEND_URL, timeout: int = 120) -> list[dict]:
    if "rows" in _CACHE:
        return _CACHE["rows"]
    if "error" in _CACHE:  # uma tentativa por execução: não atrasar cada radar
        raise RuntimeError(f"backend de pluviômetros indisponível nesta execução: {_CACHE['error']}")
    req = Request(url, headers={"User-Agent": "SideralMeteorologia-RadarProducts/1.0"})
    try:
        with urlopen(req, timeout=timeout) as response:
            stations = json.loads(response.read().decode("utf-8")).get("stations") or []
    except Exception as exc:
        _CACHE["error"] = f"{type(exc).__name__}: {exc}"
        raise
    rows = []
    for s in stations:
        if s.get("network") not in NETWORKS or s.get("lat") is None or s.get("lon") is None:
            continue
        if s.get("rain1h") is None and s.get("rain24h") is None:
            continue
        try:
            obs = datetime.fromisoformat(str(s["observedAt"]).replace("Z", "+00:00")) if s.get("observedAt") else None
        except ValueError:
            obs = None
        if obs is None:
            continue
        rows.append({"id": s.get("id"), "network": s["network"], "lat": float(s["lat"]), "lon": float(s["lon"]),
                     "rain1h": s.get("rain1h"), "rain24h": s.get("rain24h"),
                     "observedAt": obs.astimezone(timezone.utc)})
    _CACHE["rows"] = rows
    return rows


def pairs_for(grid, lat, lon, site, end: datetime, gauges: list[dict], field: str, thr: float, max_lag_min: float):
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    dlat = (lat[-1] - lat[0]) / (len(lat) - 1)
    dlon = (lon[-1] - lon[0]) / (len(lon) - 1)
    kx = 111.32 * np.cos(np.radians(site[0]))
    out = []
    for g in gauges:
        value = g.get(field)
        if value is None or abs((g["observedAt"] - end).total_seconds()) / 60 > max_lag_min:
            continue
        dist = np.hypot((g["lat"] - site[0]) * 111.32, (g["lon"] - site[1]) * kx)
        if not MIN_RANGE_KM <= dist <= MAX_RANGE_KM:
            continue
        i = int(round((g["lat"] - lat[0]) / dlat))
        j = int(round((g["lon"] - lon[0]) / dlon))
        if not (1 <= i < len(lat) - 1 and 1 <= j < len(lon) - 1):
            continue
        win = grid[i - 1:i + 2, j - 1:j + 2]
        ok = win[(win != NODATA) & np.isfinite(win)]
        if ok.size < 5:
            continue
        r = float(ok.mean())
        gv = float(value)
        if gv >= thr and r >= thr:
            out.append((gv, r, g["network"]))
    return out


def mean_field_bias(pairs) -> float:
    g = sum(p[0] for p in pairs)
    r = sum(p[1] for p in pairs)
    return float(np.clip(g / r, *BIAS_RANGE)) if r > 0 else 1.0


def cross_validate(pairs) -> tuple[float, float]:
    """(MAE sem ajuste, MAE com ajuste deixa-um-fora) em mm."""
    raw, adj = [], []
    for k, (gv, r, _) in enumerate(pairs):
        rest = pairs[:k] + pairs[k + 1:]
        raw.append(abs(r - gv))
        adj.append(abs(r * mean_field_bias(rest) - gv))
    return float(np.mean(raw)), float(np.mean(adj))


def adjust(name: str, grid, lat, lon, site, end: datetime, gauges: list[dict]):
    """Devolve (grade ajustada ou original, metadados do ajuste)."""
    field, thr, lag = WINDOWS[name]
    pairs = pairs_for(grid, lat, lon, site, end, gauges, field, thr, lag)
    meta = {"gaugeField": field, "pairs": len(pairs), "thresholdMm": thr,
            "networks": sorted({p[2] for p in pairs}), "applied": False}
    if len(pairs) < MIN_PAIRS:
        meta["reason"] = f"menos de {MIN_PAIRS} pares radar-pluviômetro"
        return grid, meta
    bias = mean_field_bias(pairs)
    mae_raw, mae_adj = cross_validate(pairs)
    meta.update({"bias": round(bias, 3), "maeRawMm": round(mae_raw, 2), "maeAdjustedMm": round(mae_adj, 2)})
    if mae_adj >= mae_raw:
        meta["reason"] = "o ajuste não reduziu o erro na validação cruzada"
        return grid, meta
    out = np.array(grid, dtype=np.float32, copy=True)
    pos = (out != NODATA) & (out > 0)
    out[pos] *= bias
    meta["applied"] = True
    return out, meta
