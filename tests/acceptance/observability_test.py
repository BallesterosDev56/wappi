import json
import logging
import re

import httpx
import pytest

# --- CONSTANTS ----------------------------------------------------------------

OTEL_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
PERSONAL_DATA = (
    "+57 300 111 2233",
    "573001112233",
    "ana.perez@example.com",
    "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
    "code=abc123XYZ",
    "state=st4te-value",
    "4111 1111 1111 1111",
    "4111111111111111",
    "4111-1111-1111-1111",
)
SAFE_TEXT = "Total $45.900 en Picante House, opción p1 a Casa · a1"


# --- TESTS: MASKING -----------------------------------------------------------


# Phones, emails, bearer tokens, OAuth code/state and card-like numbers are hidden.
@pytest.mark.parametrize("secret", PERSONAL_DATA)
def test_mask_hides_personal_data(secret: str) -> None:
    from api.core.observability import mask_otel_spans

    masked = mask_otel_spans(data=f"usuario dijo: {secret} gracias")
    assert secret not in masked
    assert "usuario dijo:" in masked


# Masking walks nested dicts and lists, the shape span inputs and outputs have.
def test_mask_walks_nested_structures() -> None:
    from api.core.observability import mask_otel_spans

    span = {
        "input": {"messages": [{"content": "mi correo es ana.perez@example.com"}]},
        "headers": ["Authorization: Bearer secret-token-123"],
        "url": "http://127.0.0.1:8765/callback?code=abc123XYZ&state=st4te-value",
    }
    dumped = json.dumps(mask_otel_spans(data=span))
    for secret in ("ana.perez@example.com", "secret-token-123", "abc123XYZ", "st4te-value"):
        assert secret not in dumped


# Ordinary business text (prices, refs, address labels) is left alone.
def test_mask_keeps_safe_text() -> None:
    from api.core.observability import mask_otel_spans

    assert mask_otel_spans(data=SAFE_TEXT) == SAFE_TEXT


# --- TESTS: TRACE ID ----------------------------------------------------------


# Every response carries an OTel-style trace id: 32 lowercase hex characters.
@pytest.mark.anyio
async def test_trace_id_is_otel_format() -> None:
    from api.app_factory import create_app
    from api.core.settings import Settings
    from api.routers.health_router import health_router

    app = create_app(settings=Settings(_env_file=None, APP_ENV="test"), routers=[health_router])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert OTEL_TRACE_ID.match(response.headers["X-Trace-Id"])


# JSON logs carry the trace id of the work in progress, so one id follows a message end to end.
def test_json_logs_carry_current_trace_id() -> None:
    from api.core.json_logging import JsonLogFormatter, trace_id_context

    trace_id = "0123456789abcdef0123456789abcdef"
    record = logging.LogRecord("wappi.queue", logging.INFO, __file__, 1, "claimed %s", (7,), None)
    with trace_id_context(trace_id):
        line = json.loads(JsonLogFormatter().format(record))
    assert line["trace_id"] == trace_id
    assert line["message"] == "claimed 7"
    assert line["level"] == "INFO"
    outside = json.loads(JsonLogFormatter().format(record))
    assert outside.get("trace_id") != trace_id
