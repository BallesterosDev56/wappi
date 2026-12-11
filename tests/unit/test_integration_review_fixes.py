from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from api.core.settings import Settings
from api.ordering.mcp_gateway.streamable_http_transport import _result_text
from api.ordering.recommender.candidates import Candidate
from api.ordering.recommender.validation import validate_picks
from api.ordering.tools.catalog_refs import CatalogRefs
from api.ordering.tools.catalog_tools import FindFoodArgs, find_food
from api.ordering.tools.context import ToolContext
from api.turns import voice_transcriber
from api.turns.voice_transcriber import GroqWhisperTranscriber


def test_blank_secret_environment_values_are_unset() -> None:
    settings = Settings(
        _env_file=None,
        KAPSO_API_KEY="",
        GROQ_API_KEY=SecretStr(" "),
        KAPSO_WEBHOOK_SECRET="",
    )
    assert settings.KAPSO_API_KEY is None
    assert settings.GROQ_API_KEY is None
    assert settings.KAPSO_WEBHOOK_SECRET is None


def test_store_refs_are_deduplicated() -> None:
    refs = CatalogRefs()
    first = refs.add_store(42, "restaurant")
    second = refs.add_store(42, "restaurant")
    assert first == second == "s1"
    assert list(refs.to_dict()["stores"]) == ["s1"]


def test_validation_fallback_accepts_empty_llm_result() -> None:
    candidate = Candidate(
        "p1", "product", 42, "Store", "restaurant", "Pizza", "", 120, None, 4.5, 10, None
    )
    picks = validate_picks([], [candidate])
    assert picks[0].candidate == candidate


def test_mcp_error_text_is_safe_and_compact() -> None:
    assert _result_text({"content": [{"type": "text", "text": "bad request"}]}) == "bad request"
    assert _result_text({"content": []}) == "unknown MCP error"


class _Response:
    def __init__(self, body=None, content=b"", text=""):
        self._body = body
        self.content = content
        self._text = text

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


class _HttpFake:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        if "/media-id" in url:
            return _Response({"download_url": "https://cdn.example/audio.ogg", "url": "wrong"})
        return _Response(content=b"audio")

    async def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        return _Response({"text": "hola"})


class _GatewayFake:
    async def call(self, name, _arguments):
        if name == "search_stores_products_available":
            return {
                "stores": [{
                    "store_id": 42,
                    "store_name": "Store",
                    "store_type": "restaurant",
                    "delivery_now": True,
                    "products": [
                        {"id": "product", "name": "Pizza", "price": 120, "in_stock": True}
                    ],
                }]
            }
        raise AssertionError(name)


@pytest.mark.asyncio
async def test_find_food_exposes_one_store_ref_for_multiple_products():
    refs = CatalogRefs()
    ctx = ToolContext(
        gateway=_GatewayFake(), user_id=None, address_id=None, lat=0, lng=0,
        store_type="restaurant", catalog_refs=refs, allergies=[], budget=None,
        confirmation=None,
        align_picks=lambda *_args: _async_empty(),
        map_mood=lambda *_args: _async_empty(),
    )
    result = await find_food(ctx, FindFoodArgs(query="pizza"))
    assert result.data["options"][0]["store_ref"] == "s1"
    assert result.data["stores"] == [{"ref": "s1", "name": "Store"}]


async def _async_empty():
    return []


@pytest.mark.asyncio
async def test_transcriber_uses_kapso_metadata_and_signed_url(monkeypatch):
    fake = _HttpFake()
    monkeypatch.setattr(voice_transcriber.httpx, "AsyncClient", lambda **_kwargs: fake)
    settings = SimpleNamespace(
        KAPSO_API_KEY=SecretStr("kapso"),
        KAPSO_PHONE_NUMBER_ID="phone",
        GROQ_API_KEY=SecretStr("groq"),
        STT_MODEL="whisper-large-v3-turbo",
    )
    assert await GroqWhisperTranscriber(settings).transcribe("media-id") == "hola"
    metadata_call, media_call, groq_call = fake.calls
    assert metadata_call[1] == "https://api.kapso.ai/meta/whatsapp/v24.0/phone/media-id"
    assert metadata_call[2]["headers"] == {"X-API-Key": "kapso"}
    assert media_call[1] == "https://cdn.example/audio.ogg"
    assert "headers" not in media_call[2]
    assert groq_call[2]["headers"] == {"Authorization": "Bearer groq"}


@pytest.mark.asyncio
async def test_transcriber_rejects_missing_audio_configuration():
    settings = SimpleNamespace(
        KAPSO_API_KEY=None,
        KAPSO_PHONE_NUMBER_ID="phone",
        GROQ_API_KEY=SecretStr("groq"),
        STT_MODEL="whisper",
    )
    with pytest.raises(RuntimeError, match="KAPSO_API_KEY"):
        await GroqWhisperTranscriber(settings).transcribe("media-id")
    with pytest.raises(ValueError, match="media_id"):
        await GroqWhisperTranscriber(settings).transcribe("")


def test_compose_declares_safe_runtime_settings():
    compose = open("docker-compose.yml", encoding="utf-8").read()
    for name in (
        "PUBLIC_BASE_URL",
        "MCP_WRITES_ENABLED",
        "ORDER_MODE",
        "ORDER_MAX_TOTAL",
        "ORDER_MAX_PER_DAY",
        "CARD_IMAGES_ENABLED",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
        "WORKER_COUNT",
    ):
        assert f"{name}:" in compose
    assert "env_file:" not in compose
