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
"""Regression tests for payment/stock locking (Phase 1 review fixes).

Run from the repository root:

    uv run python -m unittest tests.test_payment_locking
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import datetime
import sys
import unittest
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

E_COMMERCE_DIR = Path(__file__).resolve().parent.parent / "app" / "e-commerce"
if str(E_COMMERCE_DIR) not in sys.path:
    sys.path.insert(0, str(E_COMMERCE_DIR))

from core.datetime_utils import utcnow
from db.base import Base
from db.models.order import Order, OrderItem, OrderStatus
from db.models.payment_attempt import PaymentAttempt, PaymentStatus
from db.models.product_stock import ProductStock
from db.models.user import User, UserRole
from services.payment_service import (
    cancel_payment,
    release_expired_reservations,
    start_payment,
)


class _FakeZibal:
    """Minimal Zibal stand-in: hands out one trackId per request."""

    def __init__(self) -> None:
        self.next_track_id = 5000
        self.requests = 0

    async def request_payment(self, **_kwargs: object) -> int:
        self.requests += 1
        track_id = self.next_track_id
        self.next_track_id += 1
        return track_id


class PaymentLockingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )
        self.user_id = uuid.uuid4()
        async with self.Session() as s:
            s.add(
                User(
                    id=self.user_id,
                    phone="09120000009",
                    role=UserRole.CUSTOMER,
                    is_active=True,
                )
            )
            await s.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _make_order(
        self,
        *,
        order_status: str = OrderStatus.CREATED.value,
        stock: int = 5,
        reserved: int = 0,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        product_id = uuid.uuid4()
        order_id = uuid.uuid4()
        async with self.Session() as s:
            s.add(ProductStock(directus_product_id=str(product_id), stock=stock))
            s.add(
                Order(
                    id=order_id,
                    user_id=self.user_id,
                    status=order_status,
                    total_toman=100_000,
                    total_rial=1_000_000,
                )
            )
            await s.flush()
            s.add(
                OrderItem(
                    order_id=order_id,
                    product_id=product_id,
                    product_name="یخچال",
                    quantity=1,
                    unit_price_toman=100_000,
                )
            )
            await s.commit()
            if reserved:
                row = await s.get(ProductStock, str(product_id))
                assert row is not None
                row.reserved = reserved
                await s.commit()
        return order_id, product_id

    async def test_partial_unique_index_blocks_two_live_attempts(self) -> None:
        order_id, _ = await self._make_order()
        async with self.Session() as s:
            s.add(
                PaymentAttempt(
                    order_id=order_id,
                    gateway="zibal",
                    amount_rial=1_000_000,
                    status=PaymentStatus.WAITING.value,
                )
            )
            await s.commit()

        async with self.Session() as s:
            s.add(
                PaymentAttempt(
                    order_id=order_id,
                    gateway="zibal",
                    amount_rial=1_000_000,
                    status=PaymentStatus.WAITING.value,
                )
            )
            with self.assertRaises(IntegrityError):
                await s.commit()
            await s.rollback()

        # Once the live attempt is no longer live, a retry is allowed.
        async with self.Session() as s:
            first = (
                await s.execute(
                    select(PaymentAttempt).where(PaymentAttempt.order_id == order_id)
                )
            ).scalar_one()
            first.status = PaymentStatus.FAILED.value
            await s.commit()
            s.add(
                PaymentAttempt(
                    order_id=order_id,
                    gateway="zibal",
                    amount_rial=1_000_000,
                    status=PaymentStatus.WAITING.value,
                )
            )
            await s.commit()
            rows = (
                await s.execute(
                    select(PaymentAttempt).where(PaymentAttempt.order_id == order_id)
                )
            ).scalars().all()
            self.assertEqual(len(rows), 2)

    async def test_start_payment_is_idempotent_and_reserves_once(self) -> None:
        order_id, product_id = await self._make_order()
        zibal = _FakeZibal()
        async with self.Session() as s:
            first = await start_payment(
                s, order_id, self.user_id, zibal, "https://shop.test/payments/callback"  # ty: ignore[invalid-argument-type]
            )
        async with self.Session() as s:
            second = await start_payment(
                s, order_id, self.user_id, zibal, "https://shop.test/payments/callback"  # ty: ignore[invalid-argument-type]
            )
        self.assertEqual(first.track_id, second.track_id)
        self.assertEqual(zibal.requests, 1)

        async with self.Session() as s:
            stock = await s.get(ProductStock, str(product_id))
            assert stock is not None
            self.assertEqual(stock.reserved, 1)
            attempts = (
                await s.execute(
                    select(PaymentAttempt).where(PaymentAttempt.order_id == order_id)
                )
            ).scalars().all()
            self.assertEqual(len(attempts), 1)

    async def test_cancel_releases_once_and_is_idempotent(self) -> None:
        order_id, product_id = await self._make_order()
        zibal = _FakeZibal()
        async with self.Session() as s:
            await start_payment(
                s, order_id, self.user_id, zibal, "https://shop.test/payments/callback"  # ty: ignore[invalid-argument-type]
            )
        async with self.Session() as s:
            self.assertTrue(await cancel_payment(s, order_id, self.user_id))
        async with self.Session() as s:
            self.assertFalse(await cancel_payment(s, order_id, self.user_id))
        async with self.Session() as s:
            stock = await s.get(ProductStock, str(product_id))
            assert stock is not None
            self.assertEqual(stock.reserved, 0)
            order = await s.get(Order, order_id)
            assert order is not None
            self.assertEqual(order.status, OrderStatus.FAILED.value)

    async def test_cleanup_never_expires_paid_order_or_frees_its_stock(self) -> None:
        # Order A: callback won the race -> paid, but an old waiting
        # attempt row is still around (should be impossible after the
        # fix, but cleanup must be defensive).
        paid_order_id, paid_product_id = await self._make_order(
            order_status=OrderStatus.PAID.value, reserved=1
        )
        # Order B: genuinely abandoned waiting order with an expired hold.
        waiting_order_id, waiting_product_id = await self._make_order(
            order_status=OrderStatus.WAITING_PAYMENT.value, reserved=1
        )
        old = utcnow() - datetime.timedelta(minutes=30)
        async with self.Session() as s:
            s.add(
                PaymentAttempt(
                    order_id=paid_order_id,
                    gateway="zibal",
                    amount_rial=1_000_000,
                    status=PaymentStatus.WAITING.value,
                    created_at=old,
                )
            )
            s.add(
                PaymentAttempt(
                    order_id=waiting_order_id,
                    gateway="zibal",
                    amount_rial=1_000_000,
                    status=PaymentStatus.WAITING.value,
                    created_at=old,
                )
            )
            await s.commit()

        async with self.Session() as s:
            freed = await release_expired_reservations(s, hold_minutes=15)
        self.assertEqual(freed, 1)

        async with self.Session() as s:
            paid_order = await s.get(Order, paid_order_id)
            waiting_order = await s.get(Order, waiting_order_id)
            assert paid_order is not None and waiting_order is not None
            self.assertEqual(paid_order.status, OrderStatus.PAID.value)
            self.assertEqual(waiting_order.status, OrderStatus.EXPIRED.value)
            paid_stock = await s.get(ProductStock, str(paid_product_id))
            waiting_stock = await s.get(ProductStock, str(waiting_product_id))
            assert paid_stock is not None and waiting_stock is not None
            self.assertEqual(paid_stock.reserved, 1)
            self.assertEqual(waiting_stock.reserved, 0)
            paid_attempt = (
                await s.execute(
                    select(PaymentAttempt).where(
                        PaymentAttempt.order_id == paid_order_id
                    )
                )
            ).scalar_one()
            self.assertEqual(paid_attempt.status, PaymentStatus.WAITING.value)


if __name__ == "__main__":
    unittest.main()
