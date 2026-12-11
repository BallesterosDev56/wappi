import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import psycopg
import pytest

from tests.acceptance.builders import (
    SIGNATURE_HEADER,
    WEBHOOK_PATH,
    WEBHOOK_SECRET,
    meta_webhook_body,
    seed_user,
    signed_headers,
    text_message,
)
from tests.acceptance.voice_builders import (
    CALLER_BSUID,
    CALLER_WA_ID,
    KAPSO_CALLS_URL,
    KAPSO_TEST_API_KEY,
    OTHER_PHONE_NUMBER_ID,
    PHONE_NUMBER_ID,
    REQUEST_ID,
    STRANGER_BSUID,
    STRANGER_WA_ID,
    FakeKapso,
    FakeLauncher,
    add_identity,
    aiortc_offer,
    call_session_row,
    calls_webhook_body,
    connect_event,
    eventually,
    fingerprint_lines,
    seed_call_session,
    terminate_event,
    uses_crlf_only,
    wait_until_connected,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

FAKE_OFFER = (
    "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
)
RAW_ANSWER = (
    "v=0\n"
    "o=- 2 2 IN IP4 127.0.0.1\n"
    "s=-\n"
    "t=0 0\n"
    "a=group:BUNDLE 0\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\n"
    "c=IN IP4 0.0.0.0\n"
    "a=fingerprint:sha-256 AA:BB:CC\n"
    "a=fingerprint:sha-384 DD:EE:FF\n"
    "a=fingerprint:sha-512 11:22:33\n"
    "a=setup:active\n"
)
FILTERED_ANSWER = (
    "v=0\r\n"
    "o=- 2 2 IN IP4 127.0.0.1\r\n"
    "s=-\r\n"
    "t=0 0\r\n"
    "a=group:BUNDLE 0\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
    "c=IN IP4 0.0.0.0\r\n"
    "a=fingerprint:sha-256 AA:BB:CC\r\n"
    "a=setup:active\r\n"
)
WEBHOOK_ACK_TIMEOUT_S = 2.0


# --- MODELS -------------------------------------------------------------------


# Negotiator stand-in: returns a canned raw answer, or raises; records closes.
class FakeNegotiator:
    # Starts with no negotiations; set fail_with to make negotiate raise.
    def __init__(self, fail_with: Exception | None = None) -> None:
        self.offers: list[str] = []
        self.closed: list[Any] = []
        self.fail_with = fail_with

    # Same contract as SmallWebRTCNegotiator.negotiate.
    async def negotiate(self, offer_sdp: str) -> Any:
        from api.voice.session_contracts import NegotiatedMedia

        self.offers.append(offer_sdp)
        if self.fail_with is not None:
            raise self.fail_with
        return NegotiatedMedia(answer_sdp=RAW_ANSWER, connection=object())

    # Records that the media of a failed or ended call was released.
    async def close(self, media: Any) -> None:
        self.closed.append(media)


# --- HELPERS ------------------------------------------------------------------


# The receiver under test over the test database, fake Kapso and the given negotiator.
def build_receiver(
    session_factory: Any,
    kapso: FakeKapso,
    launcher: Any,
    negotiator: Any = None,
    allowed_ids: set[str] | None = None,
    max_concurrent_calls: int = 4,
) -> Any:
    from api.db_services.call_session_db_service import CallSessionDbService
    from api.db_services.caller_identity_db_service import CallerIdentityDbService
    from api.voice.calls_client import KapsoCallsClient
    from api.voice.receiver import VoiceCallReceiver

    return VoiceCallReceiver(
        calls=KapsoCallsClient(KAPSO_TEST_API_KEY, PHONE_NUMBER_ID, kapso.client()),
        negotiator=negotiator or FakeNegotiator(),
        call_sessions=CallSessionDbService(session_factory),
        callers=CallerIdentityDbService(session_factory),
        launcher=launcher,
        allowed_ids={CALLER_WA_ID} if allowed_ids is None else allowed_ids,
        phone_number_id=PHONE_NUMBER_ID,
        max_concurrent_calls=max_concurrent_calls,
    )


# Number of users in the database.
def user_count(connection: psycopg.Connection) -> int:
    return connection.execute("SELECT count(*) FROM users").fetchone()[0]


# --- FIXTURES -----------------------------------------------------------------


# A fresh fake Kapso.
@pytest.fixture
def kapso() -> FakeKapso:
    return FakeKapso()


# A fresh fake launcher.
@pytest.fixture
def launcher() -> FakeLauncher:
    return FakeLauncher()


# The real app on the test database, with workers off.
@pytest.fixture
async def app(database_url: str) -> Any:
    from api.core.settings import Settings
    from api.main import build_application

    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=database_url,
        KAPSO_WEBHOOK_SECRET=WEBHOOK_SECRET,
        KAPSO_PHONE_NUMBER_ID=PHONE_NUMBER_ID,
        ALLOWED_WA_IDS={CALLER_WA_ID},
    )
    return build_application(settings, start_workers=False)


