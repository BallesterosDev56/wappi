# ruff: noqa: E501
from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from api.repositories.order_intent_repository import OrderIntent, row_to_intent


class OrderIntentDbService:
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    async def create_pending(
        self,
        *,
        user_id: UUID,
        channel: str,
        order_mode: str,
        cart_hash: str,
        store_id: int,
        store_type: str,
        total_minor: int,
        currency: str,
        address_id: int,
        expires_at: datetime,
    ) -> OrderIntent:
        async with self.session_factory() as session:
            result = await session.execute(
                text("""
                INSERT INTO order_intents
                (id,user_id,channel,status,order_mode,cart_hash,store_id,store_type,total_minor,currency,address_id,expires_at)  -- noqa: E501
                VALUES (:id,:user_id,:channel,'PENDING',:order_mode,:cart_hash,:store_id,:store_type,:total_minor,:currency,:address_id,:expires_at)  -- noqa: E501
                RETURNING id,user_id,channel,status,order_mode,cart_hash,store_id,store_type,total_minor,currency,address_id,unclear_count,rappi_order_id,error_code,expires_at  -- noqa: E501
            """),
                {
                    "id": uuid4(),
                    "user_id": user_id,
                    "channel": channel,
                    "order_mode": order_mode,
                    "cart_hash": cart_hash,
                    "store_id": store_id,
                    "store_type": store_type,
                    "total_minor": total_minor,
                    "currency": currency,
                    "address_id": address_id,
                    "expires_at": expires_at,
                },
            )
            row = result.fetchone()
            await session.commit()
            return row_to_intent(row)

    async def get_live_intent(self, user_id: UUID) -> OrderIntent | None:
        async with self.session_factory() as session:
            result = await session.execute(
                text("""
                SELECT id,user_id,channel,status,order_mode,cart_hash,store_id,store_type,total_minor,currency,address_id,unclear_count,rappi_order_id,error_code,expires_at  -- noqa: E501
                FROM order_intents WHERE user_id=:user_id AND status IN ('PENDING','PLACING') ORDER BY created_at DESC LIMIT 1  -- noqa: E501
            """),
                {"user_id": user_id},
            )
            return row_to_intent(result.fetchone())

    async def claim_pending(self, user_id: UUID) -> OrderIntent | None:
        async with self.session_factory() as session:
            result = await session.execute(
                text("""
                UPDATE order_intents SET status='PLACING'
                WHERE user_id=:user_id AND status='PENDING' AND expires_at > now()
                RETURNING id,user_id,channel,status,order_mode,cart_hash,store_id,store_type,total_minor,currency,address_id,unclear_count,rappi_order_id,error_code,expires_at  -- noqa: E501
            """),
                {"user_id": user_id},
            )
            row = result.fetchone()
            await session.commit()
            return row_to_intent(row)

    async def close(
        self,
        intent_id: UUID,
        status: str,
        *,
        rappi_order_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        async with self.session_factory() as session:
            await session.execute(
                text("""UPDATE order_intents SET status=:status, decided_at=now(),
                rappi_order_id=COALESCE(:rappi_order_id,rappi_order_id), error_code=:error_code WHERE id=:id"""),  # noqa: E501
                {
                    "status": status,
                    "id": intent_id,
                    "rappi_order_id": rappi_order_id,
                    "error_code": error_code,
                },
            )
            await session.commit()

    async def expire(self, intent_id: UUID) -> None:
        await self.close(intent_id, "EXPIRED")

    async def cancel(self, intent_id: UUID) -> None:
        await self.close(intent_id, "CANCELLED")

    async def increment_unclear(self, intent_id: UUID) -> int:
        async with self.session_factory() as session:
            result = await session.execute(
                text("""UPDATE order_intents SET unclear_count=unclear_count+1
                WHERE id=:id AND status='PENDING' RETURNING unclear_count"""),
                {"id": intent_id},
            )
            row = result.fetchone()
            await session.commit()
            return int(row[0]) if row else 0

    async def count_live_today(self, user_id: UUID) -> int:
        async with self.session_factory() as session:
            result = await session.execute(
                text("""SELECT count(*) FROM order_intents
                WHERE user_id=:user_id AND status IN ('PLACING','PLACED')
                AND created_at >= date_trunc('day', now())"""),
                {"user_id": user_id},
            )
            return int(result.scalar_one())

    async def expire_overdue(self) -> int:
        async with self.session_factory() as session, session.begin():
            result = await session.execute(text("""
                UPDATE order_intents SET status='EXPIRED', decided_at=now()
                WHERE status='PENDING' AND expires_at <= now()
            """))
            return result.rowcount
