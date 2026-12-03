"""Concurrent status checks for the public Sideral service catalogue."""
from __future__ import annotations

import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urljoin

import requests

STATUS_INTERVAL_MS = 60_000
_SNAPSHOT_TTL_SECONDS = 25
_snapshot_lock = threading.RLock()
_snapshot_cached_at = 0.0
_snapshot_cached: dict | None = None

# Relative URLs are resolved against this backend process, never in the browser.
SERVICES = [
    ("redemet", "REDEMET / DECEA", "Radar e tempo", "/api/redemet/radar?product=03km&anima=1", "json", "GET", None),
    ("cemaden", "CEMADEN", "Radar e tempo", "/api/cemaden/radar?product=reflectivity", "json", "GET", None),
    ("regional", "Radares regionais", "Radar e tempo", "/api/regional/radar?product=reflectivity", "json", "GET", None),
    ("inea", "INEA", "Radar e tempo", "/api/inea/frames?radar=mendanha&product=reflectivity", "json", "GET", None),
    ("simepar", "SIMEPAR", "Radar e tempo", "/api/simepar/meta", "json", "GET", None),
    ("ipmet", "IPMet / UNESP", "Radar e tempo", "/api/ipmet/meta", "json", "GET", None),
    ("glm", "Raios GLM", "Radar e tempo", "/api/glm/lightning", "json", "GET", None),
    ("rainviewer", "RainViewer", "Radar e tempo", "https://api.rainviewer.com/public/weather-maps.json", "json", "GET", None),
    ("cloudultra", "CloudUltra Res", "Radar e tempo", "/api/cloudultra/catalog", "json", "GET", None),
    ("satellite", "Satélite GOES-19", "Satélite", "/api/cptec/products/times", "json", "POST", {"items": [{"type": "layer", "workspace": "path-satelite", "layer": "path-satelite:goes19_web~ams_rgb_natcolor"}]}),
    ("lightningcast", "LightningCast", "Satélite", "https://nowcasting.cptec.inpe.br/api/v1/geojson-products/static/path--satelite-2--last_forecast/latest", "json", "GET", None),
    ("tathu", "TATHU", "Satélite", "https://nowcasting.cptec.inpe.br/api/v1/geojson-products/catalog?include_times=true", "json", "GET", None),
    ("inmet", "Avisos INMET", "Observações", "/api/inmet/avisos", "json", "GET", None),
    ("gibs", "NASA GIBS", "Sensoriamento remoto", "https://gibs-a.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?SERVICE=WMS&REQUEST=GetCapabilities", "xml", "GET", None),
    ("noaa", "Análise sinótica NOAA / WPC", "Análise e oscilações", "https://www.wpc.ncep.noaa.gov/international/sampssfc00.gif", "image", "GET", None),
    ("aao", "Oscilação Antártica NOAA / CPC", "Análise e oscilações", "https://www.cpc.ncep.noaa.gov/products/precip/CWlink/daily_ao_index/aao/aao.gefs.fcst.png", "image", "GET", None),
    ("smn", "Análise sinótica SMN Argentina", "Análise e oscilações", "https://ssl.smn.gob.ar/dpd/tiepre/cpi/v1_anasup00.gif", "image", "GET", None),
    ("nefo", "Nefoanálise Argentina", "Análise e oscilações", "https://estaticos.smn.gob.ar/vmsr/satelite/nefo_00_24.jpg", "image", "GET", None),
    ("astorp", "ASTORP", "Previsões", "https://rawinsonde.com/ASTORP_SAM/Results/SPC_hour_F000.jpg", "image", "GET", None),
    ("wrf-brasil", "SIDERAL WRF Brasil 21 km", "Modelos regionais", "/api/data/sideral/wrf-brasil-12km-data/metadata.json", "json", "GET", None),
    ("cim-wrf-4km", "CIM WRF 4 km", "Modelos regionais", "/api/data/sideral/cim-wrf-4km-data/metadata.json", "json", "GET", None),
    ("cim-wrf2-4km", "CIM WRF2 4 km", "Modelos regionais", "/api/data/sideral/cim-wrf2-4km-data/metadata.json", "json", "GET", None),
    ("cbr-json-data", "WRF CBR 4 km", "Modelos regionais", "/api/data/sideral/cbr-json-data/metadata.json", "json", "GET", None),
    ("metbr-json-data", "METBR WRF 4 km", "Modelos regionais", "/api/data/sideral/metbr-json-data/metadata.json", "json", "GET", None),
    ("sideral-wrf-4km", "WRF Sudeste 4 km", "Modelos regionais", "/api/data/sideral/sideral-wrf-4km-sudeste-data/metadata.json", "json", "GET", None),
    ("sideral-wrf-5km", "WRF Sudeste 5 km", "Modelos regionais", "/api/data/sideral/sideral-wrf-5km-sudeste-data/metadata.json", "json", "GET", None),
    ("tarc-json-data", "WRF TARC 3 km", "Modelos regionais", "/api/data/sideral/tarc-json-data/metadata.json", "json", "GET", None),
]


def _base_url() -> str:
    import os
    port = str(os.environ.get("PORT") or "8766").strip()
    return f"http://127.0.0.1:{port}/"


def _check(service):
    service_id, name, group, url, kind, method, body = service
    started = time.monotonic()
    checked_at = datetime.now(timezone.utc).isoformat()
    target = urljoin(_base_url(), url) if url.startswith("/") else url
    try:
        response = requests.request(
            method,
            target,
            json=body if body is not None else None,
            headers={"Accept": "image/avif,image/webp,image/png,image/gif,application/json,*/*"},
            timeout=(4, 9),
            stream=True,
        )
        latency = round((time.monotonic() - started) * 1000)
        status = "unavailable" if not response.ok else ("degraded" if latency >= 5000 else "operational")
        http_status = response.status_code
        status_text = response.reason or "resposta inválida"
        response.close()
        detail = ("Resposta lenta" if status == "degraded" else "Resposta HTTP válida") if response.ok else f"HTTP {http_status} · {status_text}"
    except requests.RequestException as exc:
        latency = round((time.monotonic() - started) * 1000)
        status = "unavailable"
        http_status = None
        detail = "Tempo limite excedido" if isinstance(exc, requests.Timeout) else "Falha de conexão"
    return {
        "id": service_id, "name": name, "group": group, "status": status,
        "httpStatus": http_status, "latencyMs": latency, "checkedAt": checked_at,
        "detail": detail,
    }


def snapshot() -> dict:
    global _snapshot_cached_at, _snapshot_cached
    now = time.monotonic()
    with _snapshot_lock:
        if _snapshot_cached is not None and now - _snapshot_cached_at < _SNAPSHOT_TTL_SECONDS:
            return dict(_snapshot_cached)
        started_at = datetime.now(timezone.utc).isoformat()
        rows = [None] * len(SERVICES)
        with ThreadPoolExecutor(max_workers=12, thread_name_prefix="sideral-status") as pool:
            futures = {pool.submit(_check, service): index for index, service in enumerate(SERVICES)}
            for future in as_completed(futures):
                index = futures[future]
                try:
                    rows[index] = future.result()
                except Exception:
                    service = SERVICES[index]
                    rows[index] = {
                        "id": service[0], "name": service[1], "group": service[2],
                        "status": "unavailable", "httpStatus": None, "latencyMs": 0,
                        "checkedAt": started_at, "detail": "Falha de conexão",
                    }
        _snapshot_cached = {"checkedAt": started_at, "intervalMs": STATUS_INTERVAL_MS, "services": rows}
        _snapshot_cached_at = time.monotonic()
        return dict(_snapshot_cached)
