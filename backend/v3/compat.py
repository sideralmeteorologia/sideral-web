"""Explicit compatibility adapters for V3 routes whose data engines are still shared.

The V3 HTTP server does not inherit the V2 handler and does not expose its catch-all
router. Only route names registered in server.py may call these adapters.
"""
from __future__ import annotations

from types import MethodType
from typing import Any

from .cors import ALLOWED_ORIGINS
from .public_response import sanitize_public_payload


def _secure_end_headers(handler) -> None:
    """Replace the old wildcard CORS policy when a legacy data method is reused."""
    from http.server import BaseHTTPRequestHandler

    origin = str(handler.headers.get("Origin", "") or "").strip()
    allowed = ALLOWED_ORIGINS
    if origin and origin in allowed:
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")
    existing = {
        line.split(b":", 1)[0].decode("ascii", "ignore").strip().lower()
        for line in getattr(handler, "_headers_buffer", [])
        if b":" in line
    }
    if "cache-control" not in existing:
        handler.send_header("Cache-Control", "no-store")
    handler.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
    handler.send_header(
        "Access-Control-Allow-Headers",
        "Content-Type, Accept, Range, Origin, If-None-Match, If-Modified-Since",
    )
    handler.send_header(
        "Access-Control-Expose-Headers",
        "Content-Length, Content-Range, Accept-Ranges, Content-Type, ETag, Last-Modified",
    )
    handler.send_header("X-Content-Type-Options", "nosniff")
    BaseHTTPRequestHandler.end_headers(handler)


def invoke_legacy(handler, method_name: str, *args: Any) -> None:
    """Run one explicitly selected data method against the current request socket."""
    from server_legacy import Handler as LegacyHandler

    bridge = object.__new__(LegacyHandler)
    bridge.__dict__.update(handler.__dict__)
    bridge.end_headers = MethodType(_secure_end_headers, bridge)

    # Legacy parsers may return upstream exception text or publication metadata.
    # Keep the compatibility engine internal and sanitize every JSON response.
    def _safe_send_json(self, status_code, payload):
        return LegacyHandler.send_json(self, status_code, sanitize_public_payload(payload))

    bridge.send_json = MethodType(_safe_send_json, bridge)
    getattr(bridge, method_name)(*args)


def invoke_legacy_post(handler) -> None:
    """Compatibility bridge for the remaining approved grid-cell POST routes."""
    invoke_legacy(handler, "do_POST")
