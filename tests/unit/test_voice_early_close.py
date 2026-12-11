import asyncio
from types import SimpleNamespace
from uuid import uuid4

from api.voice.media.pipecat_media import PipecatVoiceMedia
from api.voice.media.processors import TurnLatencyRecorder
from api.voice.session import VoiceSession


# Media whose close() is called before the session starts talking, like a very early hang-up.
class RecordingMedia:
    def __init__(self) -> None:
        self.said: list[str] = []
        self.conversed = False

    async def say(self, text: str) -> None:
        self.said.append(text)

    async def converse(self, conversation) -> str:
        self.conversed = True
        return "user_hangup"

    async def close(self) -> None:
        return None


class NullMetrics:
    async def record_call_started(self, **_kwargs) -> None:
        return None

    async def record_call_ended(self, **_kwargs) -> None:
        return None


# Builds a media object that never touches a real connection.
def _media() -> PipecatVoiceMedia:
    return PipecatVoiceMedia(
        SimpleNamespace(disconnect=_noop), deepgram_api_key="k", tts_provider="deepgram",
        tts_api_key="k", tts_voice="", openai_api_key="k", llm_model="m", system_prompt="p",
    )


async def _noop() -> None:
    return None


# After close(), say and converse must not start a pipeline and converse returns at once.
def test_closed_media_never_starts_pipeline() -> None:
    async def scenario() -> str:
        media = _media()
        await media.close()
        await media.say("hola")
        return await asyncio.wait_for(media.converse(None), timeout=1)

    assert asyncio.run(scenario()) == "user_hangup"


# A stop before the greeting stops the session from greeting or building the conversation.
def test_session_stopped_early_skips_greeting() -> None:
    async def scenario() -> tuple[str, RecordingMedia, list]:
        built: list = []

        async def token(_user_id) -> str:
            return "t"

        async def build(_call):
            built.append(1)

        async def end(_reason: str) -> None:
            return None

        media = RecordingMedia()
        call = SimpleNamespace(call_id="c", source="kapso", user_id=uuid4(), chat_id="1", end=end)
        session = VoiceSession(
            call, credentials=SimpleNamespace(get_access_token=token), links=None, sender=None,
            metrics=NullMetrics(), media=media, build_conversation=build, max_call_seconds=5,
        )
        await session.stop("user_hangup")
        return await session.run(), media, built

    reason, media, built = asyncio.run(scenario())
    assert reason == "user_hangup"
    assert media.said == [] and not media.conversed and built == []


# A failing latency sink is swallowed so the pipeline keeps running.
def test_latency_recorder_survives_failed_write() -> None:
    async def scenario() -> None:
        async def failing_record(_ms: int) -> None:
            raise RuntimeError("db down")

        recorder = TurnLatencyRecorder(record=failing_record)
        recorder._user_stopped_at = 1.0
        await recorder._close_measurement()

    asyncio.run(scenario())

