import hashlib
import logging
from dataclasses import dataclass
from enum import StrEnum

from api.services.event_dispatcher import QueueSaturatedError, ShardedEventDispatcher
from api.services.meta_event_extractor import extract_events
from api.services.ports import IdempotencyStore

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

DELIVERY_KEY_PREFIX = "delivery:"


# --- MODELS -------------------------------------------------------------------


# What happened to a delivery; the router turns it into the JSON body of the 200.
class IngestionOutcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"


# Outcome plus how many events were queued, handy for logs and tests.
@dataclass(frozen=True)
class IngestionResult:
    outcome: IngestionOutcome
    queued_events: int = 0


# --- SERVICE ------------------------------------------------------------------


# Fast path of the webhook: dedupe, queue, return. The slow work happens later in the workers.
class KapsoWebhookIngestionService:
    # Gets its store and dispatcher injected, so tests and future Redis versions plug in freely.
    def __init__(
        self, idempotency_store: IdempotencyStore, dispatcher: ShardedEventDispatcher
    ) -> None:
        self._idempotency_store = idempotency_store
        self._dispatcher = dispatcher

    # Takes a verified delivery; if the queue is full it undoes its claims and raises.
    async def ingest(
        self, raw_body: bytes, idempotency_key: str | None, trace_id: str
    ) -> IngestionResult:
        # 1. Kapso docs say the key is opaque; without one we fall back to a hash of the body.
        delivery_key = DELIVERY_KEY_PREFIX + (
            idempotency_key or hashlib.sha256(raw_body).hexdigest()
        )
        if not await self._idempotency_store.claim(delivery_key):
            return IngestionResult(IngestionOutcome.DUPLICATE)

        try:
            queued_events = await self._queue_new_events(raw_body, trace_id)
        except QueueSaturatedError:
            # 2. Free only the delivery key, so Kapso's retry is not seen as a duplicate.
            # 3. Events already queued keep their keys: they will run, and the retry must skip them.
            await self._idempotency_store.release(delivery_key)
            raise
        outcome = IngestionOutcome.ACCEPTED if queued_events else IngestionOutcome.IGNORED
        return IngestionResult(outcome, queued_events)

    # Queues the events not seen before and returns how many; if a lane is full it frees that key.
    async def _queue_new_events(self, raw_body: bytes, trace_id: str) -> int:
        queued_events = 0
        for event in extract_events(raw_body):
            # 1. Per-event dedupe too: a redelivery must not rerun events that already went through.
            if not await self._idempotency_store.claim(event.dedupe_key):
                continue
            try:
                self._dispatcher.submit(event, trace_id)
            except QueueSaturatedError:
                await self._idempotency_store.release(event.dedupe_key)
                raise
            queued_events += 1
        return queued_events
