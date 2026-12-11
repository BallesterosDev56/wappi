from typing import Any
from uuid import UUID

from api.repositories import call_session_repository as repository

# --- CONSTANTS ----------------------------------------------------------------

STALE_END_REASON = "stale"


# Persists voice call sessions so webhooks dedupe and we can count open calls.
class CallSessionDbService:
    # Keeps the session factory it will open one session per operation from.
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    # Registers a call as accepting; False when this call_id was already seen.
    async def create_if_new(
        self, *, call_id: str, source: str, user_id: UUID | None = None
    ) -> bool:
        async with self.session_factory() as session:
            created = await repository.insert_if_new(session, call_id, source, user_id)
            await session.commit()
            return created

    # Marks the call active and links the caller when known.
    async def mark_active(self, call_id: str, *, user_id: UUID | None = None) -> None:
        async with self.session_factory() as session:
            await repository.set_active(session, call_id, user_id)
            await session.commit()

    # Marks a call we refused to take, with the reason.
    async def mark_rejected(self, call_id: str, end_reason: str) -> None:
        async with self.session_factory() as session:
            await repository.set_rejected(session, call_id, end_reason)
            await session.commit()

    # Closes an open call; a second close returns False and changes nothing.
    async def mark_ended(self, call_id: str, end_reason: str) -> bool:
        async with self.session_factory() as session:
            ended = await repository.set_ended(session, call_id, end_reason)
            await session.commit()
            return ended

    # How many calls are accepting or active right now.
    async def count_open(self) -> int:
        async with self.session_factory() as session:
            return await repository.count_open(session)

    # Closes hung sessions older than the given age as "stale" and returns the count.
    async def close_stale(self, older_than_s: int) -> int:
        async with self.session_factory() as session:
            closed = await repository.end_stale(session, older_than_s, STALE_END_REASON)
            await session.commit()
            return closed
