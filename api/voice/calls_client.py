import httpx

# --- CONSTANTS ----------------------------------------------------------------

KAPSO_CALLS_URL = "https://api.kapso.ai/meta/whatsapp/v24.0/{phone_number_id}/calls"
API_KEY_HEADER = "X-API-Key"
REQUEST_ID_HEADER = "x-request-id"
CRLF = "\r\n"
SHA256_FINGERPRINT = "a=fingerprint:sha-256"
FINGERPRINT_PREFIX = "a=fingerprint:"
ANSWER_SDP_TYPE = "answer"
UNKNOWN_CODE = "unknown"


# --- MODELS -------------------------------------------------------------------


# A failed Kapso call action; carries the code, HTTP status and request id but never the API key.
class KapsoCallError(Exception):
    # Keeps the diagnostic fields and builds a message that is safe to log.
    def __init__(self, action: str, code: str, http_status: int, request_id: str | None) -> None:
        super().__init__(
            f"kapso {action} failed: code={code} status={http_status} request_id={request_id}"
        )
        self.code = code
        self.http_status = http_status
        self.request_id = request_id


# --- HELPERS ------------------------------------------------------------------


# Keeps only the sha-256 fingerprint (Meta rejects others) and forces CRLF on every line.
def filter_answer_sdp(sdp: str) -> str:
    lines = [
        line
        for line in sdp.splitlines()
        if not line.startswith(FINGERPRINT_PREFIX) or line.startswith(SHA256_FINGERPRINT)
    ]
    return CRLF.join(lines) + CRLF


# Reads the error code from a failed response body, whichever shape Kapso used.
def _error_code(body: object) -> str:
    if not isinstance(body, dict):
        return UNKNOWN_CODE
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else body.get("code")
    return str(code) if code else UNKNOWN_CODE


# --- CLIENT -------------------------------------------------------------------


# Sends call actions (pre_accept, accept, reject, terminate) to Kapso's Meta calls endpoint.
class KapsoCallsClient:
    # Gets the key, the number and the shared HTTP client; the key is never exposed in repr.
    def __init__(self, api_key: str, phone_number_id: str, http_client: httpx.AsyncClient) -> None:
        self._api_key = api_key
        self._url = KAPSO_CALLS_URL.format(phone_number_id=phone_number_id)
        self._http = http_client

    # Hides the key from any accidental repr.
    def __repr__(self) -> str:
        return "KapsoCallsClient()"

    # Tells Meta we will answer with this SDP (warms up the media before accept).
    async def pre_accept(self, call_id: str, sdp: str) -> None:
        await self._send("pre_accept", call_id, sdp)

    # Answers the call with the same SDP sent in pre_accept.
    async def accept(self, call_id: str, sdp: str) -> None:
        await self._send("accept", call_id, sdp)

    # Refuses a call we have not answered.
    async def reject(self, call_id: str) -> None:
        await self._send("reject", call_id)

    # Hangs up a call we answered.
    async def terminate(self, call_id: str) -> None:
        await self._send("terminate", call_id)

    # One POST; success only when the body says success=true.
    async def _send(self, action: str, call_id: str, sdp: str | None = None) -> None:
        payload: dict = {"messaging_product": "whatsapp", "call_id": call_id, "action": action}
        if sdp is not None:
            payload["session"] = {"sdp_type": ANSWER_SDP_TYPE, "sdp": sdp}
        headers = {API_KEY_HEADER: self._api_key}
        response = await self._http.post(self._url, json=payload, headers=headers)
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("success") is True:
            return
        raise KapsoCallError(
            action, _error_code(body), response.status_code, response.headers.get(REQUEST_ID_HEADER)
        )
