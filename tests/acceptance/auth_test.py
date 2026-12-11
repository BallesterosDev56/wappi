import base64
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver

from tests.acceptance.builders import TEST_TOKEN_ENCRYPTION_KEY, seed_user
from tests.acceptance.fakes import FAKE_ACCESS_TOKEN, FAKE_REFRESH_TOKEN

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

CLIENT_ID = "rappi-client-123"
PUBLIC_BASE_URL = "https://wappi.test"
AUTHORIZE_URL = "https://web.rappi.com.co/oauth/authorize"
TOKEN_URL = "https://services.rappi.com/api/rocket/oauth2/openid/token"
REDIRECT_URI = "http://127.0.0.1:8765/callback"
RENEWED_ACCESS_TOKEN = "rappi-access-token-RENEWED"
LINK_TTL_S = 600
SEVEN_DAYS_S = 604800


# --- MODELS -------------------------------------------------------------------


# Fake Rappi token endpoint: records requests and answers success or invalid_grant.
class FakeTokenEndpoint:
    # Starts answering every grant with a valid token set.
    def __init__(self) -> None:
        self.requests: list[dict[str, list[str]]] = []
        self.invalid_grant = False

    # httpx MockTransport handler for the token URL.
    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == TOKEN_URL
        form = parse_qs(request.content.decode())
        self.requests.append(form)
        if self.invalid_grant:
            return httpx.Response(400, json={"error": "invalid_grant"})
        access_token = (
            RENEWED_ACCESS_TOKEN if form["grant_type"] == ["refresh_token"] else FAKE_ACCESS_TOKEN
        )
        return httpx.Response(
            200,
            json={
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": SEVEN_DAYS_S,
                "refresh_token": FAKE_REFRESH_TOKEN,
                "scope": "basic all",
            },
        )


# --- HELPERS ------------------------------------------------------------------


# The token in a /link/{token} URL.
def link_token(link_url: str) -> str:
    assert link_url.startswith(f"{PUBLIC_BASE_URL}/link/")
    return link_url.rsplit("/", 1)[1]


# Query params of a URL as single values.
def query_params(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}


# The URL Rappi would redirect to after login, which the user pastes in the chat.
def pasted_callback(state: str, code: str = "auth-code-1") -> str:
    return f"{REDIRECT_URI}?code={code}&state={state}"


# Stores a checkpoint for a thread, as if the user had chatted before.
async def seed_thread(checkpointer: InMemorySaver, thread_id: str) -> None:
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    await checkpointer.aput(config, empty_checkpoint(), {}, {})


# --- FIXTURES -----------------------------------------------------------------


# The fake token endpoint shared by the OAuth client.
@pytest.fixture
def token_endpoint() -> FakeTokenEndpoint:
    return FakeTokenEndpoint()


# The whole auth stack over the test database and the fake token endpoint.
@pytest.fixture
async def auth(session_factory: Any, token_endpoint: FakeTokenEndpoint) -> AsyncIterator[Any]:
    from types import SimpleNamespace

    from api.auth.credential_store import CredentialStore
    from api.auth.link_service import LinkService
    from api.auth.rappi_oauth_client import RappiOAuthClient
    from api.auth.token_cipher import TokenCipher
    from api.db_services.auth_db_service import AuthDbService

    async with httpx.AsyncClient(transport=httpx.MockTransport(token_endpoint)) as http_client:
        auth_db = AuthDbService(session_factory)
        cipher = TokenCipher(TEST_TOKEN_ENCRYPTION_KEY)
        oauth = RappiOAuthClient(client_id=CLIENT_ID, http_client=http_client)
        credentials = CredentialStore(auth_db, cipher, oauth)
        links = LinkService(auth_db, cipher, oauth, credentials, public_base_url=PUBLIC_BASE_URL)
        yield SimpleNamespace(cipher=cipher, credentials=credentials, links=links)


# A known user in the database.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, "573001112233")


# Creates and opens a link for the user, returning the OAuth state Rappi will echo back.
async def open_new_link(auth: Any, user_id: uuid.UUID) -> str:
    authorize_url = await auth.links.open_link(link_token(await auth.links.create_link(user_id)))
    return query_params(authorize_url)["state"]


# --- TESTS: LINK --------------------------------------------------------------


