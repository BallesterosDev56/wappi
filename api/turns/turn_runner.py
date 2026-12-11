import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.messages import HumanMessage

from api.core.json_logging import trace_id_context
from api.core.outbound_message import OutboundMessage, Text
from api.db_services.inbound_message_db_service import ClaimedMessage

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

TRACE_REF_LENGTH = 8
SLOW_TURN_AFTER_S = 20.0
SLOW_TURN_TEXT = "Sigo buscando…"
GENERIC_ERROR_TEXT = "Algo salió mal de mi lado. Intenta de nuevo en un momento. Referencia: {ref}"
UNKNOWN_TRACE_ID = "unknown"
REPLY_ACTIONS = frozenset({"NOTICE", "AUTH_REPLY", "UNLINKED"})
SILENT_ACTIONS = frozenset({"IGNORE", "DROP"})

TurnConfigFactory = Callable[[ClaimedMessage], Awaitable[dict[str, Any]]]
LangfuseCallbackFactory = Callable[[str], Any]


# --- RUNNER -------------------------------------------------------------------


# Runs one queued message end to end: gate, graph, reply, and the queue bookkeeping around it.
class TurnRunner:
    # Every collaborator is injected so tests can swap the gate, graph and sender.
    def __init__(
        self,
        *,
        inbound: Any,
        pre_gate: Any,
        graph: Any,
        sender: Any,
        turn_config: TurnConfigFactory,
        langfuse_callback_factory: LangfuseCallbackFactory | None = None,
        max_attempts: int = 3,
        slow_turn_after_s: float = SLOW_TURN_AFTER_S,
    ) -> None:
        self._inbound = inbound
        self._pre_gate = pre_gate
        self._graph = graph
        self._sender = sender
        self._turn_config = turn_config
        self._langfuse_callback_factory = langfuse_callback_factory
        self._max_attempts = max_attempts
        self._slow_turn_after_s = slow_turn_after_s

    # Handles the next message; False means the queue was empty.
    async def run_once(self) -> bool:
        claimed = await self._inbound.claim_next(max_attempts=self._max_attempts)
        if claimed is None:
            return False
        trace_id = claimed.trace_id or UNKNOWN_TRACE_ID
        # 1. One trace id from the webhook to the reply: every log below carries it.
        with trace_id_context(trace_id):
            try:
                await self._run_turn(claimed, trace_id)
            except asyncio.CancelledError:
                raise
            except Exception as turn_error:
                await self._handle_failure(claimed, trace_id, turn_error)
            else:
                await self._inbound.mark_done(claimed.id)
        return True

    # Evaluates the gate and either replies directly or runs the agent graph.
    async def _run_turn(self, claimed: ClaimedMessage, trace_id: str) -> None:
        decision = await self._pre_gate.evaluate(claimed)
        if decision.action in SILENT_ACTIONS:
            return
        if decision.action in REPLY_ACTIONS:
            await self._send_text(claimed.wa_id, decision.reply or "", trace_id)
            return
        await self._run_agent(claimed, decision, trace_id)

    # Marks the message read, runs the graph with a "still searching" timer, and sends the answer.
    async def _run_agent(self, claimed: ClaimedMessage, decision: Any, trace_id: str) -> None:
        await self._sender.mark_read_and_typing(claimed.wa_id, claimed.external_id)
        config = await self._turn_config(claimed)
        if self._langfuse_callback_factory is not None:
            config = dict(config)
            callbacks = list(config.get("callbacks") or [])
            callbacks.append(self._langfuse_callback_factory(trace_id))
            config["callbacks"] = callbacks
            config["run_name"] = "WAPI WhatsApp turn"
            config["tags"] = [*config.get("tags", []), "wapi", "whatsapp"]
            config["metadata"] = {
                **config.get("metadata", {}),
                "langfuse_user_id": _anonymous_user_id(claimed.user_id),
                "langfuse_session_id": f"wapi-{_anonymous_user_id(claimed.user_id)}",
            }
        # 1. A list reply travels as its id ("addr:a1"); the graph resolves it against its refs.
        turn_input = {"messages": [HumanMessage(content=decision.reply_id or decision.text or "")]}
        slow_notice = asyncio.create_task(self._send_slow_notice(claimed.wa_id, trace_id))
        try:
            state = await self._graph.ainvoke(turn_input, config)
        finally:
            slow_notice.cancel()
        parts = state.get("outbound") or []
        if parts:
            await self._sender.send(claimed.wa_id, OutboundMessage(parts=parts), trace_id)


    # After the slow-turn delay, tells the user we are still working; cancelled when the turn ends.
    async def _send_slow_notice(self, wa_id: str, trace_id: str) -> None:
        await asyncio.sleep(self._slow_turn_after_s)
        await self._send_text(wa_id, SLOW_TURN_TEXT, trace_id)

    # Sends one plain text to the user.
    async def _send_text(self, wa_id: str, body: str, trace_id: str) -> None:
        await self._sender.send(wa_id, OutboundMessage(parts=[Text(body=body)]), trace_id)

    # Records the failed attempt; the last one also sends the user one generic message with a ref.
    async def _handle_failure(
        self, claimed: ClaimedMessage, trace_id: str, turn_error: Exception
    ) -> None:
        logger.exception("Turn failed for message %s", claimed.id)
        await self._inbound.mark_failed_attempt(
            claimed.id, repr(turn_error), max_attempts=self._max_attempts
        )
        if claimed.attempts < self._max_attempts:
            return
        # 1. Only the reference leaves the system; the real error stays in the row and the logs.
        text = GENERIC_ERROR_TEXT.format(ref=trace_id[:TRACE_REF_LENGTH])
        try:
            await self._send_text(claimed.wa_id, text, trace_id)
        except Exception:
            logger.exception("Could not send the error message for message %s", claimed.id)


def _anonymous_user_id(user_id: Any) -> str:
    """Return a stable pseudonymous id for grouping traces without uploading a phone number."""
    return hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()[:20]
