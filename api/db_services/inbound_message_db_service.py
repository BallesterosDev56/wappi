import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.repositories import inbound_message_repository, user_repository

# --- CONSTANTS ----------------------------------------------------------------

DEFAULT_STALE_AFTER_S = 60
DEFAULT_MAX_ATTEMPTS = 3
RETRY_BACKOFF_BASE_S = 2.0
WHATSAPP_CHANNEL = "whatsapp"
WA_ID_KIND = "wa_id"


# --- MODELS -------------------------------------------------------------------


# A message a worker took from the queue, with everything it needs to run the turn.
@dataclass(frozen=True)
class ClaimedMessage:
    id: int
    user_id: uuid.UUID
    wa_id: str
    external_id: str
    channel: str
    kind: str
    payload: dict[str, Any]
    trace_id: str | None
    attempts: int


# --- SERVICE ------------------------------------------------------------------


# The durable inbound queue on Postgres: the webhook enqueues, workers claim and finish.
class InboundMessageDbService:
    # Gets the session factory injected so tests and the app can point it at any database.
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    # Stores a message for its sender (creating the user if new); False means it was a repeat.
    async def enqueue(
        self,
        *,
        source: str,
        channel: str,
        external_id: str,
        wa_id: str,
        kind: str,
        payload: dict[str, Any],
        trace_id: str,
    ) -> bool:
        # 1. User and message share one transaction, so a failed insert leaves no orphan user.
        async with self._session_factory() as session, session.begin():
            user_id = await user_repository.get_or_create_user_id(
                session, channel=WHATSAPP_CHANNEL, kind=WA_ID_KIND, value=wa_id
            )
            return await inbound_message_repository.insert_message(
                session,
                source=source,
                channel=channel,
                external_id=external_id,
                user_id=user_id,
                kind=kind,
                payload=payload,
                trace_id=trace_id,
            )

    # Takes the oldest claimable message; None if the queue is empty or another worker won a race.
    async def claim_next(
        self,
        *,
        stale_after_s: int = DEFAULT_STALE_AFTER_S,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> ClaimedMessage | None:
        # 1. stale_after_s is accepted so callers share one set of knobs; claiming never needs it.
        try:
            async with self._session_factory() as session, session.begin():
                row = await inbound_message_repository.claim_next_message(
                    session, max_attempts=max_attempts
                )
        except IntegrityError:
            # 2. The one-processing-per-user index fired: another worker took that user first.
            return None
        return ClaimedMessage(**row) if row is not None else None

    # Puts stuck messages back in the queue, or fails them if they used all their attempts.
    async def requeue_stale(
        self,
        *,
        stale_after_s: int = DEFAULT_STALE_AFTER_S,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> int:
        async with self._session_factory() as session, session.begin():
            return await inbound_message_repository.requeue_stale_messages(
                session, stale_after_s=stale_after_s, max_attempts=max_attempts
            )

    # Marks a message as processed.
    async def mark_done(self, message_id: int) -> None:
        async with self._session_factory() as session, session.begin():
            await inbound_message_repository.mark_message_done(session, message_id)

    async def count_recent(self, user_id: uuid.UUID, up_to_id: int, window_s: int) -> int:
        async with self._session_factory() as session:
            return await inbound_message_repository.count_recent_messages(
                session, user_id=user_id, up_to_id=up_to_id, window_s=window_s
            )

    async def clear_payload(self, message_id: int) -> None:
        async with self._session_factory() as session, session.begin():
            await inbound_message_repository.clear_message_payload(session, message_id)

    async def clear_processed_payloads(self) -> int:
        async with self._session_factory() as session, session.begin():
            return await inbound_message_repository.clear_processed_payloads(session)

    # Saves the error and retries later with backoff, or fails the message on its last attempt.
    async def mark_failed_attempt(
        self, message_id: int, error: str, *, max_attempts: int = DEFAULT_MAX_ATTEMPTS
    ) -> None:
        async with self._session_factory() as session, session.begin():
            await inbound_message_repository.mark_message_failed_attempt(
                session,
                message_id,
                error=error,
                max_attempts=max_attempts,
                backoff_base_s=RETRY_BACKOFF_BASE_S,
            )
