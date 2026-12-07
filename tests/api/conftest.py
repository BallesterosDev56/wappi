import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel

from api.app_factory import create_app
from api.core.settings import Settings
from api.routers.health_router import health_router

# --- CONSTANTS ----------------------------------------------------------------

VALIDATED_PATH = "/test-only/validated"
EXPLODING_PATH = "/test-only/explode"
LEAKY_EXCEPTION_MESSAGE = "db password=secret at /app/api/repo.py"


# --- TEST-ONLY ROUTES ---------------------------------------------------------


# Tiny body with one required field, used to trigger 422s in tests.
class ValidatedPayload(BaseModel):
    text: str


# Routes that fail on purpose, only for tests, so the real app never ships them.
def build_test_only_router() -> APIRouter:
    router = APIRouter()

    # Echoes the body back; sending it without "text" gives a 422.
    @router.post(VALIDATED_PATH)
    def echo_validated(payload: ValidatedPayload) -> ValidatedPayload:
        return payload

    # Always crashes with a message that looks like a leaked secret, to test 500s.
    @router.get(EXPLODING_PATH)
    def explode() -> None:
        raise RuntimeError(LEAKY_EXCEPTION_MESSAGE)

    return router


# --- FIXTURES -----------------------------------------------------------------


# Test settings with APP_ENV=test and no .env file, so tests behave the same everywhere.
@pytest.fixture
def test_settings() -> Settings:
    return Settings(APP_ENV="test", _env_file=None)


# HTTP client for an app with the real health route plus the test-only routes.
@pytest.fixture
def client(test_settings: Settings) -> TestClient:
    app = create_app(settings=test_settings, routers=[health_router, build_test_only_router()])
    # 1. raise_server_exceptions=False returns the 500 response, like a real client would see it.
    return TestClient(app, raise_server_exceptions=False)
