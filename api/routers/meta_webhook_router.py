import hmac
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from api.core.settings import Settings
from api.core.trace_id_middleware import read_trace_id
from api.core.webhook_signature import is_valid_signature
from api.routers.kapso_webhook_router import (
    WebhookAck,
    forward_call_events,
    get_ingestion_service,
)
from api.services.kapso_webhook_ingestion_service import KapsoWebhookIngestionService

# --- CONSTANTS ----------------------------------------------------------------

SIGNATURE_HEADER = "X-Hub-Signature-256"
SUBSCRIBE_MODE = "subscribe"

# --- DEPENDENCIES -------------------------------------------------------------


# Rejects any POST whose Meta signature does not match the raw body; fails closed if no app secret.
async def require_valid_meta_signature(request: Request) -> None:
    settings: Settings = request.app.state.settings
    # 1. Misconfiguration must be loud (503) and never mean "accept unsigned traffic".
    if settings.META_APP_SECRET is None:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE)
    raw_body = await request.body()
    secret = settings.META_APP_SECRET.get_secret_value()
    if not is_valid_signature(secret, raw_body, request.headers.get(SIGNATURE_HEADER)):
        raise HTTPException(HTTPStatus.UNAUTHORIZED)


# --- ENDPOINTS ----------------------------------------------------------------

meta_webhook_router = APIRouter(tags=["webhooks"])


# Answers Meta's subscription handshake by echoing the challenge when the verify token matches.
@meta_webhook_router.get("/webhooks/meta", response_class=PlainTextResponse)
async def verify_meta_webhook(
    request: Request,
    mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    verify_token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> str:
    settings: Settings = request.app.state.settings
    expected = settings.META_WEBHOOK_VERIFY_TOKEN
    # 1. No configured token means the handshake is refused, never accepted by default.
    if expected is None:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE)
    # 2. compare_digest keeps the token check constant-time.
    token_matches = hmac.compare_digest(verify_token or "", expected.get_secret_value())
    if mode != SUBSCRIBE_MODE or not token_matches or challenge is None:
        raise HTTPException(HTTPStatus.FORBIDDEN)
    return challenge


# Receives Meta events directly: verify, queue messages, hand off calls, answer 200 fast.
@meta_webhook_router.post("/webhooks/meta", dependencies=[Depends(require_valid_meta_signature)])
async def receive_meta_webhook(
    request: Request,
    ingestion_service: Annotated[KapsoWebhookIngestionService, Depends(get_ingestion_service)],
) -> WebhookAck:
    # 1. The signature dependency already read and cached the body, so these are the same bytes.
    raw_body = await request.body()
    # 2. Only "messages" changes reach inbound_messages; the extractor skips "calls" ones.
    result = await ingestion_service.ingest(raw_body=raw_body, trace_id=read_trace_id(request))
    # 3. Calls run in the background, so Meta gets its 200 before we pre_accept or accept.
    forward_call_events(request, raw_body)
    return WebhookAck(status=result.outcome)
