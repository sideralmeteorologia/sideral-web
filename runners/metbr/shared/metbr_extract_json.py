#!/usr/bin/env python3
from __future__ import annotations
import argparse
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import xarray as xr
from netCDF4 import Dataset

# Reuse the one canonical severe-diagnostics implementation shared by all profiles.
ROOT = next((p for p in (Path.cwd(), *Path(__file__).resolve().parents) if (p / "runners" / "shared" / "extract_wrf_severe_core.py").is_file()), None)
if ROOT is None:
    raise RuntimeError("runners/shared/extract_wrf_severe_core.py ausente")
sys.path.insert(0, str(ROOT / "runners" / "shared"))

try:
    from extract_wrf_severe_core import (
        FIELDS as SEVERE_FIELDS,
        METHODS as SEVERE_METHODS,
        G,
        K,
        compute as compute_severe,
        qs as saturation_mixing_ratio,
        td as dewpoint_k,
    )
except Exception as exc:
    raise RuntimeError(f"Nao foi possivel carregar extract_wrf_severe_core.py: {exc}") from exc

REFLECTIVITY_NAMES = (
    "REFL_10CM", "REFL_10CM_NATIVE", "REFLECTIVITY_10CM", "REFLECTIVITY",
    "REFL", "DBZ10", "DBZ", "ZH"
)


def read_time(ds):
    times = ds.variables.get("Times")
    if times is None:
        return ""
    raw = np.asarray(times[:])
    chars = raw[0] if raw.ndim == 2 else raw
    return "".join(x.decode() if isinstance(x, bytes) else str(x) for x in chars).replace("_", "T") + "Z"


def describe_variables(ds):
    names = sorted(ds.variables.keys())
    radar = [n for n in names if any(k in n.upper() for k in ("REFL", "REFLECT", "DBZ", "ZH"))]
    return names, radar


def _as_2d_reflectivity(value, expected_shape=None):
    a = np.ma.asarray(value)
    if np.ma.isMaskedArray(a):
        a = a.filled(np.nan)
    a = np.asarray(a, dtype=np.float32)
    if a.ndim < 2:
        return None
    if expected_shape is not None and tuple(a.shape[-2:]) != tuple(expected_shape):
        return None
    if a.ndim > 2:
        with np.errstate(all="ignore"):
            a = np.nanmax(a, axis=tuple(range(a.ndim - 2)))
    if a.ndim != 2 or not np.isfinite(a).any():
        return None
    return np.asarray(a, dtype=np.float32)


def try_reflectivity_file(path, expected_shape=None):
    try:
        with Dataset(path) as ds:
            names, radar_names = describe_variables(ds)
            print(f"[METBR][DIAG] {path.name}: {len(names)} variaveis")
            print(f"[METBR][DIAG] {path.name}: candidatas de refletividade: {radar_names or 'nenhuma'}")
            ordered = [n for n in REFLECTIVITY_NAMES if n in ds.variables]
            ordered += [n for n in radar_names if n not in ordered]
            for name in ordered:
                var = ds.variables[name]
                print(f"[METBR][DIAG] {path.name}:{name}: dimensoes={getattr(var, 'dimensions', ())} shape={getattr(var, 'shape', ())}")
                refl = _as_2d_reflectivity(var[:], expected_shape)
                if refl is not None:
                    print(f"[METBR] refletividade nativa encontrada: {path.name}:{name} shape={refl.shape}")
                    return refl, name, path.name
    except Exception as exc:
        print(f"[METBR][DIAG] falha lendo {path}: {exc}")
    return None, None, None


def grid_shape(ds):
    lat, lon = ds.variables.get("XLAT"), ds.variables.get("XLONG")
    if lat is None or lon is None:
        raise RuntimeError("XLAT/XLONG ausentes no WRFOUT")
    shape = np.asarray(lat[:]).shape[-2:]
    if shape != np.asarray(lon[:]).shape[-2:]:
        raise RuntimeError("XLAT/XLONG com grades diferentes")
    return int(shape[1]), int(shape[0])


def native_field(ds, name, required=True):
    """Read one native WRF variable and remove only its leading Time dimension."""
    if name not in ds.variables:
        if required:
            raise RuntimeError(f"Variável WRF necessária ausente: {name}")
        return None
    variable = ds.variables[name]
    raw = np.ma.asarray(variable[:])
    if np.ma.isMaskedArray(raw):
        raw = raw.filled(np.nan)
    array = np.asarray(raw, dtype=np.float32)
    if variable.dimensions and variable.dimensions[0].lower() == "time":
        array = array[0]
    return array


