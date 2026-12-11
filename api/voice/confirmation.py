import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from api.core.outbound_message import Link, OrderSummary, OutboundMessage, SummaryLine, Text
from api.db_services.order_intent_db_service import OrderIntentDbService
from api.ordering.confirmation import (
    ConfirmationLabel,
    Decision,
    OrderConfirmationService,
    Proposal,
    classify_confirmation,
)
from api.voice import phrases
from api.voice.spoken_amount import amount_in_spanish_words

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

PENDING_STATUS = "PENDING"
NON_WORD_PATTERN = re.compile(r"[^\w\s]")
CANCELLED_OUTCOMES = frozenset({"CANCELLED", "EXPIRED", "CART_CHANGED"})
DEFAULT_CURRENCY = "COP"


# --- HELPERS ------------------------------------------------------------------


# Lowercases, drops accents and punctuation, collapses spaces, so ASR noise cannot hide the phrase.
def normalize_transcript(transcript: str) -> str:
    decomposed = unicodedata.normalize("NFKD", transcript.casefold())
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    without_signs = NON_WORD_PATTERN.sub("", without_accents)
    return " ".join(without_signs.split())


# True when the transcript is exactly the confirmation phrase once normalized.
def is_confirmation_phrase(transcript: str) -> bool:
    return normalize_transcript(transcript) == phrases.CONFIRM_COMMAND


# Reads one cart line as "2 Alitas" for the spoken summary (no prices).
def _spoken_line(line: Any) -> str:
    return f"{line.get('units', 1)} {line.get('name', '')}".strip()


# Builds the chat summary lines (with figures) from the cart lines of a proposal.
def _summary_lines(lines: list[Any]) -> list[SummaryLine]:
    return [
        SummaryLine(
            name=line.get("name", ""), units=line.get("units", 1), price=line.get("price", 0)
        )
        for line in lines
    ]


# --- CLASSIFIER ---------------------------------------------------------------


# Voice classifier: only the exact phrase confirms, a CONFIRM from the §6 rules is downgraded.
def classify_voice_confirmation(transcript: str, llm_label: str | None) -> ConfirmationLabel:
    # 1. The exact phrase wins without looking at the LLM label, so a bad label cannot block it.
    if is_confirmation_phrase(transcript):
        return ConfirmationLabel.CONFIRM
    # 2. No label means we cannot tell what the user wanted.
    if llm_label is None:
        return ConfirmationLabel.UNCLEAR
    # 3. Use the text rules from §6, then never let anything but the exact phrase confirm.
    label = classify_confirmation(transcript, llm_label)
    if label == ConfirmationLabel.CONFIRM:
        return ConfirmationLabel.UNCLEAR
    return label


# --- HANDLER ------------------------------------------------------------------


# Runs order confirmation during a call: shows the summary and decides every transcript in code.
class VoiceConfirmationHandler:
    # Intents, chat sender and the small LLM labeler are injected so tests can fake all three.
    def __init__(
        self,
        *,
        intents: OrderIntentDbService,
        sender: Any,
        label_confirmation: Callable[[str], Awaitable[str]],
    ) -> None:
        self._intents = intents
        self._sender = sender
        self._label_confirmation = label_confirmation

    # True while the user has a live PENDING intent, which is when transcripts skip the agent.
    async def pending_for(self, user_id: UUID) -> bool:
        intent = await self._intents.get_live_intent(user_id)
        return intent is not None and intent.status == PENDING_STATUS

    # Sends the summary with figures to the chat and returns the same summary as speakable text.
    async def present_proposal(
        self,
        *,
        wa_id: str,
        proposal: Proposal,
        address_label: str,
        payment_note: str,
        trace_id: str = "",
    ) -> str:
        # 1. The chat gets the exact figures in the same step as the spoken summary.
        lines = proposal.lines or []
        summary = OrderSummary(
            store_name=proposal.store_name or "",
            lines=_summary_lines(lines),
            delivery_fee=proposal.delivery_fee or 0,
            total=proposal.total or 0,
            currency=proposal.currency or DEFAULT_CURRENCY,
            address_label=address_label,
            payment_note=payment_note,
        )
        await self._sender.send(wa_id, OutboundMessage(parts=[summary]), trace_id)
        # 2. The voice version says the total in words and never reads money digits or links.
        return phrases.SUMMARY_TEMPLATE.format(
            store=proposal.store_name,
            products=", ".join(_spoken_line(line) for line in lines),
            total_words=amount_in_spanish_words(proposal.total or 0),
            address=address_label,
            payment=payment_note,
        )

    # Decides a transcript when an intent is PENDING; returns None when the LLM should handle it.
    async def handle_transcript(
        self,
        *,
        user_id: UUID,
        wa_id: str,
        transcript: str,
        confirmation: OrderConfirmationService,
        trace_id: str = "",
    ) -> str | None:
        # 1. Without a PENDING intent this is a normal turn for the agent.
        if not await self.pending_for(user_id):
            return None
        # 2. The code classifies the transcript; the agent LLM never sees it.
        label = await self._classify(transcript)
        # 3. Same decide() as the text channel, so the PENDING -> PLACING claim runs once.
        decision = await confirmation.decide(user_id=user_id, label=label)
        # 4. Chat gets receipt or link; the voice gets a fixed phrase.
        return await self._reply_for(decision, wa_id, trace_id)

    # Labels the transcript; the small LLM is only asked when it is not the exact phrase.
    async def _classify(self, transcript: str) -> ConfirmationLabel:
        if is_confirmation_phrase(transcript):
            return ConfirmationLabel.CONFIRM
        try:
            llm_label = await self._label_confirmation(transcript)
        except Exception:
            # A broken labeler must not confirm anything, so it counts as an unclear answer.
            logger.exception("Voice confirmation labeler failed; treating as UNCLEAR")
            llm_label = None
        return classify_voice_confirmation(transcript, llm_label)

    # Turns a decision into a fixed spoken phrase; links and receipts go to the chat.
    async def _reply_for(self, decision: Decision, wa_id: str, trace_id: str) -> str | None:
        outcome = decision.outcome
        if outcome == "REPEAT_QUESTION":
            return phrases.REPEAT_QUESTION_PHRASE
        if outcome in CANCELLED_OUTCOMES:
            return phrases.CANCELLED_PHRASE
        if outcome == "ALREADY_HANDLED":
            return phrases.ALREADY_HANDLED_PHRASE
        if outcome == "NO_INTENT":
            return None
        if decision.link:
            link = Link(label=phrases.CHAT_LINK_LABEL, url=decision.link)
            await self._sender.send(wa_id, OutboundMessage(parts=[link]), trace_id)
            return phrases.LINK_IN_CHAT_PHRASE
        if outcome == "PLACED":
            await self._sender.send(wa_id, self._receipt(decision), trace_id)
            return phrases.RECEIPT_PHRASE
        return phrases.ORDER_FAILED_PHRASE

    # The receipt message for the chat, with the Rappi order number when there is one.
    def _receipt(self, decision: Decision) -> OutboundMessage:
        if decision.rappi_order_id:
            body = phrases.CHAT_RECEIPT_WITH_NUMBER_TEXT.format(order_id=decision.rappi_order_id)
        else:
            body = phrases.CHAT_RECEIPT_TEXT
        return OutboundMessage(parts=[Text(body=body)])
