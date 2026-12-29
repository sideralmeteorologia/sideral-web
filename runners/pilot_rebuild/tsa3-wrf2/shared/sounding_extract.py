#!/usr/bin/env python3
"""Perfil vertical reduzido de um WRFOUT para o arquivo de sondagens por ponto.

Cada segmento grava soundings/<horário>.npz (int16 quantizado, não é publicado);
o passo de merge junta todos os horários em soundings.bin (sounding_pack.py).
Nada aqui pode derrubar a rodada: quem chama trata qualquer exceção.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

from extract_wrf_severe_core import G, K, td as dewpoint_k
from sounding_pack import LEVEL_VARS, SCALES, SFC_VARS, TD_FLOOR_C, quantize, wrf_stride

EPS = 0.622


def _field(ds, name, required=True):
    if name not in ds.variables:
        if required:
            raise RuntimeError(f"variável WRF ausente para a sondagem: {name}")
        return None
    raw = np.ma.asarray(ds.variables[name][:])
    if np.ma.isMaskedArray(raw):
        raw = raw.filled(np.nan)
    arr = np.asarray(raw, dtype=np.float32)
    if ds.variables[name].dimensions and ds.variables[name].dimensions[0].lower() == "time":
        arr = arr[0]
    return arr


def _valid_time(ds) -> str:
    times = ds.variables.get("Times")
    if times is None:
        return ""
    raw = np.asarray(times[:])
    chars = raw[0] if raw.ndim == 2 else raw
    return "".join(v.decode() if isinstance(v, bytes) else str(v) for v in chars).replace("_", "T") + "Z"


def extract(wrfout: str | Path, stride: int) -> dict:
    """Perfis nos pontos [::stride, ::stride] da grade de massa, todos os níveis nativos."""
    s = int(stride)
    with Dataset(wrfout) as ds:
        lat = _field(ds, "XLAT")[::s, ::s]
        lon = _field(ds, "XLONG")[::s, ::s]
        pres = (_field(ds, "P") + _field(ds, "PB"))[:, ::s, ::s]
        theta = (_field(ds, "T") + np.float32(300.0))[:, ::s, ::s]
        qv = np.maximum(_field(ds, "QVAPOR")[:, ::s, ::s], 1e-10)
        ph = _field(ds, "PH") + _field(ds, "PHB")
        z = (0.5 * (ph[:-1] + ph[1:]) / np.float32(G))[:, ::s, ::s]
        del ph
        u_st = _field(ds, "U")
        v_st = _field(ds, "V")
        u = (0.5 * (u_st[:, :, :-1] + u_st[:, :, 1:]))[:, ::s, ::s]
        v = (0.5 * (v_st[:, :-1, :] + v_st[:, 1:, :]))[:, ::s, ::s]
        del u_st, v_st
        w_st = _field(ds, "W", False)
        w = (0.5 * (w_st[:-1] + w_st[1:]))[:, ::s, ::s] if w_st is not None else None
        del w_st
        hgt = _field(ds, "HGT")[::s, ::s]
        u10 = _field(ds, "U10")[::s, ::s]
        v10 = _field(ds, "V10")[::s, ::s]
        t2 = _field(ds, "T2", False)
        q2 = _field(ds, "Q2", False)
        psfc = _field(ds, "PSFC", False)
        cosa = _field(ds, "COSALPHA", False)
        sina = _field(ds, "SINALPHA", False)
        valid = _valid_time(ds)
    if cosa is not None and sina is not None:
        cosa, sina = cosa[::s, ::s], sina[::s, ::s]
        u, v = u * cosa - v * sina, v * cosa + u * sina
        u10, v10 = u10 * cosa - v10 * sina, v10 * cosa + u10 * sina
    temp_k = theta * np.power(np.maximum(pres, 1.0) / 100000.0, K)
    td_k = dewpoint_k(qv, pres)
    surface = {"zs": hgt, "u10": u10, "v10": v10}
    if psfc is not None:
        surface["ps"] = psfc[::s, ::s] / 100.0
    if t2 is not None:
        surface["t2"] = t2[::s, ::s] - 273.15
    if t2 is not None and q2 is not None and psfc is not None:
        q = np.maximum(q2[::s, ::s], 1e-10)
        e = np.maximum(q * (psfc[::s, ::s] / 100.0) / (EPS + q), 0.01)
        surface["td2"] = 243.5 * np.log(e / 6.112) / (17.67 - np.log(e / 6.112))
    nz = pres.shape[0]
    omega = None
    if w is not None and w.shape == pres.shape:
        # ω = −ρ g w, com ρ = p / (Rd Tv): Pa/s, negativo quando o ar sobe.
        tv = temp_k * (1.0 + 0.61 * qv)
        omega = (-(pres / (287.04 * tv)) * np.float32(G) * w).reshape(nz, -1)
    levels = {
        "p": (pres / 100.0).reshape(nz, -1),
        "z": z.reshape(nz, -1),
        "t": (temp_k - 273.15).reshape(nz, -1),
        "td": np.maximum(np.asarray(td_k) - 273.15, TD_FLOOR_C).reshape(nz, -1),
        "u": u.reshape(nz, -1),
        "v": v.reshape(nz, -1),
    }
    if omega is not None:
        levels["omega"] = omega
    return {"lat": lat.reshape(-1), "lon": lon.reshape(-1), "levels": levels,
            "surface": {k: np.asarray(v).reshape(-1) for k, v in surface.items()},
            "validTime": valid, "stride": s, "shape": list(lat.shape)}


def write_hour(wrfout: str | Path, output_dir: str | Path, stride: int | None = None) -> Path:
    """Grava soundings/<horário>.npz (int16) para o merge juntar depois."""
    if stride is None:
        stride = wrf_stride(float(os.environ.get("WRF_DX_METERS", "4000")),
                            float(os.environ.get("WRF_SOUNDING_TARGET_KM", "12")))
    data = extract(wrfout, stride)
    out = Path(output_dir) / "soundings"
    out.mkdir(parents=True, exist_ok=True)
    stamp = data["validTime"].replace("-", "").replace(":", "") or Path(wrfout).name
    arrays = {f"lv_{k}": quantize(v, SCALES[k]) for k, v in data["levels"].items()}
    arrays.update({f"sf_{k}": quantize(v, SCALES[k]) for k, v in data["surface"].items()})
    path = out / f"{stamp}.npz"
    np.savez_compressed(path, lat=data["lat"].astype(np.float32), lon=data["lon"].astype(np.float32),
                        valid_time=np.asarray(data["validTime"]), stride=np.asarray(data["stride"]),
                        shape=np.asarray(data["shape"]), **arrays)
    return path


def build_file(hour_files: list[Path], output: Path, meta: dict, p_top_hpa: float = 95.0) -> dict:
    """Junta os horários (um .npz por horário) em soundings.bin."""
    from datetime import datetime
    from sounding_pack import SoundingWriter

    by_time = {}
    for f in hour_files:
        with np.load(f) as z:
            by_time.setdefault(str(z["valid_time"]), f)
    times = sorted(by_time)
    if not times:
        raise RuntimeError("nenhum horário de sondagem")
    first = datetime.strptime(times[0], "%Y-%m-%dT%H:%M:%SZ")
    with np.load(by_time[times[0]]) as z0:
        lat, lon = z0["lat"], z0["lon"]
        stride = int(z0["stride"])
        shape = [int(x) for x in z0["shape"]]
    # Níveis: até o primeiro com pressão mediana abaixo do topo, o mínimo entre horários
    # (o eta é fixo, mas evita depender de um único horário).
    nlev = None
    for t in times:
        with np.load(by_time[t]) as z:
            p = z["lv_p"].astype(np.float64) / SCALES["p"]
        med = np.nanmedian(np.where(p == -32768 / SCALES["p"], np.nan, p), axis=1)
        below = np.nonzero(med < p_top_hpa)[0]
        k = int(below[0]) + 1 if below.size else p.shape[0]
        nlev = k if nlev is None else min(nlev, k)
    writer = SoundingWriter(output, lat, lon, nlev, len(times),
                            {**meta, "grid": {"type": "wrf-thinned", "stride": stride, "shape": shape},
                             "initTime": times[0]})
    for t in times:
        with np.load(by_time[t]) as z:
            if z["lat"].shape != lat.shape:
                raise RuntimeError(f"grade da sondagem mudou em {t}")
            hour = int(round((datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ") - first).total_seconds() / 3600))
            levels = {}
            for k in LEVEL_VARS:
                if f"lv_{k}" not in z.files:      # horários gravados antes do campo existir (ex.: ômega)
                    continue
                a = z[f"lv_{k}"][:nlev].astype(np.float64)
                levels[k] = np.where(a == -32768, np.nan, a / SCALES[k])
            surface = {}
            for k in SFC_VARS:
                if f"sf_{k}" in z.files:
                    a = z[f"sf_{k}"].astype(np.float64)
                    surface[k] = np.where(a == -32768, np.nan, a / SCALES[k])
        writer.add_hour(hour, t, levels, surface)
    return writer.close()
