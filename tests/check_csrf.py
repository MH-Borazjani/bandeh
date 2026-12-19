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
"""Runnable self-check for CSRF double-submit protection. Run from repo root:

    python tests/check_csrf.py

In-memory SQLite only. Covers: token cookie minted on GET, forged
POST (session cookie, no/wrong token) blocked with 403, valid token
via header and via form field accepted, pre-auth and Bearer and
webhook requests not blocked, unsigned planted cookie rejected.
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app" / "e-commerce"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import Response
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.security import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_session,
    verify_csrf_token,
)
from db.base import Base
from db.models.user import User, UserRole
from db.session import get_db
from main import app
from services.session_service import create_database_session


def cookie_value(response: object, name: str) -> str:
    headers = response.headers  # ty: ignore[missing-attribute]
    getlist = getattr(headers, "getlist", None) or getattr(headers, "get_list", None)
    for header in getlist("set-cookie"):  # ty: ignore[call-non-callable]
        if header.startswith(name + "="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(f"cookie {name} was not set")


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
    client = TestClient(app)

    async with Session() as s:
        user = User(phone="09123333333", role=UserRole.CUSTOMER, is_active=True)
        s.add(user)
        await s.commit()
        await s.refresh(user)

    async def mint_session_cookie() -> str:
        async with Session() as s:
            record = await create_database_session(s, user)
            await s.commit()
            token = record.session_token
        resp = Response()
        create_session(resp, user.phone, session_token=token)
        return cookie_value(resp, SESSION_COOKIE_NAME)

    # --- GET mints a valid signed CSRF cookie ---------------------------
    resp = client.get("/health")
    csrf = cookie_value(resp, CSRF_COOKIE_NAME)
    assert verify_csrf_token(csrf), "minted CSRF cookie must verify"
    print("   [OK] GET sets a valid signed bandeh_csrf cookie")

    session_cookie = await mint_session_cookie()
    auth_cookies = {SESSION_COOKIE_NAME: session_cookie, CSRF_COOKIE_NAME: csrf}

    # --- Forged POST: session cookie, no token -> 403 -------------------
    resp = client.post(
        "/auth/logout", cookies=auth_cookies, follow_redirects=False
    )
    assert resp.status_code == 403, resp.status_code
    print("   [OK] POST with session cookie and no token -> 403")

    # --- Wrong token -> 403 ---------------------------------------------
    resp = client.post(
        "/auth/logout",
        cookies=auth_cookies,
        headers={"X-CSRF-Token": "forged-token-value"},
        follow_redirects=False,
    )
    assert resp.status_code == 403, resp.status_code
    print("   [OK] POST with wrong token -> 403")

    # --- Planted unsigned cookie + matching header -> 403 ---------------
    planted = {SESSION_COOKIE_NAME: session_cookie, CSRF_COOKIE_NAME: "planted"}
    resp = client.post(
        "/auth/logout",
        cookies=planted,
        headers={"X-CSRF-Token": "planted"},
        follow_redirects=False,
    )
    assert resp.status_code == 403, resp.status_code
    print("   [OK] unsigned planted cookie pair -> 403")

    # --- Bearer header present -> not CSRF-blocked -----------------------
    resp = client.post(
        "/auth/logout",
        cookies=auth_cookies,
        headers={"Authorization": "Bearer gbpat_test"},
        follow_redirects=False,
    )
    assert resp.status_code != 403, resp.status_code
    print("   [OK] Bearer-authenticated POST is not CSRF-blocked")

    # --- Pre-auth POST (no session cookie) -> not CSRF-blocked ----------
    resp = client.post(
        "/auth/otp/request",
        data={"phone": "09123333333"},
        follow_redirects=False,
    )
    assert resp.status_code != 403, resp.status_code
    print("   [OK] pre-auth OTP request is not CSRF-blocked")

    # --- Webhook path exempt (flow secret decides, not CSRF) ------------
    resp = client.post(
        "/internal/directus/search/reindex",
        cookies=auth_cookies,
        follow_redirects=False,
    )
    assert resp.status_code in (401, 503), resp.status_code
    print("   [OK] /internal webhook exempt from CSRF, secret still required")

    # --- Valid token via form field -> accepted -------------------------
    session_cookie = await mint_session_cookie()
    resp = client.post(
        "/auth/logout",
        cookies={SESSION_COOKIE_NAME: session_cookie, CSRF_COOKIE_NAME: csrf},
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.status_code
    print("   [OK] POST with valid form-field token -> accepted")

    # --- Valid token via header -> accepted -----------------------------
    session_cookie = await mint_session_cookie()
    resp = client.post(
        "/auth/logout",
        cookies={SESSION_COOKIE_NAME: session_cookie, CSRF_COOKIE_NAME: csrf},
        headers={"X-CSRF-Token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.status_code
    print("   [OK] POST with valid header token -> accepted")

    print("All CSRF checks passed.")


if __name__ == "__main__":
    asyncio.run(main_async())
