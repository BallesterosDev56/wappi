from datetime import datetime
from uuid import UUID

from api.db_services.voice_event_db_service import LatencyPercentiles, VoiceEventDbService

# --- CONSTANTS ----------------------------------------------------------------

CALL_CHANNEL = "whatsapp_call"
ALLOWED_SOURCES = frozenset({"kapso", "local"})
CALL_STARTED = "voice_call_started"
VOICE_TURN = "voice_turn"
CALL_ENDED = "voice_call_ended"


# Records voice events and reads voice aggregates, never storing phones, BSUIDs, SDP or text.
class VoiceMetricsService:
    # Takes the events db service it writes to and reads from.
    def __init__(self, events: VoiceEventDbService) -> None:
        self.events = events

    # Logs a session start; the source must be 'kapso' or 'local'.
    async def record_call_started(self, *, user_id: UUID | None, source: str) -> None:
        # 1. Refuse unknown sources before anything is written.
        if source not in ALLOWED_SOURCES:
            raise ValueError(f"unknown voice source: {source!r}")
        await self.events.record(
            user_id=user_id, channel=CALL_CHANNEL, name=CALL_STARTED, properties={"source": source}
        )

    # Logs one bot answer with its end-of-speech to first-audio latency.
    async def record_turn(self, *, user_id: UUID | None, latency_ms: int) -> None:
        await self.events.record(
            user_id=user_id,
            channel=CALL_CHANNEL,
            name=VOICE_TURN,
            properties={},
            latency_ms=latency_ms,
        )

    # Logs a session end with its duration and reason.
    async def record_call_ended(
        self, *, user_id: UUID | None, duration_s: float, end_reason: str
    ) -> None:
        await self.events.record(
            user_id=user_id,
            channel=CALL_CHANNEL,
            name=CALL_ENDED,
            properties={"duration_s": duration_s, "end_reason": end_reason},
        )

    # p50 and p95 of voice turn latency since the given time.
    async def voice_latency_percentiles(self, since: datetime) -> LatencyPercentiles:
        return await self.events.latency_percentiles(since)

    # Minutes per ended session since the given time, oldest first.
    async def voice_minutes(self, since: datetime) -> list[float]:
        return await self.events.session_minutes(since)
