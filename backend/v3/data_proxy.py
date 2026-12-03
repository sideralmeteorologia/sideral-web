"""Server-side public model-data proxy with path allowlists and bounded caching.

Browser clients only request /api/data/<source>/<branch>/<path>. Repository
identifiers and upstream locations remain server-side.
"""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlparse

import requests

from backend.v3 import release_adapter

RAW_ROOT = "https://raw.githubusercontent.com"
USER_AGENT = "SideralMeteorologia-DataGateway/3.0"
_ALLOWED_SOURCE_HOSTS = {"raw.githubusercontent.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
MAX_PATH_LENGTH = 1200
MAX_RESPONSE_BYTES = 120 * 1024 * 1024
MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_CACHE_ITEMS = 160

SOURCES = {
    # Publicações atuais. Branches "sideral-data-*-latest" (e os nomes antigos
    # mapeados em release_adapter.LEGACY_ALIASES) são atendidas pelo adaptador.
    "sideral": ("sideralmeteorologia", "sideral-web"),
    "global": ("sideralmeteorologia", "sideral-web"),
    "geo": ("codeforamerica", "click_that_hood"),
    "natural": ("nvkelso", "natural-earth-vector"),
    "municipios": ("henriquemalvar", "br-geojson"),
}

SIDERAL_BRANCHES = {
    "main", "radar-pixels", "metbr-json-data", "metbr-wrf2-json-data",
    "metbr-gfs-json-data", "metbr-wrf2-gfs-json-data", "metbr-ecmwf-json-data",
    "metbr-wrf2-ecmwf-json-data", "wrf-data", "wrf-icon-data", "wrf-ecmwf-data",
    "cim-wrf-3km-gfs-data", "cim-wrf-3km-icon-data", "cim-wrf-3km-ecmwf-data",
    "wrf-sudeste-gfs-data", "wrf-sudeste-icon-data", "wrf-sudeste-ecmwf-data",
    "wrf-brasil-12km-data", "wrf-brasil-21km-ecmwf-data", "wrf-brasil-21km-icon-data",
    "sideral-wrf-4km-sudeste-data", "sideral-wrf-4km-2-sudeste-data",
    "sideral-wrf-4km-sudeste-gfs-data", "sideral-wrf-4km-2-sudeste-gfs-data",
    "sideral-wrf-4km-sudeste-ecmwf-data", "sideral-wrf-4km-2-sudeste-ecmwf-data",
    "sideral-wrf-5km-sudeste-data", "sideral-wrf-5km-2-sudeste-data",
    "sideral-wrf-5km-sudeste-gfs-data", "sideral-wrf-5km-2-sudeste-gfs-data",
    "sideral-wrf-5km-sudeste-ecmwf-data", "sideral-wrf-5km-2-sudeste-ecmwf-data",
    "tarc-wrf-3km-data", "tarc-wrf-3km-2-data", "cbr-wrf-4km-data",
    "cbr-wrf-4km-2-data", "cbr-json-data", "cbr-wrf-json-data",
    "cbr-wrf-gfs-json-data", "cbr-wrf-ecmwf-json-data",
    "cbr-wrf2-json-data", "cbr-wrf2-gfs-json-data", "cbr-wrf2-ecmwf-json-data",
    "cim-wrf-4km-data", "cim-wrf-4km-gfs-data", "cim-wrf-4km-ecmwf-data",
    "cim-wrf2-4km-data", "cim-wrf2-4km-gfs-data", "cim-wrf2-4km-ecmwf-data",
    "tarc-wrf-json-data", "tarc-wrf-gfs-json-data", "tarc-wrf-ecmwf-json-data",
    "tarc-wrf2-json-data", "tarc-wrf2-gfs-json-data", "tarc-wrf2-ecmwf-json-data",
    "lightningcast-data", "tathu-data", "timestamp-data",
}
GLOBAL_BRANCHES = {"nwp-data", "multimodels-data"}
GEO_BRANCHES = {"master"}

_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._+@=-]{1,180}$")
_BRANCH = re.compile(r"^[a-z0-9][a-z0-9._-]{0,100}$")


