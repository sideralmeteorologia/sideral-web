#!/usr/bin/env python3
"""Derive experimental Doppler diagnostics from the Sideral PPI-V image grid.

IMPORTANT: input values are digitized from a rendered CPTEC PNG. The source
legend is in m/s (CPTEC PPI-V, first elevation); the samples are not native radar gates.
Outputs are therefore image-derived experimental diagnostics, never m/s.
"""
from __future__ import annotations
import argparse
import json
import struct
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap

PPI_HEADER = struct.Struct("<8sHHIIiBBBB16s16s4sHHff4s")
OUT_HEADER = struct.Struct("<8sHHIIff16s16s16s8s8s16s")
OUT_MAGIC = b"SRDOP001"
NODATA = np.float32(-9999.0)


def read_ppi(path: Path):
    raw = path.read_bytes()
    if len(raw) < PPI_HEADER.size:
        raise ValueError("PPI-V BIN truncado")
    f = PPI_HEADER.unpack(raw[:PPI_HEADER.size])
    magic, version, hsize, width, height, nodata, dtype, scale, unit = f[:9]
    if (magic, version, hsize, dtype, scale) != (b"SRADVR02", 2, 80, 1, 10):
        raise ValueError("Formato PPI-V não suportado")
    if len(raw) != hsize + width * height * 2:
        raise ValueError("Dimensões do PPI-V não correspondem ao payload")
    grid = np.frombuffer(raw, dtype="<i2", offset=hsize).reshape(height, width)
    values = grid.astype(np.float32) / float(scale)
    values[grid == nodata] = np.nan
    return values, {
        "width": width, "height": height, "rangeMaxKm": float(f[15]),
        "gateSpacingKm": float(f[16]), "timestamp": f[10].rstrip(bytes([0])).decode(),
        "station": f[11].rstrip(bytes([0])).decode(), "unitCode": unit,
        "nativeGates": False, "source": "digitized_rendered_PPI_V",
    }


def derive(vr: np.ndarray, meta: dict):
    if vr.ndim != 2 or vr.shape[0] != 360:
        raise ValueError(f"Esperada matriz polar 360 x gates; recebida {vr.shape}")
    nr, ng = vr.shape
    dr = max(float(meta["gateSpacingKm"]), 1e-6)
    r = np.maximum((np.arange(ng, dtype=np.float32) + .5) * dr, dr / 2)
    # Azimuthal derivative in degrees converted to arc length at each range.
    dtheta = 2 * np.pi / nr
    valid = np.isfinite(vr)
    filled = np.where(valid, vr, 0.0)
    # Circular azimuth derivative (per km).
    az_next = np.roll(filled, -1, axis=0)
    az_prev = np.roll(filled, 1, axis=0)
    az_valid = np.roll(valid, -1, axis=0) & np.roll(valid, 1, axis=0) & valid
    shear = (az_next - az_prev) / (2 * dtheta * r[None, :])
    shear[~az_valid] = np.nan
    # Radial divergence proxy: dVr/dr + Vr/r. This is not full 2-D divergence.
    # Central difference only where both radial neighbours have data; otherwise
    # the zero fill of missing gates creates false divergence at echo edges.
    radial = np.full_like(filled, np.nan)
    radial[:, 1:-1] = (filled[:, 2:] - filled[:, :-2]) / (2 * dr)
    div_valid = np.zeros_like(valid)
    div_valid[:, 1:-1] = valid[:, 1:-1] & valid[:, 2:] & valid[:, :-2]
    divergence = radial + filled / r[None, :]
    divergence[~div_valid] = np.nan
    # Rotational velocity: half the velocity difference across the azimuthal
    # neighbours, Vrot = (V(az+1) - V(az-1)) / 2. Previously 0.5 * shear * r,
    # which is dV/dtheta per radian and overstated Vrot by ~28.6x at 1 deg.
    vrot = 0.5 * (az_next - az_prev)
    vrot[~az_valid] = np.nan
    # NROT: dimensionless normalized absolute azimuthal shear (0..1).
    finite = np.abs(shear[np.isfinite(shear)])
    scale = float(np.percentile(finite, 99)) if finite.size else 0.0
    nrot = np.clip(np.abs(shear) / scale, 0, 1) if scale > 0 else np.full_like(shear, np.nan)
    return {
        "NROT": (nrot, "1", "abs azimuthal shear / scene p99; scan-relative, not WSR-88D NROT"),
        "SHEAR": (shear, "m/s/km", "azimuthal derivative of image-derived radial-velocity values"),
        "DIVERGENCIA": (divergence, "m/s/km", "radial divergence proxy dVr/dr + Vr/r; not full 2-D divergence"),
        "VROT": (vrot, "m/s", "half velocity difference across azimuthal neighbours; no dealiasing"),
    }


