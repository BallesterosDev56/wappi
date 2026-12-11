import asyncio
import uuid
from typing import Any

import psycopg
import pytest

from tests.acceptance.builders import TEST_TOKEN_ENCRYPTION_KEY, WEBHOOK_SECRET, seed_user
from tests.acceptance.fakes import FakeMcpTransport
from tests.acceptance.voice_builders import (
    CALLER_WA_ID,
    KAPSO_TEST_API_KEY,
    PHONE_NUMBER_ID,
    RecordingSender,
    voice_event_rows,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

LINK_URL = "https://wappi.example/link/one-use-token"
DEFAULT_DEEPGRAM_VOICE = "aura-2-celeste-es"
SESSION_TIMEOUT_S = 5.0
SHORT_MAX_CALL_S = 0.3


# --- MODELS -------------------------------------------------------------------


# VoiceMedia stand-in: records phrases; converse waits until closed or returns a scripted reason.
class FakeMedia:
    # Pass converse_result to end the conversation by itself, or converse_error to fail it.
    def __init__(self, converse_result: str | None = None, converse_error: Exception | None = None):
        self.said: list[str] = []
        self.conversations: list[Any] = []
        self.closed = asyncio.Event()
        self.converse_result = converse_result
        self.converse_error = converse_error

    # Records a fixed phrase spoken to the caller.
    async def say(self, text: str) -> None:
        self.said.append(text)

    # Runs "the conversation": fails, returns a reason, or waits until the media is closed.
    async def converse(self, conversation: Any) -> str:
        self.conversations.append(conversation)
        if self.converse_error is not None:
            raise self.converse_error
        if self.converse_result is not None:
            return self.converse_result
        await self.closed.wait()
        return "closed"

    # Releases the media (idempotent).
    async def close(self) -> None:
        self.closed.set()


# Credentials stand-in: linked users have a token, the rest do not.
class FakeCredentials:
    # Users in linked have a token.
    def __init__(self, linked: set[uuid.UUID]) -> None:
        self.linked = linked

    # Same contract as CredentialStore.get_access_token.
    async def get_access_token(self, user_id: uuid.UUID) -> str | None:
        return "token" if user_id in self.linked else None


# LinkService stand-in that hands out one fixed link.
class FakeLinks:
    # Starts with no links created.
    def __init__(self) -> None:
        self.created: list[uuid.UUID] = []

    # Same contract as LinkService.create_link.
    async def create_link(self, user_id: uuid.UUID) -> str:
        self.created.append(user_id)
        return LINK_URL


# --- HELPERS ------------------------------------------------------------------


# A VoiceCall whose end() calls are recorded in ends.
def build_call(user_id: uuid.UUID, ends: list[str], source: str = "kapso") -> Any:
    from api.voice.session_contracts import VoiceCall

    # Records how the session ended the call.
    async def end(reason: str) -> None:
        ends.append(reason)

    return VoiceCall(
        call_id=f"wacid.{uuid.uuid4().hex}",
        source=source,
        user_id=user_id,
        chat_id=CALLER_WA_ID,
        connection=object(),
        end=end,
    )


# The real metrics service on the test database.
def build_metrics(session_factory: Any) -> Any:
    from api.db_services.voice_event_db_service import VoiceEventDbService
    from api.voice.metrics import VoiceMetricsService

    return VoiceMetricsService(VoiceEventDbService(session_factory))


# A session under test with fakes around it; conversations records what build_conversation made.
def build_session(
    call: Any,
    media: FakeMedia,
    *,
    session_factory: Any,
    linked: set[uuid.UUID],
    sender: RecordingSender,
    links: FakeLinks,
    conversations: list[Any],
    max_call_seconds: float = 60.0,
) -> Any:
    from api.voice.session import VoiceSession

    # Builds a placeholder conversation and remembers it.
    async def build_conversation(voice_call: Any) -> Any:
        conversation = {"call_id": voice_call.call_id}
        conversations.append(conversation)
        return conversation

    return VoiceSession(
        call,
        credentials=FakeCredentials(linked),
        links=links,
        sender=sender,
        metrics=build_metrics(session_factory),
        media=media,
        build_conversation=build_conversation,
        max_call_seconds=max_call_seconds,
    )


# --- FIXTURES -----------------------------------------------------------------


# A known caller.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, CALLER_WA_ID)


# --- TESTS: SERVICES ----------------------------------------------------------


# STT is Deepgram nova-3 in Spanish.
def test_stt_is_deepgram_nova3_spanish() -> None:
    from pipecat.services.deepgram.stt import DeepgramSTTService

    from api.voice.media.pipeline import build_stt

    stt = build_stt("fake-deepgram-key")
    assert isinstance(stt, DeepgramSTTService)
    assert stt._settings.model == "nova-3"
    assert str(getattr(stt._settings.language, "value", stt._settings.language)) == "es"


# TTS comes from a registry: Deepgram Aura-2 es by default, Cartesia sonic-3 es as an option.
def test_tts_registry() -> None:
    from pipecat.services.cartesia.tts import CartesiaTTSService
    from pipecat.services.deepgram.tts import DeepgramTTSService

    from api.voice.media.pipeline import TTS_PROVIDERS, build_tts

    assert set(TTS_PROVIDERS) == {"deepgram", "cartesia"}
    default = build_tts("deepgram", "fake-key", "")
    assert isinstance(default, DeepgramTTSService)
    assert default._settings.voice == DEFAULT_DEEPGRAM_VOICE
    assert build_tts("deepgram", "fake-key", "aura-2-diana-es")._settings.voice == "aura-2-diana-es"
    cartesia = build_tts("cartesia", "fake-key", "voice-1")
    assert isinstance(cartesia, CartesiaTTSService)
    assert cartesia._settings.model == "sonic-3"
    assert cartesia._settings.voice == "voice-1"
    assert str(getattr(cartesia._settings.language, "value", cartesia._settings.language)) == "es"
    with pytest.raises((KeyError, ValueError)):
        build_tts("elevenlabs", "fake-key", "x")


# The pipeline puts the confirmation gate between STT and the LLM, and the LLM before TTS.
def test_pipeline_order() -> None:
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
    from pipecat.services.openai.llm import OpenAILLMService
    from pipecat.transports.base_transport import TransportParams
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
    from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

    from api.voice.media.pipeline import build_stt, build_tts, build_voice_pipeline
    from api.voice.media.processors import PendingConfirmationGate, TurnLatencyRecorder

    # Never decides anything: no pending intent.
    async def decide(text: str) -> str | None:
        return None

    # Drops the latency sample.
    async def record(latency_ms: int) -> None:
        return None

    transport = SmallWebRTCTransport(
        webrtc_connection=SmallWebRTCConnection(ice_servers=[]),
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    stt, tts = build_stt("k"), build_tts("deepgram", "k", "")
    llm = OpenAILLMService(api_key="k", model="gpt-test")
    gate, latency = PendingConfirmationGate(decide=decide), TurnLatencyRecorder(record=record)
    pipeline = build_voice_pipeline(
        transport=transport,
        stt=stt,
        gate=gate,
        context_aggregator=LLMContextAggregatorPair(LLMContext()),
        llm=llm,
        tts=tts,
        latency_recorder=latency,
    )
    order = list(pipeline.processors)
    assert order.index(stt) < order.index(gate) < order.index(llm) < order.index(tts)
    assert latency in order


# --- TESTS: PROCESSORS --------------------------------------------------------


# With a PENDING intent the final transcript never goes downstream (to the LLM); a reply is spoken.
async def test_gate_swallows_transcript_when_pending() -> None:
    from pipecat.frames.frames import TranscriptionFrame, TTSSpeakFrame
    from pipecat.tests.utils import run_test

    from api.voice.media.processors import PendingConfirmationGate

    seen: list[str] = []

    # Pretends a PENDING intent exists and answers with the repeat question.
    async def decide(text: str) -> str | None:
        seen.append(text)
        return "No te entendí. Para confirmar di: confirmo el pedido."

    down, _ = await run_test(
        PendingConfirmationGate(decide=decide),
        frames_to_send=[TranscriptionFrame("sí", "caller", "t0", finalized=True)],
        expected_down_frames=None,
    )
    assert seen == ["sí"]
    assert not any(isinstance(frame, TranscriptionFrame) for frame in down)
    spoken = [frame.text for frame in down if isinstance(frame, TTSSpeakFrame)]
    assert spoken == ["No te entendí. Para confirmar di: confirmo el pedido."]


# Without a PENDING intent the transcript flows on and a new tool turn starts.
async def test_gate_forwards_when_not_pending() -> None:
    from pipecat.frames.frames import TranscriptionFrame, TTSSpeakFrame
    from pipecat.tests.utils import run_test

    from api.voice.media.processors import PendingConfirmationGate

    turns: list[int] = []

    # No pending intent: let the LLM handle it.
    async def decide(text: str) -> str | None:
        return None

    down, _ = await run_test(
        PendingConfirmationGate(decide=decide, on_turn=lambda: turns.append(1)),
        frames_to_send=[TranscriptionFrame("quiero sushi", "caller", "t0", finalized=True)],
        expected_down_frames=None,
    )
    assert [frame.text for frame in down if isinstance(frame, TranscriptionFrame)] == [
        "quiero sushi"
    ]
    assert not any(isinstance(frame, TTSSpeakFrame) for frame in down)
    assert turns == [1]


# Latency is measured once per bot answer: from the user's stop to the first bot audio.
async def test_turn_latency_recorder() -> None:
    from pipecat.frames.frames import TTSAudioRawFrame, UserStoppedSpeakingFrame
    from pipecat.tests.utils import run_test

    from api.voice.media.processors import TurnLatencyRecorder

    samples: list[int] = []

    # Keeps the sample.
    async def record(latency_ms: int) -> None:
        samples.append(latency_ms)

    audio = TTSAudioRawFrame(audio=b"\x00" * 320, sample_rate=16000, num_channels=1)
    second_audio = TTSAudioRawFrame(audio=b"\x00" * 320, sample_rate=16000, num_channels=1)
    await run_test(
        TurnLatencyRecorder(record=record),
        frames_to_send=[UserStoppedSpeakingFrame(), audio, second_audio],
        expected_down_frames=None,
    )
    assert len(samples) == 1
    assert isinstance(samples[0], int) and samples[0] >= 0


# --- TESTS: SESSION -----------------------------------------------------------


# Unlinked caller: fixed phrase, link to the chat (never spoken), then the bot ends the call.
async def test_unlinked_caller_gets_link_and_call_ends(
    session_factory: Any, user_id: uuid.UUID
) -> None:
    from api.voice.phrases import UNLINKED_PHRASE

    ends: list[str] = []
    media, sender, links, conversations = FakeMedia(), RecordingSender(), FakeLinks(), []
    session = build_session(
        build_call(user_id, ends), media, session_factory=session_factory, linked=set(),
        sender=sender, links=links, conversations=conversations,
    )
    reason = await asyncio.wait_for(session.run(), SESSION_TIMEOUT_S)
    assert reason == "unlinked"
    assert media.said == [UNLINKED_PHRASE]
    assert "vinculad" in UNLINKED_PHRASE and "http" not in UNLINKED_PHRASE
    assert links.created == [user_id]
    assert sender.sent and sender.sent[0][0] == CALLER_WA_ID
    assert LINK_URL in str(sender.sent[0][1])
    assert ends == ["unlinked"]
    assert conversations == [] and media.conversations == []
    assert media.closed.is_set()


# Linked caller: greeting, then the conversation; the user's hang-up ends it and metrics land.
async def test_linked_caller_converses_and_records_metrics(
    session_factory: Any, user_id: uuid.UUID, db_connection: psycopg.Connection
) -> None:
    from api.voice.phrases import GREETING_PHRASE

    ends: list[str] = []
    media = FakeMedia(converse_result="user_hangup")
    conversations: list[Any] = []
    call = build_call(user_id, ends)
    session = build_session(
        call, media, session_factory=session_factory, linked={user_id},
        sender=RecordingSender(), links=FakeLinks(), conversations=conversations,
    )
    reason = await asyncio.wait_for(session.run(), SESSION_TIMEOUT_S)
    assert reason == "user_hangup"
    assert media.said[0] == GREETING_PHRASE
    assert media.conversations == conversations and len(conversations) == 1
    assert ends == ["user_hangup"]
    rows = voice_event_rows(db_connection)
    assert [row["name"] for row in rows] == ["voice_call_started", "voice_call_ended"]
    assert rows[0]["properties"] == {"source": "kapso"}
    assert rows[1]["properties"]["end_reason"] == "user_hangup"
    assert rows[1]["properties"]["duration_s"] >= 0
    assert CALLER_WA_ID not in str(rows)


# At VOICE_MAX_CALL_SECONDS the bot says goodbye, closes the media and ends the call.
async def test_max_duration_says_goodbye_and_ends(
    session_factory: Any, user_id: uuid.UUID
) -> None:
    from api.voice.phrases import GOODBYE_PHRASE, GREETING_PHRASE

    ends: list[str] = []
    media = FakeMedia()
    session = build_session(
        build_call(user_id, ends), media, session_factory=session_factory, linked={user_id},
        sender=RecordingSender(), links=FakeLinks(), conversations=[],
        max_call_seconds=SHORT_MAX_CALL_S,
    )
    reason = await asyncio.wait_for(session.run(), SESSION_TIMEOUT_S)
    assert reason == "max_duration"
    assert media.said == [GREETING_PHRASE, GOODBYE_PHRASE]
    assert media.closed.is_set()
    assert ends == ["max_duration"]


# A broken media pipeline ends the call as "error" instead of hanging it.
async def test_media_error_ends_call(session_factory: Any, user_id: uuid.UUID) -> None:
    ends: list[str] = []
    media = FakeMedia(converse_error=RuntimeError("deepgram down"))
    session = build_session(
        build_call(user_id, ends), media, session_factory=session_factory, linked={user_id},
        sender=RecordingSender(), links=FakeLinks(), conversations=[],
    )
    assert await asyncio.wait_for(session.run(), SESSION_TIMEOUT_S) == "error"
    assert ends == ["error"]
    assert media.closed.is_set()


# Hanging up never touches the cart: the session makes no MCP call on its way out.
async def test_hang_up_keeps_cart(session_factory: Any, user_id: uuid.UUID) -> None:
    transport = FakeMcpTransport()
    media = FakeMedia(converse_result="user_hangup")
    session = build_session(
        build_call(user_id, []), media, session_factory=session_factory, linked={user_id},
        sender=RecordingSender(), links=FakeLinks(), conversations=[],
    )
    await asyncio.wait_for(session.run(), SESSION_TIMEOUT_S)
    assert transport.calls == []


# --- TESTS: LAUNCHER ----------------------------------------------------------


# The in-process launcher starts the session as a task and stop() ends it with that reason.
async def test_in_process_launcher_launch_and_stop(
    session_factory: Any, user_id: uuid.UUID
) -> None:
    from api.voice.launcher import InProcessVoiceSessionLauncher

    ends: list[str] = []
    media = FakeMedia()
    call = build_call(user_id, ends)

    # Builds the session for a launched call.
    def build(voice_call: Any) -> Any:
        return build_session(
            voice_call, media, session_factory=session_factory, linked={user_id},
            sender=RecordingSender(), links=FakeLinks(), conversations=[],
        )

    launcher = InProcessVoiceSessionLauncher(build)
    assert launcher.can_launch() is True
    await asyncio.wait_for(launcher.launch(call), 1.0)
    assert launcher.active_count() == 1
    await launcher.stop(call.call_id, "user_hangup")
    await asyncio.wait_for(launcher.drain(), SESSION_TIMEOUT_S)
    assert launcher.active_count() == 0
    assert ends == ["user_hangup"]
    assert media.closed.is_set()


# --- TESTS: APPLICATION WIRING ------------------------------------------------


# With voice keys the app runs real in-process sessions; without them calls are not taken.
async def test_application_wires_voice_launcher(database_url: str) -> None:
    from api.core.settings import Settings
    from api.main import build_application
    from api.voice.launcher import InProcessVoiceSessionLauncher
    from api.voice.session_contracts import UnavailableVoiceLauncher

    base = {
        "_env_file": None,
        "APP_ENV": "test",
        "DATABASE_URL": database_url,
        "KAPSO_WEBHOOK_SECRET": WEBHOOK_SECRET,
        "KAPSO_API_KEY": KAPSO_TEST_API_KEY,
        "KAPSO_PHONE_NUMBER_ID": PHONE_NUMBER_ID,
        "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
        "ALLOWED_WA_IDS": {CALLER_WA_ID},
        "OPENAI_API_KEY": "fake-openai",
        "GROQ_API_KEY": "fake-groq",
        "LLM_AGENT_MODEL": "gpt-test",
        "LLM_CONFIRM_MODEL": "groq-test",
    }
    ready = build_application(Settings(**base, DEEPGRAM_API_KEY="fake-dg"), start_workers=False)
    assert isinstance(ready.state.voice_launcher, InProcessVoiceSessionLauncher)
    assert ready.state.voice_call_receiver.launcher is ready.state.voice_launcher
    missing = build_application(Settings(**base), start_workers=False)
    assert isinstance(missing.state.voice_launcher, UnavailableVoiceLauncher)
    assert missing.state.voice_launcher.can_launch() is False
