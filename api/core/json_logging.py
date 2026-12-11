import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

# --- CONSTANTS ----------------------------------------------------------------

DEFAULT_LOG_LEVEL = logging.INFO

# --- MODELS -------------------------------------------------------------------

current_trace_id: ContextVar[str | None] = ContextVar("current_trace_id", default=None)


# --- HELPERS ------------------------------------------------------------------


# Sets the trace id for everything logged inside the with block, then restores the old one.
@contextmanager
def trace_id_context(trace_id: str) -> Iterator[None]:
    token = current_trace_id.set(trace_id)
    try:
        yield
    finally:
        current_trace_id.reset(token)


# --- FORMATTER ----------------------------------------------------------------


# Formats each log record as one JSON line with message, level, logger and the current trace_id.
class JsonLogFormatter(logging.Formatter):
    # Builds the JSON line; trace_id only shows up when a trace context is active.
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "message": record.getMessage(),
            "level": record.levelname,
            "logger": record.name,
        }
        trace_id = current_trace_id.get()
        if trace_id:
            payload["trace_id"] = trace_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


# --- REGISTRATION -------------------------------------------------------------


# Swaps the root logger handlers for one JSON stream handler.
def configure_json_logging(level: int = DEFAULT_LOG_LEVEL) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
