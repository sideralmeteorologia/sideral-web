"""Cached same-origin gateway for generated global Skew-T products."""
from __future__ import annotations

import re
import threading
import time
import requests
from collections import OrderedDict

from backend.metbr_skewt_batch import BatchRequestError, MODEL_RUNNERS, _release_asset_url, get_status

_ALLOWED_MODELS = set(MODEL_RUNNERS) | {"gfs_ai"}
_REQUEST_ID = re.compile(r"^[a-f0-9]{32}$")
_lock = threading.RLock()
_status_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_image_cache: OrderedDict[tuple[str, str, int], tuple[float, bytes]] = OrderedDict()
_MAX_IMAGE_CACHE_ITEMS = 24
_MAX_IMAGE_CACHE_BYTES = 96 * 1024 * 1024
_image_cache_bytes = 0
_status_inflight: dict[tuple[str, str], threading.Event] = {}
_image_inflight: dict[tuple[str, str, int], threading.Event] = {}
_upstream_slots = threading.BoundedSemaphore(6)


def _validate(request_id: str, model_key: str) -> tuple[str, str]:
    request_id = str(request_id or "").strip().lower()
    model_key = str(model_key or "").strip().lower()
    if not _REQUEST_ID.fullmatch(request_id):
        raise ValueError("Identificador da solicitação inválido.")
    if model_key not in _ALLOWED_MODELS:
        raise ValueError("Modelo de sondagem não reconhecido.")
    if model_key == "gfs_ai":
        model_key = "gfs"
    return request_id, model_key


def _status_build(request_id: str, model_key: str) -> dict:
    payload = get_status(request_id, model_key)
    state = str(payload.get("status") or "queued").lower()
    if state in {"success", "succeeded", "complete", "done"}:
        state = "completed"
    if state in {"error", "failure", "cancelled", "canceled"}:
        state = "failed"
    manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
    validities = manifest.get("validities") or manifest.get("forecast_hours") or payload.get("available_hours") or []
    if not isinstance(validities, list):
        validities = []
    clean_validities = []
    seen = set()
    for item in validities:
        value = item.get("forecast_hour", item.get("fh", item.get("hour"))) if isinstance(item, dict) else item
        try:
            hour = int(value)
        except (TypeError, ValueError):
            continue
        if hour < 0 or hour > 999 or hour in seen:
            continue
        seen.add(hour)
        clean_validities.append({
            "forecast_hour": hour,
            "valid_time": item.get("valid_time") if isinstance(item, dict) else None,
            "terrain_elevation_m": item.get("terrain_elevation_m") if isinstance(item, dict) else None,
            "terrain_label": item.get("terrain_label") if isinstance(item, dict) else None,
        })
    clean_validities.sort(key=lambda item: item["forecast_hour"])
    result = {
        "request_id": request_id,
        "model_key": model_key,
        "status": state,
        "run_utc": manifest.get("run_utc") or payload.get("run_utc"),
        "message": "Processamento concluído." if state == "completed" else "Processamento em andamento.",
        "validities": clean_validities,
        "forecast_hours": [item["forecast_hour"] for item in clean_validities],
    }
    if state == "failed":
        result["error"] = "Não foi possível concluir a geração desta sondagem."
    return result


def status(request_id: str, model_key: str) -> dict:
    request_id, model_key = _validate(request_id, model_key)
    key = (request_id, model_key)
    now = time.monotonic()
    with _lock:
        cached = _status_cache.get(key)
        if cached and cached[0] > now:
            return dict(cached[1])
        event = _status_inflight.get(key)
        owner = event is None
        if owner:
            event = threading.Event()
            _status_inflight[key] = event
    if not owner:
        if not event.wait(timeout=55):
            raise BatchRequestError("A consulta de status está ocupada. Tente novamente.")
        with _lock:
            cached = _status_cache.get(key)
            if cached and cached[0] > time.monotonic():
                return dict(cached[1])
        # The owner may have failed. One caller becomes the next owner below.
        return status(request_id, model_key)

    acquired = False
    try:
        acquired = _upstream_slots.acquire(timeout=12)
        if not acquired:
            raise BatchRequestError("O serviço de sondagens está temporariamente ocupado.")
        result = _status_build(request_id, model_key)
        with _lock:
            _status_cache[key] = (time.monotonic() + 8, result)
            if len(_status_cache) > 512:
                for old_key, _ in sorted(_status_cache.items(), key=lambda entry: entry[1][0])[:128]:
                    _status_cache.pop(old_key, None)
        return dict(result)
    finally:
        if acquired:
            _upstream_slots.release()
        with _lock:
            done = _status_inflight.pop(key, None)
            if done:
                done.set()


