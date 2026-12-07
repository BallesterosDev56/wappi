from api.app_factory import create_app
from api.core.settings import Settings
from api.routers.health_router import health_router

# Entry point for uvicorn ("uvicorn api.main:app"); it builds the real app with the real routers.
# 1. Settings() runs at import time, so a bad env var kills the process before it takes traffic.
app = create_app(settings=Settings(), routers=[health_router])
