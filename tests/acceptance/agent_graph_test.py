import copy
import uuid
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from tests.acceptance.builders import seed_user
from tests.acceptance.fakes import (
    ADDRESSES_RESPONSE,
    FAKE_ACCESS_TOKEN,
    FAKE_RAPPI_USER_ID,
    FAKE_WA_ID,
    WHOAMI_RESPONSE,
    FakeMcpTransport,
    scripted_chat_model,
    tool_call_message,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

MAX_TOOL_CALLS = 6
MAX_STATE_MESSAGES = 12
AGENT_REPLY = "Te recomiendo unas alitas picantes."


# --- MODELS -------------------------------------------------------------------


# OrderConfirmationService stand-in: records decisions and answers a scripted outcome.
class FakeConfirmation:
    # Starts with the outcome every decide call will return.
    def __init__(self, outcome: str = "PLACED") -> None:
        self.outcome = outcome
        self.decisions: list[dict[str, Any]] = []
        self.proposals: list[dict[str, Any]] = []

    # Records the decision and answers the scripted outcome.
    async def decide(self, **kwargs: Any) -> Any:
        self.decisions.append(kwargs)
        return SimpleNamespace(outcome=self.outcome, link=None, rappi_order_id="7770001")

    # Records the proposal and answers like a fresh PENDING intent.
    async def propose(self, **kwargs: Any) -> Any:
        self.proposals.append(kwargs)
        return SimpleNamespace(
            outcome="PENDING",
            link=None,
            intent_id=uuid.uuid4(),
            total=45900,
            store_name="Picante House",
            lines=[{"name": "Alitas picantes x8", "units": 1, "price": 40900}],
            delivery_fee=5000,
            currency="COP",
        )


# --- HELPERS ------------------------------------------------------------------


# The LLM label step: always says CONFIRM, so only the code rules can downgrade it.
async def always_confirm(text: str) -> str:
    return "CONFIRM"


# Alignment stand-in: picks the first two candidates.
async def fake_align_picks(candidates: list, mood: str | None, budget: int | None) -> list[dict]:
    return [{"ref": candidate.ref, "reason": "rico"} for candidate in candidates[:2]]


# Mood stand-in: picks the first category.
async def fake_map_mood(mood: str, category_names: list[str]) -> list[str]:
    return category_names[:1]


# Builds the graph with a scripted model over the test database.
def build_graph(session_factory: Any, model_messages: list, checkpointer: InMemorySaver) -> Any:
    from api.agent_graph import GraphDeps, build_agent_graph
    from api.db_services.order_intent_db_service import OrderIntentDbService

    deps = GraphDeps(
        chat_model=scripted_chat_model(model_messages),
        intents=OrderIntentDbService(session_factory),
        label_confirmation=always_confirm,
        align_picks=fake_align_picks,
        map_mood=fake_map_mood,
    )
    return build_agent_graph(deps, checkpointer=checkpointer)


# Per-turn config: thread per user plus the user's gateway and confirmation service.
def turn_config(user_id: uuid.UUID, transport: FakeMcpTransport, confirmation: Any) -> dict:
    from api.ordering.mcp_gateway import McpGateway

    return {
        "configurable": {
            "thread_id": str(user_id),
            "user_id": user_id,
            "gateway": McpGateway(transport=transport, writes_enabled=True),
            "confirmation": confirmation,
        }
    }


# Runs one turn and returns (visited node names, final state).
async def run_turn(graph: Any, text: str, config: dict) -> tuple[list[str], dict]:
    visited: list[str] = []
    async for update in graph.astream(
        {"messages": [HumanMessage(content=text)]}, config=config, stream_mode="updates"
    ):
        visited.extend(update.keys())
    state = await graph.aget_state(config)
    return visited, state.values


# Inserts a live PENDING intent for the user.
def seed_pending_intent(connection: psycopg.Connection, user_id: uuid.UUID) -> None:
    connection.execute(
        """
        INSERT INTO order_intents
            (id, user_id, channel, status, order_mode, cart_hash, store_id, store_type,
             total_minor, currency, address_id, expires_at)
        VALUES (%s, %s, 'whatsapp', 'PENDING', 'dry_run', 'h', 900001, 'restaurant',
                4590000, 'COP', 5551, now() + interval '3 minutes')
        """,
        (uuid.uuid4(), user_id),
    )


# Class names of the outbound parts, e.g. ["Text"] or ["ChoiceList"].
def outbound_kinds(state: dict) -> list[str]:
    return [type(part).__name__ for part in state["outbound"]]


# --- FIXTURES -----------------------------------------------------------------


# A known user in the database.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, FAKE_WA_ID, rappi_user_id=str(FAKE_RAPPI_USER_ID))


# --- TESTS: ROUTING -----------------------------------------------------------


# Without a live intent and with an active address, the turn goes load_context → agent.
async def test_route_without_intent_goes_to_agent(session_factory: Any, user_id: uuid.UUID) -> None:
    graph = build_graph(session_factory, [AIMessage(content=AGENT_REPLY)], InMemorySaver())
    visited, state = await run_turn(
        graph, "hola", turn_config(user_id, FakeMcpTransport(), FakeConfirmation())
    )
    assert "load_context" in visited and "agent" in visited
    assert "confirm_gate" not in visited and "ask_address" not in visited
    assert outbound_kinds(state) == ["Text"]
    assert state["outbound"][0].body == AGENT_REPLY


# With a PENDING intent the message goes to confirm_gate, never to the agent.
async def test_route_with_pending_intent_goes_to_confirm_gate(
    session_factory: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    seed_pending_intent(db_connection, user_id)
    confirmation = FakeConfirmation("PLACED")
    graph = build_graph(session_factory, [], InMemorySaver())
    visited, state = await run_turn(
        graph, "confirmo el pedido", turn_config(user_id, FakeMcpTransport(), confirmation)
    )
    assert "confirm_gate" in visited
    assert "agent" not in visited
    assert [d["label"] for d in confirmation.decisions] == ["CONFIRM"]
    assert "7770001" in str(state["outbound"])


# Code rules downgrade an LLM CONFIRM on an ambiguous "ok" before the service sees it.
async def test_confirm_gate_applies_rules_over_llm_label(
    session_factory: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    seed_pending_intent(db_connection, user_id)
    confirmation = FakeConfirmation("REPEAT_QUESTION")
    graph = build_graph(session_factory, [], InMemorySaver())
    await run_turn(graph, "ok", turn_config(user_id, FakeMcpTransport(), confirmation))
    assert [d["label"] for d in confirmation.decisions] == ["UNCLEAR"]


# A changed cart cancels the intent and the turn continues to the agent to re-propose.
async def test_changed_cart_goes_back_to_agent(
    session_factory: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    seed_pending_intent(db_connection, user_id)
    graph = build_graph(session_factory, [AIMessage(content=AGENT_REPLY)], InMemorySaver())
    visited, _ = await run_turn(
        graph,
        "confirmo el pedido",
        turn_config(user_id, FakeMcpTransport(), FakeConfirmation("CART_CHANGED")),
    )
    assert visited.index("confirm_gate") < visited.index("load_context") < visited.index("agent")


# Without an active address the turn asks for one with the saved addresses, as a/refs.
async def test_route_without_active_address_asks_for_it(
    session_factory: Any, user_id: uuid.UUID
) -> None:
    whoami = copy.deepcopy(WHOAMI_RESPONSE)
    whoami["data"]["active_address"] = None
    addresses = copy.deepcopy(ADDRESSES_RESPONSE)
    addresses["active_address"] = None
    transport = FakeMcpTransport({"whoami": whoami, "get_user_addresses": addresses})
    graph = build_graph(session_factory, [], InMemorySaver())
    visited, state = await run_turn(
        graph, "hola", turn_config(user_id, transport, FakeConfirmation())
    )
    assert "ask_address" in visited and "agent" not in visited
    choice_list = state["outbound"][0]
    assert type(choice_list).__name__ == "ChoiceList" and choice_list.kind == "addr"
    assert [row.ref for row in choice_list.rows] == ["a1", "a2"]


# --- TESTS: AGENT LOOP --------------------------------------------------------


# The agent makes at most 6 tool calls in one turn and still answers.
async def test_agent_makes_at_most_six_tool_calls(session_factory: Any, user_id: uuid.UUID) -> None:
    calls = [tool_call_message("view_cart", {}, f"call-{i}") for i in range(10)]
    transport = FakeMcpTransport()
    graph = build_graph(session_factory, [*calls, AIMessage(content="listo")], InMemorySaver())
    _, state = await run_turn(
        graph, "mi carrito", turn_config(user_id, transport, FakeConfirmation())
    )
    assert 1 <= len(transport.calls_to("view_cart")) <= MAX_TOOL_CALLS
    assert state["outbound"]


# Calling request_order_confirmation ends the turn with a templated order summary.
async def test_request_confirmation_presents_summary(
    session_factory: Any, user_id: uuid.UUID
) -> None:
    confirmation = FakeConfirmation()
    messages = [tool_call_message("request_order_confirmation", {}, "call-1")]
    graph = build_graph(session_factory, messages, InMemorySaver())
    visited, state = await run_turn(
        graph, "pídelo", turn_config(user_id, FakeMcpTransport(), confirmation)
    )
    assert "present_summary" in visited
    assert len(confirmation.proposals) == 1
    assert "OrderSummary" in outbound_kinds(state)


# The state keeps only the last 12 messages across turns.
async def test_state_keeps_last_twelve_messages(session_factory: Any, user_id: uuid.UUID) -> None:
    replies = [AIMessage(content=f"respuesta {i}") for i in range(10)]
    checkpointer = InMemorySaver()
    graph = build_graph(session_factory, replies, checkpointer)
    config = turn_config(user_id, FakeMcpTransport(), FakeConfirmation())
    for index in range(10):
        _, state = await run_turn(graph, f"mensaje {index}", config)
    assert len(state["messages"]) <= MAX_STATE_MESSAGES
    assert state["messages"][-1].content == "respuesta 9"


# User context is cached: a second turn within 30 minutes does not reload whoami.
async def test_user_context_is_not_reloaded_within_thirty_minutes(
    session_factory: Any, user_id: uuid.UUID
) -> None:
    transport = FakeMcpTransport()
    replies = [AIMessage(content="uno"), AIMessage(content="dos")]
    graph = build_graph(session_factory, replies, InMemorySaver())
    config = turn_config(user_id, transport, FakeConfirmation())
    await run_turn(graph, "hola", config)
    await run_turn(graph, "otra cosa", config)
    assert len(transport.calls_to("whoami")) == 1


# Tokens, phone numbers and the Rappi user id never reach the checkpointed state.
async def test_state_never_holds_secrets(session_factory: Any, user_id: uuid.UUID) -> None:
    checkpointer = InMemorySaver()
    messages = [
        tool_call_message("find_food", {"query": "picante"}, "call-1"),
        AIMessage(content=AGENT_REPLY),
    ]
    graph = build_graph(session_factory, messages, checkpointer)
    config = turn_config(user_id, FakeMcpTransport(), FakeConfirmation())
    await run_turn(graph, "algo picante", config)
    saved = await checkpointer.aget_tuple({"configurable": {"thread_id": str(user_id)}})
    dumped = str(saved.checkpoint)
    for secret in (FAKE_ACCESS_TOKEN, FAKE_WA_ID, str(FAKE_RAPPI_USER_ID)):
        assert secret not in dumped
    assert "McpGateway" not in dumped
