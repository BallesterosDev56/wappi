import hashlib
import hmac
import json
import re
from dataclasses import dataclass

from fastapi.testclient import TestClient

from api.app_factory import create_app
from api.core.settings import Settings
from api.core.trace_id_middleware import TRACE_ID_HEADER
from api.routers.kapso_webhook_router import kapso_webhook_router
from api.services.kapso_webhook_ingestion_service import IngestionOutcome, IngestionResult

# --- CONSTANTS ----------------------------------------------------------------

OTEL_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
CLIENT_SUPPLIED_TRACE_ID = "0" * 32
WEBHOOK_SECRET = "test-secret"
WEBHOOK_PATH = "/webhooks/kapso"
SIGNATURE_HEADER = "X-Webhook-Signature"


# --- MODELS -------------------------------------------------------------------


# Ingestion stand-in that only remembers the trace ids it was called with.
@dataclass
class TraceCapturingIngestionService:
    received_trace_ids: list[str]

    # Same call shape as the real service; no database involved.
    async def ingest(self, *, raw_body: bytes, trace_id: str) -> IngestionResult:
        self.received_trace_ids.append(trace_id)
        return IngestionResult(IngestionOutcome.ACCEPTED)


# --- HELPERS ------------------------------------------------------------------


# True if the text is an OTel trace id: 32 lowercase hex characters.
def is_otel_trace_id(value: str) -> bool:
    return OTEL_TRACE_ID.match(value) is not None


# --- TESTS --------------------------------------------------------------------


# Every response carries an X-Trace-Id header that is an OTel trace id (32 hex).
def test_response_carries_a_uuid_v4_trace_id(client):
    response = client.get("/health")

    assert is_otel_trace_id(response.headers[TRACE_ID_HEADER])


# Two requests in a row get two different trace ids.
def test_two_requests_get_different_trace_ids(client):
    first_trace_id = client.get("/health").headers[TRACE_ID_HEADER]
    second_trace_id = client.get("/health").headers[TRACE_ID_HEADER]

    assert first_trace_id != second_trace_id


# If the client sends its own X-Trace-Id, we ignore it and return ours (only once).
def test_client_supplied_trace_id_is_ignored(client):
    response = client.get("/health", headers={TRACE_ID_HEADER: CLIENT_SUPPLIED_TRACE_ID})

    assert response.status_code == 200
    trace_id = response.headers[TRACE_ID_HEADER]
    assert is_otel_trace_id(trace_id)
    assert trace_id != CLIENT_SUPPLIED_TRACE_ID
    assert response.headers.get_list(TRACE_ID_HEADER) == [trace_id]


# The webhook hands the ingestion service the same trace id it returns in X-Trace-Id.
def test_webhook_trace_id_matches_response_header():
    service = TraceCapturingIngestionService(received_trace_ids=[])
    settings = Settings(APP_ENV="test", KAPSO_WEBHOOK_SECRET=WEBHOOK_SECRET, _env_file=None)
    app = create_app(settings=settings, routers=[kapso_webhook_router])
    app.state.kapso_webhook_ingestion_service = service
    body = json.dumps({"object": "whatsapp_business_account", "entry": []}).encode()
    signature = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()

    response = TestClient(app).post(
        WEBHOOK_PATH,
        content=body,
        headers={SIGNATURE_HEADER: signature, "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    response_trace_id = response.headers[TRACE_ID_HEADER]
    assert is_otel_trace_id(response_trace_id)
    assert service.received_trace_ids == [response_trace_id]
