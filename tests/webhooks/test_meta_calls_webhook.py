import asyncio
import hashlib
import hmac
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import pytest_asyncio

from api.app_factory import create_app
from api.core.settings import Settings
from api.routers.meta_webhook_router import meta_webhook_router
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService
from api.voice.receiver import VoiceCallReceiver
from api.voice.session_contracts import NegotiatedMedia, VoiceCall
from tests.webhooks.conftest import FakeInboundMessages

# --- CONSTANTS ----------------------------------------------------------------

APP_SECRET = "meta-app-secret"
PHONE_NUMBER_ID = "555000"
OTHER_PHONE_NUMBER_ID = "999999"
CALLER_WA_ID = "573001112233"
WEBHOOK_PATH = "/webhooks/meta"
OFFER_SDP = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
ANSWER_SDP = "v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"


# --- MODELS -------------------------------------------------------------------


# Fake calls API: records actions, and can hold pre_accept until the test releases it.
@dataclass
class FakeCallsClient:
    actions: list[tuple[str, str]] = field(default_factory=list)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    # Waits for the test to release it, so we can prove the webhook did not wait for us.
    async def pre_accept(self, call_id: str, sdp: str) -> None:
        await self.release.wait()
        self.actions.append(("pre_accept", call_id))

    # Records the accept.
    async def accept(self, call_id: str, sdp: str) -> None:
        self.actions.append(("accept", call_id))

    # Records the reject.
    async def reject(self, call_id: str) -> None:
        self.actions.append(("reject", call_id))

    # Records the terminate.
    async def terminate(self, call_id: str) -> None:
        self.actions.append(("terminate", call_id))


# Always returns the same answer SDP and a dummy connection.
class FakeNegotiator:
    # Pretends to negotiate media for the offer.
    async def negotiate(self, offer_sdp: str) -> NegotiatedMedia:
        return NegotiatedMedia(ANSWER_SDP, object())

    # Nothing to free in the fake.
    async def close(self, media: NegotiatedMedia) -> None:
        return None


# In-memory call_sessions table: dedupes call ids and remembers each status.
@dataclass
class FakeCallSessions:
    status: dict[str, str] = field(default_factory=dict)

    # True only the first time a call id shows up.
    async def create_if_new(self, *, call_id: str, source: str, **_: Any) -> bool:
        if call_id in self.status:
            return False
        self.status[call_id] = "accepting"
        return True

    # No other open calls in these tests.
    async def count_open(self) -> int:
        return 1

    # Records the call as active.
    async def mark_active(self, call_id: str, **_: Any) -> None:
        self.status[call_id] = "active"

    # Records the call as ended.
    async def mark_ended(self, call_id: str, end_reason: str) -> bool:
        self.status[call_id] = "ended"
        return True

    # Records the call as rejected.
    async def mark_rejected(self, call_id: str, reason: str) -> None:
        self.status[call_id] = "rejected"


# Gives every caller the same made-up user id.
class FakeCallers:
    # Resolves any caller to one fixed uuid.
    async def resolve_caller(self, **_: Any) -> uuid.UUID:
        return uuid.UUID(int=1)


# Records launched calls instead of running a voice pipeline.
@dataclass
class FakeLauncher:
    launched: list[VoiceCall] = field(default_factory=list)

    # Always able to launch in tests.
    def can_launch(self) -> bool:
        return True

    # Remembers the launched call.
    async def launch(self, call: VoiceCall) -> None:
        self.launched.append(call)

    # Nothing running to stop.
    async def stop(self, call_id: str, end_reason: str) -> None:
        return None


# Everything a test needs to post webhooks and look at what happened.
@dataclass
class MetaCallsHarness:
    client: httpx.AsyncClient
    receiver: VoiceCallReceiver
    calls: FakeCallsClient
    launcher: FakeLauncher
    queue: FakeInboundMessages


# --- HELPERS ------------------------------------------------------------------


# One Meta "calls" change for our number with the given call items.
def calls_change(calls: list[dict], phone_number_id: str = PHONE_NUMBER_ID) -> dict:
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "15550000000", "phone_number_id": phone_number_id},
        "contacts": [{"profile": {"name": "Tester"}, "wa_id": CALLER_WA_ID}],
        "calls": calls,
    }
    return {"field": "calls", "value": value}


# A user-initiated connect event carrying an SDP offer.
def connect_call(call_id: str) -> dict:
    return {
        "id": call_id,
        "to": "15550000000",
        "from": CALLER_WA_ID,
        "event": "connect",
        "timestamp": "1700000000",
        "direction": "USER_INITIATED",
        "session": {"sdp_type": "offer", "sdp": OFFER_SDP},
    }


