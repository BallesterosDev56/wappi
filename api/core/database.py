from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# --- CONSTANTS ----------------------------------------------------------------

PLAIN_SCHEME = "postgresql://"
PSYCOPG_SCHEME = "postgresql+psycopg://"


# --- HELPERS ------------------------------------------------------------------


# Spells out the psycopg driver in a plain postgresql:// URL, leaving any other URL untouched.
def normalize_database_url(url: str) -> str:
    if url.startswith(PLAIN_SCHEME):
        return PSYCOPG_SCHEME + url.removeprefix(PLAIN_SCHEME)
    return url


# --- ENGINE -------------------------------------------------------------------


# Builds the async engine; creating it never opens a connection, that happens on first use.
def build_engine(url: str) -> AsyncEngine:
    return create_async_engine(normalize_database_url(url), pool_pre_ping=True)


# Builds the session factory; objects stay readable after commit so callers can return them.
def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
