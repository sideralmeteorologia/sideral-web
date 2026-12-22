#!/usr/bin/env python3
import argparse
import glob
import json
import os
import sys
from pathlib import Path

import numpy as np
import xarray as xr
from netCDF4 import Dataset

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_wrf_severe_core import FIELDS as SEVERE_FIELDS, METHODS as SEVERE_METHODS, compute as compute_severe
from wrf_vertical_profile import write_profile_outputs
try:
    from cells3d import write_hour as write_cells_hour
except Exception as exc:  # o volume 3D nunca pode derrubar a publicação
    write_cells_hour = None
    print(f"[celulas3d] modulo indisponivel: {exc}", file=sys.stderr)
try:
    from sounding_extract import write_hour as write_sounding_hour
except Exception as exc:  # a sondagem nunca pode derrubar a publicação
    write_sounding_hour = None
    print(f"[sondagem] modulo indisponivel: {exc}", file=sys.stderr)
try:
    from hodograph import compute_hodographs
except Exception as exc:  # a hodógrafa nunca pode derrubar a publicação
    compute_hodographs = None
    print(f"[hodografa] modulo indisponivel: {exc}", file=sys.stderr)

EPS = 0.622

def read2d(ds, name):
    if name not in ds.variables:
        return None
    a = np.asarray(ds.variables[name][0], dtype=np.float32)
    while a.ndim > 2:
        a = a[0]
    return a

def native_reflectivity(ds):
    if "REFL_10CM" in ds.variables:
        a = np.asarray(ds.variables["REFL_10CM"][0], dtype=np.float32)
    elif "REFL_10CM_MAX" in ds.variables:
        a = np.asarray(ds.variables["REFL_10CM_MAX"][0], dtype=np.float32)
        return a
    else:
        return None
    while a.ndim > 3:
        a = a[0]
    if a.ndim == 3:
        surface = a[0]
        composite = np.nanmax(a, axis=0)
        return surface, composite
    if a.ndim == 2:
        return a, a
    return None