def write_native_grid(path, output_dir, model, model_key, model_variant):
    """Write the native 2-D WRF latitude/longitude grid for the browser."""
    with Dataset(path) as ds:
        latitude = native_field(ds, "XLAT")
        longitude = native_field(ds, "XLONG")
        valid_time = read_time(ds) if "Times" in ds.variables else ""
    if latitude.ndim != 2 or longitude.shape != latitude.shape:
        raise RuntimeError(f"Grade nativa inválida: lat={latitude.shape}, lon={longitude.shape}")
    if not np.isfinite(latitude).any() or not np.isfinite(longitude).any():
        raise RuntimeError("Grade nativa sem coordenadas finitas")
    ny, nx = latitude.shape
    bounds = {
        "south": round(float(np.nanmin(latitude)), 5),
        "west": round(float(np.nanmin(longitude)), 5),
        "north": round(float(np.nanmax(latitude)), 5),
        "east": round(float(np.nanmax(longitude)), 5),
    }
    grid = {
        "schemaVersion": "1.0",
        "model": model,
        "modelKey": model_key,
        "modelVariant": model_variant,
        "nx": int(nx),
        "ny": int(ny),
        "shape": [int(ny), int(nx)],
        "coordinateOrder": "row-major",
        "nativeGrid": True,
        "latitude": clean_array(latitude, nx * ny, digits=5),
        "longitude": clean_array(longitude, nx * ny, digits=5),
        "bounds": bounds,
        "sourceFile": Path(path).name,
        "validTime": valid_time,
    }
    (Path(output_dir) / "grid.json").write_text(
        json.dumps(grid, separators=(",", ":"), allow_nan=False), encoding="utf-8"
    )


def write_native_vertical_f000(path, output_dir):
    """Persist the full native 3-D mass-grid profile used by Skew-T/hodograph."""
    with Dataset(path) as ds:
        pressure = native_field(ds, "P") + native_field(ds, "PB")
        theta = native_field(ds, "T") + np.float32(300.0)
        qvapor = native_field(ds, "QVAPOR")
        geopotential_stag = native_field(ds, "PH") + native_field(ds, "PHB")
        u_stag = native_field(ds, "U")
        v_stag = native_field(ds, "V")
        terrain = native_field(ds, "HGT")
        latitude = native_field(ds, "XLAT")
        longitude = native_field(ds, "XLONG")
        u10 = native_field(ds, "U10")
        v10 = native_field(ds, "V10")
        t2 = native_field(ds, "T2", required=False)
        q2 = native_field(ds, "Q2", required=False)
        psfc = native_field(ds, "PSFC", required=False)
        cosalpha = native_field(ds, "COSALPHA", required=False)
        sinalpha = native_field(ds, "SINALPHA", required=False)
        valid_time = read_time(ds)

    if pressure.ndim != 3:
        raise RuntimeError(f"Pressão WRF deveria ser 3-D, veio {pressure.shape}")
    nz, ny, nx = pressure.shape
    expected = (nz, ny, nx)
    if theta.shape != expected or qvapor.shape != expected:
        raise RuntimeError("P/PB, T ou QVAPOR com dimensões verticais divergentes")
    if geopotential_stag.shape != (nz + 1, ny, nx):
        raise RuntimeError(f"PH/PHB incompatível com a grade de massa: {geopotential_stag.shape}")
    if u_stag.shape != (nz, ny, nx + 1):
        raise RuntimeError(f"U escalonado incompatível: {u_stag.shape}")
    if v_stag.shape != (nz, ny + 1, nx):
        raise RuntimeError(f"V escalonado incompatível: {v_stag.shape}")
    if terrain.shape != (ny, nx) or latitude.shape != (ny, nx) or longitude.shape != (ny, nx):
        raise RuntimeError("HGT/XLAT/XLONG não correspondem à grade vertical")

    temperature = theta * np.power(np.maximum(pressure, 1.0) / 100000.0, K)
    dewpoint = dewpoint_k(qvapor, pressure)
    saturation = saturation_mixing_ratio(pressure, temperature)
    relative_humidity = np.divide(
        qvapor * 100.0,
        saturation,
        out=np.full_like(qvapor, np.nan, dtype=np.float32),
        where=np.isfinite(qvapor) & np.isfinite(saturation) & (saturation > 0.0),
    )
    relative_humidity = np.clip(relative_humidity, 0.0, 100.0)

    height_stag = geopotential_stag / np.float32(G)
    height = 0.5 * (height_stag[:-1] + height_stag[1:])
    height_agl = height - terrain[None, :, :]
    u = 0.5 * (u_stag[:, :, :-1] + u_stag[:, :, 1:])
    v = 0.5 * (v_stag[:, :-1, :] + v_stag[:, 1:, :])

    # Rotate grid-relative WRF winds into earth-relative east/north components
    # when the projection rotation fields are available.
    if cosalpha is not None and sinalpha is not None:
        if cosalpha.shape != (ny, nx) or sinalpha.shape != (ny, nx):
            raise RuntimeError("COSALPHA/SINALPHA não correspondem à grade")
        u_earth = u * cosalpha[None, :, :] - v * sinalpha[None, :, :]
        v_earth = v * cosalpha[None, :, :] + u * sinalpha[None, :, :]
    else:
        u_earth, v_earth = u, v

    speed = np.hypot(u_earth, v_earth)
    direction = np.mod(np.degrees(np.arctan2(-u_earth, -v_earth)) + 360.0, 360.0)
    arrays = {
        "pressure_pa": pressure,
        "pressure_hpa": pressure / 100.0,
        "temperature_k": temperature,
        "temperature_c": temperature - 273.15,
        "dewpoint_k": dewpoint,
        "dewpoint_c": dewpoint - 273.15,
        "specific_humidity_kgkg": qvapor,
        "relative_humidity_pct": relative_humidity,
        "height_m": height,
        "height_agl_m": height_agl,
        "u_ms": u_earth,
        "v_ms": v_earth,
        "wind_speed_ms": speed,
        "wind_direction_deg": direction,
        "latitude": latitude,
        "longitude": longitude,
        "terrain_m": terrain,
        "u10_ms": u10,
        "v10_ms": v10,
        "valid_time": np.asarray(valid_time),
    }
    if t2 is not None:
        arrays["t2_c"] = t2 - 273.15
    if q2 is not None:
        arrays["q2_kgkg"] = q2
    if psfc is not None:
        arrays["psfc_hpa"] = psfc / 100.0
    target = Path(output_dir) / "vertical-f000.npz"
    np.savez_compressed(target, **{key: np.asarray(value, dtype=np.float32) if key != "valid_time" else value for key, value in arrays.items()})