# An HTTP client on that app.
@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


# --- TESTS: SDP FILTER --------------------------------------------------------


# Only the sha-256 fingerprint survives and every line ends in CRLF; the rest is untouched.
def test_filter_answer_sdp_keeps_sha256_and_crlf() -> None:
    from api.voice.calls_client import filter_answer_sdp

    assert filter_answer_sdp(RAW_ANSWER) == FILTERED_ANSWER
    assert filter_answer_sdp(RAW_ANSWER.replace("\n", "\r\n")) == FILTERED_ANSWER
    assert filter_answer_sdp(FILTERED_ANSWER) == FILTERED_ANSWER


# --- TESTS: KAPSO CALLS CLIENT ------------------------------------------------


# Each action is one POST to the calls URL with X-API-Key and the SPEC body.
async def test_calls_client_bodies_and_headers(kapso: FakeKapso) -> None:
    from api.voice.calls_client import KapsoCallsClient

    calls = KapsoCallsClient(KAPSO_TEST_API_KEY, PHONE_NUMBER_ID, kapso.client())
    await calls.pre_accept("wacid.1", FILTERED_ANSWER)
    await calls.accept("wacid.1", FILTERED_ANSWER)
    await calls.reject("wacid.2")
    await calls.terminate("wacid.3")
    assert kapso.actions() == ["pre_accept", "accept", "reject", "terminate"]
    for request in kapso.requests:
        assert request.url == KAPSO_CALLS_URL
        assert request.headers["x-api-key"] == KAPSO_TEST_API_KEY
    session = {"sdp_type": "answer", "sdp": FILTERED_ANSWER}
    base = {"messaging_product": "whatsapp", "call_id": "wacid.1"}
    assert kapso.requests[0].body == {**base, "action": "pre_accept", "session": session}
    assert kapso.requests[1].body == {**base, "action": "accept", "session": session}
    assert kapso.requests[2].body == {
        "messaging_product": "whatsapp", "call_id": "wacid.2", "action": "reject"
    }
    assert kapso.requests[3].body == {
        "messaging_product": "whatsapp", "call_id": "wacid.3", "action": "terminate"
    }


# A failure carries Kapso's code, the HTTP status and x-request-id, never the API key.
async def test_calls_client_error_details(kapso: FakeKapso) -> None:
    from api.voice.calls_client import KapsoCallError, KapsoCallsClient

    kapso.fail("accept", 400, "not_answerable")
    calls = KapsoCallsClient(KAPSO_TEST_API_KEY, PHONE_NUMBER_ID, kapso.client())
    with pytest.raises(KapsoCallError) as error:
        await calls.accept("wacid.1", FILTERED_ANSWER)
    assert error.value.code == "not_answerable"
    assert error.value.http_status == 400
    assert error.value.request_id == REQUEST_ID
    assert KAPSO_TEST_API_KEY not in str(error.value) + repr(error.value)


# A 200 without "success": true is still a failure.
async def test_calls_client_requires_success_true() -> None:
    from api.voice.calls_client import KapsoCallError, KapsoCallsClient

    # Answers 200 with no success flag.
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    calls = KapsoCallsClient(KAPSO_TEST_API_KEY, PHONE_NUMBER_ID, http_client)
    with pytest.raises(KapsoCallError):
        await calls.reject("wacid.1")


# --- TESTS: CALL EVENT EXTRACTOR ----------------------------------------------


