import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END
from langgraph.types import Command

from api.agent_graph.prompts import (
    ASK_ADDRESS_TEXT,
    CONFIRM_REPEAT_TEXT,
    EMPTY_REPLY_FALLBACK,
    NO_ADDRESSES_TEXT,
    NOTICE_CART_CHANGED,
    ORDER_ALREADY_HANDLED_TEXT,
    ORDER_CANCELLED_TEXT,
    ORDER_FAILED_LINK_TEXT,
    ORDER_FAILED_TEXT,
    ORDER_LINK_TEXT,
    ORDER_PLACED_NUMBER_TEXT,
    ORDER_PLACED_TEXT,
    PAYMENT_NOTE_DRY_RUN,
    PAYMENT_NOTE_HANDOFF,
    PAYMENT_NOTE_LIVE,
    TOOL_LIMIT_FALLBACK,
    TOOL_LIMIT_NOTE,
    UNKNOWN_ADDRESS_LABEL,
    build_system_prompt,
)
from api.agent_graph.state import AgentState
from api.core.outbound_message import ChoiceList, ChoiceRow, OrderSummary, SummaryLine, Text
from api.ordering.confirmation import classify_confirmation
from api.ordering.profile.taste_profile import build_taste_profile
from api.ordering.tools import CatalogRefs

# --- CONSTANTS ----------------------------------------------------------------

MAX_TOOL_CALLS_PER_TURN = 6
CONTEXT_MAX_AGE_SECONDS = 30 * 60
RECENT_ORDER_SECONDS = 3 * 60 * 60
UNKNOWN_ORDER_STATUS = "desconocido"
NEUTRAL_ADDRESS_LABEL = "Dirección"
ADDRESS_REPLY_PATTERN = re.compile(r"^addr:(a\d+)$")
ORDER_MODE_DEFAULT = "dry_run"
STORE_TYPE = "restaurant"
REFRESH_OUTCOMES = frozenset({"CART_CHANGED", "EXPIRED", "NO_INTENT"})
TEXT_BY_OUTCOME = {
    "REPEAT_QUESTION": CONFIRM_REPEAT_TEXT,
    "CANCELLED": ORDER_CANCELLED_TEXT,
    "ALREADY_HANDLED": ORDER_ALREADY_HANDLED_TEXT,
}


# --- MODELS -------------------------------------------------------------------


# Everything the graph needs from outside: the model and the LLM-backed helpers, injected.
@dataclass
class GraphDeps:
    chat_model: BaseChatModel
    intents: Any
    label_confirmation: Any
    align_picks: Any
    map_mood: Any


# --- HELPERS ------------------------------------------------------------------


# Text of a message whether its content is a string or a list of blocks.
def message_text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(
        block.get("text", "") if isinstance(block, dict) else str(block) for block in content
    )


# Text of the newest human message of the turn, or empty when there is none.
def last_human_text(state: AgentState) -> str:
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage):
            return message_text(message)
    return ""


# The user id from the per-turn config, always as a UUID.
def configured_user_id(config: RunnableConfig) -> UUID:
    user_id = config["configurable"]["user_id"]
    return user_id if isinstance(user_id, UUID) else UUID(str(user_id))


# State update that closes a turn with one reply, also kept in the history for the next turn.
def reply_update(parts: list[Any], history_text: str) -> dict[str, Any]:
    return {"outbound": parts, "messages": [AIMessage(content=history_text)]}


# Text part of the final answer of a placed or failed order, from the template.
def decision_text(decision: Any) -> str:
    link = getattr(decision, "link", None)
    order_id = getattr(decision, "rappi_order_id", None)
    if decision.outcome == "PLACED":
        if order_id:
            return ORDER_PLACED_NUMBER_TEXT.format(order_id=order_id)
        return (
            f"{ORDER_PLACED_TEXT} {ORDER_LINK_TEXT.format(link=link)}"
            if link
            else ORDER_PLACED_TEXT
        )
    if link:
        return ORDER_FAILED_LINK_TEXT.format(link=link)
    return ORDER_FAILED_TEXT