# The link lives 10 minutes and only its hash is stored.
async def test_link_lasts_ten_minutes_and_stores_only_hash(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    token = link_token(await auth.links.create_link(user_id))
    token_hash, lifetime = db_connection.execute(
        "SELECT token_hash, extract(epoch FROM expires_at - now()) FROM oauth_link_requests "
        "WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    assert bytes(token_hash) == hashlib.sha256(token.encode()).digest()
    assert LINK_TTL_S - 10 <= float(lifetime) <= LINK_TTL_S


# Opening the link redirects to Rappi's authorize URL with PKCE S256 and the fixed redirect.
async def test_open_link_builds_pkce_authorize_url(auth: Any, user_id: uuid.UUID) -> None:
    authorize_url = await auth.links.open_link(link_token(await auth.links.create_link(user_id)))
    assert authorize_url.startswith(f"{AUTHORIZE_URL}?")
    params = query_params(authorize_url)
    assert params["client_id"] == CLIENT_ID
    assert params["response_type"] == "code"
    assert params["redirect_uri"] == REDIRECT_URI
    assert params["code_challenge_method"] == "S256"
    assert params["scope"] == "basic all"
    assert params["state"] and params["code_challenge"]


# A link works once: the second open fails.
async def test_link_can_only_be_used_once(auth: Any, user_id: uuid.UUID) -> None:
    from api.auth.link_service import LinkUnavailableError

    token = link_token(await auth.links.create_link(user_id))
    await auth.links.open_link(token)
    with pytest.raises(LinkUnavailableError):
        await auth.links.open_link(token)


# An expired link fails, and so does an invented one.
async def test_expired_or_unknown_link_fails(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    from api.auth.link_service import LinkUnavailableError

    token = link_token(await auth.links.create_link(user_id))
    db_connection.execute("UPDATE oauth_link_requests SET expires_at = now() - interval '1 second'")
    with pytest.raises(LinkUnavailableError):
        await auth.links.open_link(token)
    with pytest.raises(LinkUnavailableError):
        await auth.links.open_link("not-a-real-token")


# GET /link/{token} answers 302 to Rappi the first time and 410 afterwards.
async def test_link_router_redirects_once(auth: Any, user_id: uuid.UUID, database_url: str) -> None:
    from api.core.settings import Settings
    from api.main import build_application

    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=database_url,
        RAPPI_CLIENT_ID=CLIENT_ID,
        TOKEN_ENCRYPTION_KEY=TEST_TOKEN_ENCRYPTION_KEY,
        PUBLIC_BASE_URL=PUBLIC_BASE_URL,
    )
    app = build_application(settings, start_workers=False)
    token = link_token(await auth.links.create_link(user_id))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.get(f"/link/{token}")
        second = await client.get(f"/link/{token}")
    assert first.status_code == 302
    assert first.headers["location"].startswith(AUTHORIZE_URL)
    assert second.status_code == 410


# --- TESTS: PASTED URL --------------------------------------------------------


# Only localhost or 127.0.0.1 on port 8765 /callback counts as a pasted callback URL.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("http://127.0.0.1:8765/callback?code=a&state=b", True),
        ("https://localhost:8765/callback?code=a&state=b", True),
        ("https://evil.com:8765/callback?code=a&state=b", False),
        ("mira http://127.0.0.1:8765/callback?code=a&state=b", False),
        ("http://127.0.0.1:9999/callback?code=a&state=b", False),
        ("hola", False),
    ],
)
def test_callback_url_regex(text: str, expected: bool) -> None:
    from api.auth.link_service import is_callback_url

    assert is_callback_url(text) is expected


# A valid pasted URL exchanges the code with the stored verifier and links the account.
async def test_valid_pasted_url_links_account(
    auth: Any, user_id: uuid.UUID, token_endpoint: FakeTokenEndpoint
) -> None:
    authorize_url = await auth.links.open_link(link_token(await auth.links.create_link(user_id)))
    params = query_params(authorize_url)
    outcome = await auth.links.complete_from_pasted_url(user_id, pasted_callback(params["state"]))
    assert outcome == "LINKED"
    exchange = token_endpoint.requests[0]
    assert exchange["grant_type"] == ["authorization_code"]
    assert exchange["code"] == ["auth-code-1"]
    assert exchange["redirect_uri"] == [REDIRECT_URI]
    verifier = exchange["code_verifier"][0]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert challenge.decode() == params["code_challenge"]
    assert await auth.credentials.get_access_token(user_id) == FAKE_ACCESS_TOKEN


