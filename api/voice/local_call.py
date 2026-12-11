import logging
import uuid
from typing import Any

from api.voice.session_contracts import (
    MediaNegotiator,
    NegotiatedMedia,
    VoiceCall,
    VoiceSessionLauncher,
)

logger = logging.getLogger(__name__)

# --- CONSTANTS ----------------------------------------------------------------

LOCAL_SOURCE = "local"
LOCAL_CALL_PREFIX = "local-"
SETUP_FAILED_REASON = "setup_failed"
ERROR_REASON = "error"


# --- MODELS -------------------------------------------------------------------


# Raised when no voice session can run here, so the router answers 503.
class LocalCallUnavailableError(Exception):
    pass


# --- SERVICE ------------------------------------------------------------------


# Answers browser offers: opens a local row, negotiates media and starts the Kapso session.
class LocalCallService:
    # Gets every collaborator injected, like the Kapso receiver does.
    def __init__(
        self, *, negotiator: MediaNegotiator, call_sessions: Any, callers: Any, wa_id: str
    ) -> None:
        self._negotiator = negotiator
        self._call_sessions = call_sessions
        self._callers = callers
        self._wa_id = wa_id

    # Turns the browser's SDP offer into an answer and launches the session for VOICE_LOCAL_WA_ID.
    async def start(self, offer_sdp: str, launcher: VoiceSessionLauncher) -> str:
        # 1. Refuse before touching the database or the network when voice is not configured.
        if not launcher.can_launch():
            raise LocalCallUnavailableError("no disponible")
        call_id = f"{LOCAL_CALL_PREFIX}{uuid.uuid4()}"
        await self._call_sessions.create_if_new(call_id=call_id, source=LOCAL_SOURCE)
        media: NegotiatedMedia | None = None
        try:
            # 2. Negotiate, then mark active and launch; any failure below frees the media.
            user_id = await self._callers.resolve_caller(bsuid=None, wa_id=self._wa_id)
            media = await self._negotiator.negotiate(offer_sdp)
            await self._call_sessions.mark_active(call_id, user_id=user_id)
            await launcher.launch(self._build_call(call_id, user_id, media))
        except Exception as error:
            name = type(error).__name__
            logger.error("Local call setup failed: call_id=%s error=%s", call_id, name)
            await self._release(media)
            await self._call_sessions.mark_rejected(call_id, SETUP_FAILED_REASON)
            await self._call_sessions.mark_ended(call_id, ERROR_REASON)
            raise
        return media.answer_sdp

    # The VoiceCall the session receives; ending it just closes the row.
    def _build_call(self, call_id: str, user_id: Any, media: NegotiatedMedia) -> VoiceCall:
        return VoiceCall(
            call_id=call_id,
            source=LOCAL_SOURCE,
            user_id=user_id,
            chat_id=self._wa_id,
            connection=media.connection,
            end=lambda reason: self._end(call_id, reason),
        )

    # Closes the call row with the given reason.
    async def _end(self, call_id: str, end_reason: str) -> None:
        await self._call_sessions.mark_ended(call_id, end_reason)

    # Frees the negotiated media when the call will not use it.
    async def _release(self, media: NegotiatedMedia | None) -> None:
        if media is None:
            return
        try:
            await self._negotiator.close(media)
        except Exception as error:
            logger.warning("Media close failed: error=%s", type(error).__name__)
