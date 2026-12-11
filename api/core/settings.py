from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from api.core.allowlist import allows_everyone, is_allowed

AppEnvironment = Literal["local", "test"]
OrderMode = Literal["dry_run", "handoff", "live"]
TtsProvider = Literal["deepgram", "cartesia"]
WhatsappProvider = Literal["kapso", "meta"]
LIVE_ORDER_MODE = "live"
LIST_SEPARATOR = ","
DEFAULT_ICE_SERVERS = ["stun:stun.l.google.com:19302"]


# All the API config, read from env vars and checked once at startup so a typo crashes early.
class Settings(BaseSettings):
    # 1. Real env vars win; the .env file is only a local fallback.
    # 2. hide_input_in_errors keeps a bad value (maybe a secret) out of the startup error.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # 3. Literal means anything other than "local" or "test" is rejected right away.
    APP_ENV: AppEnvironment = "local"

    # 4. Secret that Kapso signs webhooks with; unset means the webhook endpoint refuses traffic.
    KAPSO_WEBHOOK_SECRET: SecretStr | None = None

    # 7. Database; the default points at the compose Postgres exposed on the host.
    DATABASE_URL: str = "postgresql://wappi:wappi@localhost:5433/wappi"
    PUBLIC_BASE_URL: str = "http://localhost:8000"

    # 8. Kapso (WhatsApp) and Rappi OAuth settings; secrets stay None until configured.
    KAPSO_API_KEY: SecretStr | None = None
    KAPSO_PHONE_NUMBER_ID: str = ""
    # 8b. Which provider sends WhatsApp messages; "meta" talks to the Graph API directly.
    WHATSAPP_PROVIDER: WhatsappProvider = "kapso"
    META_GRAPH_ACCESS_TOKEN: SecretStr | None = None
    META_GRAPH_VERSION: str = "v25.0"
    META_PHONE_NUMBER_ID: str = ""
    META_APP_SECRET: SecretStr | None = None
    META_WEBHOOK_VERIFY_TOKEN: SecretStr | None = None
    RAPPI_CLIENT_ID: str = ""
    TOKEN_ENCRYPTION_KEY: SecretStr | None = None

    # 9. Empty allowlist means nobody is allowed; NoDecode lets the validator split the raw string.
    ALLOWED_WA_IDS: Annotated[set[str], NoDecode] = Field(default_factory=set)

    # 10. Safe by default: no MCP writes and orders are only simulated.
    MCP_WRITES_ENABLED: bool = False
    ORDER_MODE: OrderMode = "dry_run"
    ORDER_MAX_TOTAL: int = Field(default=0, ge=0)
    ORDER_MAX_PER_DAY: int = Field(default=0, ge=0)
    CARD_IMAGES_ENABLED: bool = True

    # 11. LLM, speech-to-text and observability.
    OPENAI_API_KEY: SecretStr | None = None
    GROQ_API_KEY: SecretStr | None = None
    LLM_AGENT_MODEL: str = ""
    LLM_MOOD_MODEL: str = ""
    LLM_ALIGN_MODEL: str = ""
    LLM_CONFIRM_MODEL: str = ""
    STT_MODEL: str = ""
    LANGFUSE_PUBLIC_KEY: SecretStr | None = None
    LANGFUSE_SECRET_KEY: SecretStr | None = None
    LANGFUSE_HOST: str = ""

    # 12. Parallel workers that drain inbound_messages.
    WORKER_COUNT: int = Field(default=4, ge=1, le=64)

    # 13. Phase 2 voice: speech providers, call limits, ICE servers and the local test call.
    # 14. VOICE_TTS_VOICE stays empty by default; the TTS factory picks the deepgram voice.
    DEEPGRAM_API_KEY: SecretStr | None = None
    CARTESIA_API_KEY: SecretStr | None = None
    VOICE_TTS_PROVIDER: TtsProvider = "deepgram"
    VOICE_TTS_VOICE: str = ""
    VOICE_MAX_CONCURRENT_CALLS: int = Field(default=4, ge=1)
    VOICE_MAX_CALL_SECONDS: int = Field(default=600, ge=1)
    VOICE_ICE_SERVERS: list[str] = Field(default_factory=lambda: list(DEFAULT_ICE_SERVERS))
    VOICE_LOCAL_ENABLED: bool = False
    VOICE_LOCAL_WA_ID: str | None = None

    # Turns "a, b" from the env into {"a", "b"}, dropping blanks; real sets pass through.
    @field_validator("ALLOWED_WA_IDS", mode="before")
    @classmethod
    def split_allowed_wa_ids(cls, raw_value: object) -> object:
        if not isinstance(raw_value, str):
            return raw_value
        parts = (part.strip() for part in raw_value.split(LIST_SEPARATOR))
        return {part for part in parts if part}

    @field_validator(
        "KAPSO_WEBHOOK_SECRET",
        "KAPSO_API_KEY",
        "META_GRAPH_ACCESS_TOKEN",
        "META_APP_SECRET",
        "META_WEBHOOK_VERIFY_TOKEN",
        "GROQ_API_KEY",
        "TOKEN_ENCRYPTION_KEY",
        "OPENAI_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "DEEPGRAM_API_KEY",
        "CARTESIA_API_KEY",
        mode="before",
    )
    @classmethod
    def blank_secrets_are_unset(cls, raw_value: object) -> object:
        if isinstance(raw_value, SecretStr):
            return None if not raw_value.get_secret_value().strip() else raw_value
        if isinstance(raw_value, str) and not raw_value.strip():
            return None
        return raw_value

    # Refuses to boot with the bot open to everybody while orders can charge real money.
    @model_validator(mode="after")
    def check_open_allowlist_is_not_live(self) -> "Settings":
        # 1. Only the "live" order mode spends real money, so only that combination is blocked.
        if allows_everyone(self.ALLOWED_WA_IDS) and self.ORDER_MODE == LIVE_ORDER_MODE:
            raise ValueError("ALLOWED_WA_IDS='*' is not allowed when ORDER_MODE is live")
        return self

    # Refuses to boot with a half-configured voice setup; messages never include the phone number.
    @model_validator(mode="after")
    def check_voice_configuration(self) -> "Settings":
        # 1. Cartesia has no default voice, so one must be named.
        if self.VOICE_TTS_PROVIDER == "cartesia" and not self.VOICE_TTS_VOICE.strip():
            raise ValueError("VOICE_TTS_VOICE is required when VOICE_TTS_PROVIDER is cartesia")
        if not self.VOICE_LOCAL_ENABLED:
            return self
        # 2. The local caller must be set and allowlisted.
        # 3. APP_ENV=test is fine here: those routes just are not mounted.
        local_wa_id = (self.VOICE_LOCAL_WA_ID or "").strip()
        if not local_wa_id:
            raise ValueError("VOICE_LOCAL_WA_ID is required when VOICE_LOCAL_ENABLED is true")
        if not is_allowed([local_wa_id], self.ALLOWED_WA_IDS):
            raise ValueError("VOICE_LOCAL_WA_ID must be listed in ALLOWED_WA_IDS")
        return self
