import asyncio
import logging

from api.services.event_dispatcher import ShardedEventDispatcher
from api.services.webhook_events import InboundMessageEvent, MessageStatusEvent
from tests.webhooks.conftest import (
    WEBHOOK_PATH,
    build_meta_body,
    build_text_message,
    signed_headers,
)

# --- SIGNATURE ----------------------------------------------------------------


# Unsigned requests are rejected and nothing is queued.
def test_missing_signature_is_rejected(client):
    body = build_meta_body([build_text_message("wamid.1")])

    response = client.post(WEBHOOK_PATH, content=body)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


# A signature made with another secret is rejected.
def test_wrong_signature_is_rejected(client):
    body = build_meta_body([build_text_message("wamid.1")])
    headers = signed_headers(body) | {"X-Webhook-Signature": "0" * 64}

    assert client.post(WEBHOOK_PATH, content=body, headers=headers).status_code == 401


# Changing the body after signing breaks the signature (it covers the raw bytes).
def test_tampered_body_is_rejected(client):
    body = build_meta_body([build_text_message("wamid.1")])
    headers = signed_headers(body)

    assert client.post(WEBHOOK_PATH, content=body + b" ", headers=headers).status_code == 401


# With no secret configured the endpoint fails closed instead of accepting unsigned traffic.
def test_missing_secret_fails_closed(make_client, webhook_settings):
    settings = webhook_settings.model_copy(update={"KAPSO_WEBHOOK_SECRET": None})
    body = build_meta_body([build_text_message("wamid.1")])

    response = make_client(settings).post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.status_code == 503


# --- INGESTION ----------------------------------------------------------------


# A valid delivery gets a fast 200 saying it was accepted.
def test_valid_delivery_is_accepted(client):
    body = build_meta_body([build_text_message("wamid.1")])

    response = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}


# The same delivery sent again (a Kapso retry) is acknowledged but not queued twice.
def test_same_idempotency_key_is_a_duplicate(client):
    body = build_meta_body([build_text_message("wamid.1")])
    headers = signed_headers(body)

    client.post(WEBHOOK_PATH, content=body, headers=headers)
    second = client.post(WEBHOOK_PATH, content=body, headers=headers)

    assert second.json() == {"status": "duplicate"}


# A new delivery key carrying an already seen message id is dropped at the event level.
def test_same_message_under_new_key_is_ignored(client):
    body = build_meta_body([build_text_message("wamid.1")])

    client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body, "key-1"))
    second = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body, "key-2"))

    assert second.json() == {"status": "ignored"}


# Signed but meaningless bodies get a 200 (a retry cannot fix them) and are ignored.
def test_garbage_body_is_ignored_with_200(client):
    body = b"not json"

    response = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}


# A full queue answers 503 + Retry-After; the retry is no duplicate and skips what already fit.
def test_full_queue_returns_503_and_retry_is_not_duplicate(client, runtime):
    messages = [build_text_message(f"wamid.{index}") for index in range(5)]
    body = build_meta_body(messages)
    headers = signed_headers(body)

    first = client.post(WEBHOOK_PATH, content=body, headers=headers)
    retry = client.post(WEBHOOK_PATH, content=body, headers=headers)

    assert first.status_code == 503
    assert "retry-after" in first.headers
    assert retry.status_code == 503
    assert runtime.dispatcher.pending_count() == 2


# --- DISPATCHER ---------------------------------------------------------------


# Records handled event ids, optionally failing the first N calls.
class RecordingHandler:
    event_type = InboundMessageEvent

    def __init__(self, failures_before_success: int = 0) -> None:
        self.handled_ids: list[str] = []
        self.remaining_failures = failures_before_success

    async def handle(self, event):
        if self.remaining_failures:
            self.remaining_failures -= 1
            raise RuntimeError("boom")
        self.handled_ids.append(event.message_id)


# Builds an inbound event for dispatcher tests.
def inbound(message_id: str, sender_id: str) -> InboundMessageEvent:
    return InboundMessageEvent(message_id, sender_id, "100", "text", "hola", "1")


async def no_sleep(_seconds: float) -> None:
    return None


# Events of one sender run in the order they arrived, even with several workers.
def test_same_sender_keeps_order():
    async def scenario():
        handler = RecordingHandler()
        dispatcher = ShardedEventDispatcher([handler], 4, 100, sleep=no_sleep)
        await dispatcher.start()
        for index in range(20):
            dispatcher.submit(inbound(f"m{index}", "same-sender"), "trace")
        await dispatcher.wait_until_idle()
        await dispatcher.stop()
        return handler.handled_ids

    assert asyncio.run(scenario()) == [f"m{index}" for index in range(20)]


# A failing handler is retried and the event finally succeeds.
def test_handler_failure_is_retried():
    async def scenario():
        handler = RecordingHandler(failures_before_success=2)
        dispatcher = ShardedEventDispatcher([handler], 1, 10, sleep=no_sleep)
        await dispatcher.start()
        dispatcher.submit(inbound("m1", "s"), "trace")
        await dispatcher.wait_until_idle()
        await dispatcher.stop()
        return handler.handled_ids

    assert asyncio.run(scenario()) == ["m1"]


# After all attempts fail the event is dropped loudly and the worker keeps serving others.
def test_poison_event_is_dropped_and_worker_survives(caplog):
    async def scenario():
        handler = RecordingHandler(failures_before_success=99)
        dispatcher = ShardedEventDispatcher([handler], 1, 10, sleep=no_sleep)
        await dispatcher.start()
        dispatcher.submit(inbound("m1", "s"), "trace")
        await dispatcher.wait_until_idle()
        handler.remaining_failures = 0
        dispatcher.submit(inbound("m2", "s"), "trace")
        await dispatcher.wait_until_idle()
        await dispatcher.stop()
        return handler.handled_ids

    with caplog.at_level(logging.ERROR):
        handled_ids = asyncio.run(scenario())

    assert handled_ids == ["m2"]
    assert "Event dropped after retries" in caplog.text


# Status events are routed to the status handler, not the message one.
def test_event_types_route_to_their_own_handler():
    class StatusHandler:
        event_type = MessageStatusEvent
        seen: list[str] = []

        async def handle(self, event):
            self.seen.append(event.status)

    async def scenario():
        status_handler = StatusHandler()
        dispatcher = ShardedEventDispatcher(
            [RecordingHandler(), status_handler], 2, 10, sleep=no_sleep
        )
        await dispatcher.start()
        dispatcher.submit(MessageStatusEvent("m1", "read", "user", "1"), "trace")
        await dispatcher.wait_until_idle()
        await dispatcher.stop()
        return status_handler.seen

    assert asyncio.run(scenario()) == ["read"]
