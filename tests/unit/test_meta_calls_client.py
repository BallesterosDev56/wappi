import json

import httpx
import pytest

from api.core.settings import Settings
from api.voice.calls_client import CallActionError, KapsoCallsClient
from api.voice.calls_providers import build_calls_binding, selected_calls_provider
from api.voice.meta_calls_client import MetaCallError, MetaCallsClient

# --- CONSTANTS ----------------------------------------------------------------

TOKEN = "meta-test-token"
PHONE_NUMBER_ID = "123456"
GRAPH_VERSION = "v25.0"
CALL_ID = "wacid.ABC"
ANSWER_SDP = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\n"
CALLS_URL = f"https://graph.facebook.com/{GRAPH_VERSION}/{PHONE_NUMBER_ID}/calls"
SUCCESS_BODY = {"messaging_product": "whatsapp", "success": True}
GRAPH_ERROR_BODY = {
    "error": {
        "message": "Call not found for +573001112233",
        "type": "OAuthException",
        "code": 138006,
        "error_subcode": 2593085,
        "fbtrace_id": "AbCdEf123",
    }
}


# --- HELPERS ------------------------------------------------------------------


# Builds a Meta calls client over a fake transport that records requests and returns one reply.
def fake_meta_calls(
    seen: list[httpx.Request], status: int = 200, body: object = SUCCESS_BODY
) -> MetaCallsClient:
    # Records the request and answers with the canned reply.
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return MetaCallsClient(TOKEN, PHONE_NUMBER_ID, GRAPH_VERSION, http_client)


# --- TESTS: CLIENT ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pre_accept", "accept"])
async def test_sdp_actions_send_url_headers_and_session(action: str) -> None:
    seen: list[httpx.Request] = []
    await getattr(fake_meta_calls(seen), action)(CALL_ID, ANSWER_SDP)
    request = seen[0]
    assert str(request.url) == CALLS_URL
    assert request.method == "POST"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {
        "messaging_product": "whatsapp",
        "call_id": CALL_ID,
        "action": action,
        "session": {"sdp_type": "answer", "sdp": ANSWER_SDP},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["reject", "terminate"])
async def test_actions_without_sdp_send_no_session(action: str) -> None:
    seen: list[httpx.Request] = []
    await getattr(fake_meta_calls(seen), action)(CALL_ID)
    assert str(seen[0].url) == CALLS_URL
    assert json.loads(seen[0].content) == {
        "messaging_product": "whatsapp",
        "call_id": CALL_ID,
        "action": action,
    }


@pytest.mark.asyncio
async def test_graph_error_keeps_code_subcode_and_trace_but_no_secrets() -> None:
    client = fake_meta_calls([], status=400, body=GRAPH_ERROR_BODY)
    with pytest.raises(MetaCallError) as caught:
        await client.accept(CALL_ID, ANSWER_SDP)
    error = caught.value
    assert isinstance(error, CallActionError)
    assert (error.code, error.error_subcode, error.fbtrace_id) == ("138006", "2593085", "AbCdEf123")
    assert error.http_status == 400
    text = str(error)
    for secret in (TOKEN, "v=0", "573001112233", CALL_ID):
        assert secret not in text


@pytest.mark.asyncio
async def test_ok_status_without_success_true_still_fails() -> None:
    client = fake_meta_calls([], status=200, body={"messaging_product": "whatsapp"})
    with pytest.raises(MetaCallError) as caught:
        await client.terminate(CALL_ID)
    assert caught.value.code == "unknown"


@pytest.mark.asyncio
async def test_non_json_error_becomes_typed_error() -> None:
    # Answers with an HTML page, like a proxy or outage would.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>bad gateway</html>")

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = MetaCallsClient(TOKEN, PHONE_NUMBER_ID, GRAPH_VERSION, http_client)
    with pytest.raises(MetaCallError) as caught:
        await client.reject(CALL_ID)
    assert caught.value.http_status == 502


def test_repr_hides_the_token() -> None:
    client = MetaCallsClient(TOKEN, PHONE_NUMBER_ID, GRAPH_VERSION, httpx.AsyncClient())
    assert TOKEN not in repr(client)


# --- TESTS: PROVIDER REGISTRY -------------------------------------------------


def test_meta_provider_builds_the_meta_calls_client() -> None:
    settings = Settings(
        _env_file=None,
        WHATSAPP_PROVIDER="meta",
        META_GRAPH_ACCESS_TOKEN=TOKEN,
        META_PHONE_NUMBER_ID=PHONE_NUMBER_ID,
    )
    binding = build_calls_binding(settings, httpx.AsyncClient())
    assert binding is not None
    assert isinstance(binding.client, MetaCallsClient)
    assert binding.phone_number_id == PHONE_NUMBER_ID
    assert selected_calls_provider(settings).credential_name == "META_GRAPH_ACCESS_TOKEN"


@pytest.mark.parametrize(
    "overrides",
    [{"META_PHONE_NUMBER_ID": PHONE_NUMBER_ID}, {"META_GRAPH_ACCESS_TOKEN": TOKEN}],
)
def test_meta_provider_without_token_or_number_builds_nothing(overrides: dict) -> None:
    settings = Settings(_env_file=None, WHATSAPP_PROVIDER="meta", **overrides)
    assert build_calls_binding(settings, httpx.AsyncClient()) is None


def test_kapso_provider_still_builds_the_kapso_client() -> None:
    settings = Settings(_env_file=None, KAPSO_API_KEY="kapso-key", KAPSO_PHONE_NUMBER_ID="777")
    binding = build_calls_binding(settings, httpx.AsyncClient())
    assert binding is not None
    assert isinstance(binding.client, KapsoCallsClient)
    assert binding.phone_number_id == "777"
    assert selected_calls_provider(settings).credential_name == "KAPSO_API_KEY"


def test_meta_provider_ignores_kapso_keys() -> None:
    settings = Settings(
        _env_file=None, WHATSAPP_PROVIDER="meta", KAPSO_API_KEY="kapso-key"
    )
    assert build_calls_binding(settings, httpx.AsyncClient()) is None
