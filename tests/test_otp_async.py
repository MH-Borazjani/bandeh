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
"""Regression tests for the async OTP path and keyed OTP hashing."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import hashlib
import sys
import unittest
from pathlib import Path
from unittest import mock

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

E_COMMERCE_DIR = Path(__file__).resolve().parent.parent / "app" / "e-commerce"
if str(E_COMMERCE_DIR) not in sys.path:
    sys.path.insert(0, str(E_COMMERCE_DIR))

from db.base import Base
from db.models.sms_log import SmsLog
from services import auth_service
from services.auth_service import (
    _otp_records,
    request_otp_async,
    reset_auth_state,
    verify_otp,
)


class AsyncOtpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset_auth_state()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        reset_auth_state()

    async def test_async_request_logs_sms_and_uses_keyed_hash(self) -> None:
        phone = "09123456701"
        async with self.Session() as s:
            result_phone = await request_otp_async(s, phone)
        self.assertEqual(result_phone, phone)

        async with self.Session() as s:
            rows = (await s.execute(select(SmsLog))).scalars().all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].phone, phone)
        code = rows[0].text
        record = _otp_records[phone]
        self.assertNotEqual(
            record.code_hash,
            hashlib.sha256(code.encode()).hexdigest(),
            "OTP must not be hashed with bare SHA-256",
        )
        self.assertEqual(len(record.code_hash), 64)
        self.assertTrue(verify_otp(phone, code))

    async def test_failed_send_clears_code_and_cooldown(self) -> None:
        phone = "09123456702"
        async with self.Session() as s:
            with mock.patch.object(
                auth_service,
                "send_otp_sms",
                side_effect=RuntimeError("provider down"),
            ):
                with self.assertRaises(RuntimeError):
                    await request_otp_async(s, phone)
            self.assertNotIn(phone, _otp_records)
            # Cooldown was rolled back too: an immediate retry succeeds.
            self.assertEqual(await request_otp_async(s, phone), phone)
            self.assertIn(phone, _otp_records)


if __name__ == "__main__":
    unittest.main()
