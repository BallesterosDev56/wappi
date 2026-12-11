import re
import uuid
from typing import Any

import psycopg
import pytest

from tests.acceptance.builders import seed_user
from tests.acceptance.fakes import (
    ADD_CARD_URL,
    HOME_ADDRESS_ID,
    NO_ADDRESSES_RESPONSE,
    FakeMcpTransport,
    build_view_cart,
)
from tests.acceptance.voice_builders import FakeKapso, RecordingSender

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

CHAT_ID = "573001112233"
CART_TOTAL = 42500
MAX_CALLS_PER_TURN = 6
LLM_TOOL_NAMES = {
    "find_food",
    "get_store_menu",
    "get_product_options",
    "update_cart",
    "view_cart",
    "reorder_usual",
    "save_preference",
    "request_order_confirmation",
}
REAL_ID_PATTERN = re.compile(r"p-\d{4}|9000\d\d|5551")
NO_PAYMENT_METHODS = {"status": "success", "message": "ok", "payment_methods": []}


# --- HELPERS ------------------------------------------------------------------


# Picks the first two candidates with a reason, like the alignment model would.
async def fake_align_picks(candidates: list, mood: str | None, budget: int | None) -> list[dict]:
    return [{"ref": candidate.ref, "reason": "rico"} for candidate in candidates[:2]]


# Maps any mood to the first category it is offered.
async def fake_map_mood(mood: str, category_names: list[str]) -> list[str]:
    return category_names[:1]


# Always answers CONFIRM, the worst case for the voice rules.
async def always_confirm(text: str) -> str:
    return "CONFIRM"


# The runner under test over the fake MCP, the real intent table and the given sender.
def build_runner(
    session_factory: Any,
    transport: FakeMcpTransport,
    user_id: uuid.UUID,
    sender: Any,
    order_mode: str = "handoff",
) -> Any:
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.ordering.confirmation import OrderConfirmationService
    from api.ordering.mcp_gateway import McpGateway
    from api.voice.confirmation import VoiceConfirmationHandler
    from api.voice.tool_runner import VoiceToolRunner

    gateway = McpGateway(transport=transport, writes_enabled=True)
    intents = OrderIntentDbService(session_factory)
    return VoiceToolRunner(
        gateway=gateway,
        user_id=user_id,
        chat_id=CHAT_ID,
        confirmation=OrderConfirmationService(
            intents=intents, gateway=gateway, order_mode=order_mode,
            max_total=1_000_000, max_per_day=3,
        ),
        confirmation_voice=VoiceConfirmationHandler(
            intents=intents, sender=sender, label_confirmation=always_confirm
        ),
        sender=sender,
        align_picks=fake_align_picks,
        map_mood=fake_map_mood,
        max_calls_per_turn=MAX_CALLS_PER_TURN,
    )


# --- FIXTURES -----------------------------------------------------------------


# A known user.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, CHAT_ID, rappi_user_id="987654321")


# A fake MCP whose cart totals 42.500 COP.
@pytest.fixture
def transport() -> FakeMcpTransport:
    return FakeMcpTransport({"view_cart": build_view_cart(CART_TOTAL)})


# A recording sender.
@pytest.fixture
def sender() -> RecordingSender:
    return RecordingSender()


# The runner on those fakes.
@pytest.fixture
def runner(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, sender: RecordingSender
) -> Any:
    return build_runner(session_factory, transport, user_id, sender)


# --- TESTS: SHARED PIECES MOVED OUT OF LANGGRAPH ------------------------------


# Card building and address lookup live outside agent_graph, and agent_graph reuses them.
def test_shared_helpers_moved_out_of_agent_graph() -> None:
    from api.agent_graph import tool_adapter
    from api.channels.whatsapp.option_cards import build_option_cards
    from api.ordering.tools.addresses import read_address_coordinates

    assert tool_adapter.build_option_cards is build_option_cards
    assert tool_adapter.read_address_coordinates is read_address_coordinates


# --- TESTS: TOOL SET ----------------------------------------------------------