def dewpoint_and_rh(t2_k, q2, psfc_pa):
    t2_c = t2_k - 273.15
    q2 = np.maximum(q2, 0.0)
    psfc_hpa = psfc_pa / 100.0
    vapor_hpa = q2 * psfc_hpa / (EPS + q2)
    vapor_hpa = np.maximum(vapor_hpa, 0.01)
    td_c = 243.5 * np.log(vapor_hpa / 6.112) / (17.67 - np.log(vapor_hpa / 6.112))
    es = 6.112 * np.exp((17.67 * t2_c) / (t2_c + 243.5))
    rh = np.clip(100.0 * vapor_hpa / es, 0.0, 100.0)
    return td_c.astype(np.float32), rh.astype(np.float32)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--output-dir", default="products")
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    index = []
    severe_counts = {name: 0 for name in SEVERE_FIELDS}
    severe_methods = dict(SEVERE_METHODS)
    severe_frame_diagnostics = []

    for path in sorted(args.files):
        with Dataset(path) as ds:
            ds.set_auto_maskandscale(True)
            times = ds.variables.get("Times")
            stamp = Path(path).name.replace("wrfout_d01_", "").replace(":", "")
            if times is not None:
                raw = times[0]
                stamp = "".join(x.decode() if isinstance(x, bytes) else str(x) for x in raw)

            required = ("XLAT", "XLONG", "T2", "Q2", "PSFC", "U10", "V10", "REFL_10CM")
            missing = [name for name in required if name not in ds.variables]
            if missing:
                raise RuntimeError(f"{path}: variaveis WRF obrigatorias ausentes: {missing}")
            lat = read2d(ds, "XLAT")
            lon = read2d(ds, "XLONG")
            from grid import validate_wrf_grid
            expected_nx = int(os.environ.get("WRF_E_WE", "271"))
            expected_ny = int(os.environ.get("WRF_E_SN", "335"))
            grid = validate_wrf_grid(
                ds,
                lat,
                lon,
                expected_e_we=expected_nx,
                expected_e_sn=expected_ny,
                expected_dx_m=int(os.environ["WRF_DX_METERS"]),
                expected_dy_m=int(os.environ["WRF_DY_METERS"]),
                context=str(path),
            )
            t2 = read2d(ds, "T2")
            q2 = read2d(ds, "Q2")
            psfc = read2d(ds, "PSFC")
            u10 = read2d(ds, "U10")
            v10 = read2d(ds, "V10")

            variables = {}
            if lat is not None: variables["lat"] = lat
            if lon is not None: variables["lon"] = lon
            ref = native_reflectivity(ds)
            if ref is None:
                raise RuntimeError(f"{path}: REFL_10CM existe, mas sua estrutura nao gerou a composicao nativa 2D")
            if ref is not None:
                variables["reflectivity_native_dbz"] = ref[0]
                variables["reflectivity_composite_dbz"] = ref[1]
            if u10 is not None: variables["u10_ms"] = u10
            if v10 is not None: variables["v10_ms"] = v10
            if u10 is not None and v10 is not None:
                variables["wind10_ms"] = np.hypot(u10, v10).astype(np.float32)
                variables["wind10_dir_deg"] = ((np.degrees(np.arctan2(-u10, -v10)) + 360.0) % 360.0).astype(np.float32)
            if t2 is not None: variables["t2_c"] = (t2 - 273.15).astype(np.float32)
            if q2 is not None: variables["q2_kgkg"] = q2.astype(np.float32)
            if psfc is not None: variables["psfc_hpa"] = (psfc / 100.0).astype(np.float32)
            if t2 is not None and q2 is not None and psfc is not None:
                td2, rh2 = dewpoint_and_rh(t2, q2, psfc)
                variables["td2_c"] = td2
                variables["rh2_pct"] = rh2
            for name, key in [
                ("SLP", "slp_hpa"),
                ("RAINC", "rainc_mm"),
                ("RAINNC", "rainnc_mm"),
                ("RAINSH", "rainsh_mm"),
                ("SNOWNC", "snownc_mm"),
                ("GRAUPELNC", "graupelnc_mm"),
                ("HAILNC", "hailnc_mm"),
                ("CLDFRA", "cloud_fraction"),
            ]:
                a = read2d(ds, name)
                if a is not None:
                    variables[key] = a
            if "rainc_mm" in variables and "rainnc_mm" in variables:
                variables["rain_total_mm"] = (variables["rainc_mm"] + variables["rainnc_mm"]).astype(np.float32)

            for source_name, product_name, _description in [["WSPD10MAX","wind10m_max_ms","máxima do vento a 10 m no intervalo de histórico; proxy de pico/rajada, não rajada instantânea"],["UP_HELI_MAX","updraft_helicity_max_m2s2","helicidade máxima da corrente ascendente"],["W_UP_MAX","updraft_velocity_max_ms","velocidade vertical máxima da corrente ascendente"],["W_DN_MAX","downdraft_velocity_max_ms","velocidade vertical máxima da corrente descendente"],["W_COLMEAN","column_mean_vertical_velocity_ms","velocidade vertical média na coluna"],["W_MEAN","interval_mean_vertical_velocity_ms","velocidade vertical média no intervalo de diagnóstico"],["GRPL_MAX","graupel_column_max_kgm2","máximo de graupel integrado na coluna"],["GRPL_COLINT","graupel_column_integral_kgm2","graupel integrado na coluna"],["HAIL_MAXK1","hail_diameter_lowest_level_max_m","diâmetro máximo de granizo no nível inferior"],["HAIL_MAX2D","hail_diameter_column_max_m","diâmetro máximo de granizo na coluna"],["REFD_MAX","reflectivity_column_max_dbz","refletividade máxima derivada na coluna"]]:
                diagnostic = read2d(ds, source_name)
                if diagnostic is not None:
                    variables[product_name] = diagnostic.astype(np.float32, copy=False)

            for gust_name in ("GUST", "WINDGUST"):
                gust = read2d(ds, gust_name)
                if gust is not None:
                    variables["wind_gust_10m_ms"] = gust.astype(np.float32, copy=False)
                    break

            with xr.open_dataset(path, engine="netcdf4", decode_times=False) as xds:
                severe, severe_variables, methods, diagnostics = compute_severe(
                    xds, np.arange(lat.shape[0]), np.arange(lat.shape[1])
                )
            available = []
            for field in SEVERE_FIELDS:
                values = severe.get(field)
                if values is not None:
                    arr = np.asarray(values, dtype=np.float32)
                    variables["severe_" + field] = arr
                    if np.isfinite(arr).any():
                        available.append(field)
                        severe_counts[field] += 1
            severe_frame_diagnostics.append({
                "time": stamp,
                "available": available,
                "unavailable": [field for field in SEVERE_FIELDS if field not in available],
                "inputs": diagnostics,
            })

            hodograph_ok = False
            if compute_hodographs is not None:
                try:
                    variables.update(compute_hodographs(path))
                    hodograph_ok = True
                except Exception as exc:  # opcional: o quadro sai sem hodógrafa, nunca falha
                    print(f"[hodografa] {path}: {exc}", file=sys.stderr)

            if write_sounding_hour is not None:
                try:
                    write_sounding_hour(path, out)
                except Exception as exc:  # opcional: o quadro sai sem sondagem, nunca falha
                    print(f"[sondagem] {path}: {exc}", file=sys.stderr)

            safe = stamp.replace("-", "").replace(":", "").replace(".", "_")
            output = out / (safe + ".npz")
            np.savez_compressed(output, **variables)
            if write_cells_hour is not None:
                try:
                    write_cells_hour(path, out, safe)
                except Exception as exc:  # opcional: o quadro sai sem o volume 3D, nunca falha
                    print(f"[celulas3d] {path}: {exc}", file=sys.stderr)
            index.append({
                "file": os.path.basename(path),
                "time": stamp,
                "product": output.name,
                "shape": list(lat.shape) if lat is not None else None,
                "grid": grid,
                "variables": sorted(variables.keys()),
                "hodograph": hodograph_ok,
                "severeDiagnostics": {"available": available, "unavailable": [field for field in SEVERE_FIELDS if field not in available]},
                "nwpDiagnostics": ([key for _, key, _ in [["WSPD10MAX","wind10m_max_ms","máxima do vento a 10 m no intervalo de histórico; proxy de pico/rajada, não rajada instantânea"],["UP_HELI_MAX","updraft_helicity_max_m2s2","helicidade máxima da corrente ascendente"],["W_UP_MAX","updraft_velocity_max_ms","velocidade vertical máxima da corrente ascendente"],["W_DN_MAX","downdraft_velocity_max_ms","velocidade vertical máxima da corrente descendente"],["W_COLMEAN","column_mean_vertical_velocity_ms","velocidade vertical média na coluna"],["W_MEAN","interval_mean_vertical_velocity_ms","velocidade vertical média no intervalo de diagnóstico"],["GRPL_MAX","graupel_column_max_kgm2","máximo de graupel integrado na coluna"],["GRPL_COLINT","graupel_column_integral_kgm2","graupel integrado na coluna"],["HAIL_MAXK1","hail_diameter_lowest_level_max_m","diâmetro máximo de granizo no nível inferior"],["HAIL_MAX2D","hail_diameter_column_max_m","diâmetro máximo de granizo na coluna"],["REFD_MAX","reflectivity_column_max_dbz","refletividade máxima derivada na coluna"]] if key in variables] + (["wind_gust_10m_ms"] if "wind_gust_10m_ms" in variables else [])),
            })

    variant = os.environ.get("MODEL_VARIANT", "wrf")
    resolution = int(os.environ["WRF_TARGET_RESOLUTION_KM"])
    if args.files:
        write_profile_outputs(sorted(args.files)[0], out, os.environ["WRF_PRODUCT_MODEL"], os.environ["WRF_PRODUCT_KEY"], variant, resolution)
    manifest = out / "metadata.json"
    manifest.write_text(json.dumps({
        "model": os.environ["WRF_PRODUCT_MODEL"],
        "resolutionKm": int(os.environ["WRF_TARGET_RESOLUTION_KM"]),
        "nativeReflectivity": "REFL_10CM",
        "sourceModel": os.environ.get("SOURCE_MODEL", "icon").upper(),
        "modelVariant": os.environ.get("MODEL_VARIANT", "wrf2" if os.environ.get("WRF2_TOMORROW") == "1" else "wrf"),
        "modelKey": os.environ["WRF_PRODUCT_KEY"],
        "severeDiagnostics": {
            "fields": {
                field: {
                    "status": "available" if severe_counts[field] else "unavailable",
                    "availableFrames": severe_counts[field],
                    "totalFrames": len(index),
                    "method": severe_methods.get(field),
                } for field in SEVERE_FIELDS
            },
            "frames": severe_frame_diagnostics,
            "methods": severe_methods,
            "note": "Índices derivados apenas de campos 3D válidos; ausência não é transformada em zero. WSPD10MAX é máximo do intervalo, não rajada instantânea."
        },
        "projection": "WRF Lambert",
        "domain": {
            "e_we": int(os.environ["WRF_E_WE"]),
            "e_sn": int(os.environ["WRF_E_SN"]),
            "dx_m": int(os.environ["WRF_DX_METERS"]),
            "dy_m": int(os.environ["WRF_DY_METERS"]),
            "massGrid": {"west_east": int(os.environ["WRF_E_WE"])-1, "south_north": int(os.environ["WRF_E_SN"])-1},
            "staggeredGrid": {"west_east_stag": int(os.environ["WRF_E_WE"]), "south_north_stag": int(os.environ["WRF_E_SN"])},
            "approxLon": [float(os.environ["WRF_APPROX_LON_MIN"]), float(os.environ["WRF_APPROX_LON_MAX"])],
            "approxLat": [float(os.environ["WRF_APPROX_LAT_MIN"]), float(os.environ["WRF_APPROX_LAT_MAX"])],
        },
        "frameCount": len(index),
        "frames": index,
        "products": {
            "reflectivity_native_dbz": "native REFL_10CM, lowest model level",
            "reflectivity_composite_dbz": "maximum native REFL_10CM through the column",
            "wind10_ms": "derived from U10/V10",
            "wind10_dir_deg": "derived from U10/V10; frontend draws barbs",
            "td2_c": "derived from T2/Q2/PSFC",
            "rh2_pct": "derived from T2/Q2/PSFC",
            "rain_total_mm": "RAINC + RAINNC",
            "wind10m_max_ms": "máxima do vento a 10 m no intervalo de histórico; proxy de pico/rajada, não rajada instantânea (WSPD10MAX)",
            "updraft_helicity_max_m2s2": "helicidade máxima da corrente ascendente (UP_HELI_MAX)",
            "updraft_velocity_max_ms": "velocidade vertical máxima da corrente ascendente (W_UP_MAX)",
            "downdraft_velocity_max_ms": "velocidade vertical máxima da corrente descendente (W_DN_MAX)",
            "column_mean_vertical_velocity_ms": "velocidade vertical média na coluna (W_COLMEAN)",
            "interval_mean_vertical_velocity_ms": "velocidade vertical média no intervalo de diagnóstico (W_MEAN)",
            "graupel_column_max_kgm2": "máximo de graupel integrado na coluna (GRPL_MAX)",
            "graupel_column_integral_kgm2": "graupel integrado na coluna (GRPL_COLINT)",
            "hail_diameter_lowest_level_max_m": "diâmetro máximo de granizo no nível inferior (HAIL_MAXK1)",
            "hail_diameter_column_max_m": "diâmetro máximo de granizo na coluna (HAIL_MAX2D)",
            "reflectivity_column_max_dbz": "refletividade máxima derivada na coluna (REFD_MAX)",
            "hodograph": "hodo_*: vento U/V relativo à Terra em 0 (10 m), 0,5, 1, 1,5, 2, 3, 4, 5, 6, 7, 8 e 9 km AGL numa grade reduzida (~40 km) + movimento de Bunkers ciclônico (LM no HS).",
            "windGust10m": "GUST/WINDGUST: rajada de superfície quando emitida pelo WRF.",
            "wind10mMaxNote": "WSPD10MAX é máximo no intervalo de histórico do WRF; não é rajada instantânea observada.",
        },
    }, ensure_ascii=False, indent=2), encoding="utf-8")

if __name__ == "__main__":
    main()
