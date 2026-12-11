import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from api.app_factory import create_app
from api.channels.whatsapp.meta_client import MetaClient
from api.core.settings import Settings
from api.routers.meta_webhook_router import meta_webhook_router
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService
from tests.webhooks.conftest import FakeInboundMessages

# --- CONSTANTS ----------------------------------------------------------------

APP_SECRET = "meta-app-secret"
VERIFY_TOKEN = "meta-verify-token"
SENDER = "573001112233"


# --- HELPERS ------------------------------------------------------------------


# A Meta body with one text message.
def meta_body() -> bytes:
    message = {"id": "wamid.M1", "from": SENDER, "type": "text", "text": {"body": "hola"}}
    change = {"field": "messages", "value": {"messages": [message]}}
    return json.dumps(
        {"object": "whatsapp_business_account", "entry": [{"changes": [change]}]}
    ).encode()


# Signs a body the way Meta does: "sha256=" plus the hex HMAC with the app secret.
def meta_signature(body: bytes, secret: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# --- FIXTURES -----------------------------------------------------------------


@pytest.fixture
def queue() -> FakeInboundMessages:
    return FakeInboundMessages()


@pytest.fixture
def meta_client(queue: FakeInboundMessages) -> TestClient:
    settings = Settings(
        APP_ENV="test",
        META_APP_SECRET=APP_SECRET,
        META_WEBHOOK_VERIFY_TOKEN=VERIFY_TOKEN,
        _env_file=None,
    )
    app = create_app(settings=settings, routers=[meta_webhook_router])
    app.state.kapso_webhook_ingestion_service = KapsoWebhookIngestionService(queue)  # type: ignore[arg-type]
    return TestClient(app, raise_server_exceptions=False)


# --- TESTS --------------------------------------------------------------------


def test_handshake_echoes_challenge_with_right_token(meta_client: TestClient) -> None:
    params = {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "12345"}
    response = meta_client.get("/webhooks/meta", params=params)
    assert (response.status_code, response.text) == (200, "12345")


def test_handshake_refuses_wrong_token(meta_client: TestClient) -> None:
    params = {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"}
    assert meta_client.get("/webhooks/meta", params=params).status_code == 403


def test_signed_post_queues_the_message(
    meta_client: TestClient, queue: FakeInboundMessages
) -> None:
    body = meta_body()
    headers = {"X-Hub-Signature-256": meta_signature(body), "Content-Type": "application/json"}
    response = meta_client.post("/webhooks/meta", content=body, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}


def test_bad_signature_is_rejected(meta_client: TestClient) -> None:
    body = meta_body()
    headers = {
        "X-Hub-Signature-256": meta_signature(body, "other"),
        "Content-Type": "application/json",
    }
    assert meta_client.post("/webhooks/meta", content=body, headers=headers).status_code == 401


def test_missing_signature_is_rejected(meta_client: TestClient) -> None:
    assert meta_client.post("/webhooks/meta", content=meta_body()).status_code == 401


def test_without_app_secret_the_endpoint_refuses_traffic() -> None:
    app = create_app(
        settings=Settings(APP_ENV="test", _env_file=None), routers=[meta_webhook_router]
    )
    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/webhooks/meta", content=b"{}").status_code == 503


@pytest.mark.asyncio
async def test_meta_client_posts_to_the_graph_api_with_bearer_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport, headers={"Authorization": "Bearer tok"})
    client = MetaClient("tok", "999", "v25.0", http_client)
    await client.send_message({"messaging_product": "whatsapp"})
    await client.mark_read_and_typing("wamid.X")
    assert str(seen[0].url) == "https://graph.facebook.com/v25.0/999/messages"
    assert seen[0].headers["Authorization"] == "Bearer tok"
    assert json.loads(seen[1].content)["typing_indicator"] == {"type": "text"}
