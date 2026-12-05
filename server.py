"""Sideral Meteorologia API — V3.

This is an API-only runtime. It does not inherit the V2 HTTP handler and does not
fall through to the old catch-all router. Routes are explicitly registered below.
A small compatibility adapter is used only for existing public data services
whose upstream parsing implementation is still shared with the V2 codebase.
"""

from __future__ import annotations

import io
import json
import hashlib
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from PIL import Image, ImageFilter

from backend.models import ModelApi
from backend.metbr_skewt_batch import (
    BatchRateLimitError,
    BatchRequestError,
    dispatch_request,
    get_profile,
)
from backend.v3.compat import invoke_legacy, invoke_legacy_post
from backend.v3.cors import ALLOWED_ORIGINS, is_allowed_origin
from backend.v3 import data_proxy, publications, public_data_services, status as status_service, skewt_assets, site_notice
from backend.v3.public_response import sanitize_public_payload
import stations_sideral

LOG = logging.getLogger("sideral.api.v3")
VERSION = "3.0.0"
DEFAULT_HOST = os.environ.get(
    "HOST", "0.0.0.0" if os.environ.get("RENDER", "").lower() == "true" else "127.0.0.1"
)
DEFAULT_PORT = int(os.environ.get("PORT", "8766"))
MAX_JSON_BODY_BYTES = int(os.environ.get("SIDERAL_MAX_JSON_BODY_BYTES", str(256 * 1024)))
REDEMET_API_URL = "https://api-redemet.decea.mil.br"
REDEMET_IMAGE_HOST = "estatico-redemet.decea.mil.br"
USER_AGENT = "SideralMeteorologia/3.0"
CORS_ORIGINS = ALLOWED_ORIGINS
MODEL_API = ModelApi()

# Explicit allow-list of existing data routes whose implementation is still in
# server_legacy.py. Not listed paths are not exposed by the V3 server.
LEGACY_GET_ROUTES = {
    "/api/ipmet/meta": ("handle_ipmet_meta",),
    "/api/ipmet/wms": ("handle_ipmet_wms", "query"),
    "/api/rainviewer/meta": ("handle_public_json", "rainviewer"),
    "/api/rainviewer/tile": ("handle_rainviewer_tile", "path"),
    "/api/radar-v2/image": ("handle_radar_v2_image", "query"),
    "/api/cemaden/radar": ("handle_cemaden_radar", "query"),
    "/api/cemaden/radar/imagem": ("handle_cemaden_radar_image", "query"),
    "/api/cemaden/pluviometros": ("handle_cemaden_pluviometers", "query"),
    "/api/cemaden/hidrologia": ("handle_cemaden_hydrology", "query"),
    "/api/cemaden/estacao/detalhe": ("handle_cemaden_station_detail", "query"),
    "/api/cemaden/hidrologia/imagem": ("handle_cemaden_hydrology_image", "query"),
    "/api/redemet/satelite": ("handle_redemet_satellite", "query"),
    "/api/redemet/satelite/imagem": ("handle_redemet_satellite_image", "query"),
    "/api/redemet/stsc": ("handle_redemet_stsc", "query"),
    "/api/redemet/estacoes": ("handle_redemet_stations", "query"),
    "/api/cptec/satelite": ("handle_cptec_satellite", "query"),
    "/api/cptec/satelite/imagem": ("handle_cptec_satellite_image", "query"),
    "/api/glm/lightning": ("handle_glm_lightning", "query"),
    "/api/glm/image": ("handle_glm_image",),
    "/api/inea/frames": ("handle_inea_frames", "query"),
    "/api/inea/image": ("handle_inea_image", "query"),
    "/api/simepar/meta": ("handle_simepar_meta",),
    "/api/simepar/image": ("handle_simepar_image", "query"),
    "/api/regional/radar": ("handle_regional_radar", "query"),
    "/api/regional/radar/image": ("handle_regional_radar_image", "query"),
    "/api/xweather/lightning": ("handle_xweather_lightning", "query"),
}

