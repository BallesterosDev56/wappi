from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from api.app_factory import create_app
from api.core.settings import Settings
from api.routers.health_router import health_router
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.services.kapso_webhook_runtime import build_kapso_webhook_runtime

# Entry point for uvicorn ("uvicorn api.main:app"); it builds the real app with the real routers.
# 1. Settings() runs at import time, so a bad env var kills the process before it takes traffic.
settings = Settings()
webhook_runtime = build_kapso_webhook_runtime(settings)


# Starts the webhook workers when the app boots and drains them when it stops.
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await webhook_runtime.dispatcher.start()
    try:
        yield
    finally:
        await webhook_runtime.dispatcher.stop()


app = create_app(
    settings=settings, routers=[health_router, kapso_webhook_router], lifespan=lifespan
)
# 2. The router reads the service from app.state, so tests can replace it without patching imports.
app.state.kapso_webhook_ingestion_service = webhook_runtime.ingestion_service
