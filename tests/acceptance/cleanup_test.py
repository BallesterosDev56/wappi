import uuid
from typing import Any

import httpx
import psycopg
import pytest

from tests.acceptance.builders import seed_inbound_message, seed_user

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

CHECKPOINT_IDLE_S = 86_400


# --- HELPERS ------------------------------------------------------------------


# Inserts an order intent with the given status and expiry offset in seconds.
def seed_intent(
    connection: psycopg.Connection, user_id: uuid.UUID, status: str, expires_in_s: int
) -> uuid.UUID:
    intent_id = uuid.uuid4()
    connection.execute(
        """
        INSERT INTO order_intents
            (id, user_id, channel, status, order_mode, cart_hash, store_id, store_type,
             total_minor, currency, address_id, expires_at)
        VALUES (%s, %s, 'whatsapp', %s, 'dry_run', 'h', 1, 'restaurant', 1, 'COP', 1,
                now() + make_interval(secs => %s))
        """,
        (intent_id, user_id, status, expires_in_s),
    )
    return intent_id


# Inserts an OAuth link request expiring after the given offset in seconds.
def seed_link(
    connection: psycopg.Connection, user_id: uuid.UUID, state: str, expires_in_s: int
) -> None:
    connection.execute(
        """
        INSERT INTO oauth_link_requests (user_id, token_hash, state, code_verifier_enc, expires_at)
        VALUES (%s, %s, %s, %s, now() + make_interval(secs => %s))
        """,
        (user_id, state.encode(), state, b"enc", expires_in_s),
    )


# --- FIXTURES -----------------------------------------------------------------


# Records checkpoint prune requests instead of touching LangGraph tables.
@pytest.fixture
def prune_calls() -> list[int]:
    return []


# The cleanup service over the test database.
@pytest.fixture
def cleanup(session_factory: Any, prune_calls: list[int]) -> Any:
    from api.db_services.auth_db_service import AuthDbService
    from api.db_services.inbound_message_db_service import InboundMessageDbService
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.turns.cleanup import CleanupService

    # Pretends one idle thread was pruned.
    async def prune_checkpoints(older_than_s: int) -> int:
        prune_calls.append(older_than_s)
        return 1

    return CleanupService(
        intents=OrderIntentDbService(session_factory),
        auth=AuthDbService(session_factory),
        inbound=InboundMessageDbService(session_factory),
        prune_checkpoints=prune_checkpoints,
    )


# --- TESTS --------------------------------------------------------------------


# Overdue PENDING intents expire; fresh ones and finished ones are untouched.
async def test_cleanup_expires_overdue_intents(
    cleanup: Any, db_connection: psycopg.Connection
) -> None:
    overdue = seed_intent(db_connection, seed_user(db_connection, "573000000001"), "PENDING", -5)
    fresh = seed_intent(db_connection, seed_user(db_connection, "573000000002"), "PENDING", 120)
    placed = seed_intent(db_connection, seed_user(db_connection, "573000000003"), "PLACED", -5)
    report = await cleanup.run_once()
    statuses = dict(db_connection.execute("SELECT id, status FROM order_intents").fetchall())
    assert statuses == {overdue: "EXPIRED", fresh: "PENDING", placed: "PLACED"}
    assert report.expired_intents == 1


# Expired link requests are deleted; live ones stay.
async def test_cleanup_deletes_expired_links(
    cleanup: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, "573000000004")
    seed_link(db_connection, user_id, "old-state", -5)
    seed_link(db_connection, user_id, "live-state", 300)
    report = await cleanup.run_once()
    states = [row[0] for row in db_connection.execute("SELECT state FROM oauth_link_requests")]
    assert states == ["live-state"]
    assert report.deleted_links == 1


# Processed messages lose their payload; queued and processing ones keep it.
async def test_cleanup_clears_processed_payloads(
    cleanup: Any, db_connection: psycopg.Connection
) -> None:
    user_id = seed_user(db_connection, "573000000005")
    done = seed_inbound_message(db_connection, user_id, "w.done", status="done")
    failed = seed_inbound_message(db_connection, user_id, "w.failed", status="failed")
    queued = seed_inbound_message(db_connection, user_id, "w.queued", status="queued")
    report = await cleanup.run_once()
    payloads = dict(db_connection.execute("SELECT id, payload FROM inbound_messages").fetchall())
    assert payloads[done] is None and payloads[failed] is None
    assert payloads[queued] is not None
    assert report.cleared_payloads == 2


# Checkpoints idle for 24 hours are pruned.
async def test_cleanup_prunes_idle_checkpoints(cleanup: Any, prune_calls: list[int]) -> None:
    report = await cleanup.run_once()
    assert prune_calls == [CHECKPOINT_IDLE_S]
    assert report.pruned_threads == 1


# The real application answers /health with 200.
async def test_health_returns_200(database_url: str) -> None:
    from api.core.settings import Settings
    from api.main import build_application

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL=database_url)
    app = build_application(settings, start_workers=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