REDEMET_PRODUCTS = {"03km", "05km", "07km", "10km", "maxcappi"}
_redemet_cache_lock = threading.Lock()
_redemet_cache: dict[str, tuple[float, dict[str, Any]]] = {}



_SECRET_PARAM_RE = __import__("re").compile(r'(?i)([?&](?:api_?key|key|token|access_token|apikey|password)=)[^&\s\'"]+')
_SECRET_TOKEN_RE = __import__("re").compile(r'\b(?:github_pat_|ghp_|gho_|ghs_|ghu_)[A-Za-z0-9_]+')


def _redact_secrets(text: str) -> str:
    """Respostas de erro são públicas: nunca devolver chaves nem tokens."""
    text = _SECRET_PARAM_RE.sub(r"\1[REDACTED]", str(text or ""))
    return _SECRET_TOKEN_RE.sub("[REDACTED]", text)


class _HeadWriter:
    """Pass the response header block through, then discard the response body."""

    def __init__(self, wrapped):
        self.wrapped = wrapped
        self.first_write = True

    def write(self, data):
        if self.first_write:
            self.first_write = False
            return self.wrapped.write(data)
        return len(data)

    def flush(self):
        return self.wrapped.flush()


def _allowed_origin(origin: str) -> bool:
    return is_allowed_origin(origin)


