#!/usr/bin/env python3
"""Confere um segmento do TSA: índices severos, granizo da NSSL e soundings. Uso: check_products.py <pasta>"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np

# Precisam ter valor em qualquer situação; os outros podem faltar sem instabilidade.
ALWAYS = ("srh500m", "dcape", "lapseRate03", "lapseRate700500", "updraftHelicity03", "updraftHelicity25",
          "hailColumnMass", "hailcastDiameterMax", "ship", "stpEffective",
          "windGust10m", "graupelColumnIntegral", "columnMeanVerticalVelocity", "updraftHelicityMax")
EDGE = int(os.environ.get("WRF_SEVERE_EDGE_POINTS") or 10)


def main() -> None:
    root = Path(sys.argv[1])
    lines, problems = ["| Variável | Válidos | Mínimo | Máximo |", "|---|---|---|---|"], []
    npz = sorted(root.rglob("*.npz"))
    severe = {}
    for path in npz:                                   # fica o último horário com campos severos
        with np.load(path) as frame:
            found = {k[7:]: frame[k].astype(float) for k in frame.files if k.startswith("severe_")}
        severe = found or severe
    if severe:
        for name in sorted(set(severe) | set(ALWAYS)):
            a = severe.get(name)
            ok = np.isfinite(a) if a is not None else np.zeros(1, bool)
            lines.append(f"| {name} | {100 * ok.mean():.0f}% | {a[ok].min():.4g} | {a[ok].max():.4g} |" if ok.any()
                         else f"| {name} | 0% | | |")
            if name in ALWAYS and not ok.any():
                problems.append(f"{name} sem nenhum valor")
        band = np.ones(severe["stp"].shape, bool); band[EDGE:-EDGE, EDGE:-EDGE] = False
        leaked = sorted(n for n, a in severe.items() if np.isfinite(a[band]).any())
        if leaked:
            problems.append("valores na faixa da borda: " + ", ".join(leaked))
        uh = severe.get("updraftHelicityMax")
        if uh is not None and np.isfinite(uh).any():
            lines.append(f"\nHelicidade máx. (positivo = ciclônico): {np.nanmin(uh):.0f} a {np.nanmax(uh):.0f} m²/s²")
    else:
        problems.append("nenhum quadro com índices severos")
    sounding = [p for p in npz if "sounding" in p.as_posix().lower()]
    if not sounding:
        problems.append("nenhuma sondagem gerada")
    size = lambda paths: sum(p.stat().st_size for p in paths) / 1e6
    lines += ["", f"Sondagens: {len(sounding)} arquivos, {size(sounding):.0f} MB. "
                  f"Produtos: {size(p for p in root.rglob('*') if p.is_file()):.0f} MB."]
    lines += [f"- **Problema:** {p}" for p in problems]
    text = "\n".join(lines)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write("### Produtos do segmento\n\n" + text + "\n")
    if problems:
        raise SystemExit("; ".join(problems))


if __name__ == "__main__":
    main()
