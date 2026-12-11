from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from api import main as main_module
from api.core.settings import Settings
from api.ordering.mcp_gateway.gateway import McpCallError
from api.ordering.mcp_gateway.streamable_http_transport import _decode_result, _result_text
from api.ordering.recommender.candidates import Candidate
from api.ordering.recommender.validation import validate_picks
from api.ordering.tools.catalog_refs import CatalogRefs
from api.ordering.tools.catalog_tools import FindFoodArgs, StoreMenuArgs, find_food, get_store_menu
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


class _StructuredFake:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def with_structured_output(self, _schema):
        return self

    async def ainvoke(self, _prompt):
        if self.error:
            raise self.error
        return self.response


def test_graph_deps_align_and_mood_success_and_llm_failure(monkeypatch):
    class _ModelFactory:
        def __init__(self, **_kwargs):
            self.model = _StructuredFake({"picks": [{"ref": "p1", "reason": "rico"}]})

        def with_structured_output(self, schema):
            if schema.__name__ == "Categories":
                return _StructuredFake({"categories": ["pizza"]})
            return self.model

        async def ainvoke(self, _prompt):
            return SimpleNamespace(content="CONFIRM")

    monkeypatch.setattr(main_module, "ChatGroq", _ModelFactory)
    monkeypatch.setattr(main_module, "ChatOpenAI", _ModelFactory)
    settings = Settings(
        _env_file=None,
        OPENAI_API_KEY="openai", GROQ_API_KEY="groq",
        LLM_AGENT_MODEL="agent", LLM_MOOD_MODEL="mood",
        LLM_ALIGN_MODEL="align", LLM_CONFIRM_MODEL="confirm",
    )
    deps = main_module.build_graph_deps(settings, None)
    candidate = Candidate(
        "p1", "product", 42, "Store", "restaurant", "Pizza", "", 120, None, 4.5, 10, None
    )

    async def exercise():
        assert await deps.align_picks([candidate], "antojo", 200) == [
            {"ref": "p1", "reason": "rico"}
        ]
        assert await deps.map_mood("antojo", ["pizza"]) == ["pizza"]

    import asyncio
    asyncio.run(exercise())

    class _FailFactory(_ModelFactory):
        def with_structured_output(self, _schema):
            return _StructuredFake(error=RuntimeError("offline fake"))

    monkeypatch.setattr(main_module, "ChatGroq", _FailFactory)
    failed = main_module.build_graph_deps(settings, None)

    async def exercise_failure():
        assert await failed.align_picks([candidate], None, None) == []
        assert await failed.map_mood("antojo", ["pizza"]) == []

    asyncio.run(exercise_failure())


def test_mcp_error_text_is_safe_and_compact() -> None:
    assert _result_text({"content": [{"type": "text", "text": "bad request"}]}) == "bad request"
    assert _result_text({"content": []}) == "unknown MCP error"


def test_mcp_transport_decodes_structured_and_json_content_and_errors():
    assert _decode_result("tool", {"structured_content": {"data": 1}}) == {"data": 1}
    assert _decode_result("tool", {"content": [{"text": '{"data": 2}'}]}) == {"data": 2}
    with pytest.raises(McpCallError):
        _decode_result("tool", {"isError": None, "is_error": True, "content": [{"text": "bad"}]})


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
        if name == "get_restaurant_store_products":
            return {"products": [{"id": "product2", "name": "Pasta", "price": 130}]}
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
    menu = await get_store_menu(ctx, StoreMenuArgs(store_ref="s1"))
    assert menu.data["store_ref"] == "s1"


async def _async_empty():
    return []


@pytest.mark.asyncio
async def test_prune_serializes_managed_cursor_before_aprune():
    from langgraph.checkpoint.base.id import uuid6

    class Cursor:
        def __init__(self, owner):
            self.owner = owner

        async def __aenter__(self):
            self.owner.active += 1
            assert self.owner.active == 1
            return self

        async def __aexit__(self, *_args):
            self.owner.active -= 1

        async def execute(self, _query):
            return None

        async def fetchall(self):
            return [{"thread_id": "thread", "checkpoint_id": str(uuid6())}]

    class Checkpointer:
        def __init__(self):
            self.active = 0
            self.prunes = []

        def _cursor(self):
            return Cursor(self)

        async def aprune(self, thread_ids, strategy):
            assert self.active == 0
            self.prunes.append((thread_ids, strategy))

    callback = main_module.build_prune_checkpoints(Checkpointer())
    assert await callback(-1) == 1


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
    assert metadata_call[1] == "https://api.kapso.ai/meta/whatsapp/v24.0/media-id"
    assert metadata_call[2]["params"] == {"phone_number_id": "phone"}
    assert metadata_call[2]["headers"] == {"X-API-Key": "kapso"}
    assert media_call[1] == "https://cdn.example/audio.ogg"
    assert "headers" not in media_call[2]
    assert groq_call[2]["headers"] == {"Authorization": "Bearer groq"}


def test_transcriber_timeout_is_configured():
    assert voice_transcriber.REQUEST_TIMEOUT_S > 0


@pytest.mark.asyncio
async def test_transcriber_rejects_metadata_without_url(monkeypatch):
    fake = _HttpFake()
    fake.get = lambda *_args, **_kwargs: None

    async def no_url(*_args, **_kwargs):
        return _Response({"id": "media-id"})

    fake.get = no_url
    monkeypatch.setattr(voice_transcriber.httpx, "AsyncClient", lambda **_kwargs: fake)
    settings = SimpleNamespace(
        KAPSO_API_KEY=SecretStr("kapso"), KAPSO_PHONE_NUMBER_ID="phone",
        GROQ_API_KEY=SecretStr("groq"), STT_MODEL="whisper",
    )
    with pytest.raises(RuntimeError, match="download URL"):
        await GroqWhisperTranscriber(settings).transcribe("media-id")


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