# Payment line of the summary, depending on how orders are really placed.
def payment_note(confirmation: Any) -> str:
    mode = getattr(confirmation, "order_mode", ORDER_MODE_DEFAULT)
    return {"handoff": PAYMENT_NOTE_HANDOFF, "live": PAYMENT_NOTE_LIVE}.get(
        mode, PAYMENT_NOTE_DRY_RUN
    )


# Label of the address with this id, taken from the refs the graph built.
def address_label_for(catalog_refs: dict[str, Any], address_id: Any) -> str:
    for address in (catalog_refs.get("addresses") or {}).values():
        if address["address_id"] == address_id:
            return address["label"]
    return UNKNOWN_ADDRESS_LABEL


# Pulls the list a read answer carries under a key, at the top level or inside data.
def listed(response: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return response.get(key) or (response.get("data") or {}).get(key) or []


# Active address id from whoami first, then from the addresses answer.
def active_address_id(whoami: dict[str, Any], addresses: dict[str, Any]) -> Any:
    active = (whoami.get("data") or {}).get("active_address") or addresses.get("active_address")
    return active.get("id") if active else None


# Ids of the orders created less than 3 hours before now, from the history entries.
def recent_order_ids(orders: list[dict[str, Any]], now: float) -> list[Any]:
    recent: list[Any] = []
    for order in orders:
        created = parse_created_at(order.get("created_at"))
        if order.get("order_id") is not None and created and now - created <= RECENT_ORDER_SECONDS:
            recent.append(order["order_id"])
    return recent


# Epoch seconds of an ISO timestamp, or None when it is missing or malformed.
def parse_created_at(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# Readable status of one get_order_status answer, with no ids or delivery code.
def order_status_label(answer: dict[str, Any]) -> str:
    body = answer.get("data") or answer
    return str(body.get("status_label") or body.get("order_status") or UNKNOWN_ORDER_STATUS)


# Builds user_context and the address refs from the five parallel reads, with no private ids.
def build_user_context(
    reads: tuple[dict[str, Any], ...], previous_refs: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    whoami, addresses, preferences, payments, history = reads
    refs = CatalogRefs.from_dict({**previous_refs, "addresses": {}})
    labels: list[str] = []
    for address in addresses.get("addresses") or []:
        # The postal address is never a label; untagged addresses get a neutral name.
        name = address.get("tag") or NEUTRAL_ADDRESS_LABEL
        ref = refs.add_address(address["id"], name)
        labels.append(f"{name} · {ref}")
    profile = build_taste_profile(preferences, history, {})
    user_context = {
        "loaded_at": time.time(),
        "addresses": labels,
        "has_payment_method": bool(listed(payments, "payment_methods")),
        "taste": profile["taste"],
        "allergies": profile["constraints"]["allergies"],
        "profile": profile,
    }
    return user_context, refs.to_dict(), active_address_id(whoami, addresses)


# --- NODES --------------------------------------------------------------------


# The graph's nodes, bound to the injected dependencies.
class AgentNodes:
    # Keeps the dependencies and the model that can call tools.
    def __init__(self, deps: GraphDeps, tool_model: Any) -> None:
        self.deps = deps
        self.tool_model = tool_model

    # Pure code: reads Postgres (never the checkpoint) and picks confirm_gate or load_context.
    async def route(self, state: AgentState, config: RunnableConfig) -> Command:
        # 1. Old tool traffic is dropped so tool results only live for the turn that made them.
        stale = [
            RemoveMessage(id=message.id)
            for message in state.get("messages", [])
            if isinstance(message, ToolMessage)
            or (isinstance(message, AIMessage) and message.tool_calls)
        ]
        # 2. Per-turn scratch fields restart here, including the outbound list.
        reset = {
            "messages": stale,
            "outbound": [],
            "proposal": None,
            "notice": None,
            "tool_calls_used": 0,
        }
        intent = await self.deps.intents.get_live_intent(configured_user_id(config))
        target = "confirm_gate" if intent else "load_context"
        return Command(update=reset, goto=target)

    # Classifies the message, lets the confirmation service decide and answers with a template.
    async def confirm_gate(self, state: AgentState, config: RunnableConfig) -> Command:
        configurable = config["configurable"]
        text = last_human_text(state)
        # 1. The LLM label alone is never enough: code rules can downgrade it.
        label = classify_confirmation(text, await self.deps.label_confirmation(text))
        decision = await configurable["confirmation"].decide(
            user_id=configured_user_id(config), label=label
        )
        # 2. A stale cart or intent means starting over: cancel, reload, let the agent re-propose.
        if decision.outcome in REFRESH_OUTCOMES:
            return Command(update={"notice": NOTICE_CART_CHANGED}, goto="cancel_intent")
        # 3. Everything else ends the turn with a template that carries the order number or link.
        body = TEXT_BY_OUTCOME.get(decision.outcome) or decision_text(decision)
        return Command(update=reply_update([Text(body=body)], body), goto=END)

    # Makes sure no live intent survives a cart change or expiry, then the turn goes on.
    async def cancel_intent(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        intent = await self.deps.intents.get_live_intent(configured_user_id(config))
        if intent:
            await self.deps.intents.cancel(intent.id)
        return {}

    # Refreshes the full context only when absent or older than 30 minutes; every turn still
    # refreshes recent order statuses, and an explicit address reply overrides the active one.
    async def load_context(self, state: AgentState, config: RunnableConfig) -> Command:
        user_context = state.get("user_context") or {}
        refs = state.get("catalog_refs") or {}
        slots = dict(state.get("session_slots") or {})
        update: dict[str, Any] = {}
        # 1. Avoid the full MCP context read unless it is missing or stale.
        age = time.time() - user_context.get("loaded_at", 0)
        history = None
        if not user_context or age > CONTEXT_MAX_AGE_SECONDS:
            gateway = config["configurable"]["gateway"]
            reads = await asyncio.gather(
                gateway.call("whoami", {}),
                gateway.call("get_user_addresses", {}),
                gateway.call("get_user_preferences", {}),
                gateway.call(
                    "get_user_payment_methods", {"store_type": STORE_TYPE, "default_only": True}
                ),
                gateway.call("get_order_history", {}),
            )
            history = reads[4]
            user_context, refs, active = build_user_context(tuple(reads), refs)
            update.update({"user_context": user_context, "catalog_refs": refs})
            # 2. The active address is only the default; a user's explicit address pick wins.
            slots.setdefault("address_id", active)
        # 3. "addr:a1" resolves against loaded refs, updates the slot, and becomes agent text.
        picked = self.address_pick(state, refs)
        if picked:
            slots["address_id"], label, message = picked
            update["messages"] = [message]
            update["notice"] = f"El usuario eligió la dirección {label}."
        # 4. Every turn, in-flight orders get their status refreshed; only the label is kept.
        gateway = config["configurable"]["gateway"]
        order_statuses = await self.read_order_statuses(gateway, history)
        context = dict(update.get("user_context") or user_context)
        context["order_statuses"] = order_statuses
        update["user_context"] = context
        update["session_slots"] = slots
        # 4. No selected address sends the graph to ask_address; otherwise the agent proceeds.
        goto = "agent" if slots.get("address_id") else "ask_address"
        return Command(update=update, goto=goto)

    # Reads the status label of each order placed in the last 3 hours; ids are never kept.
    async def read_order_statuses(self, gateway: Any, history: dict[str, Any] | None) -> list[str]:
        # 1. A reload already fetched the history; otherwise read page 1 again, nothing is stored.
        history = history or await gateway.call("get_order_history", {})
        # 2. Only orders from the last 3 hours are worth a status call.
        order_ids = recent_order_ids(listed(history, "orders"), time.time())
        # 3. get_order_status gives the fresh state of each one, read in parallel.
        answers = await asyncio.gather(
            *(gateway.call("get_order_status", {"order_id": order_id}) for order_id in order_ids)
        )
        # 4. Only the readable label goes to the state, nothing that identifies the order.
        return [order_status_label(answer) for answer in answers]

    # Resolves an "addr:aN" reply to (address id, label, rewritten message), or None.
    def address_pick(
        self, state: AgentState, refs: dict[str, Any]
    ) -> tuple[Any, str, HumanMessage] | None:
        match = ADDRESS_REPLY_PATTERN.match(last_human_text(state).strip())
        address = (refs.get("addresses") or {}).get(match.group(1)) if match else None
        if not address:
            return None
        original = state["messages"][-1]
        rewritten = HumanMessage(content=f"Usa la dirección {address['label']}", id=original.id)
        return address["address_id"], address["label"], rewritten

    # Presents the addresses loaded in context; the user's addr: reply is resolved next turn.
    async def ask_address(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        addresses = (state.get("catalog_refs") or {}).get("addresses") or {}
        if not addresses:
            return reply_update([Text(body=NO_ADDRESSES_TEXT)], NO_ADDRESSES_TEXT)
        rows = [ChoiceRow(ref=ref, title=address["label"]) for ref, address in addresses.items()]
        part = ChoiceList(kind="addr", body=ASK_ADDRESS_TEXT, rows=rows)
        return reply_update([part], ASK_ADDRESS_TEXT)

    # One ReAct step: asks the model, allowing one tool call at a time and six per turn.
    async def agent(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        used = state.get("tool_calls_used", 0)
        at_limit = used >= MAX_TOOL_CALLS_PER_TURN
        prompt = build_system_prompt(
            state.get("user_context") or {}, state.get("session_slots") or {}, state.get("notice")
        )
        system = SystemMessage(content=f"{prompt}\n{TOOL_LIMIT_NOTE}" if at_limit else prompt)
        model = self.deps.chat_model if at_limit else self.tool_model
        response = await model.ainvoke([system, *state["messages"]], config)
        outbound = list(state.get("outbound") or [])
        # 1. One call per step keeps cart writes and ref numbering strictly sequential.
        if response.tool_calls and not at_limit:
            first_call = response.model_copy(update={"tool_calls": response.tool_calls[:1]})
            return {"messages": [first_call], "tool_calls_used": used + 1}
        # 2. Past the limit a model that still asks for tools is overridden with a plain reply.
        text = message_text(response).strip()
        if response.tool_calls:
            text = text or TOOL_LIMIT_FALLBACK
        text = text or EMPTY_REPLY_FALLBACK
        reply = AIMessage(content=text, id=response.id)
        return {"messages": [reply], "outbound": [*outbound, Text(body=text)]}

    # Shows the exact order summary from the proposal, as a template, and ends the turn.
    async def present_summary(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        proposal = state["proposal"]
        slots = state.get("session_slots") or {}
        summary = OrderSummary(
            store_name=proposal["store_name"] or "",
            lines=[
                SummaryLine(
                    name=line.get("name", ""),
                    units=int(line.get("units", 1)),
                    price=int(line.get("price", 0)),
                )
                for line in proposal["lines"]
            ],
            delivery_fee=int(proposal["delivery_fee"] or 0),
            total=int(proposal["total"] or 0),
            currency=proposal["currency"],
            address_label=address_label_for(
                state.get("catalog_refs") or {}, slots.get("address_id")
            ),
            payment_note=payment_note(config["configurable"]["confirmation"]),
        )
        history = (
            f"Pedido propuesto en {summary.store_name} por {summary.total}; "
            "falta que el usuario confirme."
        )
        return reply_update([*(state.get("outbound") or []), summary], history)
