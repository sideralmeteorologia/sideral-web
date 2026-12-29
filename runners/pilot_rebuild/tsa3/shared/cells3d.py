#!/usr/bin/env python3
"""Volume 3D das tempestades de um WRFOUT, para o visualizador de células do site.

Cada horário vira cells3d/<horário>.bin ("C3D1"): refletividade, movimento vertical,
vorticidade vertical, nuvem e graupel/granizo em níveis regulares de 0 a 18 km acima do
mar, em blocos de TILE x TILE colunas. Só os blocos com tempestade (e os vizinhos) têm
conteúdo, então um horário pesa poucos MB e o navegador baixa só a região da célula.

Formato (little-endian):
  0   "C3D1"
  4   uint32  tamanho do JSON (com espaços até múltiplo de 4)
  8   JSON    {time, nx, ny, nz, dz, tile, tnx, tny, dx, vars:[[nome, tipo, escala]], cells:[...],
               geo:{n, w, h, lat:[], lon:[]}   posição (milésimos de grau) a cada n colunas, e na última
               ov:{n, w, h, b}}                composto em blocos de n x n colunas (base64, dBZ inteiro)
  ..  uint32  [tny*tnx + 1] posição de cada bloco a partir do fim do cabeçalho (igual = vazio)
  ..  blocos zlib: para cada variável, uint8 [nz][h][w] em diferença ao longo de x
      (h, w menores que TILE na borda); depois int16 [h][w] do relevo em metros.
Tipos: "lin" valor = b*escala (0 = nada); "sgn" valor = (b-128)*escala;
       "sqr" valor = (b*escala)^2.

Nada aqui pode derrubar a rodada: quem chama trata qualquer exceção.
"""
from __future__ import annotations

import base64
import json
import sys
import zlib
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

G = 9.81
TILE = 16
DZ = 500.0
NZ = 37                    # 0 a 18 km
MIN_DBZ = 20.0             # bloco entra se tiver eco composto a partir daqui
VARS = [["dbz", "lin", 1 / 3], ["w", "sgn", .5], ["vor", "sgn", .25], ["nuv", "sqr", .01], ["gra", "sqr", .015]]


def _field(ds, *names):
    for name in names:
        if name not in ds.variables:
            continue
        var = ds.variables[name]
        raw = np.ma.asarray(var[:])
        arr = np.asarray(raw.filled(np.nan) if np.ma.isMaskedArray(raw) else raw, dtype=np.float32)
        return arr[0] if var.dimensions and var.dimensions[0].lower() == "time" else arr
    return None


def _need(ds, *names):
    arr = _field(ds, *names)
    if arr is None:
        raise RuntimeError(f"variável WRF ausente para o volume 3D: {names[0]}")
    return arr


def _time(ds) -> str:
    raw = np.asarray(ds.variables["Times"][:])
    chars = raw[0] if raw.ndim == 2 else raw
    return "".join(v.decode() if isinstance(v, bytes) else str(v) for v in chars).replace("_", "T") + "Z"


def _to_levels(z: np.ndarray, fields: dict[str, np.ndarray], levels: np.ndarray) -> dict[str, np.ndarray]:
    """Interpolação linear em altura; abaixo do primeiro nível do modelo repete o valor dele."""
    nz = z.shape[0]
    out = {k: np.empty((len(levels),) + z.shape[1:], np.float32) for k in fields}
    j, i = np.indices(z.shape[1:])
    for n, h in enumerate(levels):
        up = np.clip((z < h).sum(axis=0), 1, nz - 1)
        z0, z1 = z[up - 1, j, i], z[up, j, i]
        f = np.clip((h - z0) / np.maximum(z1 - z0, 1.0), 0.0, 1.0)
        above = h > z[-1]
        for k, a in fields.items():
            v = a[up - 1, j, i] * (1 - f) + a[up, j, i] * f
            v[above] = 0.0
            out[k][n] = v
    return out


def _quantize(kind: str, scale: float, v: np.ndarray) -> np.ndarray:
    v = np.nan_to_num(v, nan=0.0)
    if kind == "sgn":
        return np.clip(np.rint(v / scale) + 128, 0, 255).astype(np.uint8)
    if kind == "sqr":
        v = np.sqrt(np.maximum(v, 0.0))
    return np.clip(np.rint(v / scale), 0, 255).astype(np.uint8)


