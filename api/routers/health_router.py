from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

# --- MODELS -------------------------------------------------------------------


# Body of GET /health, always {"status": "ok"}, so it can never leak version or env info.
class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


# --- ENDPOINTS ----------------------------------------------------------------

health_router = APIRouter(tags=["health"])


# Tells curl or Docker the API is alive, no login needed.
@health_router.get("/health")
def read_health() -> HealthResponse:
    # 1. Liveness only: never touch the DB or Redis here, so a slow dependency can't fail it.
    return HealthResponse()
