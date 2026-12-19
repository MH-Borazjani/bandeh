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
"""Shared CSRF bootstrap for tests that POST with a session cookie.

A real browser first GETs a page (server sets the bandeh_csrf cookie)
and then echoes the token in the X-CSRF-Token header. Tests that mint
a session cookie directly skip the GET, so they install the same
cookie+header pair here. Call again after any client.cookies.clear().
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


from core.security import CSRF_COOKIE_NAME, new_csrf_token


def install_csrf(client: object) -> str:
    """Give a TestClient a valid CSRF cookie and matching header."""
    token = new_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, token)  # ty: ignore[missing-attribute]
    client.headers["X-CSRF-Token"] = token  # ty: ignore[missing-attribute]
    return token
