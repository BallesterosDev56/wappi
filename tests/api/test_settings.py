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
