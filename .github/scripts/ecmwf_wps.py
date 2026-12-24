#!/usr/bin/env python3
"""ECMWF IFS aberto em 0,1 grau (~9 km) no formato intermediário do WPS, um arquivo por passo."""
import argparse
import datetime as dt
import gzip
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runners/pilot_rebuild/sudeste4/icon"))
import icon_model_levels as M

BASE = "https://data.ecmwf.int/forecasts"
LEVELS = [1000, 925, 850, 700, 600, 500, 400, 300, 250, 200, 150, 100, 50, 10]
PL = {"t": "TT", "u": "UU", "v": "VV", "q": "SPECHUMD", "gh": "GHT"}
SOIL = {"1": (0.0, 0.07), "2": (0.07, 0.28), "3": (0.28, 1.00), "4": (1.00, 2.89)}
G, R = 9.80665, 287.05


def get(url, **kw):
    for i in range(6):
        try:
            r = requests.get(url, headers={"User-Agent": M.UA, **kw}, timeout=(20, 180))
            if r.status_code in (200, 206):
                return r
            erro = f"HTTP {r.status_code}"
        except requests.RequestException as exc:
            erro = type(exc).__name__
        time.sleep(5 * (i + 1))
    raise SystemExit(f"ECMWF falhou: {url}: {erro}")


def step_fields(run, step, nx, ny, lon0, lat0):
    root = f"{BASE}/{run:%Y%m%d}/{run:%H}z/ifs/0p1/oper/{run:%Y%m%d%H}0000-{step}h-oper-fc"
    jobs = []
    for kind in ("pl", "sfc"):
        for line in get(f"{root}-{kind}.index").text.splitlines():
            q = json.loads(line)
            p, lev = q["param"], q.get("levelist")
            if (kind == "pl" and p in PL and int(lev) in LEVELS) or (kind == "sfc" and p in ("2t", "2d", "10u", "10v", "sp", "msl", "skt", "lsm", "sd", "sot", "vsw")):
                jobs.append((p, lev, f"{root}-{kind}.grib2", q["_offset"], q["_length"]))
    i0, j0 = round((lon0 + 180) * 10), round((90 - lat0) * 10)

    def one(j):
        import eccodes as ec
        p, lev, url, off, size = j
        h = ec.codes_new_from_message(get(url, Range=f"bytes={off}-{off + size - 1}").content)
        geo = [ec.codes_get(h, k) for k in ("Ni", "Nj", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees")]
        if geo != [3600, 1801, 90.0, 180.0]:
            raise SystemExit(f"Grade do ECMWF mudou: {geo}")
        a = ec.codes_get_values(h).reshape(1801, 3600)
        return (p, lev), a[j0 - ny + 1:j0 + 1, i0:i0 + nx][::-1].copy()   # do sul para o norte

    with ThreadPoolExecutor(10) as pool:
        got = dict(pool.map(one, jobs))
    faltam = [(p, str(l)) for p in PL for l in LEVELS if (p, str(l)) not in got]
    if faltam:
        raise SystemExit(f"ECMWF F{step} sem {faltam[:5]}")
    return got


def terrain(sp, t2, gh, levels):
    """Altura em que a pressão vale sp: o ECMWF aberto não traz o terreno em todos os passos."""
    lp, z = np.log(np.array(levels) * 100.0), np.stack([gh[l] for l in levels])
    x = np.log(sp)
    out = z[0] - R * t2 / G * (x - lp[0])
    for k in range(len(levels) - 1):
        inside = (x <= lp[k]) & (x > lp[k + 1])
        out = np.where(inside, z[k] + (z[k + 1] - z[k]) * (lp[k] - x) / (lp[k] - lp[k + 1]), out)
    return out


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--run", required=True)
    a.add_argument("--end", type=int, required=True)
    a.add_argument("--window", required=True, help="nx,ny,lon0,lat0")
    a.add_argument("--output", type=Path, required=True)
    o = a.parse_args()
    run = dt.datetime.strptime(o.run, "%Y%m%d%H")
    nx, ny, lon0, lat0 = (f(v) for f, v in zip((int, int, float, float), o.window.split(",")))
    o.output.mkdir(parents=True, exist_ok=True)
    M.UNITS.setdefault("GHT", "m")
    for step in range(0, o.end + 1, 3):
        g = step_fields(run, step, nx, ny, lon0, lat0)
        s = {k[0]: v for k, v in g.items() if k[1] is None}
        td = s["2d"]
        e = 611.2 * np.exp(17.67 * (td - 273.15) / (td - 29.65))
        land = (s["lsm"] >= 0.5).astype("f8")
        out = [("LANDSEA", M.SFC, land), ("SKINTEMP", M.SFC, s["skt"]), ("SNOW", M.SFC, s["sd"] * 1000), ("SEAICE", M.SFC, land * 0)]
        out += [(n, M.SFC, v) for n, v in M.noah_water(SOIL, {k: g["vsw", k] for k in SOIL}).items()]
        out += [(n, M.SFC, v) for n, v in M.noah_temperature([sum(b) / 2 for b in SOIL.values()], [g["sot", k] for k in SOIL]).items()]
        hgt = terrain(s["sp"], s["2t"], {l: g["gh", str(l)] for l in LEVELS}, LEVELS)
        out += [("TT", M.SFC, s["2t"]), ("UU", M.SFC, s["10u"]), ("VV", M.SFC, s["10v"]), ("SPECHUMD", M.SFC, 0.622 * e / (s["sp"] - 0.378 * e)),
                ("PSFC", M.SFC, s["sp"]), ("PMSL", M.MSL, s["msl"]), ("SOILHGT", M.SFC, hgt)]
        for l in LEVELS:
            for p, n in PL.items():
                v = g[p, str(l)]
                out.append((n, l * 100.0, np.maximum(v, 1e-9) if p == "q" else v))
        valid = run + dt.timedelta(hours=step)
        with gzip.open(o.output / f"icon_f{step:03d}.wps.gz", "wb", compresslevel=2) as f:
            for n, l, v in out:
                f.write(M.wps_field(n, l, v, valid, step, lon0, lat0, 0.1, 0.1))
        print(f"RES ECMWF F{step:03d} {len(out)} campos; terreno {hgt.min():.0f} a {hgt.max():.0f} m; água do solo 0-10 cm na terra {out[4][2][land > 0].mean():.3f}", flush=True)


if __name__ == "__main__":
    main()
