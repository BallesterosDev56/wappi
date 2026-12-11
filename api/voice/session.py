import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from api.core.outbound_message import OutboundMessage, Text
from api.voice import phrases
from api.voice.session_contracts import VoiceCall
from api.voice.tool_runner import VoiceToolRunner

logger = logging.getLogger(__name__)

# --- CONSTANTS ----------------------------------------------------------------

UNLINKED_REASON = "unlinked"
MAX_DURATION_REASON = "max_duration"
ERROR_REASON = "error"
LINK_CHAT_TEXT = "Vincula tu cuenta de Rappi aquí: {link}"


# --- MODELS -------------------------------------------------------------------


# What a linked call needs while the audio runs: tools, the confirmation gate and a latency sink.
@dataclass(frozen=True)
class VoiceConversation:
    tool_runner: VoiceToolRunner
    decide: Callable[[str], Awaitable[str | None]]
    record_latency: Callable[[int], Awaitable[None]]


# The audio side of a call; the session only talks to this, never to a pipeline.
class VoiceMedia(Protocol):
    # Speaks a fixed phrase to the caller.
    async def say(self, text: str) -> None: ...

    # Runs the conversation until the caller hangs up and returns why it ended.
    async def converse(self, conversation: VoiceConversation) -> str: ...

    # Ends the audio and frees the connection (safe to call twice).
    async def close(self) -> None: ...


# --- SESSION ------------------------------------------------------------------


# One voice call from greeting to hang-up: linking check, conversation, time cap and cleanup.
class VoiceSession:
    # Everything is injected so the session never builds a service or touches Pipecat.
    def __init__(
        self,
        call: VoiceCall,
        *,
        credentials: Any,
        links: Any,
        sender: Any,
        metrics: Any,
        media: VoiceMedia,
        build_conversation: Callable[[VoiceCall], Awaitable[VoiceConversation]],
        max_call_seconds: float,
    ) -> None:
        self._call = call
        self._credentials = credentials
        self._links = links
        self._sender = sender
        self._metrics = metrics
        self._media = media
        self._build_conversation = build_conversation
        self._max_call_seconds = max_call_seconds
        self._stop_reason: str | None = None

    # Runs the whole call and returns why it ended; cleanup always runs and the cart is untouched.
    async def run(self) -> str:
        started_at = time.monotonic()
        reason = ERROR_REASON
        try:
            reason = await self._run_call()
        except Exception as error:
            logger.error("Voice call failed: call_id=%s error=%s", self._call.call_id,
                         type(error).__name__)
        reason = self._stop_reason or reason
        await self._finish(reason, time.monotonic() - started_at)
        return reason

    # Ends the call from outside (the user hung up, the app is shutting down) with that reason.
    async def stop(self, end_reason: str) -> None:
        self._stop_reason = self._stop_reason or end_reason
        await self._media.close()

    # Records the start for every call, then picks the unlinked or linked flow by credentials.
    async def _run_call(self) -> str:
        await self._safe_metric(
            self._metrics.record_call_started(user_id=self._call.user_id, source=self._call.source)
        )
        if self._stop_reason:
            return self._stop_reason
        token = await self._credentials.get_access_token(self._call.user_id)
        if token is None:
            return await self._handle_unlinked()
        return await self._handle_linked()

    # Tells the caller to look at the chat, sends the link there (never spoken) and ends the call.
    async def _handle_unlinked(self) -> str:
        await self._media.say(phrases.UNLINKED_PHRASE)
        link = await self._links.create_link(self._call.user_id)
        message = OutboundMessage(parts=[Text(body=LINK_CHAT_TEXT.format(link=link))])
        await self._sender.send(self._call.chat_id, message, "")
        return UNLINKED_REASON

    # Greets, builds the conversation and runs it until hang-up or the time cap.
    async def _handle_linked(self) -> str:
        await self._media.say(phrases.GREETING_PHRASE)
        if self._stop_reason:
            return self._stop_reason
        conversation = await self._build_conversation(self._call)
        if self._stop_reason:
            return self._stop_reason
        try:
            return await asyncio.wait_for(
                self._media.converse(conversation), timeout=self._max_call_seconds
            )
        except TimeoutError:
            await self._media.say(phrases.GOODBYE_PHRASE)
            return MAX_DURATION_REASON

    # Closes the media, hangs up and records the end; each step is logged but never blocks the next.
    async def _finish(self, reason: str, duration_s: float) -> None:
        await self._safe_step("close media", self._media.close())
        await self._safe_step("end call", self._call.end(reason))
        await self._safe_metric(
            self._metrics.record_call_ended(
                user_id=self._call.user_id, duration_s=duration_s, end_reason=reason
            )
        )

    # Metrics must never break a call, so a failed write is logged and dropped.
    async def _safe_metric(self, write: Awaitable[None]) -> None:
        await self._safe_step("record metric", write)

    # Awaits one cleanup step and logs (without personal data) when it fails.
    async def _safe_step(self, step: str, work: Awaitable[None]) -> None:
        try:
            await work
        except Exception as error:
            logger.warning("Voice call step failed: step=%s call_id=%s error=%s", step,
                           self._call.call_id, type(error).__name__)
