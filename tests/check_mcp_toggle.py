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
"""Runnable self-check for the MCP on/off switch. Run from repo root:

    python tests/check_mcp_toggle.py

Architecture: ALL logic lives in this code; Directus is only the
shell. The switch is ``site_settings.mcp_enabled`` in Directus
(per-site). When it is False, the MCP box, the /mcp-guide page and
the /mcp endpoint all disappear; the sitemap drops /mcp-guide too.
When it is True (or the field is missing/NULL), everything works.
Covers: the landing box shown/hidden, /mcp-guide 200/404, /mcp
endpoint 404 when off (and NOT 404 when on), sitemap with/without
/mcp-guide, and the default-on rule when the field is absent.

In-memory SQLite + httpx MockTransport (no live Directus, no live
Postgres). The Directus mock serves one site_settings row whose
``mcp_enabled`` the test flips.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import asyncio
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app" / "e-commerce"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.cache import reset_cache_for_tests
from db.base import Base
from db.session import get_db
from main import app

MCP_BOX_MARKER = "کپی لینک اتصال"


def _settings_row(mcp_enabled: bool | None) -> dict:
    """One site_settings row; mcp_enabled None means the field is absent."""
    row: dict = {
        "id": 1,
        "site_title": "فروشگاه تست",
        "site_tagline": "شعار تست",
        "hero_title": "تیتر تست",
        "hero_subtitle": "زیرتیتر تست",
        "title_suffix": "",
        "logo": None,
        "sells_used": False,
        "mcp_title": "هوش مصنوعی‌ات را وصل کن",
        "mcp_text": "خرید با یک سوال",
        "mcp_url": "https://example.test/mcp",
        "mcp_chatgpt_url": "https://chatgpt.com/plugins",
        "mcp_gemini_url": "https://gemini.google.com/customize/connectors",
        "mcp_guide_intro": "راهنما",
        "instagram_title": "اینستاگرام",
        "instagram_text": "ما را دنبال کنید",
        "instagram_url": "https://instagram.com/test",
    }
    if mcp_enabled is not None:
        row["mcp_enabled"] = mcp_enabled
    return row


def _make_client(mcp_enabled: bool | None) -> tuple[TestClient, httpx.AsyncClient]:
    """A TestClient + a mock Directus HTTP client.

    The mock client is returned (not installed yet): the app lifespan
    overwrites ``app.state.http_client`` when the TestClient is
    entered, so the caller installs the mock AFTER entering the
    context. The cache is reset first so a previous scenario's cached
    site or landing content cannot leak into this one.
    """
    reset_cache_for_tests()
    settings = _settings_row(mcp_enabled)
    collections: dict[str, list[dict]] = {
        "categories": [],
        "products": [],
        "site_settings": [settings],
        "trust_badges": [],
        "legal_pages": [],
        "certification_badges": [],
        "mcp_guide_sections": [
            {
                "slug": "claude",
                "ai_name": "Claude",
                "title": "Claude",
                "support_note": "",
                "body": "<p>راهنما</p>",
                "supported": True,
                "sort": 1,
                "is_active": True,
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        parsed = urlparse(str(request.url))
        parts = [p for p in parsed.path.split("/") if p]
        query = parse_qs(parsed.query)
        if len(parts) == 2 and parts[0] == "items" and parts[1] in collections:
            rows = list(collections[parts[1]])
            if query.get("filter[is_active][_eq]") == ["true"]:
                rows = [r for r in rows if r.get("is_active") is True]
            return httpx.Response(200, json={"data": rows})
        return httpx.Response(404, json={"errors": [{"message": "not found"}]})

    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TestClient(app), app.state.http_client


async def main_async() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def test_get_db():
        async with Session() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = test_get_db
    try:
        # 1. MCP on: box shown, guide 200, /mcp not 404, sitemap lists it.
        # Enter the client so the app lifespan starts the MCP SDK
        # session manager (a bare /mcp POST needs it), then install
        # the mock Directus client (the lifespan overwrites it).
        test_client, mock_http = _make_client(True)
        with test_client as client:
            app.state.http_client = mock_http
            resp = client.get("/")
            assert resp.status_code == 200, resp.status_code
            assert MCP_BOX_MARKER in resp.text, "MCP box missing when on"
            resp = client.get("/mcp-guide")
            assert resp.status_code == 200, resp.status_code
            resp = client.post("/mcp", json={})
            assert resp.status_code != 404, resp.status_code
            resp = client.get("/sitemap.xml")
            assert resp.status_code == 200, resp.status_code
            assert "/mcp-guide" in resp.text, "sitemap must list /mcp-guide when on"
        print("   [OK] MCP on: box shown, guide 200, /mcp live, sitemap lists it")

        # 2. MCP off: box hidden, guide 404, /mcp 404, sitemap drops it.
        test_client, mock_http = _make_client(False)
        with test_client as client:
            app.state.http_client = mock_http
            resp = client.get("/")
            assert resp.status_code == 200, resp.status_code
            assert MCP_BOX_MARKER not in resp.text, "MCP box shown when off"
            resp = client.get("/mcp-guide")
            assert resp.status_code == 404, resp.status_code
            resp = client.post("/mcp", json={})
            assert resp.status_code == 404, resp.status_code
            assert resp.json().get("detail") == "MCP is disabled on this site", resp.json()
            resp = client.get("/sitemap.xml")
            assert resp.status_code == 200, resp.status_code
            assert "/mcp-guide" not in resp.text, "sitemap must drop /mcp-guide when off"
        print("   [OK] MCP off: box hidden, guide 404, /mcp 404, sitemap drops it")

        # 3. Field absent (NULL): default on — nothing breaks.
        test_client, mock_http = _make_client(None)
        with test_client as client:
            app.state.http_client = mock_http
            resp = client.get("/")
            assert resp.status_code == 200, resp.status_code
            assert MCP_BOX_MARKER in resp.text, "MCP box missing when field absent"
            resp = client.get("/mcp-guide")
            assert resp.status_code == 200, resp.status_code
            resp = client.post("/mcp", json={})
            assert resp.status_code != 404, resp.status_code
        print("   [OK] field absent: MCP stays on (default)")

        # 4. Directus down: fail CLOSED — MCP hidden everywhere.
        reset_cache_for_tests()

        def down_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("directus down", request=request)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(down_handler)
        ) as mock_down:
            with TestClient(app) as client:
                app.state.http_client = mock_down
                resp = client.get("/")
                assert resp.status_code == 200, resp.status_code
                assert MCP_BOX_MARKER not in resp.text, (
                    "MCP box shown while toggle is unreadable"
                )
                resp = client.get("/mcp-guide")
                assert resp.status_code == 404, resp.status_code
                resp = client.post("/mcp", json={})
                assert resp.status_code == 404, resp.status_code
                assert (
                    resp.json().get("detail") == "MCP is disabled on this site"
                ), resp.json()
                resp = client.get("/sitemap.xml")
                assert resp.status_code == 200, resp.status_code
                assert "/mcp-guide" not in resp.text, (
                    "sitemap must drop /mcp-guide while toggle is unreadable"
                )
        print("   [OK] Directus down: MCP fails closed (hidden everywhere)")
    finally:
        app.dependency_overrides.pop(get_db, None)

    print("ALL MCP-TOGGLE CHECKS PASSED")


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
