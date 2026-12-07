import logging
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.core.error_response import ErrorBody, ErrorDetail, build_error_response
from api.core.trace_id_middleware import read_trace_id

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

VALIDATION_ERROR_CODE = "VALIDATION_ERROR"
VALIDATION_ERROR_MESSAGE = "Request validation failed"
INTERNAL_ERROR_CODE = "INTERNAL_ERROR"
INTERNAL_ERROR_MESSAGE = "Internal server error"
FIELD_PATH_SEPARATOR = "."

# Fixed code and message for each HTTP status we answer with on purpose.
ERROR_BODY_BY_STATUS: dict[int, ErrorBody] = {
    HTTPStatus.NOT_FOUND: ErrorBody(code="NOT_FOUND", message="Resource not found"),
    HTTPStatus.METHOD_NOT_ALLOWED: ErrorBody(
        code="METHOD_NOT_ALLOWED", message="Method not allowed"
    ),
}


# --- HELPERS ------------------------------------------------------------------


# Picks the code and message for a status like 404, falling back to the standard HTTP name.
def pick_error_body_for_status(status_code: int) -> ErrorBody:
    known_error_body = ERROR_BODY_BY_STATUS.get(status_code)
    if known_error_body is not None:
        return known_error_body
    # 1. For example 409 becomes {"code": "CONFLICT", "message": "Conflict"}.
    status_name = HTTPStatus(status_code).phrase
    return ErrorBody(code=status_name.upper().replace(" ", "_"), message=status_name)


# Turns one pydantic problem into {field, message}, dropping "input" because it may hold PII.
def to_error_detail(validation_problem: dict) -> ErrorDetail:
    field_path = FIELD_PATH_SEPARATOR.join(str(part) for part in validation_problem["loc"])
    return ErrorDetail(field=field_path, message=validation_problem["msg"])


# --- HANDLERS -----------------------------------------------------------------


# Turns HTTP errors like 404 or 405 into our error JSON instead of FastAPI's {"detail": ...}.
async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> Response:
    # 1. exc.detail is ignored on purpose, so text written inside an endpoint never leaks out.
    # 2. exc.headers is kept, since it carries useful things like Allow (405) or Retry-After (429).
    return build_error_response(
        status_code=exc.status_code,
        error=pick_error_body_for_status(exc.status_code),
        trace_id=read_trace_id(request),
        headers=exc.headers,
    )


# Answers 422 with the list of wrong fields, without echoing back what the client sent.
async def handle_validation_error(request: Request, exc: RequestValidationError) -> Response:
    error_body = ErrorBody(
        code=VALIDATION_ERROR_CODE,
        message=VALIDATION_ERROR_MESSAGE,
        details=[to_error_detail(problem) for problem in exc.errors()],
    )
    return build_error_response(
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        error=error_body,
        trace_id=read_trace_id(request),
    )


# Catch-all for crashes: logs the real error with the trace id and answers a generic 500.
async def handle_unexpected_exception(request: Request, exc: Exception) -> Response:
    trace_id = read_trace_id(request)
    # 1. The full stack goes to the server log with the trace id, so we can find it later.
    logger.exception("Unhandled exception trace_id=%s", trace_id, exc_info=exc)
    # 2. The client only gets a generic body: no message, class name, paths or stack.
    return build_error_response(
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
        error=ErrorBody(code=INTERNAL_ERROR_CODE, message=INTERNAL_ERROR_MESSAGE),
        trace_id=trace_id,
    )


# --- REGISTRATION -------------------------------------------------------------

# Each handler takes its own exception type, so the registry type stays loose on purpose.
ExceptionHandler = Callable[[Request, Any], Awaitable[Response]]


# Which handler runs for which exception type. Add a row here to support a new error.
EXCEPTION_HANDLERS: dict[type[Exception], ExceptionHandler] = {
    StarletteHTTPException: handle_http_exception,
    RequestValidationError: handle_validation_error,
    Exception: handle_unexpected_exception,
}


# Plugs every handler from EXCEPTION_HANDLERS into the app.
def register_exception_handlers(app: FastAPI) -> None:
    for exception_type, handler in EXCEPTION_HANDLERS.items():
        app.add_exception_handler(exception_type, handler)
