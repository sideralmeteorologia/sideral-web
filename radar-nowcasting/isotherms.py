#!/usr/bin/env python3
"""Isotermas de 0 °C e -20 °C por radar a partir das sondagens ECMWF IFS da Sideral.

Lê o arquivo SND1 publicado pelo workflow "SIDERAL | Sondagens ECMWF IFS"
(branch raw sideral-data-sondagens-ecmwf-ifs-latest) com requisições HTTP por faixa
de bytes: só o cabeçalho, a tabela de pontos e o registro do ponto mais próximo de
cada radar são baixados. As alturas saem em km acima do nível do mar (o campo z
do SND1 é geopotencial em metros MSL).
"""
from __future__ import annotations

import gzip
import json
import struct
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

import numpy as np

MANIFEST_URL = ("https://raw.githubusercontent.com/sideralmeteorologia/sideral-web/"
                "sideral-data-sondagens-ecmwf-ifs-latest/manifest.json")
USER_AGENT = "SideralMeteorologia-RadarProducts/1.0"
MAX_POINT_DISTANCE_DEG = 0.5
MAX_HOUR_GAP_H = 3.0


def _get(url: str, start: int | None = None, end: int | None = None, timeout: int = 60) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if start is not None:
        headers["Range"] = f"bytes={start}-{end}"
    with urlopen(Request(url, headers=headers), timeout=timeout) as response:
        return response.read()


class PartedFile:
    """Arquivo dividido em partes (como o publicador grava no raw), lido por faixa."""

    def __init__(self, parts: list[tuple[str, int]], fetch=_get):
        self.parts = parts
        self.fetch = fetch
        self.starts = np.cumsum([0] + [size for _, size in parts])

    def read(self, offset: int, length: int) -> bytes:
        out = bytearray()
        end = offset + length
        for i, (url, size) in enumerate(self.parts):
            a, b = int(self.starts[i]), int(self.starts[i + 1])
            if b <= offset or a >= end:
                continue
            lo, hi = max(offset, a) - a, min(end, b) - a - 1
            out += self.fetch(url, lo, hi)
        if len(out) != length:
            raise IOError(f"leitura curta: {len(out)} de {length} bytes")
        return bytes(out)


