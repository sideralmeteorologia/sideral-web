#!/usr/bin/env python3
"""ECMWF IFS (dados abertos, 0,25 grau) como fonte atmosférica do TSA.

`select` escolhe a rodada do IFS (mesma interface do select_icon_run.py) e `step` grava um
passo no formato intermediário do WPS, com o mesmo nome e o mesmo conteúdo que o caminho do
ICON produz (icon_fNNN.wps.gz): assim cache, checkpoint, restart e WPS não mudam.

Atmosfera nos níveis de pressão publicados (1000 a 50 hPa); superfície: 2 m, 10 m, pressão na
superfície e ao nível do mar e o terreno do próprio IFS. Solo e máscara terra/mar continuam do GFS,
como no caminho do ICON, para que a comparação entre as fontes isole só a atmosfera.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import struct
import sys
import time
from pathlib import Path

import numpy as np

MIRRORS = {
    "google": "https://storage.googleapis.com/ecmwf-open-data",
    "azure": "https://ai4edataeuwest.blob.core.windows.net/ecmwf",
    "ecmwf": "https://data.ecmwf.int/forecasts",
    "aws": "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com",
}
ORDER = os.environ.get("ECMWF_OPENDATA_SOURCE", "google,azure,ecmwf,aws").split(",")
UA = "SideralMeteorologia-WRF/3.0"
LEVELS_HPA = [1000, 925, 850, 700, 600, 500, 400, 300, 250, 200, 150, 100, 50]   # topo do WRF: 50 hPa
PL = {"gh": "GHT", "t": "TT", "u": "UU", "v": "VV", "q": "SPECHUMD"}
SFC = ("2t", "2d", "10u", "10v", "sp", "msl")   # o terreno (z) só vem no passo 0
UNITS = {"TT": "K", "UU": "m s-1", "VV": "m s-1", "SPECHUMD": "kg kg-1", "GHT": "m",
         "PSFC": "Pa", "PMSL": "Pa", "SOILHGT": "m"}
SFC_LEVEL, MSL_LEVEL = 200100.0, 201300.0
G = 9.80665
VALID = {"gh": (-1000, 25000), "t": (150, 340), "u": (-200, 200), "v": (-200, 200), "q": (-1e-4, 0.05),
         "2t": (180, 340), "2d": (150, 320), "10u": (-120, 120), "10v": (-120, 120), "sp": (40000, 112000),
         "msl": (85000, 112000), "z": (-5000, 90000)}
MERGE_GAP = 512 * 1024


def stream(run: dt.datetime) -> str:
    return "oper" if run.hour in (0, 12) else "scda"


def step_name(run: dt.datetime, step: int) -> str:
    s = stream(run)
    return f"{run:%Y%m%d}/{run:%H}z/ifs/0p25/{s}/{run:%Y%m%d%H}0000-{step}h-{s}-fc"


class Client:
    def __init__(self) -> None:
        import requests
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA

    def get(self, url: str, rng: tuple[int, int] | None = None, timeout=(15, 120)) -> bytes:
        h = {"Range": f"bytes={rng[0]}-{rng[1] - 1}"} if rng else {}
        r = self.s.get(url, headers=h, timeout=timeout)
        if r.status_code not in (200, 206):
            raise RuntimeError(f"HTTP {r.status_code}: {url}")
        return r.content

    def exists(self, url: str) -> bool:
        try:
            return self.s.head(url, timeout=(15, 30)).status_code == 200
        except Exception:
            return False


def wanted(index: list[dict], pl: bool = True, sfc: tuple = SFC) -> list[dict]:
    levels = {str(x) for x in LEVELS_HPA}
    out = []
    for e in index:
        p, lt = str(e.get("param")), str(e.get("levtype"))
        if pl and lt == "pl" and p in PL and str(e.get("levelist")) in levels:
            out.append(e)
        elif lt == "sfc" and p in sfc:
            out.append(e)
    need = (len(PL) * len(LEVELS_HPA) if pl else 0) + len(sfc)
    if len(out) != need:
        raise RuntimeError(f"índice do IFS com {len(out)}/{need} campos")
    return out


def ranges(entries: list[dict]) -> list[tuple[int, int]]:
    spans = sorted((int(e["_offset"]), int(e["_offset"]) + int(e["_length"])) for e in entries)
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a - merged[-1][1] <= MERGE_GAP:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def download(client: Client, run: dt.datetime, step: int, pl: bool = True, sfc: tuple = SFC) -> list[bytes]:
    name, errors = step_name(run, step), []
    for mirror in [m for m in ORDER if m in MIRRORS]:
        base = MIRRORS[mirror]
        for attempt in range(1, 4):
            try:
                index = [json.loads(l) for l in client.get(f"{base}/{name}.index").decode().splitlines() if l.strip()]
                entries = wanted(index, pl, sfc)
                chunks = [(a, client.get(f"{base}/{name}.grib2", (a, b))) for a, b in ranges(entries)]
                msgs = []
                for e in entries:
                    off, n = int(e["_offset"]), int(e["_length"])
                    for a, data in chunks:
                        if a <= off and off + n <= a + len(data):
                            m = data[off - a: off - a + n]
                            if m[:4] != b"GRIB" or m[-4:] != b"7777":
                                raise RuntimeError("mensagem GRIB incompleta")
                            msgs.append(m)
                            break
                    else:
                        raise RuntimeError("campo fora das faixas baixadas")
                print(f"IFS F{step:03d}: {len(msgs)} campos do espelho {mirror}", flush=True)
                return msgs
            except Exception as exc:
                errors.append(f"{mirror}#{attempt}: {exc}")
                time.sleep(4 * attempt)
    raise RuntimeError(f"IFS F{step:03d}: nenhum espelho respondeu ({'; '.join(errors[-4:])})")


class Window:
    """Recorte exato da grade de 0,25 grau (sem interpolar), linhas do sul para o norte."""

    def __init__(self, nx: int, ny: int, lon0: float, lat0: float, d: float):
        self.nx, self.ny, self.lon0, self.lat0, self.d = nx, ny, lon0, lat0, d
        self.idx = None

    def __call__(self, h) -> np.ndarray:
        import eccodes as ec
        if self.idx is None:
            if ec.codes_get(h, "gridType") != "regular_ll":
                raise RuntimeError("grade do IFS não é regular_ll")
            ni, nj = ec.codes_get(h, "Ni"), ec.codes_get(h, "Nj")
            la1, lo1 = ec.codes_get_double(h, "latitudeOfFirstGridPointInDegrees"), ec.codes_get_double(h, "longitudeOfFirstGridPointInDegrees")
            di, dj = ec.codes_get_double(h, "iDirectionIncrementInDegrees"), ec.codes_get_double(h, "jDirectionIncrementInDegrees")
            if abs(di - self.d) > 1e-6 or abs(dj - self.d) > 1e-6 or ec.codes_get(h, "jScansPositively") or ec.codes_get(h, "iScansNegatively"):
                raise RuntimeError(f"grade do IFS inesperada: di={di} dj={dj}")
            lats = la1 - dj * np.arange(nj)
            lons = (lo1 + di * np.arange(ni) + 180.0) % 360.0 - 180.0
            want_lat = self.lat0 + self.d * np.arange(self.ny)
            want_lon = ((self.lon0 + self.d * np.arange(self.nx)) + 180.0) % 360.0 - 180.0
            rows = [int(np.argmin(np.abs(lats - y))) for y in want_lat]
            cols = [int(np.argmin(np.abs(lons - x))) for x in want_lon]
            if max(abs(lats[rows] - want_lat)) > 1e-4 or max(abs(lons[cols] - want_lon)) > 1e-4:
                raise RuntimeError("janela do TSA fora dos pontos da grade do IFS")
            self.shape, self.idx = (nj, ni), np.ix_(rows, cols)
        if ec.codes_get(h, "bitmapPresent"):
            raise RuntimeError("campo do IFS com falhas (bitmap)")
        return ec.codes_get_values(h).reshape(self.shape)[self.idx].astype("f8")


def decode(msgs: list[bytes], win: Window, check: bool = True) -> dict[tuple[str, int], np.ndarray]:
    import eccodes as ec
    got = {}
    for m in msgs:
        h = ec.codes_new_from_message(m)
        try:
            p = ec.codes_get(h, "shortName")
            lev = int(ec.codes_get(h, "level")) if ec.codes_get(h, "typeOfLevel") == "isobaricInhPa" else 0
            key = ("q" if p == "q" else p, lev)
            v = win(h)
        finally:
            ec.codes_release(h)
        lo, hi = VALID[key[0]]
        if not np.isfinite(v).all() or v.min() < lo or v.max() > hi:
            raise RuntimeError(f"IFS {key} fora da faixa ({v.min()} a {v.max()})")
        got[key] = v
    if not check:
        return got
    missing = [(p, l) for p in PL for l in LEVELS_HPA if (p, l) not in got] + [(p, 0) for p in SFC if (p, 0) not in got]
    if missing:
        raise RuntimeError(f"IFS sem os campos {missing}")
    return got


def specific_humidity(td: np.ndarray, p: np.ndarray) -> np.ndarray:
    e = 611.2 * np.exp(17.67 * (td - 273.15) / (td - 29.65))
    return 0.622 * e / (p - 0.378 * e)


def records(got):
    ps = got["sp", 0]
    yield "TT", SFC_LEVEL, got["2t", 0]
    yield "UU", SFC_LEVEL, got["10u", 0]
    yield "VV", SFC_LEVEL, got["10v", 0]
    yield "SPECHUMD", SFC_LEVEL, specific_humidity(got["2d", 0], ps)
    yield "PSFC", SFC_LEVEL, ps
    yield "PMSL", MSL_LEVEL, got["msl", 0]
    yield "SOILHGT", SFC_LEVEL, got["z", 0] / G
    gh = np.stack([got["gh", l] for l in LEVELS_HPA])
    if not (np.diff(gh, axis=0) > 0).all():
        raise RuntimeError("altura geopotencial do IFS não cresce com a altura")
    for lev in LEVELS_HPA:
        for p, name in PL.items():
            v = got[p, lev]
            yield name, float(lev * 100), np.maximum(v, 1e-9) if p == "q" else v


def record(payload: bytes) -> bytes:
    n = struct.pack(">i", len(payload))
    return n + payload + n


def wps_field(name, level, values, valid, step, lon0, lat0, d) -> bytes:
    ny, nx = values.shape
    head = (valid.strftime("%Y-%m-%d_%H:%M:%S").ljust(24).encode() + struct.pack(">f", step)
            + b"ECMWF IFS".ljust(32) + name.ljust(9).encode() + UNITS[name].ljust(25).encode()
            + b"IFS nivel de pressao".ljust(46) + struct.pack(">fiii", level, nx, ny, 0))
    return (record(struct.pack(">i", 5)) + record(head)
            + record(b"SWCORNER" + struct.pack(">fffff", lat0, lon0, d, d, 6371.229))
            + record(struct.pack(">i", 0)) + record(values.astype(">f4").tobytes()))


def cmd_step(o) -> None:
    nx, ny, lon0, lat0, d = (f(x) for f, x in zip((int, int, float, float, float), o.grid.split(",")))
    run = dt.datetime.strptime(o.date + o.cycle.zfill(2), "%Y%m%d%H")
    t0 = time.time()
    client, win = Client(), Window(nx, ny, lon0, lat0, d)
    got = decode(download(client, run, o.step), win)
    # Terreno do IFS: só o passo 0 publica z na superfície; guardado uma vez por rodada.
    if o.terrain_cache.is_file():
        got["z", 0] = np.load(o.terrain_cache)
    else:
        got["z", 0] = decode(download(client, run, 0, pl=False, sfc=("z",)), win, check=False)["z", 0]
        np.save(o.terrain_cache, got["z", 0])
    valid, n = run + dt.timedelta(hours=o.step), 0
    part = o.output.with_name(o.output.name + ".part")
    with gzip.open(part, "wb", compresslevel=2) as f:
        for name, level, values in records(got):
            f.write(wps_field(name, level, values, valid, o.step, lon0, lat0, d))
            n += 1
    os.replace(part, o.output)
    print(f"IFS F{o.step:03d} válido {valid:%Y-%m-%d %H}Z: {len(LEVELS_HPA)} níveis de pressão, {n} campos, "
          f"{o.output.stat().st_size / 1e6:.1f} MB em {time.time() - t0:.0f}s", flush=True)


def complete(client: Client, run: dt.datetime, start: int, end: int) -> bool:
    last = 90 if stream(run) == "scda" else 144
    if end > last:
        return False
    for step in range(start, end + 1, 3):
        if not any(client.exists(f"{MIRRORS[m]}/{step_name(run, step)}.index") for m in ORDER if m in MIRRORS):
            return False
    return True


def cmd_select(o) -> None:
    client = Client()
    if o.date and o.cycle:
        first = dt.datetime.strptime(o.date + o.cycle.zfill(2), "%Y%m%d%H")
        candidates = [first] + ([first - dt.timedelta(hours=6 * k) for k in range(1, 5)] if o.allow_fallback else [])
    else:
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        base = now.replace(hour=(now.hour // 6) * 6, minute=0, second=0, microsecond=0)
        candidates = [base - dt.timedelta(hours=6 * k) for k in range(0, 5)]
    for run in candidates:
        if complete(client, run, o.start_hour, o.end_hour):
            print(f"IFS: rodada completa {run:%Y%m%d %H}Z ({stream(run)}) para F{o.start_hour}-F{o.end_hour}", flush=True)
            out = Path(o.output)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(out.suffix + ".tmp")
            tmp.write_text(f"RUN_DATE={run:%Y%m%d}\nRUN_CYCLE={run:%H}\nSOURCE_MODEL=icon\nATMOS_SOURCE=ecmwf\n", encoding="utf-8")
            tmp.replace(out)
            return
        print(f"IFS: rodada {run:%Y%m%d %H}Z ainda incompleta para F{o.start_hour}-F{o.end_hour}", flush=True)
    if o.date and o.cycle and not o.allow_fallback:
        raise SystemExit(f"Rodada IFS fixada {o.date}{o.cycle} incompleta; não será trocada silenciosamente")
    raise SystemExit("Nenhuma rodada IFS completa nos ciclos testados")


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    sub = a.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--start-hour", type=int, required=True)
    s.add_argument("--end-hour", type=int, required=True)
    s.add_argument("--date")
    s.add_argument("--cycle")
    s.add_argument("--allow-fallback", action="store_true")
    s.add_argument("--output", required=True)
    t = sub.add_parser("step")
    t.add_argument("--date", required=True)
    t.add_argument("--cycle", required=True)
    t.add_argument("--step", type=int, required=True)
    t.add_argument("--grid", required=True, help="nx,ny,lon0,lat0,dgrau")
    t.add_argument("--terrain-cache", type=Path, required=True)
    t.add_argument("--output", type=Path, required=True)
    o = a.parse_args()
    try:
        (cmd_select if o.cmd == "select" else cmd_step)(o)
    except RuntimeError as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    sys.exit(main())
