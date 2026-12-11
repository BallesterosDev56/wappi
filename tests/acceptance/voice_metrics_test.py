import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from tests.acceptance.builders import seed_user
from tests.acceptance.voice_builders import (
    CALLER_BSUID,
    CALLER_WA_ID,
    call_session_row,
    seed_call_session,
    voice_event_rows,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

MAX_CALL_SECONDS = 600
STALE_AFTER_S = MAX_CALL_SECONDS + 60
CALL_CHANNEL = "whatsapp_call"
ALLOWED_COLUMNS = {
    "id",
    "call_id",
    "user_id",
    "source",
    "status",
    "end_reason",
    "started_at",
    "ended_at",
    "updated_at",
}
FORBIDDEN_COLUMN_HINTS = ("sdp", "phone", "wa_id", "bsuid", "audio", "transcript", "from")
LATENCIES_MS = (100, 200, 300, 400, 500, 600, 700, 800, 900, 1000)
EXPECTED_P50 = 550.0
EXPECTED_P95 = 955.0


# --- HELPERS ------------------------------------------------------------------


# Column names of call_sessions.
def call_session_columns(connection: psycopg.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'call_sessions'"
    ).fetchall()
    return {row[0] for row in rows}


# Inserts a voice event directly, at a chosen moment, to test the SQL aggregations.
def seed_voice_event(
    connection: psycopg.Connection,
    name: str,
    *,
    latency_ms: int | None = None,
    properties: dict[str, Any] | None = None,
    seconds_ago: int = 0,
) -> None:
    connection.execute(
        "INSERT INTO events (name, channel, properties, latency_ms, occurred_at) "
        "VALUES (%s, %s, %s, %s, now() - make_interval(secs => %s))",
        (name, CALL_CHANNEL, json.dumps(properties or {}), latency_ms, seconds_ago),
    )


# --- FIXTURES -----------------------------------------------------------------


# The call_sessions service on the test database.
@pytest.fixture
def call_sessions(session_factory: Any) -> Any:
    from api.db_services.call_session_db_service import CallSessionDbService

    return CallSessionDbService(session_factory)


# The voice metrics service over the events db service.
@pytest.fixture
def metrics(session_factory: Any) -> Any:
    from api.db_services.voice_event_db_service import VoiceEventDbService
    from api.voice.metrics import VoiceMetricsService

    return VoiceMetricsService(VoiceEventDbService(session_factory))


# --- TESTS: SCHEMA ------------------------------------------------------------


# Alembic 0002 creates call_sessions with the SPEC columns and nothing personal.
def test_call_sessions_table_has_spec_columns_only(db_connection: psycopg.Connection) -> None:
    columns = call_session_columns(db_connection)
    assert {"call_id", "user_id", "source", "status", "end_reason", "started_at", "ended_at"} <= (
        columns
    )
    assert columns <= ALLOWED_COLUMNS, columns - ALLOWED_COLUMNS
    for column in columns:
        assert not any(hint in column for hint in FORBIDDEN_COLUMN_HINTS), column


# The migration chain is 0001 -> 0002 and head is 0002.
def test_alembic_head_is_0002(db_connection: psycopg.Connection) -> None:
    version = db_connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert version.startswith("0002")


# call_id is unique; user_id is nullable and points at users.
def test_call_id_is_unique(db_connection: psycopg.Connection) -> None:
    seed_call_session(db_connection, "wacid.dup", "accepting")
    with pytest.raises(psycopg.errors.UniqueViolation):
        seed_call_session(db_connection, "wacid.dup", "accepting")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db_connection.execute(
            "INSERT INTO call_sessions (call_id, source, status, user_id) "
            "VALUES ('wacid.fk', 'kapso', 'active', %s)",
            (uuid.uuid4(),),
        )


# source and status only take the SPEC values.
@pytest.mark.parametrize(("source", "status"), [("meta", "active"), ("kapso", "ringing")])
def test_source_and_status_are_constrained(
    db_connection: psycopg.Connection, source: str, status: str
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        seed_call_session(db_connection, "wacid.bad", status, source=source)


# --- TESTS: CALL SESSIONS SERVICE ---------------------------------------------


# create_if_new dedupes by call_id and starts in "accepting".
async def test_create_if_new_dedupes(call_sessions: Any, db_connection: psycopg.Connection) -> None:
    assert await call_sessions.create_if_new(call_id="wacid.1", source="kapso") is True
    assert await call_sessions.create_if_new(call_id="wacid.1", source="kapso") is False
    row = call_session_row(db_connection, "wacid.1")
    assert row["status"] == "accepting" and row["user_id"] is None and row["started_at"]


# Transitions: active with user, ended with reason and ended_at, rejected; ending twice is a no-op.
async def test_status_transitions(call_sessions: Any, db_connection: psycopg.Connection) -> None:
    user_id = seed_user(db_connection, CALLER_WA_ID)
    await call_sessions.create_if_new(call_id="wacid.2", source="local")
    await call_sessions.mark_active("wacid.2", user_id=user_id)
    assert call_session_row(db_connection, "wacid.2")["status"] == "active"
    assert call_session_row(db_connection, "wacid.2")["user_id"] == user_id
    assert await call_sessions.mark_ended("wacid.2", "user_hangup") is True
    assert await call_sessions.mark_ended("wacid.2", "max_duration") is False
    row = call_session_row(db_connection, "wacid.2")
    assert (row["status"], row["end_reason"]) == ("ended", "user_hangup")
    assert row["ended_at"] is not None
    await call_sessions.create_if_new(call_id="wacid.3", source="kapso")
    await call_sessions.mark_rejected("wacid.3", "not_allowed")
    row = call_session_row(db_connection, "wacid.3")
    assert (row["status"], row["end_reason"]) == ("rejected", "not_allowed")


# count_open counts accepting and active sessions only.
async def test_count_open(call_sessions: Any, db_connection: psycopg.Connection) -> None:
    for call_id, status in [("a", "accepting"), ("b", "active"), ("c", "ended"), ("d", "rejected")]:
        seed_call_session(db_connection, call_id, status)
    assert await call_sessions.count_open() == 2


# --- TESTS: CLEANUP -----------------------------------------------------------


# The periodic cleanup closes hung sessions older than VOICE_MAX_CALL_SECONDS + 60 s.
async def test_cleanup_closes_stale_call_sessions(
    session_factory: Any, call_sessions: Any, db_connection: psycopg.Connection
) -> None:
    from api.db_services.auth_db_service import AuthDbService
    from api.db_services.inbound_message_db_service import InboundMessageDbService
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.turns.cleanup import CleanupService

    # Pretends nothing needed pruning.
    async def prune_checkpoints(older_than_s: int) -> int:
        return 0

    seed_call_session(db_connection, "stale.active", "active", started_seconds_ago=700)
    seed_call_session(db_connection, "stale.accepting", "accepting", started_seconds_ago=700)
    seed_call_session(db_connection, "fresh.active", "active", started_seconds_ago=100)
    seed_call_session(db_connection, "edge.active", "active", started_seconds_ago=640)
    seed_call_session(db_connection, "old.ended", "ended", started_seconds_ago=900)
    cleanup = CleanupService(
        intents=OrderIntentDbService(session_factory),
        auth=AuthDbService(session_factory),
        inbound=InboundMessageDbService(session_factory),
        prune_checkpoints=prune_checkpoints,
        call_sessions=call_sessions,
        stale_call_after_s=STALE_AFTER_S,
    )
    report = await cleanup.run_once()
    assert report.closed_call_sessions == 2
    for call_id in ("stale.active", "stale.accepting"):
        row = call_session_row(db_connection, call_id)
        assert (row["status"], row["end_reason"]) == ("ended", "stale")
        assert row["ended_at"] is not None
    assert call_session_row(db_connection, "fresh.active")["status"] == "active"
    assert call_session_row(db_connection, "edge.active")["status"] == "active"
    assert call_session_row(db_connection, "old.ended")["end_reason"] is None


# The MVP way of building CleanupService (no call_sessions) keeps working.
async def test_cleanup_without_call_sessions_still_works(session_factory: Any) -> None:
    from api.db_services.auth_db_service import AuthDbService
    from api.db_services.inbound_message_db_service import InboundMessageDbService
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.turns.cleanup import CleanupService

    # Pretends nothing needed pruning.
    async def prune_checkpoints(older_than_s: int) -> int:
        return 0

    report = await CleanupService(
        intents=OrderIntentDbService(session_factory),
        auth=AuthDbService(session_factory),
        inbound=InboundMessageDbService(session_factory),
        prune_checkpoints=prune_checkpoints,
    ).run_once()
    assert report.closed_call_sessions == 0


# --- TESTS: METRICS -----------------------------------------------------------


# The three voice events land in events with only the allowed fields.
async def test_voice_events_have_only_allowed_fields(
    metrics: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, CALLER_WA_ID)
    await metrics.record_call_started(user_id=user_id, source="local")
    await metrics.record_turn(user_id=user_id, latency_ms=830)
    await metrics.record_call_ended(user_id=user_id, duration_s=93.5, end_reason="user_hangup")
    rows = voice_event_rows(db_connection)
    assert [row["name"] for row in rows] == ["voice_call_started", "voice_turn", "voice_call_ended"]
    assert all(row["channel"] == CALL_CHANNEL and row["user_id"] == user_id for row in rows)
    started, turn, ended = rows
    assert started["properties"] == {"source": "local"}
    assert turn["latency_ms"] == 830 and (turn["properties"] or {}) == {}
    assert ended["properties"] == {"duration_s": 93.5, "end_reason": "user_hangup"}
    dumped = json.dumps([row["properties"] for row in rows])
    assert CALLER_WA_ID not in dumped and CALLER_BSUID not in dumped


# Unknown sources are refused instead of being written.
async def test_unknown_source_is_rejected(metrics: Any) -> None:
    with pytest.raises(ValueError):
        await metrics.record_call_started(user_id=None, source="meta")


# p50 and p95 of voice_turn come from percentile_cont, ignoring old rows and other events.
async def test_voice_latency_percentiles(metrics: Any, db_connection: psycopg.Connection) -> None:
    for latency in LATENCIES_MS:
        seed_voice_event(db_connection, "voice_turn", latency_ms=latency, seconds_ago=60)
    seed_voice_event(db_connection, "voice_turn", latency_ms=99_999, seconds_ago=7200)
    seed_voice_event(db_connection, "turn_latency", latency_ms=99_999, seconds_ago=60)
    since = datetime.now(UTC) - timedelta(hours=1)
    result = await metrics.voice_latency_percentiles(since)
    assert result.p50 == pytest.approx(EXPECTED_P50)
    assert result.p95 == pytest.approx(EXPECTED_P95)


# With no voice turns the percentiles are None, not zero.
async def test_voice_latency_percentiles_empty(metrics: Any) -> None:
    result = await metrics.voice_latency_percentiles(datetime.now(UTC) - timedelta(hours=1))
    assert result.p50 is None and result.p95 is None


# voice_minutes returns minutes per ended session since the given time, oldest first.
async def test_voice_minutes(metrics: Any, db_connection: psycopg.Connection) -> None:
    ended = "voice_call_ended"
    seed_voice_event(db_connection, ended, properties={"duration_s": 90, "end_reason": "x"},
                     seconds_ago=300)
    seed_voice_event(db_connection, ended, properties={"duration_s": 30, "end_reason": "x"},
                     seconds_ago=120)
    seed_voice_event(db_connection, ended, properties={"duration_s": 600, "end_reason": "x"},
                     seconds_ago=7200)
    minutes = await metrics.voice_minutes(datetime.now(UTC) - timedelta(hours=1))
    assert minutes == [pytest.approx(1.5), pytest.approx(0.5)]
