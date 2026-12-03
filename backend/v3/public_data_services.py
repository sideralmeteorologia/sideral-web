"""Server-side gateways for approved satellite, radar and observation APIs.

The browser uses only same-origin Sideral paths. Provider hosts, request headers,
retry behavior and response caching remain private to the backend.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import quote

import requests

CPTEC_ROOT = "https://nowcasting.cptec.inpe.br/api/v1"
INMET_ALERTS_URL = "https://apiprevmet3.inmet.gov.br/avisos/ativos"
USER_AGENT = "SideralMeteorologia-DataGateway/3.0"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 30 * 1024 * 1024
_CACHE_MAX_ITEMS = 64
_CACHE_MAX_BYTES = 32 * 1024 * 1024
_cache_bytes = 0
_cache_lock = threading.RLock()
_cache: OrderedDict[str, tuple[float, int, bytes, str, str]] = OrderedDict()
_inflight: dict[str, threading.Event] = {}

_SATELLITE_FIXED_PATHS = {
    "paths/catalog": 60,
    "geojson-products/catalog": 30,
    "geojson-products/payloads": 30,
    "geojson-products/static/path--satelite-2--last_forecast/latest": 30,
    "paths/satelite/layers/goes19_web~tathu_web~diag/legend": 3600,
    "paths/satelite-2/layers/last_forecast/legend": 3600,
}
_SATELLITE_FRAME = re.compile(
    r"^paths/frames/satelite/(?:goes19_web|rgb|vento)~[a-z0-9_]+/\d{12}/full$"
)
_PRODUCT_LAYER = re.compile(r"^path-satelite:(?:goes19_web|rgb|vento)~[a-z0-9_]+$")
_SAFE_CLOUD_PATH = re.compile(r"^[a-z0-9_~.-]{4,180}$", re.IGNORECASE)
_SAFE_NOWCAST_PATH = re.compile(r"^[a-z0-9_-]{1,80}$", re.IGNORECASE)
_SAFE_TIME = re.compile(r"^\d{12}$")
_SAFE_VERSION = re.compile(r"^\d{6,16}$")


def _cached(key: str):
    global _cache_bytes
    now = time.monotonic()
    with _cache_lock:
        item = _cache.get(key)
        if not item:
            return None
        expires, status, body, content_type, cache_control = item
        if expires <= now:
            _cache.pop(key, None)
            _cache_bytes -= len(body)
            return None
        _cache.move_to_end(key)
        return status, body, content_type, cache_control


def _put(key: str, status: int, body: bytes, content_type: str, ttl: int) -> None:
    global _cache_bytes
    if len(body) > _CACHE_MAX_BYTES:
        return
    with _cache_lock:
        previous = _cache.pop(key, None)
        if previous:
            _cache_bytes -= len(previous[2])
        _cache[key] = (time.monotonic() + ttl, status, body, content_type, f"public, max-age={ttl}")
        _cache_bytes += len(body)
        _cache.move_to_end(key)
        while _cache and (len(_cache) > _CACHE_MAX_ITEMS or _cache_bytes > _CACHE_MAX_BYTES):
            _, (_, _, removed_body, _, _) = _cache.popitem(last=False)
            _cache_bytes -= len(removed_body)


def _fetch(handler, url: str, *, method: str = "GET", body: bytes | None = None,
           cache_key: str | None = None, ttl: int = 0, accept: str = "application/json,*/*",
           max_bytes: int = MAX_JSON_BYTES, cptec_headers: bool = False) -> None:
    if cache_key and ttl:
        cached = _cached(cache_key)
        if cached:
            status, payload, content_type, cache_control = cached
            return handler.send_binary(status, payload, content_type, cache_control)

    # Coalesce repeated GETs for catalog/times and identical satellite frames.
    owner = True
    event = None
    if cache_key and ttl:
        with _cache_lock:
            event = _inflight.get(cache_key)
            if event is None:
                event = threading.Event()
                _inflight[cache_key] = event
            else:
                owner = False
        if not owner:
            event.wait(timeout=75)
            cached = _cached(cache_key)
            if cached:
                status, payload, content_type, cache_control = cached
                return handler.send_binary(status, payload, content_type, cache_control)

    try:
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if cptec_headers:
            headers.update({"Origin": "https://nowcasting.cptec.inpe.br", "Referer": "https://nowcasting.cptec.inpe.br/"})
        if body is not None:
            headers["Content-Type"] = "application/json"
        response = None
        for attempt in range(3):
            try:
                response = requests.request(
                    method, url, headers=headers, data=body,
                    timeout=(8, 20), stream=True,
                )
            except requests.RequestException:
                # Transient connect/reset/read failures receive the same small,
                # bounded retry budget as retryable upstream HTTP statuses.
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)
                continue
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = max(1, min(5, int(retry_after)))
            except (TypeError, ValueError):
                delay = 2 ** attempt
            response.close()
            time.sleep(delay)
        if response is None:
            raise requests.RequestException("Nenhuma resposta do serviço de dados.")

        status = response.status_code
        content_type = (response.headers.get("Content-Type") or "application/octet-stream").split(";", 1)[0].strip()
        if status != 200:
            response.close()
            if status == 404:
                return handler.send_json(404, {"error": "Produto ainda não publicado."})
            if status == 429:
                return handler.send_json(503, {"error": "Serviço de dados temporariamente ocupado. Tente novamente."})
            return handler.send_json(502, {"error": "Não foi possível consultar o serviço de dados."})

        chunks = []
        total = 0
        for chunk in response.iter_content(1024 * 512):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                response.close()
                return handler.send_json(413, {"error": "Resposta excede o limite permitido."})
            chunks.append(chunk)
        payload = b"".join(chunks)
        if content_type in {"text/html", "application/xhtml+xml"}:
            return handler.send_json(502, {"error": "O serviço retornou uma resposta inválida."})
        if cache_key and ttl:
            _put(cache_key, status, payload, content_type, ttl)
        cache_control = f"public, max-age={ttl}" if ttl else "no-store"
        return handler.send_binary(status, payload, content_type, cache_control)
    except requests.RequestException:
        return handler.send_json(502, {"error": "Serviço de dados temporariamente indisponível."})
    finally:
        if cache_key and ttl and owner:
            with _cache_lock:
                waiter = _inflight.pop(cache_key, None)
                if waiter:
                    waiter.set()


def _satellite_target(path: str, query: dict[str, list[str]]) -> tuple[str, int]:
    path = str(path or "").strip().strip("/")
    if path in _SATELLITE_FIXED_PATHS:
        return f"{CPTEC_ROOT}/{path}", _SATELLITE_FIXED_PATHS[path]
    if _SATELLITE_FRAME.fullmatch(path):
        return f"{CPTEC_ROOT}/{path}", 60
    raise ValueError("Produto de satélite não autorizado.")


def dispatch_cptec(handler, full_path: str, query: dict[str, list[str]]) -> None:
    path = full_path[len("/api/cptec/"):].strip("/")
    try:
        url, ttl = _satellite_target(path, query)
    except ValueError:
        return handler.send_json(404, {"error": "Produto de satélite não encontrado."})
    query_string = handler.path.partition("?")[2]
    if query_string:
        # Preserve only bounded query strings; no user-provided host is accepted.
        if len(query_string) > 1200 or any(ch in query_string for ch in "\r\n"):
            return handler.send_json(400, {"error": "Parâmetros de consulta inválidos."})
        url = f"{url}?{query_string}"
    return _fetch(
        handler, url, cache_key=f"cptec:{path}?{query_string}", ttl=ttl,
        accept=handler.headers.get("Accept", "application/json,*/*"), cptec_headers=True,
        max_bytes=MAX_IMAGE_BYTES if "/frames/" in path else MAX_JSON_BYTES,
    )


def dispatch_cptec_post(handler, payload: dict) -> None:
    if not isinstance(payload, dict) or set(payload) != {"items"}:
        return handler.send_json(400, {"error": "Produto de satélite inválido."})
    items = payload.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        return handler.send_json(400, {"error": "Produto de satélite inválido."})
    clean_items = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"type", "workspace", "layer"}:
            return handler.send_json(400, {"error": "Produto de satélite inválido."})
        layer = str(item.get("layer") or "")
        if item.get("type") != "layer" or item.get("workspace") != "path-satelite" or not _PRODUCT_LAYER.fullmatch(layer):
            return handler.send_json(400, {"error": "Produto de satélite inválido."})
        clean_items.append({"type": "layer", "workspace": "path-satelite", "layer": layer})
    body = json.dumps({"items": clean_items}, separators=(",", ":")).encode("utf-8")
    return _fetch(
        handler, f"{CPTEC_ROOT}/products/times", method="POST", body=body,
        accept="application/json,*/*", cptec_headers=True, max_bytes=MAX_JSON_BYTES,
    )


def dispatch_nowcast(handler, query: dict[str, list[str]]) -> None:
    path = (query.get("path") or [""])[0].strip()
    stamp = (query.get("time") or [""])[0].strip()
    if not _SAFE_NOWCAST_PATH.fullmatch(path) or not _SAFE_TIME.fullmatch(stamp):
        return handler.send_json(400, {"error": "Parâmetros do quadro inválidos."})
    url = f"{CPTEC_ROOT}/paths/frames/radar/{quote(path, safe='')}/{stamp}/full"
    return _fetch(handler, url, cache_key=f"cptec-nowcast:{path}:{stamp}", ttl=120,
                  accept="image/png,*/*", max_bytes=MAX_IMAGE_BYTES, cptec_headers=True)


def dispatch_cloudultra(handler, path: str, query: dict[str, list[str]]) -> None:
    if path == "/api/cloudultra/catalog":
        url, ttl, accept, max_bytes = f"{CPTEC_ROOT}/paths/catalog", 60, "application/json", MAX_JSON_BYTES
        key = "cloudultra:catalog"
    elif path == "/api/cloudultra/times":
        layer = (query.get("path") or [""])[0].strip()
        if not _SAFE_CLOUD_PATH.fullmatch(layer):
            return handler.send_json(400, {"error": "Caminho de produto inválido."})
        url, ttl, accept, max_bytes = f"{CPTEC_ROOT}/paths/radar/layers/{quote(layer, safe='')}/times", 45, "application/json", MAX_JSON_BYTES
        key = f"cloudultra:times:{layer}"
    elif path == "/api/cloudultra/frame":
        layer = (query.get("path") or [""])[0].strip()
        stamp = (query.get("time") or [""])[0].strip()
        version = (query.get("version") or [""])[0].strip()
        if not _SAFE_CLOUD_PATH.fullmatch(layer) or not _SAFE_TIME.fullmatch(stamp) or not _SAFE_VERSION.fullmatch(version):
            return handler.send_json(400, {"error": "Parâmetros do quadro inválidos."})
        url = f"{CPTEC_ROOT}/paths/frames/radar/{quote(layer, safe='')}/{stamp}/full?v={quote(version, safe='')}"
        ttl, accept, max_bytes, key = 600, "image/png,*/*", MAX_IMAGE_BYTES, f"cloudultra:frame:{layer}:{stamp}:{version}"
    else:
        return handler.send_json(404, {"error": "Produto de radar não encontrado."})
    return _fetch(handler, url, cache_key=key, ttl=ttl, accept=accept, max_bytes=max_bytes, cptec_headers=True)


def dispatch_inmet_alerts(handler) -> None:
    return _fetch(handler, INMET_ALERTS_URL, cache_key="inmet:active-warnings", ttl=60,
                  accept="application/json,*/*", max_bytes=MAX_JSON_BYTES)
