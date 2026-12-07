#!/usr/bin/env python3
"""Sideral CAPPI processor: observed Z levels and estimated/derived products."""
from __future__ import annotations
import argparse, json, struct, tempfile, warnings
from datetime import datetime, timezone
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
    return max(features, key=item_time)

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
            if levels.size != data.shape[0]:
                levels = np.arange(2000, 2000 + 1000 * data.shape[0], 1000, dtype=float)
            if "km" in units or (np.nanmax(levels) <= 100 and np.nanmin(levels) >= 0):
                levels = levels * 1000
            if np.nanmax(levels) < 1000:
                raise ValueError(f"Unidade de altitude não reconhecida: {levels}")
            order = np.argsort(levels)
            levels, data = np.asarray(levels[order]), data[order]
            if data.shape != (len(levels), len(lat), len(lon)):
                raise ValueError(f"Dimensões incompatíveis: dbz={data.shape}, lat={lat.shape}, lon={lon.shape}")
            source = {"variable": "dbz", "units": ds["dbz"].attrs.get("units", "dBZ"),
                      "fillValuesSanitized": True, "dimensions": list(ds["dbz"].dims)}
    if len(levels) < 2:
        raise ValueError("CAPPI multinível precisa de pelo menos dois níveis.")
    return data, levels, lat, lon, source


def calculate_products(dbz: np.ndarray, levels_m: np.ndarray):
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
    et = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    if np.any(has_echo):
        heights = np.broadcast_to(levels_m[:, None, None] / 1000, dbz.shape)
        et[has_echo] = np.max(np.where(echo, heights, -np.inf), axis=0)[has_echo]

    # Partial VIL over the available 2–16 km CAPPI levels only.
    zlin = np.power(10.0, np.clip(dbz.astype(float), -20, 80) / 10.0)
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
    vild_ok = covered & has_echo & (et > 0)
    vild[vild_ok] = vil[vild_ok] / et[vild_ok]

    # Marshall–Palmer Z-R estimate from the CAPPI level closest to 3 km.
    rr_i = int(np.argmin(np.abs(levels_m - 3000)))
    rr_ok = valid[rr_i]
    z3 = np.power(10.0, np.clip(dbz[rr_i].astype(float), -20, 80) / 10.0)
    rr = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    rr[rr_ok] = np.power(z3[rr_ok] / MP_A, 1.0 / MP_B).astype(np.float32)

    # Experimental hail diagnostics from the vertical reflectivity profile.
    # CAPPI files do not provide an environmental temperature profile, so the 0 C
    # level is an explicit assumption (default 4 km), not an observed sounding.
    freezing_level_km = 4.0
    z_km = levels_m.astype(float) / 1000.0
    above_freezing = z_km[:, None, None] >= freezing_level_km
    hail_valid = valid & above_freezing
    dz_km = np.diff(z_km)
    shi_proxy = np.zeros(dbz.shape[1:], dtype=np.float64)
    hail_depth = np.zeros(dbz.shape[1:], dtype=np.float64)
    hail_core = np.zeros(dbz.shape[1:], dtype=np.float64)
    for i, dz in enumerate(dz_km):
        pair = hail_valid[i] & hail_valid[i + 1]
        # Weight stronger echoes above the assumed freezing level; integrate
        # vertically instead of using a single-level reflectivity threshold.
        z0 = np.maximum(dbz[i].astype(float) - 40.0, 0.0)
        z1 = np.maximum(dbz[i + 1].astype(float) - 40.0, 0.0)
        weight0 = np.clip((z_km[i] - freezing_level_km + 1.0) / 4.0, 0.0, 1.0)
        weight1 = np.clip((z_km[i + 1] - freezing_level_km + 1.0) / 4.0, 0.0, 1.0)
        shi_proxy[pair] += 0.5 * (z0[pair] * weight0 + z1[pair] * weight1) * dz
        hail_depth[pair] += dz
        hail_core[pair] = np.maximum(hail_core[pair], np.maximum(z0[pair], z1[pair]))
    hail_ok = (hail_depth > 0) & has_echo
    # Scaled, explicitly experimental MESH-like diameter proxy (mm); this is
    # not the canonical SHI/MESH algorithm because no temperature sounding or
    # dual-polarization hail observations are available in this CAPPI feed.
    mesh = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    mesh[hail_ok] = (2.54 * np.sqrt(np.maximum(shi_proxy[hail_ok], 0.0)) * 0.35).astype(np.float32)
    # POSH-like hail-potential index (0–100), based on integrated strong-echo
    # depth and maximum above-freezing reflectivity; not a calibrated probability.
    posh = np.full(dbz.shape[1:], NODATA, dtype=np.float32)
    posh[hail_ok] = np.clip(
        100.0 * (1.0 - np.exp(-shi_proxy[hail_ok] / 80.0))
        * np.clip(hail_depth[hail_ok] / 4.0, 0.0, 1.0), 0.0, 100.0
    ).astype(np.float32)

    composite = np.where(any_data, cref, NODATA).astype(np.float32)
    products.update({
        "COMPOSTA": (composite, "dBZ", "DERIVED", -1.0,
                     {"method": "maximum reflectivity across available CAPPI levels"}),
        "CREF": (composite, "dBZ", "DERIVED", -1.0,
                 {"method": "maximum across available CAPPI levels; same grid as COMPOSTA"}),
        "MESH": (mesh, "mm", "ESTIMATED", -1.0,
                 {"method": "experimental vertically integrated strong-echo hail-size proxy; not canonical MESH",
                  "freezingLevelAssumedKm": freezing_level_km, "notOperationalHailSize": True}),
        "POSH": (posh, "%", "ESTIMATED", -1.0,
                 {"method": "experimental integrated above-freezing hail-potential index; not calibrated probability",
                  "freezingLevelAssumedKm": freezing_level_km, "notCalibratedProbability": True}),
        "ET": (et, "km", "ESTIMATED", -1.0,
               {"method": "highest CAPPI level >= threshold", "thresholdDbz": ET_THRESHOLD_DBZ,
                "verticalResolutionKm": 1.0}),
        "VIL": (vil, "kg/m2", "ESTIMATED", -1.0,
                {"method": "partial trapezoidal integration 3.44e-6 * Z^(4/7)",
                 "coverage": f"{levels_m[0]/1000:.1f}-{levels_m[-1]/1000:.1f} km"}),
        "VILD": (vild, "g/m3", "ESTIMATED", -1.0,
                 {"method": "partial VIL divided by echo-top height"}),
        "RR": (rr, "mm/h", "ESTIMATED", float(levels_m[rr_i]),
               {"method": "Marshall-Palmer Z-R", "A": MP_A, "B": MP_B,
                "inputAltitudeKm": round(float(levels_m[rr_i])/1000, 2),
                "notSurfaceGaugeCalibrated": True}),
    })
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
    masked = np.ma.masked_where((grid == NODATA) | (grid == 0) | ~np.isfinite(grid), grid)
    cmap = plt.get_cmap(_cmap(product)).copy()
    cmap.set_bad((0.0, 0.0, 0.0, 0.0))
    if product.startswith("Z_") or product == "CREF":
        vmin, vmax = -10, 70
    elif product == "ET":
        vmin, vmax = 0, 16
    elif product == "VIL":
        vmin, vmax = 0, 60
    elif product == "VILD":
        vmin, vmax = 0, 10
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
        note += f" | nível 0 °C assumido: {method['freezingLevelAssumedKm']:.1f} km"
    if method.get("notOperationalHailSize"):
        note += " | proxy experimental, não MESH operacional"
    if method.get("notCalibratedProbability"):
        note += " | índice experimental, não probabilidade calibrada"
    fig.text(0.5, 0.01, note, ha="center", fontsize=8)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130, transparent=True, metadata={
        "Title": f"Sideral Radar {radar} {product}",
        "Description": f"{status}; {unit}; {note}",
        "Software": f"Py-ART {getattr(pyart, '__version__', 'unknown')} + Sideral",
    })
    plt.close(fig)


