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
"""Regression tests for the shared fulfillment + tracking SMS service."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from _test_env import install_test_env  # noqa: E402

install_test_env()


import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

E_COMMERCE_DIR = Path(__file__).resolve().parent.parent / "app" / "e-commerce"
if str(E_COMMERCE_DIR) not in sys.path:
    sys.path.insert(0, str(E_COMMERCE_DIR))

from db.base import Base
from db.models.order import Order, OrderStatus
from db.models.user import User, UserRole
from services import sms_service
from services.fulfillment_service import update_fulfillment_and_notify
from services.order_service import load_order


class FulfillmentNotifyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )
        user_id = uuid.uuid4()
        self.order_id = uuid.uuid4()
        async with self.Session() as s:
            s.add(
                User(
                    id=user_id,
                    phone="09121110000",
                    role=UserRole.CUSTOMER,
                    is_active=True,
                )
            )
            s.add(
                Order(
                    id=self.order_id,
                    user_id=user_id,
                    status=OrderStatus.PAID.value,
                    total_toman=100_000,
                    total_rial=1_000_000,
                    recipient_phone="09128888888",
                )
            )
            await s.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_tracking_sms_fires_only_on_first_ship(self) -> None:
        sent: list[Order] = []

        async def fake_send(db: AsyncSession, order: Order) -> None:
            sent.append(order)

        with mock.patch.object(sms_service, "send_tracking_sms", side_effect=fake_send):
            async with self.Session() as s:
                order = await load_order(s, self.order_id)
                assert order is not None
                updated = await update_fulfillment_and_notify(
                    s, order, new_status="shipped", tracking_code="TRK1"
                )
                self.assertEqual(updated.status, OrderStatus.SHIPPED.value)
                self.assertEqual(updated.tracking_code, "TRK1")
                # Second ship update with a new code: no second SMS.
                updated2 = await update_fulfillment_and_notify(
                    s, updated, new_status="shipped", tracking_code="TRK2"
                )
                self.assertEqual(updated2.tracking_code, "TRK2")
        self.assertEqual(len(sent), 1)

    async def test_sms_failure_logs_warning_and_keeps_shipping(self) -> None:
        with (
            mock.patch.object(
                sms_service,
                "send_tracking_sms",
                new=mock.AsyncMock(side_effect=RuntimeError("SMS provider down")),
            ),
            self.assertLogs("bandeh.fulfillment", level="WARNING") as cm,
        ):
            async with self.Session() as s:
                order = await load_order(s, self.order_id)
                assert order is not None
                updated = await update_fulfillment_and_notify(
                    s, order, new_status="shipped", tracking_code="TRK9"
                )
                self.assertEqual(updated.status, OrderStatus.SHIPPED.value)
                self.assertEqual(updated.tracking_code, "TRK9")
        self.assertTrue(any("Tracking SMS failed" in line for line in cm.output))


if __name__ == "__main__":
    unittest.main()
