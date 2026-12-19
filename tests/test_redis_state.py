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
"""Tests for shared Redis state (Phase 7): OTP and rate limiter.

A small in-memory fake stands in for redis.asyncio; no live Redis.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import os
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

E_COMMERCE_DIR = Path(__file__).resolve().parent.parent / "app" / "e-commerce"
if str(E_COMMERCE_DIR) not in sys.path:
    sys.path.insert(0, str(E_COMMERCE_DIR))

from core import cache as cache_module
from core.middleware import RateLimiter
from db.base import Base
from services import auth_service
from services.auth_service import (
    OtpError,
    _cooldown_key,
    _otp_records,
    _record_key,
    _requests_key,
    request_otp_async,
    reset_auth_state,
    verify_otp_async,
)
from services.scheduler import inprocess_scheduler_enabled


class FakeRedis:
    """Minimal async Redis covering the commands used by OTP + limiter."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expiry: dict[str, float] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    @staticmethod
    def _expired(name: str, expiry: dict[str, float]) -> bool:
        until = expiry.get(name)
        return until is not None and until <= time.time()

    def _drop_if_expired(self, name: str) -> None:
        if name in self.values and self._expired(name, self.expiry):
            self.values.pop(name, None)
            self.expiry.pop(name, None)
        if name in self.zsets and self._expired(name, self.expiry):
            self.zsets.pop(name, None)
            self.expiry.pop(name, None)

    async def get(self, name: str) -> str | None:
        self._check()
        self._drop_if_expired(name)
        return self.values.get(name)

    async def set(
        self,
        name: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        self._check()
        self._drop_if_expired(name)
        if nx and name in self.values:
            return None
        self.values[name] = value
        if ex is not None:
            self.expiry[name] = time.time() + ex
        return True

    async def delete(self, *names: str) -> int:
        self._check()
        removed = 0
        for name in names:
            if name in self.values:
                removed += 1
                self.values.pop(name, None)
                self.expiry.pop(name, None)
            if name in self.zsets:
                removed += 1
                self.zsets.pop(name, None)
                self.expiry.pop(name, None)
        return removed

    async def ttl(self, name: str) -> int:
        self._check()
        if name not in self.values or name not in self.expiry:
            return -1
        return max(1, int(self.expiry[name] - time.time()))

    async def zremrangebyscore(self, name: str, min_v: object, max_v: object) -> int:
        self._check()
        self._drop_if_expired(name)
        low = float("-inf") if min_v in ("-inf", "-infinity") else float(str(min_v))
        high = float("inf") if max_v in ("+inf", "inf") else float(str(max_v))
        zset = self.zsets.get(name, {})
        doomed = [m for m, s in zset.items() if low <= s <= high]
        for m in doomed:
            zset.pop(m, None)
        return len(doomed)

    async def zcard(self, name: str) -> int:
        self._check()
        self._drop_if_expired(name)
        return len(self.zsets.get(name, {}))

    async def zadd(self, name: str, mapping: dict[str, float]) -> int:
        self._check()
        self._drop_if_expired(name)
        self.zsets.setdefault(name, {}).update(mapping)
        return len(mapping)

    async def expire(self, name: str, seconds: int) -> bool:
        self._check()
        if name not in self.values and name not in self.zsets:
            return False
        self.expiry[name] = time.time() + seconds
        return True

    async def zrem(self, name: str, *members: str) -> int:
        self._check()
        zset = self.zsets.get(name, {})
        removed = 0
        for member in members:
            if member in zset:
                zset.pop(member, None)
                removed += 1
        return removed

    async def zrange(
        self, name: str, start: int, end: int, withscores: bool = False
    ) -> list:
        self._check()
        self._drop_if_expired(name)
        ordered = sorted(self.zsets.get(name, {}).items(), key=lambda item: item[1])
        sliced = ordered[start : (end + 1 if end >= 0 else end)]
        if withscores:
            return [(m, s) for m, s in sliced]
        return [m for m, _s in sliced]


class _FakeRequest:
    def __init__(self, path: str, ip: str = "198.51.100.7") -> None:
        self.url = type("URL", (), {"path": path})()
        self.client = type("Client", (), {"host": ip})()
        self.headers: dict[str, str] = {}


class RedisOtpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset_auth_state()
        self.redis = FakeRedis()
        self.patcher = mock.patch.object(
            cache_module,
            "get_redis_client",
            new=mock.AsyncMock(return_value=self.redis),
        )
        self.patcher.start()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )

    async def asyncTearDown(self) -> None:
        self.patcher.stop()
        await self.engine.dispose()
        reset_auth_state()

    async def test_otp_shared_in_redis_and_consumed_once(self) -> None:
        sent: list[tuple[str, str]] = []

        async def fake_send(_db: AsyncSession, phone: str, code: str) -> None:
            sent.append((phone, code))

        phone = "09123456011"
        with mock.patch.object(auth_service, "send_otp_sms", side_effect=fake_send):
            async with self.Session() as s:
                self.assertEqual(await request_otp_async(s, phone), phone)
                # Cooldown is enforced from Redis.
                with self.assertRaises(OtpError) as ctx:
                    await request_otp_async(s, phone)
                self.assertIn("ثانیه", str(ctx.exception))
        self.assertEqual(len(sent), 1)
        self.assertIn(_record_key(phone), self.redis.values)
        self.assertIn(_cooldown_key(phone), self.redis.values)
        self.assertEqual(len(self.redis.zsets[_requests_key(phone)]), 1)
        # The in-process store was untouched: state is in Redis.
        self.assertNotIn(phone, _otp_records)

        code = sent[0][1]
        self.assertFalse(await verify_otp_async(phone, "00000"))
        self.assertFalse(await verify_otp_async(phone, "00000"))
        self.assertTrue(await verify_otp_async(phone, code))
        self.assertFalse(await verify_otp_async(phone, code))
        self.assertNotIn(_record_key(phone), self.redis.values)

    async def test_failed_sms_rolls_back_redis_state(self) -> None:
        phone = "09123456012"
        with mock.patch.object(
            auth_service,
            "send_otp_sms",
            new=mock.AsyncMock(side_effect=RuntimeError("provider down")),
        ):
            async with self.Session() as s:
                with self.assertRaises(RuntimeError):
                    await request_otp_async(s, phone)
        self.assertNotIn(_record_key(phone), self.redis.values)
        self.assertNotIn(_cooldown_key(phone), self.redis.values)
        self.assertEqual(await self.redis.zcard(_requests_key(phone)), 0)

        # Immediate retry works (no burnt cooldown).
        with mock.patch.object(auth_service, "send_otp_sms", new=mock.AsyncMock()):
            async with self.Session() as s:
                self.assertEqual(await request_otp_async(s, phone), phone)
        self.assertIn(_record_key(phone), self.redis.values)

    async def test_max_requests_in_window_rejected(self) -> None:
        phone = "09123456013"
        with mock.patch.object(auth_service, "send_otp_sms", new=mock.AsyncMock()):
            async with self.Session() as s:
                for _ in range(3):
                    self.assertEqual(await request_otp_async(s, phone), phone)
                    # Clear cooldown to simulate three requests over minutes.
                    self.redis.values.pop(_cooldown_key(phone), None)
                with self.assertRaises(OtpError) as ctx:
                    await request_otp_async(s, phone)
                self.assertIn("تعداد درخواست", str(ctx.exception))
        self.assertNotIn(_cooldown_key(phone), self.redis.values)

    async def test_redis_error_falls_back_to_memory(self) -> None:
        self.redis.fail = True
        sent: list[tuple[str, str]] = []

        async def fake_send(_db: AsyncSession, phone: str, code: str) -> None:
            sent.append((phone, code))

        phone = "09123456014"
        with mock.patch.object(auth_service, "send_otp_sms", side_effect=fake_send):
            async with self.Session() as s:
                self.assertEqual(await request_otp_async(s, phone), phone)
        self.assertIn(phone, _otp_records)
        self.assertEqual(len(sent), 1)
        # verify also falls back to memory on Redis error.
        self.assertTrue(await verify_otp_async(phone, sent[0][1]))


class RedisRateLimiterTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_window_allows_then_rejects(self) -> None:
        redis = FakeRedis()
        limiter = RateLimiter(
            default_limit=5,
            default_window=60.0,
            route_limits={"/auth/otp": (2, 60.0)},
        )
        req: Any = _FakeRequest("/auth/otp/request")
        with mock.patch.object(
            cache_module,
            "get_redis_client",
            new=mock.AsyncMock(return_value=redis),
        ):
            self.assertTrue((await limiter.check_async(req))[0])
            self.assertTrue((await limiter.check_async(req))[0])
            allowed, limit, retry_after = await limiter.check_async(req)
        self.assertFalse(allowed)
        self.assertEqual(limit, 2)
        self.assertGreater(retry_after, 0.0)
        self.assertEqual(len(redis.zsets), 1)

    async def test_no_redis_or_error_uses_memory(self) -> None:
        limiter = RateLimiter(
            default_limit=5,
            default_window=60.0,
            route_limits={"/auth/otp": (1, 60.0)},
        )
        req: Any = _FakeRequest("/auth/otp/request")
        with mock.patch.object(
            cache_module,
            "get_redis_client",
            new=mock.AsyncMock(return_value=None),
        ):
            self.assertTrue((await limiter.check_async(req))[0])
            self.assertFalse((await limiter.check_async(req))[0])

        broken = FakeRedis()
        broken.fail = True
        limiter2 = RateLimiter(
            default_limit=5,
            default_window=60.0,
            route_limits={"/auth/otp": (2, 60.0)},
        )
        with mock.patch.object(
            cache_module,
            "get_redis_client",
            new=mock.AsyncMock(return_value=broken),
        ):
            self.assertTrue((await limiter2.check_async(req))[0])
            self.assertTrue((await limiter2.check_async(req))[0])
            self.assertFalse((await limiter2.check_async(req))[0])


class SchedulerFlagTests(unittest.TestCase):
    def test_inprocess_scheduler_flag(self) -> None:
        with mock.patch.dict(os.environ, {"ENVIRONMENT": "development"}):
            os.environ.pop("BANDEH_INPROCESS_SCHEDULER", None)
            self.assertTrue(inprocess_scheduler_enabled())
        with mock.patch.dict(os.environ, {"ENVIRONMENT": "production"}):
            os.environ.pop("BANDEH_INPROCESS_SCHEDULER", None)
            self.assertFalse(inprocess_scheduler_enabled())
        with mock.patch.dict(
            os.environ,
            {"ENVIRONMENT": "production", "BANDEH_INPROCESS_SCHEDULER": "1"},
        ):
            self.assertTrue(inprocess_scheduler_enabled())
        with mock.patch.dict(
            os.environ,
            {"ENVIRONMENT": "development", "BANDEH_INPROCESS_SCHEDULER": "0"},
        ):
            self.assertFalse(inprocess_scheduler_enabled())


if __name__ == "__main__":
    unittest.main()
