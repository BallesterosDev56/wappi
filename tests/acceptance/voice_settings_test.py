import pytest
from pydantic import SecretStr, ValidationError

# --- CONSTANTS ----------------------------------------------------------------

LOCAL_WA_ID = "573001234567"
OTHER_WA_ID = "573007654321"
DEFAULT_ICE = ["stun:stun.l.google.com:19302"]
VOICE_ENV_VARS = (
    "DEEPGRAM_API_KEY",
    "VOICE_TTS_PROVIDER",
    "VOICE_TTS_VOICE",
    "CARTESIA_API_KEY",
    "VOICE_MAX_CONCURRENT_CALLS",
    "VOICE_MAX_CALL_SECONDS",
    "VOICE_ICE_SERVERS",
    "VOICE_LOCAL_ENABLED",
    "VOICE_LOCAL_WA_ID",
)


# --- HELPERS ------------------------------------------------------------------


# Settings with no .env, so only what the test passes counts.
def build_settings(**values):
    from api.core.settings import Settings

    return Settings(_env_file=None, **values)


# --- FIXTURES -----------------------------------------------------------------


# Clears any voice variable the developer shell may export, so defaults are really defaults.
@pytest.fixture(autouse=True)
def clean_voice_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*VOICE_ENV_VARS, "APP_ENV", "ALLOWED_WA_IDS"):
        monkeypatch.delenv(name, raising=False)


# --- TESTS: DEFAULTS ----------------------------------------------------------


# Every §12 phase-2 variable exists with its safe default.
def test_voice_defaults_follow_section_12() -> None:
    settings = build_settings()
    assert settings.DEEPGRAM_API_KEY is None
    assert settings.CARTESIA_API_KEY is None
    assert settings.VOICE_TTS_PROVIDER == "deepgram"
    assert settings.VOICE_MAX_CONCURRENT_CALLS == 4
    assert settings.VOICE_MAX_CALL_SECONDS == 600
    assert settings.VOICE_ICE_SERVERS == DEFAULT_ICE
    assert settings.VOICE_LOCAL_ENABLED is False
    assert settings.VOICE_LOCAL_WA_ID is None


# Keys are secrets and blank values mean "unset", like the MVP keys.
def test_voice_keys_are_secret_and_blank_means_unset() -> None:
    settings = build_settings(DEEPGRAM_API_KEY="dg-secret", CARTESIA_API_KEY="   ")
    assert isinstance(settings.DEEPGRAM_API_KEY, SecretStr)
    assert settings.DEEPGRAM_API_KEY.get_secret_value() == "dg-secret"
    assert "dg-secret" not in repr(settings)
    assert settings.CARTESIA_API_KEY is None


# --- TESTS: ENV PARSING -------------------------------------------------------


# The env values parse: JSON ICE list, numbers, booleans and the TTS provider.
def test_voice_values_parse_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICE_ICE_SERVERS", '["turn:turn.example.com:3478", "stun:s.example"]')
    monkeypatch.setenv("VOICE_MAX_CONCURRENT_CALLS", "2")
    monkeypatch.setenv("VOICE_MAX_CALL_SECONDS", "120")
    monkeypatch.setenv("VOICE_TTS_PROVIDER", "cartesia")
    monkeypatch.setenv("VOICE_TTS_VOICE", "cartesia-voice-id")
    settings = build_settings()
    assert settings.VOICE_ICE_SERVERS == ["turn:turn.example.com:3478", "stun:s.example"]
    assert settings.VOICE_MAX_CONCURRENT_CALLS == 2
    assert settings.VOICE_MAX_CALL_SECONDS == 120
    assert settings.VOICE_TTS_PROVIDER == "cartesia"
    assert settings.VOICE_TTS_VOICE == "cartesia-voice-id"


# An empty ICE list is allowed (the local call uses host candidates only).
def test_empty_ice_list_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICE_ICE_SERVERS", "[]")
    assert build_settings().VOICE_ICE_SERVERS == []


