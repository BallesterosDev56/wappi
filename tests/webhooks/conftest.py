import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from api.app_factory import create_app
from api.core.settings import Settings
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.services.kapso_webhook_runtime import KapsoWebhookRuntime, build_kapso_webhook_runtime

# --- CONSTANTS ----------------------------------------------------------------

WEBHOOK_SECRET = "test-secret"
WEBHOOK_PATH = "/webhooks/kapso"
SENDER_ID = "573001112233"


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
def signed_headers(body: bytes, idempotency_key: str = "key-1") -> dict[str, str]:
    return {
        "X-Webhook-Signature": sign(body),
        "X-Idempotency-Key": idempotency_key,
        "Content-Type": "application/json",
    }


# --- FIXTURES -----------------------------------------------------------------


# Settings with a secret and tiny queues so saturation is easy to trigger.
@pytest.fixture
def webhook_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        KAPSO_WEBHOOK_SECRET=WEBHOOK_SECRET,
        WEBHOOK_WORKER_COUNT=1,
        WEBHOOK_QUEUE_MAX_SIZE_PER_WORKER=2,
        _env_file=None,
    )


# The real runtime (store, dispatcher, handlers) built from the test settings.
@pytest.fixture
def runtime(webhook_settings: Settings) -> KapsoWebhookRuntime:
    return build_kapso_webhook_runtime(webhook_settings)


# Builds an app around a runtime; the dispatcher is NOT started so events stay queued.
@pytest.fixture
def make_client(runtime: KapsoWebhookRuntime):
    def build(settings: Settings) -> TestClient:
        app = create_app(settings=settings, routers=[kapso_webhook_router])
        app.state.kapso_webhook_ingestion_service = runtime.ingestion_service
        return TestClient(app, raise_server_exceptions=False)

    return build


# Client with a configured secret.
@pytest.fixture
def client(make_client, webhook_settings: Settings) -> TestClient:
    return make_client(webhook_settings)
