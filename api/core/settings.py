from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

AppEnvironment = Literal["local", "test"]
OrderMode = Literal["dry_run", "handoff", "live"]
LIST_SEPARATOR = ","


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
        "GROQ_API_KEY",
        "TOKEN_ENCRYPTION_KEY",
        "OPENAI_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        mode="before",
    )
    @classmethod
    def blank_secrets_are_unset(cls, raw_value: object) -> object:
        if isinstance(raw_value, SecretStr):
            return None if not raw_value.get_secret_value().strip() else raw_value
        if isinstance(raw_value, str) and not raw_value.strip():
            return None
        return raw_value
