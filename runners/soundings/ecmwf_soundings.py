#!/usr/bin/env python3
"""Sondagens ECMWF IFS (dados abertos, CC-BY-4.0) para o Skew-T click-to-point.

Baixa, horário a horário, só os campos necessários (13 níveis de pressão + superfície)
da rodada 00Z/12Z mais recente, recorta a América do Sul numa grade de 0,5° e grava
soundings.bin (formato sounding_pack, o mesmo dos WRF) + metadata.json.

Cada horário é apagado depois de lido: o disco do runner nunca guarda a rodada inteira.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sounding_pack import SoundingWriter  # noqa: E402

LEVELS = [1000, 925, 850, 700, 600, 500, 400, 300, 250, 200, 150, 100, 50]
PL_PARAMS = ["gh", "t", "q", "u", "v"]
SFC_PARAMS = ["sp", "2t", "2d", "10u", "10v"]
# América do Sul e oceano adjacente.
LAT_N, LAT_S, LON_W, LON_E = 15.0, -60.0, -95.0, -25.0
STEP_DEG = 0.5


def region_indices(lat0: float, lon0: float, dlat: float, dlon: float, nj: int, ni: int):
    """Índices (linhas, colunas) da grade global regular que caem na região, a cada STEP_DEG."""
    lats = lat0 + dlat * np.arange(nj)
    lons = lon0 + dlon * np.arange(ni)
    lons = ((lons + 180.0) % 360.0) - 180.0
    rows = [j for j in range(nj) if LAT_S - 1e-6 <= lats[j] <= LAT_N + 1e-6
            and round((LAT_N - lats[j]) / STEP_DEG, 6) % 1 == 0]
    cols = [i for i in range(ni) if LON_W - 1e-6 <= lons[i] <= LON_E + 1e-6
            and round((lons[i] - LON_W) / STEP_DEG, 6) % 1 == 0]
    rows = sorted(rows, key=lambda j: -lats[j])
    cols = sorted(cols, key=lambda i: lons[i])
    return np.asarray(rows), np.asarray(cols), lats[rows], lons[cols]


def dewpoint_c(q, p_hpa):
    q = np.maximum(np.asarray(q, dtype=np.float64), 1e-10)
    e = np.maximum(q * p_hpa / (0.622 + 0.378 * q), 1e-4)
    ln = np.log(e / 6.112)
    return 243.5 * ln / (17.67 - ln)


def surface_height(ps_hpa, gh_levels):
    """Altura da superfície interpolando gh em log(p) até a pressão de superfície."""
    p = np.asarray(LEVELS, dtype=np.float64)[:, None]
    lp = np.log(p)
    lps = np.log(np.asarray(ps_hpa, dtype=np.float64))[None, :]
    gh = np.asarray(gh_levels, dtype=np.float64)
    out = np.full(gh.shape[1], np.nan)
    for k in range(len(LEVELS) - 1):
        lower, upper = lp[k], lp[k + 1]          # lower = maior pressão
        inside = (lps[0] <= lower) & (lps[0] >= upper) & np.isnan(out)
        w = (lower - lps[0]) / (lower - upper)
        out = np.where(inside, gh[k] + w * (gh[k + 1] - gh[k]), out)
    below = np.isnan(out) & (lps[0] > lp[0])     # superfície abaixo de 1000 hPa: extrapola
    w = (lp[0] - lps[0]) / (lp[0] - lp[1])
    out = np.where(below, gh[0] + w * (gh[1] - gh[0]), out)
    return out


def build_hour(fields: dict) -> tuple[dict, dict]:
    """fields[(param, level)] -> array (n,) já recortado. Devolve (levels, surface) para o writer."""
    ps = fields[("sp", 0)] / 100.0
    n = ps.size
    levels = {k: np.full((len(LEVELS), n), np.nan) for k in ("p", "z", "t", "td", "u", "v")}
    for k, lev in enumerate(LEVELS):
        under = lev > ps + 0.5            # nível abaixo do terreno: some do perfil
        def put(name, value):
            levels[name][k] = np.where(under, np.nan, value)
        put("p", np.full(n, float(lev)))
        put("z", fields[("gh", lev)])
        put("t", fields[("t", lev)] - 273.15)
        put("td", dewpoint_c(fields[("q", lev)], float(lev)))
        put("u", fields[("u", lev)])
        put("v", fields[("v", lev)])
    gh_all = np.stack([fields[("gh", lev)] for lev in LEVELS])
    surface = {
        "ps": ps,
        "zs": surface_height(ps, gh_all),
        "t2": fields[("2t", 0)] - 273.15,
        "td2": fields[("2d", 0)] - 273.15,
        "u10": fields[("10u", 0)],
        "v10": fields[("10v", 0)],
    }
    return levels, surface


def decode(path: Path, cache: dict) -> dict:
    import eccodes

    fields = {}
    with path.open("rb") as stream:
        while True:
            gid = eccodes.codes_grib_new_from_file(stream)
            if gid is None:
                break
            try:
                short = eccodes.codes_get(gid, "shortName")
                level = int(eccodes.codes_get(gid, "level")) if eccodes.codes_get(gid, "typeOfLevel") == "isobaricInhPa" else 0
                if "rows" not in cache:
                    nj, ni = eccodes.codes_get(gid, "Nj"), eccodes.codes_get(gid, "Ni")
                    lat0 = eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees")
                    lon0 = eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees")
                    dlat = eccodes.codes_get(gid, "jDirectionIncrementInDegrees")
                    dlon = eccodes.codes_get(gid, "iDirectionIncrementInDegrees")
                    if eccodes.codes_get(gid, "jScansPositively") == 0:
                        dlat = -dlat
                    rows, cols, lats, lons = region_indices(lat0, lon0, dlat, dlon, nj, ni)
                    cache.update(rows=rows, cols=cols, nj=nj, ni=ni,
                                 lat=np.repeat(lats, cols.size), lon=np.tile(lons, rows.size))
                values = eccodes.codes_get_values(gid).reshape(cache["nj"], cache["ni"])
                fields[(short, level)] = values[np.ix_(cache["rows"], cache["cols"])].reshape(-1).astype(np.float64)
            finally:
                eccodes.codes_release(gid)
    return fields


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--max-step", type=int, default=int(os.environ.get("SOUNDINGS_MAX_STEP", "120")))
    ap.add_argument("--source", default=os.environ.get("ECMWF_OPENDATA_SOURCE", "aws"))
    ap.add_argument("--work-dir", default=os.environ.get("RUNNER_TEMP", "/tmp"))
    args = ap.parse_args()

    from ecmwf.opendata import Client

    client = Client(source=args.source)
    steps = list(range(0, args.max_step + 1, 3))
    run = client.latest(stream="oper", type="fc", step=steps[-1], levtype="pl", param="t")
    # Só 00Z/12Z publicam até 144 h; se a mais recente for 06/18Z, volta para a anterior.
    while run.hour not in (0, 12):
        run -= dt.timedelta(hours=6)
    print(f"ECMWF IFS {run:%Y-%m-%d %HZ}, passos 0-{steps[-1]} h ({len(steps)} horários)")

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(args.work_dir) / "ecmwf-soundings"
    work.mkdir(parents=True, exist_ok=True)
    cache: dict = {}
    writer = None
    for step in steps:
        target = work / f"f{step:03d}.grib2"
        for attempt in range(1, 5):
            try:
                common = dict(date=run.strftime("%Y%m%d"), time=run.hour, stream="oper", type="fc", step=step)
                client.retrieve(**common, levtype="pl", levelist=LEVELS, param=PL_PARAMS, target=str(target))
                fields = decode(target, cache)
                client.retrieve(**common, levtype="sfc", param=SFC_PARAMS, target=str(target))
                fields.update(decode(target, cache))
                break
            except Exception as exc:  # rede: tenta de novo com espera crescente
                if attempt == 4:
                    raise
                print(f"[f{step:03d}] tentativa {attempt} falhou: {exc}", file=sys.stderr)
                time.sleep(20 * attempt)
        target.unlink(missing_ok=True)
        missing = [k for k in [(p, l) for p in PL_PARAMS for l in LEVELS] + [(p, 0) for p in SFC_PARAMS] if k not in fields]
        if missing:
            raise RuntimeError(f"f{step:03d}: campos ausentes {missing[:6]}")
        if writer is None:
            writer = SoundingWriter(out / "soundings.bin", cache["lat"], cache["lon"], len(LEVELS), len(steps), {
                "product": "sondagens-ecmwf-ifs", "model": "ECMWF IFS 0,25°", "modelKey": "ecmwf_ifs",
                "source": "ECMWF Open Data (CC-BY-4.0)", "initTime": f"{run:%Y-%m-%dT%H:00:00Z}",
                "grid": {"type": "latlon", "step": STEP_DEG, "north": LAT_N, "south": LAT_S, "west": LON_W, "east": LON_E,
                         "nlat": int(cache["rows"].size), "nlon": int(cache["cols"].size)},
            })
        levels, surface = build_hour(fields)
        valid = run + dt.timedelta(hours=step)
        writer.add_hour(step, f"{valid:%Y-%m-%dT%H:%M:%SZ}", levels, surface)
        print(f"f{step:03d} ok")
    info = writer.close()
    meta = {
        "product": "sondagens-ecmwf-ifs", "model": "ECMWF IFS 0,25°", "modelKey": "ecmwf_ifs",
        "initTime": f"{run:%Y-%m-%dT%H:00:00Z}", "source": "ECMWF Open Data (CC-BY-4.0)",
        "soundings": {"file": "soundings.bin", "format": "sideral-sounding-v1", "npoints": info["npoints"],
                      "nlev": info["nlev"], "hours": info["hours"], "bytes": info["bytes"], "gridStepDeg": STEP_DEG},
        "levelsHpa": LEVELS,
    }
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"soundings.bin {info['bytes'] / 1e6:.1f} MB, {info['npoints']} pontos, {len(info['hours'])} horários")


if __name__ == "__main__":
    main()
