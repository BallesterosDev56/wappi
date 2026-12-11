import asyncio
import logging
from typing import Any

from api.core.allowlist import is_allowed
from api.voice.call_events import CallEvent, extract_call_events
from api.voice.calls_client import CallActionError, CallsClient, filter_answer_sdp
from api.voice.session_contracts import (
    MediaNegotiator,
    NegotiatedMedia,
    VoiceCall,
    VoiceSessionLauncher,
)

logger = logging.getLogger(__name__)

# --- CONSTANTS ----------------------------------------------------------------

CALL_SOURCE = "kapso"
USER_HANGUP = "user_hangup"
ERROR_REASON = "error"
NOT_ALLOWED_REASON = "not_allowed"
CAPACITY_REASON = "capacity"
UNAVAILABLE_REASON = "unavailable"
SETUP_FAILED_REASON = "setup_failed"
GONE_CODES = frozenset({"answered_elsewhere", "not_answerable"})


# --- RECEIVER -----------------------------------------------------------------


# Handles Kapso call webhooks: decides, negotiates media, answers the call and starts the session.
class VoiceCallReceiver:
    # Gets every collaborator injected; launcher stays public so the app can swap it in.
    def __init__(
        self,
        *,
        calls: CallsClient,
        negotiator: MediaNegotiator,
        call_sessions: Any,
        callers: Any,
        launcher: VoiceSessionLauncher,
        allowed_ids: set[str],
        phone_number_id: str,
        max_concurrent_calls: int,
    ) -> None:
        self.launcher = launcher
        self._calls = calls
        self._negotiator = negotiator
        self._call_sessions = call_sessions
        self._callers = callers
        self._allowed_ids = allowed_ids
        self._phone_number_id = phone_number_id
        self._max_concurrent_calls = max_concurrent_calls
        self._tasks: set[asyncio.Task] = set()

    # Processes one webhook body: terminates first, then connects (skipping already-ended ones).
    async def handle_webhook(self, raw_body: bytes) -> None:
        events = extract_call_events(raw_body, phone_number_id=self._phone_number_id)
        ended_in_batch = {e.call_id for e in events if e.event == "terminate"}
        for event in events:
            try:
                if event.event == "terminate":
                    await self._on_terminate(event)
                elif event.call_id not in ended_in_batch:
                    await self._on_connect(event)
            except Exception as error:
                name = type(error).__name__
                logger.error("Call event failed: call_id=%s error=%s", event.call_id, name)

    # Runs handle_webhook in the background so the webhook can answer 200 right away.
    def schedule(self, raw_body: bytes) -> None:
        task = asyncio.create_task(self.handle_webhook(raw_body))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # Waits for every scheduled webhook to finish (used on shutdown and in tests).
    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # Ends a call from our side: closes the row and hangs up on Kapso unless the user left.
    async def end_call(self, call_id: str, end_reason: str) -> None:
        transitioned = await self._call_sessions.mark_ended(call_id, end_reason)
        if not transitioned or end_reason == USER_HANGUP:
            return
        try:
            await self._calls.terminate(call_id)
        except Exception as error:
            logger.warning("Terminate failed: call_id=%s error=%s", call_id, type(error).__name__)

    # The user hung up (or Meta closed it): close the row and stop the session, no terminate.
    async def _on_terminate(self, event: CallEvent) -> None:
        await self._call_sessions.mark_ended(event.call_id, USER_HANGUP)
        await self.launcher.stop(event.call_id, USER_HANGUP)

    # A new call: dedupe, check the rules, then negotiate and answer.
    async def _on_connect(self, event: CallEvent) -> None:
        # 1. The unique call_id makes repeated or late connects harmless.
        if not await self._call_sessions.create_if_new(call_id=event.call_id, source=CALL_SOURCE):
            return
        refusal = await self._refusal_reason(event)
        if refusal is not None:
            logger.info("Call refused: call_id=%s reason=%s", event.call_id, refusal)
            await self._reject(event.call_id, refusal)
            return
        await self._answer(event)

    # Why this call must be refused, or None when it can go ahead.
    async def _refusal_reason(self, event: CallEvent) -> str | None:
        if not is_allowed([event.wa_id, event.bsuid], self._allowed_ids):
            return NOT_ALLOWED_REASON
        if await self._call_sessions.count_open() > self._max_concurrent_calls:
            return CAPACITY_REASON
        if not self.launcher.can_launch():
            return UNAVAILABLE_REASON
        return None

    # Negotiates, pre-accepts, accepts and launches; failures become reject or terminate.
    async def _answer(self, event: CallEvent) -> None:
        media: NegotiatedMedia | None = None
        accepted = False
        try:
            media = await self._negotiator.negotiate(event.sdp_offer)
            answer = filter_answer_sdp(media.answer_sdp)
            await self._calls.pre_accept(event.call_id, answer)
            await self._calls.accept(event.call_id, answer)
            accepted = True
            user_id = await self._callers.resolve_caller(bsuid=event.bsuid, wa_id=event.wa_id)
            await self._call_sessions.mark_active(event.call_id, user_id=user_id)
            await self.launcher.launch(self._build_call(event, user_id, media))
        except CallActionError as error:
            # 1. The error text only holds safe diagnostics (codes, trace ids), never secrets.
            logger.warning("Calls API refused: call_id=%s detail=%s", event.call_id, error)
            await self._release(media)
            if error.code in GONE_CODES:
                await self._call_sessions.mark_ended(event.call_id, error.code)
                return
            await self._fail(event.call_id, accepted)
        except Exception as error:
            name = type(error).__name__
            logger.error("Call setup failed: call_id=%s error=%s", event.call_id, name)
            await self._release(media)
            await self._fail(event.call_id, accepted)

    # The VoiceCall the session receives; chat_id falls back to the BSUID if the phone is hidden.
    def _build_call(self, event: CallEvent, user_id: Any, media: NegotiatedMedia) -> VoiceCall:
        call_id = event.call_id
        return VoiceCall(
            call_id=call_id,
            source=CALL_SOURCE,
            user_id=user_id,
            chat_id=event.wa_id or event.bsuid or "",
            connection=media.connection,
            end=lambda reason: self.end_call(call_id, reason),
        )

    # Frees the negotiated media when the call will not use it.
    async def _release(self, media: NegotiatedMedia | None) -> None:
        if media is None:
            return
        try:
            await self._negotiator.close(media)
        except Exception as error:
            logger.warning("Media close failed: error=%s", type(error).__name__)

    # Reject before accept, terminate after; both only best effort on the Kapso side.
    async def _fail(self, call_id: str, accepted: bool) -> None:
        if not accepted:
            await self._reject(call_id, SETUP_FAILED_REASON)
            return
        await self._call_sessions.mark_ended(call_id, ERROR_REASON)
        try:
            await self._calls.terminate(call_id)
        except Exception as error:
            logger.warning("Terminate failed: call_id=%s error=%s", call_id, type(error).__name__)

    # Sends reject and records the row as rejected.
    async def _reject(self, call_id: str, reason: str) -> None:
        await self._call_sessions.mark_rejected(call_id, reason)
        try:
            await self._calls.reject(call_id)
        except Exception as error:
            logger.warning("Reject failed: call_id=%s error=%s", call_id, type(error).__name__)
