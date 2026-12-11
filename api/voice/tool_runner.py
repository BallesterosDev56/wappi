import logging
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from api.channels.whatsapp.option_cards import build_option_cards
from api.core.outbound_message import Link, OutboundMessage
from api.ordering.tools import LLM_TOOLS, CatalogRefs, InvalidRefError, ToolContext, ToolSpec
from api.voice import phrases

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

PROPOSAL_PENDING = "PENDING"
LINK_LABEL = "Abrir enlace"
URL_PATTERN = re.compile(r"https?://\S+")
DEFAULT_ADDRESS_LABEL = "tu dirección"
PAYMENT_NOTES = {
    "dry_run": "Pedido de prueba: no se cobra.",
    "handoff": "Pagas en el enlace de Rappi.",
    "live": "Se cobra a tu método de pago guardado.",
}
DEFAULT_ORDER_MODE = "dry_run"
UNKNOWN_TOOL_TEXT = "Esa herramienta no existe. Usa solo las herramientas disponibles."
TOO_MANY_CALLS_TEXT = "Ya usaste todas las herramientas de este turno. Responde con lo que tienes."
NO_ADDRESS_TEXT = "No hay una dirección activa. Pídele al usuario que elija una dirección en Rappi."
INVALID_ARGUMENTS_TEXT = "Los argumentos no son válidos. Revisa los campos e intenta de nuevo."
INVALID_REF_TEXT = "Esa referencia no existe. Usa solo las referencias que te di."
TOOL_FAILED_TEXT = "La herramienta falló. Díselo al usuario con tus palabras o intenta otra cosa."


# --- MODELS -------------------------------------------------------------------


# What one tool call gives back: text for the LLM and, optionally, a sentence to say out loud.
@dataclass(frozen=True)
class VoiceToolOutcome:
    summary: str
    spoken: str | None = None
    error: bool = False


# The address the call uses: Rappi's active address with its id, coordinates and label.
@dataclass(frozen=True)
class ActiveAddress:
    address_id: Any
    lat: Any
    lng: Any
    label: str


# Wraps the confirmation service so the Proposal of this call can be read after the tool runs.
class _RecordingConfirmation:
    # Keeps the real service and an empty slot for the last proposal.
    def __init__(self, confirmation: Any) -> None:
        self._confirmation = confirmation
        self.last_proposal: Any = None

    # Same call as the real service, but remembers what it answered.
    async def propose(self, **kwargs: Any) -> Any:
        self.last_proposal = await self._confirmation.propose(**kwargs)
        return self.last_proposal


# --- HELPERS ------------------------------------------------------------------


# Takes every URL out of a text, so nothing the LLM reads or the TTS says carries a link.
def _strip_urls(text: str) -> str:
    return URL_PATTERN.sub("", text).strip()


# Reads the active address out of a get_user_addresses answer, or None when there is none.
def _parse_active_address(answer: dict[str, Any]) -> ActiveAddress | None:
    payload = answer.get("data") if isinstance(answer.get("data"), dict) else answer
    active = payload.get("active_address")
    if not active or active.get("id") is None:
        return None
    label = active.get("tag") or active.get("address") or DEFAULT_ADDRESS_LABEL
    return ActiveAddress(active["id"], active.get("lat"), active.get("lng"), label)


# --- RUNNER -------------------------------------------------------------------