# One Meta "messages" change with a single text message.
def messages_change(message_id: str) -> dict:
    message = {"id": message_id, "from": CALLER_WA_ID, "type": "text", "text": {"body": "hola"}}
    value = {"metadata": {"phone_number_id": PHONE_NUMBER_ID}, "messages": [message]}
    return {"field": "messages", "value": value}


# Wraps changes into the whole Meta webhook envelope.
def meta_body(*changes: dict) -> bytes:
    entry = {"id": "WABA", "changes": list(changes)}
    return json.dumps({"object": "whatsapp_business_account", "entry": [entry]}).encode()


# Headers Meta sends: "sha256=" plus the hex HMAC of the raw body.
def signed(body: bytes, secret: str = APP_SECRET) -> dict[str, str]:
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": signature, "Content-Type": "application/json"}


# --- FIXTURES -----------------------------------------------------------------


# App with the Meta router, a fake queue and a real receiver wired to fakes.
@pytest_asyncio.fixture
async def harness() -> AsyncIterator[MetaCallsHarness]:
    settings = Settings(APP_ENV="test", META_APP_SECRET=APP_SECRET, _env_file=None)
    queue = FakeInboundMessages()
    calls, launcher = FakeCallsClient(), FakeLauncher()
    receiver = VoiceCallReceiver(
        calls=calls,
        negotiator=FakeNegotiator(),
        call_sessions=FakeCallSessions(),
        callers=FakeCallers(),
        launcher=launcher,
        allowed_ids={CALLER_WA_ID},
        phone_number_id=PHONE_NUMBER_ID,
        max_concurrent_calls=4,
    )
    app = create_app(settings=settings, routers=[meta_webhook_router])
    app.state.kapso_webhook_ingestion_service = KapsoWebhookIngestionService(queue)  # type: ignore[arg-type]
    app.state.voice_call_receiver = receiver
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield MetaCallsHarness(client, receiver, calls, launcher, queue)


# --- TESTS --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connect_answers_200_before_accept_then_reaches_receiver(
    harness: MetaCallsHarness,
) -> None:
    body = meta_body(calls_change([connect_call("wacid.1")]))
    response = await harness.client.post(WEBHOOK_PATH, content=body, headers=signed(body))
    # 1. The 200 came back while pre_accept is still blocked, so the webhook never awaited it.
    assert response.status_code == 200
    assert harness.calls.actions == []
    harness.calls.release.set()
    await harness.receiver.drain()
    assert harness.calls.actions == [("pre_accept", "wacid.1"), ("accept", "wacid.1")]
    assert [call.call_id for call in harness.launcher.launched] == ["wacid.1"]
    assert harness.queue.stored == {}


@pytest.mark.asyncio
async def test_mixed_batch_stores_messages_and_answers_the_call(
    harness: MetaCallsHarness,
) -> None:
    harness.calls.release.set()
    body = meta_body(messages_change("wamid.M1"), calls_change([connect_call("wacid.2")]))
    response = await harness.client.post(WEBHOOK_PATH, content=body, headers=signed(body))
    await harness.receiver.drain()
    assert response.json() == {"status": "accepted"}
    assert list(harness.queue.stored) == [("kapso", "wamid.M1")]
    assert ("accept", "wacid.2") in harness.calls.actions


@pytest.mark.asyncio
async def test_calls_for_another_number_are_ignored(harness: MetaCallsHarness) -> None:
    harness.calls.release.set()
    change = calls_change([connect_call("wacid.3")], phone_number_id=OTHER_PHONE_NUMBER_ID)
    body = meta_body(change)
    response = await harness.client.post(WEBHOOK_PATH, content=body, headers=signed(body))
    await harness.receiver.drain()
    assert response.status_code == 200
    assert harness.calls.actions == []
    assert harness.launcher.launched == []


@pytest.mark.asyncio
async def test_business_initiated_calls_are_ignored(harness: MetaCallsHarness) -> None:
    harness.calls.release.set()
    call = {**connect_call("wacid.4"), "direction": "BUSINESS_INITIATED"}
    body = meta_body(calls_change([call]))
    await harness.client.post(WEBHOOK_PATH, content=body, headers=signed(body))
    await harness.receiver.drain()
    assert harness.calls.actions == []


@pytest.mark.asyncio
async def test_bad_signature_is_rejected_and_nothing_runs(harness: MetaCallsHarness) -> None:
    body = meta_body(calls_change([connect_call("wacid.5")]))
    response = await harness.client.post(
        WEBHOOK_PATH, content=body, headers=signed(body, secret="wrong")
    )
    await harness.receiver.drain()
    assert response.status_code == 401
    assert harness.calls.actions == []