def image(request_id: str, model_key: str, forecast_hour: int) -> bytes:
    request_id, model_key = _validate(request_id, model_key)
    try:
        hour = int(forecast_hour)
    except (TypeError, ValueError):
        raise ValueError("Validade de previsão inválida.") from None
    if hour < 0 or hour > int(MODEL_RUNNERS[model_key]["max_forecast_hour"]):
        raise ValueError("Validade de previsão fora do intervalo.")
    key = (request_id, model_key, hour)
    now = time.monotonic()
    with _lock:
        cached = _image_cache.get(key)
        if cached and cached[0] > now:
            _image_cache.move_to_end(key)
            return cached[1]
        event = _image_inflight.get(key)
        owner = event is None
        if owner:
            event = threading.Event()
            _image_inflight[key] = event
    if not owner:
        if not event.wait(timeout=75):
            raise BatchRequestError("A imagem está sendo consultada. Tente novamente.")
        with _lock:
            cached = _image_cache.get(key)
            if cached and cached[0] > time.monotonic():
                _image_cache.move_to_end(key)
                return cached[1]
        return image(request_id, model_key, hour)

    acquired = False
    try:
        current = status(request_id, model_key)
        if current.get("status") != "completed" or hour not in set(current.get("forecast_hours") or []):
            raise FileNotFoundError("A validade solicitada ainda não está disponível.")
        acquired = _upstream_slots.acquire(timeout=12)
        if not acquired:
            raise BatchRequestError("O serviço de imagens está temporariamente ocupado.")
        url = _release_asset_url(request_id, f"f{hour:03d}.png", model_key)
        response = None
        for attempt in range(3):
            try:
                response = requests.get(
                    url,
                    headers={"User-Agent": "Sideral-SkewT-Publication/3.0", "Accept": "image/png"},
                    timeout=(8, 35),
                    allow_redirects=True,
                    stream=True,
                )
            except requests.RequestException as exc:
                if attempt == 2:
                    raise BatchRequestError("A imagem da validade está temporariamente indisponível.") from exc
                time.sleep(1 + attempt)
                continue
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            retry_after = response.headers.get("Retry-After", "")
            response.close()
            try:
                delay = max(1, min(5, int(retry_after)))
            except (TypeError, ValueError):
                delay = min(2 ** attempt, 4)
            time.sleep(delay)
        if response is None:
            raise BatchRequestError("A imagem da validade está temporariamente indisponível.")
        if response.status_code == 404:
            response.close()
            raise FileNotFoundError("A imagem desta validade ainda não foi publicada.")
        if response.status_code == 429:
            response.close()
            raise BatchRequestError("A origem de publicações está temporariamente ocupada.")
        if response.status_code != 200:
            response.close()
            raise BatchRequestError("A imagem da validade está temporariamente indisponível.")
        from urllib.parse import urlparse
        parsed = urlparse(response.url)
        allowed_hosts = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in allowed_hosts:
            response.close()
            raise BatchRequestError("A origem da imagem não foi validada.")
        declared = response.headers.get("Content-Length")
        if declared:
            try:
                if int(declared) > 25 * 1024 * 1024:
                    response.close()
                    raise BatchRequestError("A imagem excede o tamanho permitido.")
            except ValueError:
                pass
        chunks = []
        total = 0
        for chunk in response.iter_content(256 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > 25 * 1024 * 1024:
                response.close()
                raise BatchRequestError("A imagem excede o tamanho permitido.")
            chunks.append(chunk)
        response.close()
        body = b"".join(chunks)
        if len(body) < 10000 or not body.startswith(b"\x89PNG\r\n\x1a\n"):
            raise BatchRequestError("A imagem publicada não é um PNG válido.")
        if len(body) > _MAX_IMAGE_CACHE_BYTES:
            raise BatchRequestError("A imagem publicada excede o limite de cache.")
        global _image_cache_bytes
        with _lock:
            previous = _image_cache.pop(key, None)
            if previous:
                _image_cache_bytes -= len(previous[1])
            _image_cache[key] = (time.monotonic() + 600, body)
            _image_cache_bytes += len(body)
            _image_cache.move_to_end(key)
            while _image_cache and (len(_image_cache) > _MAX_IMAGE_CACHE_ITEMS or _image_cache_bytes > _MAX_IMAGE_CACHE_BYTES):
                _, (_, removed) = _image_cache.popitem(last=False)
                _image_cache_bytes -= len(removed)
        return body
    finally:
        if acquired:
            _upstream_slots.release()
        with _lock:
            done = _image_inflight.pop(key, None)
            if done:
                done.set()

