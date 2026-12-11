# ruff: noqa: E501
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI
from langfuse import Langfuse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from api.agent_graph import GraphDeps, build_agent_graph
from api.app_factory import create_app
from api.auth.credential_store import CredentialStore
from api.auth.link_service import LinkService, unlink_user
from api.auth.rappi_oauth_client import RappiOAuthClient
from api.auth.token_cipher import TokenCipher
from api.channels.whatsapp.kapso_client import KapsoClient
from api.channels.whatsapp.meta_client import MetaClient
from api.core.database import build_engine, build_session_factory
from api.core.observability import build_langfuse_callback_handler, build_langfuse_client
from api.core.settings import Settings
from api.db_services.auth_db_service import AuthDbService
from api.db_services.call_session_db_service import CallSessionDbService
from api.db_services.caller_identity_db_service import CallerIdentityDbService
from api.db_services.inbound_message_db_service import ClaimedMessage, InboundMessageDbService
from api.db_services.order_intent_db_service import OrderIntentDbService
from api.db_services.voice_event_db_service import VoiceEventDbService
from api.ordering.confirmation import OrderConfirmationService
from api.ordering.mcp_gateway.gateway import McpGateway
from api.ordering.mcp_gateway.streamable_http_transport import StreamableHttpTransport
from api.routers.health_router import health_router
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.routers.link_router import link_router
from api.routers.meta_webhook_router import meta_webhook_router
from api.routers.voice_local_router import voice_local_router
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService
from api.turns.cleanup import CleanupService
from api.turns.outbound_sender import OutboundSender
from api.turns.pre_gate import PreGate
from api.turns.turn_runner import TurnRunner
from api.turns.voice_transcriber import GroqWhisperTranscriber
from api.turns.worker_pool import WorkerPool
from api.voice.calls_providers import build_calls_binding, selected_calls_provider
from api.voice.confirmation import VoiceConfirmationHandler
from api.voice.launcher import InProcessVoiceSessionLauncher
from api.voice.local_call import LocalCallService
from api.voice.media.pipecat_media import PipecatVoiceMedia
from api.voice.media.webrtc_negotiator import SmallWebRTCNegotiator
from api.voice.metrics import VoiceMetricsService
from api.voice.prompts import VOICE_SYSTEM_PROMPT
from api.voice.receiver import VoiceCallReceiver
from api.voice.session import VoiceConversation, VoiceSession
from api.voice.session_contracts import UnavailableVoiceLauncher
from api.voice.tool_runner import VoiceToolRunner

logger = logging.getLogger(__name__)

# --- CONSTANTS ----------------------------------------------------------------

MCP_ENDPOINT = "https://mcp.rappi.com/mcp"
STORE_TYPE = "restaurant"
LOCAL_APP_ENV = "local"
META_PROVIDER = "meta"
MAX_TURN_ATTEMPTS = 3
STALE_CALL_MARGIN_S = 60
LINKED_OUTCOME = "LINKED"
ALIGN_PICKS_PROMPT = (
    "Eres el selector de recomendaciones de un asistente de comida en español.\n"
    "Lo que pide el usuario: {request}. Presupuesto: {budget}.\n"
    "Elige hasta 3 productos de la lista que sean de verdad lo que pide: el nombre o la "
    "descripción del producto deben corresponder al plato, producto o cocina buscados. Los "
    "gustos, la dieta y el número de personas solo sirven para ordenar entre esos productos.\n"
    "La lista trae también productos que no son lo pedido: no los elijas para completar. Si "
    "solo hay uno o dos que sirven, devuelve solo esos; si ninguno sirve, devuelve picks vacío.\n"
    "Ordena del más adecuado al menos adecuado y usa solo refs de la lista.\n"
    "reason: una frase corta en español, dirigida al usuario, que diga por qué le sirve; no "
    "repitas el nombre ni el precio del producto.\n"
    "Productos: {candidates}"
)
SAVE_RAPPI_USER_ID = text("UPDATE users SET rappi_user_id = :rappi_user_id WHERE id = :user_id")


# --- HELPERS ------------------------------------------------------------------


