import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

# --- CONSTANTS ----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"
DEFAULT_ADMIN_DATABASE_URL = "postgresql://wappi:wappi@localhost:5433/postgres"
TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
TEST_DATABASE_PREFIX = "wappi_test_"
PLAIN_SCHEME = "postgresql://"
PSYCOPG_SCHEME = "postgresql+psycopg://"
KEPT_TABLES = ("alembic_version",)


# --- HELPERS ------------------------------------------------------------------


# The server URL tests connect to; TEST_DATABASE_URL wins so CI or worktrees can point elsewhere.
def admin_database_url() -> str:
    return os.environ.get(TEST_DATABASE_URL_ENV, DEFAULT_ADMIN_DATABASE_URL)


# Same server, different database name, keeping user, password, host and port.
def database_url_for(admin_url: str, database_name: str) -> str:
    server_part, _, _ = admin_url.rpartition("/")
    return f"{server_part}/{database_name}"


# SQLAlchemy needs the psycopg driver spelled out in the URL.
def to_psycopg_url(plain_url: str) -> str:
    return plain_url.replace(PLAIN_SCHEME, PSYCOPG_SCHEME, 1)


# Runs every Alembic migration up to head against the given database.
def upgrade_to_head(plain_url: str) -> None:
    # 1. Alembic is imported lazily so tests that never touch the DB don't need alembic.ini.
    from alembic import command
    from alembic.config import Config

    alembic_config = Config(str(ALEMBIC_INI_PATH))
    # 2. env.py must use this URL instead of Settings().DATABASE_URL when it is set.
    alembic_config.set_main_option("sqlalchemy.url", to_psycopg_url(plain_url))
    command.upgrade(alembic_config, "head")


# Names of our own tables (Alembic's bookkeeping table excluded), so each test starts empty.
def user_table_names(connection: psycopg.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    ).fetchall()
    return [row[0] for row in rows if row[0] not in KEPT_TABLES]


# --- FIXTURES -----------------------------------------------------------------


# The anyio pytest plugin runs async tests; asyncio is the only backend we support.
@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


# A fresh, randomly named database migrated to head, dropped when the test session ends.
@pytest.fixture(scope="session")
def migrated_database_url() -> Iterator[str]:
    admin_url = admin_database_url()
    database_name = f"{TEST_DATABASE_PREFIX}{uuid.uuid4().hex}"
    # 1. A random name lets several worktrees run the suite against one server at the same time.
    with psycopg.connect(admin_url, autocommit=True) as admin_connection:
        admin_connection.execute(
            sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name))
        )
    test_url = database_url_for(admin_url, database_name)
    try:
        upgrade_to_head(test_url)
        yield test_url
    finally:
        # 2. FORCE kicks out pooled connections a test may have leaked, so the drop never hangs.
        with psycopg.connect(admin_url, autocommit=True) as admin_connection:
            admin_connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(database_name)
                )
            )


# The migrated database emptied before each test, as a plain postgresql:// URL.
@pytest.fixture
def database_url(migrated_database_url: str) -> str:
    with psycopg.connect(migrated_database_url, autocommit=True) as connection:
        table_names = user_table_names(connection)
        # 1. One TRUNCATE for all tables, so foreign keys between them never block it.
        if table_names:
            truncate = sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(
                sql.SQL(", ").join(sql.Identifier(name) for name in table_names)
            )
            connection.execute(truncate)
    return migrated_database_url


# A sync autocommit connection for seeding rows and reading results with plain SQL.
@pytest.fixture
def db_connection(database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database_url, autocommit=True) as connection:
        yield connection


# The app's own async session factory, built with api.core.database on the test database.
@pytest.fixture
async def session_factory(database_url: str) -> AsyncIterator[object]:
    from api.core.database import build_engine, build_session_factory

    engine = build_engine(database_url)
    try:
        yield build_session_factory(engine)
    finally:
        await engine.dispose()
