#!/usr/bin/env python3
"""Hodógrafas 0-9 km AGL numa grade reduzida (~40 km) a partir de um WRFOUT.

Saída (entra no .npz do quadro; o adaptador do backend lê só estas chaves):
  hodo_heights_m  (L,)          alturas acima do solo; 0 m = vento a 10 m
  hodo_lat/lon    (ny, nx)      pontos da grade reduzida
  hodo_u_ms/v_ms  (L, ny, nx)   vento relativo à Terra (rotação COSALPHA/SINALPHA)
  hodo_storm_u_ms/v_ms (ny, nx) movimento de Bunkers ciclônico (LM no Hemisfério Sul)

Usa as mesmas rotinas de perfil/Bunkers do extract_wrf_severe_core, então o
movimento da tempestade é o mesmo usado no SRH publicado.
"""
from __future__ import annotations

import numpy as np
from netCDF4 import Dataset

from extract_wrf_severe_core import G, bunkers, profile

HODO_HEIGHTS_M = [0.0, 500.0, 1000.0, 1500.0, 2000.0, 3000.0, 4000.0,
                  5000.0, 6000.0, 7000.0, 8000.0, 9000.0]
BUNKERS_HEIGHTS_M = [0.0] + [float(h) for h in range(250, 6001, 250)]
TARGET_SPACING_KM = 40.0


def _read(ds, name, required=True):
    if name not in ds.variables:
        if required:
            raise RuntimeError(f"variável WRF ausente para hodógrafa: {name}")
        return None
    raw = np.ma.asarray(ds.variables[name][:])
    if np.ma.isMaskedArray(raw):
        raw = raw.filled(np.nan)
    array = np.asarray(raw, dtype=np.float64)
    dims = ds.variables[name].dimensions
    if dims and dims[0].lower() == "time":
        array = array[0]
    return array


def thinned_indices(n: int, stride: int) -> np.ndarray:
    return np.arange(stride // 2, n, stride, dtype=int)


def compute_hodographs(path, target_km: float = TARGET_SPACING_KM) -> dict[str, np.ndarray]:
    with Dataset(path) as ds:
        ds.set_auto_maskandscale(True)
        lat = _read(ds, "XLAT")
        lon = _read(ds, "XLONG")
        hgt = _read(ds, "HGT")
        u10 = _read(ds, "U10")
        v10 = _read(ds, "V10")
        geop = _read(ds, "PH") + _read(ds, "PHB")
        u_stag = _read(ds, "U")
        v_stag = _read(ds, "V")
        cosalpha = _read(ds, "COSALPHA", required=False)
        sinalpha = _read(ds, "SINALPHA", required=False)
        dx_km = float(getattr(ds, "DX", 4000.0)) / 1000.0

    ny, nx = lat.shape
    stride = max(1, int(round(target_km / max(dx_km, 0.1))))
    r = thinned_indices(ny, stride)
    c = thinned_indices(nx, stride)
    pick2 = lambda a: np.asarray(a)[np.ix_(r, c)]
    pick3 = lambda a: np.asarray(a)[:, r, :][:, :, c]

    z = pick3(0.5 * (geop[:-1] + geop[1:]) / G)
    zagl = z - pick2(hgt)[None]
    u = pick3(0.5 * (u_stag[:, :, :-1] + u_stag[:, :, 1:]))
    v = pick3(0.5 * (v_stag[:, :-1, :] + v_stag[:, 1:, :]))
    lat_t, lon_t, u10_t, v10_t = pick2(lat), pick2(lon), pick2(u10), pick2(v10)

    up, vp = profile(zagl, u, v, u10_t, v10_t, HODO_HEIGHTS_M)
    ub, vb = profile(zagl, u, v, u10_t, v10_t, BUNKERS_HEIGHTS_M)
    su, sv = bunkers(lat_t, ub, vb, BUNKERS_HEIGHTS_M)

    # Componentes da grade Lambert -> relativas à Terra (mesma fórmula do perfil vertical).
    if cosalpha is not None and sinalpha is not None and cosalpha.shape == (ny, nx):
        ca, sa = pick2(cosalpha), pick2(sinalpha)
        up, vp = up * ca[None] - vp * sa[None], vp * ca[None] + up * sa[None]
        su, sv = su * ca - sv * sa, sv * ca + su * sa

    f32 = lambda a: np.asarray(a, dtype=np.float32)
    return {
        "hodo_heights_m": f32(HODO_HEIGHTS_M),
        "hodo_lat": f32(lat_t),
        "hodo_lon": f32(lon_t),
        "hodo_u_ms": f32(up),
        "hodo_v_ms": f32(vp),
        "hodo_storm_u_ms": f32(su),
        "hodo_storm_v_ms": f32(sv),
    }
