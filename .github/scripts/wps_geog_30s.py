#!/usr/bin/env python3
"""Baixa a geografia fina do WPS (30", ~1 km) e guarda só os blocos da América do Sul."""
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

BASE = "https://www2.mmm.ucar.edu/wrf/src/wps_files/"
SETS = ["topo_gmted2010_30s", "modis_landuse_20class_30s_with_lakes", "soiltype_top_30s", "soiltype_bot_30s", "varsso"]
LON, LAT = (-90.0, -20.0), (-62.0, 18.0)
TILE = re.compile(r"(\d+)-(\d+)\.(\d+)-(\d+)$")


def index(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip().lower()] = v.strip().strip('"')
    return out


def keep(name: str, ix: dict) -> bool:
    m = TILE.search(name)
    if not m:
        return True
    x0, x1, y0, y1 = map(int, m.groups())
    lon = lambda i: float(ix["known_lon"]) + (i - float(ix.get("known_x", 1))) * float(ix["dx"])
    lat = lambda j: float(ix["known_lat"]) + (j - float(ix.get("known_y", 1))) * float(ix["dy"])
    w, e = lon(x0), lon(x1)
    if w >= 180:
        w, e = w - 360, e - 360
    s, n = sorted((lat(y0), lat(y1)))
    return e >= LON[0] and w <= LON[1] and n >= LAT[0] and s <= LAT[1]


def main() -> None:
    out = Path(sys.argv[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        root = Path(tmp) / "g"
        root.mkdir()
        for name in SETS:
            tar = Path(tmp) / f"{name}.tar.bz2"
            subprocess.run(["curl", "-fsSL", "--retry", "6", "--retry-all-errors", "--retry-delay", "15", "--connect-timeout", "30",
                            "--max-time", "1500", "-o", str(tar), f"{BASE}{name}.tar.bz2"], check=True)
            subprocess.run(["tar", "-xjf", str(tar), "-C", str(root)], check=True)
            tar.unlink()
            d = root / name
            ix = index((d / "index").read_text())
            files = [f for f in d.iterdir() if f.is_file()]
            gone = [f for f in files if not keep(f.name, ix)]
            for f in gone:
                f.unlink()
            print(f"GEOG 30s {name}: {len(files) - len(gone)} de {len(files)} arquivos", flush=True)
            if len(files) - len(gone) < 3:
                raise SystemExit(f"{name}: recorte vazio")
        part = out.with_suffix(".part")
        with tarfile.open(part, "w:gz", compresslevel=3) as t:
            t.add(root, arcname=".")
        os.replace(part, out)
    print(f"GEOG 30s: {out.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