# Another chat pasting the URL does not match the state, so nothing is linked.
async def test_state_from_another_chat_is_rejected(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    state = await open_new_link(auth, user_id)
    intruder_id = seed_user(db_connection, "573009998877")
    outcome = await auth.links.complete_from_pasted_url(intruder_id, pasted_callback(state))
    assert outcome == "INVALID"
    assert await auth.credentials.get_access_token(intruder_id) is None
    assert await auth.credentials.get_access_token(user_id) is None


# A state can be redeemed only once, and only while it is still valid.
async def test_state_is_single_use_and_expires(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    state = await open_new_link(auth, user_id)
    assert await auth.links.complete_from_pasted_url(user_id, pasted_callback(state)) == "LINKED"
    assert await auth.links.complete_from_pasted_url(user_id, pasted_callback(state)) == "INVALID"
    expired_state = await open_new_link(auth, user_id)
    db_connection.execute(
        "UPDATE oauth_link_requests SET expires_at = now() - interval '1 second' WHERE state = %s",
        (expired_state,),
    )
    outcome = await auth.links.complete_from_pasted_url(user_id, pasted_callback(expired_state))
    assert outcome == "INVALID"


# A URL that fails the regex is rejected even with a valid state.
async def test_wrong_host_is_rejected(auth: Any, user_id: uuid.UUID) -> None:
    state = await open_new_link(auth, user_id)
    evil = f"https://evil.com:8765/callback?code=x&state={state}"
    assert await auth.links.complete_from_pasted_url(user_id, evil) == "INVALID"


# --- TESTS: TOKENS ------------------------------------------------------------


# Tokens are stored encrypted with AES-GCM bound to the user id, never in clear text.
async def test_tokens_are_encrypted_and_bound_to_user(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    state = await open_new_link(auth, user_id)
    await auth.links.complete_from_pasted_url(user_id, pasted_callback(state))
    access_enc, refresh_enc, key_version = db_connection.execute(
        "SELECT access_token_enc, refresh_token_enc, key_version FROM rappi_credentials "
        "WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    assert FAKE_ACCESS_TOKEN.encode() not in bytes(access_enc)
    assert FAKE_REFRESH_TOKEN.encode() not in bytes(refresh_enc)
    assert key_version == 1
    assert auth.cipher.decrypt(bytes(access_enc), user_id) == FAKE_ACCESS_TOKEN
    with pytest.raises(Exception):  # noqa: B017
        auth.cipher.decrypt(bytes(access_enc), uuid.uuid4())
    leaked = json.dumps(
        db_connection.execute("SELECT * FROM oauth_link_requests").fetchall(), default=str
    )
    assert FAKE_ACCESS_TOKEN not in leaked


# With less than a day left, the token is renewed with the refresh grant.
async def test_token_is_renewed_with_less_than_one_day_left(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection, token_endpoint: Any
) -> None:
    state = await open_new_link(auth, user_id)
    await auth.links.complete_from_pasted_url(user_id, pasted_callback(state))
    db_connection.execute(
        "UPDATE rappi_credentials SET expires_at = now() + interval '23 hours' WHERE user_id = %s",
        (user_id,),
    )
    assert await auth.credentials.get_access_token(user_id) == RENEWED_ACCESS_TOKEN
    assert token_endpoint.requests[-1]["grant_type"] == ["refresh_token"]
    assert token_endpoint.requests[-1]["client_id"] == [CLIENT_ID]


# With more than a day left, no renewal happens.
async def test_token_is_not_renewed_early(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection, token_endpoint: Any
) -> None:
    state = await open_new_link(auth, user_id)
    await auth.links.complete_from_pasted_url(user_id, pasted_callback(state))
    db_connection.execute(
        "UPDATE rappi_credentials SET expires_at = now() + interval '3 days' WHERE user_id = %s",
        (user_id,),
    )
    requests_before = len(token_endpoint.requests)
    assert await auth.credentials.get_access_token(user_id) == FAKE_ACCESS_TOKEN
    assert len(token_endpoint.requests) == requests_before


# invalid_grant on renewal deletes the credentials, so the user gets a new link.
async def test_invalid_grant_deletes_credentials(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection, token_endpoint: Any
) -> None:
    state = await open_new_link(auth, user_id)
    await auth.links.complete_from_pasted_url(user_id, pasted_callback(state))
    db_connection.execute(
        "UPDATE rappi_credentials SET expires_at = now() + interval '1 hour' WHERE user_id = %s",
        (user_id,),
    )
    token_endpoint.invalid_grant = True
    assert await auth.credentials.get_access_token(user_id) is None
    count = db_connection.execute(
        "SELECT count(*) FROM rappi_credentials WHERE user_id = %s", (user_id,)
    ).fetchone()[0]
    assert count == 0


# Unlinking deletes credentials, cancels the live intent and drops the checkpoint thread.
async def test_unlink_deletes_credentials_intent_and_thread(
    auth: Any, user_id: uuid.UUID, db_connection: psycopg.Connection, session_factory: Any
) -> None:
    from api.auth.link_service import unlink_user
    from api.db_services.order_intent_db_service import OrderIntentDbService

    state = await open_new_link(auth, user_id)
    await auth.links.complete_from_pasted_url(user_id, pasted_callback(state))
    db_connection.execute(
        """
        INSERT INTO order_intents
            (id, user_id, channel, status, order_mode, cart_hash, store_id, store_type,
             total_minor, currency, address_id, expires_at)
        VALUES (%s, %s, 'whatsapp', 'PENDING', 'dry_run', 'h', 1, 'restaurant', 1, 'COP', 1,
                now() + interval '3 minutes')
        """,
        (uuid.uuid4(), user_id),
    )
    checkpointer = InMemorySaver()
    await seed_thread(checkpointer, str(user_id))
    await unlink_user(
        user_id=user_id,
        credentials=auth.credentials,
        intents=OrderIntentDbService(session_factory),
        checkpointer=checkpointer,
    )
    assert await auth.credentials.get_access_token(user_id) is None
    status = db_connection.execute(
        "SELECT status FROM order_intents WHERE user_id = %s", (user_id,)
    ).fetchone()[0]
    assert status == "CANCELLED"
    assert await checkpointer.aget_tuple({"configurable": {"thread_id": str(user_id)}}) is None
