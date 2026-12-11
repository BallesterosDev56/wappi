import pytest
from pydantic import ValidationError

from api.core.settings import Settings

INVALID_APP_ENV = "banana"


# A bad APP_ENV must fail, and the error names the variable but hides the value.
def test_invalid_app_env_fails_naming_the_variable_without_its_value(monkeypatch):
    monkeypatch.setenv("APP_ENV", INVALID_APP_ENV)

    with pytest.raises(ValidationError) as raised:
        Settings(_env_file=None)

    error_text = str(raised.value)
    assert "APP_ENV" in error_text
    assert INVALID_APP_ENV not in error_text


# An allowed APP_ENV value is read from the environment as is.
def test_valid_app_env_is_accepted(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")

    assert Settings(_env_file=None).APP_ENV == "test"


# Defaults are safe: no writes, simulated orders, nobody allowed, no .env needed.
def test_safe_defaults_without_env_file():
    settings = Settings(_env_file=None)

    assert settings.MCP_WRITES_ENABLED is False
    assert settings.ORDER_MODE == "dry_run"
    assert settings.ALLOWED_WA_IDS == set()
