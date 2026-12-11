from uuid import uuid4

from fastapi import Request
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.core.json_logging import trace_id_context

# --- CONSTANTS ----------------------------------------------------------------

TRACE_ID_HEADER = "X-Trace-Id"
TRACE_ID_STATE_KEY = "trace_id"
HTTP_SCOPE_TYPE = "http"
RESPONSE_START_MESSAGE = "http.response.start"


# --- MIDDLEWARE ---------------------------------------------------------------


# Gives every request its own trace id in X-Trace-Id (plain ASGI: BaseHTTPMiddleware has bugs).
class TraceIdMiddleware:
    # Keeps the next app in the chain so we can pass the request along.
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    # Runs on every request: makes a new trace id and makes sure the response carries it.
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # 1. Websockets and lifespan events have no HTTP response, so just pass them through.
        if scope["type"] != HTTP_SCOPE_TYPE:
            await self.app(scope, receive, send)
            return

        # 2. Make our own 32-hex OTel id; a client-sent X-Trace-Id is ignored so nobody fakes one.
        trace_id = uuid4().hex
        # 3. Save it in scope["state"] so request.state.trace_id works in routes and handlers.
        scope.setdefault("state", {})[TRACE_ID_STATE_KEY] = trace_id

        # 4. Wrap "send" so the header gets added no matter which route answers.
        # 5. Keep the id in the logging context so every log line of this request carries it.
        with trace_id_context(trace_id):
            await self.app(scope, receive, self._send_with_trace_id(send, trace_id))

    # Wraps send so the X-Trace-Id header gets added right when the response starts.
    @staticmethod
    def _send_with_trace_id(send: Send, trace_id: str) -> Send:
        async def send_and_stamp_header(message: Message) -> None:
            if message["type"] == RESPONSE_START_MESSAGE:
                MutableHeaders(scope=message)[TRACE_ID_HEADER] = trace_id
            await send(message)

        return send_and_stamp_header


# --- HELPERS ------------------------------------------------------------------


# Gets this request's trace id, so error handlers can put it in the body and the logs.
def read_trace_id(request: Request) -> str:
    return getattr(request.state, TRACE_ID_STATE_KEY)
