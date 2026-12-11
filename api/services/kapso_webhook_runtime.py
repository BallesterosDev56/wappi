from dataclasses import dataclass

from api.core.settings import Settings
from api.db_services.processed_event_db_service import build_processed_event_db_service
from api.services.event_dispatcher import ShardedEventDispatcher
from api.services.event_handlers import InboundMessageHandler, MessageStatusHandler
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService


# The webhook's long-lived pieces: the service the router calls and the dispatcher to run.
@dataclass(frozen=True)
class KapsoWebhookRuntime:
    ingestion_service: KapsoWebhookIngestionService
    dispatcher: ShardedEventDispatcher


# Wires the real parts together; this is the only place that picks concrete implementations.
def build_kapso_webhook_runtime(settings: Settings) -> KapsoWebhookRuntime:
    idempotency_store = build_processed_event_db_service(settings.PROCESSED_EVENT_TTL_SECONDS)
    dispatcher = ShardedEventDispatcher(
        handlers=[InboundMessageHandler(), MessageStatusHandler()],
        worker_count=settings.WEBHOOK_WORKER_COUNT,
        max_queue_size_per_worker=settings.WEBHOOK_QUEUE_MAX_SIZE_PER_WORKER,
    )
    ingestion_service = KapsoWebhookIngestionService(idempotency_store, dispatcher)
    return KapsoWebhookRuntime(ingestion_service=ingestion_service, dispatcher=dispatcher)
