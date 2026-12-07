from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnvironment = Literal["local", "test"]


# All the API config, read from env vars and checked once at startup so a typo crashes early.
class Settings(BaseSettings):
    # 1. Real env vars win; the .env file is only a local fallback.
    # 2. hide_input_in_errors keeps a bad value (maybe a secret) out of the startup error.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # 3. Literal means anything other than "local" or "test" is rejected right away.
    APP_ENV: AppEnvironment = "local"
