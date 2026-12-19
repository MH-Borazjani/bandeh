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
"""Self-check for the session signing-secret loader. Run from repo root:

    python -m unittest tests.check_security_config

The loader must fail closed: if settings cannot load and no real
SECRET_KEY is in the environment, startup raises instead of signing
sessions with a known/public fallback key (code review 2026-12-14).
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app" / "e-commerce"))

from core.security import _load_security_config


def _broken_settings_module() -> types.ModuleType:
    """An env_settings stand-in whose get_settings() always raises."""
    module = types.ModuleType("env_settings")

    def get_settings() -> None:
        raise RuntimeError("settings unavailable in test")

    module.get_settings = get_settings  # ty: ignore[missing-attribute]
    return module


class SecurityConfigTest(unittest.TestCase):
    def _load_with_env(self, env: dict[str, str]) -> tuple[str, bool]:
        with (
            mock.patch.dict(sys.modules, {"env_settings": _broken_settings_module()}),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            return _load_security_config()

    def test_missing_secret_refuses_to_start(self) -> None:
        with self.assertRaises(RuntimeError):
            self._load_with_env({})

    def test_short_secret_refuses_to_start(self) -> None:
        with self.assertRaises(RuntimeError):
            self._load_with_env({"SECRET_KEY": "too-short"})

    def test_real_env_secret_is_accepted(self) -> None:
        secret = "x" * 32
        key, _cookie_secure = self._load_with_env({"SECRET_KEY": secret})
        self.assertEqual(key, secret)


if __name__ == "__main__":
    unittest.main()
