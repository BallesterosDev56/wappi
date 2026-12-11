import ast
import asyncio
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.acceptance.voice_builders import (
    calls_webhook_body,
    connect_event,
    seed_call_session,
)
from tests.acceptance.voice_receiver_test import (  # noqa: F401
    FAKE_OFFER,
    FakeKapso,
    FakeLauncher,
    build_receiver,
    kapso,
    launcher,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
CALLER_SERVICE = REPO_ROOT / "api" / "db_services" / "caller_identity_db_service.py"
RACE_CALLERS = 5
RACE_BSUID = "CO.race-bsuid-0001"
RACE_WA_ID = "573009990001"
MAX_CALLS = 3


# --- HELPERS ------------------------------------------------------------------


# Every module the caller service imports, lazy imports included.
def caller_service_imports() -> set[str]:
    tree = ast.parse(CALLER_SERVICE.read_text(), filename=str(CALLER_SERVICE))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


# How many users and identities exist for one identity value.
def identity_counts(connection: psycopg.Connection, value: str) -> tuple[int, int]:
    row = connection.execute(
        "SELECT count(DISTINCT user_id), count(*) FROM user_identities WHERE value = %s", (value,)
    ).fetchone()
    return int(row[0]), int(row[1])


# Users that have no identity at all (left behind by a lost creation race).
def orphan_user_count(connection: psycopg.Connection) -> int:
    row = connection.execute(
        "SELECT count(*) FROM users u WHERE NOT EXISTS "
        "(SELECT 1 FROM user_identities i WHERE i.user_id = u.id)"
    ).fetchone()
    return int(row[0])


# --- TESTS: LAYERS ------------------------------------------------------------


# SQL lives in api/repositories: the caller service orchestrates and imports no sqlalchemy.
def test_caller_service_has_no_sql() -> None:
    modules = caller_service_imports()
    assert not any(module == "sqlalchemy" or module.startswith("sqlalchemy.") for module in modules)
    assert "api.repositories.user_repository" in modules
    assert "SELECT" not in CALLER_SERVICE.read_text().upper().replace("SELECTED", "")


# --- TESTS: CALLER IDENTITY ---------------------------------------------------


# Several first-time calls from the same caller at once end up as one user, with no orphans.
async def test_concurrent_new_caller_resolves_to_one_user(
    session_factory: Any, db_connection: psycopg.Connection
) -> None:
    from api.db_services.caller_identity_db_service import CallerIdentityDbService

    callers = CallerIdentityDbService(session_factory)
    resolved = await asyncio.gather(
        *(callers.resolve_caller(bsuid=RACE_BSUID, wa_id=RACE_WA_ID) for _ in range(RACE_CALLERS))
    )
    assert len(set(resolved)) == 1
    assert identity_counts(db_connection, RACE_BSUID) == (1, 1)
    assert identity_counts(db_connection, RACE_WA_ID) == (1, 1)
    assert orphan_user_count(db_connection) == 0


# A caller known only by wa_id who now also brings a BSUID keeps the same user.
async def test_known_wa_id_with_new_bsuid_keeps_user(
    session_factory: Any, db_connection: psycopg.Connection
) -> None:
    from api.db_services.caller_identity_db_service import CallerIdentityDbService

    callers = CallerIdentityDbService(session_factory)
    first = await callers.resolve_caller(bsuid=None, wa_id=RACE_WA_ID)
    again = await callers.resolve_caller(bsuid=RACE_BSUID, wa_id=RACE_WA_ID)
    assert again == first
    assert identity_counts(db_connection, RACE_WA_ID) == (1, 1)


# A bad call into the service still fails loudly instead of creating a user.
async def test_caller_without_identifiers_is_rejected(session_factory: Any) -> None:
    from api.db_services.caller_identity_db_service import CallerIdentityDbService

    with pytest.raises(ValueError):
        await CallerIdentityDbService(session_factory).resolve_caller(bsuid=None, wa_id=None)


# --- TESTS: CAPACITY BOUNDARY -------------------------------------------------


# With one slot left the call is answered: the new row counts itself, so max calls run at once.
async def test_last_free_slot_is_accepted(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,  # noqa: F811
    db_connection: psycopg.Connection,
) -> None:
    for index in range(MAX_CALLS - 1):
        seed_call_session(db_connection, f"busy.{index}", "active")
    receiver = build_receiver(session_factory, kapso, launcher, max_concurrent_calls=MAX_CALLS)
    await receiver.handle_webhook(calls_webhook_body([connect_event("wacid.last", FAKE_OFFER)]))
    assert kapso.actions() == ["pre_accept", "accept"]
    assert len(launcher.launched) == 1


# Two calls racing for the last slot never both get in.
async def test_racing_calls_never_exceed_capacity(
    session_factory: Any, kapso: FakeKapso, launcher: FakeLauncher,  # noqa: F811
    db_connection: psycopg.Connection,
) -> None:
    for index in range(MAX_CALLS - 1):
        seed_call_session(db_connection, f"busy.{index}", "active")
    receiver = build_receiver(session_factory, kapso, launcher, max_concurrent_calls=MAX_CALLS)
    await asyncio.gather(
        receiver.handle_webhook(calls_webhook_body([connect_event("wacid.a", FAKE_OFFER)])),
        receiver.handle_webhook(calls_webhook_body([connect_event("wacid.b", FAKE_OFFER)])),
    )
    assert len(launcher.launched) <= 1
    assert kapso.actions().count("accept") <= 1

