#!/usr/bin/env python3
"""Write native WRF grid coordinates and the F000 vertical profile for Skew-T/hodographs."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from netCDF4 import Dataset

from extract_wrf_severe_core import G, K, qs as saturation_mixing_ratio, td as dewpoint_k


def native_field(ds, name: str, required: bool = True):
    """Read a WRF variable and remove only its leading Time dimension."""
    if name not in ds.variables:
        if required:
            raise RuntimeError(f"WRF variable required for vertical profile is missing: {name}")
        return None
    variable = ds.variables[name]
    raw = np.ma.asarray(variable[:])
    if np.ma.isMaskedArray(raw):
        raw = raw.filled(np.nan)
    array = np.asarray(raw, dtype=np.float32)
    if variable.dimensions and variable.dimensions[0].lower() == "time":
        array = array[0]
    return array


def read_valid_time(ds) -> str:
    times = ds.variables.get("Times")
    if times is None:
        return ""
    raw = np.asarray(times[:])
    chars = raw[0] if raw.ndim == 2 else raw
    return "".join(
        value.decode() if isinstance(value, bytes) else str(value)
        for value in chars
    ).replace("_", "T") + "Z"


def finite_flat(array, expected_size: int, digits: int = 5) -> list[float | None]:
    values = np.asarray(array, dtype=np.float64).reshape(-1)
    if values.size != expected_size:
        raise RuntimeError(
            f"Native grid has {values.size} values; expected {expected_size}"
        )
    return [
        round(float(value), digits) if math.isfinite(float(value)) else None
        for value in values
    ]


def write_profile_outputs(
    wrfout: str | Path,
    output_dir: str | Path,
    model: str,
    model_key: str,
    model_variant: str,
    resolution_km: int | None = None,
) -> tuple[Path, Path]:
    """Write grid.json and vertical-f000.npz from one native WRFOUT file."""
    wrfout = Path(wrfout)
    output_dir = Path(output_dir)
    if not wrfout.is_file() or wrfout.stat().st_size == 0:
        raise FileNotFoundError(f"WRFOUT is absent or empty: {wrfout}")
    output_dir.mkdir(parents=True, exist_ok=True)

    with Dataset(wrfout) as ds:
        latitude = native_field(ds, "XLAT")
        longitude = native_field(ds, "XLONG")
        valid_time = read_valid_time(ds)
        pressure = native_field(ds, "P") + native_field(ds, "PB")
        theta = native_field(ds, "T") + np.float32(300.0)
        qvapor = native_field(ds, "QVAPOR")
        geopotential_stag = native_field(ds, "PH") + native_field(ds, "PHB")
        u_stag = native_field(ds, "U")
        v_stag = native_field(ds, "V")
        terrain = native_field(ds, "HGT")
        u10 = native_field(ds, "U10")
        v10 = native_field(ds, "V10")
        t2 = native_field(ds, "T2", required=False)
        q2 = native_field(ds, "Q2", required=False)
        psfc = native_field(ds, "PSFC", required=False)
        cosalpha = native_field(ds, "COSALPHA", required=False)
        sinalpha = native_field(ds, "SINALPHA", required=False)

    if latitude.ndim != 2 or longitude.shape != latitude.shape:
        raise RuntimeError(
            f"Native grid is invalid: XLAT={latitude.shape}, XLONG={longitude.shape}"
        )
    ny, nx = latitude.shape
    if not np.isfinite(latitude).any() or not np.isfinite(longitude).any():
        raise RuntimeError("Native WRF grid has no finite coordinates")

    grid = {
        "schemaVersion": "1.0",
        "model": model,
        "modelKey": model_key,
        "modelVariant": model_variant,
        "resolutionKm": resolution_km,
        "nx": int(nx),
        "ny": int(ny),
        "shape": [int(ny), int(nx)],
        "coordinateOrder": "row-major",
        "nativeGrid": True,
        "latitude": finite_flat(latitude, nx * ny),
        "longitude": finite_flat(longitude, nx * ny),
        "bounds": {
            "south": round(float(np.nanmin(latitude)), 5),
            "west": round(float(np.nanmin(longitude)), 5),
            "north": round(float(np.nanmax(latitude)), 5),
            "east": round(float(np.nanmax(longitude)), 5),
        },
        "sourceFile": wrfout.name,
        "validTime": valid_time,
    }
    grid_path = output_dir / "grid.json"
    grid_path.write_text(
        json.dumps(grid, separators=(",", ":"), allow_nan=False),
        encoding="utf-8",
    )

    if pressure.ndim != 3:
        raise RuntimeError(f"WRF pressure must be 3-D, found {pressure.shape}")
    nz, profile_ny, profile_nx = pressure.shape
    expected = (nz, ny, nx)
    if (profile_ny, profile_nx) != (ny, nx):
        raise RuntimeError(
            f"Vertical mass grid {profile_nx}x{profile_ny} differs from XLAT {nx}x{ny}"
        )
    if theta.shape != expected or qvapor.shape != expected:
        raise RuntimeError("P/PB, T and QVAPOR do not share the same mass grid")
    if geopotential_stag.shape != (nz + 1, ny, nx):
        raise RuntimeError(
            f"PH/PHB dimensions do not match the mass grid: {geopotential_stag.shape}"
        )
    if u_stag.shape != (nz, ny, nx + 1):
        raise RuntimeError(f"Staggered U dimensions are invalid: {u_stag.shape}")
    if v_stag.shape != (nz, ny + 1, nx):
        raise RuntimeError(f"Staggered V dimensions are invalid: {v_stag.shape}")
    if terrain.shape != (ny, nx):
        raise RuntimeError(f"HGT dimensions do not match XLAT: {terrain.shape}")

    # Convert perturbation potential temperature to actual temperature.
    temperature = theta * np.power(
        np.maximum(pressure, 1.0) / 100000.0, K
    )
    dewpoint = dewpoint_k(qvapor, pressure)
    saturation = saturation_mixing_ratio(pressure, temperature)
    relative_humidity = np.divide(
        qvapor * 100.0,
        saturation,
        out=np.full_like(qvapor, np.nan, dtype=np.float32),
        where=np.isfinite(qvapor) & np.isfinite(saturation) & (saturation > 0.0),
    )
    relative_humidity = np.clip(relative_humidity, 0.0, 100.0)

    # Destagger geopotential height and horizontal winds onto mass points.
    height_stag = geopotential_stag / np.float32(G)
    height = 0.5 * (height_stag[:-1] + height_stag[1:])
    height_agl = height - terrain[None, :, :]
    u_grid = 0.5 * (u_stag[:, :, :-1] + u_stag[:, :, 1:])
    v_grid = 0.5 * (v_stag[:, :-1, :] + v_stag[:, 1:, :])

    wind_reference = "grid-relative"
    u = u_grid
    v = v_grid
    if cosalpha is not None and sinalpha is not None:
        if cosalpha.shape != (ny, nx) or sinalpha.shape != (ny, nx):
            raise RuntimeError("COSALPHA/SINALPHA do not match the WRF mass grid")
        u = u_grid * cosalpha[None, :, :] - v_grid * sinalpha[None, :, :]
        v = v_grid * cosalpha[None, :, :] + u_grid * sinalpha[None, :, :]
        u10_grid, v10_grid = u10, v10
        u10 = u10_grid * cosalpha - v10_grid * sinalpha
        v10 = v10_grid * cosalpha + u10_grid * sinalpha
        wind_reference = "earth-relative"

    wind_speed = np.hypot(u, v)
    wind_direction = np.mod(
        np.degrees(np.arctan2(-u, -v)) + 360.0, 360.0
    )
    surface_wind_speed = np.hypot(u10, v10)
    surface_wind_direction = np.mod(
        np.degrees(np.arctan2(-u10, -v10)) + 360.0, 360.0
    )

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
        "u_ms": u,
        "v_ms": v,
        "wind_speed_ms": wind_speed,
        "wind_direction_deg": wind_direction,
        "wind_components_reference": np.asarray(wind_reference),
        "latitude": latitude,
        "longitude": longitude,
        "terrain_m": terrain,
        "u10_ms": u10,
        "v10_ms": v10,
        "wind10_speed_ms": surface_wind_speed,
        "wind10_direction_deg": surface_wind_direction,
        "valid_time": np.asarray(valid_time),
    }
    if t2 is not None:
        arrays["t2_c"] = t2 - 273.15
    if q2 is not None:
        arrays["q2_kgkg"] = q2
    if psfc is not None:
        arrays["psfc_hpa"] = psfc / 100.0

    profile_path = output_dir / "vertical-f000.npz"
    np.savez_compressed(
        profile_path,
        **{
            key: np.asarray(value, dtype=np.float32)
            if key not in {"valid_time", "wind_components_reference"}
            else value
            for key, value in arrays.items()
        },
    )
    print(
        f"WRF native profile ready: {model_key}, {nx}x{ny}, {nz} levels, "
        f"time={valid_time or 'unknown'}, wind={wind_reference}"
    )
    return grid_path, profile_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wrfout", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--model-key", required=True)
    parser.add_argument("--variant", choices=("wrf", "wrf2"), required=True)
    parser.add_argument("--resolution-km", type=int)
    args = parser.parse_args()
    write_profile_outputs(
        args.wrfout,
        args.output_dir,
        args.model,
        args.model_key,
        args.variant,
        args.resolution_km,
    )


if __name__ == "__main__":
    main()
