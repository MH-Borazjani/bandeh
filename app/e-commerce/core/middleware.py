# Copyright (C) 2026 Mohammadhossein Borazjani
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Middleware for the Bandeh app: logging + timing, CORS, security headers, rate limiting, CSRF.

Why middleware lives here (and not in the routes): a middleware runs for
EVERY request, before any route sees it. That is the right place for
cross-cutting work — logging, CORS, security headers, rate limiting — because
no route can forget to do it.

Starlette runs middleware in the REVERSE order they are added: the last
middleware added is the outermost one, so it runs first on the way in and
last on the way out. ``register_middleware`` adds them so the execution
order is: logging -> CORS -> security headers -> rate limiting -> route.
"""

from __future__ import annotations

import hmac
import logging
import os
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.middleware.cors import CORSMiddleware

# One logger for access lines, so tests and operators can find them in one place.
logger = logging.getLogger("bandeh.access")

# Default allowed origins for local development. The shop frontend is
# same-origin (Jinja pages served by this app), so CORS mainly matters for
# the future API door and local frontends on another port. Override with a
# comma-separated list in the BANDEH_CORS_ORIGINS environment variable.
_DEFAULT_ORIGINS = "http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000"


def get_cors_origins() -> list[str]:
    """Return the allowed CORS origins from the environment (or the dev default)."""
    raw = os.environ.get("BANDEH_CORS_ORIGINS", _DEFAULT_ORIGINS)
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


# Content-Security-Policy: Tailwind is compiled locally to /static/css/tailwind.css.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net https://unpkg.com 'unsafe-inline'; "
    "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)

SECURITY_HEADERS: dict[str, str] = {
    # Stop the browser from guessing a file's type (blocks MIME-sniffing attacks).
    "X-Content-Type-Options": "nosniff",
    # Never let the shop load inside another site's <iframe> (blocks clickjacking).
    "X-Frame-Options": "DENY",
    # Tell the browser which origins may frame us (same as X-Frame-Options, modern form).
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    # Only send the origin (not the full URL) when leaving the site.
    "Referrer-Policy": "strict-origin-when-cross-origin",
    # Browsers only honour this over HTTPS; harmless on plain HTTP dev.
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}


class RateLimiter:
    """Sliding-window in-memory rate limiter per client IP for public API routes."""

    def __init__(
        self,
        default_limit: int = 120,
        default_window: float = 60.0,
        route_limits: dict[str, tuple[int, float]] | None = None,
    ) -> None:
        self.default_limit = default_limit
        self.default_window = default_window
        self.route_limits = route_limits or {
            "/auth/otp": (10, 60.0),
            "/auth/verify": (20, 60.0),
        }
        self._requests: dict[str, list[float]] = {}

    def get_client_ip(self, request: Request) -> str:
        """Extract client IP address respecting X-Forwarded-For."""
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        if request.client:
            return request.client.host
        return "127.0.0.1"

    def is_rate_limited_route(self, path: str) -> bool:
        """Only public API routes are throttled; skip assets, health, and metadata."""
        if (
            path.startswith("/static")
            or path == "/health"
            or path == "/robots.txt"
            or path == "/sitemap.xml"
            or path == "/favicon.ico"
        ):
            return False
        return any(
            path.startswith(prefix)
            for prefix in (
                "/auth/otp",
                "/auth/verify",
                "/auth/refresh",
                "/orders",
                "/checkout",
                "/payments",
                "/products",
                "/categories",
                "/search",
            )
        )

    def check(self, request: Request) -> tuple[bool, int, float]:
        """Check if request is allowed. Returns (allowed, limit, retry_after)."""
        path = request.url.path
        if not self.is_rate_limited_route(path):
            return True, self.default_limit, 0.0

        limit = self.default_limit
        window = self.default_window
        matched_prefix = "general"
        for prefix, (r_limit, r_window) in self.route_limits.items():
            if path.startswith(prefix):
                limit = r_limit
                window = r_window
                matched_prefix = prefix
                break

        ip = self.get_client_ip(request)
        key = f"{ip}:{matched_prefix}"
        now = time.monotonic()
        cutoff = now - window

        history = self._requests.get(key, [])
        history = [ts for ts in history if ts > cutoff]

        if len(history) >= limit:
            oldest = history[0]
            retry_after = max(1.0, window - (now - oldest))
            self._requests[key] = history
            return False, limit, retry_after

        history.append(now)
        self._requests[key] = history
        return True, limit, 0.0

    def reset(self) -> None:
        """Clear all recorded request history (useful for tests)."""
        self._requests.clear()


default_rate_limiter = RateLimiter()


async def logging_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Log one line per request (method, path, status, milliseconds).

    Only the method, path, status and duration are logged — never headers,
    cookies or bodies, because those can carry secrets.
    """
    started = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - started) * 1000
    # The header lets clients (and tests) see the timing without reading logs.
    response.headers["X-Process-Time"] = f"{duration_ms:.3f}"
    logger.info(
        "%s %s -> %s in %.1fms",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


async def security_headers_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Attach the security headers to every response."""
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    # One URL returns two different bodies: the full page for a direct
    # load and the fragment for an HTMX swap (see core/templates.py).
    # Without this, a browser that cached the full page may serve it
    # for a later HTMX request — and HTMX would swap a second header
    # (and footer) into <main>. Vary keeps the two variants in
    # separate cache entries. (CORS appends Origin to Vary afterwards.)
    content_type = response.headers.get("content-type", "")
    if content_type.startswith(("text/html", "application/json")):
        vary = response.headers.get("vary", "")
        parts = [part.strip() for part in vary.split(",") if part.strip()]
        if "HX-Request" not in parts:
            parts.append("HX-Request")
            response.headers["Vary"] = ", ".join(parts)
    return response


async def rate_limit_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Throttle requests to public API routes, returning 429 when limits are breached."""
    if os.environ.get("BANDEH_RATE_LIMIT_ENABLED", "1") != "0":
        allowed, limit, retry_after = default_rate_limiter.check(request)
        if not allowed:
            detail_msg = "تعداد درخواست‌ها بیش از حد مجاز است. لطفاً کمی بعد دوباره تلاش کنید."
            content = f'{{"detail":"{detail_msg}"}}'.encode()
            response = Response(
                content=content,
                status_code=429,
                media_type="application/json",
                headers={
                    "Retry-After": str(int(retry_after)),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
            for k, v in SECURITY_HEADERS.items():
                response.headers[k] = v
            return response

    return await call_next(request)


# Callers that authenticate with a header, not cookies, cannot be
# forged cross-site (a foreign page cannot set those headers without a
# CORS preflight this app never approves): MCP and the agent protocols
# use a Bearer token, Directus Flow webhooks use a shared secret.
_CSRF_EXEMPT_PREFIXES = ("/acp/", "/ucp/", "/internal/")
_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def csrf_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Double-submit CSRF protection for cookie-authenticated writes.

    The session cookie is ambient authority: the browser attaches it
    to requests a foreign site triggers, too. SameSite=Lax already
    stops cross-site POST cookies; this token check is the complete
    defense. Every response carries a signed ``bandeh_csrf`` cookie
    (minted here when missing or invalid, exposed to templates as
    ``csrf_token``), and a state-changing request that carries the
    session or refresh cookie must echo the token back in the
    ``X-CSRF-Token`` header (HTMX/fetch) or the ``csrf_token`` form
    field (plain forms). Requests without ambient cookies (login,
    Bearer APIs, webhooks) have nothing to forge and pass through.
    """
    from core.security import (
        CSRF_COOKIE_NAME,
        new_csrf_token,
        set_csrf_cookie,
        verify_csrf_token,
    )

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    minted = not verify_csrf_token(cookie_token)
    if minted:
        cookie_token = new_csrf_token()
    request.state.csrf_token = cookie_token

    response = await _csrf_guard(request, call_next, cookie_token)
    if minted:
        set_csrf_cookie(response, cookie_token)
    return response


async def _csrf_guard(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
    cookie_token: str,
) -> Response:
    from core.security import (
        CSRF_FORM_FIELD,
        CSRF_HEADER_NAME,
        REFRESH_COOKIE_NAME,
        SESSION_COOKIE_NAME,
    )

    if request.method in _CSRF_SAFE_METHODS:
        return await call_next(request)
    path = request.url.path
    if path == "/mcp" or path.startswith(_CSRF_EXEMPT_PREFIXES):
        return await call_next(request)
    if "authorization" in request.headers:
        return await call_next(request)
    if not (
        request.cookies.get(SESSION_COOKIE_NAME)
        or request.cookies.get(REFRESH_COOKIE_NAME)
    ):
        return await call_next(request)

    submitted = request.headers.get(CSRF_HEADER_NAME)
    if not submitted:
        content_type = request.headers.get("content-type", "")
        if content_type.startswith(
            ("application/x-www-form-urlencoded", "multipart/form-data")
        ):
            form = await request.form()
            value = form.get(CSRF_FORM_FIELD)
            submitted = value if isinstance(value, str) else None

    if not submitted or not hmac.compare_digest(submitted, cookie_token):
        detail_msg = "درخواست نامعتبر است. صفحه را تازه‌سازی کنید و دوباره تلاش کنید."
        response = Response(
            content=f'{{"detail":"{detail_msg}"}}'.encode(),
            status_code=403,
            media_type="application/json",
        )
        for k, v in SECURITY_HEADERS.items():
            response.headers[k] = v
        return response

    return await call_next(request)


def register_middleware(app: FastAPI) -> None:
    """Register all middleware on the app, in the right order.

    Starlette executes middleware in reverse add order, so add them
    innermost-first: CSRF, site content, rate limiter, security
    headers, CORS, then logging. The execution order becomes
    logging -> CORS -> security headers -> rate limiter ->
    site content -> CSRF -> route.
    """
    app.middleware("http")(csrf_middleware)
    app.middleware("http")(site_content_middleware)
    app.middleware("http")(rate_limit_middleware)
    app.middleware("http")(security_headers_middleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.middleware("http")(logging_middleware)


# Paths that never render a shop page: skip the site-content fetch.
_SITE_CONTENT_SKIP_PREFIXES = (
    "/api",
    "/acp",
    "/ucp",
    "/mcp",
    "/static",
    "/uploads",
    "/.well-known",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
)


async def site_content_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Attach the CMS site content to the request, for page renders only.

    The shared header and footer (site title/logo, trust seals, legal
    links) and the landing trust boxes all come from Directus now, so
    every page request carries that content on ``request.state.site``.
    The fetch is cached 60 seconds and any failure falls back to the
    hardcoded defaults, so a slow or dead CMS never breaks a page —
    and API routes skip the fetch entirely.
    """
    path = request.url.path
    if request.method in ("GET", "HEAD") and not path.startswith(
        _SITE_CONTENT_SKIP_PREFIXES
    ):
        http_client = getattr(request.app.state, "http_client", None)
        if http_client is not None:
            try:
                from core.cache import get_cache
                from integrations.directus_client import (
                    FALLBACK_SITE_CONTENT,
                    DirectusClient,
                )

                cache = await get_cache()
                client = DirectusClient(http_client, cache=cache)
                request.state.site = await client.get_site_content()
            except Exception as exc:  # noqa: BLE001 - a page must never fail here
                logger.warning(
                    "Site content fetch failed, using fallback: %s", exc
                )
                from integrations.directus_client import FALLBACK_SITE_CONTENT

                request.state.site = FALLBACK_SITE_CONTENT
    return await call_next(request)


__all__ = [
    "CONTENT_SECURITY_POLICY",
    "RateLimiter",
    "SECURITY_HEADERS",
    "csrf_middleware",
    "default_rate_limiter",
    "get_cors_origins",
    "logging_middleware",
    "rate_limit_middleware",
    "register_middleware",
    "security_headers_middleware",
    "site_content_middleware",
]
