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
"""Order service: turn a cart into a frozen order.

Creating an order freezes prices (copied into OrderItem rows) and
checks availability — but it does NOT reserve stock. Reservation
happens in ``payment_service.start_payment`` under a row lock, because
that is the moment money is about to move. Between creation and start,
stock can sell out; start re-checks and refuses if it did.

The service owns its writes: it commits when the order is stored, so
the route never has to.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.money import toman_to_rial
from db.models.order import Order, OrderItem, OrderStatus
from db.models.user import User
from integrations.directus_client import DirectusClient
from schema.order_api import OrderItemCreate
from services import stock_service


class OrderItemInput(TypedDict):
    """Dictionary representation of a cart item line for internal callers/tests."""

    product_id: uuid.UUID
    quantity: int


class OrderError(Exception):
    """An order cannot be created/used: ``detail`` is the human reason."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


async def load_order(
    db: AsyncSession, order_id: uuid.UUID, *, for_update: bool = False
) -> Order | None:
    """Load an order with its items and attempts (async has no lazy load).

    ``for_update=True`` takes a row lock on the order row. Payment code
    uses it as the single serialization point per order (lock order →
    payment attempts → stock rows, always in that order).
    """
    query = (
        select(Order)
        .where(Order.id == order_id)
        .options(selectinload(Order.items), selectinload(Order.attempts))
    )
    if for_update:
        # Lock only the orders row (Order.user is lazy="joined", so a
        # plain FOR UPDATE would also lock the user row), and refresh any
        # stale cached state.
        query = query.with_for_update(of=Order).execution_options(
            populate_existing=True
        )
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def load_order_for_user(
    db: AsyncSession,
    order_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Order | None:
    """Load an order only when it belongs to ``user_id`` (else None).

    Returning None for another user's order is deliberate: the route
    answers 404 either way, so order ids cannot be probed.
    """
    order = await load_order(db, order_id, for_update=for_update)
    if order is None or order.user_id != user_id:
        return None
    return order


async def list_orders_for_user(
    db: AsyncSession, user_id: uuid.UUID
) -> Sequence[Order]:
    """Load all orders belonging to ``user_id``, newest first, with items and attempts."""
    result = await db.execute(
        select(Order)
        .where(Order.user_id == user_id)
        .order_by(Order.created_at.desc())
        .options(selectinload(Order.items), selectinload(Order.attempts))
    )
    return result.scalars().all()


async def create_order(
    db: AsyncSession,
    user: User,
    items: Sequence[OrderItemCreate] | Sequence[OrderItemInput],
    directus: DirectusClient,
    recipient_name: str | None = None,
    recipient_phone: str | None = None,
    delivery_address: str | None = None,
) -> Order:
    """Create a frozen order from cart items.

    Raises OrderError when a product is missing, inactive, or short on
    stock. Prices and names are frozen from Directus at this moment;
    availability is read from the stock table. A Directus failure
    raises through (the catalogue is genuinely unavailable then) —
    the route turns it into a 503.
    """
    if not items:
        raise OrderError("an order needs at least one item")

    # Aggregate quantities per product_id so duplicate lines cannot bypass stock checks
    merged_quantities: dict[uuid.UUID, int] = {}
    for item in items:
        if isinstance(item, OrderItemCreate):
            pid = item.product_id
            quantity = item.quantity
        else:
            pid = item["product_id"]
            quantity = int(item["quantity"])
        if quantity < 1:
            raise OrderError("quantity must be at least 1")
        merged_quantities[pid] = merged_quantities.get(pid, 0) + quantity

    total_toman = 0
    order_items: list[OrderItem] = []
    for pid, quantity in merged_quantities.items():
        row = await directus.get_product(pid)
        if row is None or not row.get("is_active", True):
            raise OrderError(f"product {pid} is not available")
        available = await stock_service.available_for(db, pid)
        if quantity > available:
            raise OrderError(
                f"only {available} of {row.get('name')} available"
            )
        price = row.get("price_toman")
        if not isinstance(price, int) or isinstance(price, bool):
            raise OrderError(f"product {pid} has no price")
        total_toman += price * quantity
        order_items.append(
            OrderItem(
                product_id=pid,
                product_name=row.get("name") or "",
                quantity=quantity,
                unit_price_toman=price,
            )
        )

    order = Order(
        user_id=user.id,
        status=OrderStatus.CREATED.value,
        total_toman=total_toman,
        total_rial=toman_to_rial(total_toman),
        recipient_name=recipient_name,
        recipient_phone=recipient_phone,
        delivery_address=delivery_address,
    )
    db.add(order)
    await db.flush()
    # Do NOT append to order.items here: the collection was never
    # loaded, and appending would lazy-load it (MissingGreenlet in
    # async). Set the FK directly; the re-load below eager-loads it.
    for order_item in order_items:
        order_item.order_id = order.id
        db.add(order_item)
    await db.flush()
    await db.commit()
    # Re-load with items eager-loaded: after commit the in-memory
    # collection is not guaranteed loaded, and async code cannot lazy
    # load it (MissingGreenlet). The route validates this return value.
    reloaded = await load_order(db, order.id)
    assert reloaded is not None  # just created it
    return reloaded


async def list_all_orders(
    db: AsyncSession,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Sequence[Order]:
    """Load orders for administrative fulfillment, newest first."""
    stmt = (
        select(Order)
        .order_by(Order.created_at.desc())
        .options(selectinload(Order.items), selectinload(Order.attempts))
    )
    if status:
        stmt = stmt.where(Order.status == status)
    if limit:
        stmt = stmt.limit(limit)
    if offset:
        stmt = stmt.offset(offset)
    result = await db.execute(stmt)
    return result.scalars().all()


async def update_order_fulfillment(
    db: AsyncSession,
    order_id: uuid.UUID,
    new_status: str | OrderStatus | None = None,
    tracking_code: str | None = None,
) -> Order:
    """Update order fulfillment status (paid -> shipped -> delivered) and tracking code.

    Raises OrderError if the order is not found, or if transitioning from an ineligible status.
    """
    order = await load_order(db, order_id)
    if order is None:
        raise OrderError("سفارش یافت نشد")

    if new_status is not None:
        target_status = str(new_status)
        if target_status == OrderStatus.SHIPPED.value:
            if order.status not in (OrderStatus.PAID.value, OrderStatus.SHIPPED.value):
                raise OrderError(
                    "تنها سفارش‌های پرداخت شده امکان تغییر به وضعیت ارسال شده را دارند."
                )
            order.status = OrderStatus.SHIPPED.value
        elif target_status == OrderStatus.DELIVERED.value:
            if order.status not in (OrderStatus.SHIPPED.value, OrderStatus.DELIVERED.value):
                raise OrderError(
                    "تنها سفارش‌های ارسال شده امکان تغییر به وضعیت تحویل شده را دارند."
                )
            order.status = OrderStatus.DELIVERED.value
        else:
            raise OrderError(f"وضعیت {target_status} در چرخه آماده‌سازی سفارش مجاز نیست.")

    if tracking_code is not None:
        order.tracking_code = tracking_code.strip() or None

    await db.commit()
    reloaded = await load_order(db, order.id)
    assert reloaded is not None
    return reloaded


__all__ = [
    "OrderError",
    "OrderItemInput",
    "create_order",
    "list_all_orders",
    "list_orders_for_user",
    "load_order",
    "load_order_for_user",
    "update_order_fulfillment",
]
