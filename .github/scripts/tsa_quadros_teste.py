#!/usr/bin/env python3
"""TEMPORÁRIO: extrai a refletividade composta de cada quadro do TSA. Uso: tsa_quadros_teste.py <produtos> <saída>"""
import sys
from pathlib import Path
import numpy as np
root, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
frames = sorted(p for p in root.rglob("*.npz") if "sounding" not in p.as_posix() and not p.name.startswith("vertical"))
for p in frames:
    with np.load(p) as d:
        if "reflectivity_composite_dbz" not in d.files:
            continue
        np.savez_compressed(out / f"frames_{p.stem}.npz",
                            reflectivity_composite_dbz=np.asarray(d["reflectivity_composite_dbz"], dtype=np.float16),
                            lat=np.asarray(d["lat"], dtype=np.float32), lon=np.asarray(d["lon"], dtype=np.float32))
        print(p.relative_to(root))
