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
"""Hermetic test environment: never read the developer's real .env.

Tests must give the same result on a laptop with a filled-in .env and
in CI with no .env at all. Call ``install_test_env()`` before importing
any app module (importing them may read settings at import time).
"""

from __future__ import annotations

import os

TEST_SECRET_KEY = "dummy-secret-key-for-tests-12345678"

# Real-provider credentials that must never leak into tests: without
# them the SMS client takes its documented dev fallback.
_UNSET_KEYS = (
    "MELI_SMS_USERNAME",
    "MELI_SMS_API_KEY",
    "MELI_SMS_FROM",
    "MELI_SMS_OWNER_PHONE",
    "MELI_SMS_OTP_BODY_ID",
    "MELI_SMS_ORDER_BODY_ID",
    "MELI_SMS_TRACKING_BODY_ID",
    "MELI_SMS_OWNER_BODY_ID",
)

_DEFAULT_VALUES = {
    "ENVIRONMENT": "development",
    "DEBUG": "false",
    "SECRET_KEY": TEST_SECRET_KEY,
    "POSTGRES_USER": "test",
    "POSTGRES_PASSWORD": "test",
    "POSTGRES_HOST": "localhost",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "test",
    # Never talk to a developer's local Redis during tests.
    "REDIS_URL": "redis://127.0.0.1:1/0",
}


def install_test_env() -> None:
    """Pin the process to a safe, predictable test configuration."""
    # Disable .env loading regardless of what BANDEH_ENV_FILE was set to.
    os.environ["BANDEH_ENV_FILE"] = ""
    for key, value in _DEFAULT_VALUES.items():
        os.environ[key] = value
    for key in _UNSET_KEYS:
        os.environ.pop(key, None)

    # If env_settings was somehow imported first, make sure the cached
    # Settings object (and its static env_file) forgets the real .env.
    try:
        import env_settings
    except Exception:  # noqa: BLE001 - app not on sys.path in this process
        return
    env_settings.Settings.model_config["env_file"] = None
    env_settings.get_settings.cache_clear()
