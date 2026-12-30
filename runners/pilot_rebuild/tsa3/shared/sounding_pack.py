#!/usr/bin/env python3
"""Arquivo de sondagens por ponto (SND1) para Skew-T click-to-point no navegador.

Um arquivo por rodada, com todos os horários. Cada ponto da grade reduzida é um
registro gzip independente, e um índice no começo do arquivo diz onde cada um
começa. O site busca só o cabeçalho (uma vez) e os bytes do ponto clicado
(requisição HTTP com faixa de bytes), sem baixar o arquivo inteiro.

Layout (little-endian):
    "SND1" | u32 tamanho do JSON | JSON do cabeçalho | preenchimento até múltiplo de 4
    float32 lat[n] | float32 lon[n] | u32 offset[n + 1]   (offsets absolutos no arquivo)
    registros: gzip( int16[horas][campos] ), campos = sfc (len(SFC_VARS)) + níveis (len(LEVEL_VARS) * nlev)

Valores inteiros = round(valor * escala); MISSING = -32768.
"""
from __future__ import annotations

import gzip
import json
import struct
from pathlib import Path

import numpy as np

MAGIC = b"SND1"
MISSING = -32768
# omega: velocidade vertical em Pa/s (negativo = subida). Opcional: quem não tiver o campo
# deixa a coluna como MISSING e o site simplesmente não desenha o perfil de ômega.
LEVEL_VARS = ("p", "z", "t", "td", "u", "v", "omega")  # hPa, m (MSL), °C, °C, m/s, m/s, Pa/s
SFC_VARS = ("ps", "zs", "t2", "td2", "u10", "v10")  # hPa, m, °C, °C, m/s, m/s
SCALES = {"p": 10, "z": 1, "t": 10, "td": 10, "u": 10, "v": 10, "omega": 100,
          "ps": 10, "zs": 1, "t2": 10, "td2": 10, "u10": 10, "v10": 10}
TD_FLOOR_C = -120.0


def quantize(values, scale: float) -> np.ndarray:
    v = np.atleast_1d(np.asarray(values, dtype=np.float64)) * scale
    bad = ~np.isfinite(v)
    out = np.clip(np.rint(np.where(bad, 0, v)), -32767, 32767).astype(np.int16)
    out[bad] = MISSING
    return out


