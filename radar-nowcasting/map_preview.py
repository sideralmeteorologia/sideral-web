#!/usr/bin/env python3
"""Render a provisional, map-backed PPI-V preview in a Sideral visual style.

The CPTEC frame is an image, not a georeferenced gate grid. This renderer places
it around the published Pico do Couto location using the published 250 km
quantitative range as a provisional scale. It must not be described as
georeferencing validated against native radar gates.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import math
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

WIDTH = 1400
HEIGHT = 815
HEADER_HEIGHT = 40
MAP_HEIGHT = HEIGHT

RADAR_LAT = -22.450
RADAR_LON = -43.297
QUANTITATIVE_RANGE_KM = 250.0

# A wide regional viewport, with the radar slightly right of center and above
# the vertical midpoint, matching the framing of the supplied visual reference.
VIEW_WIDTH_KM = 900.0
VIEW_HEIGHT_KM = VIEW_WIDTH_KM * MAP_HEIGHT / WIDTH
VIEW_CENTER_X_OFFSET_KM = -27.0
VIEW_CENTER_Y_OFFSET_KM = -22.5

USER_AGENT = "SideralMeteorologia-RadarNowcasting/0.3 (+https://github.com/sideralmeteorologia/sideral-web)"


def _http_get(url: str, timeout: int = 12) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*"})
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {url}")
        return response.read()


def _mercator_world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    lat = max(-85.05112878, min(85.05112878, lat))
    size = 256 * (2 ** zoom)
    x = (lon + 180.0) / 360.0 * size
    sin_lat = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi)) * size
    return x, y


def _local_to_geo(x_km: float, y_km: float, center_lat: float, center_lon: float) -> tuple[float, float]:
    lat = center_lat + y_km / 111.32
    lon = center_lon + x_km / (111.32 * math.cos(math.radians(center_lat)))
    return lat, lon


def _viewport() -> tuple[float, float, float, float]:
    radar_center_lat = RADAR_LAT + VIEW_CENTER_Y_OFFSET_KM / 111.32
    radar_center_lon = RADAR_LON + VIEW_CENTER_X_OFFSET_KM / (
        111.32 * math.cos(math.radians(RADAR_LAT))
    )
    half_w = VIEW_WIDTH_KM / 2
    half_h = VIEW_HEIGHT_KM / 2
    north, west = _local_to_geo(-half_w, half_h, radar_center_lat, radar_center_lon)
    south, east = _local_to_geo(half_w, -half_h, radar_center_lat, radar_center_lon)
    return north, west, south, east


def _fallback_background() -> Image.Image:
    image = Image.new("RGB", (WIDTH, MAP_HEIGHT), (17, 31, 42))
    draw = ImageDraw.Draw(image, "RGBA")
    for x in range(0, WIDTH, 100):
        draw.line((x, 0, x, MAP_HEIGHT), fill=(105, 139, 156, 45), width=1)
    for y in range(0, MAP_HEIGHT, 100):
        draw.line((0, y, WIDTH, y), fill=(105, 139, 156, 45), width=1)
    return image


def _fetch_esri_basemap() -> tuple[Image.Image, int]:
    north, west, south, east = _viewport()
    zoom = 8
    x0, y0 = _mercator_world_px(north, west, zoom)
    x1, y1 = _mercator_world_px(south, east, zoom)
    left, top = min(x0, x1), min(y0, y1)
    right, bottom = max(x0, x1), max(y0, y1)
    tx0, ty0 = int(left // 256), int(top // 256)
    tx1, ty1 = int((right - 1) // 256), int((bottom - 1) // 256)
    mosaic = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256), (20, 36, 45))
    fetched = 0

    def get_tile(x: int, y: int) -> tuple[int, int, Image.Image | None]:
        url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{zoom}/{y}/{x}"
        try:
            tile = Image.open(BytesIO(_http_get(url))).convert("RGB")
            if tile.size != (256, 256):
                tile = tile.resize((256, 256), Image.Resampling.BILINEAR)
            return x, y, tile
        except Exception:
            return x, y, None

    coords = [(x, y) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(get_tile, x, y) for x, y in coords]
        for future in as_completed(futures):
            x, y, tile = future.result()
            if tile is not None:
                mosaic.paste(tile, ((x - tx0) * 256, (y - ty0) * 256))
                fetched += 1

    if fetched == 0:
        raise RuntimeError("Nenhum tile Esri foi recebido.")
    crop = (
        int(round(left - tx0 * 256)),
        int(round(top - ty0 * 256)),
        int(round(right - tx0 * 256)),
        int(round(bottom - ty0 * 256)),
    )
    crop = (
        max(0, crop[0]), max(0, crop[1]),
        min(mosaic.width, crop[2]), min(mosaic.height, crop[3]),
    )
    if crop[2] <= crop[0] or crop[3] <= crop[1]:
        raise RuntimeError("Recorte inválido do mosaico Esri.")
    return mosaic.crop(crop).resize((WIDTH, MAP_HEIGHT), Image.Resampling.LANCZOS), fetched


def _fetch_esri_reference_overlay() -> tuple[Image.Image, int]:
    """Fetch Esri's transparent administrative-boundary/place-name reference tiles."""
    north, west, south, east = _viewport()
    zoom = 8
    x0, y0 = _mercator_world_px(north, west, zoom)
    x1, y1 = _mercator_world_px(south, east, zoom)
    left, top = min(x0, x1), min(y0, y1)
    right, bottom = max(x0, x1), max(y0, y1)
    tx0, ty0 = int(left // 256), int(top // 256)
    tx1, ty1 = int((right - 1) // 256), int((bottom - 1) // 256)
    mosaic = Image.new("RGBA", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256), (0, 0, 0, 0))
    fetched = 0

    def get_tile(x: int, y: int) -> tuple[int, int, Image.Image | None]:
        url = (
            "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/"
            f"World_Boundaries_and_Places/MapServer/tile/{zoom}/{y}/{x}"
        )
        try:
            tile = Image.open(BytesIO(_http_get(url))).convert("RGBA")
            if tile.size != (256, 256):
                tile = tile.resize((256, 256), Image.Resampling.BILINEAR)
            return x, y, tile
        except Exception:
            return x, y, None

    coords = [(x, y) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(get_tile, x, y) for x, y in coords]
        for future in as_completed(futures):
            x, y, tile = future.result()
            if tile is not None:
                mosaic.alpha_composite(tile, ((x - tx0) * 256, (y - ty0) * 256))
                fetched += 1

    if fetched == 0:
        raise RuntimeError("Nenhum tile de fronteiras Esri foi recebido.")
    crop = (
        max(0, int(round(left - tx0 * 256))),
        max(0, int(round(top - ty0 * 256))),
        min(mosaic.width, int(round(right - tx0 * 256))),
        min(mosaic.height, int(round(bottom - ty0 * 256))),
    )
    if crop[2] <= crop[0] or crop[3] <= crop[1]:
        raise RuntimeError("Recorte inválido do overlay Esri.")
    overlay = mosaic.crop(crop).resize((WIDTH, MAP_HEIGHT), Image.Resampling.LANCZOS)
    return overlay, fetched


def _fetch_and_draw_boundaries(base: Image.Image) -> tuple[int, list[str]]:
    north, west, south, east = _viewport()
    query = (
        '[out:json][timeout:30];'
        f'relation["boundary"="administrative"]["admin_level"~"^(4|8)$"]'
        f'({south:.5f},{west:.5f},{north:.5f},{east:.5f});'
        'out center geom;'
    )
    request = Request(
        "https://overpass-api.de/api/interpreter",
        data=urlencode({"data": query}).encode("utf-8"),
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=38) as response:
        payload = json.loads(response.read().decode("utf-8"))

    zoom = 8
    wx0, wy0 = _mercator_world_px(north, west, zoom)
    wx1, wy1 = _mercator_world_px(south, east, zoom)
    draw = ImageDraw.Draw(base, "RGBA")
    labels: list[str] = []
    elements = payload.get("elements", [])
    for element in elements:
        if element.get("type") != "relation":
            continue
        level = str(element.get("tags", {}).get("admin_level", ""))
        color = (245, 249, 252, 175) if level == "4" else (235, 241, 245, 112)
        line_width = 2 if level == "4" else 1
        for member in element.get("members", []):
            geometry = member.get("geometry")
            if not geometry or member.get("type") != "way":
                continue
            points = []
            for point in geometry:
                px, py = _mercator_world_px(float(point["lat"]), float(point["lon"]), zoom)
                sx = (px - wx0) / (wx1 - wx0) * WIDTH
                sy = (py - wy0) / (wy1 - wy0) * MAP_HEIGHT
                points.append((sx, sy))
            if len(points) >= 2:
                draw.line(points, fill=color, width=line_width, joint="curve")

        name = str(element.get("tags", {}).get("name", "")).strip()
        center = element.get("center")
        if name in {
            "Rio de Janeiro", "Petrópolis", "Nova Iguaçu", "Duque de Caxias",
            "Niterói", "Juiz de Fora", "Resende", "Volta Redonda", "Cabo Frio",
            "Angra dos Reis", "Teresópolis", "Nova Friburgo", "Três Rios",
        } and center:
            px, py = _mercator_world_px(float(center["lat"]), float(center["lon"]), zoom)
            sx = (px - wx0) / (wx1 - wx0) * WIDTH
            sy = (py - wy0) / (wy1 - wy0) * MAP_HEIGHT
            if 5 <= sx < WIDTH - 5 and 5 <= sy < MAP_HEIGHT - 5:
                labels.append(f"{name}|{sx:.1f}|{sy:.1f}")

    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 12)
    except OSError:
        font = ImageFont.load_default()
    for item in labels:
        name, sx, sy = item.split("|")
        draw.text((float(sx) + 5, float(sy) + 4), name.upper(), font=font,
                  fill=(255, 255, 255, 230), stroke_width=2, stroke_fill=(0, 0, 0, 190))
    return len(elements), [item.split("|", 1)[0] for item in labels]


