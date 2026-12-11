"""Persistence primitives for order confirmation intents."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text


@dataclass
class OrderIntent:
    id: UUID
    user_id: UUID
    channel: str
    status: str
    order_mode: str
    cart_hash: str
    store_id: int
    store_type: str
    total_minor: int
    currency: str
    address_id: int
    unclear_count: int = 0
    rappi_order_id: str | None = None
    error_code: str | None = None
    expires_at: datetime | None = None


def row_to_intent(row: Any) -> OrderIntent | None:
    if row is None:
        return None
    return OrderIntent(**dict(row._mapping))


EXPIRE_OVERDUE = text("""
    UPDATE order_intents
    SET status = 'EXPIRED', decided_at = now()
    WHERE status = 'PENDING' AND expires_at <= now()
""")


async def expire_overdue(session: Any) -> int:
    result = await session.execute(EXPIRE_OVERDUE)
    return result.rowcount
