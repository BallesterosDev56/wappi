from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from api.core.settings import Settings
from api.core.trace_id_middleware import read_trace_id
from api.core.webhook_signature import is_valid_signature
from api.services.kapso_webhook_ingestion_service import (
    IngestionOutcome,
    KapsoWebhookIngestionService,
)
from api.voice.call_events import has_call_changes

# --- CONSTANTS ----------------------------------------------------------------

SIGNATURE_HEADER = "X-Webhook-Signature"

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


# Hands call events to the voice receiver in the background, so the webhook still answers 200 fast.
def forward_call_events(request: Request, raw_body: bytes) -> None:
    # 1. Read per request (not at import) so tests can mount their own receiver or none at all.
    receiver = getattr(request.app.state, "voice_call_receiver", None)
    if receiver is not None and has_call_changes(raw_body):
        receiver.schedule(raw_body)


# Finds the ingestion service the app was built with, so tests can swap it.
def get_ingestion_service(request: Request) -> KapsoWebhookIngestionService:
    return request.app.state.kapso_webhook_ingestion_service


# --- ENDPOINTS ----------------------------------------------------------------

kapso_webhook_router = APIRouter(tags=["webhooks"])


# Receives Meta events forwarded by Kapso: verify, insert into the queue and answer 200 right away.
@kapso_webhook_router.post("/webhooks/kapso", dependencies=[Depends(require_valid_kapso_signature)])
async def receive_kapso_webhook(
    request: Request,
    ingestion_service: Annotated[KapsoWebhookIngestionService, Depends(get_ingestion_service)],
) -> WebhookAck:
    # 1. The signature dependency already read and cached the body, so these are the same bytes.
    raw_body = await request.body()
    result = await ingestion_service.ingest(raw_body=raw_body, trace_id=read_trace_id(request))
    # 2. Call events go to the receiver in the background (read per request so tests can mount one).
    forward_call_events(request, raw_body)
    return WebhookAck(status=result.outcome)
