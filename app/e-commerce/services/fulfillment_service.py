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
"""Order fulfillment update + tracking SMS, in one place.

The staff form endpoint, the staff PATCH endpoint and the Directus
Flow endpoint all follow the same rule: the tracking SMS goes out
ONLY the first time the order moves to shipped and had no tracking
code before. Keeping that rule here means the three callers can never
drift apart (and one of them can never quietly swallow an SMS error).

A failed SMS never undoes the fulfillment update — the order is
already shipped — but it is logged as a warning (order id only, no
phone/secret/tracking code) and the sms_log row is marked failed.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from db.models.order import Order, OrderStatus
from services.order_service import update_order_fulfillment

logger = logging.getLogger("bandeh.fulfillment")


async def update_fulfillment_and_notify(
    db: AsyncSession,
    order_before: Order,
    *,
    new_status: str | OrderStatus | None = None,
    tracking_code: str | None = None,
) -> Order:
    """Apply a fulfillment update, then send the first-time tracking SMS."""
    status_before = order_before.status
    tracking_before = order_before.tracking_code

    updated_order = await update_order_fulfillment(
        db,
        order_id=order_before.id,
        new_status=new_status,
        tracking_code=tracking_code,
    )

    target_status = (
        str(new_status) if new_status is not None else updated_order.status
    )
    if (
        target_status == OrderStatus.SHIPPED.value
        and status_before != OrderStatus.SHIPPED.value
        and not tracking_before
    ):
        try:
            from services.sms_service import send_tracking_sms

            await send_tracking_sms(db, updated_order)
        except Exception as exc:  # noqa: BLE001 - SMS must never undo shipping
            # Never swallow silently: the sms_log row is already marked
            # failed by log_and_send, and this warning makes it visible.
            logger.warning(
                "Tracking SMS failed for order %s: %s: %s",
                order_before.id,
                type(exc).__name__,
                exc,
            )

    return updated_order


__all__ = ["update_fulfillment_and_notify"]
