from collections.abc import Callable
from typing import Any

from pipecat.pipeline.pipeline import Pipeline
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.deepgram.tts import DeepgramTTSService

# --- CONSTANTS ----------------------------------------------------------------

STT_MODEL = "nova-3"
VOICE_LANGUAGE = "es"
DEFAULT_DEEPGRAM_VOICE = "aura-2-celeste-es"
CARTESIA_MODEL = "sonic-3"


# --- HELPERS ------------------------------------------------------------------


# Deepgram Aura-2 in Spanish; an empty voice falls back to the default one.
def _build_deepgram_tts(api_key: str, voice: str) -> DeepgramTTSService:
    settings = DeepgramTTSService.Settings(voice=voice or DEFAULT_DEEPGRAM_VOICE)
    return DeepgramTTSService(api_key=api_key, settings=settings)


# Cartesia sonic-3 in Spanish with the voice the operator picked.
def _build_cartesia_tts(api_key: str, voice: str) -> CartesiaTTSService:
    settings = CartesiaTTSService.Settings(
        model=CARTESIA_MODEL, voice=voice, language=VOICE_LANGUAGE
    )
    return CartesiaTTSService(api_key=api_key, settings=settings)


# --- REGISTRY -----------------------------------------------------------------

TTS_PROVIDERS: dict[str, Callable[[str, str], Any]] = {
    "deepgram": _build_deepgram_tts,
    "cartesia": _build_cartesia_tts,
}


# --- BUILDERS -----------------------------------------------------------------


# Speech-to-text: Deepgram nova-3 in Spanish.
def build_stt(api_key: str) -> DeepgramSTTService:
    settings = DeepgramSTTService.Settings(model=STT_MODEL, language=VOICE_LANGUAGE)
    return DeepgramSTTService(api_key=api_key, settings=settings)


# Text-to-speech from the registry; an unknown provider raises KeyError.
def build_tts(provider: str, api_key: str, voice: str) -> Any:
    return TTS_PROVIDERS[provider](api_key, voice)


# Wires the voice pipeline; the gate sits before the LLM and the recorder sees the bot audio.
def build_voice_pipeline(
    *,
    transport: Any,
    stt: Any,
    gate: Any,
    context_aggregator: Any,
    llm: Any,
    tts: Any,
    latency_recorder: Any,
) -> Pipeline:
    return Pipeline(
        [
            transport.input(),
            stt,
            gate,
            context_aggregator.user(),
            llm,
            tts,
            latency_recorder,
            transport.output(),
            context_aggregator.assistant(),
        ]
    )
