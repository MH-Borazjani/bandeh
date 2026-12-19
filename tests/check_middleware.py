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
"""Runnable self-check for core/middleware.py. Run from repo root:

    python tests/check_middleware.py

No server, no database: TestClient drives the real app in-process.
"""

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import logging
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app" / "e-commerce"))

from fastapi.testclient import TestClient

from main import app


class _ListHandler(logging.Handler):
    """A logging handler that stores formatted lines in a list."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def main() -> None:
    client = TestClient(app)

    # 1. Security headers are on every response, including the health check.
    r = client.get("/health")
    assert r.status_code == 200, r.status_code
    assert r.headers["X-Content-Type-Options"] == "nosniff", r.headers
    assert r.headers["X-Frame-Options"] == "DENY", r.headers
    assert "Content-Security-Policy" in r.headers, r.headers
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]

    # 2. Timing: the X-Process-Time header is present and parses as a number.
    process_time = float(r.headers["X-Process-Time"])
    assert process_time >= 0, r.headers["X-Process-Time"]

    # 3. The access logger wrote one line for the request above.
    logger = logging.getLogger("bandeh.access")
    handler = _ListHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        client.get("/health")
    finally:
        logger.removeHandler(handler)
    assert len(handler.lines) == 1, handler.lines
    assert "GET /health -> 200" in handler.lines[0], handler.lines
    assert "ms" in handler.lines[0], handler.lines

    # 4. CORS preflight from an allowed origin is answered by the CORS layer.
    r = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r.status_code == 200, r.status_code
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000", r.headers

    # 5. A normal cross-origin GET gets the allow-origin header back.
    r = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 200, r.status_code
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000", r.headers

    # 6. An origin that is NOT allowed gets no allow-origin header.
    r = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 200, r.status_code
    assert "access-control-allow-origin" not in r.headers, r.headers

    # 7. CSP: scripts only from 'self' (local htmx, no inline scripts).
    page = client.get("/")
    assert page.status_code == 200, page.status_code
    csp = page.headers["Content-Security-Policy"]
    directives = {
        part.strip().split(" ", 1)[0]: (
            part.strip().split(" ", 1)[1] if " " in part.strip() else ""
        )
        for part in csp.split(";")
        if part.strip()
    }
    assert directives["script-src"] == "'self'", directives["script-src"]
    assert "unpkg" not in csp and "jsdelivr" not in csp, csp
    assert "/static/js/htmx.min.js" in page.text, "local htmx not referenced"
    assert "unpkg" not in page.text, "CDN script still in landing page"
    assert "onclick=" not in page.text, "inline handler still in landing page"
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", page.text), (
        "inline script still in landing page"
    )
    for asset in (
        "/static/js/htmx.min.js",
        "/static/js/theme-init.js",
        "/static/js/pwa.js",
    ):
        asset_resp = client.get(asset)
        assert asset_resp.status_code == 200, (asset, asset_resp.status_code)
    print("   [OK] CSP is script-src 'self'; htmx and inline scripts are local")

    # 8. Rate limiter: X-Forwarded-For is trusted only from proxies and
    #    the in-memory table stays bounded.
    from core.middleware import RateLimiter

    class _FakeRequest:
        def __init__(self, path, ip, headers=None):
            self.url = type("URL", (), {"path": path})()
            self.client = type("Client", (), {"host": ip})()
            self.headers = headers or {}

    limiter = RateLimiter()
    # Direct client sending a fake header: ignored.
    assert (
        limiter.get_client_ip(
            _FakeRequest(
                "/auth/otp/request", "203.0.113.50", {"x-forwarded-for": "1.2.3.4"}
            )  # ty: ignore[invalid-argument-type]
        )
        == "203.0.113.50"
    )
    # Trusted local proxy: first valid forwarded IP is used.
    assert (
        limiter.get_client_ip(
            _FakeRequest(
                "/auth/otp/request",
                "127.0.0.1",
                {"x-forwarded-for": "1.2.3.4, 10.0.0.1"},
            )  # ty: ignore[invalid-argument-type]
        )
        == "1.2.3.4"
    )
    assert (
        limiter.get_client_ip(
            _FakeRequest(
                "/auth/otp/request", "127.0.0.1", {"x-forwarded-for": "not-an-ip"}
            )  # ty: ignore[invalid-argument-type]
        )
        == "127.0.0.1"
    )
    old_trusted = os.environ.get("BANDEH_TRUSTED_PROXIES")
    os.environ["BANDEH_TRUSTED_PROXIES"] = "none"
    try:
        assert (
            limiter.get_client_ip(
                _FakeRequest(
                    "/auth/otp/request",
                    "127.0.0.1",
                    {"x-forwarded-for": "1.2.3.4"},
                )  # ty: ignore[invalid-argument-type]
            )
            == "127.0.0.1"
        )
    finally:
        if old_trusted is None:
            os.environ.pop("BANDEH_TRUSTED_PROXIES", None)
        else:
            os.environ["BANDEH_TRUSTED_PROXIES"] = old_trusted

    bounded = RateLimiter(
        default_limit=5, default_window=60.0, route_limits={}, max_tracked_keys=3
    )
    now = time.monotonic()
    for i in range(3):
        bounded._requests[f"198.51.100.{i}:general"] = [now - 3600]
    assert bounded.check(_FakeRequest("/products", "198.51.100.99"))[0] is True  # ty: ignore[invalid-argument-type]
    assert len(bounded._requests) == 1, bounded._requests

    bounded_live = RateLimiter(
        default_limit=5, default_window=60.0, route_limits={}, max_tracked_keys=2
    )
    now = time.monotonic()
    bounded_live._requests["198.51.100.1:general"] = [now - 5]
    bounded_live._requests["198.51.100.2:general"] = [now - 2]
    assert bounded_live.check(_FakeRequest("/products", "198.51.100.3"))[0] is True  # ty: ignore[invalid-argument-type]
    assert len(bounded_live._requests) <= 2, bounded_live._requests
    assert "198.51.100.1:general" not in bounded_live._requests
    print("   [OK] rate limiter ignores spoofed XFF and bounds memory")

    print("All middleware checks passed.")


if __name__ == "__main__":
    main()
