from collections.abc import Mapping
from typing import Any

from fastapi.responses import JSONResponse
from pydantic import BaseModel

from api.core.trace_id_middleware import TRACE_ID_HEADER

# --- MODELS -------------------------------------------------------------------


# One wrong field, like {"field": "body.text", "message": "Field required"}, without the value sent.
class ErrorDetail(BaseModel):
    field: str
    message: str


# The "error" part of the response; clients should check "code", not the message text.
class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] | None = None


# The full error JSON: { "error": {...}, "trace_id": "..." }, same on every endpoint.
class ErrorEnvelope(BaseModel):
    error: ErrorBody
    trace_id: str


# --- RESPONSE BUILDER ---------------------------------------------------------


# Builds the error JSON every failed request returns, with the trace id in the body and the header.
def build_error_response(
    status_code: int,
    error: ErrorBody,
    trace_id: str,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(error=error, trace_id=trace_id)
    # 1. Leave out "details" when there are none, so 404/405/500 bodies stay minimal.
    content: dict[str, Any] = envelope.model_dump(exclude_none=True)
    # 2. Set the header here too, because 500s are sent from outside the trace id middleware.
    response_headers = {**(headers or {}), TRACE_ID_HEADER: trace_id}
    return JSONResponse(status_code=status_code, content=content, headers=response_headers)
