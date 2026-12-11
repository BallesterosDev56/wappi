import logging

from api.services.webhook_events import InboundMessageEvent, MessageStatusEvent, WebhookEvent

logger = logging.getLogger(__name__)


# Placeholder for the Wappi logic: it only logs ids today; fill the body to answer users.
class InboundMessageHandler:
    event_type = InboundMessageEvent

    # Handles one inbound message; keep it idempotent-safe because retries can repeat it.
    async def handle(self, event: WebhookEvent) -> None:
        assert isinstance(event, InboundMessageEvent)
        logger.info("Inbound message id=%s type=%s", event.message_id, event.message_type)


# Placeholder for delivery updates (sent, delivered, read, failed) of messages we sent.
class MessageStatusHandler:
    event_type = MessageStatusEvent

    # Handles one status update; today it only logs.
    async def handle(self, event: WebhookEvent) -> None:
        assert isinstance(event, MessageStatusEvent)
        logger.info("Message status id=%s status=%s", event.message_id, event.status)