@dataclass(frozen=True)
class DataResult:
    status: int
    body: bytes
    content_type: str
    cache_control: str
    etag: str | None = None
    last_modified: str | None = None


_cache_lock = threading.RLock()
_cache: OrderedDict[str, tuple[float, DataResult]] = OrderedDict()
_cache_bytes = 0
_inflight: dict[str, threading.Event] = {}
_upstream_slots = threading.BoundedSemaphore(8)


def _safe_parts(raw_path: str) -> list[str]:
    decoded = unquote(raw_path or "")
    if len(decoded) > MAX_PATH_LENGTH or "\\" in decoded or "\x00" in decoded:
        raise ValueError("Caminho de arquivo inválido.")
    parts = decoded.split("/")
    if not parts or any(not part or part in {".", ".."} or not _PATH_SEGMENT.fullmatch(part) for part in parts):
        raise ValueError("Caminho de arquivo inválido.")
    return parts


def _resolve(source: str, rest: str) -> tuple[str, str]:
    source = str(source or "").strip().lower()
    owner_repo = SOURCES.get(source)
    if not owner_repo:
        raise ValueError("Fonte de dados inválida.")
    parts = _safe_parts(rest)
    branch = parts[0]
    if not _BRANCH.fullmatch(branch):
        raise ValueError("Branch inválida.")

    if source == "sideral":
        allowed = branch in SIDERAL_BRANCHES or bool(re.fullmatch(r"wrf2-(?:gfs|icon|ecmwf)-data", branch))
    elif source == "global":
        allowed = branch in GLOBAL_BRANCHES
    elif source == "geo":
        allowed = branch in GEO_BRANCHES and parts[1:] == ["public", "data", "brazil-states.geojson"]
    elif source == "natural":
        allowed_files = {
            ("geojson", "ne_10m_admin_0_countries.geojson"),
            ("geojson", "ne_50m_admin_0_boundary_lines_land.geojson"),
            ("geojson", "ne_50m_admin_1_states_provinces_lines.geojson"),
            ("geojson", "ne_50m_coastline.geojson"),
        }
        allowed = branch in {"master", "v5.1.2"} and tuple(parts[1:]) in allowed_files
    else:  # municipios
        allowed = (
            branch == "main" and len(parts) == 4 and parts[1:3] == ["dist", "municipios"]
            and re.fullmatch(r"(?:AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)\.geojson", parts[3]) is not None
        )
    if not allowed:
        raise ValueError("Publicação solicitada não está autorizada.")

    owner, repo = owner_repo
    file_path = "/".join(parts[1:])
    if not file_path:
        raise ValueError("Arquivo não informado.")
    encoded_path = "/".join(quote(part, safe="@+._=-") for part in parts)
    return f"{RAW_ROOT}/{owner}/{repo}/{encoded_path}", f"{source}:{'/'.join(parts)}"


def _ttl(path_key: str) -> int:
    lower = path_key.lower()
    if lower.startswith("geo:"):
        return 86400
    if any(name in lower for name in ("manifest.json", "metadata.json", "catalog.json", "runs.json")):
        return 20
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return 900
    return 120


def _cache_get(key: str) -> DataResult | None:
    global _cache_bytes
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if not entry:
            return None
        expires, result = entry
        if expires <= now:
            _cache.pop(key, None)
            _cache_bytes -= len(result.body)
            return None
        _cache.move_to_end(key)
        return result


def _cache_put(key: str, result: DataResult, ttl: int) -> None:
    global _cache_bytes
    if len(result.body) > MAX_CACHE_BYTES:
        return
    with _cache_lock:
        previous = _cache.pop(key, None)
        if previous:
            _cache_bytes -= len(previous[1].body)
        _cache[key] = (time.monotonic() + ttl, result)
        _cache_bytes += len(result.body)
        while _cache and (_cache_bytes > MAX_CACHE_BYTES or len(_cache) > MAX_CACHE_ITEMS):
            _, (_, removed) = _cache.popitem(last=False)
            _cache_bytes -= len(removed.body)


