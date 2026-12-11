import json
import uuid
from typing import Any

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

# --- CONSTANTS ----------------------------------------------------------------

INSERT_MESSAGE = text(
    """
    INSERT INTO inbound_messages (source, channel, external_id, user_id, kind, payload, trace_id)
    VALUES (:source, :channel, :external_id, :user_id, :kind, CAST(:payload AS jsonb), :trace_id)
    ON CONFLICT (source, external_id) DO NOTHING
    RETURNING id
    """
)

# Oldest queued message whose user has nothing processing and nothing older waiting, then lock it.
CLAIM_NEXT = text(
    """
    WITH candidate AS (
        SELECT message.id FROM inbound_messages AS message
        WHERE message.status = 'queued'
          AND message.available_at <= now()
          AND message.attempts < :max_attempts
          AND NOT EXISTS (
              SELECT 1 FROM inbound_messages AS other
              WHERE other.user_id = message.user_id
                AND (other.status = 'processing'
                     OR (other.status = 'queued' AND other.id < message.id))
          )
        ORDER BY message.id
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE inbound_messages AS claimed
    SET status = 'processing', locked_at = now(), attempts = claimed.attempts + 1
    FROM candidate, user_identities AS identity
    WHERE claimed.id = candidate.id
      AND identity.user_id = claimed.user_id
      AND identity.channel = 'whatsapp' AND identity.kind = 'wa_id'
    RETURNING claimed.id, claimed.user_id, identity.value AS wa_id, claimed.external_id,
              claimed.channel, claimed.kind, claimed.payload, claimed.trace_id, claimed.attempts
    """
)

REQUEUE_STALE = text(
    """
    UPDATE inbound_messages
    SET status = CASE WHEN attempts >= :max_attempts THEN 'failed' ELSE 'queued' END,
        locked_at = NULL,
        last_error = 'stale: worker stopped answering'
    WHERE status = 'processing' AND locked_at < now() - make_interval(secs => :stale_after_s)
    """
)

MARK_DONE = text(
    "UPDATE inbound_messages SET status = 'done', locked_at = NULL WHERE id = :message_id"
)

# Backoff doubles with each attempt: base * 2^(attempts - 1) seconds.
MARK_FAILED_ATTEMPT = text(
    """
    UPDATE inbound_messages
    SET status = CASE WHEN attempts >= :max_attempts THEN 'failed' ELSE 'queued' END,
        locked_at = NULL,
        last_error = :error,
        available_at = now() + make_interval(secs => :backoff_base_s * power(2, attempts - 1))
    WHERE id = :message_id
    """
)

COUNT_RECENT = text(
    """
    SELECT count(*)
    FROM inbound_messages
    WHERE user_id = :user_id
      AND id <= :up_to_id
      AND received_at >= now() - make_interval(secs => :window_s)
    """
)

CLEAR_PAYLOAD = text("UPDATE inbound_messages SET payload = NULL WHERE id = :message_id")
CLEAR_PROCESSED_PAYLOADS = text(
    "UPDATE inbound_messages SET payload = NULL "
    "WHERE status IN ('done', 'failed') AND payload IS NOT NULL"
)


# --- QUERIES ------------------------------------------------------------------


# Inserts one message; False means that (source, external_id) was already there.
async def insert_message(
    session: AsyncSession,
    *,
    source: str,
    channel: str,
    external_id: str,
    user_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
    trace_id: str,
) -> bool:
    result = await session.execute(
        INSERT_MESSAGE,
        {
            "source": source,
            "channel": channel,
            "external_id": external_id,
            "user_id": user_id,
            "kind": kind,
            "payload": json.dumps(payload),
            "trace_id": trace_id,
        },
    )
    return result.first() is not None


# Takes the next claimable message and marks it processing; None when there is nothing to take.
async def claim_next_message(session: AsyncSession, *, max_attempts: int) -> RowMapping | None:
    result = await session.execute(CLAIM_NEXT, {"max_attempts": max_attempts})
    return result.mappings().first()


# Frees messages whose worker went quiet; returns how many changed.
async def requeue_stale_messages(
    session: AsyncSession, *, stale_after_s: int, max_attempts: int
) -> int:
    result = await session.execute(
        REQUEUE_STALE, {"stale_after_s": stale_after_s, "max_attempts": max_attempts}
    )
    return result.rowcount


# Marks a message as finished.
async def mark_message_done(session: AsyncSession, message_id: int) -> None:
    await session.execute(MARK_DONE, {"message_id": message_id})


# Records a failed attempt: back to queued after a backoff, or failed once attempts run out.
async def mark_message_failed_attempt(
    session: AsyncSession,
    message_id: int,
    *,
    error: str,
    max_attempts: int,
    backoff_base_s: float,
) -> None:
    await session.execute(
        MARK_FAILED_ATTEMPT,
        {
            "message_id": message_id,
            "error": error,
            "max_attempts": max_attempts,
            "backoff_base_s": backoff_base_s,
        },
    )


async def count_recent_messages(
    session: AsyncSession, *, user_id: uuid.UUID, up_to_id: int, window_s: int
) -> int:
    result = await session.execute(
        COUNT_RECENT,
        {"user_id": user_id, "up_to_id": up_to_id, "window_s": window_s},
    )
    return int(result.scalar_one())


async def clear_message_payload(session: AsyncSession, message_id: int) -> None:
    await session.execute(CLEAR_PAYLOAD, {"message_id": message_id})


async def clear_processed_payloads(session: AsyncSession) -> int:
    result = await session.execute(CLEAR_PROCESSED_PAYLOADS)
    return result.rowcount
