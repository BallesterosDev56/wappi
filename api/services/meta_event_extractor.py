import json
import logging

from pydantic import ValidationError

from api.schemas.meta_webhook_payload import (
    MetaChangeValue,
    MetaMessage,
    MetaStatus,
    MetaWebhookPayload,
)
from api.services.webhook_events import InboundMessageEvent, MessageStatusEvent, WebhookEvent

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

MESSAGES_FIELD = "messages"


# --- HELPERS ------------------------------------------------------------------


# Turns one Meta message into our event, or None when it lacks an id or a sender.
def to_inbound_event(message: MetaMessage, change_value: MetaChangeValue) -> WebhookEvent | None:
    # 1. BSUID (from_user_id) is the fallback for users who hide their phone number.
    sender_id = message.sender_phone or message.sender_user_id
    if not message.id or not sender_id:
        return None
    phone_number_id = change_value.metadata.phone_number_id if change_value.metadata else None
    return InboundMessageEvent(
        message_id=message.id,
        sender_id=sender_id,
        phone_number_id=phone_number_id,
        message_type=message.type or "unknown",
        text=message.text.body if message.text else None,
        timestamp=message.timestamp,
    )


# Turns one Meta status into our event, or None when it lacks the fields we need.
def to_status_event(status: MetaStatus) -> WebhookEvent | None:
    if not status.id or not status.status or not status.recipient_id:
        return None
    return MessageStatusEvent(
        message_id=status.id,
        status=status.status,
        recipient_id=status.recipient_id,
        timestamp=status.timestamp,
    )


# --- EXTRACTOR ----------------------------------------------------------------


# Reads the raw webhook body and returns the events inside; bad or unknown shapes return [].
def extract_events(raw_body: bytes) -> list[WebhookEvent]:
    # 1. The signature already passed, so a bad body is a sender bug; retrying cannot fix it.
    try:
        payload = MetaWebhookPayload.model_validate(json.loads(raw_body))
    except (ValueError, ValidationError):
        logger.warning("Webhook body is not a valid Meta payload; ignoring it")
        return []

    events: list[WebhookEvent] = []
    for entry in payload.entry:
        for change in entry.changes:
            # 2. Other fields (template updates, account alerts...) are not ours to handle yet.
            if change.field != MESSAGES_FIELD or change.value is None:
                continue
            for message in change.value.messages:
                inbound_event = to_inbound_event(message, change.value)
                if inbound_event is not None:
                    events.append(inbound_event)
            for status in change.value.statuses:
                status_event = to_status_event(status)
                if status_event is not None:
                    events.append(status_event)
    return events
