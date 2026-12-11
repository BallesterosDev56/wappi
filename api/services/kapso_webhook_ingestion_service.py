import logging
from dataclasses import dataclass
from enum import StrEnum

from api.db_services.inbound_message_db_service import InboundMessageDbService
from api.services.inbound_message_extractor import extract_inbound_messages

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

KAPSO_SOURCE = "kapso"


# --- MODELS -------------------------------------------------------------------


# What happened to a delivery; the router turns it into the JSON body of the 200.
class IngestionOutcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"


# Outcome plus how many messages were stored, handy for logs and tests.
@dataclass(frozen=True)
class IngestionResult:
    outcome: IngestionOutcome
    queued_events: int = 0


# --- SERVICE ------------------------------------------------------------------


# Fast path of the webhook: insert into the durable queue and return. Workers do the slow part.
class KapsoWebhookIngestionService:
    # Gets the queue injected, so tests can point it at any database.
    def __init__(self, inbound_messages: InboundMessageDbService) -> None:
        self._inbound_messages = inbound_messages

    # Stores every new message of a verified delivery; repeats are dropped by the database.
    async def ingest(self, raw_body: bytes, trace_id: str) -> IngestionResult:
        extracted = extract_inbound_messages(raw_body)
        if not extracted:
            return IngestionResult(IngestionOutcome.IGNORED)
        stored = 0
        for message in extracted:
            # 1. ON CONFLICT DO NOTHING inside enqueue makes Kapso retries harmless.
            was_new = await self._inbound_messages.enqueue(
                source=KAPSO_SOURCE,
                channel=message.channel,
                external_id=message.external_id,
                wa_id=message.wa_id,
                kind=message.kind,
                payload=message.payload,
                trace_id=trace_id,
            )
            stored += was_new
        outcome = IngestionOutcome.ACCEPTED if stored else IngestionOutcome.DUPLICATE
        return IngestionResult(outcome, stored)