class Handler(BaseHTTPRequestHandler):
    server_version = "SideralAPI/3"
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.info("%s - %s", self.address_string(), fmt % args)

    def end_headers(self) -> None:
        origin = str(self.headers.get("Origin", "") or "").strip()
        if _allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Accept, Range, Origin, If-None-Match, If-Modified-Since",
        )
        self.send_header(
            "Access-Control-Expose-Headers",
            "Content-Length, Content-Range, Accept-Ranges, Content-Type, ETag, Last-Modified",
        )
        existing = {
            line.split(b":", 1)[0].decode("ascii", "ignore").strip().lower()
            for line in getattr(self, "_headers_buffer", [])
            if b":" in line
        }
        if "cache-control" not in existing:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(sanitize_public_payload(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        extra_headers = extra_headers or {}
        if not any(name.lower() == "cache-control" for name in extra_headers):
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for name, value in extra_headers.items():
            self.send_header(name, str(value))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def send_binary(
        self,
        status: int,
        payload: bytes,
        content_type: str = "application/octet-stream",
        cache_control: str = "public, max-age=60",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        extra_headers = extra_headers or {}
        if not any(name.lower() == "cache-control" for name in extra_headers):
            self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in extra_headers.items():
            self.send_header(name, str(value))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def read_json_body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            raise ValueError("Content-Length inválido.") from None
        if length <= 0:
            raise ValueError("Corpo JSON vazio.")
        if length > MAX_JSON_BODY_BYTES:
            raise ValueError("Corpo JSON excede o tamanho máximo permitido.")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("O corpo da requisição não contém JSON UTF-8 válido.") from None
        if not isinstance(payload, dict):
            raise ValueError("O JSON precisa ser um objeto.")
        return payload

    def do_OPTIONS(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api/radar/v3/"):
            try:
                from backend.radar_v3.integration import dispatch
                dispatch(self)
            except Exception as exc:
                LOG.exception("Falha no preflight do Radar V3")
                self.send_json(503, {"status": False, "error": "Preflight Radar V3 indisponível.", "details": type(exc).__name__})
            return
        self.send_response(204)
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:
        original = self.wfile
        self.wfile = _HeadWriter(original)
        try:
            self.do_GET()
        finally:
            self.wfile = original

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query, keep_blank_values=True)

        try:
            # Public API gateway for published model files. Browser clients call
            # this Render service directly; upstream source identifiers and URLs
            # are resolved only inside the backend.
            if path.startswith("/api/data/"):
                parts = path[len("/api/data/"):].split("/", 1)
                if len(parts) != 2:
                    return self.send_json(400, {"status": False, "error": "Caminho de dados incompleto."})
                try:
                    result = data_proxy.fetch(parts[0], parts[1], fields=(query.get("fields") or [None])[0], sel=(query.get("sel") or [None])[0])
                except ValueError as exc:
                    return self.send_json(400, {"status": False, "error": str(exc)})
                body = result.body
                content_type = result.content_type
                etag = result.etag
                # Small JSON manifests can contain internal publication metadata.
                # Strip private names/URLs before the payload reaches a browser.
                if result.status == 200 and content_type.lower() in {"application/json", "application/geo+json", "text/json"} and len(body) <= 8 * 1024 * 1024:
                    try:
                        public_json = sanitize_public_payload(json.loads(body.decode("utf-8")))
                        body = json.dumps(public_json, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
                    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
                        # Keep non-JSON/malformed source bytes untouched; they are
                        # still served from an explicitly allowlisted path.
                        pass
                headers = {"Cache-Control": result.cache_control}
                if etag:
                    headers["ETag"] = etag
                if result.last_modified:
                    headers["Last-Modified"] = result.last_modified
                return self.send_binary(result.status, body, content_type, result.cache_control, headers)

            # CPTEC satellite, nowcasting, CloudUltra and INMET warnings are all
            # served by this backend; the browser never contacts those providers.
            if path.startswith("/api/cptec/satelite/tile/"):
                return self._legacy("handle_cptec_satellite_tile", path)
            if path.startswith("/api/cptec/"):
                return public_data_services.dispatch_cptec(self, path, query)
            if path == "/api/cptec-nowcast/frame":
                return public_data_services.dispatch_nowcast(self, query)
            if path.startswith("/api/cloudultra/"):
                return public_data_services.dispatch_cloudultra(self, path, query)
            if path == "/api/inmet/avisos":
                return public_data_services.dispatch_inmet_alerts(self)

            # Cached same-origin status and image endpoints for global Skew-T.
            if path == "/api/wrf/sounding/global-release/status":
                request_id = (query.get("request_id") or [""])[0]
                model_key = (query.get("model_key") or [""])[0]
                try:
                    payload = publications.status(request_id, model_key)
                    return self.send_json(200, payload, {"Cache-Control": "private, max-age=8"})
                except (ValueError, TypeError) as exc:
                    return self.send_json(400, {"status": "failed", "error": "Parâmetros da sondagem inválidos."})
                except BatchRequestError:
                    return self.send_json(503, {"status": "failed", "error": "O serviço de sondagens está temporariamente indisponível."})
                except Exception:
                    LOG.exception("Falha ao consultar a publicação de sondagem global")
                    return self.send_json(502, {"status": "failed", "error": "Não foi possível consultar o estado da sondagem."})

            if path == "/api/wrf/sounding/global-release/image":
                request_id = (query.get("request_id") or [""])[0]
                model_key = (query.get("model_key") or [""])[0]
                raw_hour = (query.get("fh") or [""])[0]
                try:
                    png = publications.image(request_id, model_key, int(raw_hour))
                    return self.send_binary(200, png, "image/png", "private, max-age=600")
                except (ValueError, TypeError) as exc:
                    return self.send_json(400, {"status": "failed", "error": "Parâmetros da sondagem inválidos."})
                except FileNotFoundError:
                    return self.send_json(404, {"status": "pending", "error": "Esta validade ainda não está disponível."})
                except BatchRequestError:
                    return self.send_json(503, {"status": "failed", "error": "A imagem da sondagem está temporariamente indisponível."})
                except Exception:
                    LOG.exception("Falha ao carregar imagem de sondagem global")
                    return self.send_json(502, {"status": "failed", "error": "Não foi possível carregar esta imagem."})

            if path == "/api/status":
                return self.send_json(200, status_service.snapshot(), {"Cache-Control": "no-store"})

            # Aviso temporário do site; expira sozinho em horário absoluto (UTC).
            if path == "/api/site/notice":
                return self.send_json(200, site_notice.snapshot(), {"Cache-Control": "public, max-age=60"})
            if path == "/api/site/notice.js":
                return self.send_binary(200, site_notice.script(), "application/javascript; charset=utf-8", "public, max-age=60")

            # Runtime / observability
            if path in {"/api/health", "/health"}:
                return self.send_json(200, {
                    "status": "ok",
                    "service": "sideral-backend",
                    "apiVersion": VERSION,
                    "runtime": "python",
                    "routes": "v3-explicit",
                }, {"Cache-Control": "no-store"})

            # Current model-data API (catalog, runs, products, frames and multimodel products)
            if path == "/api/models" or path.startswith("/api/models/") or path.startswith("/api/multimodel/"):
                response = MODEL_API.dispatch(path, query)
                return self.send_binary(
                    response.status,
                    response.body,
                    response.content_type,
                    "no-store",
                    response.headers,
                )

            # Isolated radar volume API
            if path.startswith("/api/radar/v3/"):
                from backend.radar_v3.integration import dispatch
                return dispatch(self)

            # Unified station aggregation
            if path in {"/api/estacoes/sideral", "/api/stations/sideral"}:
                return stations_sideral.handle(self)

            # The batch request endpoint is POST-only.
            if path == "/api/wrf/sounding/batch/request":
                return self.send_json(405, {"status": False, "error": "Use POST para solicitar uma sondagem."})

            if path in {
                "/api/wrf/sounding/batch/status",
                "/api/wrf/sounding/batch/profile",
                "/api/wrf/sounding/batch/image",
            }:
                try:
                    request_id = (query.get("request_id") or [""])[0]
                    model_key = (query.get("model_key") or ["metbr"])[0]
                    if path.endswith("/status"):
                        # Reuse the same cached publication reader as global NWP.
                        # This prevents repeated manifest downloads while many
                        # browser tabs poll the same active sounding request.
                        safe_status = publications.status(request_id, model_key)
                        safe_status["available_hours"] = list(safe_status.get("forecast_hours") or [])
                        return self.send_json(200, safe_status, {"Cache-Control": "private, max-age=8"})
                    forecast_hour = int((query.get("fh") or ["-1"])[0])
                    if path.endswith("/profile"):
                        return self.send_json(200, get_profile(request_id, forecast_hour, model_key))
                    png = publications.image(request_id, model_key, forecast_hour)
                    return self.send_binary(200, png, "image/png", "private, max-age=600")
                except (ValueError, TypeError) as exc:
                    return self.send_json(400, {"status": "failed", "error": "Parâmetros da sondagem inválidos."})
                except FileNotFoundError as exc:
                    return self.send_json(404, {"status": "pending", "error": "Esta validade ainda não está disponível."})
                except BatchRequestError:
                    return self.send_json(503, {"status": "failed", "error": "O serviço de sondagens está temporariamente indisponível."})
                except Exception:
                    LOG.exception("Falha ao consultar lote Skew-T")
                    return self.send_json(500, {"status": "failed", "error": "Não foi possível consultar o lote Skew-T."})

            # Pre-generated Skew-T assets are fetched through a bounded private
            # release gateway. No release URLs or repository metadata reach clients.
            if path == "/api/skewt/wrf-manifest":
                model = (query.get("model") or [""])[0]
                try:
                    return self.send_json(200, skewt_assets.native_manifest(model), {"Cache-Control": "public, max-age=60"})
                except ValueError:
                    return self.send_json(400, {"error": "Modelo WRF Skew-T inválido."})
                except skewt_assets.PublicationNotFound:
                    return self.send_json(404, {"error": "Manifesto Skew-T ainda não publicado."})
                except Exception:
                    LOG.exception("Falha ao consultar manifesto Skew-T")
                    return self.send_json(502, {"error": "Manifesto Skew-T temporariamente indisponível."})
            if path == "/api/skewt/frame":
                model = (query.get("model") or ["ecmwf"])[0]
                city = (query.get("city") or [""])[0]
                cycle = (query.get("cycle") or [""])[0]
                try:
                    hour = int((query.get("fh") or ["-1"])[0])
                    if model in skewt_assets._NATIVE_MODELS:
                        png = skewt_assets.native_frame(model, city, hour)
                    else:
                        png = skewt_assets.global_frame(model, city, cycle, hour)
                    return self.send_binary(200, png, "image/png", "public, max-age=900")
                except (ValueError, TypeError):
                    return self.send_json(400, {"error": "Parâmetros de Skew-T inválidos."})
                except skewt_assets.PublicationNotFound:
                    return self.send_json(404, {"error": "PNG Skew-T ainda não publicado para esta seleção."})
                except Exception:
                    LOG.exception("Falha ao obter PNG Skew-T")
                    return self.send_json(502, {"error": "PNG Skew-T temporariamente indisponível."})
            if path == "/api/skewt/metbr-frame":
                city = (query.get("city") or [""])[0]
                cycle = (query.get("cycle") or [""])[0]
                try:
                    hour = int((query.get("fh") or ["-1"])[0])
                    png = skewt_assets.metbr_frame(city, cycle, hour)
                    return self.send_binary(200, png, "image/png", "public, max-age=900")
                except (ValueError, TypeError):
                    return self.send_json(400, {"error": "Parâmetros METBR inválidos."})
                except skewt_assets.PublicationNotFound:
                    return self.send_json(404, {"error": "PNG METBR ainda não publicado para esta seleção."})
                except Exception:
                    LOG.exception("Falha ao obter PNG METBR Skew-T")
                    return self.send_json(502, {"error": "PNG METBR temporariamente indisponível."})
            if path == "/api/skewt/gif.js":
                return self._legacy("handle_skewt_gif_asset", "gif.js")
            if path == "/api/skewt/gif-worker.js":
                return self._legacy("handle_skewt_gif_asset", "gif.worker.js")

            # Grid-cell generation is POST-only.
            if path in {"/api/gfs/cells", "/api/wrf/cells", "/api/ecmwf/cells", "/api/meteoblue/cells"}:
                return self.send_json(405, {"status": False, "error": "Use POST para solicitar uma grade."})

            # Retired METBR binary endpoints. The current publication is JSON-based.
            if path in {"/api/metbr/metadata", "/api/metbr/wrfout"}:
                return self.send_json(410, {
                    "status": False,
                    "provider": "METBR",
                    "error": "Endpoint binário desativado. Use a publicação JSON atual.",
                })

            # Current REDEMET image and radar proxy endpoints
            if path == "/api/redemet/image":
                return self._redemet_image(query)
            if path == "/api/redemet/radar":
                return self._redemet_radar(query)
            if path == "/api/radar/superres":
                return self._radar_superres(query)

            # Explicitly retained observation, satellite and regional radar services.
            result = self._dispatch_compat_get(path, query)
            if result:
                return
            return self.send_json(404, {
                "status": False,
                "error": "Endpoint não encontrado na API Sideral V3.",
                "path": path,
                "apiVersion": VERSION,
            })
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            LOG.exception("Erro não tratado em GET %s", path)
            return self.send_json(500, {
                "status": False,
                "error": "Falha interna ao processar a solicitação.",
                "details": type(exc).__name__,
            })

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path == "/api/cptec/products/times":
            try:
                raw_length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                return self.send_json(400, {"error": "Corpo da requisição inválido."})
            if raw_length <= 0 or raw_length > 8192:
                return self.send_json(413 if raw_length > 8192 else 400, {"error": "Tamanho de requisição inválido."})
            try:
                payload = self.read_json_body()
                return public_data_services.dispatch_cptec_post(self, payload)
            except (ValueError, TypeError):
                return self.send_json(400, {"error": "Produto de satélite inválido."})
            except Exception:
                LOG.exception("Falha ao consultar produtos de satélite")
                return self.send_json(502, {"error": "Serviço de satélite temporariamente indisponível."})

        if path in {"/api/gfs/cells", "/api/wrf/cells", "/api/ecmwf/cells", "/api/meteoblue/cells"}:
            try:
                if int(self.headers.get("Content-Length", "0")) > MAX_JSON_BODY_BYTES:
                    return self.send_json(413, {"error": "Payload excede o tamanho máximo permitido."})
            except ValueError:
                return self.send_json(400, {"error": "Content-Length inválido."})
            try:
                return self._legacy_post()
            except Exception as exc:
                LOG.exception("Falha no processamento do produto de células %s", path)
                return self.send_json(500, {"error": "Falha ao processar células meteorológicas.", "details": type(exc).__name__})

        if path == "/api/wrf/sounding/batch/request":
            # Desligado: disparar um workflow do GitHub Actions por clique de visitante
            # contraria os termos do Actions. A sondagem agora vem de arquivos publicados
            # pelos runners (rota /api/sounding na Cloudflare) e é calculada no navegador.
            if os.environ.get("SIDERAL_SKEWT_DISPATCH", "0") != "1":
                return self.send_json(410, {"status": "failed", "error": "Sondagem sob demanda desativada; use a sondagem por ponto do site."})
            try:
                payload = self.read_json_body()
                result = dispatch_request(payload, self.client_address[0])
                return self.send_json(202, result)
            except (ValueError, TypeError) as exc:
                return self.send_json(400, {"status": "failed", "error": str(exc)})
            except BatchRateLimitError as exc:
                return self.send_json(429, {"status": "failed", "error": str(exc)})
            except BatchRequestError as exc:
                return self.send_json(503, {"status": "failed", "error": "O serviço de sondagens está temporariamente indisponível."})
            except Exception:
                LOG.exception("Falha ao criar lote Skew-T")
                return self.send_json(500, {"status": "failed", "error": "Não foi possível solicitar o lote Skew-T."})

        self.send_json(405, {"status": False, "error": "Método POST não permitido para este endpoint."})

    def _legacy(self, method_name: str, *args: Any) -> None:
        invoke_legacy(self, method_name, *args)

    def _legacy_post(self) -> None:
        invoke_legacy_post(self)

    def _dispatch_compat_get(self, path: str, query: dict[str, list[str]]) -> bool:
        if path.startswith("/api/rainviewer/tile/"):
            self._legacy("handle_rainviewer_tile", path)
            return True
        if path.startswith("/api/cptec/satelite/tile/"):
            self._legacy("handle_cptec_satellite_tile", path)
            return True
        if path.startswith("/api/redemet/estacao/"):
            icao = path.rsplit("/", 1)[-1].upper().strip()
            if not icao or len(icao) != 4 or not icao.isalnum():
                self.send_json(400, {"error": "Código ICAO inválido."})
            else:
                self._legacy("handle_redemet_station", icao)
            return True

        spec = LEGACY_GET_ROUTES.get(path)
        if not spec:
            return False
        method_name, *params = spec
        if params and params[0] == "query":
            self._legacy(method_name, query)
        elif params and params[0] == "path":
            self._legacy(method_name, path)
        elif params and params[0] == "rainviewer":
            import server_legacy
            self._legacy(method_name, server_legacy.RAINVIEWER_META_URL, "RainViewer")
        else:
            self._legacy(method_name)
        return True

    def _redemet_image(self, query: dict[str, list[str]]) -> None:
        raw_url = str((query.get("url") or [""])[0]).strip()
        parsed = urlparse(raw_url)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower() != REDEMET_IMAGE_HOST
            or not parsed.path.startswith("/radar/")
        ):
            return self.send_json(400, {
                "status": False,
                "provider": "REDEMET / DECEA",
                "error": "URL de imagem REDEMET inválida.",
            })
        try:
            response = requests.get(
                raw_url,
                headers={"User-Agent": f"{USER_AGENT} (REDEMET image proxy)", "Accept": "image/png,image/jpeg,image/webp,*/*"},
                timeout=(8, 35),
            )
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "image/png").split(";", 1)[0].strip().lower()
            if content_type not in {"image/png", "image/jpeg", "image/webp"}:
                content_type = "image/png"
            if len(response.content) > 20 * 1024 * 1024:
                return self.send_json(502, {"status": False, "error": "Imagem REDEMET excede o limite permitido."})
            return self.send_binary(200, response.content, content_type, "public, max-age=60")
        except requests.RequestException as exc:
            return self.send_json(502, {
                "status": False,
                "provider": "REDEMET / DECEA",
                "error": "Não foi possível obter a imagem oficial da REDEMET.",
                "details": type(exc).__name__,
            })

    def _redemet_radar(self, query: dict[str, list[str]]) -> None:
        key = os.environ.get("REDEMET_API_KEY", "").strip()
        if not key:
            return self.send_json(503, {
                "status": False,
                "provider": "REDEMET / DECEA",
                "error": "REDEMET_API_KEY não configurada no Render.",
            })
        product = str((query.get("product") or ["03km"])[0]).strip().lower()
        if product not in REDEMET_PRODUCTS:
            return self.send_json(400, {"status": False, "provider": "REDEMET / DECEA", "error": "Produto REDEMET inválido."})
        try:
            anima = max(1, min(15, int((query.get("anima") or ["6"])[0])))
        except (TypeError, ValueError):
            return self.send_json(400, {"status": False, "error": "Quantidade de quadros inválida."})
        params = {"api_key": key, "anima": str(anima)}
        for name in ("data", "area"):
            value = str((query.get(name) or [""])[0]).strip()
            if value:
                params[name] = value
        url = f"{REDEMET_API_URL}/produtos/radar/{product}"
        try:
            response = requests.get(
                url,
                params=params,
                headers={"X-Api-Key": key, "User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=(10, 55),
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or payload.get("status") not in (True, 1, "true", "1"):
                message = payload.get("message") if isinstance(payload, dict) else None
                raise ValueError(str(message or "Resposta REDEMET inválida."))
            data = payload.get("data")
            normalized = dict(data) if isinstance(data, dict) else {"radar": data if isinstance(data, list) else []}
            normalized["radar"] = normalized.get("radar") if isinstance(normalized.get("radar"), list) else []
            if not normalized["radar"]:
                raise ValueError("A REDEMET respondeu sem quadros de radar.")
            normalized.update({"product": product, "provider": "REDEMET / DECEA", "source": url})
            result = {
                "status": True,
                "message": payload.get("message", 200),
                "provider": "REDEMET / DECEA",
                "data": normalized,
            }
            with _redemet_cache_lock:
                _redemet_cache[product] = (__import__("time").monotonic(), result)
            return self.send_json(200, result, {"Cache-Control": "public, max-age=30"})
        except Exception as exc:
            with _redemet_cache_lock:
                cached = _redemet_cache.get(product)
            if cached and __import__("time").monotonic() - cached[0] <= 300:
                return self.send_json(200, cached[1], {"X-Sideral-Cache": "stale"})
            safe = _redact_secrets(str(exc).replace(key, "[REDACTED]"))
            return self.send_json(502, {
                "status": False,
                "provider": "REDEMET / DECEA",
                "error": "Falha ao consultar a API oficial da REDEMET.",
                "details": safe[:500],
            })

    def _radar_superres(self, query: dict[str, list[str]]) -> None:
        raw_url = str((query.get("url") or [""])[0]).strip()
        product = str((query.get("product") or ["03km"])[0]).strip().lower()
        try:
            scale = max(1, min(8, int((query.get("scale") or ["4"])[0])))
        except (TypeError, ValueError):
            scale = 4

        if raw_url:
            parsed = urlparse(raw_url)
            if (
                parsed.scheme != "https"
                or (parsed.hostname or "").lower() != REDEMET_IMAGE_HOST
                or not parsed.path.startswith("/radar/")
            ):
                return self.send_json(400, {"status": False, "error": "Apenas imagens oficiais da REDEMET são aceitas."})
        else:
            key = os.environ.get("REDEMET_API_KEY", "").strip()
            if not key:
                return self.send_json(503, {"status": False, "error": "REDEMET_API_KEY não configurada no Render."})
            if product not in REDEMET_PRODUCTS:
                return self.send_json(400, {"status": False, "error": "Produto REDEMET inválido."})
            try:
                upstream = f"{REDEMET_API_URL}/produtos/radar/{product}"
                response = requests.get(
                    upstream,
                    params={"api_key": key, "anima": "1"},
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                    timeout=(10, 55),
                )
                response.raise_for_status()
                payload = response.json()
                frames = (((payload.get("data") or {}).get("radar")) if isinstance(payload.get("data"), dict) else None) or []
                if not frames:
                    raise RuntimeError("REDEMET respondeu sem quadro de radar.")
                frame = frames[0] if isinstance(frames[0], dict) else {}
                raw_url = frame.get("url") or frame.get("imagem") or frame.get("image") or frame.get("arquivo") or ""
                if raw_url.startswith("/"):
                    raw_url = f"https://{REDEMET_IMAGE_HOST}{raw_url}"
                parsed = urlparse(raw_url)
                if (parsed.hostname or "").lower() != REDEMET_IMAGE_HOST or not parsed.path.startswith("/radar/"):
                    raise RuntimeError("URL de imagem retornada pela REDEMET não é permitida.")
            except Exception as exc:
                return self.send_json(502, {"status": False, "provider": "REDEMET / DECEA", "error": "Falha ao obter quadro para o SuperRes.", "details": _redact_secrets(str(exc))[:500]})

        try:
            response = requests.get(
                raw_url,
                headers={"User-Agent": f"{USER_AGENT} (SuperRes)", "Accept": "image/png,image/jpeg,image/webp,*/*"},
                timeout=(8, 35),
            )
            response.raise_for_status()
            if len(response.content) > 20 * 1024 * 1024:
                raise ValueError("Imagem de entrada excede 20 MB.")
            image = Image.open(io.BytesIO(response.content)).convert("RGBA")
            out = image.resize(
                (image.width * scale, image.height * scale),
                Image.Resampling.LANCZOS,
            ).filter(ImageFilter.UnsharpMask(radius=1.0, percent=65, threshold=3))
            buffer = io.BytesIO()
            out.save(buffer, format="PNG", optimize=True)
            return self.send_binary(
                200,
                buffer.getvalue(),
                "image/png",
                "public, max-age=60",
                {
                    "X-Sideral-SuperRes": "png-resample",
                    "X-Sideral-SuperRes-Scale": str(scale),
                    "X-Sideral-Input-Width": str(image.width),
                    "X-Sideral-Input-Height": str(image.height),
                    "X-Sideral-Note": "Visual enhancement only; no meteorological values invented.",
                },
            )
        except Exception as exc:
            return self.send_json(502, {
                "status": False,
                "error": "Falha ao processar PNG do radar.",
                "details": _redact_secrets(str(exc))[:500],
            })


def render_keep_alive(interval: int = 600) -> None:
    """Mantém o serviço acordado no Render: a cada 10 min chama o próprio /api/health
    pela URL pública (o Render adormece serviços sem tráfego de entrada).
    Só roda no Render, onde RENDER_EXTERNAL_URL é definido automaticamente."""
    url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not url or os.environ.get("SIDERAL_KEEP_ALIVE", "1") == "0":
        LOG.info("Keep-alive desativado (RENDER_EXTERNAL_URL ausente ou SIDERAL_KEEP_ALIVE=0).")
        return
    import urllib.request

    def loop() -> None:
        while True:
            time.sleep(interval)
            try:
                with urllib.request.urlopen(f"{url}/api/health", timeout=15) as response:
                    LOG.info("Keep-alive: /api/health HTTP %s", response.status)
            except Exception as exc:  # noqa: BLE001 - só registra; tenta de novo no próximo ciclo
                LOG.warning("Keep-alive falhou: %s", exc)

    threading.Thread(target=loop, daemon=True, name="render-keep-alive").start()
    LOG.info("Keep-alive ativo: %s/api/health a cada %s s.", url, interval)


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    server = ThreadingHTTPServer((DEFAULT_HOST, DEFAULT_PORT), Handler)
    server.daemon_threads = True
    LOG.info("Sideral Backend V%s iniciado em %s:%s", VERSION, DEFAULT_HOST, DEFAULT_PORT)
    LOG.info("Rotas V3 explícitas; sem fallback/catch-all do servidor V2.")
    render_keep_alive()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Servidor interrompido.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
