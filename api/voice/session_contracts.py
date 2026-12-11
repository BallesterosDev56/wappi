from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

# --- MODELS -------------------------------------------------------------------


# What the receiver hands to a session: who is calling, over which media, and how to end the call.
@dataclass(frozen=True)
class VoiceCall:
    call_id: str
    source: str
    user_id: UUID
    chat_id: str
    connection: Any
    end: Callable[[str], Awaitable[None]]


# The result of answering an SDP offer: our answer plus the live media connection behind it.
@dataclass(frozen=True)
class NegotiatedMedia:
    answer_sdp: str
    connection: Any


# Turns an SDP offer into an answer and a connection, and releases it later.
class MediaNegotiator(Protocol):
    # Builds the peer for this offer and returns the raw answer.
    async def negotiate(self, offer_sdp: str) -> NegotiatedMedia: ...

    # Frees the connection of a call that never started or already ended.
    async def close(self, media: NegotiatedMedia) -> None: ...


# Runs voice sessions; the receiver only talks to this, never to a pipeline.
class VoiceSessionLauncher(Protocol):
    # False when no session can run here (voice not configured), so calls get refused up front.
    def can_launch(self) -> bool: ...

    # Starts the session for an accepted call.
    async def launch(self, call: VoiceCall) -> None: ...

    # Stops the session of a call that ended from outside.
    async def stop(self, call_id: str, end_reason: str) -> None: ...


# --- LAUNCHERS ----------------------------------------------------------------


# Placeholder launcher used while voice is not configured: refuses every call.
class UnavailableVoiceLauncher:
    # Always False, so the receiver rejects before accepting.
    def can_launch(self) -> bool:
        return False

    # Never reached because can_launch is False; fails loudly if someone calls it anyway.
    async def launch(self, call: VoiceCall) -> None:
        raise RuntimeError("voice sessions are not available")

    # Nothing runs, so there is nothing to stop.
    async def stop(self, call_id: str, end_reason: str) -> None:
        return None
