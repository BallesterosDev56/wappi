import uuid
from pathlib import Path

import psycopg
import pytest
import yaml

from tests.acceptance.builders import seed_inbound_message, seed_user

# --- CONSTANTS ----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_COLUMNS = {
    "users": {"id", "rappi_user_id", "created_at", "last_seen_at"},
    "user_identities": {"user_id", "channel", "kind", "value"},
    "rappi_credentials": {
        "user_id",
        "access_token_enc",
        "refresh_token_enc",
        "expires_at",
        "key_version",
        "updated_at",
    },
    "oauth_link_requests": {
        "user_id",
        "token_hash",
        "state",
        "code_verifier_enc",
        "expires_at",
        "consumed_at",
    },
    "inbound_messages": {
        "id",
        "source",
        "channel",
        "external_id",
        "user_id",
        "kind",
        "payload",
        "status",
        "attempts",
        "available_at",
        "locked_at",
        "last_error",
        "trace_id",
        "received_at",
    },
    "order_intents": {
        "id",
        "user_id",
        "channel",
        "status",
        "order_mode",
        "cart_hash",
        "store_id",
        "store_type",
        "total_minor",
        "currency",
        "address_id",
        "unclear_count",
        "rappi_order_id",
        "error_code",
        "expires_at",
        "created_at",
        "decided_at",
    },
    "events": {
        "id",
        "trace_id",
        "user_id",
        "channel",
        "name",
        "properties",
        "latency_ms",
        "occurred_at",
    },
}

SPEC_ENV_VARS = (
    "DATABASE_URL",
    "PUBLIC_BASE_URL",
    "KAPSO_API_KEY",
    "KAPSO_PHONE_NUMBER_ID",
    "KAPSO_WEBHOOK_SECRET",
    "RAPPI_CLIENT_ID",
    "TOKEN_ENCRYPTION_KEY",
    "ALLOWED_WA_IDS",
    "MCP_WRITES_ENABLED",
    "ORDER_MODE",
    "ORDER_MAX_TOTAL",
    "ORDER_MAX_PER_DAY",
    "CARD_IMAGES_ENABLED",
    "OPENAI_API_KEY",
    "GROQ_API_KEY",
    "LLM_AGENT_MODEL",
    "LLM_MOOD_MODEL",
    "LLM_ALIGN_MODEL",
    "LLM_CONFIRM_MODEL",
    "STT_MODEL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
)


# --- HELPERS ------------------------------------------------------------------


# Column names of one public table, read from information_schema.
def column_names(connection: psycopg.Connection, table: str) -> set[str]:
    rows = connection.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    return {row[0] for row in rows}


# Every index definition on a table, lower-cased so assertions ignore SQL casing.
def index_definitions(connection: psycopg.Connection, table: str) -> list[str]:
    rows = connection.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = %s",
        (table,),
    ).fetchall()
    return [row[0].lower() for row in rows]


# Inserts a minimal order intent with the given status for a user.
def insert_order_intent(connection: psycopg.Connection, user_id: uuid.UUID, status: str) -> None:
    connection.execute(
        """
        INSERT INTO order_intents
            (id, user_id, channel, status, order_mode, cart_hash, store_id, store_type,
             total_minor, currency, address_id, expires_at)
        VALUES (%s, %s, 'whatsapp', %s, 'dry_run', 'hash', 1, 'restaurant',
                4590000, 'COP', 1, now() + interval '3 minutes')
        """,
        (uuid.uuid4(), user_id, status),
    )


# Text of a repo file, or an empty string when the file does not exist yet.
def repo_text(relative_path: str) -> str:
    path = REPO_ROOT / relative_path
    return path.read_text() if path.exists() else ""


# --- TESTS: SCHEMA ------------------------------------------------------------


# Alembic creates every table of SPEC section 4 with at least the listed columns.
@pytest.mark.parametrize("table", sorted(EXPECTED_COLUMNS))
def test_alembic_creates_every_spec_table(db_connection: psycopg.Connection, table: str) -> None:
    missing = EXPECTED_COLUMNS[table] - column_names(db_connection, table)
    assert not missing, f"{table} is missing columns {sorted(missing)}"


# One WhatsApp number maps to exactly one user.
def test_user_identity_is_unique_per_channel_kind_value(db_connection: psycopg.Connection) -> None:
    user_id = seed_user(db_connection, "573000000001")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db_connection.execute(
            "INSERT INTO user_identities (user_id, channel, kind, value) "
            "VALUES (%s, 'whatsapp', 'wa_id', '573000000001')",
            (user_id,),
        )


# The same wamid from the same source can only be stored once.
def test_inbound_message_is_unique_per_source_and_external_id(
    db_connection: psycopg.Connection,
) -> None:
    user_id = seed_user(db_connection, "573000000002")
    seed_inbound_message(db_connection, user_id, "wamid.dup")
    with pytest.raises(psycopg.errors.UniqueViolation):
        seed_inbound_message(db_connection, user_id, "wamid.dup")


