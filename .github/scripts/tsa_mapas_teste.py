#!/usr/bin/env python3
"""Mapas do segmento de teste do TSA (impressos em base64 no log). Uso: tsa_mapas_teste.py <produtos> <saída>"""
from __future__ import annotations
import sys
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import cartopy.crs as ccrs
import cartopy.feature as cfeature

root, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
frames = sorted(p for p in root.rglob("*.npz") if "sounding" not in p.as_posix() and not p.name.startswith("vertical"))
print("quadros:", [p.name for p in frames])
REFL = mcolors.ListedColormap(["#04e9e7", "#019ff4", "#0300f4", "#02fd02", "#01c501", "#008e00", "#fdf802",
                               "#e5bc00", "#fd9500", "#fd0000", "#d40000", "#bc0000", "#f800fd", "#9854c6"])
REFL_B = mcolors.BoundaryNorm(list(range(5, 76, 5)), REFL.N)
STATES = cfeature.NaturalEarthFeature("cultural", "admin_1_states_provinces_lines", "10m", facecolor="none")

def field(d, *names):
    for n in names:
        if n in d.files:
            a = np.asarray(d[n], dtype=float)
            return np.where(np.isfinite(a), a, np.nan)
    return None

def draw(d, panels, title, name, ncols=3):
    lat, lon = d["lat"], d["lon"]
    rows = -(-len(panels) // ncols)
    fig = plt.figure(figsize=(5.2 * ncols, 5.6 * rows))
    for i, (label, keys, kw) in enumerate(panels):
        ax = fig.add_subplot(rows, ncols, i + 1, projection=ccrs.PlateCarree())
        ax.set_extent([float(lon.min()), float(lon.max()), float(lat.min()), float(lat.max())], ccrs.PlateCarree())
        a = field(d, *keys)
        kw = dict(kw); scale = kw.pop("scale", 1); mask = kw.pop("mask", None)
        if a is None:
            ax.text(0.5, 0.5, "ausente", transform=ax.transAxes, ha="center")
        else:
            a = a * scale
            if mask is not None: a = np.ma.masked_less(a, mask)
            m = ax.pcolormesh(lon, lat, a, transform=ccrs.PlateCarree(), shading="auto", **kw)
            fig.colorbar(m, ax=ax, orientation="horizontal", pad=0.03, fraction=0.05)
            ok = np.isfinite(np.ma.filled(a, np.nan))
            if ok.any(): label += f"  (máx {np.nanmax(np.ma.filled(a, np.nan)):.4g})"
        ax.coastlines("10m", linewidth=0.7); ax.add_feature(STATES, linewidth=0.5, edgecolor="k")
        ax.add_feature(cfeature.BORDERS, linewidth=0.7)
        ax.set_title(label, fontsize=10)
    fig.suptitle(title, fontsize=13); fig.tight_layout()
    fig.savefig(out / name, dpi=70); plt.close(fig); print("gerada", name)

last = frames[-1]
with np.load(last) as d:
    print("campos:", sorted(d.files))
    t = last.stem
    draw(d, [
        ("Refletividade composta (dBZ)", ["reflectivity_composite_dbz"], dict(cmap=REFL, norm=REFL_B, mask=5)),
        ("Refletividade máx. na hora (dBZ)", ["reflectivity_column_max_dbz"], dict(cmap=REFL, norm=REFL_B, mask=5)),
        ("Chuva acumulada F000→ (mm)", ["rain_total_mm"], dict(cmap="YlGnBu", vmin=0, vmax=60, mask=0.5)),
        ("Temperatura 2 m (°C)", ["t2_c"], dict(cmap="RdYlBu_r", vmin=10, vmax=40)),
        ("Ponto de orvalho 2 m (°C)", ["td2_c"], dict(cmap="BrBG", vmin=5, vmax=28)),
        ("Pressão ao nível do mar (hPa)", ["slp_hpa", "severe_mslp"], dict(cmap="viridis", vmin=1000, vmax=1018)),
        ("Rajada 10 m, método UPP (m/s)", ["severe_windGust10m"], dict(cmap="plasma", vmin=0, vmax=30)),
        ("Água precipitável (mm)", ["severe_pwat"], dict(cmap="GnBu", vmin=20, vmax=75)),
        ("Theta-e 850 hPa (K)", ["severe_thetaE850"], dict(cmap="Spectral_r", vmin=325, vmax=370)),
    ], f"TSA WRF 3 km — superfície e radar — {t}", "1-superficie.png")
    draw(d, [
        ("MLCAPE (J/kg)", ["severe_mlcape"], dict(cmap="magma_r", vmin=0, vmax=5000)),
        ("SBCAPE (J/kg)", ["severe_sbcape"], dict(cmap="magma_r", vmin=0, vmax=6000)),
        ("CIN (J/kg)", ["severe_cin"], dict(cmap="Blues_r", vmin=-300, vmax=0)),
        ("DCAPE (J/kg)", ["severe_dcape"], dict(cmap="PuRd", vmin=0, vmax=1600)),
        ("Lapse rate 700-500 (K/km)", ["severe_lapseRate700500"], dict(cmap="YlOrRd", vmin=5, vmax=8)),
        ("Lapse rate 0-3 km (K/km)", ["severe_lapseRate03"], dict(cmap="YlOrRd", vmin=4, vmax=9.5)),
        ("Cisalhamento 0-6 km (m/s)", ["severe_bulkShear06"], dict(cmap="cividis", vmin=0, vmax=30)),
        ("Cisalhamento efetivo (m/s)", ["severe_effectiveBulkShear"], dict(cmap="cividis", vmin=0, vmax=30)),
        ("SRH 0-3 km (m²/s², negativo = ciclônico)", ["severe_srh03"], dict(cmap="RdBu", vmin=-400, vmax=400)),
        ("SRH efetivo (m²/s²)", ["severe_effectiveSrh"], dict(cmap="RdBu", vmin=-400, vmax=400)),
        ("SRH 0-500 m (m²/s²)", ["severe_srh500m"], dict(cmap="RdBu", vmin=-200, vmax=200)),
        ("LCL (m)", ["severe_lclHeight"], dict(cmap="terrain", vmin=0, vmax=2500)),
    ], f"TSA WRF 3 km — ambiente — {t}", "2-ambiente.png")
    draw(d, [
        ("STP efetivo", ["severe_stpEffective"], dict(cmap="hot_r", vmin=0, vmax=4)),
        ("STP fixo", ["severe_stp"], dict(cmap="hot_r", vmin=0, vmax=4)),
        ("SCP", ["severe_scp"], dict(cmap="hot_r", vmin=0, vmax=20)),
        ("SHIP", ["severe_ship"], dict(cmap="YlGnBu", vmin=0, vmax=1.5)),
        ("HAILCAST diâmetro máx. (mm)", ["severe_hailcastDiameterMax"], dict(cmap="gist_ncar", vmin=0, vmax=40, mask=1)),
        ("Granizo NSSL: diâmetro máx. coluna (mm)", ["severe_hailDiameterColumnMax"], dict(cmap="gist_ncar", vmin=0, vmax=40, scale=1000, mask=1)),
        ("Granizo NSSL: diâmetro máx. superfície (mm)", ["severe_hailDiameterLowestLevelMax"], dict(cmap="gist_ncar", vmin=0, vmax=30, scale=1000, mask=1)),
        ("Massa de granizo na coluna (kg/m²)", ["severe_hailColumnMass"], dict(cmap="BuPu", vmin=0, vmax=3, mask=0.01)),
        ("Graupel integrado na coluna (kg/m²)", ["severe_graupelColumnIntegral"], dict(cmap="BuPu", vmin=0, vmax=20, mask=0.1)),
        ("Helicidade de corrente ascendente 2-5 km (m²/s²)", ["severe_updraftHelicity25"], dict(cmap="RdBu", vmin=-80, vmax=80)),
        ("Corrente ascendente máx. (m/s)", ["severe_updraftVelocityMax"], dict(cmap="inferno_r", vmin=0, vmax=30, mask=1)),
        ("Helicidade máx. na hora 2-5 km (positivo = ciclônico)", ["severe_updraftHelicityMax"], dict(cmap="RdBu_r", vmin=-150, vmax=150)),
        ("W médio na coluna (m/s)", ["severe_columnMeanVerticalVelocity"], dict(cmap="RdBu_r", vmin=-2, vmax=2)),
    ], f"TSA WRF 3 km — tempestades e granizo — {t}", "3-severos.png")

lat = lon = None
fig = plt.figure(figsize=(5.2 * len(frames), 5.8))
for i, p in enumerate(frames):
    with np.load(p) as d:
        ax = fig.add_subplot(1, len(frames), i + 1, projection=ccrs.PlateCarree())
        lat, lon = d["lat"], d["lon"]
        ax.set_extent([float(lon.min()), float(lon.max()), float(lat.min()), float(lat.max())], ccrs.PlateCarree())
        a = np.ma.masked_less(field(d, "reflectivity_composite_dbz"), 5)
        m = ax.pcolormesh(lon, lat, a, transform=ccrs.PlateCarree(), cmap=REFL, norm=REFL_B, shading="auto")
        ax.coastlines("10m", linewidth=0.7); ax.add_feature(STATES, linewidth=0.5, edgecolor="k"); ax.add_feature(cfeature.BORDERS, linewidth=0.7)
        ax.set_title(p.stem, fontsize=10)
fig.colorbar(m, ax=fig.axes, orientation="horizontal", fraction=0.04, pad=0.04, label="dBZ")
fig.suptitle("TSA WRF 3 km — refletividade composta a cada hora", fontsize=13)
fig.savefig(out / "0-refletividade-horaria.png", dpi=90); plt.close(fig); print("gerada 0-refletividade-horaria.png")

import base64
for png in sorted(out.glob("*.png")):
    print(f"=====PNG {png.name}=====")
    print(base64.b64encode(png.read_bytes()).decode())
    print(f"=====FIM {png.name}=====")