class Soundings:
    def __init__(self, source: PartedFile, meta: dict):
        self.src = source
        self.meta = meta
        head = source.read(0, 8)
        if head[:4] != b"SND1":
            raise ValueError("arquivo não é SND1")
        hlen = struct.unpack("<I", head[4:8])[0]
        self.header = json.loads(source.read(8, hlen).decode("utf-8"))
        pre = 8 + hlen
        pre += (-pre) % 4
        n = self.header["npoints"]
        table = source.read(pre, 8 * n + 4 * (n + 1))
        self.lat = np.frombuffer(table, "<f4", n, 0).astype(float)
        self.lon = np.frombuffer(table, "<f4", n, 4 * n).astype(float)
        self.offsets = np.frombuffer(table, "<u4", n + 1, 8 * n).astype(np.int64)
        self.nlev = self.header["nlev"]
        self.sfc = self.header["sfcVars"]
        self.lev = self.header["levelVars"]
        self.scales = self.header["scales"]
        self.missing = self.header["missing"]
        init = meta.get("initTime") or self.header.get("initTime")
        self.valid = [datetime.fromisoformat(v.replace("Z", "+00:00")) for v in self.header["validTimes"]] \
            if self.header.get("validTimes") else \
            [datetime.fromisoformat(init.replace("Z", "+00:00")) + timedelta(hours=h) for h in self.header["hours"]]

    @classmethod
    def from_manifest(cls, url: str = MANIFEST_URL, fetch=_get):
        manifest = json.loads(fetch(url).decode("utf-8"))
        files = {f["path"]: f for f in manifest["files"]}
        snd = files["soundings.bin"]
        parts = [(p["url"], int(p["size"])) for p in sorted(snd["parts"], key=lambda p: p["part"])]
        meta = {}
        if "metadata.json" in files:
            meta = json.loads(fetch(files["metadata.json"]["parts"][0]["url"]).decode("utf-8"))
        return cls(PartedFile(parts, fetch), meta)

    def nearest(self, lat: float, lon: float) -> int:
        d = (self.lat - lat) ** 2 + ((self.lon - lon) * np.cos(np.radians(lat))) ** 2
        p = int(np.argmin(d))
        if np.sqrt(d[p]) > MAX_POINT_DISTANCE_DEG:
            raise ValueError(f"sem ponto de sondagem perto de {lat:.2f}, {lon:.2f}")
        return p

    def record(self, p: int) -> np.ndarray:
        a, b = int(self.offsets[p]), int(self.offsets[p + 1])
        raw = np.frombuffer(gzip.decompress(self.src.read(a, b - a)), "<i2")
        nf = len(self.sfc) + len(self.lev) * self.nlev
        diff = raw.reshape(-1, nf).astype(np.int32)
        out = np.empty_like(diff)
        miss = self.missing
        for t in range(diff.shape[0]):
            cur = diff[t].copy()
            if t:
                prev = out[t - 1]
                use = (diff[t] != miss) & (prev != miss)
                cur[use] = prev[use] + diff[t][use]
            out[t] = cur
        return out

    def profile(self, lat: float, lon: float, when: datetime):
        """(z_m, t_c, hora válida) no ponto e horário mais próximos."""
        p = self.nearest(lat, lon)
        gaps = [abs((v - when).total_seconds()) / 3600 for v in self.valid]
        h = int(np.argmin(gaps))
        if gaps[h] > MAX_HOUR_GAP_H:
            raise ValueError(f"sondagem mais próxima está a {gaps[h]:.1f} h do scan")
        rec = self.record(p)[h]
        base = len(self.sfc)
        def var(name):
            j = self.lev.index(name)
            v = rec[base + j * self.nlev: base + (j + 1) * self.nlev].astype(float)
            v[v == self.missing] = np.nan
            return v / self.scales[name]
        return var("z"), var("t"), self.valid[h], (float(self.lat[p]), float(self.lon[p]))


def isotherm_heights_km(z_m, t_c) -> tuple[float, float]:
    """Alturas (km MSL) de 0 °C e -20 °C, interpolando em z.

    0 °C: o cruzamento mais alto (acima dele o perfil fica abaixo de zero).
    -20 °C: o primeiro cruzamento subindo.
    """
    ok = np.isfinite(z_m) & np.isfinite(t_c)
    z, t = np.asarray(z_m)[ok], np.asarray(t_c)[ok]
    order = np.argsort(z)
    z, t = z[order], t[order]
    if len(z) < 3:
        raise ValueError("perfil curto demais")

    def crossings(level):
        out = []
        for i in range(len(z) - 1):
            a, b = t[i] - level, t[i + 1] - level
            if a == 0:
                out.append(z[i])
            elif a * b < 0:
                out.append(z[i] + (z[i + 1] - z[i]) * a / (a - b))
        return out

    c0 = crossings(0.0)
    h0 = c0[-1] if c0 else (z[0] if t[0] <= 0 else None)
    c20 = [c for c in crossings(-20.0) if h0 is None or c > h0]
    h20 = c20[0] if c20 else None
    if h0 is None or h20 is None:
        raise ValueError("perfil sem os cruzamentos de 0 °C e -20 °C")
    return round(h0 / 1000.0, 3), round(h20 / 1000.0, 3)


_CACHE: dict = {}


def isotherms_for(lat: float, lon: float, when: datetime) -> tuple[tuple[float, float], dict]:
    """((h0_km, h20_km), metadados) para o radar; a sondagem é lida uma vez por execução."""
    if "snd" not in _CACHE:
        _CACHE["snd"] = Soundings.from_manifest()
    snd = _CACHE["snd"]
    z, t, valid, point = snd.profile(lat, lon, when.astimezone(timezone.utc))
    h0, h20 = isotherm_heights_km(z, t)
    return (h0, h20), {"source": "ECMWF IFS 0,25° (sondagens Sideral)",
                       "initTime": snd.meta.get("initTime"), "validTime": valid.strftime("%Y-%m-%dT%H:%MZ"),
                       "point": point, "reference": "km MSL"}
