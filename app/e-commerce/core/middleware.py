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
import ipaddress
import logging
import os
import secrets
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


# Content-Security-Policy: Tailwind and htmx are served locally from
# /static (no third-party script CDN), and every script is an external
# file under /static/js. Inline styles are still used by the design
# system's <style> block and a few style="" attributes, so style-src
# keeps 'unsafe-inline'; scripts never get it.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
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


# Reverse proxies whose X-Forwarded-For header may be believed by
# default: loopback and private ranges. compose.prod.yaml only exposes
# Caddy and keeps the web container on an internal Docker network, so
# the direct peer is Caddy's private address. Override with
# BANDEH_TRUSTED_PROXIES (comma-separated IPs/CIDRs, or "none").
_DEFAULT_TRUSTED_PROXIES: tuple[
    ipaddress.IPv4Network | ipaddress.IPv6Network, ...
] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


def _trusted_proxy_networks() -> tuple[
    ipaddress.IPv4Network | ipaddress.IPv6Network, ...
]:
    """Return the networks allowed to supply X-Forwarded-For."""
    raw = os.environ.get("BANDEH_TRUSTED_PROXIES")
    if raw is None:
        return _DEFAULT_TRUSTED_PROXIES
    if raw.strip().lower() in ("", "none"):
        return ()
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            networks.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid BANDEH_TRUSTED_PROXIES entry: %r", part)
    return tuple(networks)


class RateLimiter:
    """Sliding-window in-memory rate limiter per client IP for public API routes."""

    def __init__(
        self,
        default_limit: int = 120,
        default_window: float = 60.0,
        route_limits: dict[str, tuple[int, float]] | None = None,
        max_tracked_keys: int = 10_000,
    ) -> None:
        self.default_limit = default_limit
        self.default_window = default_window
        self.route_limits = route_limits or {
            "/auth/otp": (10, 60.0),
            "/auth/verify": (20, 60.0),
        }
        self.max_tracked_keys = max_tracked_keys
        self._requests: dict[str, list[float]] = {}

    @staticmethod
    def _is_trusted_proxy(host: str) -> bool:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        return any(ip in net for net in _trusted_proxy_networks())

    def get_client_ip(self, request: Request) -> str:
        """Extract the client IP, trusting X-Forwarded-For only from proxies.

        A direct client can send any X-Forwarded-For value it likes;
        reading it unconditionally let an attacker rotate fake IPs to
        dodge the limiter and grow the in-memory table without bound.
        """
        peer = request.client.host if request.client else "127.0.0.1"
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded and self._is_trusted_proxy(peer):
            for candidate in forwarded.split(","):
                candidate = candidate.strip()
                if not candidate:
                    continue
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    continue
                return candidate
        return peer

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

    def _route_limit(self, path: str) -> tuple[int, float, str]:
        """Return (limit, window, matched_prefix) for a request path."""
        limit = self.default_limit
        window = self.default_window
        matched_prefix = "general"
        for prefix, (r_limit, r_window) in self.route_limits.items():
            if path.startswith(prefix):
                limit = r_limit
                window = r_window
                matched_prefix = prefix
                break
        return limit, window, matched_prefix

    def check(self, request: Request) -> tuple[bool, int, float]:
        """Check if request is allowed. Returns (allowed, limit, retry_after)."""
        path = request.url.path
        if not self.is_rate_limited_route(path):
            return True, self.default_limit, 0.0

        limit, window, matched_prefix = self._route_limit(path)

        ip = self.get_client_ip(request)
        key = f"{ip}:{matched_prefix}"
        now = time.monotonic()
        cutoff = now - window

        if key not in self._requests and len(self._requests) >= self.max_tracked_keys:
            self._prune_stale(now)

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

    async def check_async(self, request: Request) -> tuple[bool, int, float]:
        """Shared sliding-window check through Redis, memory as fallback.

        Multiple web workers must enforce one limit per client, not one
        limit per worker. When Redis is reachable the window is a sorted
        set keyed by client IP; when it is not, the in-process ``check``
        runs unchanged.
        """
        path = request.url.path
        if not self.is_rate_limited_route(path):
            return True, self.default_limit, 0.0

        limit, window, matched_prefix = self._route_limit(path)
        from core import cache as cache_module

        try:
            redis = await cache_module.get_redis_client()
        except Exception as exc:  # noqa: BLE001 - fall back to memory
            logger.warning("Redis rate limiter unavailable (%s); memory fallback", exc)
            redis = None
        if redis is None:
            return self.check(request)

        ip = self.get_client_ip(request)
        key = f"bandeh:ratelimit:{ip}:{matched_prefix}"
        now = time.time()
        member = f"{now:.6f}:{secrets.token_hex(4)}"
        try:
            await redis.zremrangebyscore(key, "-inf", now - window)
            count = await redis.zcard(key)
            if count >= limit:
                oldest = await redis.zrange(key, 0, 0, withscores=True)
                oldest_ts = float(oldest[0][1]) if oldest else now
                retry_after = max(1.0, window - (now - oldest_ts))
                return False, limit, retry_after
            await redis.zadd(key, {member: now})
            await redis.expire(key, max(1, int(window) + 1))
            return True, limit, 0.0
        except Exception as exc:  # noqa: BLE001 - Redis error -> memory limiter
            logger.warning(
                "Redis rate limiter failed (%s); using in-memory limiter",
                type(exc).__name__,
            )
            return self.check(request)

    def _prune_stale(self, now: float) -> None:
        """Drop expired keys (and evict oldest if still at the cap).

        Without a bound the per-IP dict grows forever as clients cycle
        through addresses, which is an easy memory-exhaustion vector.
        """
        max_window = max(
            [self.default_window, *(window for _, window in self.route_limits.values())]
        )
        threshold = now - max_window
        stale = [
            key
            for key, timestamps in self._requests.items()
            if not timestamps or max(timestamps) <= threshold
        ]
        for key in stale:
            self._requests.pop(key, None)
        if len(self._requests) >= self.max_tracked_keys:
            ordered = sorted(
                self._requests.items(),
                key=lambda item: max(item[1]) if item[1] else float("-inf"),
            )
            overflow = len(self._requests) - self.max_tracked_keys + 1
            for key, _timestamps in ordered[:overflow]:
                self._requests.pop(key, None)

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
        allowed, limit, retry_after = await default_rate_limiter.check_async(request)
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
    minted = False
    if not cookie_token or not verify_csrf_token(cookie_token):
        cookie_token = new_csrf_token()
        minted = True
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
