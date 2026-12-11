# ruff: noqa: E501
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text


class AuthRepository:
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    async def save_credentials(self, user_id: UUID, access: bytes, refresh: bytes, expires: datetime, key_version: int) -> None:
        async with self.session_factory() as session:
            await self.save_credentials_in_session(session, user_id, access, refresh, expires, key_version)
            await session.commit()

    async def save_credentials_in_session(
        self, session: Any, user_id: UUID, access: bytes, refresh: bytes,
        expires: datetime, key_version: int,
    ) -> None:
        await session.execute(text("""INSERT INTO rappi_credentials
            (user_id,access_token_enc,refresh_token_enc,expires_at,key_version)
            VALUES (:u,:a,:r,:e,:v) ON CONFLICT (user_id) DO UPDATE SET
            access_token_enc=:a,refresh_token_enc=:r,expires_at=:e,key_version=:v,updated_at=now()"""),
            {"u": user_id, "a": access, "r": refresh, "e": expires, "v": key_version})

    async def with_credentials_lock(
        self, user_id: UUID, operation: Callable[[Any, Any], Awaitable[Any]]
    ) -> Any:
        async with self.session_factory() as session:
            row = (await session.execute(text("""SELECT access_token_enc,refresh_token_enc,
                expires_at,key_version FROM rappi_credentials WHERE user_id=:u FOR UPDATE"""),
                {"u": user_id})).mappings().first()
            result = await operation(dict(row) if row else None, session)
            await session.commit()
            return result

    async def get_credentials(self, user_id: UUID, lock: bool = False) -> Any:
        async with self.session_factory() as session:
            suffix = " FOR UPDATE" if lock else ""
            row = (await session.execute(text("SELECT access_token_enc,refresh_token_enc,expires_at,key_version FROM rappi_credentials WHERE user_id=:u" + suffix), {"u": user_id})).mappings().first()
            return dict(row) if row else None

    async def delete_credentials(self, user_id: UUID) -> None:
        async with self.session_factory() as session:
            await session.execute(text("DELETE FROM rappi_credentials WHERE user_id=:u"), {"u": user_id})
            await session.commit()

    async def create_link(self, user_id: UUID, token_hash: bytes, state: str, verifier: bytes, expires: datetime) -> None:
        async with self.session_factory() as session:
            await session.execute(text("""INSERT INTO oauth_link_requests
                (user_id,token_hash,state,code_verifier_enc,expires_at) VALUES (:u,:h,:s,:v,:e)"""),
                {"u": user_id, "h": token_hash, "s": state, "v": verifier, "e": expires})
            await session.commit()

    async def consume_link(self, token_hash: bytes, now: datetime) -> Any:
        async with self.session_factory() as session:
            row = (await session.execute(text("""UPDATE oauth_link_requests SET consumed_at=now()
                WHERE token_hash=:h AND consumed_at IS NULL AND expires_at > :now
                RETURNING user_id,state,code_verifier_enc,token_hash"""), {"h": token_hash, "now": now})).mappings().first()
            await session.commit()
            return dict(row) if row else None

    async def get_state(self, user_id: UUID, state: str, now: datetime) -> Any:
        async with self.session_factory() as session:
            row = (await session.execute(text("""WITH picked AS (
                SELECT ctid, code_verifier_enc FROM oauth_link_requests
                WHERE user_id=:u AND state=:s AND consumed_at IS NOT NULL AND expires_at > :now
                AND code_verifier_enc <> :used FOR UPDATE
            ) UPDATE oauth_link_requests AS links SET code_verifier_enc=:used
                FROM picked WHERE links.ctid=picked.ctid RETURNING picked.code_verifier_enc"""),
                {"u": user_id, "s": state, "now": now, "used": b"used"})).mappings().first()
            await session.commit()
            return dict(row) if row else None

    async def set_link_challenge(self, token_hash: bytes, state: str, verifier: bytes) -> None:
        async with self.session_factory() as session:
            await session.execute(text("""UPDATE oauth_link_requests SET state=:s, code_verifier_enc=:v
                WHERE token_hash=:h AND consumed_at IS NOT NULL"""), {"h": token_hash, "s": state, "v": verifier})
            await session.commit()

    async def delete_expired_links(self) -> int:
        async with self.session_factory() as session:
            result = await session.execute(text(
                "DELETE FROM oauth_link_requests WHERE expires_at <= now()"
            ))
            await session.commit()
            return result.rowcount