class SoundingWriter:
    """Acumula os horários em disco (memmap) e escreve o arquivo final por ponto.

    levels: dict var -> array (nlev, npoints); surface: dict var -> array (npoints,).
    """

    def __init__(self, path: str | Path, lat, lon, nlev: int, nhours_max: int, meta: dict):
        self.path = Path(path)
        self.lat = np.asarray(lat, dtype=np.float32).reshape(-1)
        self.lon = np.asarray(lon, dtype=np.float32).reshape(-1)
        self.n = self.lat.size
        self.nlev = int(nlev)
        self.nfields = len(SFC_VARS) + len(LEVEL_VARS) * self.nlev
        self.meta = dict(meta)
        self.hours: list[int] = []
        self.valid_times: list[str] = []
        self._tmp = self.path.with_suffix(".tmp-hours")
        self._buf = np.memmap(self._tmp, dtype=np.int16, mode="w+", shape=(nhours_max, self.n, self.nfields))

    def add_hour(self, hour: int, valid_time: str, levels: dict, surface: dict) -> None:
        h = len(self.hours)
        if h >= self._buf.shape[0]:
            raise RuntimeError("mais horários do que o previsto")
        block = np.full((self.n, self.nfields), MISSING, dtype=np.int16)
        for i, name in enumerate(SFC_VARS):
            if surface.get(name) is not None:
                block[:, i] = quantize(np.asarray(surface[name]).reshape(-1), SCALES[name])
        base = len(SFC_VARS)
        for j, name in enumerate(LEVEL_VARS):
            arr = levels.get(name)
            if arr is None:
                continue
            arr = np.asarray(arr, dtype=np.float64).reshape(self.nlev, -1)
            if name == "td":
                arr = np.maximum(arr, TD_FLOOR_C)
            block[:, base + j * self.nlev: base + (j + 1) * self.nlev] = quantize(arr, SCALES[name]).T
        self._buf[h] = block
        self.hours.append(int(hour))
        self.valid_times.append(str(valid_time))

    def close(self) -> dict:
        nh = len(self.hours)
        if not nh:
            raise RuntimeError("nenhum horário para escrever")
        order = np.argsort(self.hours, kind="stable")
        header = {
            "schema": "sideral-sounding-v1",
            **self.meta,
            "npoints": int(self.n),
            "nlev": self.nlev,
            "hours": [self.hours[i] for i in order],
            "validTimes": [self.valid_times[i] for i in order],
            "levelVars": list(LEVEL_VARS),
            "sfcVars": list(SFC_VARS),
            "scales": SCALES,
            "missing": MISSING,
            "record": "gzip(int16le[hours][sfcVars + levelVars*nlev])",
        }
        head = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        pre = MAGIC + struct.pack("<I", len(head)) + head
        pre += b"\0" * ((-len(pre)) % 4)
        table_start = len(pre) + 8 * self.n
        data_start = table_start + 4 * (self.n + 1)
        offsets = np.zeros(self.n + 1, dtype=np.uint64)
        tmp_out = self.path.with_suffix(".tmp-records")
        pos = data_start
        with tmp_out.open("wb") as records:
            for p in range(self.n):
                rec = np.ascontiguousarray(self._buf[:, p, :][order])
                # Diferença entre horários consecutivos: perfis vizinhos no tempo se parecem.
                cur = rec.astype(np.int32)
                diff = cur.copy()
                prev_ok = rec[:-1] != MISSING
                diff[1:] = np.where(prev_ok, cur[1:] - cur[:-1], cur[1:])
                missing = rec == MISSING
                diff = np.where(missing, MISSING, np.clip(diff, -32767, 32767)).astype("<i2")
                blob = gzip.compress(diff.tobytes(), compresslevel=9, mtime=0)
                offsets[p] = pos
                records.write(blob)
                pos += len(blob)
            offsets[self.n] = pos
        if pos >= 2 ** 32:
            raise RuntimeError("arquivo de sondagens passou de 4 GB")
        with self.path.open("wb") as out:
            out.write(pre)
            out.write(self.lat.astype("<f4").tobytes())
            out.write(self.lon.astype("<f4").tobytes())
            out.write(offsets.astype("<u4").tobytes())
            with tmp_out.open("rb") as records:
                while True:
                    chunk = records.read(8 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
        tmp_out.unlink(missing_ok=True)
        del self._buf
        self._tmp.unlink(missing_ok=True)
        return {"path": str(self.path), "bytes": pos, "npoints": int(self.n), "hours": header["hours"], "nlev": self.nlev}


def read_point(path: str | Path, index: int) -> tuple[dict, np.ndarray]:
    """Leitura de referência (testes): devolve cabeçalho e int16[horas][campos] já desfeito o delta."""
    raw = Path(path).read_bytes()
    assert raw[:4] == MAGIC
    hlen = struct.unpack("<I", raw[4:8])[0]
    header = json.loads(raw[8:8 + hlen])
    start = 8 + hlen + ((-(8 + hlen)) % 4)
    n = header["npoints"]
    table = np.frombuffer(raw, dtype="<u4", count=n + 1, offset=start + 8 * n)
    blob = raw[table[index]:table[index + 1]]
    nfields = len(header["sfcVars"]) + len(header["levelVars"]) * header["nlev"]
    diff = np.frombuffer(gzip.decompress(blob), dtype="<i2").reshape(-1, nfields).astype(np.int32)
    out = diff.copy()
    for h in range(1, out.shape[0]):
        ok = diff[h] != MISSING
        out[h] = np.where(ok & (out[h - 1] != MISSING), out[h - 1] + diff[h], diff[h])
    return header, out


def wrf_stride(dx_m: float, target_km: float = 12.0) -> int:
    return max(2, int(round(target_km * 1000.0 / float(dx_m))))
