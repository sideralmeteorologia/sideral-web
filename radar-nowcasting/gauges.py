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
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

import numpy as np

BACKEND_URL = "https://sideral-backend.onrender.com/api/estacoes/sideral"
NETWORKS = ("CEMADEN", "ANA", "INMET")
WINDOWS = {"CHUVA_1H": ("rain1h", 0.5, 30.0), "CHUVA_24H": ("rain24h", 1.0, 90.0)}  # campo, limiar mm, defasagem máx. min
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
            payload = json.loads(response.read().decode("utf-8"))
        stations = payload.get("stations") or []
    except Exception as exc:
        _CACHE["error"] = f"{type(exc).__name__}: {exc}"
        raise
    try:
        updated = datetime.fromisoformat(str(payload.get("updatedAt")).replace("Z", "+00:00"))
        updated = updated if updated.tzinfo else updated.replace(tzinfo=timezone.utc)
    except ValueError:
        updated = datetime.now(timezone.utc)
    rows = []
    stats = {"stations": len(stations), "network": 0, "withRain": 0, "withTime": 0, "snapshotTime": 0}
    for s in stations:
        if s.get("network") not in NETWORKS or s.get("lat") is None or s.get("lon") is None:
            continue
        stats["network"] += 1
        if s.get("rain1h") is None and s.get("rain24h") is None:
            continue
        stats["withRain"] += 1
        # Horário da observação: updatedAt - ageMinutes (não depende do fuso do texto);
        # sem ageMinutes, observedAt, e texto sem fuso é horário de Brasília.
        obs = None
        if s.get("ageMinutes") is not None:
            obs = updated - timedelta(minutes=float(s["ageMinutes"]))
        elif s.get("observedAt"):
            try:
                obs = datetime.fromisoformat(str(s["observedAt"]).replace("Z", "+00:00"))
                if obs.tzinfo is None:
                    obs = obs.replace(tzinfo=timezone(timedelta(hours=-3)))
            except ValueError:
                obs = None
        time_source = "station"
        if obs is None:
            # O backend agrega CEMADEN sem horário por estação: os valores são o
            # retrato da consulta, então valem no updatedAt do próprio backend.
            obs = updated
            time_source = "snapshot"
            stats["snapshotTime"] += 1
        else:
            stats["withTime"] += 1
        rows.append({"id": s.get("id"), "network": s["network"], "lat": float(s["lat"]), "lon": float(s["lon"]),
                     "rain1h": s.get("rain1h"), "rain24h": s.get("rain24h"),
                     "observedAt": obs.astimezone(timezone.utc), "timeSource": time_source})
    _CACHE["rows"] = rows
    _CACHE["stats"] = stats
    print(f"PLUVIOMETROS backend: {stats}", flush=True)
    return rows


def pairs_for(grid, lat, lon, site, end: datetime, gauges: list[dict], field: str, thr: float, max_lag_min: float):
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    dlat = (lat[-1] - lat[0]) / (len(lat) - 1)
    dlon = (lon[-1] - lon[0]) / (len(lon) - 1)
    kx = 111.32 * np.cos(np.radians(site[0]))
    out = []
    diag = {"inRange": 0, "withValue": 0, "onTime": 0, "radarSeen": 0, "bothAboveThreshold": 0, "lagsMin": []}
    for g in gauges:
        dist = np.hypot((g["lat"] - site[0]) * 111.32, (g["lon"] - site[1]) * kx)
        if not MIN_RANGE_KM <= dist <= MAX_RANGE_KM:
            continue
        diag["inRange"] += 1
        value = g.get(field)
        if value is None:
            continue
        diag["withValue"] += 1
        lag = (g["observedAt"] - end).total_seconds() / 60
        diag["lagsMin"].append(lag)
        if abs(lag) > max_lag_min:
            continue
        diag["onTime"] += 1
        i = int(round((g["lat"] - lat[0]) / dlat))
        j = int(round((g["lon"] - lon[0]) / dlon))
        if not (1 <= i < len(lat) - 1 and 1 <= j < len(lon) - 1):
            continue
        win = grid[i - 1:i + 2, j - 1:j + 2]
        ok = win[(win != NODATA) & np.isfinite(win)]
        if ok.size < 5:
            continue
        diag["radarSeen"] += 1
        r = float(ok.mean())
        gv = float(value)
        if gv >= thr and r >= thr:
            diag["bothAboveThreshold"] += 1
            out.append((gv, r, g["network"]))
    lags = diag.pop("lagsMin")
    diag["medianLagMin"] = round(float(np.median(lags)), 1) if lags else None
    pairs_for.last = diag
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
            "networks": sorted({p[2] for p in pairs}), "applied": False,
            "funnel": getattr(pairs_for, "last", {})}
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
