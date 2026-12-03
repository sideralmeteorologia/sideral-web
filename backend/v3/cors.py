"""Strict CORS allow-list for the Sideral V3 frontend domains.

Origins are intentionally hard-coded so legacy Render environment variables
cannot silently widen access. Scheme and hostname are matched exactly.
"""

from __future__ import annotations

ALLOWED_ORIGINS = frozenset(
    {
        "https://sideralmeteorologia.com.br",
        "https://www.sideralmeteorologia.com.br",
        "https://sideral-teste.pages.dev",
        "http://sideralmeteorologia.com.br",
        "http://www.sideralmeteorologia.com.br",
        "http://sideral-teste.pages.dev",
    }
)


def is_allowed_origin(origin: str | None) -> bool:
    """Return True only for one of the six exact, explicitly allowed origins."""
    return bool(origin and origin.strip() in ALLOWED_ORIGINS)
