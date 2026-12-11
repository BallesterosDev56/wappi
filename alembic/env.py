from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from api.core.database import normalize_database_url
from api.core.settings import Settings

# --- CONSTANTS ----------------------------------------------------------------

URL_OPTION = "sqlalchemy.url"

# --- HELPERS ------------------------------------------------------------------

config = context.config


# Uses the URL set on the Alembic config (tests do this), else the one from Settings.
def resolve_database_url() -> str:
    configured_url = config.get_main_option(URL_OPTION)
    return configured_url or normalize_database_url(Settings().DATABASE_URL)


# --- RUNNERS ------------------------------------------------------------------


# Emits the SQL to stdout without connecting to the database.
def run_migrations_offline() -> None:
    context.configure(url=resolve_database_url(), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


# Connects with a sync psycopg engine and applies the migrations.
def run_migrations_online() -> None:
    engine = create_engine(resolve_database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


# --- REGISTRATION -------------------------------------------------------------

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
