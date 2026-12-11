#!/usr/bin/env python3
"""Sideral CAPPI processor: observed Z levels and estimated/derived products."""
from __future__ import annotations
import argparse, json, os, struct, tempfile, warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from typing import Any
import numpy as np
import xarray as xr
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import Normalize
import pyart

STAC_URL = "https://data.inpe.br/bdc/stac/v1/"
COLLECTION = "br-weather-radar-cappi-1"
NODATA = np.float32(-9999.0)
MAGIC = b"SRGRID01"
HEADER = struct.Struct("<8sHHIIff16s16s16s8s8sfdddd8s")  # 136 bytes
ET_THRESHOLD_DBZ = 18.0
MP_A, MP_B = 200.0, 1.6
# Z-R por regime: Marshall-Palmer (estratiforme/continental) e Rosenfeld et al.
# (1993) para chuva tropical quente-marítima no litoral do Nordeste.
ZR_CONVECTIVE = (300.0, 1.4)   # WSR-88D convectivo
ZR_CONVECTIVE_BY_RADAR = {"natal": (250.0, 1.2), "maceio": (250.0, 1.2), "salvador": (250.0, 1.2)}
GRID_KM = 1.0                  # espaçamento da grade cappi15l do INPE
STEINER_BG_RADIUS_KM = 11.0
CLEAR_AIR_MAX_DBZ = 20.0
VILD_MIN_VIL = 1.0             # kg/m²
VILD_MIN_ET_KM = 3.0
RR_MIN_DBZ = 15.0   # abaixo disso a taxa é 0 (ar claro e eco fraco não viram chuva)
RR_MAX_DBZ = 53.0   # teto de granizo do PPS/NEXRAD (Fulton et al. 1998)
VIL_MAX_DBZ = 56.0  # teto de granizo do VIL (Greene & Clark 1972; NEXRAD)
# Isotermas de 0 °C e -20 °C (km) usadas no MESH/POSH quando não há valor do
# modelo para o radar. Podem ser sobrescritas com --isotherms ou RADAR_ISOTHERMS.
DEFAULT_ISOTHERMS_KM = (4.0, 7.0)
DBZ_PRODUCTS = ("CREF", "COMPOSTA", "LCR_BAIXA", "LCR_MEDIA", "LCR_ALTA")
# Tabela de POH do WSR-88D (Witt et al. 1998): delta H (km) -> probabilidade (%).
POH_DELTA_H_KM = [1.625, 1.875, 2.125, 2.375, 2.625, 2.925, 3.3, 3.75, 4.225, 4.75, 5.5]
POH_PERCENT = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
# Camadas da refletividade por camada (NEXRAD LRM): 0-24 kft, 24-33 kft, 33-60 kft.
LCR_LAYERS_M = {"LCR_BAIXA": (0, 7300), "LCR_MEDIA": (7300, 10100), "LCR_ALTA": (10100, 18300)}
# Controle de qualidade (o cappi15l do INPE chega sem filtro de ruído).
QC_SPECKLE_WINDOW = 5        # janela (pixels de ~1 km) para contar vizinhos com dado
QC_SPECKLE_MIN_VALID = 8     # mínimo de vizinhos com dado na janela 5x5 (de 25)
QC_SPOKE_MIN_RANGE_KM = 10.0
QC_SPOKE_MIN_COVER = 0.15    # fração do raio com eco para um azimute de 1° ser suspeito
QC_SPOKE_MIN_EXCESS = 0.12   # quanto acima dos azimutes vizinhos
QC_HAIL_MIN_LOW_DBZ = 30.0   # H45/ET50 só com eco >= 30 dBZ abaixo de 7,3 km na coluna
MAX_AGE_MIN_DEFAULT = 90.0   # scan mais velho que isso não é publicado como "último"
# Acumulados: janela (min) e maior intervalo que um scan pode representar (min).
ACCUM_WINDOWS_MIN = {"CHUVA_1H": 60, "CHUVA_24H": 1440}
ACCUM_MAX_GAP_MIN = 15.0
# Produtos que também ganham o PNG cartográfico (<radar>_<produto>_<ts>_mapa.png).
MAP_PRODUCTS = ("COMPOSTA", "Z_02KM", "Z_03KM", "VIL", "ET", "MESH", "POSH", "RR",
                "ET30", "ET50", "H45", "POH", "LCR_BAIXA", "LCR_MEDIA", "LCR_ALTA",
                "CHUVA_1H", "CHUVA_24H")
# Quadros de zoom em volta do radar, onde as células polares de 0,5° ficam visíveis.
ZOOM_PRODUCTS = ("COMPOSTA", "Z_02KM", "RR", "CHUVA_1H")
ZOOM_RADIUS_KM = 60.0
# Produtos desta versão: vão para a branch raw; a release continua com o conjunto
# anterior para não aumentar o número de uploads (limite de criação do GitHub).
RAW_ONLY_PRODUCTS = ("ET30", "ET50", "H45", "POH", "LCR_BAIXA", "LCR_MEDIA", "LCR_ALTA",
                     "CHUVA_1H", "CHUVA_24H")


def get_bytes(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "SideralMeteorologia-RadarProducts/1.0"})
    with urlopen(request, timeout=90) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {url}")
        return response.read()


def item_time(item: dict[str, Any]) -> datetime:
    props = item.get("properties", {})
    value = props.get("datetime") or props.get("start_datetime")
    if not value:
        raise ValueError(f"Item {item.get('id')} sem horário.")
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(timezone.utc)


def latest_multilevel_item(radar: str) -> dict[str, Any]:
    return multilevel_items(radar)[-1]


