from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from api.app_factory import create_app
from api.core.database import build_engine, build_session_factory
from api.core.settings import Settings
from api.db_services.inbound_message_db_service import InboundMessageDbService
from api.routers.health_router import health_router
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService
from api.turns.placeholder_turn_handler import log_inbound_message
from api.turns.worker_pool import WorkerPool


# Builds the real app: engine, queue service, routers and (optionally) the worker pool lifespan.
def build_application(settings: Settings, *, start_workers: bool = True) -> FastAPI:
    # 1. Creating the engine opens no connection, so building the app never needs a database.
    engine = build_engine(settings.DATABASE_URL)
    inbound_messages = InboundMessageDbService(build_session_factory(engine))
    worker_pool = WorkerPool(inbound_messages, log_inbound_message, settings.WORKER_COUNT)

    app = create_app(
        settings=settings,
        routers=[health_router, kapso_webhook_router],
        lifespan=build_lifespan(engine, worker_pool, start_workers),
    )
    # 2. The router reads the service from app.state, so tests can replace it without patching.
    app.state.kapso_webhook_ingestion_service = KapsoWebhookIngestionService(inbound_messages)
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