def _adapted(source: str, rest: str, fields=None, sel=None) -> DataResult | None:
    """Publicações atuais (sideral-web) atendidas pelo adaptador."""
    parts = _safe_parts(rest)
    if len(parts) < 2 or not _BRANCH.fullmatch(parts[0]):
        return None
    result = release_adapter.fetch(str(source or "").strip().lower(), parts[0], "/".join(parts[1:]), fields=fields, sel=sel)
    if result is None:
        return None
    cache = f"public, max-age={result.ttl}" if result.status == 200 and result.ttl else "no-store"
    return DataResult(result.status, result.body, result.content_type, cache)


def fetch(source: str, rest: str, fields=None, sel=None) -> DataResult:
    adapted = _adapted(source, rest, fields, sel)
    if adapted is not None:
        return adapted
    url, key = _resolve(source, rest)
    cached = _cache_get(key)
    if cached:
        return cached

    # Coalesce concurrent requests for the same file.
    owner = False
    with _cache_lock:
        event = _inflight.get(key)
        if event is None:
            event = threading.Event()
            _inflight[key] = event
            owner = True
    if not owner:
        event.wait(timeout=100)
        cached = _cache_get(key)
        if cached:
            return cached
        # A failed owner released the key; let one waiter become the new owner.
        with _cache_lock:
            event = _inflight.get(key)
            if event is None:
                event = threading.Event()
                _inflight[key] = event
                owner = True
            else:
                owner = False
        if not owner:
            return DataResult(503, '{"error":"Fonte de dados temporariamente ocupada. Tente novamente."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")

    acquired = False
    try:
        acquired = _upstream_slots.acquire(timeout=20)
        if not acquired:
            return DataResult(503, '{"error":"Fila de dados temporariamente ocupada. Tente novamente."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")

        response = None
        for attempt in range(3):
            try:
                response = requests.get(
                    url,
                    headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                    timeout=(8, 35),
                    stream=True,
                    allow_redirects=True,
                )
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)
                continue
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = max(1, min(8, int(retry_after)))
            except (TypeError, ValueError):
                delay = min(2 ** attempt, 4)
            response.close()
            time.sleep(delay)

        if response is None:
            raise requests.RequestException("Nenhuma resposta da fonte de dados.")
        if response.status_code == 404:
            response.close()
            missing = DataResult(404, '{"error":"Arquivo meteorológico não publicado."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")
            _cache_put(key, missing, 15)
            return missing
        if response.status_code == 429:
            response.close()
            return DataResult(503, '{"error":"Fonte de dados temporariamente ocupada. Tente novamente."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")
        if response.status_code != 200:
            response.close()
            return DataResult(502, '{"error":"Não foi possível consultar a publicação meteorológica."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")

        parsed_final = urlparse(response.url)
        if parsed_final.scheme != "https" or (parsed_final.hostname or "").lower() not in _ALLOWED_SOURCE_HOSTS:
            response.close()
            return DataResult(502, '{"error":"A origem do arquivo não foi validada."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")

        declared = response.headers.get("Content-Length")
        if declared:
            try:
                if int(declared) > MAX_RESPONSE_BYTES:
                    response.close()
                    return DataResult(413, '{"error":"Arquivo excede o limite de transferência."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")
            except ValueError:
                pass
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_content(1024 * 1024):
            if not chunk:
                continue
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                response.close()
                return DataResult(413, '{"error":"Arquivo excede o limite de transferência."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")
            chunks.append(chunk)
        body = b"".join(chunks)
        content_type = response.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0].strip()
        etag = response.headers.get("ETag")
        last_modified = response.headers.get("Last-Modified")
        response.close()
        if content_type.lower() in {"text/html", "application/xhtml+xml"}:
            return DataResult(502, '{"error":"A fonte retornou uma resposta inválida."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")
        result = DataResult(
            200,
            body,
            content_type or "application/octet-stream",
            f"public, max-age={_ttl(key)}",
            etag,
            last_modified,
        )
        _cache_put(key, result, _ttl(key))
        return result
    except requests.RequestException:
        return DataResult(502, '{"error":"Fonte de dados meteorológicos indisponível."}'.encode('utf-8'), "application/json; charset=utf-8", "no-store")
    finally:
        if acquired:
            _upstream_slots.release()
        if owner:
            with _cache_lock:
                waiter = _inflight.pop(key, None)
                if waiter:
                    waiter.set()