def _palette_color(value: float, entries: list[dict[str, Any]]) -> tuple[int, int, int]:
    if value <= entries[0]["value"]:
        return tuple(entries[0]["rgb"])
    if value >= entries[-1]["value"]:
        return tuple(entries[-1]["rgb"])
    for left, right in zip(entries, entries[1:]):
        if left["value"] <= value <= right["value"]:
            fraction = (value - left["value"]) / (right["value"] - left["value"])
            return tuple(
                int(round(a + fraction * (b - a)))
                for a, b in zip(left["rgb"], right["rgb"])
            )
    return tuple(entries[-1]["rgb"])


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf"]
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            pass
    return ImageFont.load_default()


def render_map_preview(
    frame_bytes: bytes,
    legend_payload: dict[str, Any],
    timestamp: str,
    output_path: Path,
    *,
    fetch_basemap: bool = True,
) -> dict[str, Any]:
    """Create a map-style PNG preview with a provisional radar overlay."""
    if len(timestamp) != 12 or not timestamp.isdigit():
        raise ValueError("timestamp deve estar no formato YYYYMMDDHHMM.")
    raw_entries = sorted(legend_payload.get("entries", []), key=lambda item: float(item["value"]))
    if len(raw_entries) < 2:
        raise ValueError("Legenda insuficiente para renderizar o PNG.")
    entries = []
    for item in raw_entries:
        color = str(item.get("color", ""))
        if len(color) != 7 or not color.startswith("#"):
            raise ValueError(f"Cor inválida na legenda: {color!r}")
        rgb = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
        entries.append({"value": float(item["value"]), "rgb": rgb})

    source = Image.open(BytesIO(frame_bytes)).convert("RGBA")
    width, height = source.size

    tiles = 0
    reference_tiles = 0
    boundaries = 0
    labels: list[str] = []
    if fetch_basemap:
        try:
            base, tiles = _fetch_esri_basemap()
        except Exception:
            base = _fallback_background()
        try:
            boundaries, labels = _fetch_and_draw_boundaries(base)
        except Exception:
            # Keep rendering if Overpass is unavailable.
            pass
        try:
            reference_overlay, reference_tiles = _fetch_esri_reference_overlay()
            base_rgba = Image.alpha_composite(base.convert("RGBA"), reference_overlay)
            base = base_rgba.convert("RGB")
        except Exception:
            # The imagery layer remains available if the reference layer is unavailable.
            pass
    else:
        base = _fallback_background()

    # The source PNG does not expose its native geographic transform. Use the
    # published 250 km quantitative range as a provisional centered scale.
    scale_x = QUANTITATIVE_RANGE_KM / (width / 2.0)
    scale_y = QUANTITATIVE_RANGE_KM / (height / 2.0)
    overlay_size = (
        max(1, int(round(width * scale_x / VIEW_WIDTH_KM * WIDTH))),
        max(1, int(round(height * scale_y / VIEW_HEIGHT_KM * MAP_HEIGHT))),
    )
    overlay = source.resize(overlay_size, Image.Resampling.BILINEAR)

    radar_x = WIDTH * (0.5 - VIEW_CENTER_X_OFFSET_KM / VIEW_WIDTH_KM)
    radar_y = MAP_HEIGHT * (0.5 + VIEW_CENTER_Y_OFFSET_KM / VIEW_HEIGHT_KM)
    left = int(round(radar_x - overlay.width / 2))
    top = int(round(radar_y - overlay.height / 2))
    base_rgba = base.convert("RGBA")
    base_rgba.alpha_composite(overlay, (left, top))

    draw = ImageDraw.Draw(base_rgba, "RGBA")
    # Pico do Couto radar locator.
    cx, cy = int(round(radar_x)), int(round(radar_y))
    draw.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), fill=(0, 188, 229, 225),
                 outline=(245, 250, 255, 245), width=3)
    draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=(255, 255, 255, 255))

    # Header and a continuous copy of the CPTEC source palette.
    header = Image.new("RGBA", (WIDTH, HEADER_HEIGHT), (5, 13, 22, 228))
    header_draw = ImageDraw.Draw(header, "RGBA")
    bar_left, bar_right = 14, WIDTH - 14
    bar_top, bar_bottom = 5, 18
    min_value = float(entries[0]["value"])
    max_value = float(entries[-1]["value"])
    for x in range(bar_left, bar_right):
        fraction = (x - bar_left) / max(1, bar_right - bar_left - 1)
        value = min_value + fraction * (max_value - min_value)
        color = _palette_color(value, entries)
        header_draw.line((x, bar_top, x, bar_bottom), fill=(*color, 255))
    tick_values = [float(item["value"]) for item in entries]
    for value in tick_values:
        x = bar_left + (value - min_value) / (max_value - min_value) * (bar_right - bar_left)
        header_draw.line((x, bar_bottom, x, bar_bottom + 3), fill=(255, 255, 255, 230))
    tick_font = _font(10, True)
    for value in tick_values[::2] + ([max_value] if max_value not in tick_values[::2] else []):
        x = bar_left + (value - min_value) / (max_value - min_value) * (bar_right - bar_left)
        label = f"{value:g}"
        anchor = "mm"
        header_draw.text((x, 28), label, font=tick_font, fill=(255, 255, 255, 245),
                         anchor=anchor, stroke_width=1, stroke_fill=(0, 0, 0, 220))
    title_font = _font(12, True)
    subtitle_font = _font(10, False)
    header_draw.text((14, 38), "SIDERAL RADAR  |  PICO DO COUTO  |  PPI-V", font=title_font,
                     fill=(255, 255, 255, 255), anchor="ls")
    utc = datetime.strptime(timestamp, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    br = utc - timedelta(hours=3)
    time_text = f"{br:%d/%m/%Y %H:%M} BR  ·  {utc:%H:%M} UTC"
    header_draw.text((WIDTH - 14, 38), time_text, font=subtitle_font,
                     fill=(255, 255, 255, 245), anchor="rs")
    base_rgba.alpha_composite(header, (0, 0))

    draw = ImageDraw.Draw(base_rgba, "RGBA")
    if tiles and reference_tiles:
        footer = (
            "Imagem: Esri World Imagery  ·  Fronteiras/nomes: Esri, HERE, Garmin, "
            "OpenStreetMap contributors"
        )
    elif tiles:
        footer = "Imagem: Esri World Imagery  ·  Camada de fronteiras indisponível"
    else:
        footer = "Mapa-base indisponível nesta execução · alinhamento cartográfico provisório"
    draw.rounded_rectangle((12, HEIGHT - 25, WIDTH - 12, HEIGHT - 7), radius=5,
                           fill=(3, 9, 16, 178))
    draw.text((20, HEIGHT - 16), footer, font=_font(9), fill=(255, 255, 255, 230), anchor="lm")
    unit_note = str(legend_payload.get("unit") or "unidade não informada")
    draw.text((WIDTH - 20, HEIGHT - 16), f"CPTEC/INPE · {unit_note}",
              font=_font(9), fill=(255, 255, 255, 230), anchor="rm")

    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Title", "SIDERAL RADAR - Pico do Couto PPI-V")
    metadata.add_text("TimestampUTC", timestamp)
    metadata.add_text("Source", "CPTEC/INPE rendered PPI-V frame")
    metadata.add_text("Georeferencing", "PROVISIONAL - centered at published radar coordinates and 250 km quantitative range")
    metadata.add_text("RadarLatitude", str(RADAR_LAT))
    metadata.add_text("RadarLongitude", str(RADAR_LON))
    metadata.add_text("LegendUnit", unit_note)
    metadata.add_text("Basemap", "Esri World Imagery" if tiles else "offline fallback")
    metadata.add_text("ReferenceOverlay", "Esri World Boundaries and Places" if reference_tiles else "unavailable")
    metadata.add_text("ReferenceOverlayTiles", str(reference_tiles))
    metadata.add_text("Boundaries", f"OpenStreetMap relations: {boundaries}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    base_rgba.convert("RGB").save(output_path, format="PNG", optimize=True, pnginfo=metadata)

    return {
        "output": str(output_path),
        "width": WIDTH,
        "height": HEIGHT,
        "basemapTiles": tiles,
        "referenceOverlayTiles": reference_tiles,
        "boundaryRelations": boundaries,
        "municipalityLabels": labels,
        "radarCenter": {"latitude": RADAR_LAT, "longitude": RADAR_LON},
        "assumedQuantitativeRangeKm": QUANTITATIVE_RANGE_KM,
        "georeferencing": "provisional_not_validated",
        "legendUnit": unit_note,
    }
