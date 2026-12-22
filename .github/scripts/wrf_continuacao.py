#!/usr/bin/env python3
"""WRF2 como continuação do WRF1.

Antes o WRF2 partia do zero, do ICON, para o dia seguinte, e desenhava uma atmosfera
um pouco diferente da do WRF1 nas mesmas horas. Agora ele continua a simulação do
WRF1: recebe o estado final (restart) e segue por mais 24 h.

O WRF2 começa 24 h depois do WRF1 (mesmo ciclo do dia seguinte). As horas que os dois
têm em comum saem do próprio WRF1; só as 24 h seguintes são calculadas.

    WRF1   F000 ............ F024 ........ F042
    WRF2                     F000 ........ F018 ........ F042
                             (cópia do WRF1)  (continuação)

Este script monta, a partir dos artefatos da rodada do WRF1:
  <wrf2>-products-<i>.json e <wrf2>_products_<i>/   segmentos já calculados, com o nome do WRF2
  <wrf2>-checkpoint-f<h>.tar                        estado para o primeiro segmento novo

A chuva do WRF é acumulada desde o início do WRF1. Para o WRF2 contar a partir da própria
hora zero, o acumulado do WRF1 em F024 é descontado dos quadros copiados e do restart.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import shutil
import sys
import tarfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path, PurePosixPath

import numpy as np

SHIFT = 24                       # horas entre o início do WRF1 e o do WRF2
STEP = 3                         # horas por segmento
RAIN = {"rainc_mm": "RAINC", "rainnc_mm": "RAINNC", "rainsh_mm": "RAINSH",
        "snownc_mm": "SNOWNC", "graupelnc_mm": "GRAUPELNC", "hailnc_mm": "HAILNC"}


def profile(root: Path, product: str) -> dict[str, str]:
    out = {}
    for line in (root / "runners" / "pilot_rebuild" / product / "profile.env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            parsed = shlex.split(value)
            out[key] = parsed[0] if parsed else ""
    return out


def plan(cfg: dict[str, str]) -> dict[str, int | list[int]]:
    hours = int(cfg["WRF_FORECAST_HOURS"])
    if hours % STEP or hours <= SHIFT:
        raise SystemExit(f"Horizonte de {hours} h não permite continuação de {SHIFT} h")
    return {"hours": hours, "start": hours - SHIFT, "base_segments": list(range(SHIFT // STEP, hours // STEP))}


def same_grid(a: dict[str, str], b: dict[str, str]) -> None:
    keys = [k for k in a if k.startswith(("WRF_", "ICON_")) and k != "WRF_SCHEDULED_CYCLE"]
    diff = [k for k in keys if a.get(k) != b.get(k)]
    if diff:
        raise SystemExit("WRF1 e WRF2 têm configurações diferentes, o estado não pode ser continuado: " + ", ".join(diff))


# ------------------------------------------------------------------ quadros do WRF1
def segment(artifacts: Path, base: str, index: int) -> tuple[Path, dict]:
    found = list(artifacts.rglob(f"{base}-products-{index}.json"))
    if len(found) != 1:
        raise SystemExit(f"Segmento {index} do WRF1: esperado 1 JSON, encontrados {len(found)}")
    folder = found[0].parent / f"{base}_products_{index}"
    if not folder.is_dir():
        raise SystemExit(f"Pasta de produtos do WRF1 ausente: {folder.name}")
    return folder, json.loads(found[0].read_text(encoding="utf-8"))


def add_first_frame(artifacts: Path, base: str, start: dt.datetime, folder: Path, meta: dict) -> dict[str, np.ndarray]:
    """Traz a hora zero do WRF2 e devolve os acumulados do WRF1 nela.

    O WRF não grava a hora do restart: cada segmento vai de F+1 a F+3, então o quadro de F024
    está no fim do segmento anterior ao primeiro aproveitado.
    """
    stamp = f"{start:%Y-%m-%d_%H:%M:%S}"
    same = lambda item: str(item.get("time", "")).replace("T", "_").rstrip("Z") == stamp
    if not any(same(f) for f in meta["frames"]):
        before, old = segment(artifacts, base, SHIFT // STEP - 1)
        frame = next((f for f in old["frames"] if same(f)), None)
        if frame is None:
            raise SystemExit(f"WRF1 sem o quadro de {stamp}")
        shutil.copy2(before / frame["product"], folder / frame["product"])
        extra = [before / "cells3d" / (Path(frame["product"]).stem + ".bin"), before / "soundings" / f"{start:%Y%m%dT%H%M%SZ}.npz"]
        for src in extra:
            if src.is_file():
                (folder / src.parent.name).mkdir(exist_ok=True)
                shutil.copy2(src, folder / src.parent.name / src.name)
        meta["frames"].insert(0, frame)
        diagnostics = [d for d in (old.get("severeDiagnostics") or {}).get("frames") or [] if same(d)]
        if diagnostics:
            meta["severeDiagnostics"]["frames"] = diagnostics + (meta["severeDiagnostics"].get("frames") or [])
        meta["frameCount"] = len(meta["frames"])
    frame = next(f for f in meta["frames"] if same(f))
    with np.load(folder / frame["product"]) as z:
        return {k: z[k].astype(np.float64) for k in RAIN if k in z.files}


def subtract(values: np.ndarray, base: np.ndarray) -> np.ndarray:
    return np.maximum(values.astype(np.float64) - base, 0.0).astype(values.dtype)


def convert_npz(path: Path, base: dict[str, np.ndarray]) -> None:
    with np.load(path) as z:
        data = {k: z[k] for k in z.files}
    for key, zero in base.items():
        if key in data:
            data[key] = subtract(data[key], zero)
    if "rain_total_mm" in data and "rainc_mm" in data and "rainnc_mm" in data:
        data["rain_total_mm"] = (data["rainc_mm"] + data["rainnc_mm"]).astype(np.float32)
    tmp = path.with_name(path.name + ".tmp.npz")
    np.savez_compressed(tmp, **data)
    tmp.replace(path)


def convert_products(artifacts: Path, out: Path, base: str, product: str, cfg: dict[str, str], start: dt.datetime) -> dict[str, np.ndarray]:
    model, key = cfg["WRF_PRODUCT_MODEL_WRF2"], cfg["WRF_PRODUCT_KEY_WRF2"]
    zero: dict[str, np.ndarray] = {}
    for index, number in enumerate(plan(cfg)["base_segments"]):
        src, meta = segment(artifacts, base, number)
        if index == 0:
            zero = add_first_frame(artifacts, base, start, src, meta)
        dst = out / f"{product}_products_{index}"
        shutil.move(src, dst)              # os quadros são grandes: nada de duas cópias no disco do runner
        with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
            for job in [pool.submit(convert_npz, dst / frame["product"], zero) for frame in meta["frames"]]:
                job.result()
        meta.update({"model": model, "modelKey": key, "modelVariant": "wrf2"})
        grid = dst / "grid.json"
        if grid.is_file():
            g = json.loads(grid.read_text(encoding="utf-8"))
            g.update({"model": model, "modelKey": key, "modelVariant": "wrf2"})
            if index == 0:
                g["validTime"] = f"{start:%Y-%m-%dT%H:%M:%SZ}"
            grid.write_text(json.dumps(g, separators=(",", ":"), allow_nan=False), encoding="utf-8")
        (out / f"{product}-products-{index}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        print(f"{base} segmento {number} -> {product} segmento {index}: {meta['frames'][0]['time']} a {meta['frames'][-1]['time']} ({len(meta['frames'])} quadros)")
    return zero


# ------------------------------------------------------------------ estado (restart)
def reset_rain(restart: Path, zero: dict[str, np.ndarray]) -> None:
    from netCDF4 import Dataset
    with Dataset(restart, "r+") as ds:
        for key, name in RAIN.items():
            if name not in ds.variables:
                continue
            if key not in zero:
                raise SystemExit(f"{name} está no restart, mas não nos quadros do WRF1")
            var = ds.variables[name]
            old = np.asarray(var[0], dtype=np.float64)
            if old.shape != zero[key].shape:
                raise SystemExit(f"{name}: grade do restart {old.shape} diferente da dos quadros {zero[key].shape}")
            if float((zero[key] - old).max()) > 0.05:
                raise SystemExit(f"{name}: acumulado do restart menor que o da hora inicial; não é a mesma rodada")
            var[0] = np.maximum(old - zero[key], 0.0).astype(np.float32)
            print(f"{name}: máximo {old.max():.1f} -> {np.asarray(var[0]).max():.1f} mm")


def read_env(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").split() if "=" in line)


def unpack(archive: Path, base: str, end: int, work: Path) -> tuple[Path, dict[str, str]]:
    with tarfile.open(archive, "r:") as tf:
        for m in tf.getmembers():
            p = PurePosixPath(m.name)
            if len(p.parts) != 1 or not m.isfile() or not p.name.startswith(base + "-"):
                raise SystemExit(f"Checkpoint com arquivo inesperado: {m.name!r}")
            with tf.extractfile(m) as src, (work / p.name).open("wb") as dst:
                shutil.copyfileobj(src, dst, 16 << 20)
    restarts = sorted(work.glob(f"{base}-restart-{end}-wrfrst_d01_*"))
    if len(restarts) != 1:
        raise SystemExit(f"Checkpoint F{end} do WRF1: esperado 1 restart, encontrados {len(restarts)}")
    return restarts[0], read_env(work / f"{base}-run.env")


def convert_checkpoint(work: Path, restart: Path, env: dict[str, str], out: Path, base: str, product: str, cfg: dict[str, str], zero: dict[str, np.ndarray]) -> Path:
    p = plan(cfg)
    init = dt.datetime.strptime(env["RUN_DATE"] + env["RUN_CYCLE"], "%Y%m%d%H")
    start = init + dt.timedelta(hours=SHIFT)
    valid = init + dt.timedelta(hours=p["hours"])
    stamp = restart.name.split("wrfrst_d01_", 1)[1]
    if stamp.replace(".", ":") != f"{valid:%Y-%m-%d_%H:%M:%S}":
        raise SystemExit(f"Restart do WRF1 é de {stamp}, esperado {valid:%Y-%m-%d_%H:%M:%S}")
    reset_rain(restart, zero)
    res = cfg["WRF_TARGET_RESOLUTION_KM"]
    lines = {"RUN_DATE": f"{start:%Y%m%d}", "RUN_CYCLE": f"{start:%H}", "SOURCE_MODEL": "icon", "MODEL_VARIANT": "wrf2", "WRF2_TOMORROW": "1",
             "ICON_SOURCE_DATE": env["ICON_SOURCE_DATE"], "ICON_SOURCE_CYCLE": env["ICON_SOURCE_CYCLE"],
             "ICON_OFFSET_HOURS": str(int(env["ICON_OFFSET_HOURS"]) + SHIFT)}
    run_env = work / "run.env"
    run_env.write_text("".join(f"{k}={v}\n" for k, v in lines.items()), encoding="utf-8")
    target = out / f"{product}-checkpoint-f{p['start']}.tar"
    with tarfile.open(target, "w", format=tarfile.PAX_FORMAT) as tf:
        tf.add(restart, arcname=f"{product}-restart-{p['start']}-wrfrst_d01_{stamp}", recursive=False)
        tf.add(work / f"{base}-namelist.input", arcname=f"{product}-namelist.input", recursive=False)
        tf.add(work / f"{base}-boundary-{res}km-wrfbdy_d01", arcname=f"{product}-boundary-{res}km-wrfbdy_d01", recursive=False)
        tf.add(run_env, arcname=f"{product}-run.env", recursive=False)
    print(f"Estado do WRF1 em {valid:%d/%m %HZ} vira F{p['start']:03d} do WRF2, que começa em {start:%d/%m %HZ}")
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)
    a = sub.add_parser("segmentos", help="lista os segmentos do WRF1 que o WRF2 aproveita")
    b = sub.add_parser("montar", help="gera os produtos copiados e o checkpoint do WRF2")
    c = sub.add_parser("icon-env", help="contrato ICON para baixar as horas da continuação")
    for x in (a, b, c):
        x.add_argument("--product", required=True, help="produto WRF2, por exemplo metbr4-wrf2")
    b.add_argument("--artifacts", required=True)
    b.add_argument("--checkpoint", required=True)
    b.add_argument("--output-dir", required=True)
    c.add_argument("--manifest", required=True, help="icon-cache.env do WRF1")
    args = ap.parse_args()
    root = Path(os.environ.get("GITHUB_WORKSPACE", Path(__file__).resolve().parents[2]))
    product = args.product
    if not product.endswith("-wrf2"):
        raise SystemExit("--product deve ser um WRF2")
    base = product.removesuffix("-wrf2")
    cfg = profile(root, product)
    same_grid(cfg, profile(root, base))
    p = plan(cfg)
    if args.action == "segmentos":
        print(" ".join(map(str, [p["base_segments"][0] - 1, *p["base_segments"]])))      # o anterior traz a hora zero
        return 0
    if args.action == "icon-env":
        env = read_env(Path(args.manifest))
        if env["ICON_OFFSET_HOURS"] != "0":
            raise SystemExit("O cache informado não é de um WRF1")
        start = dt.datetime.strptime(env["ICON_SOURCE_DATE"] + env["ICON_SOURCE_CYCLE"], "%Y%m%d%H") + dt.timedelta(hours=SHIFT)
        print(f"RUN_DATE={start:%Y%m%d}\nRUN_CYCLE={start:%H}\nFORCE_RUN_DATE={start:%Y%m%d}\nFORCE_RUN_CYCLE={start:%H}\n"
              f"ICON_SOURCE_DATE={env['ICON_SOURCE_DATE']}\nICON_SOURCE_CYCLE={env['ICON_SOURCE_CYCLE']}\nICON_OFFSET_HOURS={SHIFT}\n"
              f"WRF2_TOMORROW=1\nWRF_START_HOUR={p['start']}\nWRF_END_HOUR={p['hours']}\nWRF_ICON_VALIDATE_END_HOUR={p['hours']}\nWRF_ICON_FETCH_ONLY=1\nWRF_BOUNDARY_ONLY=0")
        return 0
    out = Path(args.output_dir)
    work = out / ".estado"
    work.mkdir(parents=True, exist_ok=True)
    restart, env = unpack(Path(args.checkpoint), base, p["hours"], work)
    start = dt.datetime.strptime(env["RUN_DATE"] + env["RUN_CYCLE"], "%Y%m%d%H") + dt.timedelta(hours=SHIFT)
    zero = convert_products(Path(args.artifacts), out, base, product, cfg, start)
    convert_checkpoint(work, restart, env, out, base, product, cfg, zero)
    shutil.rmtree(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
