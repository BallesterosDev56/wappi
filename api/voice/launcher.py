import asyncio
import logging
from collections.abc import Callable

from api.voice.session import VoiceSession
from api.voice.session_contracts import VoiceCall

logger = logging.getLogger(__name__)


# Runs each voice session as an asyncio task inside this process, one task per call.
class InProcessVoiceSessionLauncher:
    # Takes the factory that builds the session of a call, so tests can hand in fakes.
    def __init__(self, build_session: Callable[[VoiceCall], VoiceSession]) -> None:
        self._build_session = build_session
        self._sessions: dict[str, VoiceSession] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    # Sessions run here whenever the launcher exists.
    def can_launch(self) -> bool:
        return True

    # Starts the session as a task and returns right away so the receiver is never blocked.
    async def launch(self, call: VoiceCall) -> None:
        session = self._build_session(call)
        self._sessions[call.call_id] = session
        task = asyncio.create_task(self._run(call.call_id, session))
        self._tasks[call.call_id] = task

    # Asks the session of that call to end with the given reason; unknown calls are ignored.
    async def stop(self, call_id: str, end_reason: str) -> None:
        session = self._sessions.get(call_id)
        if session is None:
            return
        await session.stop(end_reason)

    # How many sessions are still running.
    def active_count(self) -> int:
        return len(self._tasks)

    # Waits until every running session has finished (used on shutdown and in tests).
    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    # Runs one session and always forgets it afterwards, even when it blows up.
    async def _run(self, call_id: str, session: VoiceSession) -> None:
        try:
            await session.run()
        except Exception as error:
            error_name = type(error).__name__
            logger.error("Voice session crashed: call_id=%s error=%s", call_id, error_name)
        finally:
            self._sessions.pop(call_id, None)
            self._tasks.pop(call_id, None)
