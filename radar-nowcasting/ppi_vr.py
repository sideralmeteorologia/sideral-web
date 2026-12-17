#!/usr/bin/env python3
"""Convert CPTEC PPI-V PNG colors into a 360-ray polar Sideral binary grid.

This is an image-derived velocity estimate, not the radar's native Doppler gate
format. The binary file has a 80-byte little-endian header followed by a
row-major int16 grid. Values are stored in tenths of m/s (legend unit of the CPTEC PPI-V).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image

DEFAULT_LAYER = "decea~picocouto~ppi~ppivr"
DEFAULT_LEGEND_URL = (
    "https://nowcasting.cptec.inpe.br/api/v1/paths/radar/layers/"
    f"{DEFAULT_LAYER}/legend"
)
DEFAULT_FRAME_BASE = (
    "https://nowcasting.cptec.inpe.br/api/v1/paths/frames/radar/"
    f"{DEFAULT_LAYER}"
)
NODATA = -32768
USER_AGENT = "SideralMeteorologia-RadarNowcasting/0.3 (PPI-V PNG and BIN pilot)"

# SIDERAL-RADAR-BIN v2: polar matrix (360 azimuths x radial gates).
HEADER = struct.Struct("<8sHHIIiBBBB16s16s4sHHff4s")
MAGIC = b"SRADVR02"
VERSION = 2
AZIMUTH_COUNT = 360
RANGE_MAX_KM = 250.0
DTYPE_INT16_LE = 1
UNIT_UNKNOWN = 0
VALUE_SCALE = 10


def http_get(url: str, timeout: int = 45) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status} ao baixar {url}")
            return response.read()
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError(f"Falha ao acessar {url}: {exc}") from exc


def parse_legend(payload: dict[str, Any]) -> list[dict[str, Any]]:
    entries = payload.get("entries")
    if not isinstance(entries, list) or len(entries) < 2:
        raise ValueError("Legenda sem entries suficientes.")
    result = []
    for entry in entries:
        color = str(entry.get("color", ""))
        value = entry.get("value")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError(f"Cor inválida na legenda: {color!r}")
        if not isinstance(value, (int, float)):
            raise ValueError(f"Valor inválido na legenda: {entry!r}")
        rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        result.append({
            "value": float(value),
            "color": color.lower(),
            "rgb": rgb,
            "label": str(entry.get("label", value)),
        })
    result.sort(key=lambda item: item["value"])
    if len({item["value"] for item in result}) != len(result):
        raise ValueError("A legenda contém valores duplicados.")
    return result



def _merc_y(lat_deg):
    return np.log(np.tan(np.pi / 4 + np.radians(lat_deg) / 2))


def merc_mid_lat(south: float, north: float) -> float:
    """Latitude do centro vertical de uma imagem Web Mercator (centro do radar no CPTEC)."""
    return float(np.degrees(2 * np.arctan(np.exp((_merc_y(south) + _merc_y(north)) / 2)) - np.pi / 2))


def resample_ppi_to_polar(rgba: np.ndarray, azimuth_count: int = AZIMUTH_COUNT,
                          range_max_km: float = RANGE_MAX_KM,
                          bounds: tuple[float, float, float, float] | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Amostra o PPI renderizado em raios (sentido horário a partir do norte) e gates.

    Com ``bounds`` (oeste, sul, leste, norte do catálogo do CPTEC), a imagem é
    tratada como Web Mercator: cada gate é posicionado pela distância e azimute
    reais a partir do centro do radar, o alcance é a menor distância do centro à
    borda e o espaçamento dos gates é o tamanho do pixel no centro. Sem bounds,
    vale a suposição antiga (círculo inscrito = ``range_max_km``).
    A amostragem é por vizinho mais próximo: misturar cores da legenda criaria
    velocidades que não existem no produto do CPTEC. Não são gates nativos.
    """
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        raise ValueError("A imagem precisa ser RGBA.")
    height, width, _ = rgba.shape
    az_deg = np.arange(azimuth_count, dtype=np.float64) * (360.0 / azimuth_count)
    az = np.deg2rad(az_deg)[:, None]
    if bounds is not None:
        west, south, east, north = (float(v) for v in bounds)
        if not (-180 <= west < east <= 180 and -85 < south < north < 85):
            raise ValueError(f"bounds incoerentes (oeste,sul,leste,norte): {bounds}")
        lat0 = merc_mid_lat(south, north)
        lon0 = (west + east) / 2
        km_lat = 111.32
        km_lon = 111.32 * np.cos(np.radians(lat0))
        # Distância do centro a cada borda, ao longo dos eixos.
        reach = min((east - lon0) * km_lon, (lon0 - west) * km_lon,
                    (north - lat0) * km_lat, (lat0 - south) * km_lat)
        pixel_km = (east - west) * km_lon / width
        gates = int(np.floor(reach / pixel_km))
        if gates < 10 or not 20 <= reach <= 600:
            raise ValueError(f"geometria implausível: alcance {reach:.1f} km, {gates} gates")
        r_km = (np.arange(gates) + 0.5) * pixel_km
        # Destino esférico a partir do centro (precisão melhor que plano a 250 km).
        R = 6371.0088
        phi0, lam0 = np.radians(lat0), np.radians(lon0)
        d = r_km[None, :] / R
        phi = np.arcsin(np.sin(phi0) * np.cos(d) + np.cos(phi0) * np.sin(d) * np.cos(az))
        lam = lam0 + np.arctan2(np.sin(az) * np.sin(d) * np.cos(phi0), np.cos(d) - np.sin(phi0) * np.sin(phi))
        lat, lon = np.degrees(phi), np.degrees(lam)
        xs = (lon - west) / (east - west) * width - 0.5
        ys = (_merc_y(north) - _merc_y(lat)) / (_merc_y(north) - _merc_y(south)) * height - 0.5
        range_max_km = float(gates * pixel_km)
        geometry = {"bounds": [west, south, east, north], "siteLat": lat0, "siteLon": lon0,
                    "projection": "web_mercator_from_cptec_catalog_bounds", "rangeAssumed": False}
    else:
        cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
        radius = max(1.0, (min(width, height) - 1) / 2.0)
        gates = int(np.floor(radius))
        r_px = (np.arange(gates, dtype=np.float64) + 0.5) * (radius / gates)
        xs, ys = cx + np.sin(az) * r_px[None, :], cy - np.cos(az) * r_px[None, :]
        geometry = {"projection": "inscribed_circle_assumed", "rangeAssumed": True}
    xi = np.clip(np.rint(xs).astype(np.int64), 0, width - 1)
    yi = np.clip(np.rint(ys).astype(np.int64), 0, height - 1)
    polar = rgba[yi, xi].astype(np.uint8)
    meta = {
        "azimuthCount": int(azimuth_count), "azimuthStartDeg": 0.0,
        "azimuthStepDeg": 360.0 / azimuth_count,
        "azimuthConvention": "0=north, clockwise",
        "gateCount": int(gates), "rangeMaxKm": float(range_max_km),
        "gateSpacingKm": float(range_max_km / gates),
        "elevationSweep": 1, "elevationDegrees": None,
        "sampling": "nearest_from_rendered_ppi_png", "nativeGates": False,
        "unit": "m/s",
    }
    meta.update(geometry)
    return polar, meta