def multilevel_items(radar: str) -> list[dict[str, Any]]:
    """Itens com cappi15l do radar, do mais antigo ao mais recente (até 1000)."""
    body = json.dumps({
        "collections": [COLLECTION],
        "query": {"radar": {"eq": radar}},
        "limit": 1000,
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
    }).encode("utf-8")
    request = Request(
        STAC_URL + "search", data=body,
        headers={"User-Agent": "SideralMeteorologia-RadarProducts/1.0",
                 "Content-Type": "application/json", "Accept": "application/geo+json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=45) as response:
            features = json.loads(response.read().decode("utf-8")).get("features", [])
    except Exception as search_error:
        fallback_url = f"{STAC_URL}collections/{COLLECTION}/items?limit=1000"
        try:
            with urlopen(Request(fallback_url, headers={"User-Agent": "SideralMeteorologia-RadarProducts/1.0"}),
                         timeout=45) as response:
                features = json.loads(response.read().decode("utf-8")).get("features", [])
        except Exception as fallback_error:
            raise RuntimeError(
                f"STAC INPE indisponível; busca={search_error}; fallback={fallback_error}"
            ) from fallback_error
        features = [
            item for item in features
            if str(item.get("properties", {}).get("radar", "")).lower() == radar.lower()
        ]
    if not features:
        fallback_url = f"{STAC_URL}collections/{COLLECTION}/items?limit=1000"
        with urlopen(Request(fallback_url, headers={"User-Agent": "SideralMeteorologia-RadarProducts/1.0"}),
                     timeout=45) as response:
            fallback_features = json.loads(response.read().decode("utf-8")).get("features", [])
        features = [
            item for item in fallback_features
            if str(item.get("properties", {}).get("radar", "")).lower() == radar.lower()
        ]
    features = [
        item for item in features
        if str(item.get("properties", {}).get("radar", "")).lower() == radar.lower()
        and "cappi15l" in item.get("assets", {})
    ]
    if not features:
        raise RuntimeError(f"Nenhum item com cappi15l encontrado para radar={radar}.")
    unique = {item.get("id"): item for item in features}
    return sorted(unique.values(), key=item_time)

def _coord(ds, names):
    for name in names:
        if name in ds.coords:
            return np.asarray(ds.coords[name].values, dtype=float).squeeze()
        if name in ds.variables and ds[name].ndim <= 2:
            return np.asarray(ds[name].values, dtype=float).squeeze()
    raise ValueError(f"Coordenada ausente: {names}")


def load_cappi15l(payload: bytes):
    with tempfile.NamedTemporaryFile(suffix=".nc") as tmp:
        tmp.write(payload); tmp.flush()
        with xr.open_dataset(tmp.name, decode_cf=True, mask_and_scale=True) as ds:
            if "dbz" not in ds:
                raise ValueError("NetCDF sem variável dbz.")
            field = ds["dbz"]
            if "time" in field.dims:
                field = field.isel(time=0)
            if "sfc" not in field.dims:
                raise ValueError("NetCDF sem níveis CAPPI na dimensão sfc.")
            field = field.transpose("sfc", "lat", "lon")
            masked = np.ma.asarray(field.values, dtype=np.float32)
            data = np.asarray(np.ma.filled(masked, NODATA), dtype=np.float32)
            data[(~np.isfinite(data)) | (data <= -90) | (data > 100)] = NODATA
            lat, lon = _coord(ds, ("lat", "latitude")), _coord(ds, ("lon", "longitude"))
            levels = _coord(ds, ("sfc", "altitude", "height"))
            units = str(ds["sfc"].attrs.get("units", "")).lower()
            levels_assumed = False
            if levels.size != data.shape[0] or (
                not units and np.allclose(levels, np.arange(levels.size))
            ):
                # Coordenada ausente ou só um índice 0..n-1: o cappi15l do INPE
                # documenta níveis de 2 a 16 km a cada 1 km. Sem isso, um índice
                # seria lido como km e todos os níveis cairiam 2 km.
                print(f"AVISO: coordenada sfc sem altitude ({levels.tolist()} units={units!r}); "
                      "assumindo 2 km + 1 km por nível.", flush=True)
                levels = np.arange(2000, 2000 + 1000 * data.shape[0], 1000, dtype=float)
                levels_assumed = True
            elif "km" in units or (np.nanmax(levels) <= 100 and np.nanmin(levels) >= 0):
                levels = levels * 1000
            if np.nanmax(levels) < 1000:
                raise ValueError(f"Unidade de altitude não reconhecida: {levels}")
            order = np.argsort(levels)
            levels, data = np.asarray(levels[order]), data[order]
            if data.shape != (len(levels), len(lat), len(lon)):
                raise ValueError(f"Dimensões incompatíveis: dbz={data.shape}, lat={lat.shape}, lon={lon.shape}")
            source = {"variable": "dbz", "units": ds["dbz"].attrs.get("units", "dBZ"),
                      "fillValuesSanitized": True, "dimensions": list(ds["dbz"].dims),
                      "levelUnits": units, "levelsAssumed": levels_assumed,
                      "latAscending": bool(lat[-1] > lat[0]),
                      # Para descobrir a referência das alturas (MSL ou acima do radar).
                      "globalAttrs": {k: str(v)[:200] for k, v in ds.attrs.items()},
                      "levelAttrs": {k: str(v)[:200] for k, v in ds["sfc"].attrs.items()} if "sfc" in ds else {}}
    if len(levels) < 2:
        raise ValueError("CAPPI multinível precisa de pelo menos dois níveis.")
    return data, levels, lat, lon, source


def quality_control(dbz: np.ndarray, lat, lon, site=None):
    """Remove ruído do CAPPI: raios de interferência e speckle (pixels isolados).

    1. Interferência: azimutes de 1° em que o eco cobre uma fração do raio muito
       maior que nos azimutes vizinhos (traços retos saindo do radar) são
       removidos em todos os níveis, junto com o azimute de cada lado.
    2. Speckle: em cada nível, pixel com dado e menos de QC_SPECKLE_MIN_VALID
       vizinhos com dado na janela 5x5 é removido.
    Devolve (dbz_filtrado, estatísticas).
    """
    from scipy import ndimage
    dbz = np.array(dbz, dtype=np.float32, copy=True)
    valid = valid_mask(dbz)
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    if site is None:
        site = ((lat.min() + lat.max()) / 2, (lon.min() + lon.max()) / 2)
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    y = (la - site[0]) * 111.32
    x = (lo - site[1]) * 111.32 * np.cos(np.radians(site[0]))
    rng = np.hypot(x, y)
    az = ((np.degrees(np.arctan2(x, y)) + 360.0) % 360.0).astype(int) % 360
    echo = np.any(valid, axis=0)
    ring = rng > QC_SPOKE_MIN_RANGE_KM
    total = np.bincount(az[ring], minlength=360)
    with_echo = np.bincount(az[ring & echo], minlength=360)
    cover = with_echo / np.maximum(total, 1)
    spokes = np.zeros(360, dtype=bool)
    for a in range(360):
        side = [cover[(a + k) % 360] for k in (-8, -7, -6, -5, -4, -3, 3, 4, 5, 6, 7, 8)]
        base = float(np.median(side))
        if cover[a] >= QC_SPOKE_MIN_COVER and cover[a] - base >= QC_SPOKE_MIN_EXCESS and cover[a] >= 3 * base:
            spokes[a] = True
    flagged = spokes | np.roll(spokes, 1) | np.roll(spokes, -1)
    spoke_px = flagged[az] & ring
    removed_spoke = int((valid & spoke_px[None]).sum())
    dbz[:, spoke_px] = NODATA
    valid = valid_mask(dbz)
    removed_speckle = 0
    for k in range(dbz.shape[0]):
        count = ndimage.uniform_filter(valid[k].astype(np.float32), QC_SPECKLE_WINDOW, mode="constant") \
            * QC_SPECKLE_WINDOW ** 2
        lonely = valid[k] & (count < QC_SPECKLE_MIN_VALID - 0.5)
        removed_speckle += int(lonely.sum())
        dbz[k][lonely] = NODATA
    return dbz, {"spokeAzimuthsDeg": [int(a) for a in np.nonzero(flagged)[0]],
                 "removedSpokePixels": removed_spoke, "removedSpecklePixels": removed_speckle}


def valid_mask(dbz: np.ndarray) -> np.ndarray:
    return np.isfinite(dbz) & (dbz != NODATA) & (dbz > -90) & (dbz <= 100)


def echo_top(dbz: np.ndarray, valid: np.ndarray, levels_m: np.ndarray, threshold: float) -> np.ndarray:
    """Altura (km) do nível mais alto com Z >= limiar, interpolada até o limiar.

    Quando o nível de cima tem dado abaixo do limiar, interpola linearmente em dBZ
    (Lakshmanan et al. 2013). Sem dado acima, fica no nível (limite inferior).
    Pixel com dado e sem eco no limiar: 0. Sem dado em nenhum nível: NODATA.
    """
    echo = valid & (dbz >= threshold)
    has_echo = np.any(echo, axis=0)
    out = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    out[np.any(valid, axis=0) & ~has_echo] = 0.0 if threshold > ET_THRESHOLD_DBZ else NODATA
    if not np.any(has_echo):
        return out
    n = len(levels_m)
    top = np.where(echo, np.arange(n)[:, None, None], -1).max(axis=0)
    rows, cols = np.nonzero(has_echo)
    k = top[rows, cols]
    k1 = np.minimum(k + 1, n - 1)
    h_k = levels_m[k] / 1000.0
    z_k = dbz[k, rows, cols].astype(float)
    z_1 = dbz[k1, rows, cols].astype(float)
    interp = (k + 1 < n) & valid[k1, rows, cols] & (z_1 < threshold)
    frac = np.zeros_like(h_k)
    frac[interp] = (z_k[interp] - threshold) / (z_k[interp] - z_1[interp])
    out[rows, cols] = (h_k + frac * (levels_m[k1] - levels_m[k]) / 1000.0).astype(np.float32)
    return out


def convective_mask(z_low: np.ndarray, ok: np.ndarray, grid_km: float = GRID_KM) -> np.ndarray:
    """Classificação convectiva/estratiforme de Steiner, Houze & Yuter (1995).

    Fundo = média de Z linear dos pixels com eco num raio de 11 km. Núcleo
    convectivo: Z >= 40 dBZ ou Z - fundo >= 10 - fundo²/180 (0 acima de 42,43 dBZ).
    Cada núcleo é expandido por 1 a 5 km conforme o fundo.
    """
    from scipy import ndimage
    r = int(round(STEINER_BG_RADIUS_KM / grid_km))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    disk = ((yy ** 2 + xx ** 2) <= r * r).astype(np.float32)
    echo = ok & (z_low >= 0)
    zlin = np.where(echo, np.power(10.0, z_low / 10.0), 0.0)
    total = ndimage.convolve(zlin, disk, mode="constant")
    count = ndimage.convolve(echo.astype(np.float32), disk, mode="constant")
    bg = np.where(count > 0, 10 * np.log10(np.maximum(total / np.maximum(count, 1), 1e-6)), 0.0)
    peak = np.where(bg < 0, 10.0, np.where(bg < 42.43, 10.0 - bg ** 2 / 180.0, 0.0))
    core = echo & ((z_low >= 40.0) | (z_low - bg >= peak))
    out = np.zeros_like(core)
    for radius_km, lo, hi in ((1, -np.inf, 20), (2, 20, 25), (3, 25, 30), (4, 30, 35), (5, 35, np.inf)):
        sel = core & (bg >= lo) & (bg < hi)
        if not sel.any():
            continue
        k = int(round(radius_km / grid_km))
        ky, kx = np.mgrid[-k:k + 1, -k:k + 1]
        out |= ndimage.binary_dilation(sel, structure=(ky ** 2 + kx ** 2) <= k * k)
    return out & ok


def rain_rate(dbz: np.ndarray, levels_m: np.ndarray, radar: str = "", return_class: bool = False):
    """Taxa de chuva no nível CAPPI mais baixo com dado em cada pixel.

    - Z-R por tipo (Steiner 1995): convectivo Z=300R^1,4 (WSR-88D; tropical Z=250R^1,2
      em Natal, Maceió e Salvador), estratiforme Z=200R^1,6 (Marshall-Palmer).
    - Teto de 53 dBZ; taxa 0 abaixo de 15 dBZ.
    - Ar claro: eco entre 15 e 20 dBZ só conta como chuva se houver >= 15 dBZ em
      pelo menos dois níveis da coluna (eco de ar claro e insetos é raso).
    """
    valid = valid_mask(dbz)
    any_data = np.any(valid, axis=0)
    lowest = np.argmax(valid, axis=0)
    z_low = np.take_along_axis(dbz.astype(float), lowest[None], axis=0)[0]
    z_low = np.where(any_data, z_low, -np.inf)
    levels_with_rain = np.sum(valid & (dbz >= RR_MIN_DBZ), axis=0)
    rain = any_data & (z_low >= RR_MIN_DBZ) & ((z_low >= CLEAR_AIR_MAX_DBZ) | (levels_with_rain >= 2))
    conv = convective_mask(np.where(any_data, z_low, 0.0), any_data)
    conv_a, conv_b = ZR_CONVECTIVE_BY_RADAR.get(radar.lower(), ZR_CONVECTIVE)
    a = np.where(conv, conv_a, MP_A)
    b = np.where(conv, conv_b, MP_B)
    rr = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    rr[any_data] = 0.0
    z_lin = np.power(10.0, np.minimum(z_low[rain], RR_MAX_DBZ) / 10.0)
    rr[rain] = np.power(z_lin / a[rain], 1.0 / b[rain]).astype(np.float32)
    zr = {"convective": [conv_a, conv_b], "stratiform": [MP_A, MP_B],
          "convectiveFraction": round(float((conv & rain).sum() / max(rain.sum(), 1)), 3)}
    return (rr, zr, conv & rain) if return_class else (rr, zr)


def poh_from_delta_h(delta_h_km: np.ndarray) -> np.ndarray:
    """POH (%) pela tabela do WSR-88D HDA (Witt et al. 1998, de Waldvogel et al. 1979).

    delta_h = altura do eco de 45 dBZ menos a altura da isoterma de 0 °C (km).
    """
    return np.round(np.interp(delta_h_km, POH_DELTA_H_KM, POH_PERCENT) / 10.0) * 10.0


def calculate_products(dbz: np.ndarray, levels_m: np.ndarray, radar: str = "",
                       isotherms_km: tuple[float, float] | None = None):
    valid = np.isfinite(dbz) & (dbz != NODATA) & (dbz > -90) & (dbz <= 100)
    products = {}
    for i, altitude in enumerate(levels_m):
        km = int(round(float(altitude) / 1000))
        products[f"Z_{km:02d}KM"] = (
            np.where(valid[i], dbz[i], NODATA).astype(np.float32),
            "dBZ", "OBSERVED", float(altitude), {"method": "INPE CAPPI multi-level"},
        )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        cref_raw = np.nanmax(np.where(valid, dbz, np.nan), axis=0)
    any_data = np.any(valid, axis=0)
    cref = np.where(any_data, cref_raw, NODATA).astype(np.float32)

    echo = valid & (dbz >= ET_THRESHOLD_DBZ)
    has_echo = np.any(echo, axis=0)
    et = echo_top(dbz, valid, levels_m, ET_THRESHOLD_DBZ)

    # Partial VIL over the available 2–16 km CAPPI levels only.
    zlin = np.power(10.0, np.clip(dbz.astype(float), -20, VIL_MAX_DBZ) / 10.0)
    lwc = 3.44e-6 * np.power(zlin, 4.0 / 7.0)  # kg m-3
    lwc[~valid] = np.nan
    vil = np.zeros(dbz.shape[1:], dtype=float)
    covered = np.zeros(dbz.shape[1:], dtype=bool)
    for i in range(len(levels_m) - 1):
        pair = np.isfinite(lwc[i]) & np.isfinite(lwc[i + 1])
        vil[pair] += 0.5 * (lwc[i][pair] + lwc[i + 1][pair]) * float(levels_m[i + 1] - levels_m[i])
        covered |= pair
    vil = np.where(covered, vil, NODATA).astype(np.float32)

    vild = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    # VILD só onde há tempestade: com VIL < 1 kg/m² ou topo < 3 km a razão é ruído.
    vild_ok = covered & has_echo & (et >= VILD_MIN_ET_KM) & (vil >= VILD_MIN_VIL)
    vild[covered & ~vild_ok] = 0.0
    vild[vild_ok] = vil[vild_ok] / et[vild_ok]

    # Z-R no nível CAPPI mais baixo com dado em cada pixel (abaixo da banda
    # brilhante na maior parte do ano), com teto de granizo em 53 dBZ.
    rr, zr = rain_rate(dbz, levels_m, radar)

    # Witt et al. (1998) hail algorithm: vertical hail kinetic-energy flux,
    # temperature weighting, SHI, MESH and POSH. CAPPI has no temperature
    # profile, so the 0 C and -20 C heights are explicit environmental
    # assumptions, not observed/model-derived isotherms.
    freezing_level_km, minus20_level_km = isotherms_km or DEFAULT_ISOTHERMS_KM
    if not minus20_level_km > freezing_level_km > 0:
        raise ValueError(f"Isotermas inválidas: 0 °C={freezing_level_km} km, -20 °C={minus20_level_km} km")
    isotherms_assumed = isotherms_km is None
    z_km = levels_m.astype(float) / 1000.0
    temp_weight = np.clip(
        (z_km - freezing_level_km) / (minus20_level_km - freezing_level_km),
        0.0, 1.0,
    )
    shi = np.zeros(dbz.shape[1:], dtype=np.float64)
    shi_coverage = np.zeros(dbz.shape[1:], dtype=bool)
    for i, dz_m in enumerate(np.diff(levels_m.astype(float))):
        pair = valid[i] & valid[i + 1]
        if not np.any(pair):
            continue
        z0 = dbz[i].astype(float)
        z1 = dbz[i + 1].astype(float)
        wz0 = np.clip((z0 - 40.0) / 10.0, 0.0, 1.0)
        wz1 = np.clip((z1 - 40.0) / 10.0, 0.0, 1.0)
        energy0 = 5.0e-6 * np.power(10.0, 0.084 * np.clip(z0, -20.0, 100.0)) * wz0
        energy1 = 5.0e-6 * np.power(10.0, 0.084 * np.clip(z1, -20.0, 100.0)) * wz1
        layer_shi = 0.1 * 0.5 * (
            temp_weight[i] * energy0 + temp_weight[i + 1] * energy1
        ) * dz_m
        shi[pair] += layer_shi[pair]
        shi_coverage |= pair
    shi_ok = shi_coverage & any_data
    mesh = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    posh = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    # Preserve zero in BIN; render_png masks zero only in the PNG.
    mesh[any_data] = 0.0
    posh[any_data] = 0.0
    positive_shi = shi_ok & (shi > 0.0)
    mesh[positive_shi] = (2.54 * np.sqrt(shi[positive_shi])).astype(np.float32)
    warning_threshold = max(57.5 * freezing_level_km - 121.0, 20.0)
    posh[positive_shi] = (
        np.round(np.clip(
            29.0 * np.log(shi[positive_shi] / warning_threshold) + 50.0,
            0.0, 100.0,
        ) / 10.0) * 10.0
    ).astype(np.float32)

    composite = np.where(any_data, cref, NODATA).astype(np.float32)
    products.update({
        "COMPOSTA": (composite, "dBZ", "DERIVED", -1.0,
                     {"method": "maximum reflectivity across available CAPPI levels"}),
        "CREF": (composite, "dBZ", "DERIVED", -1.0,
                 {"method": "maximum across available CAPPI levels; same grid as COMPOSTA"}),
        "MESH": (mesh, "mm", "ESTIMATED", -1.0,
                 {"method": "Witt et al. (1998): MESH=2.54*sqrt(SHI), SHI from vertically integrated hail kinetic-energy flux",
                  "freezingLevelAssumedKm": freezing_level_km, "minus20LevelAssumedKm": minus20_level_km,
                  "environmentalIsothermsAssumed": isotherms_assumed}),
        "POSH": (posh, "%", "ESTIMATED", -1.0,
                 {"method": "Witt et al. (1998): POSH=29*ln(SHI/WT)+50, WT=max(57.5*H0-121,20)",
                  "freezingLevelAssumedKm": freezing_level_km, "minus20LevelAssumedKm": minus20_level_km,
                  "environmentalIsothermsAssumed": isotherms_assumed, "regionalCalibrationRequired": True}),
        "ET": (et, "km", "ESTIMATED", -1.0,
               {"method": "highest CAPPI level >= threshold, linearly interpolated to the threshold",
                "thresholdDbz": ET_THRESHOLD_DBZ, "verticalResolutionKm": 1.0}),
        "VIL": (vil, "kg/m2", "ESTIMATED", -1.0,
                {"method": f"partial trapezoidal integration 3.44e-6 * Z^(4/7), Z capped at {VIL_MAX_DBZ:.0f} dBZ",
                 "coverage": f"{levels_m[0]/1000:.1f}-{levels_m[-1]/1000:.1f} km"}),
        "VILD": (vild, "g/m3", "ESTIMATED", -1.0,
                 {"method": f"partial VIL divided by echo-top height where VIL >= {VILD_MIN_VIL:g} kg/m2 "
                            f"and ET >= {VILD_MIN_ET_KM:g} km; 0 elsewhere"}),
        "RR": (rr, "mm/h", "ESTIMATED", -1.0,
               {"method": "Steiner convective/stratiform Z-R on lowest available CAPPI level, "
                          f"Z capped at {RR_MAX_DBZ:.0f} dBZ, clear-air gate {RR_MIN_DBZ:.0f}-{CLEAR_AIR_MAX_DBZ:.0f} dBZ",
                "zr": zr, "minDbz": RR_MIN_DBZ, "maxDbz": RR_MAX_DBZ,
                "notSurfaceGaugeCalibrated": True}),
    })

    # Topos com outros limiares e altura do eco de 45 dBZ (H45).
    low_sel = levels_m <= LCR_LAYERS_M["LCR_BAIXA"][1]
    low_max = np.max(np.where(valid[low_sel], dbz[low_sel], -np.inf), axis=0) if np.any(low_sel) \
        else np.full(dbz.shape[1:], -np.inf)
    for name, thr in (("ET30", 30.0), ("ET50", 50.0), ("H45", 45.0)):
        top = echo_top(dbz, valid, levels_m, thr)
        rule = ""
        if thr >= 45.0:
            # Núcleo forte em altura sem eco >= 30 dBZ embaixo não é físico: é ruído.
            top[(top > 0) & (low_max < QC_HAIL_MIN_LOW_DBZ)] = 0.0
            rule = f"; requires >= {QC_HAIL_MIN_LOW_DBZ:g} dBZ below 7.3 km in the column"
        products[name] = (top, "km", "ESTIMATED", -1.0,
                          {"method": f"highest CAPPI level >= {thr:g} dBZ, interpolated to the threshold; 0 = no echo >= threshold{rule}",
                           "thresholdDbz": thr, "verticalResolutionKm": 1.0})
    h45 = products["H45"][0]
    poh = np.full(h45.shape, NODATA, dtype=np.float32)
    poh[any_data] = 0.0
    has45 = h45 > 0
    poh[has45] = poh_from_delta_h(h45[has45] - freezing_level_km).astype(np.float32)
    products["POH"] = (poh, "%", "ESTIMATED", -1.0,
                       {"method": "WSR-88D HDA POH table from H45 - H0 (Witt et al. 1998; Waldvogel et al. 1979)",
                        "freezingLevelKm": freezing_level_km,
                        "environmentalIsothermsAssumed": isotherms_assumed})

    # Refletividade máxima por camada (NEXRAD LRM).
    for name, (bottom, top) in LCR_LAYERS_M.items():
        sel = (levels_m > bottom) & (levels_m <= top)
        layer = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
        if np.any(sel):
            sub_valid = valid[sel]
            sub = np.where(sub_valid, dbz[sel], -np.inf)
            ok = np.any(sub_valid, axis=0)
            layer[ok] = np.max(sub, axis=0)[ok]
        products[name] = (layer, "dBZ", "DERIVED", -1.0,
                          {"method": f"max reflectivity between {bottom/1000:.1f} and {top/1000:.1f} km",
                           "levelsKm": [round(float(h) / 1000, 2) for h in levels_m[sel]]})
    return products


def encode_bin(grid, timestamp, radar, product, unit, status, altitude_m, lat, lon):
    if grid.shape != (len(lat), len(lon)):
        raise ValueError("Grade e coordenadas não correspondem.")
    if len(timestamp) != 12 or not timestamp.isdigit():
        raise ValueError("Timestamp inválido; esperado YYYYMMDDHHMM UTC.")
    values = np.asarray(grid, dtype="<f4", order="C")
    header = HEADER.pack(
        MAGIC, 1, HEADER.size, grid.shape[1], grid.shape[0], float(NODATA), 1.0,
        timestamp.encode().ljust(16, b"\0"),
        radar.upper().encode()[:16].ljust(16, b"\0"),
        product.upper().encode()[:16].ljust(16, b"\0"),
        # Campo de 8 bytes: "ESTIMATED" é gravado como "ESTIMATE" (documentado no README).
        unit.encode()[:8].ljust(8, b"\0"), status.encode()[:8].ljust(8, b"\0"),
        float(altitude_m), float(np.min(lat)), float(np.max(lat)),
        float(np.min(lon)), float(np.max(lon)), b"\0" * 8,
    )
    return header + values.tobytes()


def decode_bin(payload):
    if len(payload) < HEADER.size:
        raise ValueError("BIN truncado.")
    f = HEADER.unpack(payload[:HEADER.size])
    magic, version, hsize, width, height = f[:5]
    if (magic, version, hsize) != (MAGIC, 1, 136):
        raise ValueError("Cabeçalho SIDERAL GRID inválido.")
    if len(payload) != hsize + width * height * 4:
        raise ValueError("Tamanho do BIN não corresponde à grade.")
    return np.frombuffer(payload, dtype="<f4", offset=hsize).reshape(height, width).copy()


def _cmap(product):
    if product.startswith("Z_") or product in ("CREF", "COMPOSTA"):
        try:
            return pyart.graph.cm.NWSRef
        except Exception:
            return "turbo"
    return "turbo"


def render_png(grid, lat, lon, radar, product, timestamp, unit, status, method, path):
    # Zero is intentionally transparent in the PNG (BIN remains unchanged).
    is_dbz = product.startswith("Z_") or product in DBZ_PRODUCTS
    # Zero é transparente nos produtos derivados; em dBZ, 0 é um valor válido.
    hide_zero = (grid == 0) & (not is_dbz)
    masked = np.ma.masked_where((grid == NODATA) | hide_zero | ~np.isfinite(grid), grid)
    cmap = plt.get_cmap(_cmap(product)).copy()
    cmap.set_bad((0.0, 0.0, 0.0, 0.0))
    if is_dbz:
        vmin, vmax = -10, 70
    elif product == "ET":
        vmin, vmax = 0, 16
    elif product == "VIL":
        vmin, vmax = 0, 60
    elif product == "VILD":
        vmin, vmax = 0, 10
    elif product == "MESH":
        vmin, vmax = 0, 75
    else:
        vmin, vmax = 0, 100
    fig, ax = plt.subplots(figsize=(12, 8), constrained_layout=True)
    fig.patch.set_alpha(0.0)
    ax.patch.set_alpha(0.0)
    mesh = ax.pcolormesh(lon, lat, masked, shading="auto", cmap=cmap,
                         norm=Normalize(vmin=vmin, vmax=vmax))
    cb = fig.colorbar(mesh, ax=ax, shrink=0.86, pad=0.02)
    cb.set_label(unit)
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    ax.set_title(f"SIDERAL RADAR | {radar.upper()} | {product}\n{timestamp} UTC | {status}")
    ax.grid(True, alpha=0.25)
    note = method.get("method", "")
    if method.get("coverage"):
        note += " | " + method["coverage"]
    if method.get("thresholdDbz"):
        note += f" | threshold {method['thresholdDbz']} dBZ"
    if method.get("notSurfaceGaugeCalibrated"):
        note += " | estimativa, não chuva de superfície calibrada"
    if method.get("freezingLevelAssumedKm") is not None:
        note += f" | 0 °C assumido: {method['freezingLevelAssumedKm']:.1f} km"
    if method.get("minus20LevelAssumedKm") is not None:
        note += f" | -20 °C assumido: {method['minus20LevelAssumedKm']:.1f} km"
    if method.get("regionalCalibrationRequired"):
        note += " | POSH requer calibração regional"
    fig.text(0.5, 0.01, note, ha="center", fontsize=8)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130, transparent=True, metadata={
        "Title": f"Sideral Radar {radar} {product}",
        "Description": f"{status}; {unit}; {note}",
        "Software": f"Py-ART {getattr(pyart, '__version__', 'unknown')} + Sideral",
    })
    plt.close(fig)


def _cached_cappi(item: dict[str, Any], cache_dir: Path | None) -> bytes:
    href = item["assets"]["cappi15l"]["href"]
    if cache_dir is None:
        return get_bytes(href)
    path = cache_dir / Path(href.split("?")[0]).name
    if path.is_file() and path.stat().st_size > 0:
        return path.read_bytes()
    payload = get_bytes(href)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(payload)
    tmp.replace(path)
    return payload


def accumulation_intervals(times: list[datetime], end: datetime, window_min: float,
                           max_gap_min: float = ACCUM_MAX_GAP_MIN) -> list[float]:
    """Minutos que cada scan representa dentro da janela (end - window, end].

    Cada scan vale pelo intervalo desde o scan anterior, limitado a max_gap_min;
    lacunas maiores ficam sem cobertura em vez de serem preenchidas.
    """
    start = end - timedelta(minutes=window_min)
    out = []
    for i, t in enumerate(times):
        prev = times[i - 1] if i else t - timedelta(minutes=max_gap_min)
        lo = max(prev, t - timedelta(minutes=max_gap_min), start)
        hi = min(t, end)
        out.append(max((hi - lo).total_seconds() / 60.0, 0.0))
    return out


def rain_accumulations(radar: str, items: list[dict[str, Any]], lat, lon,
                       cache_dir: Path | None = None, workers: int = 8):
    """CHUVA_1H e CHUVA_24H (mm) somando a taxa Z-R de cada scan pelo tempo que ele representa."""
    end = item_time(items[-1])
    longest = max(ACCUM_WINDOWS_MIN.values())
    oldest = end - timedelta(minutes=longest + ACCUM_MAX_GAP_MIN)
    chosen = [it for it in items if oldest <= item_time(it) <= end]
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        keep = {Path(it["assets"]["cappi15l"]["href"].split("?")[0]).name for it in chosen}
        for old in cache_dir.iterdir():
            if old.name not in keep:
                old.unlink(missing_ok=True)
    payloads: dict[str, bytes] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_cached_cappi, it, cache_dir): it.get("id") for it in chosen}
        for future in as_completed(futures):
            try:
                payloads[futures[future]] = future.result()
            except Exception as exc:
                print(f"AVISO: scan {futures[future]} indisponível para acumulado: {exc}", flush=True)
    scans = [it for it in chosen if it.get("id") in payloads]
    times = [item_time(it) for it in scans]
    shape = (len(lat), len(lon))
    sums = {name: np.zeros(shape, dtype=np.float64) for name in ACCUM_WINDOWS_MIN}
    seen = {name: np.zeros(shape, dtype=bool) for name in ACCUM_WINDOWS_MIN}
    covered = {name: 0.0 for name in ACCUM_WINDOWS_MIN}
    weights = {name: accumulation_intervals(times, end, w) for name, w in ACCUM_WINDOWS_MIN.items()}
    used, skipped = 0, 0
    for i, it in enumerate(scans):
        if not any(weights[name][i] > 0 for name in ACCUM_WINDOWS_MIN):
            continue
        try:
            dbz_i, levels_i, lat_i, lon_i, _ = load_cappi15l(payloads.pop(it["id"]))
            if dbz_i.shape[1:] != shape or not (np.allclose(lat_i, lat) and np.allclose(lon_i, lon)):
                raise ValueError("grade diferente")
        except Exception as exc:
            skipped += 1
            print(f"AVISO: scan {it.get('id')} descartado no acumulado: {exc}", flush=True)
            continue
        dbz_i, _ = quality_control(dbz_i, lat_i, lon_i)
        rr_i = rain_rate(dbz_i, levels_i, radar)[0]
        ok = rr_i != NODATA
        used += 1
        for name in ACCUM_WINDOWS_MIN:
            dt = weights[name][i]
            if dt <= 0:
                continue
            sums[name][ok] += rr_i[ok] * dt / 60.0
            seen[name] |= ok
            covered[name] += dt
    out = {}
    for name, window in ACCUM_WINDOWS_MIN.items():
        grid = np.where(seen[name], sums[name], NODATA).astype(np.float32)
        coverage = round(min(covered[name] / window, 1.0), 3)
        out[name] = (grid, "mm", "ESTIMATED", -1.0, {
            "method": f"sum of lowest-level Z-R rate x scan interval over {window // 60} h; "
                      f"radar coverage {coverage:.0%}",
            "windowMinutes": window, "timeCoverage": coverage,
            "maxGapMinutes": ACCUM_MAX_GAP_MIN, "scansUsed": used, "scansSkipped": skipped,
            "notSurfaceGaugeCalibrated": True})
    return out


