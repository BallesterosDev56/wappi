import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app_factory import create_app
from api.core.settings import Settings
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService

# --- CONSTANTS ----------------------------------------------------------------

WEBHOOK_SECRET = "test-secret"
WEBHOOK_PATH = "/webhooks/kapso"
SENDER_ID = "573001112233"


# --- MODELS -------------------------------------------------------------------


# In-memory stand-in for the queue service: remembers what was enqueued and drops repeats.
@dataclass
class FakeInboundMessages:
    stored: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)

    # Same contract as the real service: False when (source, external_id) was already there.
    async def enqueue(self, *, source: str, external_id: str, **fields: Any) -> bool:
        key = (source, external_id)
        if key in self.stored:
            return False
        self.stored[key] = fields
        return True


# --- HELPERS ------------------------------------------------------------------


# Builds a Meta style body with the given messages and statuses.
def build_meta_body(
    messages: list[dict] | None = None, statuses: list[dict] | None = None
) -> bytes:
    value = {
        "metadata": {"phone_number_id": "100"},
        "messages": messages or [],
        "statuses": statuses or [],
    }
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": value}]}],
    }
    return json.dumps(payload).encode()


# One text message from the default sender.
def build_text_message(message_id: str, sender_id: str = SENDER_ID) -> dict:
    return {
        "id": message_id,
        "from": sender_id,
        "timestamp": "1",
        "type": "text",
        "text": {"body": "hola"},
    }


# Signs a body the way Kapso does: bare hex HMAC-SHA256.
def sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# Headers for a correctly signed delivery.
def signed_headers(body: bytes) -> dict[str, str]:
    return {"X-Webhook-Signature": sign(body), "Content-Type": "application/json"}


# --- FIXTURES -----------------------------------------------------------------


# Settings with a secret configured and no database involved.
@pytest.fixture
def webhook_settings() -> Settings:
    return Settings(APP_ENV="test", KAPSO_WEBHOOK_SECRET=WEBHOOK_SECRET, _env_file=None)


# The fake queue the webhook writes to in these tests.
@pytest.fixture
def fake_inbound_messages() -> FakeInboundMessages:
    return FakeInboundMessages()


# Builds an app around the fake queue; no Postgres needed.
@pytest.fixture
def make_client(fake_inbound_messages: FakeInboundMessages):
    def build(settings: Settings) -> TestClient:
        app = create_app(settings=settings, routers=[kapso_webhook_router])
        app.state.kapso_webhook_ingestion_service = KapsoWebhookIngestionService(
            fake_inbound_messages  # type: ignore[arg-type]
        )
        return TestClient(app, raise_server_exceptions=False)

    return build


# Client with a configured secret.
@pytest.fixture
def client(make_client, webhook_settings: Settings) -> TestClient:
    return make_client(webhook_settings)