# The verbatim SPEC example becomes one connect with its BSUID and offer.
def test_extracts_spec_example() -> None:
    from api.voice.call_events import extract_call_events

    body = (
        b'{"object":"whatsapp_business_account","entry":[{"changes":[{"field":"calls","value":'
        b'{"metadata":{"phone_number_id":"PHONE_NUMBER_ID"},"calls":[{"id":"wacid.EXAMPLE",'
        b'"event":"connect","direction":"USER_INITIATED","from_user_id":"US.13491208655302741918",'
        b'"session":{"sdp_type":"offer","sdp":"v=0\\r\\nGENERATED_SDP_OFFER"}}]}}]}]}'
    )
    events = extract_call_events(body, phone_number_id=PHONE_NUMBER_ID)
    assert len(events) == 1
    event = events[0]
    assert (event.call_id, event.event, event.bsuid, event.wa_id) == (
        "wacid.EXAMPLE", "connect", CALLER_BSUID, None
    )
    assert event.sdp_offer.startswith("v=0")


# Terminates come first; foreign numbers, outbound calls, other events and bad offers are dropped.
def test_extractor_orders_and_filters() -> None:
    from api.voice.call_events import extract_call_events

    body = calls_webhook_body(
        [
            connect_event("wacid.ok", FAKE_OFFER),
            connect_event("wacid.out", FAKE_OFFER, direction="BUSINESS_INITIATED"),
            connect_event("wacid.nosdp", None),
            connect_event("wacid.answer", FAKE_OFFER, sdp_type="answer"),
            connect_event("wacid.garbage", "not an sdp"),
            {"id": "wacid.rec", "event": "call_recording_available"},
            terminate_event("wacid.end"),
        ],
        statuses=[{"id": "wacid.rejected", "type": "call", "status": "REJECTED"}],
    )
    events = extract_call_events(body, phone_number_id=PHONE_NUMBER_ID)
    terminates = [e.call_id for e in events if e.event == "terminate"]
    connects = [e.call_id for e in events if e.event == "connect"]
    assert sorted(terminates) == ["wacid.end", "wacid.rejected"]
    assert connects == ["wacid.ok"]
    assert [e.event for e in events] == ["terminate", "terminate", "connect"]
    assert extract_call_events(
        calls_webhook_body([connect_event("x", FAKE_OFFER)], phone_number_id=OTHER_PHONE_NUMBER_ID),
        phone_number_id=PHONE_NUMBER_ID,
    ) == []


# Message webhooks and broken bodies hold no call events.
def test_extractor_ignores_messages_and_garbage() -> None:
    from api.voice.call_events import extract_call_events

    messages = meta_webhook_body([text_message("wamid.1", CALLER_WA_ID, "hola")])
    assert extract_call_events(messages, phone_number_id=PHONE_NUMBER_ID) == []
    assert extract_call_events(b"not json", phone_number_id=PHONE_NUMBER_ID) == []


# --- TESTS: CALLER IDENTITY ---------------------------------------------------


# BSUID wins over wa_id; wa_id alone finds the user; a new caller is created once.
async def test_resolve_caller_prefers_bsuid(
    session_factory: Any, db_connection: psycopg.Connection
) -> None:
    from api.db_services.caller_identity_db_service import CallerIdentityDbService

    callers = CallerIdentityDbService(session_factory)
    bsuid_user = seed_user(db_connection, "573000000001")
    add_identity(db_connection, bsuid_user, "bsuid", CALLER_BSUID)
    wa_user = seed_user(db_connection, CALLER_WA_ID)
    assert await callers.resolve_caller(bsuid=CALLER_BSUID, wa_id=CALLER_WA_ID) == bsuid_user
    assert await callers.resolve_caller(bsuid=None, wa_id=CALLER_WA_ID) == wa_user
    new_user = await callers.resolve_caller(bsuid=STRANGER_BSUID, wa_id=None)
    assert await callers.resolve_caller(bsuid=STRANGER_BSUID, wa_id=None) == new_user


# --- TESTS: RECEIVER WITH REAL WEBRTC -----------------------------------------


