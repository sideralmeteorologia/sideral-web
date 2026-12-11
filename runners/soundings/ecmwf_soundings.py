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
OPTIONAL_PL = ["w"]          # ω (Pa/s): entra no perfil quando o índice traz; a falta dele não derruba a rodada
SFC_PARAMS = ["sp", "2t", "2d", "10u", "10v"]
# América do Sul e oceano adjacente.
LAT_N, LAT_S, LON_W, LON_E = 15.0, -60.0, -95.0, -25.0
STEP_DEG = 0.5


# ECMWF: Brasil e vizinhança a 0,25° (mesmo recorte dos mapas de alta resolução).
ECMWF_BOX = {"north": 7.0, "south": -36.0, "west": -76.0, "east": -32.0}
ECMWF_STEP = 0.25


def region_indices(lat0: float, lon0: float, dlat: float, dlon: float, nj: int, ni: int, box: dict | None = None,
                   step: float | None = None):
    """Índices (linhas, colunas) da grade global regular que caem na região, a cada STEP_DEG."""
    box = box or {"north": LAT_N, "south": LAT_S, "west": LON_W, "east": LON_E}
    step = step or STEP_DEG
    lats = lat0 + dlat * np.arange(nj)
    lons = lon0 + dlon * np.arange(ni)
    lons = ((lons + 180.0) % 360.0) - 180.0
    rows = [j for j in range(nj) if box["south"] - 1e-6 <= lats[j] <= box["north"] + 1e-6
            and round((box["north"] - lats[j]) / step, 6) % 1 == 0]
    cols = [i for i in range(ni) if box["west"] - 1e-6 <= lons[i] <= box["east"] + 1e-6
            and round((lons[i] - box["west"]) / step, 6) % 1 == 0]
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
    levels = {k: np.full((len(LEVELS), n), np.nan) for k in ("p", "z", "t", "td", "u", "v", "omega")}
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
        if ("w", lev) in fields:
            put("omega", fields[("w", lev)])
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


def _grid_cache(gid, cache: dict) -> None:
    import eccodes

    if "rows" in cache:
        return
    nj, ni = eccodes.codes_get(gid, "Nj"), eccodes.codes_get(gid, "Ni")
    lat0 = eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees")
    lon0 = eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees")
    dlat = eccodes.codes_get(gid, "jDirectionIncrementInDegrees")
    dlon = eccodes.codes_get(gid, "iDirectionIncrementInDegrees")
    if eccodes.codes_get(gid, "jScansPositively") == 0:
        dlat = -dlat
    rows, cols, lats, lons = region_indices(lat0, lon0, dlat, dlon, nj, ni, cache.get("box"), cache.get("step"))
    cache.update(rows=rows, cols=cols, nj=nj, ni=ni, lat=np.repeat(lats, cols.size), lon=np.tile(lons, rows.size))


def decode_in_order(path: Path, cache: dict) -> list[np.ndarray]:
    """Valores recortados de cada mensagem GRIB, na ordem do arquivo (grade lat/lon regular)."""
    import eccodes

    out = []
    with path.open("rb") as stream:
        while True:
            gid = eccodes.codes_grib_new_from_file(stream)
            if gid is None:
                break
            try:
                _grid_cache(gid, cache)
                values = eccodes.codes_get_values(gid).reshape(cache["nj"], cache["ni"])
                out.append(values[np.ix_(cache["rows"], cache["cols"])].reshape(-1).astype(np.float64))
            finally:
                eccodes.codes_release(gid)
    return out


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
                    rows, cols, lats, lons = region_indices(lat0, lon0, dlat, dlon, nj, ni, cache.get("box"), cache.get("step"))
                    cache.update(rows=rows, cols=cols, nj=nj, ni=ni,
                                 lat=np.repeat(lats, cols.size), lon=np.tile(lons, rows.size))
                values = eccodes.codes_get_values(gid).reshape(cache["nj"], cache["ni"])
                fields[(short, level)] = values[np.ix_(cache["rows"], cache["cols"])].reshape(-1).astype(np.float64)
            finally:
                eccodes.codes_release(gid)
    return fields


