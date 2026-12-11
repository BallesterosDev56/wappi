import pytest
from pydantic import ValidationError

from api.core.settings import Settings

LOCAL_WA_ID = "573001234567"


def build_settings(allowed: set[str]) -> Settings:
    return Settings(
        _env_file=None,
        VOICE_LOCAL_ENABLED=True,
        VOICE_LOCAL_WA_ID=LOCAL_WA_ID,
        ALLOWED_WA_IDS=allowed,
    )


# The wildcard allowlist accepts any local caller.
def test_wildcard_allows_local_caller() -> None:
    assert build_settings({"*"}).VOICE_LOCAL_WA_ID == LOCAL_WA_ID


# An allowlist without the local caller still refuses to start.
def test_unlisted_local_caller_is_refused() -> None:
    with pytest.raises(ValidationError):
        build_settings({"573007654321"})