def clean_array(a, expected_size=None, digits=4):
    arr = np.asarray(a, dtype=np.float64)
    flat = arr.reshape(-1)
    if expected_size is not None and flat.size != expected_size:
        raise RuntimeError(f"Grade incompleta: {flat.size} valores; esperados {expected_size}")
    result = []
    for value in flat:
        v = float(value)
        result.append(round(v, digits) if math.isfinite(v) else None)
    return result


def extract_severe_fields(path, nx, ny):
    """Run the exact shared WRF1/WRF2 diagnostic core on the full native grid."""
    with xr.open_dataset(path, engine="netcdf4", decode_times=False) as ds:
        # The shared core accepts index vectors and therefore can operate on the
        # complete native grid without the reduced WRF2 sampling used elsewhere.
        r = np.arange(ny, dtype=int)
        c = np.arange(nx, dtype=int)
        result = compute_severe(ds, r, c)

    if isinstance(result, tuple):
        dictionaries = [x for x in result if isinstance(x, dict)]
    elif isinstance(result, dict):
        dictionaries = [result]
    else:
        dictionaries = []

    values = next((d for d in dictionaries if any(k in d for k in SEVERE_FIELDS)), None)
    if values is None:
        raise RuntimeError("extract_wrf_severe_core.compute() nao retornou os campos WRF1/WRF2 esperados")

    fields = {}
    missing = []
    expected = nx * ny
    for name in SEVERE_FIELDS:
        if name not in values:
            fields[name] = None
            missing.append(name)
            continue
        arr = np.asarray(values[name])
        if arr.size != expected:
            raise RuntimeError(f"METBR {name}: {arr.size} valores; esperados {expected} ({ny}x{nx})")
        fields[name] = clean_array(arr, expected)

    if missing:
        print(f"[METBR][DIAG] campos WRF1/WRF2 ausentes no core: {', '.join(missing)}")
    return fields