# Espelhos oficiais do ECMWF Open Data, na ordem de tentativa. O S3 da AWS responde
# 503 (SlowDown) a muitos pedidos de faixa pequenos; por isso fica por último.
MIRRORS = {
    "azure": "https://ai4edataeuwest.blob.core.windows.net/ecmwf",
    "google": "https://storage.googleapis.com/ecmwf-open-data",
    "ecmwf": "https://data.ecmwf.int/forecasts",
    "aws": "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com",
}
USER_AGENT = "SideralMeteorologia-Sondagens/1.0 (+https://github.com/sideralmeteorologia/sideral-web)"
MERGE_GAP = 512 * 1024  # junta faixas separadas por até 512 KB num único pedido


def step_name(run: dt.datetime, step: int) -> str:
    return f"{run:%Y%m%d}/{run:%H}z/ifs/0p25/oper/{run:%Y%m%d%H}0000-{step}h-oper-fc"


def parse_index(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def wanted_entries(index: list[dict]) -> list[dict]:
    """Campos do índice que o perfil usa (níveis de pressão + superfície)."""
    levels = {str(l) for l in LEVELS}
    chosen = []
    for e in index:
        param, levtype = str(e.get("param")), str(e.get("levtype"))
        if levtype == "pl" and (param in PL_PARAMS or param in OPTIONAL_PL) and str(e.get("levelist")) in levels:
            chosen.append(e)
        elif levtype == "sfc" and param in SFC_PARAMS:
            chosen.append(e)
    return chosen


def merge_ranges(entries: list[dict], gap: int = MERGE_GAP) -> list[tuple[int, int]]:
    """Faixas [início, fim) cobrindo todos os campos, unindo as próximas."""
    spans = sorted((int(e["_offset"]), int(e["_offset"]) + int(e["_length"])) for e in entries)
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a - merged[-1][1] <= gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def extract_messages(chunks: list[tuple[int, bytes]], entries: list[dict]) -> bytes:
    """Recorta de cada faixa baixada só as mensagens GRIB pedidas, em ordem."""
    out = []
    for e in sorted(entries, key=lambda x: int(x["_offset"])):
        off, length = int(e["_offset"]), int(e["_length"])
        for start, data in chunks:
            if start <= off and off + length <= start + len(data):
                out.append(data[off - start: off - start + length])
                break
        else:
            raise RuntimeError(f"campo fora das faixas baixadas: {e.get('param')} {e.get('levelist')}")
    return b"".join(out)


class Downloader:
    def __init__(self, order: list[str]):
        import requests

        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.order = [m for m in order if m in MIRRORS]
        self.bad: set[str] = set()

    def _get(self, url: str, headers: dict | None = None, timeout=(10, 90)) -> bytes:
        response = self.session.get(url, headers=headers or {}, timeout=timeout)
        if response.status_code not in (200, 206):
            raise RuntimeError(f"HTTP {response.status_code}")
        return response.content

    def fetch_step(self, run: dt.datetime, step: int) -> bytes:
        name = step_name(run, step)
        errors = []
        for mirror in [m for m in self.order if m not in self.bad] + [m for m in self.order if m in self.bad]:
            base = MIRRORS[mirror]
            for attempt in range(1, 4):
                try:
                    index = parse_index(self._get(f"{base}/{name}.index", timeout=(10, 30)).decode("utf-8"))
                    entries = wanted_entries(index)
                    need = len(PL_PARAMS) * len(LEVELS) + len(SFC_PARAMS)
                    if len(entries) < need:
                        raise RuntimeError(f"índice com {len(entries)}/{need} campos")
                    chunks = []
                    for a, b in merge_ranges(entries):
                        data = self._get(f"{base}/{name}.grib2", headers={"Range": f"bytes={a}-{b - 1}"})
                        if len(data) != b - a:
                            raise RuntimeError("faixa incompleta")
                        chunks.append((a, data))
                    return extract_messages(chunks, entries)
                except Exception as exc:
                    errors.append(f"{mirror}#{attempt}: {exc}")
                    time.sleep(3 * attempt)
            self.bad.add(mirror)
            print(f"[f{step:03d}] espelho {mirror} falhou; tentando o próximo", file=sys.stderr)
        raise RuntimeError(f"f{step:03d}: nenhum espelho respondeu ({'; '.join(errors[-4:])})")

    def latest_run(self, last_step: int) -> dt.datetime:
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        run = now.replace(minute=0, second=0, microsecond=0, hour=12 if now.hour >= 12 else 0)
        for _ in range(6):
            for mirror in self.order:
                try:
                    self._get(f"{MIRRORS[mirror]}/{step_name(run, last_step)}.index", timeout=(10, 30))
                    return run
                except Exception:
                    continue
            run -= dt.timedelta(hours=12)
        raise RuntimeError("nenhuma rodada 00Z/12Z completa encontrada nos espelhos")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--max-step", type=int, default=int(os.environ.get("SOUNDINGS_MAX_STEP", "120")))
    ap.add_argument("--source", default=os.environ.get("ECMWF_OPENDATA_SOURCE", "azure,google,ecmwf,aws"))
    ap.add_argument("--work-dir", default=os.environ.get("RUNNER_TEMP", "/tmp"))
    args = ap.parse_args()

    order = [m.strip() for m in args.source.split(",") if m.strip()] or list(MIRRORS)
    dl = Downloader(order)
    steps = list(range(0, args.max_step + 1, 3))
    run = dl.latest_run(steps[-1])
    print(f"ECMWF IFS {run:%Y-%m-%d %HZ}, passos 0-{steps[-1]} h ({len(steps)} horários), espelhos {order}")

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(args.work_dir) / "ecmwf-soundings"
    work.mkdir(parents=True, exist_ok=True)
    cache: dict = {"box": ECMWF_BOX, "step": ECMWF_STEP}
    writer = None
    for step in steps:
        t0 = time.time()
        target = work / f"f{step:03d}.grib2"
        target.write_bytes(dl.fetch_step(run, step))
        size = target.stat().st_size
        fields = decode(target, cache)
        target.unlink(missing_ok=True)
        missing = [k for k in [(p, l) for p in PL_PARAMS for l in LEVELS] + [(p, 0) for p in SFC_PARAMS] if k not in fields]
        if missing:
            raise RuntimeError(f"f{step:03d}: campos ausentes {missing[:6]}")
        if writer is None:
            writer = SoundingWriter(out / "soundings.bin", cache["lat"], cache["lon"], len(LEVELS), len(steps), {
                "product": "sondagens-ecmwf-ifs", "model": "ECMWF IFS 0,25°", "modelKey": "ecmwf_ifs",
                "source": "ECMWF Open Data (CC-BY-4.0)", "initTime": f"{run:%Y-%m-%dT%H:00:00Z}",
                "grid": {"type": "latlon", "step": ECMWF_STEP, **ECMWF_BOX,
                         "nlat": int(cache["rows"].size), "nlon": int(cache["cols"].size)},
            })
        levels, surface = build_hour(fields)
        valid = run + dt.timedelta(hours=step)
        writer.add_hour(step, f"{valid:%Y-%m-%dT%H:%M:%SZ}", levels, surface)
        print(f"f{step:03d} ok ({size / 1e6:.1f} MB em {time.time() - t0:.1f} s)")
    info = writer.close()
    meta = {
        "product": "sondagens-ecmwf-ifs", "model": "ECMWF IFS 0,25°", "modelKey": "ecmwf_ifs",
        "initTime": f"{run:%Y-%m-%dT%H:00:00Z}", "source": "ECMWF Open Data (CC-BY-4.0)",
        "soundings": {"file": "soundings.bin", "format": "sideral-sounding-v1", "npoints": info["npoints"],
                      "nlev": info["nlev"], "hours": info["hours"], "bytes": info["bytes"], "gridStepDeg": ECMWF_STEP},
        "levelsHpa": LEVELS,
    }
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"soundings.bin {info['bytes'] / 1e6:.1f} MB, {info['npoints']} pontos, {len(info['hours'])} horários")


if __name__ == "__main__":
    main()