def classify_rgba(
    rgba: np.ndarray,
    legend: list[dict[str, Any]],
    max_color_distance: float = 42.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Classify opaque pixels against line segments between legend RGB colors."""
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        raise ValueError("A imagem precisa ser RGBA.")
    rows, cols, _ = rgba.shape
    pixels = rgba[:, :, :3].reshape(-1, 3).astype(np.float32)
    alpha = rgba[:, :, 3].reshape(-1)
    valid_alpha = alpha >= 16
    out = np.full(pixels.shape[0], NODATA, dtype=np.int16)
    best_dist2 = np.full(pixels.shape[0], np.inf, dtype=np.float32)
    best_value = np.zeros(pixels.shape[0], dtype=np.float32)

    palette = np.array([item["rgb"] for item in legend], dtype=np.float32)
    values = np.array([item["value"] for item in legend], dtype=np.float32)
    for i in range(len(palette) - 1):
        start = palette[i]
        delta = palette[i + 1] - start
        denom = float(np.dot(delta, delta))
        if denom <= 0:
            continue
        t = np.clip(((pixels - start) @ delta) / denom, 0.0, 1.0)
        projected = start + t[:, None] * delta
        residual = pixels - projected
        dist2 = np.einsum("ij,ij->i", residual, residual)
        better = valid_alpha & (dist2 < best_dist2)
        best_dist2[better] = dist2[better]
        best_value[better] = values[i] + t[better] * (values[i + 1] - values[i])

    accepted = valid_alpha & (best_dist2 <= max_color_distance**2)
    out[accepted] = np.rint(best_value[accepted] * VALUE_SCALE).astype(np.int16)
    grid = out.reshape(rows, cols)
    residual = np.sqrt(best_dist2[accepted])
    qc = {
        "totalPixels": int(rows * cols),
        "opaquePixels": int(valid_alpha.sum()),
        "classifiedPixels": int(accepted.sum()),
        "nodataPixels": int((grid == NODATA).sum()),
        "classifiedPercentOfOpaque": round(
            100.0 * int(accepted.sum()) / max(1, int(valid_alpha.sum())), 3
        ),
        "meanPaletteDistanceRgb": round(float(residual.mean()), 3) if residual.size else None,
        "p95PaletteDistanceRgb": round(float(np.percentile(residual, 95)), 3) if residual.size else None,
        "maxPaletteDistanceRgb": round(float(residual.max()), 3) if residual.size else None,
    }
    return grid, qc


def encode_binary(grid: np.ndarray, timestamp: str, range_max_km: float = RANGE_MAX_KM) -> bytes:
    """Encode a PPI-V grid in Sideral Radar Binary v2."""
    if not re.fullmatch(r"\d{12}", timestamp):
        raise ValueError("timestamp deve estar no formato YYYYMMDDHHMM.")
    if grid.ndim != 2 or grid.dtype.kind not in {"i", "u"}:
        raise ValueError("A grade precisa ser uma matriz inteira 2D.")
    height, width = grid.shape
    if width > 0xFFFFFFFF or height > 0xFFFFFFFF:
        raise ValueError("Dimensões excedem o formato binário.")
    if np.any(grid < -32768) or np.any(grid > 32767):
        raise ValueError("Valores fora do intervalo int16.")
    timestamp_bytes = timestamp.encode("ascii").ljust(16, b"\0")
    station_bytes = b"PICO_DO_COUTO".ljust(16, b"\0")
    header = HEADER.pack(
        MAGIC, VERSION, HEADER.size, width, height, NODATA,
        DTYPE_INT16_LE, VALUE_SCALE, UNIT_UNKNOWN, 0,
        timestamp_bytes, station_bytes, b"\0" * 4,
        height, width, float(range_max_km), float(range_max_km) / width, b"\0" * 4,
    )
    payload = np.asarray(grid, dtype="<i2", order="C").tobytes(order="C")
    return header + payload


def decode_binary(data: bytes) -> tuple[dict[str, Any], np.ndarray]:
    """Read and validate a Sideral Radar Binary v2 file."""
    if len(data) < HEADER.size:
        raise ValueError("Arquivo BIN menor que o cabeçalho.")
    fields = HEADER.unpack(data[:HEADER.size])
    (magic, version, header_size, width, height, nodata,
     dtype_code, scale, unit_code, flags, timestamp, station, _,
     azimuth_count, gate_count, range_max_km, gate_spacing_km, _) = fields
    if magic != MAGIC or version != VERSION or header_size != HEADER.size:
        raise ValueError("Magic/version/cabeçalho BIN incompatível.")
    if dtype_code != DTYPE_INT16_LE or scale != VALUE_SCALE:
        raise ValueError("Codificação numérica BIN não suportada.")
    expected = HEADER.size + width * height * 2
    if len(data) != expected:
        raise ValueError(f"Tamanho BIN incorreto: {len(data)}; esperado {expected}.")
    grid = np.frombuffer(data, dtype="<i2", offset=HEADER.size).reshape(height, width).copy()
    if nodata != NODATA:
        raise ValueError("Sentinela nodata inesperada.")
    meta = {
        "version": version,
        "headerBytes": header_size,
        "width": width,
        "height": height,
        "nodata": nodata,
        "dtype": "int16-le",
        "valueScale": scale,
        "unitCode": unit_code,
        "timestamp": timestamp.rstrip(b"\0").decode("ascii"),
        "station": station.rstrip(b"\0").decode("ascii"),
        "flags": flags,
        "azimuthCount": azimuth_count,
        "azimuthStartDeg": 0.0,
        "azimuthStepDeg": 360.0 / azimuth_count,
        "azimuthConvention": "0=north, clockwise",
        "gateCount": gate_count,
        "rangeMaxKm": range_max_km,
        "gateSpacingKm": gate_spacing_km,
        "elevationSweep": 1,
        "elevationDegrees": None,
        "sampling": "bilinear_from_rendered_ppi_png",
        "nativeGates": False,
        "payloadBytes": width * height * 2,
    }
    return meta, grid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timestamp", required=True, help="Horário UTC YYYYMMDDHHMM")
    parser.add_argument("--frame-url", default="", help="URL completa do frame PNG")
    parser.add_argument("--image", type=Path, help="PNG local para teste")
    parser.add_argument("--legend-url", default=DEFAULT_LEGEND_URL)
    parser.add_argument("--legend-file", type=Path, help="JSON local da legenda")
    parser.add_argument("--output", type=Path, required=True, help="Arquivo binário .bin")
    parser.add_argument("--png-output", type=Path, help="PNG de visualização cartográfica")
    parser.add_argument("--max-color-distance", type=float, default=42.0)
    parser.add_argument("--bounds", default="",
                        help="oeste,sul,leste,norte do frame (catálogo do CPTEC); vazio = círculo de 250 km assumido")
    args = parser.parse_args(argv)

    if bool(args.image) == bool(args.frame_url):
        parser.error("Informe exatamente um entre --image e --frame-url.")
    if args.output.suffix.lower() != ".bin":
        parser.error("--output precisa terminar em .bin.")
    if args.png_output and args.png_output.suffix.lower() != ".png":
        parser.error("--png-output precisa terminar em .png.")
    frame_time = datetime.strptime(args.timestamp, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)

    if args.legend_file:
        legend_payload = json.loads(args.legend_file.read_text(encoding="utf-8"))
    else:
        legend_payload = json.loads(http_get(args.legend_url).decode("utf-8"))
    legend = parse_legend(legend_payload)

    if args.image:
        image_bytes = args.image.read_bytes()
    else:
        image_bytes = http_get(args.frame_url)

    from io import BytesIO
    try:
        image = Image.open(BytesIO(image_bytes)).convert("RGBA")
    except Exception as exc:
        raise ValueError(f"Imagem de radar inválida: {exc}") from exc

    bounds = tuple(float(v) for v in args.bounds.split(",")) if args.bounds else None
    if bounds is not None and len(bounds) != 4:
        raise SystemExit("--bounds precisa de 4 números: oeste,sul,leste,norte")
    polar_rgba, polar_meta = resample_ppi_to_polar(np.asarray(image, dtype=np.uint8), bounds=bounds)
    grid, qc = classify_rgba(polar_rgba, legend, args.max_color_distance)
    qc["polarGeometry"] = polar_meta
    if qc["classifiedPixels"] == 0:
        raise ValueError("Nenhum pixel correspondeu à legenda Doppler.")

    binary = encode_binary(grid, args.timestamp, polar_meta["rangeMaxKm"])
    meta, check_grid = decode_binary(binary)
    if not np.array_equal(grid, check_grid):
        raise RuntimeError("Falha na verificação de ida e volta do BIN.")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(binary)
    png_preview = None
    if args.png_output:
        from map_preview import render_map_preview
        png_preview = render_map_preview(
            image_bytes, legend_payload, args.timestamp, args.png_output
        )
    valid = grid[grid != NODATA].astype(np.float64) / VALUE_SCALE
    stats = {
        "count": int(valid.size),
        "min": round(float(valid.min()), 1),
        "max": round(float(valid.max()), 1),
        "mean": round(float(valid.mean()), 2),
        "p05": round(float(np.percentile(valid, 5)), 1),
        "p50": round(float(np.percentile(valid, 50)), 1),
        "p95": round(float(np.percentile(valid, 95)), 1),
    }
    print(json.dumps({
        "output": str(args.output),
        "pngPreview": png_preview,
        "format": "SIDERAL-RADAR-BIN-v2",
        "sizeBytes": len(binary),
        "header": meta,
        "qualityControl": qc,
        "statistics": stats,
        "legendUnit": legend_payload.get("unit") or "m/s",  # CPTEC PPI-V: m/s, 1ª elevação
        "georeferencing": "not_calibrated",
        "polarGeometry": polar_meta,
        "imageSha256": hashlib.sha256(image_bytes).hexdigest(),
        "timestampUtc": frame_time.isoformat().replace("+00:00", "Z"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
