import asyncio
import logging
from typing import Any

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import TTSSpeakFrame
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

from api.voice.media.pipecat_tools import build_tools_schema, register_voice_tools
from api.voice.media.pipeline import build_stt, build_tts, build_voice_pipeline
from api.voice.media.processors import PendingConfirmationGate, TurnLatencyRecorder
from api.voice.session import VoiceConversation

logger = logging.getLogger(__name__)

# --- CONSTANTS ----------------------------------------------------------------

AUDIO_SAMPLE_RATE_HZ = 16000
AUDIO_CHANNELS = 1
USER_HANGUP = "user_hangup"
CLOSE_TIMEOUT_S = 10.0
CANCEL_TIMEOUT_S = 3.0
SYSTEM_ROLE = "system"


# --- MEDIA --------------------------------------------------------------------


# The call's audio on Pipecat: STT, gate, LLM with tools and TTS over the call's WebRTC connection.
class PipecatVoiceMedia:
    # Keys, models and the prompt are injected; nothing starts until the first say or converse.
    def __init__(
        self,
        connection: Any,
        *,
        deepgram_api_key: str,
        tts_provider: str,
        tts_api_key: str,
        tts_voice: str,
        openai_api_key: str,
        llm_model: str,
        system_prompt: str,
    ) -> None:
        self._connection = connection
        self._deepgram_api_key = deepgram_api_key
        self._tts_provider = tts_provider
        self._tts_api_key = tts_api_key
        self._tts_voice = tts_voice
        self._openai_api_key = openai_api_key
        self._llm_model = llm_model
        self._system_prompt = system_prompt
        self._conversation: VoiceConversation | None = None
        self._worker: PipelineWorker | None = None
        self._run_task: asyncio.Task | None = None
        self._context: LLMContext | None = None
        self._llm: OpenAILLMService | None = None
        self._closed = False
        self._close_lock = asyncio.Lock()

    # Speaks a fixed phrase; the first call also brings the pipeline up so the greeting is heard.
    async def say(self, text: str) -> None:
        if self._closed:
            return
        worker = self._ensure_running()
        await worker.queue_frame(TTSSpeakFrame(text))

    # Gives the pipeline its tools and gate, then waits until the caller disconnects.
    async def converse(self, conversation: VoiceConversation) -> str:
        if self._closed:
            return USER_HANGUP
        self._ensure_running()
        self._attach(conversation)
        # 1. Shield the wait so a time-cap cancel cannot kill the pipeline before the goodbye.
        await asyncio.shield(self._run_task)
        return USER_HANGUP

    # Ends the pipeline gracefully (pending speech plays), then drops the connection; safe twice.
    async def close(self) -> None:
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            await self._stop_pipeline()
            await self._disconnect()

    # Builds and starts the pipeline once; later calls reuse it.
    def _ensure_running(self) -> PipelineWorker:
        if self._worker is not None:
            return self._worker
        if self._closed:
            raise RuntimeError("media is closed")
        transport = self._build_transport()
        self._context = LLMContext(messages=[{"role": SYSTEM_ROLE, "content": self._system_prompt}])
        self._llm = OpenAILLMService(
            api_key=self._openai_api_key,
            settings=OpenAILLMService.Settings(model=self._llm_model),
        )
        pipeline = build_voice_pipeline(
            transport=transport,
            stt=build_stt(self._deepgram_api_key),
            gate=PendingConfirmationGate(decide=self._decide, on_turn=self._start_turn),
            context_aggregator=self._build_aggregators(self._context),
            llm=self._llm,
            tts=build_tts(self._tts_provider, self._tts_api_key, self._tts_voice),
            latency_recorder=TurnLatencyRecorder(record=self._record_latency),
        )
        self._worker = PipelineWorker(pipeline, params=PipelineParams(enable_metrics=True))
        self._register_disconnect(transport, self._worker)
        self._run_task = asyncio.create_task(self._run_worker(self._worker))
        return self._worker

    # The WebRTC transport over the call's connection, 16 kHz mono both ways.
    def _build_transport(self) -> SmallWebRTCTransport:
        params = TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=AUDIO_SAMPLE_RATE_HZ,
            audio_out_sample_rate=AUDIO_SAMPLE_RATE_HZ,
            audio_in_channels=AUDIO_CHANNELS,
            audio_out_channels=AUDIO_CHANNELS,
        )
        return SmallWebRTCTransport(webrtc_connection=self._connection, params=params)

    # Context aggregators with Silero VAD on the user side.
    def _build_aggregators(self, context: LLMContext) -> LLMContextAggregatorPair:
        user_params = LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer())
        return LLMContextAggregatorPair(context, user_params=user_params)

    # Cancels the pipeline when the caller leaves, so converse returns.
    def _register_disconnect(self, transport: SmallWebRTCTransport, worker: PipelineWorker) -> None:
        @transport.event_handler("on_client_disconnected")
        async def on_client_disconnected(_transport: Any, _client: Any) -> None:
            await worker.cancel()

    # Runs the worker with its own runner until the pipeline ends.
    async def _run_worker(self, worker: PipelineWorker) -> None:
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    # Hands the conversation's tools to the LLM and context; the gate reads the rest lazily.
    def _attach(self, conversation: VoiceConversation) -> None:
        self._conversation = conversation
        self._context.set_tools(build_tools_schema(conversation.tool_runner))
        register_voice_tools(self._llm, conversation.tool_runner)

    # Gate callback: no conversation yet (greeting) means nothing is pending.
    async def _decide(self, text: str) -> str | None:
        if self._conversation is None:
            return None
        return await self._conversation.decide(text)

    # Gate callback: restarts the per-turn tool-call cap.
    def _start_turn(self) -> None:
        if self._conversation is not None:
            self._conversation.tool_runner.start_turn()

    # Latency callback: samples taken before the conversation exists are dropped.
    async def _record_latency(self, latency_ms: int) -> None:
        if self._conversation is not None:
            await self._conversation.record_latency(latency_ms)

    # Lets queued speech finish, and cancels if the pipeline does not end in time.
    async def _stop_pipeline(self) -> None:
        if self._worker is None or self._run_task is None:
            return
        await self._worker.stop_when_done()
        done, _ = await asyncio.wait({self._run_task}, timeout=CLOSE_TIMEOUT_S)
        if done:
            return
        logger.warning("Voice pipeline did not end in time; cancelling it")
        await self._worker.cancel()
        await asyncio.wait({self._run_task}, timeout=CANCEL_TIMEOUT_S)

    # Drops the WebRTC peer; a failure here is only logged because the call is over anyway.
    async def _disconnect(self) -> None:
        try:
            await self._connection.disconnect()
        except Exception as error:
            logger.warning("Media disconnect failed: error=%s", type(error).__name__)
