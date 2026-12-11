from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnvironment = Literal["local", "test"]


# All the API config, read from env vars and checked once at startup so a typo crashes early.
class Settings(BaseSettings):
    # 1. Real env vars win; the .env file is only a local fallback.
    # 2. hide_input_in_errors keeps a bad value (maybe a secret) out of the startup error.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # 3. Literal means anything other than "local" or "test" is rejected right away.
    APP_ENV: AppEnvironment = "local"

    # 4. Secret that Kapso signs webhooks with; unset means the webhook endpoint refuses traffic.
    KAPSO_WEBHOOK_SECRET: SecretStr | None = None

    # 5. Workers = parallel lanes; events of the same sender always stay on one lane (ordering).
    WEBHOOK_WORKER_COUNT: int = Field(default=4, ge=1, le=64)
    WEBHOOK_QUEUE_MAX_SIZE_PER_WORKER: int = Field(default=500, ge=1)

    # 6. How long we remember a processed event; must outlive Kapso's retries (about 50 seconds).
    PROCESSED_EVENT_TTL_SECONDS: int = Field(default=86_400, ge=60)
