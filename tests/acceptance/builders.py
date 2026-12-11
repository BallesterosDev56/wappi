import hashlib
import hmac
import json
import uuid
from typing import Any

import psycopg

# --- CONSTANTS ----------------------------------------------------------------

WEBHOOK_SECRET = "acceptance-webhook-secret"
SIGNATURE_HEADER = "X-Webhook-Signature"
IDEMPOTENCY_KEY_HEADER = "X-Idempotency-Key"
TRACE_ID_HEADER = "X-Trace-Id"
WEBHOOK_PATH = "/webhooks/kapso"
TEST_TOKEN_ENCRYPTION_KEY = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="


# --- META PAYLOADS ------------------------------------------------------------


# A WhatsApp text message the way Meta sends it inside the webhook body.
def text_message(wamid: str, wa_id: str, body: str) -> dict[str, Any]:
    return {
        "id": wamid,
        "from": wa_id,
        "timestamp": "1765400000",
        "type": "text",
        "text": {"body": body},
    }


# A WhatsApp voice note; the media id is what the transcriber downloads.
def audio_message(wamid: str, wa_id: str, media_id: str = "media-1") -> dict[str, Any]:
    return {
        "id": wamid,
        "from": wa_id,
        "timestamp": "1765400000",
        "type": "audio",
        "audio": {"id": media_id, "mime_type": "audio/ogg; codecs=opus", "voice": True},
    }


# A tap on an interactive list row, e.g. reply_id "opt:p2" or "addr:a1".
def list_reply_message(wamid: str, wa_id: str, reply_id: str, title: str) -> dict[str, Any]:
    return {
        "id": wamid,
        "from": wa_id,
        "timestamp": "1765400000",
        "type": "interactive",
        "interactive": {"type": "list_reply", "list_reply": {"id": reply_id, "title": title}},
    }


# The full Meta webhook envelope Kapso forwards, as raw bytes ready to sign.
def meta_webhook_body(messages: list[dict[str, Any]]) -> bytes:
    envelope = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": "100"},
                            "messages": messages,
                        },
                    }
                ],
            }
        ],
    }
    return json.dumps(envelope).encode()


# Signs a body the way Kapso does: hex HMAC-SHA256 of the raw bytes.
def sign_body(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# Headers for a correctly signed webhook request.
def signed_headers(body: bytes, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json", SIGNATURE_HEADER: sign_body(body)}
    if idempotency_key:
        headers[IDEMPOTENCY_KEY_HEADER] = idempotency_key
    return headers


# --- DATABASE SEEDS -----------------------------------------------------------


# Inserts a user plus its WhatsApp identity and returns the user id.
def seed_user(
    connection: psycopg.Connection, wa_id: str, rappi_user_id: str | None = None
) -> uuid.UUID:
    user_id = uuid.uuid4()
    connection.execute(
        "INSERT INTO users (id, rappi_user_id) VALUES (%s, %s)", (user_id, rappi_user_id)
    )
    connection.execute(
        "INSERT INTO user_identities (user_id, channel, kind, value) "
        "VALUES (%s, 'whatsapp', 'wa_id', %s)",
        (user_id, wa_id),
    )
    return user_id


# Inserts one inbound message row directly and returns its id.
def seed_inbound_message(
    connection: psycopg.Connection,
    user_id: uuid.UUID,
    external_id: str,
    status: str = "queued",
    kind: str = "text",
    payload: dict[str, Any] | None = None,
    received_seconds_ago: int = 0,
) -> int:
    row = connection.execute(
        """
        INSERT INTO inbound_messages
            (source, channel, external_id, user_id, kind, payload, status, trace_id, received_at)
        VALUES ('kapso', 'whatsapp_text', %s, %s, %s, %s, %s, %s,
                now() - make_interval(secs => %s))
        RETURNING id
        """,
        (
            external_id,
            user_id,
            kind,
            json.dumps(payload or {"text": {"body": "hola"}}),
            status,
            uuid.uuid4().hex,
            received_seconds_ago,
        ),
    ).fetchone()
    return row[0]


# Status of one inbound message, for asserting queue transitions.
def inbound_status(connection: psycopg.Connection, message_id: int) -> str:
    return connection.execute(
        "SELECT status FROM inbound_messages WHERE id = %s", (message_id,)
    ).fetchone()[0]
