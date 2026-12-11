from collections.abc import Sequence

from fastapi import APIRouter, FastAPI
from starlette.types import Lifespan

from api.core.exception_handlers import register_exception_handlers
from api.core.settings import Settings
from api.core.trace_id_middleware import TraceIdMiddleware

APP_TITLE = "Wappi API"


# Builds the app with trace ids, error handlers and the routers we pass in (tests pass their own).
def create_app(
    settings: Settings,
    routers: Sequence[APIRouter],
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    # 0. The lifespan starts and stops background workers; apps without any simply pass None.
    app = FastAPI(title=APP_TITLE, lifespan=lifespan)
    # 1. Keep settings on the app so later dependencies can read them without globals.
    app.state.settings = settings

    # 2. Shared behavior goes first, so every router gets it for free.
    app.add_middleware(TraceIdMiddleware)
    register_exception_handlers(app)

    # 3. Mount the routers we were given; adding an endpoint never means editing this function.
    for router in routers:
        app.include_router(router)
    return app