def write_product(path: Path, grid: np.ndarray, meta: dict, product: str, unit: str, method: str):
    h, w = grid.shape
    ts = meta["timestamp"].encode()[:16].ljust(16, bytes([0]))
    station = meta["station"].encode()[:16].ljust(16, bytes([0]))
    prod = product.encode()[:16].ljust(16, bytes([0]))
    u = unit.encode()[:8].ljust(8, bytes([0]))
    status = b"ESTIMATED".ljust(8, bytes([0]))
    method_b = method.encode("utf-8")[:16].ljust(16, bytes([0]))
    header = OUT_HEADER.pack(OUT_MAGIC, 1, OUT_HEADER.size, w, h, float(NODATA), 1.0,
                             ts, station, prod, u, status, method_b)
    values = np.where(np.isfinite(grid), grid, NODATA).astype("<f4")
    path.write_bytes(header + values.tobytes())


# Zero (sem sinal) em cinza e contraste crescente com o módulo, como nos
# visualizadores operacionais: azul/ciano negativo, laranja/vermelho positivo.
DIVERGING = LinearSegmentedColormap.from_list("sideral_div", [
    (0.0, "#1b3cff"), (0.25, "#2fb7ff"), (0.45, "#a8b4c0"), (0.5, "#6e6e74"),
    (0.55, "#c0b0a8"), (0.75, "#ff9a1f"), (1.0, "#e0141b")], N=512)
SEQUENTIAL = LinearSegmentedColormap.from_list("sideral_seq", [
    (0.0, "#6e6e74"), (0.3, "#f2e51b"), (0.6, "#ff6a00"), (1.0, "#d8141b")], N=512)


def render(path: Path, grid: np.ndarray, product: str, unit: str, meta: dict):
    fig, ax = plt.subplots(figsize=(9, 8), subplot_kw={"projection": "polar"})
    theta = np.linspace(0, 2*np.pi, grid.shape[0], endpoint=False)
    r = (np.arange(grid.shape[1]) + .5) * meta["gateSpacingKm"]
    masked = np.ma.masked_invalid(grid)
    finite = np.abs(grid[np.isfinite(grid)])
    span = float(np.percentile(finite, 99)) if finite.size else 1.0
    span = span if span > 0 else 1.0
    if product == "NROT":
        kwargs = {"cmap": SEQUENTIAL, "vmin": 0.0, "vmax": max(span, 1.0)}
    else:
        kwargs = {"cmap": DIVERGING, "vmin": -span, "vmax": span}
    ax.set_facecolor("#111114")
    mesh = ax.pcolormesh(theta, r, masked.T, shading="auto", **kwargs)
    ax.set_theta_zero_location("N")
    ax.set_theta_direction(-1)
    ax.set_title(f"SIDERAL | {meta['station']} | {product}\n{meta['timestamp']} UTC | ESTIMATIVA DE IMAGEM")
    fig.colorbar(mesh, ax=ax, pad=.1, label=unit)
    fig.text(.5, .015, "PPI-V da 1ª elevação digitalizado (m/s); amostras da imagem, não gates nativos; sem dealiasing",
             ha="center", fontsize=8)
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    a = p.parse_args()
    vr, meta = read_ppi(a.input)
    products = derive(vr, meta)
    a.output_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for name, (grid, unit, method) in products.items():
        stem = f"doppler_{name.lower()}_{meta['timestamp']}"
        bp, pp = a.output_dir / f"{stem}.bin", a.output_dir / f"{stem}.png"
        write_product(bp, grid, meta, name, unit, method)
        render(pp, grid, name, unit, meta)
        summary.append({"product": name, "bin": str(bp), "png": str(pp),
                        "validPixels": int(np.isfinite(grid).sum()), "unit": unit,
                        "status": "ESTIMATED_IMAGE_DERIVED", "method": method})
    print(json.dumps({"source": str(a.input), "sourceMetadata": meta,
                      "products": summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
