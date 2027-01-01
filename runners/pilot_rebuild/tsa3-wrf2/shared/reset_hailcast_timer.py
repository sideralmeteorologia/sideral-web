#!/usr/bin/env python3
"""Zera o relógio do HAILCAST (haildtacttime) num wrfrst antes do restart.

Com passo adaptativo, o WRF 4.8 só roda o HAILCAST quando curr_secs2 >= haildtacttime
(phys/module_diag_hailcast.F). curr_secs2 é o tempo desde o início DESTA execução
(dyn_em/solve_em.F) e volta a zero no restart, mas haildtacttime vem gravado no wrfrst
com o tempo da execução anterior (~10 860 s ao fim de um segmento de 3 h). Num segmento de
3 h curr_secs2 nunca chega lá e o HAILCAST fica zerado em todos os segmentos depois do
primeiro. Com o campo em zero, o próprio WRF reinicia o relógio em curr_secs2 + haildt.
"""
from __future__ import annotations

import sys

import netCDF4


def reset(path: str) -> float | None:
    with netCDF4.Dataset(path, "r+") as ds:
        # No wrfrst o WRF grava o campo em maiúsculas (HAILDTACTTIME); aceita qualquer grafia.
        name = next((n for n in ds.variables if n.lower() == "haildtacttime"), None)
        if name is None:
            return None
        var = ds.variables[name]
        before = float(var[:].max())
        var[:] = 0.0
        return before


def main() -> int:
    for path in sys.argv[1:]:
        before = reset(path)
        if before is None:
            print(f"HAILCAST: {path} sem haildtacttime; nada a zerar")
        else:
            print(f"HAILCAST: relógio zerado em {path} (era até {before:.0f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
