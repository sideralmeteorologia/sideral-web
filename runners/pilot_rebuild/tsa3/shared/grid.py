#!/usr/bin/env python3
"""Validate WRF Arakawa-C mass/staggered grid dimensions and physical spacing."""
from __future__ import annotations

def validate_wrf_grid(ds, lat, lon, *, expected_e_we: int, expected_e_sn: int, expected_dx_m: int = 4000, expected_dy_m: int = 4000, context: str = 'WRF output') -> dict:
    dimensions = getattr(ds, 'dimensions', {})
    required = ('west_east', 'south_north', 'west_east_stag', 'south_north_stag')
    missing = [name for name in required if name not in dimensions]
    if missing:
        raise RuntimeError(f'{context}: dimensoes NetCDF ausentes: {missing}')

    mass_nx = len(dimensions['west_east'])
    mass_ny = len(dimensions['south_north'])
    staggered_nx = len(dimensions['west_east_stag'])
    staggered_ny = len(dimensions['south_north_stag'])
    expected_mass_nx = expected_e_we - 1
    expected_mass_ny = expected_e_sn - 1

    if (staggered_nx, staggered_ny) != (expected_e_we, expected_e_sn):
        raise RuntimeError(f'{context}: grade escalonada incorreta; esperado {expected_e_we}x{expected_e_sn}, encontrado {staggered_nx}x{staggered_ny}')
    if (mass_nx, mass_ny) != (expected_mass_nx, expected_mass_ny):
        raise RuntimeError(f'{context}: grade de massa incorreta; esperado {expected_mass_nx}x{expected_mass_ny}, encontrado {mass_nx}x{mass_ny}')
    expected_shape = (mass_ny, mass_nx)
    if lat is None or tuple(lat.shape) != expected_shape:
        raise RuntimeError(f'{context}: XLAT deveria ter shape {expected_shape}, recebeu {None if lat is None else lat.shape}')
    if lon is None or tuple(lon.shape) != expected_shape:
        raise RuntimeError(f'{context}: XLONG deveria ter shape {expected_shape}, recebeu {None if lon is None else lon.shape}')

    dx_m = int(round(float(getattr(ds, 'DX', 0))))
    dy_m = int(round(float(getattr(ds, 'DY', 0))))
    if (dx_m, dy_m) != (expected_dx_m, expected_dy_m):
        raise RuntimeError(f'{context}: DX/DY incorretos; esperado {expected_dx_m}/{expected_dy_m} m, encontrado {dx_m}/{dy_m} m')

    return {'mass_nx':mass_nx,'mass_ny':mass_ny,'staggered_nx':staggered_nx,'staggered_ny':staggered_ny,'dx_m':dx_m,'dy_m':dy_m}
