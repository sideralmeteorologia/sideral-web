#!/usr/bin/env python3
"""Um passo do ICON global nos níveis próprios do modelo, pronto para o metgrid.

Baixa T, U, V, QV e P em cada nível, recorta e regradeia para a janela do domínio e grava
o arquivo intermediário do WPS (o que o ungrib gravaria). A altura vem do HHL e o terreno
de origem é o do próprio ICON.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import gzip
import itertools
import os
import random
import struct
import time
from pathlib import Path

import numpy as np
import requests

BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon/p"
UA = "SideralMeteorologia-WRF/3.0"
HALF_LEVELS = 121                       # HHL tem um nível a mais; o último é o terreno
LEVELS = list(range(120, 45, -1))       # todos do chão (120) até ~35 hPa; o topo do WRF é 50 hPa
WRF_TOP = 5000.0
FIELDS = {"T": "TT", "U": "UU", "V": "VV", "QV": "SPECHUMD", "P": "PRESSURE"}
UNITS = {"TT": "K", "UU": "m s-1", "VV": "m s-1", "SPECHUMD": "kg kg-1", "PRESSURE": "Pa", "GHT": "m",
         "PSFC": "Pa", "PMSL": "Pa", "SOILHGT": "m", "SKINTEMP": "K", "LANDSEA": "proprtn", "SNOW": "kg m-2", "SEAICE": "proprtn"}
# Solo: camadas do Noah (cm) e do ICON (m). A água do ICON vem em kg/m2 por camada.
NOAH = {"000010": (0.0, 0.10), "010040": (0.10, 0.40), "040100": (0.40, 1.00), "100200": (1.00, 2.00)}
SOIL_T = ("0.02", "0.06", "0.18", "0.54", "1.62", "4.86")
SOIL_W = {"0.0": (0.0, 0.01), "0.01": (0.01, 0.03), "0.03": (0.03, 0.09), "0.09": (0.09, 0.27), "0.27": (0.27, 0.81), "0.81": (0.81, 2.43)}
UNITS.update({f"ST{k}": "K" for k in NOAH} | {f"SM{k}": "fraction" for k in NOAH})
SURFACE = ("T_2M", "RELHUM_2M", "U_10M", "V_10M", "PS", "PMSL")
SFC, MSL = 200100.0, 201300.0
ATTEMPTS = 6
VALID = {"T": (150, 340), "U": (-200, 200), "V": (-200, 200), "QV": (-1e-4, 0.05), "P": (500, 112000), "HHL": (-600, 90000),
         "T_SO": (180, 345), "W_SO": (0, 1700), "T_G": (180, 350), "FR_LAND": (0, 1), "W_SNOW": (0, 20000), "FR_ICE": (0, 1),
         "T_2M": (180, 340), "RELHUM_2M": (0, 130), "U_10M": (-120, 120), "V_10M": (-120, 120), "PS": (40000, 112000), "PMSL": (85000, 112000)}


def stamp(run: dt.datetime) -> str:
    return run.strftime("%Y-%m-%dT%H") + "%3A00"


def level_url(run: dt.datetime, step: int, param: str, level: int) -> str:
    return f"{BASE}/{param}/lvt1/150/lv1/{level}/r/{stamp(run)}/s/PT{step:03d}H00M.grib2"


def surface_url(run: dt.datetime, step: int, param: str) -> str:
    return f"{BASE}/{param}/r/{stamp(run)}/s/PT{step:03d}H00M.grib2"


def soil_url(run: dt.datetime, step: int, param: str, level: str) -> str:
    return f"{BASE}/{param}/lvt1/106/lv1/{level}/r/{stamp(run)}/s/PT{step:03d}H00M.grib2"


def fetch(url: str) -> bytes:
    error: Exception | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=(20, 120))
            if r.status_code == 404:
                raise RuntimeError(f"ICON campo inexistente (HTTP 404): {url}")
            r.raise_for_status()
            if r.content[:4] == b"GRIB" and r.content[-4:] == b"7777":
                return r.content
            error = RuntimeError("GRIB incompleto")
        except requests.RequestException as exc:
            error = exc
        time.sleep(min(60, attempt * 5 + random.uniform(0, 2)))
    raise RuntimeError(f"ICON falhou após {ATTEMPTS} tentativas: {url}: {error}")


class Regrid:
    """Pesos do CDO (gencon) aplicados só às células usadas pela janela."""

    def __init__(self, weights: Path, nx: int, ny: int):
        from netCDF4 import Dataset
        with Dataset(weights) as d:
            src = np.asarray(d["src_address"][:]).ravel() - 1
            dst = np.asarray(d["dst_address"][:]).ravel() - 1
            w = np.asarray(d["remap_matrix"][:], dtype="f8")
            self.source_size = int(d.dimensions["src_grid_size"].size)
        w = w.reshape(src.size, -1)[:, 0]
        self.shape = (ny, nx)
        self.cells, self.index = np.unique(src, return_inverse=True)
        self.dst = dst
        total = np.bincount(dst, w, minlength=nx * ny)
        if total.size != nx * ny or total.min() <= 0:
            raise SystemExit("Pesos do ICON não cobrem a janela inteira")
        self.w = w / total[dst]

    def _sum(self, v: np.ndarray) -> np.ndarray:
        return np.bincount(self.dst, v * self.w, minlength=self.shape[0] * self.shape[1]).reshape(self.shape)

    def pick(self, values: np.ndarray) -> np.ndarray:
        if values.size != self.source_size:
            raise RuntimeError(f"Malha do ICON mudou: {values.size} pontos, esperado {self.source_size}")
        return values[self.cells][self.index]

    def __call__(self, values: np.ndarray, only: np.ndarray | None = None) -> np.ndarray:
        """Média pela área; com `only`, só das células marcadas (terra ou água). Sem nenhuma, NaN."""
        v = self.pick(values)
        if only is None:
            return self._sum(v)
        share = self._sum(only.astype("f8"))
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(share > 1e-6, self._sum(np.where(only, v, 0.0)) / share, np.nan)


def decode(data: bytes) -> np.ndarray:
    import eccodes as ec
    h = ec.codes_new_from_message(data)
    try:
        if ec.codes_get(h, "bitmapPresent"):
            raise RuntimeError("campo do ICON com falhas (bitmap)")
        return ec.codes_get_values(h)
    finally:
        ec.codes_release(h)


def load(url: str, param: str, grid: Regrid) -> np.ndarray:
    out = grid(decode(fetch(url)))
    lo, hi = VALID[param]
    if not np.isfinite(out).all() or out.min() < lo or out.max() > hi:
        raise RuntimeError(f"{param} fora da faixa ({out.min()} a {out.max()}): {url}")
    return out


def heights(run: dt.datetime, grid: Regrid, cache: Path, workers: int) -> np.ndarray:
    """Altura dos meios-níveis [k-1] para k = 1..121; não muda ao longo da rodada."""
    if cache.is_file():
        return np.load(cache)
    need = sorted({k for level in LEVELS for k in (level, level + 1)} | {HALF_LEVELS})
    out = np.full((HALF_LEVELS, *grid.shape), np.nan)
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for k, v in zip(need, pool.map(lambda k: load(level_url(run, 0, "HHL", k), "HHL", grid), need)):
            out[k - 1] = v
    np.save(cache, out)
    return out


def noah_water(layers: dict, values: dict) -> dict:
    """Água do solo (m3/m3) nas camadas do Noah: média ponderada pela espessura em comum."""
    out = {}
    for name, (a, b) in NOAH.items():
        parts = [(min(b, hi) - max(a, lo), values[k]) for k, (lo, hi) in layers.items() if min(b, hi) > max(a, lo)]
        out[f"SM{name}"] = sum(d * v for d, v in parts) / sum(d for d, _ in parts)
    return out


def noah_temperature(depths, values) -> dict:
    """Temperatura no meio de cada camada do Noah, interpolada na profundidade."""
    z, v = np.asarray(depths, float), np.stack(values)
    out = {}
    for name, (a, b) in NOAH.items():
        c = (a + b) / 2
        i = int(np.clip(np.searchsorted(z, c) - 1, 0, len(z) - 2))
        f = (c - z[i]) / (z[i + 1] - z[i])
        out[f"ST{name}"] = v[i] * (1 - f) + v[i + 1] * f
    return out


def soil(run, step, grid, land_cache: Path, workers: int):
    """Solo, máscara de terra e temperatura da pele do próprio ICON, sem misturar terra com mar."""
    if land_cache.is_file():
        land = np.load(land_cache)
    else:
        land = grid.pick(decode(fetch(surface_url(run, 0, "FR_LAND"))))
        np.save(land_cache, land)
    is_land = land >= 0.5
    mask = (grid._sum(land) >= 0.5).astype("f8")
    jobs = {("T_SO", k): soil_url(run, step, "T_SO", k) for k in SOIL_T}
    jobs.update({("W_SO", k): soil_url(run, step, "W_SO", k) for k in SOIL_W})
    jobs.update({(p, ""): surface_url(run, step, p) for p in ("T_G", "W_SNOW", "FR_ICE")})

    def one(item):
        (param, _), url = item
        raw = decode(fetch(url))
        lo, hi = VALID[param]
        v = grid.pick(raw)
        if not np.isfinite(v).all() or v.min() < lo or v.max() > hi:
            raise RuntimeError(f"{param} fora da faixa ({v.min()} a {v.max()}): {url}")
        return raw

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        got = dict(zip(jobs, pool.map(one, jobs.items())))

    def on_land(v, sea):
        g = grid(v, is_land)
        return np.where((mask > 0) & np.isfinite(g), g, sea)

    skin_sea = grid(got["T_G", ""], ~is_land)
    skin_all = grid(got["T_G", ""])
    yield "LANDSEA", SFC, mask
    yield "SKINTEMP", SFC, on_land(got["T_G", ""], np.where(np.isfinite(skin_sea), skin_sea, skin_all))
    yield "SNOW", SFC, on_land(got["W_SNOW", ""], 0.0)
    yield "SEAICE", SFC, np.where(mask > 0, 0.0, grid(got["FR_ICE", ""]))
    water = {k: on_land(got["W_SO", k] / (1000 * (hi - lo)), 0.0) for k, (lo, hi) in SOIL_W.items()}
    for name, v in noah_water(SOIL_W, water).items():
        yield name, SFC, v
    warm = [on_land(got["T_SO", k], skin_all) for k in SOIL_T]
    for name, v in noah_temperature([float(k) for k in SOIL_T], warm).items():
        yield name, SFC, v


def specific_humidity(t: np.ndarray, rh: np.ndarray, p: np.ndarray) -> np.ndarray:
    e = np.clip(rh, 0, 100) / 100 * 611.2 * np.exp(17.67 * (t - 273.15) / (t - 29.65))
    return 0.622 * e / (p - 0.378 * e)


def records(run, step, grid, hhl, workers):
    """(nome, nível, campo) na ordem em que vão para o arquivo."""
    jobs = {(p, k): level_url(run, step, p, k) for p in FIELDS for k in LEVELS}
    jobs.update({(p, 0): surface_url(run, step, p) for p in SURFACE})
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        done = {pool.submit(load, u, key[0], grid): key for key, u in jobs.items()}
        got = {}
        try:
            for f in concurrent.futures.as_completed(done):
                got[done[f]] = f.result()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    p = np.stack([got["P", k] for k in LEVELS])
    if not (np.diff(p, axis=0) < 0).all() or not (got["PS", 0] > p[0]).all():
        raise RuntimeError("Pressão do ICON não diminui com a altura; níveis trocados?")
    if p[-1].max() >= WRF_TOP:
        raise RuntimeError(f"O último nível do ICON ({p[-1].max():.0f} Pa) fica abaixo do topo do WRF ({WRF_TOP:.0f} Pa)")
    t2, ps = got["T_2M", 0], got["PS", 0]
    yield "TT", SFC, t2
    yield "UU", SFC, got["U_10M", 0]
    yield "VV", SFC, got["V_10M", 0]
    yield "SPECHUMD", SFC, specific_humidity(t2, got["RELHUM_2M", 0], ps)
    yield "PSFC", SFC, ps
    yield "PMSL", MSL, got["PMSL", 0]
    yield "SOILHGT", SFC, hhl[HALF_LEVELS - 1]
    for k in LEVELS:
        yield "GHT", float(k), (hhl[k - 1] + hhl[k]) / 2
        for param, name in FIELDS.items():
            v = got[param, k]
            yield name, float(k), np.maximum(v, 1e-9) if param == "QV" else v


def record(payload: bytes) -> bytes:
    size = struct.pack(">i", len(payload))
    return size + payload + size


def wps_field(name, level, values, valid, step, lon0, lat0, dlon, dlat) -> bytes:
    """Formato intermediário do WPS (versão 5, latitude/longitude regular)."""
    ny, nx = values.shape
    head = (valid.strftime("%Y-%m-%d_%H:%M:%S").ljust(24).encode() + struct.pack(">f", step)
            + b"DWD ICON".ljust(32) + name.ljust(9).encode() + UNITS[name].ljust(25).encode() + b"ICON nivel do modelo".ljust(46)
            + struct.pack(">fiii", level, nx, ny, 0))
    return (record(struct.pack(">i", 5)) + record(head)
            + record(b"SWCORNER" + struct.pack(">fffff", lat0, lon0, dlat, dlon, 6371.229))
            + record(struct.pack(">i", 0)) + record(values.astype(">f4").tobytes()))


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--date", required=True)
    a.add_argument("--cycle", required=True)
    a.add_argument("--step", required=True, type=int)
    a.add_argument("--weights", required=True, type=Path)
    a.add_argument("--grid", required=True, help="nx,ny,lon0,lat0,dlon,dlat")
    a.add_argument("--hhl-cache", required=True, type=Path)
    a.add_argument("--land-cache", required=True, type=Path)
    a.add_argument("--output", required=True, type=Path)
    a.add_argument("--workers", type=int, default=12)
    o = a.parse_args()
    nx, ny, lon0, lat0, dlon, dlat = (f(x) for f, x in zip((int, int, float, float, float, float), o.grid.split(",")))
    run = dt.datetime.strptime(o.date + o.cycle.zfill(2), "%Y%m%d%H")
    grid = Regrid(o.weights, nx, ny)
    hhl = heights(run, grid, o.hhl_cache, o.workers)
    valid, t0, n = run + dt.timedelta(hours=o.step), time.time(), 0
    part = o.output.with_name(o.output.name + ".part")
    with gzip.open(part, "wb", compresslevel=2) as f:
        # O solo vai primeiro: run_wrf_with_source.sh olha o começo do arquivo para saber se ele existe.
        for name, level, values in itertools.chain(soil(run, o.step, grid, o.land_cache, o.workers), records(run, o.step, grid, hhl, o.workers)):
            f.write(wps_field(name, level, values, valid, o.step, lon0, lat0, dlon, dlat))
            n += 1
    os.replace(part, o.output)
    print(f"ICON F{o.step:03d} válido {valid:%Y-%m-%d %H}Z: {len(LEVELS)} níveis do modelo, {n} campos, "
          f"{o.output.stat().st_size / 1e6:.1f} MB em {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