# The voice LLM gets exactly the 8 LLM_TOOLS; place_order is not one and cannot be run.
async def test_same_eight_tools_and_no_place_order(
    runner: Any, transport: FakeMcpTransport
) -> None:
    assert {spec.name for spec in runner.tool_specs()} == LLM_TOOL_NAMES
    outcome = await runner.run("place_order", {"confirm": True})
    assert outcome.error is True
    assert transport.calls_to("place_order") == []


# --- TESTS: REFS AND CARDS ----------------------------------------------------


# find_food speaks to the LLM in short refs and sends the cards to the chat right away.
async def test_find_food_uses_refs_and_sends_cards(
    runner: Any, sender: RecordingSender
) -> None:
    from api.core.outbound_message import OptionCard

    runner.start_turn()
    outcome = await runner.run("find_food", {"query": "algo picante"})
    assert outcome.error is False
    assert "p1" in outcome.summary
    assert not REAL_ID_PATTERN.search(outcome.summary), outcome.summary
    assert "http" not in outcome.summary
    cards = sender.parts(OptionCard)
    assert 1 <= len(cards) <= 3
    assert {chat for chat, _ in sender.sent} == {CHAT_ID}


# Cards go through the real OutboundSender + Kapso renderer to the caller's chat.
async def test_cards_render_through_outbound_sender(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    from api.channels.whatsapp.kapso_client import KapsoClient
    from api.turns.outbound_sender import OutboundSender

    kapso = FakeKapso()
    sender = OutboundSender(KapsoClient("k", "PHONE", kapso.client()), card_images_enabled=False)
    runner = build_runner(session_factory, transport, user_id, sender)
    runner.start_turn()
    await runner.run("find_food", {"query": "picante"})
    assert 1 <= len(kapso.sent_messages) <= 4
    assert all(message["to"] == CHAT_ID for message in kapso.sent_messages)


# Refs translate back to real ids with the caller's active address; unknown refs fail cleanly.
async def test_update_cart_translates_refs(runner: Any, transport: FakeMcpTransport) -> None:
    runner.start_turn()
    await runner.run("find_food", {"query": "picante"})
    bad = await runner.run("update_cart", {"items": [{"product_ref": "p99", "units": 1}]})
    assert bad.error is True
    assert transport.calls_to("create_shopping_cart") == []
    good = await runner.run("update_cart", {"items": [{"product_ref": "p1", "units": 2}]})
    assert good.error is False
    [cart_call] = transport.calls_to("create_shopping_cart")
    assert cart_call["address_id"] == HOME_ADDRESS_ID
    assert re.fullmatch(r"p-\d{4}", cart_call["products"][0]["id"])
    assert cart_call["products"][0]["units"] == 2


# Invalid arguments come back as an error outcome instead of crashing the call.
async def test_invalid_arguments_are_an_error_outcome(runner: Any) -> None:
    runner.start_turn()
    outcome = await runner.run("update_cart", {"items": "two pizzas"})
    assert outcome.error is True


# With no active address the tools do not search blind; the LLM is told to ask for one.
async def test_no_active_address(
    session_factory: Any, user_id: uuid.UUID, sender: RecordingSender
) -> None:
    transport = FakeMcpTransport({"get_user_addresses": NO_ADDRESSES_RESPONSE})
    runner = build_runner(session_factory, transport, user_id, sender)
    runner.start_turn()
    outcome = await runner.run("find_food", {"query": "picante"})
    assert outcome.error is True
    assert "direcci" in outcome.summary.lower()
    assert transport.calls_to("search_stores_products_available") == []


# --- TESTS: LIMITS ------------------------------------------------------------


# At most 6 tool calls per turn; a new turn resets the count.
async def test_six_calls_per_turn(runner: Any, transport: FakeMcpTransport) -> None:
    runner.start_turn()
    outcomes = [await runner.run("view_cart", {}) for _ in range(MAX_CALLS_PER_TURN + 1)]
    assert [o.error for o in outcomes] == [False] * MAX_CALLS_PER_TURN + [True]
    assert len(transport.calls_to("view_cart")) == MAX_CALLS_PER_TURN
    runner.start_turn()
    assert (await runner.run("view_cart", {})).error is False


# --- TESTS: CONFIRMATION FROM A CALL ------------------------------------------


# request_order_confirmation: PENDING intent, summary in words to speak, digits to the chat.
async def test_request_order_confirmation_speaks_and_sends_summary(
    runner: Any, sender: RecordingSender, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    from api.core.outbound_message import OrderSummary

    runner.start_turn()
    outcome = await runner.run("request_order_confirmation", {})
    assert outcome.error is False
    assert "cuarenta y dos mil quinientos pesos" in outcome.spoken
    assert "confirmo el pedido" in outcome.spoken.lower()
    assert "http" not in outcome.spoken
    [summary] = sender.parts(OrderSummary)
    assert summary.total == CART_TOTAL and summary.address_label == "Casa"
    status = db_connection.execute(
        "SELECT status FROM order_intents WHERE user_id = %s", (user_id,)
    ).fetchone()[0]
    assert status == "PENDING"


# In live without a card, the add-card link goes to the chat and is never spoken.
async def test_payment_link_goes_to_chat_only(
    session_factory: Any, user_id: uuid.UUID, sender: RecordingSender
) -> None:
    from api.core.outbound_message import Link

    transport = FakeMcpTransport(
        {"view_cart": build_view_cart(CART_TOTAL), "get_user_payment_methods": NO_PAYMENT_METHODS}
    )
    runner = build_runner(session_factory, transport, user_id, sender, order_mode="live")
    runner.start_turn()
    outcome = await runner.run("request_order_confirmation", {})
    assert [link.url for link in sender.parts(Link)] == [ADD_CARD_URL]
    assert "http" not in (outcome.spoken or "") and "http" not in outcome.summary
    assert transport.calls_to("place_order") == []


# --- TESTS: PIPECAT ADAPTER ---------------------------------------------------


# The tools become Pipecat FunctionSchemas with the same names and argument schemas.
async def test_tools_schema_for_pipecat(runner: Any) -> None:
    from pipecat.adapters.schemas.tools_schema import ToolsSchema

    from api.voice.media.pipecat_tools import build_tools_schema

    schema = build_tools_schema(runner)
    assert isinstance(schema, ToolsSchema)
    by_name = {function.name: function for function in schema.standard_tools}
    assert set(by_name) == LLM_TOOL_NAMES
    assert {"query", "mood", "budget"} <= set(by_name["find_food"].properties)
    assert "items" in by_name["update_cart"].required
    assert all(function.description for function in by_name.values())


# Registered handlers run through the runner and hand the summary back to Pipecat.
async def test_registered_handlers_call_runner(runner: Any) -> None:
    from pipecat.services.llm_service import FunctionCallParams

    from api.voice.media.pipecat_tools import register_voice_tools

    # Minimal LLM service: only keeps what was registered.
    class FakeLlm:
        # Starts with nothing registered.
        def __init__(self) -> None:
            self.handlers: dict[str, Any] = {}

        # Same call shape as LLMService.register_function.
        def register_function(self, name: str, handler: Any, **kwargs: Any) -> None:
            self.handlers[name] = handler

    llm = FakeLlm()
    register_voice_tools(llm, runner)
    assert set(llm.handlers) == LLM_TOOL_NAMES
    results: list[Any] = []

    # Collects what the handler returns to the LLM.
    async def result_callback(result: Any, **kwargs: Any) -> None:
        results.append(result)

    runner.start_turn()
    params = FunctionCallParams(
        function_name="find_food",
        tool_call_id="call-1",
        arguments={"query": "picante"},
        llm=llm,
        pipeline_worker=None,
        context=None,
        result_callback=result_callback,
    )
    await llm.handlers["find_food"](params)
    assert len(results) == 1
    assert "p1" in str(results[0])
    assert not REAL_ID_PATTERN.search(str(results[0]))
