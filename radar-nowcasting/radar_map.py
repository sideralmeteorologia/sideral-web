#!/usr/bin/env python3
"""PNG cartográfico do radar: fundo escuro, municípios, estados, países e escala no topo.

Usa apenas numpy + matplotlib e os limites empacotados em data/boundaries.npz
(gerados por scripts/build_radar_boundaries.py a partir do IBGE e do Natural Earth).
Não baixa nada na hora de renderizar.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import math

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.colors import LinearSegmentedColormap, ListedColormap, Normalize
import matplotlib.patheffects as pe

NODATA = -9999.0
WIDTH_PX, HEIGHT_PX, DPI = 1400, 815, 100
BAR_PX = 22
BOUNDARIES = Path(__file__).with_name("data") / "boundaries.npz"
BRT = timezone(timedelta(hours=-3))  # Brasília, sem horário de verão desde 2019

BG = "#000000"
MUNICIPAL = (1.0, 1.0, 1.0, 0.42)
PROVINCE = (0.75, 0.75, 0.75, 0.45)
STATE = "#e3a33a"
COUNTRY = "#ffffff"
SITE = "#22d3ee"


def _palette(stops):
    lo, hi = stops[0][0], stops[-1][0]
    return LinearSegmentedColormap.from_list(
        "sideral", [((v - lo) / (hi - lo), c) for v, c in stops], N=512), lo, hi


# Paleta própria da Sideral para refletividade (-30 a 90 dBZ): cinzas para ecos
# fracos/ar claro, azuis até 20, verdes, amarelo-laranja-vermelho no convectivo,
# magenta/roxo no granizo e branco/ciano nos extremos.
DBZ_STOPS = [
    (-30, "#26262e"), (-10, "#77778a"), (0, "#a9d3ee"), (10, "#3f86d6"),
    (20, "#18b548"), (30, "#0b7d2a"), (35, "#f2e51b"), (40, "#f5a516"),
    (45, "#ff6a00"), (50, "#d8141b"), (55, "#8f0012"), (60, "#ff5ad6"),
    (65, "#c425e3"), (70, "#7417c7"), (75, "#f4f4f4"), (80, "#71eef7"), (90, "#123d44"),
]
# Produtos derivados: a escala começa numa cor clara e contrastante; o zero (dado
# presente, sem sinal) é desenhado à parte em cinza, como cobertura do radar.
STOPS = {
    "dBZ": DBZ_STOPS,
    "VIL": [(0, "#8cc8ff"), (5, "#2f7fd1"), (10, "#18b548"), (20, "#f2e51b"),
            (30, "#ff6a00"), (45, "#d8141b"), (60, "#ff5ad6"), (70, "#f4f4f4")],
    "ET": [(0, "#8cc8ff"), (3, "#3f86d6"), (6, "#18b548"), (9, "#f2e51b"),
           (12, "#ff6a00"), (14, "#d8141b"), (16, "#ff5ad6"), (18, "#f4f4f4")],
    "MESH": [(0, "#9af5a5"), (10, "#18b548"), (20, "#f2e51b"), (30, "#ff6a00"),
             (45, "#d8141b"), (60, "#ff5ad6"), (75, "#f4f4f4")],
    "POSH": [(0, "#9af5a5"), (20, "#18b548"), (40, "#f2e51b"), (60, "#ff6a00"),
             (80, "#d8141b"), (100, "#ff5ad6")],
    "RR": [(0, "#9fd0ff"), (1, "#3f86d6"), (5, "#18b548"), (10, "#f2e51b"),
           (25, "#ff6a00"), (50, "#d8141b"), (75, "#ff5ad6"), (100, "#f4f4f4")],
    "CHUVA": [(0, "#9fd0ff"), (5, "#3f86d6"), (10, "#18b548"), (25, "#f2e51b"),
              (50, "#ff6a00"), (75, "#d8141b"), (100, "#ff5ad6"), (150, "#9b30ff"), (200, "#f4f4f4")],
}
PALETTE_KEY = {"ET30": "ET", "ET50": "ET", "H45": "ET", "POH": "POSH",
               "CHUVA_1H": "CHUVA", "CHUVA_24H": "CHUVA"}
ZERO_GRAY = (0.42, 0.42, 0.46, 0.55)
TITLES = {
    "COMPOSTA": "Refletividade composta (máx. CAPPI)", "CREF": "Refletividade composta (máx. CAPPI)",
    "VIL": "VIL parcial", "ET": "Topo de eco 18 dBZ", "MESH": "Granizo: tamanho máx. estimado (MESH)",
    "POSH": "Granizo severo: probabilidade (POSH)", "RR": "Taxa de chuva estimada",
    "ET30": "Topo de eco 30 dBZ", "ET50": "Topo de eco 50 dBZ", "H45": "Altura do eco de 45 dBZ (H45)",
    "POH": "Probabilidade de granizo (POH)", "LCR_BAIXA": "Refletividade camada baixa (até 7,3 km)",
    "LCR_MEDIA": "Refletividade camada média (7,3–10,1 km)", "LCR_ALTA": "Refletividade camada alta (acima de 10,1 km)",
    "CHUVA_1H": "Chuva acumulada em 1 h (estimada)", "CHUVA_24H": "Chuva acumulada em 24 h (estimada)",
}
TICK_STEP = {"dBZ": 10, "VIL": 10, "ET": 2, "MESH": 10, "POSH": 20, "RR": 10, "CHUVA": 25}
DBZ_NAMES = ("COMPOSTA", "CREF", "LCR_BAIXA", "LCR_MEDIA", "LCR_ALTA")


def is_dbz(product: str) -> bool:
    return product.startswith("Z_") or product in DBZ_NAMES


def palette_for(product: str):
    key = "dBZ" if is_dbz(product) else PALETTE_KEY.get(product, product)
    if key not in STOPS:
        key = "dBZ"
    cmap, lo, hi = _palette(STOPS[key])
    return key, cmap, lo, hi


@lru_cache(maxsize=1)
def load_boundaries(path: Path = BOUNDARIES) -> dict[str, list[np.ndarray]]:
    data = np.load(path)
    out = {}
    for layer in ("municipios", "estados", "paises", "provincias"):
        xy, off = data[f"{layer}_xy"], data[f"{layer}_off"]
        out[layer] = [xy[off[i]:off[i + 1]] for i in range(len(off) - 1)]
    return out


def _clip_lines(lines, west, south, east, north):
    keep = []
    for xy in lines:
        if xy[:, 0].max() < west or xy[:, 0].min() > east or xy[:, 1].max() < south or xy[:, 1].min() > north:
            continue
        keep.append(xy)
    return keep


def _masked(grid, product):
    grid = np.asarray(grid, dtype=np.float32)
    bad = (grid == NODATA) | ~np.isfinite(grid)
    if not is_dbz(product):
        bad |= grid <= 0  # zero vai para a camada cinza
    return np.ma.masked_where(bad, grid)


def _zero_layer(grid, product):
    """Pixels com dado e valor 0 (sem chuva/granizo/eco) em produtos derivados."""
    grid = np.asarray(grid, dtype=np.float32)
    if is_dbz(product):
        return None
    zero = np.isfinite(grid) & (grid != NODATA) & (grid <= 0)
    return np.ma.masked_where(~zero, np.ones_like(grid)) if zero.any() else None


# Modo polar (mesma ideia do shader RADAR_VALUE_FS do site): cada pixel da imagem
# recebe o valor da grade no centro da sua célula polar de POLAR_AZ_DEG x POLAR_GATE_KM
# em volta do radar, com amostragem NEAREST, dando o visual "blocado" do NEXRAD.
# É só desenho: a fonte continua sendo o CAPPI cartesiano de 1 km.
POLAR_AZ_DEG = 0.5
POLAR_GATE_KM = 1.0
POLAR_LABEL = "Modo Super Res (visual polar 0,5° × 1 km) · dados CAPPI 1 km do INPE"


def sample_raster(grid, lat, lon, site, extent, shape, polar=True,
                  az_deg=POLAR_AZ_DEG, gate_km=POLAR_GATE_KM):
    """Amostra a grade (NEAREST) nos pixels de uma imagem norte-para-cima.

    extent = (oeste, leste, sul, norte); shape = (linhas, colunas).
    Fora da grade: NaN. Com polar=True, cada pixel usa o centro da célula polar.
    """
    grid = np.asarray(grid, dtype=np.float32)
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    west, east, south, north = extent
    rows, cols = shape
    py = north - (np.arange(rows) + 0.5) * (north - south) / rows
    px = west + (np.arange(cols) + 0.5) * (east - west) / cols
    plon, plat = np.meshgrid(px, py)
    if polar:
        lat0, lon0 = site
        kx = 111.32 * math.cos(math.radians(lat0))
        dx = (plon - lon0) * kx
        dy = (plat - lat0) * 111.32
        r = np.hypot(dx, dy)
        az = np.degrees(np.arctan2(dx, dy)) % 360.0
        azq = np.radians((np.floor(az / az_deg) + 0.5) * az_deg)
        rq = (np.floor(r / gate_km) + 0.5) * gate_km
        plon = lon0 + np.sin(azq) * rq / kx
        plat = lat0 + np.cos(azq) * rq / 111.32
    dlat = (lat[-1] - lat[0]) / (len(lat) - 1)
    dlon = (lon[-1] - lon[0]) / (len(lon) - 1)
    i = np.rint((plat - lat[0]) / dlat).astype(np.int64)
    j = np.rint((plon - lon[0]) / dlon).astype(np.int64)
    inside = (i >= 0) & (i < len(lat)) & (j >= 0) & (j < len(lon))
    out = np.full(shape, np.nan, dtype=np.float32)
    out[inside] = grid[i[inside], j[inside]]
    return out


def _draw_raster(ax, raster, extent, product, cmap, norm, z):
    raster = np.where(np.isnan(raster), NODATA, raster).astype(np.float32)
    zero = _zero_layer(raster, product)
    if zero is not None:
        ax.imshow(zero, extent=extent, origin="upper", cmap=ListedColormap([ZERO_GRAY]),
                  vmin=0, vmax=1, interpolation="nearest", aspect="auto", zorder=z)
    ax.imshow(_masked(raster, product), extent=extent, origin="upper", cmap=cmap, norm=norm,
              interpolation="nearest", aspect="auto", zorder=z + 0.5)


def _time_label(timestamp: str) -> str:
    t = datetime.strptime(timestamp, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    return f"{t.astimezone(BRT):%d/%m %H:%M} BRT  ·  {t:%H:%M} UTC"


def render_radar_map(path: Path, grid, lat, lon, *, product: str, unit: str, radar: str,
                     timestamp: str, site: tuple[float, float], status: str = "",
                     method: dict | None = None, neighbours: list[dict] | None = None,
                     sites: list[dict] | None = None, view_radius_km: float | None = None,
                     polar: bool = True) -> Path:
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    site_lat, site_lon = site
    coslat = math.cos(math.radians(site_lat))
    half_lat_km = (lat.max() - lat.min()) * 111.32 / 2
    half_lon_km = (lon.max() - lon.min()) * 111.32 * coslat / 2
    grid_radius_km = max(50.0, min(half_lat_km, half_lon_km))
    if view_radius_km is None:
        view_radius_km = grid_radius_km
    # Vista: altura útil (abaixo da escala) ~2,6 raios, largura pela proporção da imagem.
    map_h_px = HEIGHT_PX - BAR_PX
    half_h_deg = 1.3 * view_radius_km / 111.32
    half_w_deg = half_h_deg * (WIDTH_PX / map_h_px) / coslat
    south, north = site_lat - half_h_deg, site_lat + half_h_deg
    west, east = site_lon - half_w_deg, site_lon + half_w_deg
    north_full = north + (north - south) * BAR_PX / map_h_px  # espaço da escala no topo

    key, cmap, vmin, vmax = palette_for(product)
    cmap = cmap.with_extremes(bad=(0, 0, 0, 0))
    norm = Normalize(vmin=vmin, vmax=vmax)

    fig = plt.figure(figsize=(WIDTH_PX / DPI, HEIGHT_PX / DPI), dpi=DPI, facecolor=BG)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_facecolor(BG)
    ax.set_xlim(west, east)
    ax.set_ylim(south, north_full)
    ax.set_aspect("auto")
    ax.axis("off")

    map_extent = (west, east, south, north)
    shape = (map_h_px, WIDTH_PX)
    for other in neighbours or []:
        o_lat, o_lon = np.asarray(other["lat"], dtype=float), np.asarray(other["lon"], dtype=float)
        o_site = other.get("site") or ((o_lat.min() + o_lat.max()) / 2, (o_lon.min() + o_lon.max()) / 2)
        _draw_raster(ax, sample_raster(other["grid"], o_lat, o_lon, o_site, map_extent, shape, polar),
                     map_extent, product, cmap, norm, 1)
    _draw_raster(ax, sample_raster(grid, lat, lon, site, map_extent, shape, polar),
                 map_extent, product, cmap, norm, 2)

    layers = load_boundaries()
    for layer, color, width, z in (("municipios", MUNICIPAL, 0.35, 3), ("provincias", PROVINCE, 0.6, 3),
                                   ("estados", STATE, 1.3, 4), ("paises", COUNTRY, 1.8, 5)):
        lines = _clip_lines(layers[layer], west, south, east, north_full)
        ax.add_collection(LineCollection(lines, colors=[color], linewidths=width, zorder=z))

    # Limite da grade do radar principal (não é o alcance quantitativo publicado).
    theta = np.linspace(0, 2 * np.pi, 361)
    ax.plot(site_lon + grid_radius_km / (111.32 * coslat) * np.sin(theta),
            site_lat + grid_radius_km / 111.32 * np.cos(theta),
            color=(1, 1, 1, 0.25), lw=0.8, ls=(0, (4, 4)), zorder=5)

    for s in sites or []:
        main = s["name"] == radar
        ax.scatter([s["lon"]], [s["lat"]], s=150 if main else 70, c=SITE,
                   edgecolors="white", linewidths=1.6 if main else 1.0, zorder=7)

    # Escala horizontal no topo, com os valores dentro da barra.
    bar_bottom = north
    ramp = np.linspace(vmin, vmax, 1024)[None, :]
    ax.imshow(ramp, extent=(west, east, bar_bottom, north_full), cmap=cmap, norm=norm,
              aspect="auto", zorder=8, interpolation="bilinear")
    step = TICK_STEP[key]
    stroke = [pe.withStroke(linewidth=2.2, foreground="black")]
    centre, gap = (west + east) / 2, (east - west) * 0.11  # área da caixa de horário
    for v in np.arange(math.ceil(vmin / step) * step, vmax + 1e-9, step):
        x = west + (v - vmin) / (vmax - vmin) * (east - west)
        if abs(x - centre) < gap:
            continue
        label = f"{v:g}{unit}" if v == vmax else f"{v:g}"
        ha = "left" if v == vmin else ("right" if v == vmax else "left")
        ax.text(x + (east - west) * (0.002 if ha == "left" else -0.002), (bar_bottom + north_full) / 2,
                label, color="white", fontsize=9, ha=ha, va="center", zorder=9, path_effects=stroke)

    if (vmax - vmin) % step:
        ax.text(east - (east - west) * 0.002, (bar_bottom + north_full) / 2, unit, color="white",
                fontsize=9, ha="right", va="center", zorder=9, path_effects=stroke)
    ax.text((west + east) / 2, (bar_bottom + north_full) / 2, _time_label(timestamp), color="white",
            fontsize=10, ha="center", va="center", zorder=10,
            bbox=dict(boxstyle="round,pad=0.35", fc=(0.08, 0.08, 0.1, 0.92), ec=(1, 1, 1, 0.25)))

    title = TITLES.get(product) or (f"Refletividade CAPPI {int(product[2:4])} km" if product.startswith("Z_") else product)
    if (method or {}).get("timeCoverage") is not None and method["timeCoverage"] < 0.9:
        title += f" — cobertura {method['timeCoverage']:.0%} da janela"
    ax.text(west + (east - west) * 0.008, south + (north - south) * 0.012,
            f"{radar.replace('_', ' ').upper()}  ·  {title}  ·  {status}",
            color="white", fontsize=10, ha="left", va="bottom", zorder=10, path_effects=stroke)
    note = (method or {}).get("method", "")
    if polar:
        note = f"{POLAR_LABEL}  ·  {note}" if note else POLAR_LABEL
    if note:
        ax.text(west + (east - west) * 0.008, south + (north - south) * 0.040, note,
                color=(1, 1, 1, 0.7), fontsize=7.5, ha="left", va="bottom", zorder=10, path_effects=stroke)
    ax.text(east - (east - west) * 0.008, south + (north - south) * 0.012, "sideralmeteorologia",
            color="white", fontsize=10, ha="right", va="bottom", zorder=10,
            bbox=dict(boxstyle="round,pad=0.35", fc=(0, 0, 0, 0.75), ec="none"))

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=DPI, facecolor=BG, metadata={
        "Title": f"Sideral Radar {radar} {product} {timestamp}",
        "Description": f"{status}; {unit}; {note}; limites IBGE/Natural Earth",
    })
    plt.close(fig)
    return path
