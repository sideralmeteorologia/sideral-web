#!/usr/bin/env python3
"""Sondagens NOAA AIGFS (GraphCast/GFS, 0,25°) para o Skew-T click-to-point.

O AIGFS publica no NOMADS 13 níveis de pressão (HGT, SPFH, TMP, UGRD, VGRD) e, na
superfície, só T 2 m, vento 10 m e PNMM. Para fechar o perfil:
- relevo: HGT de superfície do GFS 0,25° (a mesma base do AIGFS), lido uma vez;
- pressão de superfície: interpolação em ln(p) da altura geopotencial dos níveis,
  usando a PNMM como o nível de 0 m;
- Td 2 m: estimado pela umidade específica interpolada até a superfície (o AIGFS
  não publica umidade em 2 m) — registrado no arquivo como nota.

Lê só os campos necessários de cada horário pelo índice .idx (faixas de bytes).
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
from ecmwf_soundings import LEVELS, MERGE_GAP, USER_AGENT, decode_in_order, dewpoint_c  # noqa: E402
from sounding_pack import SoundingWriter  # noqa: E402

NOMADS = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/aigfs/prod"
GFS_SOURCES = ["https://noaa-gfs-bdp-pds.s3.amazonaws.com", "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod"]
PRES_VARS = {"HGT": "gh", "SPFH": "q", "TMP": "t", "UGRD": "u", "VGRD": "v"}
SFC_VARS = {("UGRD", "10 m above ground"): "10u", ("VGRD", "10 m above ground"): "10v",
            ("TMP", "2 m above ground"): "2t", ("PRMSL", "mean sea level"): "prmsl"}
NOTE = "AIGFS não publica pressão nem umidade em superfície: pressão interpolada pela altura geopotencial e Td 2 m estimado pela umidade do nível mais baixo."


def aigfs_url(run: dt.datetime, product: str, step: int) -> str:
    return f"{NOMADS}/aigfs.{run:%Y%m%d}/{run:%H}/model/atmos/grib2/aigfs.t{run:%H}z.{product}.f{step:03d}.grib2"


def parse_wgrib2_idx(text: str) -> list[dict]:
    """Linhas "n:offset:d=AAAAMMDDHH:VAR:NÍVEL:..." -> registros com _offset/_length (o último sem fim)."""
    rows = []
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) < 5 or not parts[1].isdigit():
            continue
        rows.append({"var": parts[3], "level": parts[4], "_offset": int(parts[1])})
    rows.sort(key=lambda r: r["_offset"])
    for a, b in zip(rows, rows[1:]):
        a["_length"] = b["_offset"] - a["_offset"]
    if rows:
        rows[-1]["_length"] = None
    return rows


def select_pres(rows: list[dict]) -> list[tuple[dict, tuple[str, int]]]:
    out = []
    for r in rows:
        if r["var"] in PRES_VARS and r["level"].endswith(" mb"):
            lev = int(float(r["level"].split()[0]))
            if lev in LEVELS:
                out.append((r, (PRES_VARS[r["var"]], lev)))
    return out


def select_sfc(rows: list[dict]) -> list[tuple[dict, tuple[str, int]]]:
    seen, out = set(), []
    for r in rows:
        key = SFC_VARS.get((r["var"], r["level"]))
        if key and key not in seen:  # o .idx do AIGFS repete APCP; garante um registro por campo
            seen.add(key)
            out.append((r, (key, 0)))
    return out


class Http:
    def __init__(self):
        import requests

        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT

    def get(self, url: str, rng: tuple[int, int | None] | None = None, tries: int = 4) -> bytes:
        last = None
        for attempt in range(1, tries + 1):
            try:
                headers = {}
                if rng:
                    headers["Range"] = f"bytes={rng[0]}-" + ("" if rng[1] is None else str(rng[1] - 1))
                r = self.s.get(url, headers=headers, timeout=(10, 120))
                if r.status_code in (200, 206):
                    time.sleep(0.4)  # NOMADS limita a taxa de pedidos por IP
                    return r.content
                last = f"HTTP {r.status_code}"
            except Exception as exc:  # rede
                last = str(exc)
            time.sleep(5 * attempt)
        raise RuntimeError(f"{url}: {last}")

    def fetch_records(self, url: str, chosen: list[tuple[dict, tuple]]) -> tuple[bytes, list[tuple]]:
        """Baixa só as mensagens escolhidas (faixas próximas unidas) e devolve GRIB + chaves em ordem."""
        chosen = sorted(chosen, key=lambda c: c[0]["_offset"])
        spans = []
        for rec, _ in chosen:
            a = rec["_offset"]
            b = None if rec["_length"] is None else a + rec["_length"]
            if spans and spans[-1][1] is not None and a - spans[-1][1] <= MERGE_GAP:
                spans[-1][1] = b if b is None else max(spans[-1][1], b)
            else:
                spans.append([a, b])
        chunks = [(a, self.get(url, (a, b))) for a, b in spans]
        out = []
        for rec, _ in chosen:
            a = rec["_offset"]
            for start, data in chunks:
                if start <= a < start + len(data):
                    end = len(data) if rec["_length"] is None else a - start + rec["_length"]
                    out.append(data[a - start:end])
                    break
            else:
                raise RuntimeError("registro fora das faixas baixadas")
        return b"".join(out), [k for _, k in chosen]


def surface_pressure(zs, gh_levels, prmsl_hpa):
    """ln(p) interpolado na altura do terreno, com a PNMM como nível de 0 m."""
    z = np.vstack([np.zeros_like(zs)[None], np.asarray(gh_levels, dtype=np.float64)])     # (14, n)
    lp = np.vstack([np.log(np.asarray(prmsl_hpa, dtype=np.float64))[None],
                    np.log(np.asarray(LEVELS, dtype=np.float64))[:, None] * np.ones_like(zs)[None]])
    order = np.argsort(z, axis=0)
    z = np.take_along_axis(z, order, 0)
    lp = np.take_along_axis(lp, order, 0)
    out = np.empty(zs.size)
    for j in range(zs.size):
        zz, ll = z[:, j], lp[:, j]
        if zs[j] <= zz[0]:
            out[j] = ll[0] + (zs[j] - zz[0]) * (ll[1] - ll[0]) / (zz[1] - zz[0])
        else:
            out[j] = np.interp(zs[j], zz, ll)
    return np.exp(out)


def build_hour(fields: dict, zs: np.ndarray) -> tuple[dict, dict]:
    n = zs.size
    gh = np.stack([fields[("gh", lev)] for lev in LEVELS])
    ps = surface_pressure(zs, gh, fields[("prmsl", 0)] / 100.0)
    levels = {k: np.full((len(LEVELS), n), np.nan) for k in ("p", "z", "t", "td", "u", "v")}
    for k, lev in enumerate(LEVELS):
        under = lev > ps + 0.5
        put = lambda name, value: levels[name].__setitem__(k, np.where(under, np.nan, value))  # noqa: E731
        put("p", np.full(n, float(lev)))
        put("z", fields[("gh", lev)])
        put("t", fields[("t", lev)] - 273.15)
        put("td", dewpoint_c(fields[("q", lev)], float(lev)))
        put("u", fields[("u", lev)])
        put("v", fields[("v", lev)])
    # Umidade específica na superfície: interpolada em ln(p); abaixo de 1000 hPa usa 1000 hPa.
    q = np.stack([fields[("q", lev)] for lev in LEVELS])
    lp_levels = np.log(np.asarray(LEVELS, dtype=np.float64))
    qs = np.array([np.interp(-np.log(ps[j]), -lp_levels, q[:, j]) for j in range(n)])
    t2 = fields[("2t", 0)] - 273.15
    td2 = np.minimum(dewpoint_c(qs, ps), t2)
    surface = {"ps": ps, "zs": zs, "t2": t2, "td2": td2, "u10": fields[("10u", 0)], "v10": fields[("10v", 0)]}
    return levels, surface


def latest_gfs_orography(http: Http, work: Path, cache: dict) -> np.ndarray:
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    run = now.replace(hour=(now.hour // 6) * 6)
    for _ in range(8):
        for base in GFS_SOURCES:
            url = f"{base}/gfs.{run:%Y%m%d}/{run:%H}/atmos/gfs.t{run:%H}z.pgrb2.0p25.f000"
            try:
                rows = parse_wgrib2_idx(http.get(url + ".idx", tries=1).decode("utf-8", "replace"))
                rec = [r for r in rows if r["var"] == "HGT" and r["level"] == "surface"]
                if not rec:
                    continue
                data, _ = http.fetch_records(url, [(rec[0], ("orog", 0))])
                path = work / "orog.grib2"
                path.write_bytes(data)
                (values,) = decode_in_order(path, cache)
                print(f"relevo: GFS {run:%Y-%m-%d %HZ} ({base.split('/')[2]})")
                return values
            except Exception as exc:
                print(f"[relevo] {url}: {exc}", file=sys.stderr)
        run -= dt.timedelta(hours=6)
    raise RuntimeError("relevo do GFS indisponível")


def latest_run(http: Http, last_step: int) -> dt.datetime:
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    run = now.replace(hour=(now.hour // 6) * 6)
    for _ in range(12):
        try:
            http.get(aigfs_url(run, "pres", last_step) + ".idx", tries=1)
            return run
        except Exception:
            run -= dt.timedelta(hours=6)
    raise RuntimeError("nenhuma rodada AIGFS completa no NOMADS")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--max-step", type=int, default=int(os.environ.get("SOUNDINGS_MAX_STEP", "120")))
    ap.add_argument("--work-dir", default=os.environ.get("RUNNER_TEMP", "/tmp"))
    args = ap.parse_args()
    http = Http()
    steps = list(range(0, args.max_step + 1, 6))
    run = latest_run(http, steps[-1])
    print(f"NOAA AIGFS {run:%Y-%m-%d %HZ}, passos 0-{steps[-1]} h ({len(steps)} horários)")
    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    work = Path(args.work_dir) / "aigfs-soundings"; work.mkdir(parents=True, exist_ok=True)
    cache: dict = {}
    orog_cache: dict = {}
    zs = latest_gfs_orography(http, work, orog_cache)
    writer = None
    for step in steps:
        t0 = time.time()
        fields = {}
        for product, select in (("pres", select_pres), ("sfc", select_sfc)):
            url = aigfs_url(run, product, step)
            rows = parse_wgrib2_idx(http.get(url + ".idx").decode("utf-8", "replace"))
            chosen = select(rows)
            data, keys = http.fetch_records(url, chosen)
            path = work / f"f{step:03d}-{product}.grib2"
            path.write_bytes(data)
            values = decode_in_order(path, cache)
            path.unlink(missing_ok=True)
            if len(values) != len(keys):
                raise RuntimeError(f"f{step:03d} {product}: {len(values)} mensagens para {len(keys)} campos")
            fields.update(zip(keys, values))
        need = [(v, lev) for v in PRES_VARS.values() for lev in LEVELS] + [(k, 0) for k in SFC_VARS.values()]
        missing = [k for k in need if k not in fields]
        if missing:
            raise RuntimeError(f"f{step:03d}: campos ausentes {missing[:6]}")
        if writer is None:
            # Relevo (GFS) e AIGFS precisam cair nos mesmos pontos, qualquer que seja a convenção de longitude.
            if not (np.allclose(orog_cache["lat"], cache["lat"]) and np.allclose(orog_cache["lon"], cache["lon"])):
                raise RuntimeError("grade do relevo GFS diferente da grade do AIGFS")
            writer = SoundingWriter(out / "soundings.bin", cache["lat"], cache["lon"], len(LEVELS), len(steps), {
                "product": "sondagens-noaa-aigfs", "model": "NOAA AIGFS 0,25°", "modelKey": "gfs_ai",
                "source": "NOAA NOMADS (AIGFS)", "initTime": f"{run:%Y-%m-%dT%H:00:00Z}", "note": NOTE,
                "grid": {"type": "latlon", "step": 0.5}})
        levels, surface = build_hour(fields, zs)
        writer.add_hour(step, f"{run + dt.timedelta(hours=step):%Y-%m-%dT%H:%M:%SZ}", levels, surface)
        print(f"f{step:03d} ok ({time.time() - t0:.1f} s)")
    info = writer.close()
    meta = {"product": "sondagens-noaa-aigfs", "model": "NOAA AIGFS 0,25°", "modelKey": "gfs_ai",
            "initTime": f"{run:%Y-%m-%dT%H:00:00Z}", "source": "NOAA NOMADS (AIGFS)", "note": NOTE,
            "soundings": {"file": "soundings.bin", "format": "sideral-sounding-v1", "npoints": info["npoints"],
                          "nlev": info["nlev"], "hours": info["hours"], "bytes": info["bytes"], "gridStepDeg": 0.5},
            "levelsHpa": LEVELS}
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"soundings.bin {info['bytes'] / 1e6:.1f} MB, {info['npoints']} pontos, {len(info['hours'])} horários")


if __name__ == "__main__":
    main()
