"""Teste: volume 3D a partir de um wrfrst (sem REFL_10CM; refletividade diagnosticada dos hidrometeoros)."""
import sys
import numpy as np
from netCDF4 import Dataset
sys.path.insert(0, "runners/pilot_rebuild/metbr4/shared")
import cells3d as C

rst, out, name = sys.argv[1:4]
with Dataset(rst) as ds:
    p = C._need(ds, "P", "P_2") + C._need(ds, "PB")
    th = C._need(ds, "T_2", "T") + 300.0
    q = {k: np.maximum(C._field(ds, n) if n in ds.variables else 0.0, 0) for k, n in (("v", "QVAPOR"), ("r", "QRAIN"), ("s", "QSNOW"), ("g", "QGRAUP"))}
rho = p / (287.0 * th * (p / 1e5) ** .286 * (1 + .608 * q["v"]))
f = 720 * 1e18 * (1 / (np.pi * 1000.0)) ** 1.75
z = f * (rho * q["r"]) ** 1.75 / 8e6 ** .75 + f * .1 ** 2 * .224 * (rho * q["s"]) ** 1.75 / 2e7 ** .75 + f * .4 ** 2 * .224 * (rho * q["g"]) ** 1.75 / 4e6 ** .75
dbz = 10 * np.log10(np.maximum(z, 1e-3)).astype(np.float32)
from pathlib import Path
data = C.extract(rst, dbz)
t = Path(out) / "cells3d" / f"{name}.bin"; t.parent.mkdir(parents=True, exist_ok=True); t.write_bytes(data)
h, vol, ter = C.read_file(data)
print(name, h["time"], f"{len(data)/1e6:.2f} MB", {k: (round(float(v.min()), 1), round(float(v.max()), 1)) for k, v in vol.items()}, h["cells"][:4])