def process_one(radar, output):
    item = latest_multilevel_item(radar)
    timestamp = item_time(item).strftime("%Y%m%d%H%M")
    asset = item["assets"]["cappi15l"]
    dbz, levels, lat, lon, source = load_cappi15l(get_bytes(asset["href"]))
    products = calculate_products(dbz, levels)
    output.mkdir(parents=True, exist_ok=True)
    files = []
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
    return {"radar": radar, "item": item.get("id"), "timestampUtc": timestamp,
            "sourceAsset": asset["href"], "source": source, "levelsM": levels.tolist(), "products": list(products),
            "files": files, "pyartVersion": getattr(pyart, "__version__", "unknown")}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--radars", default="chapeco,macae,santatereza,saofrancisco,maceio,natal,petrolina,salvador,cangucu", help="Nomes separados por vírgula.")
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    args = parser.parse_args()
    radars = [x.strip().lower() for x in args.radars.split(",") if x.strip()]
    if not radars:
        raise SystemExit("Nenhum radar informado.")
    results, errors = [], []
    for radar in radars:
        try:
            print(f"\n=== PROCESSANDO RADAR {radar.upper()} ===", flush=True)
            results.append(process_one(radar, args.output_dir))
        except Exception as exc:
            errors.append({"radar": radar, "error": f"{type(exc).__name__}: {exc}"})
            print(f"RADAR_FAILED {radar} {type(exc).__name__}: {exc}", flush=True)
    total_files = sum(len(x["files"]) for x in results)
    summary = {"collection": COLLECTION, "requestedRadars": radars,
               "successfulRadars": [x["radar"] for x in results],
               "failedRadars": errors, "results": results, "files": total_files}
    print("RADAR_BATCH_SUMMARY=" + json.dumps(summary, ensure_ascii=False), flush=True)
    if not results:
        raise SystemExit("Nenhum radar foi processado; nada será publicado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
