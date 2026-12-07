#!/usr/bin/env python3
"""Extract image-derived radial velocity values from CPTEC PPI-V radar frames.

The source is a rendered PNG, not the original Doppler gate data. Results are
therefore image-derived estimates and must retain the source legend and QC.
Geographic coordinates are intentionally withheld until image geometry is
calibrated from authoritative layer metadata.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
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
NODATA = -32768  # int16 sentinel; data are stored in tenths of the legend unit.
USER_AGENT = "SideralMeteorologia-RadarNowcasting/0.1 (image-derived PPI-V pilot)"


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


def classify_rgba(
    rgba: np.ndarray,
    legend: list[dict[str, Any]],
    max_color_distance: float = 42.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Map opaque pixels to interpolated legend values, stored as tenths."""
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
    out[accepted] = np.rint(best_value[accepted] * 10.0).astype(np.int16)
    grid = out.reshape(rows, cols)
    valid = grid != NODATA
    residual = np.sqrt(best_dist2[accepted])
    qc = {
        "totalPixels": int(rows * cols),
        "opaquePixels": int(valid_alpha.sum()),
        "classifiedPixels": int(accepted.sum()),
        "nodataPixels": int((~valid).sum()),
        "classifiedPercentOfOpaque": round(
            100.0 * int(accepted.sum()) / max(1, int(valid_alpha.sum())), 3
        ),
        "meanPaletteDistanceRgb": round(float(residual.mean()), 3) if residual.size else None,
        "p95PaletteDistanceRgb": round(float(np.percentile(residual, 95)), 3) if residual.size else None,
        "maxPaletteDistanceRgb": round(float(residual.max()), 3) if residual.size else None,
        "maxAcceptedPaletteDistanceRgb": max_color_distance,
    }
    return grid, qc


def stats_for_grid(grid: np.ndarray) -> dict[str, Any]:
    valid = grid[grid != NODATA].astype(np.float64) / 10.0
    if not valid.size:
        return {
            "count": 0, "min": None, "max": None, "mean": None,
            "p05": None, "p50": None, "p95": None,
        }
    return {
        "count": int(valid.size),
        "min": round(float(valid.min()), 1),
        "max": round(float(valid.max()), 1),
        "mean": round(float(valid.mean()), 2),
        "p05": round(float(np.percentile(valid, 5)), 1),
        "p50": round(float(np.percentile(valid, 50)), 1),
        "p95": round(float(np.percentile(valid, 95)), 1),
    }


def build_document(
    image_bytes: bytes,
    legend_payload: dict[str, Any],
    timestamp: str,
    source_url: str,
    legend_url: str,
    max_color_distance: float = 42.0,
) -> dict[str, Any]:
    if not re.fullmatch(r"\d{12}", timestamp):
        raise ValueError("timestamp deve estar no formato YYYYMMDDHHMM.")
    frame_time = datetime.strptime(timestamp, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    legend = parse_legend(legend_payload)
    try:
        from io import BytesIO
        image = Image.open(BytesIO(image_bytes)).convert("RGBA")
    except Exception as exc:
        raise ValueError(f"Imagem de radar inválida: {exc}") from exc
    rgba = np.asarray(image, dtype=np.uint8)
    grid, qc = classify_rgba(rgba, legend, max_color_distance=max_color_distance)
    if qc["classifiedPixels"] == 0:
        raise ValueError("Nenhum pixel correspondeu à legenda Doppler.")

    return {
        "schema": "sideral.radar.ppi-vr.image-derived.v1",
        "product": {
            "id": "ppi-vr",
            "name": "PPI-V — velocidade radial Doppler (extraída de imagem)",
            "radar": "DECEA Pico do Couto",
            "layerId": DEFAULT_LAYER,
            "elevation": 1,
            "timestamp": frame_time.isoformat().replace("+00:00", "Z"),
            "sourceOrganization": "CPTEC/INPE",
            "unit": legend_payload.get("unit"),
            "unitStatus": (
                "not_provided_by_source_legend"
                if legend_payload.get("unit") is None else "provided_by_source"
            ),
            "dataStatus": "image_derived_estimate_not_raw_doppler_gates",
        },
        "source": {
            "frameUrl": source_url,
            "legendUrl": legend_url,
            "imageSha256": hashlib.sha256(image_bytes).hexdigest(),
            "legendOrigin": legend_payload.get("origin"),
            "retrievedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        },
        "grid": {
            "width": int(image.width),
            "height": int(image.height),
            "encoding": "int16_tenths_of_legend_unit",
            "nodata": NODATA,
            "pixelOrigin": "top_left",
            "pixelCenterConvention": "integer_pixel_centers",
            "values": grid.tolist(),
        },
        "legend": [
            {"value": item["value"], "label": item["label"], "color": item["color"]}
            for item in legend
        ],
        "georeferencing": {
            "status": "not_calibrated",
            "reason": (
                "A legenda e o PNG não informam centro em pixels, extensão espacial, "
                "resolução ou projeção. Latitude/longitude não serão inventadas."
            ),
            "required": [
                "radar_center_pixel_x", "radar_center_pixel_y",
                "map_projection_or_range_km", "image_orientation",
            ],
            "radarStationCoordinates": None,
        },
        "qualityControl": qc,
        "statistics": stats_for_grid(grid),
        "limitations": [
            "Produto digitalizado de PNG; não recupera os bins Doppler originais.",
            "A legenda informa unit=null; a unidade física não foi assumida.",
            "A escala de cores foi interpolada entre amostras vizinhas; os valores são aproximados.",
            "Pixels transparentes ou fora da paleta são nodata.",
            "Sem projeção/extent, a grade permanece em coordenadas de pixel, não latitude/longitude.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timestamp", required=True, help="Tempo UTC YYYYMMDDHHMM")
    parser.add_argument("--frame-url", default="", help="URL completa da imagem PPI-V")
    parser.add_argument("--image", type=Path, help="PNG local (modo fixture/teste)")
    parser.add_argument("--legend-url", default=DEFAULT_LEGEND_URL)
    parser.add_argument("--legend-file", type=Path, help="JSON local da legenda")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-color-distance", type=float, default=42.0)
    args = parser.parse_args(argv)

    if bool(args.image) == bool(args.frame_url):
        parser.error("Informe exatamente um entre --image e --frame-url.")
    if args.legend_file:
        legend_payload = json.loads(args.legend_file.read_text(encoding="utf-8"))
    else:
        legend_payload = json.loads(http_get(args.legend_url).decode("utf-8"))
    if args.image:
        image_bytes = args.image.read_bytes()
        source_url = f"fixture://{args.image.name}"
    else:
        image_bytes = http_get(args.frame_url)
        source_url = args.frame_url
    document = build_document(
        image_bytes,
        legend_payload,
        args.timestamp,
        source_url,
        args.legend_url if not args.legend_file else f"fixture://{args.legend_file.name}",
        args.max_color_distance,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(args.output),
        "shape": [document["grid"]["height"], document["grid"]["width"]],
        "qualityControl": document["qualityControl"],
        "statistics": document["statistics"],
        "georeferencing": document["georeferencing"]["status"],
        "unit": document["product"]["unit"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
