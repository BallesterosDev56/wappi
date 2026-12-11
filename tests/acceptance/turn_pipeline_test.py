import uuid
from typing import Any

import psycopg
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from tests.acceptance.builders import inbound_status, seed_inbound_message, seed_user
from tests.acceptance.fakes import FAKE_WA_ID, FakeMcpTransport, scripted_chat_model

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

AGENT_REPLY = "Te recomiendo unas alitas picantes."
TRACE_REF_LENGTH = 8
MAX_ATTEMPTS = 3


# --- MODELS -------------------------------------------------------------------


# OutboundSender stand-in: records what would go to Kapso.
class FakeSender:
    # Starts with nothing sent.
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any, str]] = []
        self.typing: list[tuple[str, str]] = []

    # Same contract as OutboundSender.send.
    async def send(self, wa_id: str, outbound: Any, trace_id: str) -> None:
        self.sent.append((wa_id, outbound, trace_id))

    # Same contract as OutboundSender.mark_read_and_typing.
    async def mark_read_and_typing(self, wa_id: str, external_id: str) -> None:
        self.typing.append((wa_id, external_id))


# Pre-gate stand-in that always returns one scripted decision.
class ScriptedGate:
    # Keeps the decision every evaluate call returns.
    def __init__(self, decision: Any) -> None:
        self.decision = decision

    # Same contract as PreGate.evaluate.
    async def evaluate(self, claimed: Any) -> Any:
        return self.decision


# A graph that blows up on every turn, to exercise the error path.
class ExplodingGraph:
    # Same entry point as the compiled graph.
    async def ainvoke(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db password=hunter2 exploded")


# --- HELPERS ------------------------------------------------------------------


# A PROCEED decision carrying the user's text.
def proceed(text: str) -> Any:
    from api.turns.pre_gate import GateDecision

    return GateDecision(action="PROCEED", text=text, reply=None, reply_id=None)


# Builds the real agent graph with a scripted model, like the worker does.
def build_graph(session_factory: Any, replies: list) -> Any:
    from api.agent_graph import GraphDeps, build_agent_graph
    from api.db_services.order_intent_db_service import OrderIntentDbService

    # Labels every confirmation as unclear; no intent exists in these tests anyway.
    async def label(text: str) -> str:
        return "UNCLEAR"

    # Alignment stand-in that picks nothing.
    async def align(candidates: list, mood: str | None, budget: int | None) -> list:
        return []

    # Mood stand-in that maps to no category.
    async def map_mood(mood: str, names: list[str]) -> list[str]:
        return []

    deps = GraphDeps(
        chat_model=scripted_chat_model(replies),
        intents=OrderIntentDbService(session_factory),
        label_confirmation=label,
        align_picks=align,
        map_mood=map_mood,
    )
    return build_agent_graph(deps, checkpointer=InMemorySaver())


# Per-turn config the runner asks for: the user's gateway and confirmation service.
async def config_for(claimed: Any) -> dict:
    from api.ordering.mcp_gateway import McpGateway

    return {
        "configurable": {
            "thread_id": str(claimed.user_id),
            "user_id": claimed.user_id,
            "gateway": McpGateway(transport=FakeMcpTransport(), writes_enabled=False),
            "confirmation": None,
        }
    }


# The turn runner wired with the given gate and graph.
def build_runner(session_factory: Any, gate: Any, graph: Any, sender: FakeSender) -> Any:
    from api.db_services.inbound_message_db_service import InboundMessageDbService
    from api.turns.turn_runner import TurnRunner

    return TurnRunner(
        inbound=InboundMessageDbService(session_factory),
        pre_gate=gate,
        graph=graph,
        sender=sender,
        turn_config=config_for,
        max_attempts=MAX_ATTEMPTS,
    )


# The trace id stored with a message.
def message_trace_id(connection: psycopg.Connection, message_id: int) -> str:
    return connection.execute(
        "SELECT trace_id FROM inbound_messages WHERE id = %s", (message_id,)
    ).fetchone()[0]


# --- FIXTURES -----------------------------------------------------------------


# A known user in the database.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, FAKE_WA_ID)


# --- TESTS --------------------------------------------------------------------


# A full turn with the fake model sends one OutboundMessage and marks the message done.
async def test_full_turn_sends_outbound_and_marks_done(
    session_factory: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    from api.core.outbound_message import OutboundMessage

    message_id = seed_inbound_message(db_connection, user_id, "wamid.turn")
    sender = FakeSender()
    graph = build_graph(session_factory, [AIMessage(content=AGENT_REPLY)])
    runner = build_runner(session_factory, ScriptedGate(proceed("hola")), graph, sender)
    assert await runner.run_once() is True
    assert len(sender.sent) == 1
    wa_id, outbound, trace_id = sender.sent[0]
    assert wa_id == FAKE_WA_ID
    assert isinstance(outbound, OutboundMessage)
    assert AGENT_REPLY in str(outbound)
    assert trace_id == message_trace_id(db_connection, message_id)
    assert sender.typing == [(FAKE_WA_ID, "wamid.turn")]
    assert inbound_status(db_connection, message_id) == "done"


# With nothing queued, run_once reports there was no work.
async def test_empty_queue_returns_false(session_factory: Any, user_id: uuid.UUID) -> None:
    runner = build_runner(
        session_factory, ScriptedGate(proceed("x")), ExplodingGraph(), FakeSender()
    )
    assert await runner.run_once() is False


# Ignored messages get no reply and are done; gate replies skip the agent.
@pytest.mark.parametrize(
    ("action", "reply", "expected_sent"),
    [
        ("IGNORE", None, 0),
        ("DROP", None, 0),
        ("NOTICE", "Vas muy rápido", 1),
        ("AUTH_REPLY", "Vincula tu cuenta", 1),
    ],
)
async def test_gate_decisions_skip_the_agent(
    session_factory: Any,
    user_id: uuid.UUID,
    db_connection: psycopg.Connection,
    action: str,
    reply: str | None,
    expected_sent: int,
) -> None:
    from api.turns.pre_gate import GateDecision

    message_id = seed_inbound_message(db_connection, user_id, f"wamid.{action}")
    sender = FakeSender()
    decision = GateDecision(action=action, text=None, reply=reply, reply_id=None)
    runner = build_runner(session_factory, ScriptedGate(decision), ExplodingGraph(), sender)
    await runner.run_once()
    assert len(sender.sent) == expected_sent
    if reply:
        assert reply in str(sender.sent[0][1])
    assert inbound_status(db_connection, message_id) == "done"


# A crashing turn is retried, and on the final failure the user gets one generic message
# with the 8-character trace reference and no internal details.
async def test_failed_turn_sends_generic_error_with_trace_ref(
    session_factory: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    message_id = seed_inbound_message(db_connection, user_id, "wamid.boom")
    trace_id = message_trace_id(db_connection, message_id)
    sender = FakeSender()
    runner = build_runner(session_factory, ScriptedGate(proceed("hola")), ExplodingGraph(), sender)
    for _ in range(MAX_ATTEMPTS):
        db_connection.execute(
            "UPDATE inbound_messages SET available_at = now() - interval '1 second' WHERE id = %s",
            (message_id,),
        )
        await runner.run_once()
    assert inbound_status(db_connection, message_id) == "failed"
    assert len(sender.sent) == 1
    error_text = str(sender.sent[0][1])
    assert trace_id[:TRACE_REF_LENGTH] in error_text
    assert "hunter2" not in error_text and "RuntimeError" not in error_text
