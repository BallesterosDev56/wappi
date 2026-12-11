from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from api.core.settings import Settings
from api.core.trace_id_middleware import read_trace_id
from api.core.webhook_signature import is_valid_signature
from api.services.event_dispatcher import QueueSaturatedError
from api.services.kapso_webhook_ingestion_service import (
    IngestionOutcome,
    KapsoWebhookIngestionService,
)

# --- CONSTANTS ----------------------------------------------------------------

SIGNATURE_HEADER = "X-Webhook-Signature"
IDEMPOTENCY_KEY_HEADER = "X-Idempotency-Key"
RETRY_AFTER_SECONDS = "10"

# --- MODELS -------------------------------------------------------------------


# Body of the 200 we send back; Kapso only checks the status code, the text helps debugging.
class WebhookAck(BaseModel):
    status: IngestionOutcome


# --- DEPENDENCIES -------------------------------------------------------------


# Rejects any request whose signature does not match the raw body; fails closed if no secret is set.
async def require_valid_kapso_signature(request: Request) -> None:
    settings: Settings = request.app.state.settings
    # 1. Misconfiguration must be loud (503) and never mean "accept unsigned traffic".
    if settings.KAPSO_WEBHOOK_SECRET is None:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE)
    raw_body = await request.body()
    secret = settings.KAPSO_WEBHOOK_SECRET.get_secret_value()
    if not is_valid_signature(secret, raw_body, request.headers.get(SIGNATURE_HEADER)):
        raise HTTPException(HTTPStatus.UNAUTHORIZED)


# Finds the ingestion service the app was built with, so tests can swap it.
def get_ingestion_service(request: Request) -> KapsoWebhookIngestionService:
    return request.app.state.kapso_webhook_ingestion_service


# --- ENDPOINTS ----------------------------------------------------------------

kapso_webhook_router = APIRouter(tags=["webhooks"])


# Receives Meta events forwarded by Kapso: verify, dedupe, queue and answer 200 right away.
@kapso_webhook_router.post("/webhooks/kapso", dependencies=[Depends(require_valid_kapso_signature)])
async def receive_kapso_webhook(
    request: Request,
    ingestion_service: Annotated[KapsoWebhookIngestionService, Depends(get_ingestion_service)],
) -> WebhookAck:
    # 1. The signature dependency already read and cached the body, so these are the same bytes.
    raw_body = await request.body()
    try:
        result = await ingestion_service.ingest(
            raw_body=raw_body,
            idempotency_key=request.headers.get(IDEMPOTENCY_KEY_HEADER),
            trace_id=read_trace_id(request),
        )
    except QueueSaturatedError as saturated_error:
        # 2. Non-2xx makes Kapso retry later, which is what we want when we are overloaded.
        raise HTTPException(
            HTTPStatus.SERVICE_UNAVAILABLE, headers={"Retry-After": RETRY_AFTER_SECONDS}
        ) from saturated_error
    return WebhookAck(status=result.outcome)