def validate_frames(frames, nx, ny):
    expected = int(nx) * int(ny)
    for frame in frames:
        actual = len(frame.get("reflectivityDbz", []))
        if actual != expected:
            raise RuntimeError(
                f"Frame {frame.get('file', '?')} possui {actual} valores de refletividade; "
                f"esperados {expected} ({ny}x{nx})"
            )
        fields = frame.get("fields", {})
        for name in SEVERE_FIELDS:
            values = fields.get(name)
            if values is not None and len(values) != expected:
                raise RuntimeError(
                    f"Frame {frame.get('file', '?')} campo {name}: {len(values)} valores; "
                    f"esperados {expected} ({ny}x{nx})"
                )
    print(f"[METBR][VALID] {len(frames)} frames: {expected} valores/frame ({ny}x{nx})")
    print(f"[METBR][VALID] conjunto WRF1/WRF2: {len(SEVERE_FIELDS)} campos")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--output-dir", required=True)
    args = ap.parse_args()

    model_variant = os.environ.get("MODEL_VARIANT", "wrf").strip().lower()
    if model_variant not in {"wrf", "wrf2"}:
        raise SystemExit(f"MODEL_VARIANT inválido para METBR: {model_variant!r}")
    model_label = "METBR WRF2 4 km" if model_variant == "wrf2" else "METBR WRF 4 km"
    model_key = "metbr_wrf2_4km" if model_variant == "wrf2" else "metbr_wrf_4km"

    files = sorted(Path(args.run_dir).glob("wrfout_d01_*"))
    if not files:
        raise SystemExit("Nenhum wrfout_d01 encontrado")

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    frames = []
    nx = ny = None
    init_time = ""
    sources = set()

    for index, path in enumerate(files):
        with Dataset(path) as ds:
            x, y = grid_shape(ds)
            expected_shape = (y, x)
            expected_size = x * y
            refl, source_name, source_file = try_reflectivity_file(path, expected_shape)
            if refl is None:
                raise RuntimeError(f"Nenhuma refletividade nativa valida em {path.name}")
            if nx is None:
                nx, ny = x, y
            elif (nx, ny) != (x, y):
                raise RuntimeError("Os WRFOUTs possuem grades diferentes")
            if refl.shape != expected_shape or refl.size != expected_size:
                raise RuntimeError(
                    f"REFL_10CM incompleta em {path.name}: {refl.shape}, {refl.size}; "
                    f"esperado {expected_shape}, {expected_size}"
                )

            t = read_time(ds)
            if not init_time:
                init_time = t
            sources.add(f"{source_file}:{source_name}")
            print(f"[METBR][REFL] arquivo={path.name}")
            print(f"[METBR][REFL] shape_original={getattr(ds.variables[source_name], 'shape', ())}")
            print(f"[METBR][REFL] shape_horizontal={refl.shape[0]}x{refl.shape[1]}")
            print(f"[METBR][REFL] valores={refl.size}")

        fields = extract_severe_fields(path, nx, ny)
        print(f"[METBR][FIELDS] {path.name}: {len(fields)} campos WRF1/WRF2 extraidos")
        frames.append({
            "file": path.name,
            "time": t,
            "forecastHour": index,
            "reflectivityDbz": clean_array(refl, expected_size),
            "fields": fields,
        })

    validate_frames(frames, nx, ny)
    write_native_grid(files[0], out, model_label, model_key, model_variant)
    write_native_vertical_f000(files[0], out)

    payload = {
        "schemaVersion": "1.2",
        "model": model_label,
        "modelKey": model_key,
        "modelVariant": model_variant,
        "resolutionKm": 4,
        "grid": {"nx": nx, "ny": ny},
        "variables": list(SEVERE_FIELDS),
        "variableMethods": SEVERE_METHODS,
        "frames": frames,
        "frameCount": len(frames),
        "temporalResolutionMinutes": 60,
        "reflectivitySource": sorted(sources),
        "nativeGrid": True,
        "initTime": init_time,
    }
    metadata = {
        "schemaVersion": "1.2",
        "model": model_label,
        "modelKey": model_key,
        "modelVariant": model_variant,
        "resolutionKm": 4,
        "grid": {"nx": nx, "ny": ny},
        "variables": list(SEVERE_FIELDS),
        "variableMethods": SEVERE_METHODS,
        "frames": [{"file": f["file"], "time": f["time"], "forecastHour": f["forecastHour"]} for f in frames],
        "frameCount": len(frames),
        "temporalResolutionMinutes": 60,
        "reflectivitySource": sorted(sources),
        "nativeGrid": True,
        "initTime": init_time,
    }

    (out / "metbr_wrf_4km.json").write_text(
        json.dumps(payload, separators=(",", ":"), allow_nan=False), encoding="utf-8"
    )
    (out / "metadata.json").write_text(
        json.dumps(metadata, separators=(",", ":"), allow_nan=False), encoding="utf-8"
    )

    serialized = json.loads((out / "metbr_wrf_4km.json").read_text(encoding="utf-8"))
    validate_frames(serialized["frames"], nx, ny)
    print(f"METBR JSON pronto: {len(frames)} frames, grade {nx}x{ny}, {len(SEVERE_FIELDS)} campos WRF1/WRF2")


if __name__ == "__main__":
    main()
