import logging
import time
from collections.abc import Awaitable, Callable

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    Frame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

MS_PER_SECOND = 1000


# --- GATE ---------------------------------------------------------------------


# Decides user transcripts in code while an order is PENDING, so the LLM never sees them.
class PendingConfirmationGate(FrameProcessor):
    # decide returns the fixed reply to speak, or None to let the transcript go on to the LLM.
    def __init__(
        self,
        decide: Callable[[str], Awaitable[str | None]],
        on_turn: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._decide = decide
        self._on_turn = on_turn

    # Swallows decided transcripts (speaking the reply) and forwards everything else untouched.
    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return
        reply = await self._decide(frame.text)
        if reply is None:
            # 1. A normal turn: the tool-call counter restarts before the LLM sees the text.
            if self._on_turn is not None:
                self._on_turn()
            await self.push_frame(frame, direction)
            return
        # 2. Decided in code: the transcript stops here and only the fixed reply goes to the TTS.
        await self.push_frame(TTSSpeakFrame(reply))


# --- LATENCY ------------------------------------------------------------------


# Measures from the user's end of speech to the first bot audio, once per bot answer.
class TurnLatencyRecorder(FrameProcessor):
    # record receives the latency in whole milliseconds.
    def __init__(self, record: Callable[[int], Awaitable[None]]) -> None:
        super().__init__()
        self._record = record
        self._user_stopped_at: float | None = None

    # Starts the clock on the user's stop, closes it on the first bot audio, always forwards.
    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStoppedSpeakingFrame):
            self._user_stopped_at = time.monotonic()
        elif isinstance(frame, TTSAudioRawFrame | BotStartedSpeakingFrame):
            await self._close_measurement()
        await self.push_frame(frame, direction)

    # Records the elapsed time and clears the clock so the same answer is never counted twice.
    async def _close_measurement(self) -> None:
        started_at = self._user_stopped_at
        if started_at is None:
            return
        self._user_stopped_at = None
        latency_ms = int((time.monotonic() - started_at) * MS_PER_SECOND)
        try:
            await self._record(latency_ms)
        except Exception as error:
            # A failed metric write must never break the call, so only the error type is logged.
            logger.warning("Turn latency record failed: error=%s", type(error).__name__)
