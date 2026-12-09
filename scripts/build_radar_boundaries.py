#!/usr/bin/env python3
"""Gera radar-nowcasting/data/boundaries.npz (limites para os mapas de radar).

Fontes (baixadas uma vez, fora do workflow):
- Municípios e estados do Brasil: IBGE, via github.com/tbrugz/geodata-br (CC0 1.0).
- Países e províncias vizinhas: Natural Earth 1:10m (domínio público).

Uso:
    python scripts/build_radar_boundaries.py --raw DIR_COM_GEOJSON --output radar-nowcasting/data/boundaries.npz

DIR_COM_GEOJSON deve conter mun_<UF>.json (geojs-<UF>-mun.json do tbrugz),
ne_countries.json (ne_10m_admin_0_countries) e ne_admin1.json
(ne_10m_admin_1_states_provinces_lines). Requer shapely apenas aqui; o
renderizador só precisa de numpy.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from shapely.geometry import shape, LineString, MultiLineString
from shapely.ops import linemerge, unary_union

BBOX = (-82.0, -45.0, -30.0, 8.0)  # oeste, sul, leste, norte
NEIGHBOURS = {"ARG", "PRY", "URY", "BOL", "PER", "COL", "VEN", "GUY", "SUR", "CHL", "ECU"}


def _lines(geom):
    if geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    if isinstance(geom, MultiLineString):
        return list(geom.geoms)
    if hasattr(geom, "geoms"):
        out = []
        for g in geom.geoms:
            out += _lines(g)
        return out
    return _lines(geom.boundary)


def _merge(geom):
    if isinstance(geom, MultiLineString):
        return linemerge(geom)
    return geom


def _pack(lines, tolerance):
    coords, offsets = [], [0]
    for line in lines:
        line = line.simplify(tolerance, preserve_topology=False)
        xy = np.asarray(line.coords, dtype=np.float32)
        if len(xy) < 2:
            continue
        coords.append(xy)
        offsets.append(offsets[-1] + len(xy))
    return np.concatenate(coords), np.asarray(offsets, dtype=np.int32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()

    mun_lines, state_lines = [], []
    for path in sorted(args.raw.glob("mun_*.json")):
        feats = json.loads(path.read_text(encoding="utf-8"))["features"]
        geoms = [shape(f["geometry"]).buffer(0) for f in feats]
        # Bordas internas compartilhadas aparecem uma vez só.
        mun_lines += _lines(_merge(unary_union([g.boundary for g in geoms])))
        state_lines += _lines(_merge(unary_union(geoms).boundary))
        print(path.name, len(feats), "municípios")

    countries = json.loads((args.raw / "ne_countries.json").read_text(encoding="utf-8"))["features"]
    country_lines = []
    for f in countries:
        if f["properties"].get("ADM0_A3") in NEIGHBOURS | {"BRA"}:
            country_lines += _lines(shape(f["geometry"]).boundary)

    admin1 = json.loads((args.raw / "ne_admin1.json").read_text(encoding="utf-8"))["features"]
    province_lines = []
    for f in admin1:
        if f["properties"].get("ADM0_A3") in NEIGHBOURS:
            province_lines += _lines(shape(f["geometry"]))

    out = {}
    for name, lines, tol in (("municipios", mun_lines, 0.004), ("estados", state_lines, 0.003),
                             ("paises", country_lines, 0.003), ("provincias", province_lines, 0.004)):
        xy, off = _pack(lines, tol)
        out[f"{name}_xy"], out[f"{name}_off"] = xy, off
        print(name, len(off) - 1, "linhas", len(xy), "pontos")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.output, **out,
                        sources=np.array("IBGE via tbrugz/geodata-br (CC0); Natural Earth 1:10m (public domain)"))
    print(args.output, args.output.stat().st_size / 1e6, "MB")


if __name__ == "__main__":
    main()