# Unknown TTS providers and nonsense limits fail at startup.
@pytest.mark.parametrize(
    "values",
    [
        {"VOICE_TTS_PROVIDER": "elevenlabs"},
        {"VOICE_MAX_CONCURRENT_CALLS": 0},
        {"VOICE_MAX_CALL_SECONDS": 0},
    ],
)
def test_invalid_voice_values_fail(values: dict) -> None:
    with pytest.raises(ValidationError):
        build_settings(**values)


# Cartesia has no default voice in the SPEC, so choosing it without a voice fails.
def test_cartesia_requires_a_voice() -> None:
    with pytest.raises(ValidationError):
        build_settings(VOICE_TTS_PROVIDER="cartesia", VOICE_TTS_VOICE="")
    assert build_settings(VOICE_TTS_PROVIDER="cartesia", VOICE_TTS_VOICE="v-1").VOICE_TTS_VOICE


# --- TESTS: LOCAL CALL --------------------------------------------------------


# The local call needs VOICE_LOCAL_WA_ID inside ALLOWED_WA_IDS, or the config does not start.
@pytest.mark.parametrize(
    "values",
    [
        {"VOICE_LOCAL_WA_ID": LOCAL_WA_ID, "ALLOWED_WA_IDS": set()},
        {"VOICE_LOCAL_WA_ID": LOCAL_WA_ID, "ALLOWED_WA_IDS": {OTHER_WA_ID}},
        {"VOICE_LOCAL_WA_ID": None, "ALLOWED_WA_IDS": {LOCAL_WA_ID}},
        {"VOICE_LOCAL_WA_ID": "", "ALLOWED_WA_IDS": {LOCAL_WA_ID}},
    ],
)
def test_local_call_with_unlisted_id_fails(values: dict) -> None:
    with pytest.raises(ValidationError) as error:
        build_settings(APP_ENV="local", VOICE_LOCAL_ENABLED=True, **values)
    assert LOCAL_WA_ID not in str(error.value)
    assert OTHER_WA_ID not in str(error.value)


# Same rule when the values come from the environment (comma list for ALLOWED_WA_IDS).
def test_local_call_validation_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("VOICE_LOCAL_ENABLED", "true")
    monkeypatch.setenv("VOICE_LOCAL_WA_ID", LOCAL_WA_ID)
    monkeypatch.setenv("ALLOWED_WA_IDS", OTHER_WA_ID)
    with pytest.raises(ValidationError):
        build_settings()
    monkeypatch.setenv("ALLOWED_WA_IDS", f"{OTHER_WA_ID}, {LOCAL_WA_ID}")
    assert build_settings().VOICE_LOCAL_WA_ID == LOCAL_WA_ID


# A listed id starts fine; with the local call off, VOICE_LOCAL_WA_ID is not checked.
def test_local_call_with_listed_id_starts() -> None:
    enabled = build_settings(
        APP_ENV="local",
        VOICE_LOCAL_ENABLED=True,
        VOICE_LOCAL_WA_ID=LOCAL_WA_ID,
        ALLOWED_WA_IDS={LOCAL_WA_ID},
    )
    assert enabled.VOICE_LOCAL_ENABLED is True
    disabled = build_settings(VOICE_LOCAL_WA_ID=OTHER_WA_ID, ALLOWED_WA_IDS=set())
    assert disabled.VOICE_LOCAL_ENABLED is False


# APP_ENV=test with the flag on is a valid config: the routes simply do not exist (SC-15).
def test_local_flag_in_test_env_is_valid_config() -> None:
    settings = build_settings(
        APP_ENV="test",
        VOICE_LOCAL_ENABLED=True,
        VOICE_LOCAL_WA_ID=LOCAL_WA_ID,
        ALLOWED_WA_IDS={LOCAL_WA_ID},
    )
    assert settings.APP_ENV == "test"


# .env.example documents every phase-2 variable with no real value.
def test_env_example_lists_voice_variables() -> None:
    from pathlib import Path

    example = (Path(__file__).resolve().parents[2] / ".env.example").read_text()
    lines = {line.split("=", 1)[0].strip(): line for line in example.splitlines() if "=" in line}
    for name in VOICE_ENV_VARS:
        assert name in lines, name
    for name in ("DEEPGRAM_API_KEY", "CARTESIA_API_KEY"):
        assert lines[name].split("=", 1)[1].strip() == "", name
