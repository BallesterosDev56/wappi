from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from api.repositories import voice_event_repository as repository

# --- CONSTANTS ----------------------------------------------------------------

SECONDS_PER_MINUTE = 60


# --- MODELS -------------------------------------------------------------------


# Median and tail latency of voice turns; None when there were no turns.
@dataclass(frozen=True)
class LatencyPercentiles:
    p50: float | None
    p95: float | None


# --- SERVICE ------------------------------------------------------------------


# Writes voice events into events and computes the voice aggregates in SQL.
class VoiceEventDbService:
    # Keeps the session factory it will open one session per operation from.
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    # Stores one voice event row.
    async def record(
        self,
        *,
        user_id: UUID | None,
        channel: str,
        name: str,
        properties: dict[str, Any],
        latency_ms: int | None = None,
    ) -> None:
        async with self.session_factory() as session:
            await repository.insert_event(
                session,
                user_id=user_id,
                channel=channel,
                name=name,
                properties=properties,
                latency_ms=latency_ms,
            )
            await session.commit()

    # p50 and p95 of voice_turn latency since the given time.
    async def latency_percentiles(self, since: datetime) -> LatencyPercentiles:
        async with self.session_factory() as session:
            p50, p95 = await repository.latency_percentiles(session, since)
            return LatencyPercentiles(p50=p50, p95=p95)

    # Minutes per ended session since the given time, oldest first.
    async def session_minutes(self, since: datetime) -> list[float]:
        async with self.session_factory() as session:
            seconds = await repository.session_seconds(session, since)
            return [value / SECONDS_PER_MINUTE for value in seconds]
