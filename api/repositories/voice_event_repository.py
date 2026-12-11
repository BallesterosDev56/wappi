import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# --- CONSTANTS ----------------------------------------------------------------

INSERT_EVENT = text(
    """
    INSERT INTO events (user_id, channel, name, properties, latency_ms)
    VALUES (:user_id, :channel, :name, CAST(:properties AS jsonb), :latency_ms)
    """
)

LATENCY_PERCENTILES = text(
    """
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95
    FROM events
    WHERE name = 'voice_turn' AND latency_ms IS NOT NULL AND occurred_at >= :since
    """
)

SESSION_SECONDS = text(
    """
    SELECT (properties->>'duration_s')::float AS duration_s
    FROM events
    WHERE name = 'voice_call_ended' AND properties ? 'duration_s' AND occurred_at >= :since
    ORDER BY occurred_at, id
    """
)


# --- QUERIES ------------------------------------------------------------------


# Inserts one event row.
async def insert_event(
    session: AsyncSession,
    *,
    user_id: UUID | None,
    channel: str,
    name: str,
    properties: dict[str, Any],
    latency_ms: int | None,
) -> None:
    await session.execute(
        INSERT_EVENT,
        {
            "user_id": user_id,
            "channel": channel,
            "name": name,
            "properties": json.dumps(properties),
            "latency_ms": latency_ms,
        },
    )


# Returns (p50, p95) of voice_turn latency since the given time, None values when no data.
async def latency_percentiles(
    session: AsyncSession, since: datetime
) -> tuple[float | None, float | None]:
    row = (await session.execute(LATENCY_PERCENTILES, {"since": since})).one()
    return row.p50, row.p95


# Returns the duration in seconds of every ended call since the given time, oldest first.
async def session_seconds(session: AsyncSession, since: datetime) -> list[float]:
    rows = (await session.execute(SESSION_SECONDS, {"since": since})).all()
    return [row.duration_s for row in rows]