def _cells(dbz: np.ndarray, vol: dict[str, np.ndarray], levels: np.ndarray, lat, lon, dx_km: float) -> list[dict]:
    """Principais células do horário (máximos do composto, a pelo menos ~25 km uns dos outros)."""
    comp = dbz.max(axis=0)
    r = max(2, int(round(25 / dx_km)))
    left, out = comp.copy(), []
    while len(out) < 40:
        k = int(np.argmax(left))
        y, x = divmod(k, comp.shape[1])
        if left[y, x] < 40:
            break
        ys, xs = slice(max(0, y - r), y + r + 1), slice(max(0, x - r), x + r + 1)
        left[ys, xs] = -99
        near = dbz[:, ys, xs]
        top = np.nonzero((near >= 18).any(axis=(1, 2)))[0]
        w, vor = vol["w"][:, ys, xs], vol["vor"][:, ys, xs]
        up = np.maximum(w, 0)
        rot = vor * (up > 5)
        rm = float(rot.ravel()[np.argmax(np.abs(rot))])
        out.append({"lat": round(float(lat[y, x]), 3), "lon": round(float(lon[y, x]), 3), "dbz": int(round(float(comp[y, x]))),
                    "topo": round(float(levels[top[-1]]) / 1000, 1) if top.size else 0, "w": int(round(float(up.max()))),
                    "desc": int(round(float(w.min()))), "rot": round(rm, 1), "gra": round(float(vol["gra"][:, ys, xs].max()), 1)})
    return out


def _geo(lat: np.ndarray, lon: np.ndarray) -> dict:
    """Pontos de controle: o navegador interpola entre eles para ir de coluna a latitude/longitude."""
    ys, xs = (np.unique(np.r_[np.arange(0, n, TILE), n - 1]) for n in lat.shape)
    pick = lambda a: np.rint(a[np.ix_(ys, xs)] * 1000).astype(int).ravel().tolist()
    return {"n": TILE, "w": len(xs), "h": len(ys), "lat": pick(lat), "lon": pick(lon)}


