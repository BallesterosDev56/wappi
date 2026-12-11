import json
import logging
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from api.schemas.meta_webhook_payload import MetaMessage, MetaWebhookPayload

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

MESSAGES_FIELD = "messages"
TEXT_CHANNEL = "whatsapp_text"
VOICE_NOTE_CHANNEL = "whatsapp_voice_note"
AUDIO_TYPE = "audio"
LIST_REPLY_TYPE = "list_reply"
TEXT_KIND = "text"
AUDIO_KIND = "audio"
LIST_REPLY_KIND = "list_reply"
KAPSO_MESSAGE_FIELD = "message"
KAPSO_METADATA_FIELD = "kapso"
KAPSO_DIRECTION_FIELD = "direction"
KAPSO_INBOUND_DIRECTION = "inbound"


# --- MODELS -------------------------------------------------------------------


# One inbound WhatsApp message ready to enqueue, keeping Meta's raw dict as the payload.
@dataclass(frozen=True)
class ExtractedMessage:
    external_id: str
    wa_id: str
    channel: str
    kind: str
    payload: dict[str, Any]


# --- HELPERS ------------------------------------------------------------------


# Picks the queue channel and kind of a message from its Meta type.
def classify(message: MetaMessage) -> tuple[str, str]:
    if message.type == AUDIO_TYPE:
        return VOICE_NOTE_CHANNEL, AUDIO_KIND
    if message.interactive is not None and message.interactive.type == LIST_REPLY_TYPE:
        return TEXT_CHANNEL, LIST_REPLY_KIND
    return TEXT_CHANNEL, TEXT_KIND


# Turns one raw Meta message into an ExtractedMessage, or None when it has no id or sender.
def to_extracted_message(raw_message: dict[str, Any]) -> ExtractedMessage | None:
    try:
        message = MetaMessage.model_validate(raw_message)
    except ValidationError:
        return None
    # 1. from_user_id is the fallback for users who hide their phone number.
    wa_id = message.sender_phone or message.sender_user_id
    if not message.id or not wa_id:
        return None
    channel, kind = classify(message)
    return ExtractedMessage(message.id, wa_id, channel, kind, raw_message)


# --- EXTRACTORS ---------------------------------------------------------------


# Reads a Kapso payload v2 ({"message": {...}}); returns None when the body is not that shape.
def extract_kapso_messages(raw_payload: Any) -> list[ExtractedMessage] | None:
    if not isinstance(raw_payload, dict):
        return None
    raw_message = raw_payload.get(KAPSO_MESSAGE_FIELD)
    if not isinstance(raw_message, dict):
        return None
    # 1. Kapso also posts our own outbound messages; answering those would loop forever.
    kapso_metadata = raw_message.get(KAPSO_METADATA_FIELD) or {}
    if kapso_metadata.get(KAPSO_DIRECTION_FIELD) != KAPSO_INBOUND_DIRECTION:
        return []
    item = to_extracted_message(raw_message)
    return [item] if item is not None else []


# Reads a Meta payload forwarded untouched; statuses and bad shapes give [].
def extract_meta_messages(raw_payload: Any) -> list[ExtractedMessage]:
    # 1. The signature already passed, so a bad body is a sender bug; retrying cannot fix it.
    try:
        MetaWebhookPayload.model_validate(raw_payload)
    except ValidationError:
        logger.warning("Webhook body is neither a Kapso v2 nor a Meta payload; ignoring it")
        return []

    extracted: list[ExtractedMessage] = []
    for entry in raw_payload.get("entry") or []:
        for change in entry.get("changes") or []:
            # 2. Other fields (template updates, account alerts...) are not ours to handle.
            if change.get("field") != MESSAGES_FIELD:
                continue
            for raw_message in (change.get("value") or {}).get("messages") or []:
                item = to_extracted_message(raw_message)
                if item is not None:
                    extracted.append(item)
    return extracted


# Reads the raw webhook body: Kapso v2 is the primary flow and the Meta payload is the fallback.
def extract_inbound_messages(raw_body: bytes) -> list[ExtractedMessage]:
    try:
        raw_payload = json.loads(raw_body)
    except ValueError:
        logger.warning("Webhook body is not valid JSON; ignoring it")
        return []
    kapso_messages = extract_kapso_messages(raw_payload)
    if kapso_messages is not None:
        return kapso_messages
    return extract_meta_messages(raw_payload)
