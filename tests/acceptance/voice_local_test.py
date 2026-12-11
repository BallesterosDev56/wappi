from collections.abc import AsyncIterator
from typing import Any

import httpx
import psycopg
import pytest
from pydantic import ValidationError

from tests.acceptance.builders import seed_user
from tests.acceptance.voice_builders import (
    FakeLauncher,
    aiortc_offer,
    call_session_row,
    wait_until_connected,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

LOCAL_WA_ID = "573001234567"
OTHER_WA_ID = "573007654321"
PAGE_PATH = "/voice/local"
OFFER_PATH = "/voice/local/offer"
REMOTE_CLIENT = ("192.168.1.50", 50000)
IPV6_LOOPBACK_CLIENT = ("::1", 50000)


# --- HELPERS ------------------------------------------------------------------


# The real app with the given settings overrides on the test database.
def build_app(database_url: str, **overrides: Any) -> Any:
    from api.core.settings import Settings
    from api.main import build_application

    values = {
        "_env_file": None,
        "APP_ENV": "local",
        "DATABASE_URL": database_url,
        "VOICE_LOCAL_ENABLED": True,
        "VOICE_LOCAL_WA_ID": LOCAL_WA_ID,
        "ALLOWED_WA_IDS": {LOCAL_WA_ID},
    }
    values.update(overrides)
    return build_application(Settings(**values), start_workers=False)


# An HTTP client on the app, seen from the given client address.
def client_for(app: Any, client: tuple[str, int] = ("127.0.0.1", 50000)) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=client)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


# --- FIXTURES -----------------------------------------------------------------


# The local caller exists as a user.
@pytest.fixture
def local_user(db_connection: psycopg.Connection) -> Any:
    return seed_user(db_connection, LOCAL_WA_ID)


# The app with the local call on and a fake launcher (no Deepgram, no OpenAI, no network).
@pytest.fixture
async def enabled(database_url: str, local_user: Any) -> AsyncIterator[tuple[Any, FakeLauncher]]:
    app = build_app(database_url)
    launcher = FakeLauncher()
    app.state.voice_launcher = launcher
    yield app, launcher
    for call in launcher.launched:
        await call.connection.disconnect()


# --- TESTS: ROUTES EXIST ONLY LOCALLY -----------------------------------------


# Off by default: both routes are 404.
async def test_routes_absent_when_disabled(database_url: str) -> None:
    app = build_app(database_url, VOICE_LOCAL_ENABLED=False)
    async with client_for(app) as client:
        assert (await client.get(PAGE_PATH)).status_code == 404
        assert (await client.post(OFFER_PATH, json={"sdp": "v=0", "type": "offer"})).status_code \
            == 404


# APP_ENV=test never mounts them, even with the flag on.
async def test_routes_absent_in_test_env(database_url: str) -> None:
    app = build_app(database_url, APP_ENV="test")
    async with client_for(app) as client:
        assert (await client.get(PAGE_PATH)).status_code == 404
        assert (await client.post(OFFER_PATH, json={"sdp": "v=0", "type": "offer"})).status_code \
            == 404


# The local call with an id outside ALLOWED_WA_IDS does not even configure.
def test_unlisted_local_id_does_not_start(database_url: str) -> None:
    with pytest.raises(ValidationError):
        build_app(database_url, ALLOWED_WA_IDS={OTHER_WA_ID})


# --- TESTS: PAGE --------------------------------------------------------------


# The page is our own minimal HTML: microphone, call/hang-up and the offer endpoint.
async def test_page_is_served(enabled: tuple[Any, FakeLauncher]) -> None:
    app, _ = enabled
    async with client_for(app) as client:
        response = await client.get(PAGE_PATH)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    for needle in ("RTCPeerConnection", "getUserMedia", OFFER_PATH):
        assert needle in html, needle
    assert "<button" in html


# --- TESTS: LOOPBACK ONLY -----------------------------------------------------


# A client that is not loopback gets 403 on both routes and nothing starts.
async def test_remote_client_is_forbidden(enabled: tuple[Any, FakeLauncher]) -> None:
    app, launcher = enabled
    async with client_for(app, REMOTE_CLIENT) as client:
        assert (await client.get(PAGE_PATH)).status_code == 403
        response = await client.post(OFFER_PATH, json={"sdp": "v=0\r\n", "type": "offer"})
        assert response.status_code == 403
    assert launcher.launched == []


# IPv6 loopback is loopback too.
async def test_ipv6_loopback_is_allowed(enabled: tuple[Any, FakeLauncher]) -> None:
    app, _ = enabled
    async with client_for(app, IPV6_LOOPBACK_CLIENT) as client:
        assert (await client.get(PAGE_PATH)).status_code == 200


# --- TESTS: OFFER -------------------------------------------------------------


# A real aiortc offer gets an answer the peer connects with, and a local session starts.
async def test_real_offer_connects_and_starts_local_session(
    enabled: tuple[Any, FakeLauncher], local_user: Any, db_connection: psycopg.Connection
) -> None:
    app, launcher = enabled
    peer, offer_sdp = await aiortc_offer()
    try:
        async with client_for(app) as client:
            response = await client.post(OFFER_PATH, json={"sdp": offer_sdp, "type": "offer"})
        assert response.status_code == 200
        body = response.json()
        assert body["type"] == "answer"
        assert await wait_until_connected(peer, body["sdp"]) == "connected"
        [call] = launcher.launched
        assert (call.source, call.chat_id, call.user_id) == ("local", LOCAL_WA_ID, local_user)
        row = call_session_row(db_connection, call.call_id)
        assert (row["source"], row["status"], row["user_id"]) == ("local", "active", local_user)
        await call.end("user_hangup")
        row = call_session_row(db_connection, call.call_id)
        assert (row["status"], row["end_reason"]) == ("ended", "user_hangup")
    finally:
        await peer.close()


# A body that is not an SDP offer is refused and starts nothing.
@pytest.mark.parametrize(
    "body",
    [{"sdp": "v=0\r\n", "type": "answer"}, {"type": "offer"}, {"sdp": "", "type": "offer"},
     {"sdp": "hello", "type": "offer"}],
)
async def test_bad_offer_is_refused(
    enabled: tuple[Any, FakeLauncher], db_connection: psycopg.Connection, body: dict
) -> None:
    app, launcher = enabled
    async with client_for(app) as client:
        response = await client.post(OFFER_PATH, json=body)
    assert 400 <= response.status_code < 500
    assert launcher.launched == []
    open_rows = db_connection.execute(
        "SELECT count(*) FROM call_sessions WHERE status IN ('accepting', 'active')"
    ).fetchone()[0]
    assert open_rows == 0


# When no session can run (voice keys missing), the offer is refused with 503.
async def test_unavailable_launcher_refuses_offer(
    enabled: tuple[Any, FakeLauncher], db_connection: psycopg.Connection
) -> None:
    app, _ = enabled
    unavailable = FakeLauncher()
    unavailable.available = False
    app.state.voice_launcher = unavailable
    peer, offer_sdp = await aiortc_offer()
    try:
        async with client_for(app) as client:
            response = await client.post(OFFER_PATH, json={"sdp": offer_sdp, "type": "offer"})
        assert response.status_code == 503
        assert unavailable.launched == []
        active = db_connection.execute(
            "SELECT count(*) FROM call_sessions WHERE status IN ('accepting', 'active')"
        ).fetchone()[0]
        assert active == 0
    finally:
        await peer.close()