def _overview(comp: np.ndarray, dx_km: float) -> dict:
    n = max(1, int(round(16 / dx_km)))
    ny, nx = comp.shape
    h, w = -(-ny // n), -(-nx // n)
    pad = np.zeros((h * n, w * n), np.float32)
    pad[:ny, :nx] = np.clip(np.nan_to_num(comp), 0, 90)
    grid = pad.reshape(h, n, w, n).max(axis=(1, 3)).astype(np.uint8)
    return {"n": n, "w": w, "h": h, "b": base64.b64encode(grid.tobytes()).decode("ascii")}


def extract(path: str | Path, dbz: np.ndarray | None = None) -> bytes:
    with Dataset(path) as ds:
        lat, lon = _need(ds, "XLAT"), _need(ds, "XLONG")
        ph = _need(ds, "PH", "PH_2") + _need(ds, "PHB")
        z = 0.5 * (ph[:-1] + ph[1:]) / np.float32(G)
        del ph
        dbz = _need(ds, "REFL_10CM") if dbz is None else dbz
        w = _need(ds, "W", "W_2")
        w = 0.5 * (w[:-1] + w[1:])
        u, v = _need(ds, "U", "U_2"), _need(ds, "V", "V_2")
        u, v = 0.5 * (u[:, :, :-1] + u[:, :, 1:]), 0.5 * (v[:, :-1] + v[:, 1:])
        dx, dy = float(ds.DX), float(ds.DY)
        m = _field(ds, "MAPFAC_M", "MAPFAC_MX")
        m = np.ones_like(lat) if m is None else m
        vor = (np.gradient(v, dx, axis=2) - np.gradient(u, dy, axis=1)) * m * 1000.0      # 10^-3 s^-1
        del u, v
        cloud = sum((a for a in (_field(ds, n) for n in ("QCLOUD", "QICE", "QSNOW")) if a is not None), np.zeros_like(z)) * 1000.0
        ice = sum((a for a in (_field(ds, n) for n in ("QGRAUP", "QHAIL")) if a is not None), np.zeros_like(z)) * 1000.0
        hgt = _need(ds, "HGT")
        stamp = _time(ds)

    levels = np.arange(NZ, dtype=np.float32) * DZ
    ny, nx = lat.shape
    tny, tnx = -(-ny // TILE), -(-nx // TILE)
    comp = np.nanmax(dbz, axis=0)
    hot = np.zeros((tny, tnx), bool)
    for ty in range(tny):
        for tx in range(tnx):
            hot[ty, tx] = comp[ty * TILE:(ty + 1) * TILE, tx * TILE:(tx + 1) * TILE].max() >= MIN_DBZ
    grown = np.zeros((tny + 2, tnx + 2), bool)
    for a in (0, 1, 2):
        for b in (0, 1, 2):
            grown[a:a + tny, b:b + tnx] |= hot
    keep = grown[1:-1, 1:-1]

    vol = _to_levels(z, {"dbz": dbz, "w": w, "vor": vor, "nuv": cloud, "gra": ice}, levels)
    vol["dbz"][vol["dbz"] < 5] = 0
    packed = [_quantize(kind, scale, vol[name]) for name, kind, scale in VARS]
    packed[2][packed[3] == 0] = 128            # rotação só interessa dentro da nuvem (e comprime muito melhor)
    terrain = np.clip(np.rint(hgt), -400, 8000).astype("<i2")
    offs, blobs = [0], []
    for ty in range(tny):
        for tx in range(tnx):
            if keep[ty, tx]:
                ys, xs = slice(ty * TILE, min(ny, (ty + 1) * TILE)), slice(tx * TILE, min(nx, (tx + 1) * TILE))
                parts = []
                for a in packed:
                    s = a[:, ys, xs]
                    d = s.copy()
                    d[:, :, 1:] = s[:, :, 1:] - s[:, :, :-1]          # módulo 256
                    parts.append(d.tobytes())
                blobs.append(zlib.compress(b"".join(parts) + terrain[ys, xs].tobytes(), 6))
                offs.append(offs[-1] + len(blobs[-1]))
            else:
                offs.append(offs[-1])
    head = {"time": stamp, "nx": nx, "ny": ny, "nz": NZ, "dz": DZ, "tile": TILE, "tnx": tnx, "tny": tny, "dx": dx,
            "vars": VARS, "cells": _cells(vol["dbz"], vol, levels, lat, lon, dx / 1000), "geo": _geo(lat, lon), "ov": _overview(comp, dx / 1000)}
    hb = json.dumps(head, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    hb += b" " * (-len(hb) % 4)
    return b"C3D1" + len(hb).to_bytes(4, "little") + hb + np.asarray(offs, "<u4").tobytes() + b"".join(blobs)


def write_hour(path: str | Path, out: str | Path, name: str) -> Path:
    data = extract(path)
    target = Path(out) / "cells3d" / f"{name}.bin"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    print(f"[celulas3d] {target.name}: {len(data) / 1e6:.2f} MB")
    return target


def read_file(data: bytes) -> tuple[dict, dict[str, np.ndarray], np.ndarray]:
    """Volume completo (referência do que o navegador faz; usado nos testes)."""
    if data[:4] != b"C3D1":
        raise ValueError("formato")
    n = int.from_bytes(data[4:8], "little")
    head = json.loads(data[8:8 + n])
    at, nt = 8 + n, head["tny"] * head["tnx"]
    offs = np.frombuffer(data, "<u4", nt + 1, at)
    at += 4 * (nt + 1)
    nz, ny, nx, t = head["nz"], head["ny"], head["nx"], head["tile"]
    raw = {v[0]: np.full((nz, ny, nx), 128 if v[1] == "sgn" else 0, np.uint8) for v in head["vars"]}
    terrain = np.full((ny, nx), -9999, np.int16)
    for k in range(nt):
        if offs[k + 1] == offs[k]:
            continue
        ty, tx = divmod(k, head["tnx"])
        h, w = min(t, ny - ty * t), min(t, nx - tx * t)
        buf = zlib.decompress(data[at + offs[k]:at + offs[k + 1]])
        size = nz * h * w
        for q, v in enumerate(head["vars"]):
            d = np.frombuffer(buf, np.uint8, size, q * size).reshape(nz, h, w)
            raw[v[0]][:, ty * t:ty * t + h, tx * t:tx * t + w] = np.cumsum(d, axis=2, dtype=np.uint8)
        terrain[ty * t:ty * t + h, tx * t:tx * t + w] = np.frombuffer(buf, "<i2", h * w, len(head["vars"]) * size).reshape(h, w)
    out = {}
    for name, kind, scale in head["vars"]:
        b = raw[name].astype(np.float32)
        out[name] = (b - 128) * scale if kind == "sgn" else (b * scale) ** 2 if kind == "sqr" else b * scale
    return head, out, terrain


if __name__ == "__main__":
    write_hour(sys.argv[1], sys.argv[2], sys.argv[3])
