"""Reduz os wrfout do teste de física a um .npz por configuração."""
import glob
import sys

import numpy as np
from netCDF4 import Dataset

files = sorted(glob.glob(sys.argv[1] + "/wrfout_d01_*"))
out = {k: [] for k in ("time", "dbz", "rain", "t2", "psfc", "u10", "v10", "wmax")}
for f in files:
    with Dataset(f) as d:
        for i in range(len(d.dimensions["Time"])):
            out["time"].append(b"".join(d["Times"][i]).decode())
            out["dbz"].append(d["REFL_10CM"][i].max(axis=0).astype("f2"))
            out["wmax"].append(d["W"][i].max(axis=0).astype("f2"))
            out["rain"].append(d["RAINNC"][i].astype("f4"))
            for k, v in (("t2", "T2"), ("psfc", "PSFC"), ("u10", "U10"), ("v10", "V10")):
                out[k].append(d[v][i].astype("f4"))
        lat, lon, hgt = d["XLAT"][0], d["XLONG"][0], d["HGT"][0]
np.savez_compressed(sys.argv[2], lat=lat, lon=lon, hgt=hgt, **{k: np.array(v) for k, v in out.items()})
z = np.array(out["dbz"])
print("RES horários", len(out["time"]), out["time"][0], out["time"][-1])
for a in (35, 45, 55):
    print(f"RES pontos com {a} dBZ ou mais, por horário:", [int((q >= a).sum()) for q in z])
print("RES chuva total média mm", round(float(out["rain"][-1].mean()), 2), "máx", round(float(out["rain"][-1].max()), 1))