# Runs the 8 LLM tools for one voice call, with short refs kept between calls and a cap per turn.
class VoiceToolRunner:
    # Everything the tools need is injected, so the runner never builds a service itself.
    def __init__(
        self,
        *,
        gateway: Any,
        user_id: Any,
        chat_id: str,
        confirmation: Any,
        confirmation_voice: Any,
        sender: Any,
        align_picks: Any,
        map_mood: Any,
        max_calls_per_turn: int = 6,
        store_type: str = "restaurant",
    ) -> None:
        self._gateway = gateway
        self._user_id = user_id
        self._chat_id = chat_id
        self._confirmation = confirmation
        self._confirmation_voice = confirmation_voice
        self._sender = sender
        self._align_picks = align_picks
        self._map_mood = map_mood
        self._max_calls_per_turn = max_calls_per_turn
        self._store_type = store_type
        self._refs = CatalogRefs()
        self._address: ActiveAddress | None = None
        self._calls_this_turn = 0

    # The same specs the text agent gets, so the voice LLM sees exactly LLM_TOOLS.
    def tool_specs(self) -> list[ToolSpec]:
        return list(LLM_TOOLS.values())

    # Resets the per-turn call counter; the pipeline calls it when the user starts talking.
    def start_turn(self) -> None:
        self._calls_this_turn = 0

    # Runs one tool call and always answers with an outcome, never with an exception.
    async def run(self, name: str, arguments: dict[str, Any]) -> VoiceToolOutcome:
        # 1. Only LLM_TOOLS exist here, so place_order and anything made up never reach the MCP.
        spec = LLM_TOOLS.get(name)
        if spec is None:
            return VoiceToolOutcome(UNKNOWN_TOOL_TEXT, error=True)
        # 2. The cap counts every valid-name call, so a looping LLM cannot hammer the MCP.
        if self._calls_this_turn >= self._max_calls_per_turn:
            return VoiceToolOutcome(TOO_MANY_CALLS_TEXT, error=True)
        self._calls_this_turn += 1
        try:
            return await self._run_spec(spec, arguments)
        except ValidationError:
            return VoiceToolOutcome(INVALID_ARGUMENTS_TEXT, error=True)
        except InvalidRefError:
            return VoiceToolOutcome(INVALID_REF_TEXT, error=True)
        except Exception as error:  # noqa: BLE001 - any tool failure must reach the LLM as text
            logger.warning("Voice tool %s failed: %s", name, type(error).__name__)
            return VoiceToolOutcome(TOOL_FAILED_TEXT, error=True)

    # Validates, builds the context, runs the tool and delivers what it produced to the chat.
    async def _run_spec(self, spec: ToolSpec, arguments: dict[str, Any]) -> VoiceToolOutcome:
        # 1. Validate with the spec's own schema before touching the MCP.
        parsed = spec.args_schema(**arguments)
        # 2. No active address means no blind searches; the LLM asks the user to pick one.
        address = await self._active_address()
        if address is None:
            return VoiceToolOutcome(NO_ADDRESS_TEXT, error=True)
        recorder = _RecordingConfirmation(self._confirmation)
        context = self._build_context(address, recorder)
        result = await spec.run(context, parsed)
        # 3. Refs may have grown during the call, so keep them for the next one.
        self._refs = context.catalog_refs
        return await self._deliver(spec, result, recorder, address)

    # Reads the active address once per call and caches it, so coordinates cost one MCP read.
    async def _active_address(self) -> ActiveAddress | None:
        if self._address is None:
            answer = await self._gateway.call("get_user_addresses", {})
            self._address = _parse_active_address(answer)
        return self._address

    # Builds the ToolContext of one tool call from the cached address and the saved refs.
    def _build_context(
        self, address: ActiveAddress, recorder: _RecordingConfirmation
    ) -> ToolContext:
        return ToolContext(
            gateway=self._gateway,
            user_id=self._user_id,
            address_id=address.address_id,
            lat=address.lat,
            lng=address.lng,
            store_type=self._store_type,
            catalog_refs=self._refs,
            allergies=[],
            budget=None,
            confirmation=recorder,
            align_picks=self._align_picks,
            map_mood=self._map_mood,
        )

    # Sends cards, summary and links to the chat right away and builds the outcome for the LLM.
    async def _deliver(
        self, spec: ToolSpec, result: Any, recorder: _RecordingConfirmation, address: ActiveAddress
    ) -> VoiceToolOutcome:
        summary = _strip_urls(result.summary)
        cards = build_option_cards(spec.name, result.data)
        if cards:
            await self._send_to_chat(cards)
        proposal = recorder.last_proposal
        if proposal is None:
            return VoiceToolOutcome(summary)
        if getattr(proposal, "link", None) and proposal.outcome != PROPOSAL_PENDING:
            await self._send_to_chat([Link(label=LINK_LABEL, url=proposal.link)])
            return VoiceToolOutcome(summary, spoken=phrases.LINK_IN_CHAT_PHRASE)
        if proposal.outcome != PROPOSAL_PENDING:
            return VoiceToolOutcome(summary)
        spoken = await self._confirmation_voice.present_proposal(
            wa_id=self._chat_id,
            proposal=proposal,
            address_label=address.label,
            payment_note=self._payment_note(),
        )
        return VoiceToolOutcome(summary, spoken=_strip_urls(spoken))

    # Sends parts to the caller's chat; the trace id stays empty because the call has none here.
    async def _send_to_chat(self, parts: list[Any]) -> None:
        await self._sender.send(self._chat_id, OutboundMessage(parts=parts), "")

    # Payment line of the summary, depending on how orders are really placed.
    def _payment_note(self) -> str:
        mode = getattr(self._confirmation, "order_mode", DEFAULT_ORDER_MODE)
        return PAYMENT_NOTES.get(mode, PAYMENT_NOTES[DEFAULT_ORDER_MODE])