# Real aiortc offer: pre_accept then accept with the same filtered answer, and the peer connects.
async def test_connect_accepts_with_real_webrtc_answer(
    session_factory: Any,
    kapso: FakeKapso,
    launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    from api.voice.media.webrtc_negotiator import SmallWebRTCNegotiator

    user_id = seed_user(db_connection, "573000000002")
    add_identity(db_connection, user_id, "bsuid", CALLER_BSUID)
    receiver = build_receiver(
        session_factory, kapso, launcher, negotiator=SmallWebRTCNegotiator(ice_servers=[])
    )
    peer, offer_sdp = await aiortc_offer()
    try:
        await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.rtc", offer_sdp)]))
        assert kapso.actions() == ["pre_accept", "accept"]
        pre_accept, accept = kapso.request_for("pre_accept"), kapso.request_for("accept")
        assert pre_accept.body["session"] == accept.body["session"]
        answer_sdp = accept.body["session"]["sdp"]
        assert accept.body["session"]["sdp_type"] == "answer"
        assert [line.split()[0] for line in fingerprint_lines(answer_sdp)] == [
            "a=fingerprint:sha-256"
        ]
        assert uses_crlf_only(answer_sdp)
        assert await wait_until_connected(peer, answer_sdp) == "connected"
        assert len(launcher.launched) == 1
        call = launcher.launched[0]
        assert (call.call_id, call.source, call.user_id) == ("wacid.rtc", "kapso", user_id)
        assert call.connection is not None
        row = call_session_row(db_connection, "wacid.rtc")
        assert (row["status"], row["user_id"], row["source"]) == ("active", user_id, "kapso")
    finally:
        await peer.close()
        for call in launcher.launched:
            await call.connection.disconnect()


# --- TESTS: RECEIVER DECISIONS ------------------------------------------------


# The same call_id twice (same batch or a late retry) opens one session.
async def test_duplicate_connect_opens_one_session(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    connect = connect_event("wacid.dup", FAKE_OFFER)
    await receiver.handle_webhook(calls_webhook_body([connect, connect]))
    await receiver.handle_webhook(calls_webhook_body([connect]))
    assert kapso.actions() == ["pre_accept", "accept"]
    assert len(launcher.launched) == 1
    count = db_connection.execute(
        "SELECT count(*) FROM call_sessions WHERE call_id = 'wacid.dup'"
    ).fetchone()[0]
    assert count == 1


# connect and its terminate in the same batch open no session and send nothing to Kapso.
async def test_connect_and_terminate_in_one_batch(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    body = calls_webhook_body(
        [connect_event("wacid.flash", FAKE_OFFER), terminate_event("wacid.flash")]
    )
    await receiver.handle_webhook(body)
    assert kapso.actions() == []
    assert launcher.launched == []
    row = call_session_row(db_connection, "wacid.flash")
    assert row is None or row["status"] in {"ended", "rejected"}


# A caller outside ALLOWED_WA_IDS (by wa_id and by BSUID) is rejected and no user is created.
async def test_unlisted_caller_is_rejected(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    before = user_count(db_connection)
    stranger = connect_event("wacid.stranger", FAKE_OFFER, wa_id=STRANGER_WA_ID,
                             bsuid=STRANGER_BSUID)
    await receiver.handle_webhook(calls_webhook_body([stranger]))
    assert kapso.actions() == ["reject"]
    assert launcher.launched == []
    assert user_count(db_connection) == before
    assert call_session_row(db_connection, "wacid.stranger")["status"] == "rejected"


# The allowlist also matches the BSUID when the caller hides the phone number.
async def test_allowlisted_bsuid_without_phone_is_accepted(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher, allowed_ids={CALLER_BSUID})
    connect = connect_event("wacid.bsuid", FAKE_OFFER, wa_id=None)
    await receiver.handle_webhook(calls_webhook_body([connect]))
    assert kapso.actions() == ["pre_accept", "accept"]
    assert launcher.launched[0].chat_id == CALLER_BSUID


# With VOICE_MAX_CONCURRENT_CALLS open sessions, the next call is rejected.
async def test_capacity_full_rejects(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    seed_call_session(db_connection, "busy.1", "active")
    seed_call_session(db_connection, "busy.2", "accepting")
    receiver = build_receiver(session_factory, kapso, launcher, max_concurrent_calls=2)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.full", FAKE_OFFER)]))
    assert kapso.actions() == ["reject"]
    assert launcher.launched == []


# When no session can run here (voice keys missing) the call is rejected before accepting.
async def test_unavailable_launcher_rejects(
    session_factory: Any, kapso: FakeKapso, db_connection: psycopg.Connection
) -> None:
    launcher = FakeLauncher()
    launcher.available = False
    receiver = build_receiver(session_factory, kapso, launcher)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.nokeys", FAKE_OFFER)]))
    assert kapso.actions() == ["reject"]
    assert launcher.launched == []
    assert call_session_row(db_connection, "wacid.nokeys")["status"] == "rejected"


# Another phone_number_id or a BUSINESS_INITIATED call is ignored: no Kapso action, no row.
async def test_foreign_number_and_outbound_are_ignored(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    await receiver.handle_webhook(
        calls_webhook_body([connect_event("wacid.other", FAKE_OFFER)],
                           phone_number_id=OTHER_PHONE_NUMBER_ID)
    )
    await receiver.handle_webhook(
        calls_webhook_body([connect_event("wacid.biz", FAKE_OFFER,
                                          direction="BUSINESS_INITIATED")])
    )
    assert kapso.actions() == []
    assert call_session_row(db_connection, "wacid.other") is None
    assert call_session_row(db_connection, "wacid.biz") is None


# A failure before accept (negotiation or pre_accept) means reject, and the media is released.
@pytest.mark.parametrize("failure", ["negotiation", "pre_accept"])
async def test_failure_before_accept_rejects(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection, failure: str,
) -> None:
    negotiator = FakeNegotiator(RuntimeError("boom") if failure == "negotiation" else None)
    if failure == "pre_accept":
        kapso.fail("pre_accept", 500, "internal_error")
    receiver = build_receiver(session_factory, kapso, launcher, negotiator=negotiator)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.fail", FAKE_OFFER)]))
    assert "accept" not in kapso.actions()
    assert kapso.actions()[-1] == "reject"
    assert launcher.launched == []
    assert call_session_row(db_connection, "wacid.fail")["status"] == "rejected"
    if failure == "pre_accept":
        assert len(negotiator.closed) == 1


# A failure after accept (the session cannot start) means terminate.
async def test_failure_after_accept_terminates(
    session_factory: Any, kapso: FakeKapso, db_connection: psycopg.Connection
) -> None:
    negotiator = FakeNegotiator()
    launcher = FakeLauncher(fail_with=RuntimeError("no pipeline"))
    receiver = build_receiver(session_factory, kapso, launcher, negotiator=negotiator)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.late", FAKE_OFFER)]))
    assert kapso.actions() == ["pre_accept", "accept", "terminate"]
    assert call_session_row(db_connection, "wacid.late")["status"] == "ended"
    assert len(negotiator.closed) == 1


# answered_elsewhere / not_answerable stop everything: no reject, no terminate.
@pytest.mark.parametrize(
    ("action", "code"), [("pre_accept", "answered_elsewhere"), ("accept", "not_answerable")]
)
async def test_answered_elsewhere_does_nothing_more(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher, action: str, code: str
) -> None:
    kapso.fail(action, 400, code)
    receiver = build_receiver(session_factory, kapso, launcher)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.gone", FAKE_OFFER)]))
    assert "reject" not in kapso.actions() and "terminate" not in kapso.actions()
    assert launcher.launched == []


# The user hanging up stops the session and ends the row; the bot sends no terminate.
async def test_user_terminate_stops_session(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.bye", FAKE_OFFER)]))
    await receiver.handle_webhook(calls_webhook_body([terminate_event("wacid.bye")]))
    assert kapso.actions() == ["pre_accept", "accept"]
    assert launcher.stopped == [("wacid.bye", "user_hangup")]
    row = call_session_row(db_connection, "wacid.bye")
    assert (row["status"], row["end_reason"]) == ("ended", "user_hangup")


# When the bot closes the call (e.g. max duration) it sends terminate once and ends the row.
async def test_bot_end_call_terminates_once(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.max", FAKE_OFFER)]))
    call = launcher.launched[0]
    await call.end("max_duration")
    await call.end("max_duration")
    assert kapso.actions() == ["pre_accept", "accept", "terminate"]
    row = call_session_row(db_connection, "wacid.max")
    assert (row["status"], row["end_reason"]) == ("ended", "max_duration")


# Ending with user_hangup sends no terminate (the user already left).
async def test_end_call_after_user_hangup_sends_nothing(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.u", FAKE_OFFER)]))
    await receiver.end_call("wacid.u", "user_hangup")
    assert kapso.actions() == ["pre_accept", "accept"]


# Logs never carry the phone, the BSUID, the SDP or the Kapso key.
async def test_receiver_logs_no_personal_data(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    receiver = build_receiver(session_factory, kapso, launcher)
    kapso.fail("accept", 500, "internal_error")
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.log", FAKE_OFFER)]))
    stranger = connect_event("wacid.log2", FAKE_OFFER, wa_id=STRANGER_WA_ID, bsuid=STRANGER_BSUID)
    await receiver.handle_webhook(calls_webhook_body([stranger]))
    text = caplog.text
    for secret in (CALLER_WA_ID, CALLER_BSUID, STRANGER_WA_ID, STRANGER_BSUID,
                   "v=0", "fingerprint", KAPSO_TEST_API_KEY):
        assert secret not in text, secret


# --- TESTS: WEBHOOK -----------------------------------------------------------


# A signed calls webhook answers 200 before Kapso accepts, then the receiver finishes alone.
async def test_webhook_acks_before_accepting(
    app: Any, client: httpx.AsyncClient, session_factory: Any, kapso: FakeKapso,
    launcher: FakeLauncher, db_connection: psycopg.Connection,
) -> None:
    receiver = build_receiver(session_factory, kapso, launcher)
    app.state.voice_call_receiver = receiver
    release = kapso.hold("pre_accept")
    body = calls_webhook_body([connect_event("wacid.hook", FAKE_OFFER)])
    response = await asyncio.wait_for(
        client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body)),
        WEBHOOK_ACK_TIMEOUT_S,
    )
    assert response.status_code == 200
    assert "accept" not in kapso.actions()
    release.set()
    await receiver.drain()
    assert await eventually(lambda: kapso.actions() == ["pre_accept", "accept"])
    inbound = db_connection.execute("SELECT count(*) FROM inbound_messages").fetchone()[0]
    assert inbound == 0


# Text messages keep their MVP path while the receiver is mounted.
async def test_text_messages_still_queue(
    app: Any, client: httpx.AsyncClient, session_factory: Any, kapso: FakeKapso,
    launcher: FakeLauncher, db_connection: psycopg.Connection,
) -> None:
    app.state.voice_call_receiver = build_receiver(session_factory, kapso, launcher)
    body = meta_webhook_body([text_message("wamid.text", CALLER_WA_ID, "hola")])
    response = await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    assert response.status_code == 200
    await app.state.voice_call_receiver.drain()
    stored = db_connection.execute(
        "SELECT count(*) FROM inbound_messages WHERE external_id = 'wamid.text'"
    ).fetchone()[0]
    assert stored == 1
    assert kapso.actions() == []


# A bad signature on a calls webhook is 401 and nothing reaches Kapso.
async def test_calls_webhook_bad_signature(
    app: Any, client: httpx.AsyncClient, session_factory: Any, kapso: FakeKapso,
    launcher: FakeLauncher,
) -> None:
    app.state.voice_call_receiver = build_receiver(session_factory, kapso, launcher)
    body = calls_webhook_body([connect_event("wacid.forged", FAKE_OFFER)])
    response = await client.post(WEBHOOK_PATH, content=body, headers={SIGNATURE_HEADER: "bad"})
    assert response.status_code == 401
    await app.state.voice_call_receiver.drain()
    assert kapso.actions() == []


# build_application mounts a real receiver when Kapso is configured, none otherwise.
async def test_application_wires_receiver(database_url: str, app: Any) -> None:
    from api.core.settings import Settings
    from api.main import build_application
    from api.voice.receiver import VoiceCallReceiver

    assert getattr(app.state, "voice_call_receiver", None) is None
    configured = build_application(
        Settings(
            _env_file=None,
            APP_ENV="test",
            DATABASE_URL=database_url,
            KAPSO_WEBHOOK_SECRET=WEBHOOK_SECRET,
            KAPSO_API_KEY=KAPSO_TEST_API_KEY,
            KAPSO_PHONE_NUMBER_ID=PHONE_NUMBER_ID,
            ALLOWED_WA_IDS={CALLER_WA_ID},
        ),
        start_workers=False,
    )
    assert isinstance(configured.state.voice_call_receiver, VoiceCallReceiver)


# Without a receiver, a calls webhook is still acknowledged and nothing is queued.
async def test_calls_webhook_without_receiver_is_acknowledged(
    client: httpx.AsyncClient, db_connection: psycopg.Connection
) -> None:
    body = calls_webhook_body([connect_event(f"wacid.{uuid.uuid4().hex}", FAKE_OFFER)])
    response = await client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    assert response.status_code == 200
    assert db_connection.execute("SELECT count(*) FROM inbound_messages").fetchone()[0] == 0