def _site_from_item(item, lat, lon):
    """Coordenada do radar: propriedades do item STAC; senão, o centro da grade."""
    props = item.get("properties", {})
    for la, lo in (("radar:latitude", "radar:longitude"), ("latitude", "longitude"),
                   ("lat", "lon"), ("site_lat", "site_lon")):
        try:
            return float(props[la]), float(props[lo]), "stac"
        except (KeyError, TypeError, ValueError):
            continue
    return float((np.min(lat) + np.max(lat)) / 2), float((np.min(lon) + np.max(lon)) / 2), "grid_center"


def parse_isotherms(text: str) -> dict[str, tuple[float, float]]:
    """'chapeco=4.2:7.3,natal=4.8:8.3' -> {'chapeco': (4.2, 7.3), ...}."""
    out = {}
    for part in filter(None, (x.strip() for x in (text or "").split(","))):
        name, _, values = part.partition("=")
        h0, _, h20 = values.partition(":")
        out[name.strip().lower()] = (float(h0), float(h20))
    return out


def process_one(radar, output, isotherms_km=None, accumulate=True, cache_dir=None,
                max_age_min=MAX_AGE_MIN_DEFAULT, now=None, use_soundings=True, use_gauges=True):
    items = multilevel_items(radar)
    item = items[-1]
    age_min = ((now or datetime.now(timezone.utc)) - item_time(item)).total_seconds() / 60.0
    if max_age_min and age_min > max_age_min:
        raise RuntimeError(f"último scan do INPE é de {item_time(item):%d/%m %H:%M} UTC "
                           f"({age_min / 60:.1f} h); não é publicado como atual")
    timestamp = item_time(item).strftime("%Y%m%d%H%M")
    asset = item["assets"]["cappi15l"]
    radar_cache = (cache_dir / radar) if cache_dir else None
    if radar_cache:
        radar_cache.mkdir(parents=True, exist_ok=True)
    dbz, levels, lat, lon, source = load_cappi15l(_cached_cappi(item, radar_cache))
    dbz, qc_stats = quality_control(dbz, lat, lon)
    source["qualityControl"] = qc_stats
    print(f"QC {radar}: {qc_stats}", flush=True)
    site_lat, site_lon, site_source = _site_from_item(item, lat, lon)
    isotherm_meta = {"source": "RADAR_ISOTHERMS / --isotherms"} if isotherms_km else None
    if isotherms_km is None and use_soundings:
        try:
            from isotherms import isotherms_for
            isotherms_km, isotherm_meta = isotherms_for(site_lat, site_lon, item_time(item))
            print(f"ISOTERMAS {radar}: 0 °C {isotherms_km[0]} km, -20 °C {isotherms_km[1]} km ({isotherm_meta})", flush=True)
        except Exception as exc:
            print(f"AVISO: isotermas da sondagem indisponíveis para {radar}: {type(exc).__name__}: {exc}", flush=True)
    products = calculate_products(dbz, levels, radar=radar, isotherms_km=isotherms_km)
    for name in ("MESH", "POSH", "POH"):
        if name in products and isotherm_meta:
            products[name][4]["isotherms"] = isotherm_meta
    if accumulate:
        try:
            products.update(rain_accumulations(radar, items, lat, lon, radar_cache))
        except Exception as exc:  # acumulado não pode derrubar os produtos do scan
            print(f"AVISO: acumulado de {radar} falhou: {type(exc).__name__}: {exc}", flush=True)
        if use_gauges and any(k in products for k in ACCUM_WINDOWS_MIN):
            try:
                import gauges
                rows = gauges.fetch_gauges()
                applied = {}
                # 24 h primeiro: o retrato do backend e o último scan podem estar
                # 30-60 min defasados, o que pesa em 1 h e quase nada em 24 h.
                for name in sorted(ACCUM_WINDOWS_MIN, key=lambda k: -ACCUM_WINDOWS_MIN[k]):
                    if name not in products:
                        continue
                    grid, unit, status, alt, method = products[name]
                    grid, adj = gauges.adjust(name, grid, lat, lon, (site_lat, site_lon), item_time(item), rows)
                    if not adj["applied"] and "CHUVA_24H" in applied and name != "CHUVA_24H":
                        daily = applied["CHUVA_24H"]
                        grid = np.where((grid != NODATA) & (grid > 0), grid * daily["bias"], grid).astype(np.float32)
                        adj = dict(adj, applied=True, bias=daily["bias"], biasFrom="CHUVA_24H",
                                   pairs24h=daily["pairs"])
                    method = dict(method, gaugeAdjustment=adj)
                    if adj["applied"]:
                        applied[name] = adj
                        method["notSurfaceGaugeCalibrated"] = False
                        method["method"] += f"; mean-field bias {adj['bias']} ({adj.get('biasFrom', name)})"
                    products[name] = (grid, unit, status, alt, method)
                    print(f"PLUVIOMETROS {radar} {name}: {adj}", flush=True)
                rr_adj = applied.get("CHUVA_1H") or applied.get("CHUVA_24H")
                if rr_adj and "RR" in products:
                    # O viés corrige também a taxa instantânea (prática do MFB operacional).
                    rr, u, st, al, m = products["RR"]
                    rr = np.where((rr != NODATA) & (rr > 0), rr * rr_adj["bias"], rr).astype(np.float32)
                    m = dict(m, gaugeAdjustment=rr_adj, notSurfaceGaugeCalibrated=False)
                    m["method"] += f"; mean-field bias {rr_adj['bias']}"
                    products["RR"] = (rr, u, st, al, m)
            except Exception as exc:
                print(f"AVISO: pluviômetros indisponíveis: {type(exc).__name__}: {exc}", flush=True)
    output.mkdir(parents=True, exist_ok=True)
    files, release_files = [], []
    for product, (grid, unit, status, altitude, method) in products.items():
        stem = f"{radar}_{product.lower()}_{timestamp}"
        bin_path, png_path = output / f"{stem}.bin", output / f"{stem}.png"
        packed = encode_bin(grid, timestamp, radar, product, unit, status, altitude, lat, lon)
        if not np.array_equal(decode_bin(packed), grid.astype(np.float32)):
            raise RuntimeError(f"Round-trip BIN falhou em {radar}/{product}")
        bin_path.write_bytes(packed)
        render_png(grid, lat, lon, radar, product, timestamp, unit, status, method, png_path)
        valid = grid[(grid != NODATA) & np.isfinite(grid)]
        print(f"PRODUCT {radar} {product} {status} unit={unit} n={valid.size} "
              f"min={valid.min() if valid.size else 'NA'} max={valid.max() if valid.size else 'NA'}")
        files += [str(bin_path), str(png_path)]
        if product not in RAW_ONLY_PRODUCTS:
            release_files += [str(bin_path), str(png_path)]
    layers = {name: products[name] for name in MAP_PRODUCTS if name in products}
    summary = {"radar": radar, "item": item.get("id"), "timestampUtc": timestamp,
               "sourceAsset": asset["href"], "source": source, "levelsM": levels.tolist(),
               "products": list(products), "files": files, "releaseFiles": release_files,
               "accumulation": {k: products[k][4] for k in ACCUM_WINDOWS_MIN if k in products},
               "site": {"lat": site_lat, "lon": site_lon, "source": site_source},
               "isothermsKm": list(isotherms_km or DEFAULT_ISOTHERMS_KM),
               "isothermsAssumed": isotherms_km is None, "isothermsSource": isotherm_meta,
               "pyartVersion": getattr(pyart, "__version__", "unknown")}
    return summary, {"radar": radar, "timestamp": timestamp, "lat": lat, "lon": lon,
                     "site": (site_lat, site_lon), "layers": layers}


