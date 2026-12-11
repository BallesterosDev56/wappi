import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import psycopg
import pytest

from tests.acceptance.builders import (
    SIGNATURE_HEADER,
    TRACE_ID_HEADER,
    WEBHOOK_PATH,
    WEBHOOK_SECRET,
    audio_message,
    inbound_status,
    list_reply_message,
    meta_webhook_body,
    seed_inbound_message,
    seed_user,
    signed_headers,
    text_message,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

WA_ID = "573001112233"
STALE_AFTER_S = 60
MAX_ATTEMPTS = 3
CONCURRENT_USERS = 20
OLD_IN_MEMORY_VARS = (
    "WEBHOOK_WORKER_COUNT",
    "WEBHOOK_QUEUE_MAX_SIZE_PER_WORKER",
    "PROCESSED_EVENT_TTL_SECONDS",
)


# --- HELPERS ------------------------------------------------------------------


# The single inbound row stored for a wamid, as a dict.
def inbound_row(connection: psycopg.Connection, wamid: str) -> dict[str, Any] | None:
    cursor = connection.execute(
        "SELECT source, channel, kind, status, payload, trace_id, user_id "
        "FROM inbound_messages WHERE external_id = %s",
        (wamid,),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(zip([column.name for column in cursor.description], row, strict=True))


# Backdates a processing message's lock, as if its worker died long ago.
def make_lock_stale(connection: psycopg.Connection, message_id: int, attempts: int) -> None:
    connection.execute(
        "UPDATE inbound_messages SET status = 'processing', attempts = %s, "
        "locked_at = now() - interval '61 seconds' WHERE id = %s",
        (attempts, message_id),
    )


# Makes a requeued message claimable right away, whatever backoff the service chose.
def make_available_now(connection: psycopg.Connection, message_id: int) -> None:
    connection.execute(
        "UPDATE inbound_messages SET available_at = now() - interval '1 second' WHERE id = %s",
        (message_id,),
    )


# --- FIXTURES -----------------------------------------------------------------


# The real app built against the test database, with background workers off.
@pytest.fixture
async def client(database_url: str) -> AsyncIterator[httpx.AsyncClient]:
    from api.core.settings import Settings
    from api.main import build_application

    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=database_url,
        KAPSO_WEBHOOK_SECRET=WEBHOOK_SECRET,
    )
    app = build_application(settings, start_workers=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


# The queue service on the test database.
@pytest.fixture
def inbound_service(session_factory: Any) -> Any:
    from api.db_services.inbound_message_db_service import InboundMessageDbService

    return InboundMessageDbService(session_factory)


# --- TESTS: WEBHOOK -----------------------------------------------------------


# A bad signature is rejected and nothing is stored.
async def test_bad_signature_returns_401_and_stores_nothing(
    client: httpx.AsyncClient, db_connection: psycopg.Connection
) -> None:
    body = meta_webhook_body([text_message("wamid.bad", WA_ID, "hola")])
    response = await client.post(WEBHOOK_PATH, content=body, headers={SIGNATURE_HEADER: "deadbeef"})
    assert response.status_code == 401
    assert inbound_row(db_connection, "wamid.bad") is None


# A valid text message is stored queued with the raw payload and the response's trace id.
async def test_valid_text_message_is_inserted_and_acknowledged(
    client: httpx.AsyncClient, db_connection: psycopg.Connection
) -> None:
    message = text_message("wamid.ok", WA_ID, "quiero algo picante")
    body = meta_webhook_body([message])
    response = await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    assert response.status_code == 200
    row = inbound_row(db_connection, "wamid.ok")
    assert row is not None
    assert (row["source"], row["channel"], row["kind"], row["status"]) == (
        "kapso",
        "whatsapp_text",
        "text",
        "queued",
    )
    assert row["payload"] == message
    assert row["trace_id"] == response.headers[TRACE_ID_HEADER]


# The sender gets a user and a whatsapp/wa_id identity the first time they write.
async def test_first_message_creates_user_identity(
    client: httpx.AsyncClient, db_connection: psycopg.Connection
) -> None:
    body = meta_webhook_body([text_message("wamid.new", WA_ID, "hola")])
    await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    identity = db_connection.execute(
        "SELECT user_id FROM user_identities WHERE channel = 'whatsapp' AND kind = 'wa_id' "
        "AND value = %s",
        (WA_ID,),
    ).fetchone()
    assert identity is not None
    assert inbound_row(db_connection, "wamid.new")["user_id"] == identity[0]


# Kapso retries with the same wamid: only one row survives and both calls get 200.
async def test_same_wamid_twice_leaves_one_row(
    client: httpx.AsyncClient, db_connection: psycopg.Connection
) -> None:
    body = meta_webhook_body([text_message("wamid.twice", WA_ID, "hola")])
    first = await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    second = await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    assert (first.status_code, second.status_code) == (200, 200)
    count = db_connection.execute(
        "SELECT count(*) FROM inbound_messages WHERE external_id = 'wamid.twice'"
    ).fetchone()[0]
    assert count == 1


# Voice notes and list taps are stored with their own channel and kind.
async def test_audio_and_list_reply_get_their_channel_and_kind(
    client: httpx.AsyncClient, db_connection: psycopg.Connection
) -> None:
    body = meta_webhook_body(
        [
            audio_message("wamid.voice", WA_ID),
            list_reply_message("wamid.tap", WA_ID, "opt:p2", "Tacos al pastor"),
        ]
    )
    await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    voice = inbound_row(db_connection, "wamid.voice")
    tap = inbound_row(db_connection, "wamid.tap")
    assert (voice["channel"], voice["kind"]) == ("whatsapp_voice_note", "audio")
    assert (tap["channel"], tap["kind"]) == ("whatsapp_text", "list_reply")


# The in-memory queue settings are gone; WORKER_COUNT drives the Postgres worker pool.
def test_in_memory_queue_settings_are_gone() -> None:
    from api.core.settings import Settings

    for name in OLD_IN_MEMORY_VARS:
        assert name not in Settings.model_fields, f"{name} belongs to the old in-memory queue"
    assert "WORKER_COUNT" in Settings.model_fields


# --- TESTS: QUEUE -------------------------------------------------------------


# enqueue reports whether the row was new, so duplicates are visible to the caller.
async def test_enqueue_reports_duplicates(inbound_service: Any) -> None:
    arguments = {
        "source": "kapso",
        "channel": "whatsapp_text",
        "external_id": "wamid.enq",
        "wa_id": WA_ID,
        "kind": "text",
        "payload": text_message("wamid.enq", WA_ID, "hola"),
        "trace_id": "a" * 32,
    }
    assert await inbound_service.enqueue(**arguments) is True
    assert await inbound_service.enqueue(**arguments) is False


# Claiming takes the oldest queued message, bumps attempts and carries what the worker needs.
async def test_claim_returns_oldest_message_with_context(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, WA_ID)
    first_id = seed_inbound_message(db_connection, user_id, "wamid.c1")
    seed_inbound_message(db_connection, user_id, "wamid.c2")
    claimed = await inbound_service.claim_next()
    assert claimed.id == first_id
    assert (claimed.user_id, claimed.wa_id, claimed.external_id) == (user_id, WA_ID, "wamid.c1")
    assert claimed.attempts == 1
    assert claimed.trace_id
    assert inbound_status(db_connection, first_id) == "processing"


# A user never has two messages in processing: the second waits until the first is done.
async def test_user_messages_are_processed_one_at_a_time(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, WA_ID)
    first_id = seed_inbound_message(db_connection, user_id, "wamid.o1")
    second_id = seed_inbound_message(db_connection, user_id, "wamid.o2")
    claimed = await inbound_service.claim_next()
    assert claimed.id == first_id
    assert await inbound_service.claim_next() is None
    await inbound_service.mark_done(first_id)
    assert inbound_status(db_connection, first_id) == "done"
    assert (await inbound_service.claim_next()).id == second_id


# A message stuck in processing for more than 60 s goes back to queued.
async def test_stale_processing_message_returns_to_queued(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, WA_ID)
    message_id = seed_inbound_message(db_connection, user_id, "wamid.stale")
    make_lock_stale(db_connection, message_id, attempts=1)
    requeued = await inbound_service.requeue_stale(
        stale_after_s=STALE_AFTER_S, max_attempts=MAX_ATTEMPTS
    )
    assert requeued == 1
    assert inbound_status(db_connection, message_id) == "queued"


# A stale message that already used its 3 attempts is failed, not retried.
async def test_stale_message_on_last_attempt_fails(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, WA_ID)
    message_id = seed_inbound_message(db_connection, user_id, "wamid.dead")
    make_lock_stale(db_connection, message_id, attempts=MAX_ATTEMPTS)
    await inbound_service.requeue_stale(stale_after_s=STALE_AFTER_S, max_attempts=MAX_ATTEMPTS)
    assert inbound_status(db_connection, message_id) == "failed"


# Failing three times in a row ends in failed with the last error kept.
async def test_third_failed_attempt_marks_message_failed(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, WA_ID)
    message_id = seed_inbound_message(db_connection, user_id, "wamid.retry")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        make_available_now(db_connection, message_id)
        claimed = await inbound_service.claim_next(max_attempts=MAX_ATTEMPTS)
        assert claimed is not None and claimed.attempts == attempt
        await inbound_service.mark_failed_attempt(message_id, f"boom {attempt}")
    assert inbound_status(db_connection, message_id) == "failed"
    make_available_now(db_connection, message_id)
    assert await inbound_service.claim_next(max_attempts=MAX_ATTEMPTS) is None
    last_error = db_connection.execute(
        "SELECT last_error FROM inbound_messages WHERE id = %s", (message_id,)
    ).fetchone()[0]
    assert "boom 3" in last_error


# Two workers draining the queue at the same time never take the same message.
async def test_two_concurrent_workers_claim_each_message_once(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    expected_ids = {
        seed_inbound_message(db_connection, seed_user(db_connection, f"57300{i:07d}"), f"w.{i}")
        for i in range(CONCURRENT_USERS)
    }
    claimed_by_worker: list[list[int]] = [[], []]

    # Keeps claiming and finishing messages until the queue is empty.
    async def drain(worker_index: int) -> None:
        while (claimed := await inbound_service.claim_next()) is not None:
            claimed_by_worker[worker_index].append(claimed.id)
            await asyncio.sleep(0)
            await inbound_service.mark_done(claimed.id)

    await asyncio.gather(drain(0), drain(1))
    all_claimed = claimed_by_worker[0] + claimed_by_worker[1]
    assert len(all_claimed) == len(set(all_claimed))
    assert set(all_claimed) == expected_ids


# Concurrent claims racing for one user's messages never raise: exactly one wins.
async def test_concurrent_claims_for_one_user_never_raise(
    inbound_service: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, WA_ID)
    for index in range(5):
        seed_inbound_message(db_connection, user_id, f"wamid.race{index}")
    results = await asyncio.gather(*(inbound_service.claim_next() for _ in range(4)))
    assert sum(result is not None for result in results) == 1
