# ruff: noqa: E501
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from api.app_factory import create_app
from api.auth.credential_store import CredentialStore
from api.auth.link_service import LinkService
from api.auth.rappi_oauth_client import RappiOAuthClient
from api.auth.token_cipher import TokenCipher
from api.core.database import build_engine, build_session_factory
from api.core.settings import Settings
from api.db_services.auth_db_service import AuthDbService
from api.db_services.inbound_message_db_service import InboundMessageDbService
from api.routers.health_router import health_router
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.routers.link_router import link_router
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService
from api.turns.placeholder_turn_handler import log_inbound_message
from api.turns.worker_pool import WorkerPool


# Builds the real app: engine, queue service, routers and (optionally) the worker pool lifespan.
def build_application(settings: Settings, *, start_workers: bool = True) -> FastAPI:
    # 1. Creating the engine opens no connection, so building the app never needs a database.
    engine = build_engine(settings.DATABASE_URL)
    session_factory = build_session_factory(engine)
    inbound_messages = InboundMessageDbService(session_factory)
    worker_pool = WorkerPool(inbound_messages, log_inbound_message, settings.WORKER_COUNT)

    app = create_app(
        settings=settings,
        routers=[health_router, kapso_webhook_router, link_router],
        lifespan=build_lifespan(engine, worker_pool, start_workers),
    )
    # 2. The router reads the service from app.state, so tests can replace it without patching.
    app.state.kapso_webhook_ingestion_service = KapsoWebhookIngestionService(inbound_messages)
    auth_db = AuthDbService(session_factory)
    cipher = TokenCipher(settings.TOKEN_ENCRYPTION_KEY.get_secret_value()) if settings.TOKEN_ENCRYPTION_KEY else None
    if cipher:
        oauth = RappiOAuthClient(settings.RAPPI_CLIENT_ID, httpx.AsyncClient())
        app.state.link_service = LinkService(auth_db, cipher, oauth, CredentialStore(auth_db, cipher, oauth), settings.PUBLIC_BASE_URL)
    return app


# Makes the lifespan that runs the worker pool (if asked) and always releases the engine.
def build_lifespan(engine: AsyncEngine, worker_pool: WorkerPool, start_workers: bool):
    # Starts the workers on boot and stops them, then closes database connections, on shutdown.
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if start_workers:
            worker_pool.start()
        try:
            yield
        finally:
            await worker_pool.stop()
            await engine.dispose()

    return lifespan


# Entry point for uvicorn ("uvicorn api.main:app"); a bad env var kills the process at import.
app = build_application(Settings())