# Link service that, right after a successful link, asks whoami and stores users.rappi_user_id.
class WhoamiRecordingLinkService(LinkService):
    # Keeps what it needs to build the user's gateway and write the id.
    def __init__(self, *args, session_factory: async_sessionmaker, gateway_for, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._session_factory = session_factory
        self._gateway_for = gateway_for

    # Completes the link and, when it worked, saves the Rappi user id (a failure only gets logged).
    async def complete_from_pasted_url(self, user_id, pasted_text: str) -> str:
        outcome = await super().complete_from_pasted_url(user_id, pasted_text)
        if outcome != LINKED_OUTCOME:
            return outcome
        try:
            gateway = await self._gateway_for(user_id)
            whoami = await gateway.call("whoami", {})
            rappi_user_id = str((whoami.get("data") or {}).get("rappi_user_id") or "")
            async with self._session_factory() as session, session.begin():
                await session.execute(
                    SAVE_RAPPI_USER_ID, {"rappi_user_id": rappi_user_id, "user_id": user_id}
                )
        except Exception:
            logger.exception("Could not store the Rappi user id after linking")
        return outcome


# Builds the per-user gateway: the user's own token, and writes only when the flag allows it.
def build_gateway_factory(settings: Settings, credentials: CredentialStore):
    # Raises when the user has no valid token, which fails the turn instead of calling the MCP blind.
    async def gateway_for(user_id) -> McpGateway:
        token = await credentials.get_access_token(user_id)
        if token is None:
            raise PermissionError("user has no Rappi token")
        transport = StreamableHttpTransport(MCP_ENDPOINT, token)
        return McpGateway(transport=transport, writes_enabled=settings.MCP_WRITES_ENABLED)

    return gateway_for


# Builds the per-turn config the graph reads: thread, user, gateway and confirmation service.
def build_turn_config_factory(settings: Settings, gateway_for, intents: OrderIntentDbService):
    # Config for one claimed message; the thread id is the user id so history follows the user.
    async def turn_config(claimed: ClaimedMessage) -> dict:
        gateway = await gateway_for(claimed.user_id)
        confirmation = OrderConfirmationService(
            intents=intents,
            gateway=gateway,
            order_mode=settings.ORDER_MODE,
            max_total=settings.ORDER_MAX_TOTAL,
            max_per_day=settings.ORDER_MAX_PER_DAY,
        )
        return {
            "configurable": {
                "thread_id": str(claimed.user_id),
                "user_id": claimed.user_id,
                "gateway": gateway,
                "confirmation": confirmation,
            }
        }

    return turn_config


# Builds the graph's LLM-backed pieces from the configured models.
def build_graph_deps(settings: Settings, intents: OrderIntentDbService) -> GraphDeps:
    openai_key = settings.OPENAI_API_KEY.get_secret_value() if settings.OPENAI_API_KEY else None
    groq_key = settings.GROQ_API_KEY.get_secret_value() if settings.GROQ_API_KEY else None
    confirm_model = ChatGroq(model=settings.LLM_CONFIRM_MODEL, api_key=groq_key)
    mood_model = ChatGroq(model=settings.LLM_MOOD_MODEL, api_key=groq_key)
    align_model = ChatGroq(model=settings.LLM_ALIGN_MODEL, api_key=groq_key)

    class Pick(BaseModel):
        ref: str
        reason: str = ""

    class Picks(BaseModel):
        picks: list[Pick] = Field(default_factory=list)

    class Categories(BaseModel):
        categories: list[str] = Field(default_factory=list)

    align_structured = align_model.with_structured_output(Picks)
    mood_structured = mood_model.with_structured_output(Categories)

    # Asks the small model for one label; the code rules in classify_confirmation have the last word.
    async def label_confirmation(user_text: str) -> str:
        prompt = f"Reply with one word (CONFIRM, CHANGE, CANCEL or UNCLEAR) for this answer to an order summary: {user_text}"
        return str((await confirm_model.ainvoke(prompt)).content).strip().upper()

    # The alignment model keeps only candidates that really are what the user asked for, with a
    # short Spanish reason each; a model failure falls back to no picks so callers can handle it.
    async def align_picks(candidates: list, mood: str | None, budget: int | None) -> list:
        if not candidates:
            return []
        try:
            compact = [{"ref": c.ref, "name": c.name, "description": c.description,
                        "price": c.price, "rating": c.rating} for c in candidates]
            # 1. "mood" carries the search text first, so the model can tell real matches from filler.
            response = await align_structured.ainvoke(
                ALIGN_PICKS_PROMPT.format(
                    request=mood or "cualquier comida",
                    budget=budget or "sin límite",
                    candidates=compact,
                )
            )
            data = response.model_dump() if hasattr(response, "model_dump") else response
            return data.get("picks", []) if isinstance(data, dict) else []
        except Exception:
            logger.exception("Pick alignment failed; using deterministic fallback")
            return []

    # The mood model proposes categories, filters them to known names, and falls back to [].
    async def map_mood(mood: str, names: list[str]) -> list[str]:
        if not mood or not names:
            return []
        try:
            response = await mood_structured.ainvoke(
                f"Relaciona el ánimo '{mood}' con categorías existentes. Solo usa estas categorías: {names}"
            )
            data = response.model_dump() if hasattr(response, "model_dump") else response
            categories = data.get("categories", []) if isinstance(data, dict) else []
            return [str(category) for category in categories if str(category) in names]
        except Exception:
            logger.exception("Mood mapping failed; using original mood")
            return []

    return GraphDeps(
        chat_model=ChatOpenAI(model=settings.LLM_AGENT_MODEL, api_key=openai_key),
        intents=intents,
        label_confirmation=label_confirmation,
        align_picks=align_picks,
        map_mood=map_mood,
    )


# Builds the WhatsApp sender for the chosen provider, or None when its credentials are missing.
def build_sender(settings: Settings) -> OutboundSender | None:
    if settings.WHATSAPP_PROVIDER == META_PROVIDER:
        if settings.META_GRAPH_ACCESS_TOKEN is None:
            return None
        meta = MetaClient(
            settings.META_GRAPH_ACCESS_TOKEN.get_secret_value(),
            settings.META_PHONE_NUMBER_ID,
            settings.META_GRAPH_VERSION,
        )
        return OutboundSender(meta, settings.CARD_IMAGES_ENABLED)
    if settings.KAPSO_API_KEY is None:
        return None
    kapso = KapsoClient(settings.KAPSO_API_KEY.get_secret_value(), settings.KAPSO_PHONE_NUMBER_ID)
    return OutboundSender(kapso, settings.CARD_IMAGES_ENABLED)


def build_prune_checkpoints(checkpointer: AsyncPostgresSaver):
    """Build a serialized callback that removes checkpoint threads idle for 24 hours."""
    prune_lock = asyncio.Lock()

    async def prune_checkpoints(older_than_s: int) -> int:
        # Compare the newest checkpoint per thread by UUID6 timestamp; the cleanup caller
        # passes 24 hours, so only threads with no checkpoint in that window are deleted.
        from langgraph.checkpoint.base.id import UUID as CheckpointUUID
        from langgraph.checkpoint.base.id import uuid6

        cutoff = uuid6().time - older_than_s * 10_000_000
        async with prune_lock:
            async with checkpointer._cursor() as cursor:
                await cursor.execute(
                    "SELECT thread_id, max(checkpoint_id) AS checkpoint_id "
                    "FROM checkpoints GROUP BY thread_id"
                )
                rows = await cursor.fetchall()
            stale = []
            for row in rows:
                try:
                    if CheckpointUUID(row["checkpoint_id"]).time < cutoff:
                        stale.append(row["thread_id"])
                except (ValueError, AttributeError):
                    logger.warning("Skipping checkpoint with invalid UUID6: %s", row)
            if stale:
                await checkpointer.aprune(stale, strategy="delete")
            return len(stale)

    return prune_checkpoints


# Builds the call receiver for the selected WhatsApp provider, or None when it is not configured.
def build_voice_receiver(
    settings: Settings, session_factory, launcher, http_client: httpx.AsyncClient
) -> VoiceCallReceiver | None:
    # 1. The provider registry picks Kapso or Meta; no credentials means no way to answer calls.
    binding = build_calls_binding(settings, http_client)
    if binding is None:
        return None
    return VoiceCallReceiver(
        calls=binding.client,
        negotiator=SmallWebRTCNegotiator(settings.VOICE_ICE_SERVERS),
        call_sessions=CallSessionDbService(session_factory),
        callers=CallerIdentityDbService(session_factory),
        launcher=launcher,
        allowed_ids=settings.ALLOWED_WA_IDS,
        phone_number_id=binding.phone_number_id,
        max_concurrent_calls=settings.VOICE_MAX_CONCURRENT_CALLS,
    )


# Builds the real session launcher, or the unavailable one when a key the voice stack needs is missing.
def build_voice_launcher(settings: Settings, wiring: "TurnWiring", sender: OutboundSender | None):
    # 1. Collect every secret the call needs so a missing one is reported by name, never by value.
    secrets = {
        "TOKEN_ENCRYPTION_KEY": wiring.credentials,
        selected_calls_provider(settings).credential_name: sender,
        "DEEPGRAM_API_KEY": settings.DEEPGRAM_API_KEY,
        "OPENAI_API_KEY": settings.OPENAI_API_KEY,
        "LLM_AGENT_MODEL": settings.LLM_AGENT_MODEL,
        "GROQ_API_KEY": settings.GROQ_API_KEY,
        "LLM_CONFIRM_MODEL": settings.LLM_CONFIRM_MODEL,
    }
    if settings.VOICE_TTS_PROVIDER == "cartesia":
        secrets["CARTESIA_API_KEY"] = settings.CARTESIA_API_KEY
    missing = [name for name, value in secrets.items() if not value]
    if missing:
        logger.warning("Voice calls unavailable: set %s", ", ".join(missing))
        return UnavailableVoiceLauncher()
    # 2. Everything below is built once and shared by every call.
    metrics = VoiceMetricsService(VoiceEventDbService(wiring.session_factory))
    gateway_for = build_gateway_factory(settings, wiring.credentials)
    graph_deps = build_graph_deps(settings, wiring.intents)
    confirmation_voice = VoiceConfirmationHandler(
        intents=wiring.intents, sender=sender, label_confirmation=graph_deps.label_confirmation
    )

    # Builds the per-call conversation: the caller's own gateway, tools, confirmation gate and latency sink.
    async def build_conversation(call) -> VoiceConversation:
        gateway = await gateway_for(call.user_id)
        confirmation = OrderConfirmationService(
            intents=wiring.intents,
            gateway=gateway,
            order_mode=settings.ORDER_MODE,
            max_total=settings.ORDER_MAX_TOTAL,
            max_per_day=settings.ORDER_MAX_PER_DAY,
        )
        runner = VoiceToolRunner(
            gateway=gateway,
            user_id=call.user_id,
            chat_id=call.chat_id,
            confirmation=confirmation,
            confirmation_voice=confirmation_voice,
            sender=sender,
            align_picks=graph_deps.align_picks,
            map_mood=graph_deps.map_mood,
        )

        # Lets a PENDING intent be answered by code, so the transcript never reaches the LLM.
        async def decide(transcript: str) -> str | None:
            return await confirmation_voice.handle_transcript(
                user_id=call.user_id,
                wa_id=call.chat_id,
                transcript=transcript,
                confirmation=confirmation,
            )

        # Records how long the bot took to start answering, with no transcript or phone in it.
        async def record_latency(latency_ms: int) -> None:
            await metrics.record_turn(user_id=call.user_id, latency_ms=latency_ms)

        return VoiceConversation(tool_runner=runner, decide=decide, record_latency=record_latency)

    # Builds the session for one call over its WebRTC connection.
    def build_session(call) -> VoiceSession:
        media = PipecatVoiceMedia(
            call.connection,
            deepgram_api_key=settings.DEEPGRAM_API_KEY.get_secret_value(),
            tts_provider=settings.VOICE_TTS_PROVIDER,
            tts_api_key=_tts_api_key(settings),
            tts_voice=settings.VOICE_TTS_VOICE,
            openai_api_key=settings.OPENAI_API_KEY.get_secret_value(),
            llm_model=settings.LLM_AGENT_MODEL,
            system_prompt=VOICE_SYSTEM_PROMPT,
        )
        return VoiceSession(
            call,
            credentials=wiring.credentials,
            links=wiring.links,
            sender=sender,
            metrics=metrics,
            media=media,
            build_conversation=build_conversation,
            max_call_seconds=settings.VOICE_MAX_CALL_SECONDS,
        )

    return InProcessVoiceSessionLauncher(build_session)


# The TTS key for the configured provider; Deepgram reuses the STT key.
def _tts_api_key(settings: Settings) -> str:
    if settings.VOICE_TTS_PROVIDER == "cartesia":
        return settings.CARTESIA_API_KEY.get_secret_value()
    return settings.DEEPGRAM_API_KEY.get_secret_value()


def _build_optional_langfuse_client(settings: Settings) -> Langfuse | None:
    """Enable tracing only when the project has a complete Langfuse configuration."""
    if not settings.LANGFUSE_PUBLIC_KEY or not settings.LANGFUSE_SECRET_KEY:
        return None
    host = settings.LANGFUSE_HOST.strip()
    if not host:
        logger.warning("Langfuse tracing disabled: LANGFUSE_HOST is empty")
        return None
    return build_langfuse_client(
        public_key=settings.LANGFUSE_PUBLIC_KEY.get_secret_value(),
        secret_key=settings.LANGFUSE_SECRET_KEY.get_secret_value(),
        host=host,
    )


# --- APPLICATION --------------------------------------------------------------


# Builds the real app: engine, queue service, routers and (optionally) the worker pool lifespan.
def build_application(settings: Settings, *, start_workers: bool = True) -> FastAPI:
    # 1. Creating the engine opens no connection, so building the app never needs a database.
    engine = build_engine(settings.DATABASE_URL)
    session_factory = build_session_factory(engine)
    inbound_messages = InboundMessageDbService(session_factory)
    langfuse_client = _build_optional_langfuse_client(settings)
    wiring = TurnWiring(settings, session_factory, inbound_messages, langfuse_client)

    # 2. Auth first, because the voice launcher needs the credential store and the link service.
    cipher = TokenCipher(settings.TOKEN_ENCRYPTION_KEY.get_secret_value()) if settings.TOKEN_ENCRYPTION_KEY else None
    if cipher:
        wiring.enable_auth(cipher)
    launcher = build_voice_launcher(settings, wiring, build_sender(settings))
    voice_http_client = httpx.AsyncClient()
    voice_receiver = build_voice_receiver(settings, session_factory, launcher, voice_http_client)
    local_enabled = settings.APP_ENV == LOCAL_APP_ENV and settings.VOICE_LOCAL_ENABLED
    routers = [health_router, kapso_webhook_router, meta_webhook_router, link_router]
    if local_enabled:
        routers.append(voice_local_router)
    app = create_app(
        settings=settings,
        routers=routers,
        lifespan=build_lifespan(
            engine, wiring, start_workers, voice_receiver, voice_http_client, launcher,
            langfuse_client=langfuse_client,
        ),
    )
    app.state.voice_launcher = launcher
    app.state.voice_call_receiver = voice_receiver
    if local_enabled:
        app.state.local_call_service = LocalCallService(
            negotiator=SmallWebRTCNegotiator([]),
            call_sessions=CallSessionDbService(session_factory),
            callers=CallerIdentityDbService(session_factory),
            wa_id=settings.VOICE_LOCAL_WA_ID,
        )
    # 3. The router reads the service from app.state, so tests can replace it without patching.
    app.state.kapso_webhook_ingestion_service = KapsoWebhookIngestionService(inbound_messages)
    if cipher:
        app.state.link_service = wiring.links
    return app


# Everything the real turn needs; the graph part is built at startup because the checkpointer is async.
class TurnWiring:
    # Keeps the shared pieces; auth pieces appear once a token key is configured.
    def __init__(
        self, settings: Settings, session_factory, inbound_messages,
        langfuse_client: Langfuse | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.inbound_messages = inbound_messages
        self.langfuse_client = langfuse_client
        self.intents = OrderIntentDbService(session_factory)
        self.links = None
        self.credentials = None

    # Builds the OAuth, credential and link services that need the encryption key.
    def enable_auth(self, cipher: TokenCipher) -> None:
        auth_db = AuthDbService(self.session_factory)
        oauth = RappiOAuthClient(self.settings.RAPPI_CLIENT_ID, httpx.AsyncClient())
        self.credentials = CredentialStore(auth_db, cipher, oauth)
        self.links = WhoamiRecordingLinkService(
            auth_db, cipher, oauth, self.credentials, self.settings.PUBLIC_BASE_URL,
            session_factory=self.session_factory,
            gateway_for=build_gateway_factory(self.settings, self.credentials),
        )

    # Builds the worker pool around a graph that uses the given Postgres checkpointer.
    def build_pool(self, checkpointer: AsyncPostgresSaver) -> WorkerPool | None:
        sender = build_sender(self.settings)
        if self.links is None or sender is None:
            logger.warning("Workers not started: set TOKEN_ENCRYPTION_KEY and the WhatsApp provider credentials")
            return None
        missing = []
        for name in ("OPENAI_API_KEY", "GROQ_API_KEY"):
            value = getattr(self.settings, name, None)
            if value is None or not value.get_secret_value().strip():
                missing.append(name)
        for name in ("LLM_AGENT_MODEL", "LLM_MOOD_MODEL", "LLM_ALIGN_MODEL", "LLM_CONFIRM_MODEL"):
            if not str(getattr(self.settings, name, "")).strip():
                missing.append(name)
        if missing:
            logger.error("Workers not started: missing LLM configuration: %s", ", ".join(missing))
            return None
        settings = self.settings
        graph = build_agent_graph(build_graph_deps(settings, self.intents), checkpointer=checkpointer)
        gateway_for = build_gateway_factory(settings, self.credentials)

        # Deletes credentials, intent and conversation thread when the user asks to unlink.
        async def unlink(user_id) -> None:
            await unlink_user(
                user_id=user_id, credentials=self.credentials, intents=self.intents, checkpointer=checkpointer
            )

        pre_gate = PreGate(
            allowed_wa_ids=settings.ALLOWED_WA_IDS,
            inbound=self.inbound_messages,
            credentials=self.credentials,
            links=self.links,
            transcriber=GroqWhisperTranscriber(settings),
            unlink=unlink,
        )
        langfuse_callback_factory = None
        if self.langfuse_client is not None and settings.LANGFUSE_PUBLIC_KEY is not None:
            public_key = settings.LANGFUSE_PUBLIC_KEY.get_secret_value()

            def langfuse_callback_factory(trace_id: str):
                return build_langfuse_callback_handler(
                    public_key=public_key,
                    trace_id=trace_id,
                )
        runner = TurnRunner(
            inbound=self.inbound_messages,
            pre_gate=pre_gate,
            graph=graph,
            sender=sender,
            turn_config=build_turn_config_factory(settings, gateway_for, self.intents),
            langfuse_callback_factory=langfuse_callback_factory,
            max_attempts=MAX_TURN_ATTEMPTS,
        )
        return WorkerPool(self.inbound_messages, runner.run_once, settings.WORKER_COUNT)


# Makes the lifespan that runs the worker pool (if asked) and always releases the engine.
def build_lifespan(
    engine: AsyncEngine,
    wiring: TurnWiring,
    start_workers: bool,
    voice_receiver: VoiceCallReceiver | None = None,
    voice_http_client: httpx.AsyncClient | None = None,
    voice_launcher=None,
    langfuse_client: Langfuse | None = None,
):
    # Opens the checkpointer, starts the workers on boot, and stops everything on shutdown.
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            if not start_workers:
                yield
                return
            async with AsyncPostgresSaver.from_conn_string(wiring.settings.DATABASE_URL) as checkpointer:
                # 1. setup() creates the checkpoint tables on first boot and is a no-op afterwards.
                await checkpointer.setup()
                pool = wiring.build_pool(checkpointer)
                if pool:
                    pool.start()
                prune_checkpoints = build_prune_checkpoints(checkpointer)

                cleanup = CleanupService(
                    intents=wiring.intents,
                    auth=AuthDbService(wiring.session_factory),
                    inbound=wiring.inbound_messages,
                    prune_checkpoints=prune_checkpoints,
                    call_sessions=CallSessionDbService(wiring.session_factory),
                    stale_call_after_s=wiring.settings.VOICE_MAX_CALL_SECONDS + STALE_CALL_MARGIN_S,
                )

                async def cleanup_loop() -> None:
                    while True:
                        try:
                            await cleanup.run_once()
                        except Exception:
                            logger.exception("Periodic cleanup failed")
                        await asyncio.sleep(300)

                cleanup_task = asyncio.create_task(cleanup_loop())
                try:
                    yield
                finally:
                    cleanup_task.cancel()
                    await asyncio.gather(cleanup_task, return_exceptions=True)
                    if pool:
                        await pool.stop()
        finally:
            # Let in-flight call webhooks finish before the HTTP client and the engine go away.
            if voice_receiver is not None:
                await voice_receiver.drain()
            # Running calls finish and record their end before the engine goes away.
            drain_launcher = getattr(voice_launcher, "drain", None)
            if drain_launcher is not None:
                await drain_launcher()
            if voice_http_client is not None:
                await voice_http_client.aclose()
            if langfuse_client is not None:
                langfuse_client.shutdown()
            await engine.dispose()

    return lifespan


# Entry point for uvicorn ("uvicorn api.main:app"); a bad env var kills the process at import.
app = build_application(Settings())
