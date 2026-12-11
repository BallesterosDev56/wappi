from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage, ToolMessage
from langgraph.graph.message import add_messages

from api.core.outbound_message import ChoiceList, Link, OptionCard, OrderSummary, Text

# --- CONSTANTS ----------------------------------------------------------------

MAX_STATE_MESSAGES = 12


# --- HELPERS ------------------------------------------------------------------


# Merges new messages like add_messages and keeps only the last 12, never starting on a tool result.
def add_and_trim_messages(
    existing: list[AnyMessage], incoming: list[AnyMessage]
) -> list[AnyMessage]:
    # 1. Merge first so ids, replacements and RemoveMessage behave exactly like add_messages.
    merged = add_messages(existing, incoming)
    trimmed = merged[-MAX_STATE_MESSAGES:]
    # 2. A tool result without the AI message that asked for it breaks provider APIs, so drop it.
    while trimmed and isinstance(trimmed[0], ToolMessage):
        trimmed = trimmed[1:]
    return trimmed


# --- MODELS -------------------------------------------------------------------

OutboundPart = Text | OptionCard | ChoiceList | OrderSummary | Link


# What the graph remembers between turns (checkpointed) plus a few per-turn scratch fields.
class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_and_trim_messages]
    user_context: dict[str, Any]
    session_slots: dict[str, Any]
    catalog_refs: dict[str, Any]
    outbound: list[OutboundPart]
    proposal: dict[str, Any] | None
    notice: str | None
    tool_calls_used: int
