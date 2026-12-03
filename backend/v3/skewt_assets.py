"""Private cached gateway for pre-generated capital Skew-T PNG assets."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import quote

import os

import requests

# Releases de Skew-T pré-gerados. O repositório antigo (progames12301-hash/sideral-backend)
# não existe mais; defina SIDERAL_SKEWT_RELEASE_REPOSITORY quando houver publicação nova.
_RELEASE_BASE = "https://github.com/{}/releases/download".format(
    os.environ.get("SIDERAL_SKEWT_RELEASE_REPOSITORY", "sideralmeteorologia/sideral-web").strip()
)
_USER_AGENT = "SideralMeteorologia-SkewT-Gateway/3.0"
_TIMEOUT = (8, 35)
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_PNG_BYTES = 15 * 1024 * 1024
_MAX_CACHE_BYTES = 128 * 1024 * 1024
_MAX_CACHE_ITEMS = 256
_CACHE_TTL = 900

_NATIVE_MODELS = {
    "wrf-brasil-21km": "SIDERAL WRF Brasil 21 km",
    "wrf-sul-gfs-7km": "WRF Sul 7 km GFS",
    "wrf-sul-icon-7km": "WRF Sul 7 km ICON",
    "wrf-sul-ecmwf-7km": "WRF Sul 7 km ECMWF",
    "wrf-sul-gfs-4km-legacy": "WRF Sul 4 km legado GFS",
    "wrf-cim-icon-8km": "CIM WRF 8 km ICON",
    "wrf-cim-ecmwf-8km": "CIM WRF 8 km ECMWF",
    "wrf-cim-4km": "CIM WRF 4 km",
    "wrf-cim2-4km": "CIM WRF2 4 km",
    "wrf-cbr-4km": "WRF CBR 4 km",
    "wrf-cbr2-4km": "WRF2 CBR 4 km",
    "wrf-tarc-3km": "WRF TARC 3 km",
    "wrf-tarc2-3km": "WRF2 TARC 3 km",
    "wrf-sideral-4km-sudeste": "WRF SIDERAL 4 km Sudeste",
    "wrf-sideral-4km-2-sudeste": "WRF SIDERAL 4 km 2 Sudeste",
    "wrf-sideral-5km-sudeste": "WRF SIDERAL 5 km Sudeste",
    "wrf-sideral-5km-2-sudeste": "WRF SIDERAL 5 km 2 Sudeste",
    "wrf-metbr-4km": "METBR WRF 4 km",
    "wrf-metbr2-4km": "METBR WRF2 4 km",
}
_CITIES = {
    "rio-branco", "maceio", "macapa", "manaus", "salvador", "fortaleza",
    "brasilia", "vitoria", "goiania", "sao-luis", "cuiaba", "campo-grande",
    "belo-horizonte", "belem", "joao-pessoa", "curitiba", "recife", "teresina",
    "rio-de-janeiro", "natal", "porto-alegre", "porto-velho", "boa-vista",
    "florianopolis", "sao-paulo", "aracaju", "palmas",
}
_GLOBAL_MODELS = {
    "ecmwf": ("ECMWF IFS 0.25°", "skewt-live", {"06", "12", "18"}),
    "icon": ("DWD ICON Global ~11 km", "skewt-icon-global", {"06", "12", "18"}),
    "ecmwf-hybrid": ("ECMWF HRES ~9 km híbrido + IFS 0.25°", "skewt-ecmwf-hres9km-hybrid", {"06", "12", "18"}),
    "ukmo10km": ("UK Met Office Global 10 km", "skewt-ukmo-global10km", {"06", "12", "18"}),
    "nems10": ("meteoblue NEMS10 NEMSSA 10 km", "skewt-nems10-nemssa-live", {"latest"}),
}
_METBR_CITIES = {"curitiba", "florianopolis", "porto-alegre"}
_VALID_CYCLES = {"00", "06", "12", "18", "21"}
_MODEL_RE = re.compile(r"^[a-z0-9-]{3,64}$")
_FH_RE = re.compile(r"^f(\d{3})\.png$")

_lock = threading.RLock()
_cache: OrderedDict[tuple[str, str], tuple[float, bytes, str]] = OrderedDict()
_cache_bytes = 0
_inflight: dict[tuple[str, str], threading.Event] = {}
_upstream_slots = threading.BoundedSemaphore(6)
_manifest_cache: dict[str, tuple[float, dict]] = {}


class PublicationNotFound(FileNotFoundError):
    pass


class PublicationUnavailable(RuntimeError):
    pass


def _cache_get(key: tuple[str, str]):
    with _lock:
        entry = _cache.get(key)
        if not entry:
            return None
        expires, body, content_type = entry
        if expires <= time.monotonic():
            _cache.pop(key, None)
            global _cache_bytes
            _cache_bytes -= len(body)
            return None
        _cache.move_to_end(key)
        return body, content_type


def _cache_put(key: tuple[str, str], body: bytes, content_type: str, ttl: int = _CACHE_TTL) -> None:
    global _cache_bytes
    if len(body) > _MAX_CACHE_BYTES:
        return
    with _lock:
        old = _cache.pop(key, None)
        if old:
            _cache_bytes -= len(old[1])
        _cache[key] = (time.monotonic() + ttl, body, content_type)
        _cache_bytes += len(body)
        while _cache and (len(_cache) > _MAX_CACHE_ITEMS or _cache_bytes > _MAX_CACHE_BYTES):
            _, (_, removed, _) = _cache.popitem(last=False)
            _cache_bytes -= len(removed)


def _fetch_asset(tag: str, filename: str, expected: str, maximum: int) -> bytes:
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,120}", tag):
        raise ValueError("Publicação inválida.")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,120}", filename):
        raise ValueError("Arquivo publicado inválido.")
    key = (tag, filename)
    cached = _cache_get(key)
    if cached:
        return cached[0]

    owner = False
    with _lock:
        event = _inflight.get(key)
        if event is None:
            event = threading.Event()
            _inflight[key] = event
            owner = True
    if not owner:
        event.wait(timeout=75)
        cached = _cache_get(key)
        if cached:
            return cached[0]
        raise PublicationUnavailable("A publicação está sendo consultada. Tente novamente.")

    acquired = False
    try:
        acquired = _upstream_slots.acquire(timeout=15)
        if not acquired:
            raise PublicationUnavailable("Fila de publicações temporariamente ocupada.")
        url = f"{_RELEASE_BASE}/{quote(tag, safe='-._')}/{quote(filename, safe='-._')}"
        response = None
        for attempt in range(3):
            try:
                response = requests.get(
                    url,
                    headers={"User-Agent": _USER_AGENT, "Accept": expected},
                    timeout=_TIMEOUT,
                    allow_redirects=True,
                    stream=True,
                )
            except requests.RequestException as exc:
                if attempt == 2:
                    raise PublicationUnavailable("Publicação temporariamente indisponível.") from exc
                time.sleep(1 + attempt)
                continue
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            retry_after = response.headers.get("Retry-After", "")
            response.close()
            try:
                wait = max(1, min(6, int(retry_after)))
            except (TypeError, ValueError):
                wait = min(2 ** attempt, 4)
            time.sleep(wait)

        if response is None:
            raise PublicationUnavailable("Publicação temporariamente indisponível.")
        if response.status_code == 404:
            response.close()
            raise PublicationNotFound("Arquivo ainda não publicado.")
        if response.status_code == 429:
            response.close()
            raise PublicationUnavailable("Limite temporário da fonte de publicações atingido.")
        if response.status_code != 200:
            response.close()
            raise PublicationUnavailable("Não foi possível obter o arquivo publicado.")
        final = response.url
        from urllib.parse import urlparse
        parsed = urlparse(final)
        allowed_hosts = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in allowed_hosts:
            response.close()
            raise PublicationUnavailable("A origem do arquivo não foi validada.")
        declared = response.headers.get("Content-Length")
        if declared:
            try:
                if int(declared) > maximum:
                    response.close()
                    raise PublicationUnavailable("O arquivo excede o limite permitido.")
            except ValueError:
                pass
        chunks = []
        total = 0
        for chunk in response.iter_content(256 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > maximum:
                response.close()
                raise PublicationUnavailable("O arquivo excede o limite permitido.")
            chunks.append(chunk)
        response.close()
        body = b"".join(chunks)
        if expected == "image/png":
            if not body.startswith(b"\x89PNG\r\n\x1a\n"):
                raise PublicationUnavailable("O arquivo publicado não é um PNG válido.")
            content_type = "image/png"
        else:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise PublicationUnavailable("O manifesto publicado é inválido.") from exc
            if not isinstance(payload, dict):
                raise PublicationUnavailable("O manifesto publicado é inválido.")
            content_type = "application/json"
        _cache_put(key, body, content_type)
        return body
    finally:
        if acquired:
            _upstream_slots.release()
        with _lock:
            waiter = _inflight.pop(key, None)
            if waiter:
                waiter.set()


def native_manifest(model: str) -> dict:
    model = str(model or "").strip().lower()
    label = _NATIVE_MODELS.get(model)
    if not label or not _MODEL_RE.fullmatch(model):
        raise ValueError("Modelo WRF inválido.")
    cached = _manifest_cache.get(model)
    now = time.monotonic()
    if cached and cached[0] > now:
        return dict(cached[1])
    tag = f"skewt-{model}-live"
    body = _fetch_asset(tag, "manifest.json", "application/json", _MAX_MANIFEST_BYTES)
    manifest = json.loads(body.decode("utf-8"))
    if manifest.get("modelKey") != model:
        raise PublicationUnavailable("O manifesto não corresponde ao modelo solicitado.")
    cities = manifest.get("cities")
    hours = manifest.get("forecast_hours")
    if not isinstance(cities, list) or not 1 <= len(cities) <= 27:
        raise PublicationUnavailable("O manifesto não contém capitais válidas.")
    clean_cities = []
    for city in cities:
        if not isinstance(city, dict):
            continue
        slug = str(city.get("slug") or "").strip().lower()
        name = str(city.get("name") or "").strip()[:80]
        if slug in _CITIES and name:
            clean_cities.append({"name": name, "slug": slug})
    if not clean_cities:
        raise PublicationUnavailable("O manifesto não contém capitais válidas.")
    if (not isinstance(hours, list) or len(hours) < 3
            or any(not isinstance(h, int) or h < 0 or h > 48 or h % 3 for h in hours)
            or hours[0] != 0 or hours != sorted(set(hours))):
        raise PublicationUnavailable("O manifesto contém validades inválidas.")
    public = {
        "modelKey": model,
        "model": label,
        "cycle": str(manifest.get("cycle") or "latest")[:16],
        "run_utc": str(manifest.get("run_utc") or "")[:40],
        "cities": clean_cities,
        "forecast_hours": hours,
    }
    _manifest_cache[model] = (now + 60, public)
    return dict(public)


def native_frame(model: str, city: str, forecast_hour: int) -> bytes:
    model = str(model or "").strip().lower()
    city = str(city or "").strip().lower()
    if model not in _NATIVE_MODELS or not _MODEL_RE.fullmatch(model) or city not in _CITIES:
        raise ValueError("Modelo ou capital inválidos.")
    try:
        hour = int(forecast_hour)
    except (TypeError, ValueError):
        raise ValueError("Validade inválida.") from None
    manifest = native_manifest(model)
    available_cities = {item["slug"] for item in manifest["cities"]}
    if city not in available_cities or hour not in set(manifest["forecast_hours"]):
        raise PublicationNotFound("PNG ainda não publicado para a capital e validade selecionadas.")
    tag = f"skewt-{model}-live"
    return _fetch_asset(tag, f"{city}-f{hour:03d}.png", "image/png", _MAX_PNG_BYTES)


def global_frame(model: str, city: str, cycle: str, forecast_hour: int) -> bytes:
    model = str(model or "").strip().lower()
    city = str(city or "").strip().lower()
    cycle = str(cycle or "").strip()
    spec = _GLOBAL_MODELS.get(model)
    if not spec or city not in _CITIES or cycle not in spec[2]:
        raise ValueError("Modelo, capital ou rodada inválidos.")
    try:
        hour = int(forecast_hour)
    except (TypeError, ValueError):
        raise ValueError("Validade inválida.") from None
    if hour not in range(0, 49, 3):
        raise ValueError("Validade fora do intervalo permitido.")
    if model == "nems10":
        tag = spec[1]
    else:
        tag = f"{spec[1]}-{cycle}"
    return _fetch_asset(tag, f"{city}-f{hour:03d}.png", "image/png", _MAX_PNG_BYTES)


def metbr_frame(city: str, cycle: str, forecast_hour: int) -> bytes:
    city = str(city or "").strip().lower()
    cycle = str(cycle or "").strip()
    if city not in _METBR_CITIES or cycle not in _VALID_CYCLES:
        raise ValueError("Capital ou rodada METBR inválidas.")
    try:
        hour = int(forecast_hour)
    except (TypeError, ValueError):
        raise ValueError("Validade inválida.") from None
    if hour not in range(0, 43, 3):
        raise ValueError("Validade METBR fora do intervalo permitido.")
    tag = f"skewt-metbr-sul-live-{cycle}"
    return _fetch_asset(tag, f"{city}-f{hour:03d}.png", "image/png", _MAX_PNG_BYTES)