def render_maps(radar_data, output):
    """PNG cartográfico por radar e produto, com os radares vizinhos na mesma vista."""
    from radar_map import render_radar_map
    files = []
    sites = [{"name": d["radar"], "lat": d["site"][0], "lon": d["site"][1]} for d in radar_data]
    for main in radar_data:
        for product, (grid, unit, status, _alt, method) in main["layers"].items():
            neighbours = [
                {"grid": other["layers"][product][0], "lat": other["lat"], "lon": other["lon"],
                 "site": other["site"]}
                for other in radar_data
                if other is not main and product in other["layers"]
            ]
            path = output / f"{main['radar']}_{product.lower()}_{main['timestamp']}_mapa.png"
            render_radar_map(path, grid, main["lat"], main["lon"], product=product, unit=unit,
                             radar=main["radar"], timestamp=main["timestamp"], site=main["site"],
                             status=status, method=method, neighbours=neighbours, sites=sites)
            files.append(str(path))
            if product in ZOOM_PRODUCTS:
                zoom = output / f"{main['radar']}_{product.lower()}_{main['timestamp']}_zoom_mapa.png"
                render_radar_map(zoom, grid, main["lat"], main["lon"], product=product, unit=unit,
                                 radar=main["radar"], timestamp=main["timestamp"], site=main["site"],
                                 status=status, method=method, neighbours=neighbours, sites=sites,
                                 view_radius_km=ZOOM_RADIUS_KM)
                files.append(str(zoom))
    return files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--radars", default="chapeco,macae,santatereza,saofrancisco,maceio,natal,petrolina,salvador,cangucu", help="Nomes separados por vírgula.")
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--isotherms", default=os.environ.get("RADAR_ISOTHERMS", ""),
                        help="Isotermas por radar para MESH/POSH: 'chapeco=4.2:7.3,natal=4.8:8.3' (km).")
    parser.add_argument("--summary-json", type=Path, help="Grava o resumo do lote neste arquivo.")
    parser.add_argument("--no-maps", action="store_true", help="Não gera os PNG cartográficos.")
    parser.add_argument("--no-accum", action="store_true", help="Não calcula CHUVA_1H/CHUVA_24H.")
    parser.add_argument("--no-soundings", action="store_true", help="Não busca isotermas na sondagem ECMWF.")
    parser.add_argument("--no-gauges", action="store_true", help="Não ajusta acumulados pelos pluviômetros.")
    parser.add_argument("--max-age-min", type=float,
                        default=float(os.environ.get("RADAR_MAX_AGE_MIN", MAX_AGE_MIN_DEFAULT)),
                        help="Idade máxima do último scan (min); 0 desliga.")
    parser.add_argument("--cache-dir", type=Path,
                        default=Path(os.environ.get("RADAR_CACHE_DIR", Path.home() / ".cache" / "sideral-cappi")),
                        help="Cache dos cappi15l baixados (reaproveitado entre execuções).")
    args = parser.parse_args()
    radars = [x.strip().lower() for x in args.radars.split(",") if x.strip()]
    if not radars:
        raise SystemExit("Nenhum radar informado.")
    isotherms = parse_isotherms(args.isotherms)
    results, errors, radar_data = [], [], []
    for radar in radars:
        try:
            print(f"\n=== PROCESSANDO RADAR {radar.upper()} ===", flush=True)
            summary, data = process_one(radar, args.output_dir, isotherms.get(radar),
                                        accumulate=not args.no_accum, cache_dir=args.cache_dir,
                                        max_age_min=args.max_age_min,
                                        use_soundings=not args.no_soundings, use_gauges=not args.no_gauges)
            results.append(summary)
            radar_data.append(data)
        except Exception as exc:
            errors.append({"radar": radar, "error": f"{type(exc).__name__}: {exc}"})
            print(f"RADAR_FAILED {radar} {type(exc).__name__}: {exc}", flush=True)
    map_files = []
    if radar_data and not args.no_maps:
        try:
            map_files = render_maps(radar_data, args.output_dir)
        except Exception as exc:  # o mapa não pode derrubar os produtos numéricos
            errors.append({"radar": "*", "error": f"mapas: {type(exc).__name__}: {exc}"})
            print(f"MAPS_FAILED {type(exc).__name__}: {exc}", flush=True)
    total_files = sum(len(x["files"]) for x in results) + len(map_files)
    raw_only_maps = tuple(f"_{p.lower()}_" for p in RAW_ONLY_PRODUCTS)
    release_maps = [f for f in map_files
                    if not any(tag in Path(f).name for tag in raw_only_maps) and "_zoom_" not in Path(f).name]
    summary = {"collection": COLLECTION, "requestedRadars": radars,
               "releaseFiles": [f for x in results for f in x["releaseFiles"]] + release_maps,
               "successfulRadars": [x["radar"] for x in results],
               "failedRadars": errors, "results": results, "mapFiles": map_files, "files": total_files}
    print("RADAR_BATCH_SUMMARY=" + json.dumps(summary, ensure_ascii=False), flush=True)
    if args.summary_json:
        args.summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not results:
        raise SystemExit("Nenhum radar foi processado; nada será publicado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
