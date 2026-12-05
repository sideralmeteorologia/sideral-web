#!/usr/bin/env python3
"""Sondagens DWD AICON para o Skew-T click-to-point.

O AICON é publicado em opendata.dwd.de na malha triangular nativa do ICON, com
13 níveis de modelo (T, QV, U, V e a pressão P de cada nível) e superfície
(PS, PMSL, T_2M, RELHUM_2M, U_10M, V_10M). Não há geopotencial nem relevo:
- altura da superfície: equação hipsométrica entre PNMM e PS (com T 2 m);
- altura de cada nível: integração hipsométrica (Tv média da camada) desde a superfície.

O remapeamento para a grade lat/lon usa os pesos oficiais do DWD
(ICON_GLOBAL2WORLD_025_EASY, formato SCRIP), aplicados aqui só nos pontos da
América do Sul — equivalente ao `cdo remap,<grade>,<pesos>` do coletor global.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ecmwf_soundings import LAT_N, LAT_S, LON_E, LON_W, STEP_DEG, USER_AGENT, dewpoint_c  # noqa: E402
from sounding_pack import SoundingWriter  # noqa: E402

BASE = "https://opendata.dwd.de/weather/nwp/v1/m/aicon/p"
VARS_3D = {"T": "t", "QV": "q", "U": "u", "V": "v", "P": "p"}
VARS_SFC = {"PS": "ps", "PMSL": "pmsl", "T_2M": "t2", "RELHUM_2M": "rh2", "U_10M": "u10", "V_10M": "v10"}
RD, G = 287.04, 9.80665


# ------------------------------------------------------------------- remapeamento
def parse_target_grid(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\w+)\s*=\s*(\S+)", line)
        if m:
            out[m.group(1).lower()] = m.group(2)
    return {"xsize": int(out["xsize"]), "ysize": int(out["ysize"]), "xfirst": float(out["xfirst"]),
            "xinc": float(out["xinc"]), "yfirst": float(out["yfirst"]), "yinc": float(out["yinc"])}


def region_points() -> tuple[np.ndarray, np.ndarray]:
    lats = np.round(np.arange(LAT_N, LAT_S - 1e-9, -STEP_DEG), 6)
    lons = np.round(np.arange(LON_W, LON_E + 1e-9, STEP_DEG), 6)
    return np.repeat(lats, lons.size), np.tile(lons, lats.size)


class Remapper:
    """Aplica pesos SCRIP (src_address, dst_address 1-based, remap_matrix) nos pontos pedidos."""

    def __init__(self, src_address, dst_address, weights, grid: dict, lat, lon):
        self.lat, self.lon = np.asarray(lat), np.asarray(lon)
        lon360 = (self.lon - grid["xfirst"]) % 360.0
        i = np.rint(lon360 / grid["xinc"]).astype(np.int64)
        j = np.rint((self.lat - grid["yfirst"]) / grid["yinc"]).astype(np.int64)
        if (i < 0).any() or (i >= grid["xsize"]).any() or (j < 0).any() or (j >= grid["ysize"]).any():
            raise RuntimeError("região fora da grade de destino dos pesos")
        dst_needed = j * grid["xsize"] + i
        lookup = np.full(grid["xsize"] * grid["ysize"], -1, dtype=np.int64)
        lookup[dst_needed] = np.arange(dst_needed.size)
        dst = np.asarray(dst_address, dtype=np.int64) - 1
        keep = lookup[dst] >= 0
        self.row = lookup[dst[keep]]
        self.src = np.asarray(src_address, dtype=np.int64)[keep] - 1
        w = np.asarray(weights, dtype=np.float64)
        self.w = (w[:, 0] if w.ndim == 2 else w)[keep]
        self.n = dst_needed.size
        self.nsrc = int(self.src.max()) + 1 if self.src.size else 0
        if np.bincount(self.row, minlength=self.n).min() == 0:
            raise RuntimeError("há pontos da região sem pesos de remapeamento")

    @classmethod
    def from_files(cls, weights_nc: Path, target_txt: Path, lat, lon) -> "Remapper":
        from netCDF4 import Dataset

        with Dataset(weights_nc) as ds:
            src = ds.variables["src_address"][:]
            dst = ds.variables["dst_address"][:]
            w = ds.variables["remap_matrix"][:]
        return cls(src, dst, w, parse_target_grid(target_txt.read_text()), lat, lon)

    def apply(self, values: np.ndarray) -> np.ndarray:
        v = np.asarray(values, dtype=np.float64)
        if v.size < self.nsrc:
            raise RuntimeError(f"campo nativo com {v.size} células; os pesos pedem {self.nsrc}")
        return np.bincount(self.row, weights=self.w * v[self.src], minlength=self.n)


# --------------------------------------------------------------------- física
def surface_height(pmsl_hpa, ps_hpa, t2_c):
    """Altura do terreno pela hipsométrica entre PNMM e PS (Tv média com gradiente padrão)."""
    z = np.zeros_like(ps_hpa, dtype=np.float64)
    for _ in range(4):
        tmean = (t2_c + 273.15) + 0.0065 * z / 2.0
        z = RD * tmean / G * np.log(np.asarray(pmsl_hpa) / np.asarray(ps_hpa))
    return z


def build_hour(lv: dict, sf: dict, zs_fallback=None) -> tuple[dict, dict, int]:
    """lv[nome] (nlev, n) em unidades SI nativas; sf[nome] (n,). Devolve níveis do chão para cima.

    Sem sf["pmsl"] (o AICON não publica PMSL na análise), a altura do terreno vem
    de zs_fallback, estimada num passo em que o PMSL existe.
    """
    p = lv["p"] / 100.0
    order = np.argsort(-np.nanmean(p, axis=1))                     # maior pressão primeiro
    p = p[order]
    t = lv["t"][order] - 273.15
    q = lv["q"][order]
    u, v = lv["u"][order], lv["v"][order]
    ps = sf["ps"] / 100.0
    t2 = sf["t2"] - 273.15
    if "pmsl" in sf:
        zs = surface_height(sf["pmsl"] / 100.0, ps, t2)
    elif zs_fallback is not None:
        zs = np.asarray(zs_fallback, dtype=np.float64)
    else:
        raise RuntimeError("AICON: PMSL ausente e sem altura de terreno de referência")
    e2 = np.clip(sf["rh2"], 1, 100) / 100.0 * 6.112 * np.exp(17.67 * t2 / (t2 + 243.5))
    td2 = np.minimum(243.5 * np.log(e2 / 6.112) / (17.67 - np.log(e2 / 6.112)), t2)
    # Alturas: hipsométrica desde a superfície, Tv média de cada camada.
    q2 = 0.622 * e2 / (ps - 0.378 * e2)
    tv_prev = (t2 + 273.15) * (1 + 0.608 * q2)
    p_prev, z_prev = ps, zs
    z = np.empty_like(p)
    for k in range(p.shape[0]):
        tv = (t[k] + 273.15) * (1 + 0.608 * q[k])
        z[k] = z_prev + RD * 0.5 * (tv + tv_prev) / G * np.log(p_prev / p[k])
        p_prev, z_prev, tv_prev = p[k], z[k], tv
    under = p > ps + 0.5
    levels = {
        "p": np.where(under, np.nan, p), "z": np.where(under, np.nan, z), "t": np.where(under, np.nan, t),
        "td": np.where(under, np.nan, np.minimum(dewpoint_c(q, p), t)),
        "u": np.where(under, np.nan, u), "v": np.where(under, np.nan, v),
    }
    surface = {"ps": ps, "zs": zs, "t2": t2, "td2": td2, "u10": sf["u10"], "v10": sf["v10"]}
    return levels, surface, p.shape[0]


# --------------------------------------------------------------------- download
class Dwd:
    def __init__(self):
        import requests

        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT

    def get(self, url: str, tries: int = 4, timeout=(10, 180)) -> bytes:
        last = None
        for attempt in range(1, tries + 1):
            try:
                r = self.s.get(url, timeout=timeout)
                if r.status_code == 200:
                    return r.content
                last = f"HTTP {r.status_code}"
                if r.status_code == 404:
                    break
            except Exception as exc:
                last = str(exc)
            time.sleep(4 * attempt)
        raise RuntimeError(f"{url}: {last}")

    def listing(self, url: str) -> list[str]:
        html = self.get(url.rstrip("/") + "/", tries=3).decode("utf-8", "replace")
        # O DWD codifica os dois-pontos das pastas de rodada (2026-12-04T00%3A00/).
        hrefs = [unquote(h) for h in re.findall(r'href="([^"?#]+)"', html)]
        return [h for h in hrefs if not h.startswith(("/", "..", "http"))]

    def level_roots(self, param: str) -> list[tuple[str, str]]:
        """[(rótulo do nível, URL até antes de r/)] descobertos nas listagens do DWD."""
        found, frontier = [], [(f"{BASE}/{param}", "")]
        for _ in range(7):
            nxt = []
            for url, label in frontier:
                entries = self.listing(url)
                if "r/" in entries:
                    found.append((label, url))
                    continue
                for e in entries:
                    if e.endswith("/"):
                        nxt.append((f"{url}/{e.rstrip('/')}", f"{label}/{e.rstrip('/')}" if label else e.rstrip("/")))
            frontier = nxt
            if not frontier:
                break
        return sorted(found, key=lambda x: [int(s) if s.isdigit() else s for s in re.split(r"[/]", x[0])])


def step_file(root: str, run: str, step: int) -> str:
    return f"{root}/r/{quote(run)}/s/PT{step:03d}H00M.grib2"


def decode_native(data: bytes) -> np.ndarray:
    import eccodes

    gid = eccodes.codes_new_from_message(data)
    try:
        return eccodes.codes_get_values(gid).astype(np.float64)
    finally:
        eccodes.codes_release(gid)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--regrid-dir", default=os.environ.get("ICON_REGRID_DIR", ".cache/icon-regrid"))
    ap.add_argument("--max-step", type=int, default=int(os.environ.get("SOUNDINGS_MAX_STEP", "120")))
    args = ap.parse_args()
    dwd = Dwd()
    roots3d = {k: dwd.level_roots(k) for k in VARS_3D}
    roots_sfc = {k: dwd.level_roots(k) for k in VARS_SFC}
    for k, roots in {**roots3d, **roots_sfc}.items():
        if not roots:
            raise RuntimeError(f"AICON: parâmetro {k} não encontrado no DWD")
    nlev = len(roots3d["T"])
    if any(len(r) != nlev for r in roots3d.values()):
        raise RuntimeError(f"AICON: níveis diferentes entre variáveis: { {k: len(v) for k, v in roots3d.items()} }")
    steps = list(range(0, args.max_step + 1, 6))
    runs = sorted(e.rstrip("/") for e in dwd.listing(roots_sfc["PS"][0][1] + "/r") if re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d/", e))
    run = None
    for cand in reversed(runs):
        try:
            names = dwd.listing(f"{roots3d['T'][0][1]}/r/{quote(cand)}/s")
            if f"PT{steps[-1]:03d}H00M.grib2" in names:
                run = cand
                break
        except Exception:
            continue
    if run is None:
        raise RuntimeError("nenhuma rodada AICON completa até o último horário")
    run_dt = dt.datetime.strptime(run, "%Y-%m-%dT%H:%M")
    print(f"DWD AICON {run}Z, {nlev} níveis de modelo, passos 0-{steps[-1]} h ({len(steps)} horários)")

    lat, lon = region_points()
    regrid = Path(args.regrid_dir)
    weights = next(regrid.rglob("weights_icogl2world_025.nc"))
    target = next(regrid.rglob("target_grid_world_025.txt"))
    remap = Remapper.from_files(weights, target, lat, lon)
    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    writer = SoundingWriter(out / "soundings.bin", lat, lon, nlev, len(steps), {
        "product": "sondagens-dwd-aicon", "model": "DWD AICON", "modelKey": "icon_ai", "source": "DWD Open Data (AICON)",
        "initTime": f"{run_dt:%Y-%m-%dT%H:00:00Z}", "grid": {"type": "latlon", "step": STEP_DEG}})
    # O AICON publica PMSL só a partir de PT003H (TOT_PREC idem). O PMSL serve
    # apenas para estimar a altura do terreno, que é estática: nos passos sem
    # PMSL usa-se o terreno estimado no primeiro passo que o tem.
    pmsl_files = set(dwd.listing(f"{roots_sfc['PMSL'][0][1]}/r/{quote(run)}/s"))
    pmsl_steps = {s for s in steps if f"PT{s:03d}H00M.grib2" in pmsl_files}
    zs_fallback = None
    if len(pmsl_steps) < len(steps):
        if not pmsl_steps:
            raise RuntimeError(f"AICON {run}: PMSL ausente em todos os passos")
        ref = min(pmsl_steps)
        ref_sf = {short: remap.apply(decode_native(dwd.get(step_file(roots_sfc[name][0][1], run, ref))))
                  for name, short in (("PMSL", "pmsl"), ("PS", "ps"), ("T_2M", "t2"))}
        zs_fallback = surface_height(ref_sf["pmsl"] / 100.0, ref_sf["ps"] / 100.0, ref_sf["t2"] - 273.15)
        missing = sorted(set(steps) - pmsl_steps)
        print(f"AICON sem PMSL em {missing}; terreno estimado em f{ref:03d}")
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for step in steps:
            t0 = time.time()
            jobs = {}
            for name, roots in roots3d.items():
                for k, (_, root) in enumerate(roots):
                    jobs[("3d", VARS_3D[name], k)] = pool.submit(dwd.get, step_file(root, run, step))
            for name, roots in roots_sfc.items():
                if name == "PMSL" and step not in pmsl_steps:
                    continue
                jobs[("sfc", VARS_SFC[name], 0)] = pool.submit(dwd.get, step_file(roots[0][1], run, step))
            lv = {v: np.empty((nlev, lat.size)) for v in VARS_3D.values()}
            sf = {}
            for (kind, name, k), fut in jobs.items():
                values = remap.apply(decode_native(fut.result()))
                if kind == "3d":
                    lv[name][k] = values
                else:
                    sf[name] = values
            levels, surface, _ = build_hour(lv, sf, zs_fallback)
            writer.add_hour(step, f"{run_dt + dt.timedelta(hours=step):%Y-%m-%dT%H:%M:%SZ}", levels, surface)
            print(f"f{step:03d} ok ({time.time() - t0:.1f} s)")
    info = writer.close()
    meta = {"product": "sondagens-dwd-aicon", "model": "DWD AICON", "modelKey": "icon_ai",
            "initTime": f"{run_dt:%Y-%m-%dT%H:00:00Z}", "source": "DWD Open Data (AICON)",
            "soundings": {"file": "soundings.bin", "format": "sideral-sounding-v1", "npoints": info["npoints"],
                          "nlev": info["nlev"], "hours": info["hours"], "bytes": info["bytes"], "gridStepDeg": STEP_DEG}}
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"soundings.bin {info['bytes'] / 1e6:.1f} MB, {info['npoints']} pontos, {len(info['hours'])} horários")


if __name__ == "__main__":
    main()
