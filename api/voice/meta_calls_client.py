from typing import Any

import httpx

from api.channels.whatsapp.meta_client import META_GRAPH_URL
from api.voice.calls_client import UNKNOWN_CODE, CallActionError, build_call_action_payload

# --- CONSTANTS ----------------------------------------------------------------

CALLS_PATH = "{base_url}/{graph_version}/{phone_number_id}/calls"
AUTHORIZATION_HEADER = "Authorization"
BEARER_PREFIX = "Bearer "
PRE_ACCEPT = "pre_accept"
ACCEPT = "accept"
REJECT = "reject"
TERMINATE = "terminate"


# --- MODELS -------------------------------------------------------------------


# A call action the Graph API refused; keeps code, subcode and fbtrace_id, never token or SDP.
class MetaCallError(CallActionError):
    # Builds the safe log message from the diagnostic fields only (Graph's text may echo user data).
    def __init__(
        self,
        action: str,
        code: str,
        http_status: int,
        error_subcode: str | None,
        fbtrace_id: str | None,
    ) -> None:
        super().__init__(
            f"meta {action} failed: code={code} subcode={error_subcode} "
            f"status={http_status} fbtrace_id={fbtrace_id}",
            code,
            http_status,
        )
        self.error_subcode = error_subcode
        self.fbtrace_id = fbtrace_id


# --- HELPERS ------------------------------------------------------------------


# The "error" object of a Graph error body, or an empty dict when the body has another shape.
def _graph_error(body: object) -> dict[str, Any]:
    if not isinstance(body, dict):
        return {}
    error = body.get("error")
    return error if isinstance(error, dict) else {}


# Turns a field of the Graph error into text, or None when Meta did not send it.
def _optional_text(error: dict[str, Any], key: str) -> str | None:
    value = error.get(key)
    return None if value is None else str(value)


# Builds the MetaCallError for a failed response, reading only the safe diagnostic fields.
def build_meta_call_error(action: str, response: httpx.Response, body: object) -> MetaCallError:
    error = _graph_error(body)
    return MetaCallError(
        action,
        _optional_text(error, "code") or UNKNOWN_CODE,
        response.status_code,
        _optional_text(error, "error_subcode"),
        _optional_text(error, "fbtrace_id"),
    )


# --- CLIENT -------------------------------------------------------------------


# Sends call actions (pre_accept, accept, reject, terminate) straight to Meta's Graph API.
class MetaCallsClient:
    # Gets the token, number, Graph version and the shared HTTP client; base_url is for tests.
    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        graph_version: str,
        http_client: httpx.AsyncClient,
        base_url: str = META_GRAPH_URL,
    ) -> None:
        self._access_token = access_token
        self._url = CALLS_PATH.format(
            base_url=base_url, graph_version=graph_version, phone_number_id=phone_number_id
        )
        self._http = http_client

    # Hides the token from any accidental repr.
    def __repr__(self) -> str:
        return "MetaCallsClient()"

    # Tells Meta we will answer with this SDP; media may only flow after this returns 200.
    async def pre_accept(self, call_id: str, sdp: str) -> None:
        await self._send(PRE_ACCEPT, call_id, sdp)

    # Answers the call with the same SDP sent in pre_accept.
    async def accept(self, call_id: str, sdp: str) -> None:
        await self._send(ACCEPT, call_id, sdp)

    # Refuses a call we have not answered.
    async def reject(self, call_id: str) -> None:
        await self._send(REJECT, call_id)

    # Hangs up a call we answered; Meta wants this every time the bot ends the call.
    async def terminate(self, call_id: str) -> None:
        await self._send(TERMINATE, call_id)

    # One POST; success only when the body says success=true, anything else raises MetaCallError.
    async def _send(self, action: str, call_id: str, sdp: str | None = None) -> None:
        payload = build_call_action_payload(action, call_id, sdp)
        headers = {AUTHORIZATION_HEADER: f"{BEARER_PREFIX}{self._access_token}"}
        # 1. httpx sets Content-Type: application/json for json= bodies.
        response = await self._http.post(self._url, json=payload, headers=headers)
        # 2. A non-JSON body (proxy page, outage) still becomes a typed error instead of a crash.
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("success") is True:
            return
        raise build_meta_call_error(action, response, body)
