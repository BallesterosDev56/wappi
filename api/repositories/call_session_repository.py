from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# --- CONSTANTS ----------------------------------------------------------------

INSERT_IF_NEW = text(
    """
    INSERT INTO call_sessions (call_id, source, status, user_id)
    VALUES (:call_id, :source, 'accepting', :user_id)
    ON CONFLICT (call_id) DO NOTHING
    RETURNING id
    """
)

MARK_ACTIVE = text(
    """
    UPDATE call_sessions SET status = 'active', user_id = COALESCE(:user_id, user_id)
    WHERE call_id = :call_id AND status = 'accepting'
    """
)

MARK_REJECTED = text(
    """
    UPDATE call_sessions SET status = 'rejected', end_reason = :end_reason, ended_at = now()
    WHERE call_id = :call_id AND status = 'accepting'
    """
)

MARK_ENDED = text(
    """
    UPDATE call_sessions SET status = 'ended', end_reason = :end_reason, ended_at = now()
    WHERE call_id = :call_id AND status IN ('accepting','active')
    RETURNING id
    """
)

COUNT_OPEN = text("SELECT count(*) FROM call_sessions WHERE status IN ('accepting','active')")

CLOSE_STALE = text(
    """
    UPDATE call_sessions SET status = 'ended', end_reason = :end_reason, ended_at = now()
    WHERE status IN ('accepting','active')
      AND started_at < now() - make_interval(secs => :older_than_s)
    RETURNING id
    """
)


# --- QUERIES ------------------------------------------------------------------


# Inserts a new accepting session; False when the call_id already exists.
async def insert_if_new(
    session: AsyncSession, call_id: str, source: str, user_id: UUID | None
) -> bool:
    params = {"call_id": call_id, "source": source, "user_id": user_id}
    result = await session.execute(INSERT_IF_NEW, params)
    return result.fetchone() is not None


# Moves an accepting session to active, optionally linking the user.
async def set_active(session: AsyncSession, call_id: str, user_id: UUID | None) -> None:
    await session.execute(MARK_ACTIVE, {"call_id": call_id, "user_id": user_id})


# Moves an accepting session to rejected with a reason.
async def set_rejected(session: AsyncSession, call_id: str, end_reason: str) -> None:
    await session.execute(MARK_REJECTED, {"call_id": call_id, "end_reason": end_reason})


# Ends an open session; False when it was already closed or does not exist.
async def set_ended(session: AsyncSession, call_id: str, end_reason: str) -> bool:
    params: dict[str, Any] = {"call_id": call_id, "end_reason": end_reason}
    result = await session.execute(MARK_ENDED, params)
    return result.fetchone() is not None


# Counts sessions still accepting or active.
async def count_open(session: AsyncSession) -> int:
    return int((await session.execute(COUNT_OPEN)).scalar_one())


# Ends every open session older than the given age and returns how many were closed.
async def end_stale(session: AsyncSession, older_than_s: int, end_reason: str) -> int:
    params = {"older_than_s": older_than_s, "end_reason": end_reason}
    return len((await session.execute(CLOSE_STALE, params)).fetchall())