# A user can never have two messages in processing at once.
def test_only_one_processing_message_per_user(db_connection: psycopg.Connection) -> None:
    user_id = seed_user(db_connection, "573000000003")
    seed_inbound_message(db_connection, user_id, "wamid.p1", status="processing")
    seed_inbound_message(db_connection, user_id, "wamid.q1", status="queued")
    seed_inbound_message(db_connection, user_id, "wamid.q2", status="queued")
    with pytest.raises(psycopg.errors.UniqueViolation):
        seed_inbound_message(db_connection, user_id, "wamid.p2", status="processing")


# Only one live (PENDING or PLACING) order intent per user, finished ones don't count.
def test_only_one_live_order_intent_per_user(db_connection: psycopg.Connection) -> None:
    user_id = seed_user(db_connection, "573000000004")
    insert_order_intent(db_connection, user_id, "CANCELLED")
    insert_order_intent(db_connection, user_id, "PLACED")
    insert_order_intent(db_connection, user_id, "PENDING")
    with pytest.raises(psycopg.errors.UniqueViolation):
        insert_order_intent(db_connection, user_id, "PLACING")


# Inbound messages must belong to an existing user.
def test_inbound_message_requires_existing_user(db_connection: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        seed_inbound_message(db_connection, uuid.uuid4(), "wamid.orphan")


# New inbound rows start queued, with zero attempts and timestamps filled in.
def test_inbound_message_defaults(db_connection: psycopg.Connection) -> None:
    user_id = seed_user(db_connection, "573000000005")
    row = db_connection.execute(
        """
        INSERT INTO inbound_messages
            (source, channel, external_id, user_id, kind, payload, trace_id)
        VALUES ('kapso', 'whatsapp_text', 'wamid.d', %s, 'text', '{}', 'abc')
        RETURNING status, attempts, available_at IS NOT NULL, received_at IS NOT NULL
        """,
        (user_id,),
    ).fetchone()
    assert row == ("queued", 0, True, True)


# Claiming needs a partial index on queued rows, and the funnel needs (name, occurred_at).
def test_queue_and_events_indexes_exist(db_connection: psycopg.Connection) -> None:
    inbound_indexes = index_definitions(db_connection, "inbound_messages")
    assert any("where" in d and "'queued'" in d for d in inbound_indexes)
    event_indexes = index_definitions(db_connection, "events")
    assert any("(name, occurred_at)" in d for d in event_indexes)


# --- TESTS: SETTINGS ----------------------------------------------------------


# Every SPEC section 12 variable exists, with safe defaults and no .env needed.
def test_settings_expose_every_spec_variable_with_safe_defaults() -> None:
    from api.core.settings import Settings

    settings = Settings(_env_file=None)
    for name in SPEC_ENV_VARS:
        assert name in Settings.model_fields, f"Settings lacks {name}"
    assert settings.MCP_WRITES_ENABLED is False
    assert settings.ORDER_MODE == "dry_run"
    assert settings.CARD_IMAGES_ENABLED is True


# ALLOWED_WA_IDS comes as a comma-separated env var and becomes a set.
def test_allowed_wa_ids_parse_from_comma_separated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.core.settings import Settings

    monkeypatch.setenv("ALLOWED_WA_IDS", "573001112233, 573004445566")
    assert Settings(_env_file=None).ALLOWED_WA_IDS == {"573001112233", "573004445566"}


# ORDER_MODE only takes the three modes of SPEC section 6.
def test_order_mode_rejects_unknown_values() -> None:
    from pydantic import ValidationError

    from api.core.settings import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None, ORDER_MODE="yolo")


# A plain postgresql:// URL becomes an async psycopg engine.
def test_build_engine_uses_psycopg_driver() -> None:
    from api.core.database import build_engine

    engine = build_engine("postgresql://u:p@localhost:5433/x")
    assert engine.url.drivername == "postgresql+psycopg"


# --- TESTS: OPERATION ---------------------------------------------------------


# docker compose brings up the app wired to a healthy Postgres and migrates on start.
def test_compose_runs_app_against_healthy_postgres_with_migrations() -> None:
    compose = yaml.safe_load(repo_text("docker-compose.yml"))
    api_service = compose["services"]["api"]
    assert api_service["depends_on"]["db"]["condition"] == "service_healthy"
    environment = api_service.get("environment", {})
    environment_text = str(environment)
    assert "DATABASE_URL" in environment_text and "@db:5432" in environment_text
    migration_text = repo_text("Dockerfile") + str(api_service.get("command", ""))
    assert "alembic upgrade head" in migration_text


# .env.example documents every SPEC section 12 variable, so a new dev knows what to set.
def test_env_example_lists_every_spec_variable() -> None:
    env_example = repo_text(".env.example")
    missing = [name for name in SPEC_ENV_VARS if f"{name}=" not in env_example]
    assert not missing, f".env.example lacks {missing}"
