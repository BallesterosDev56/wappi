from typing import Any

import httpx

# --- CONSTANTS ----------------------------------------------------------------

KAPSO_BASE_URL = "https://api.kapso.ai/meta/whatsapp/v24.0"
API_KEY_HEADER = "X-API-Key"
REQUEST_TIMEOUT_S = 10.0
TYPING_INDICATOR = {"type": "text"}


# --- CLIENT -------------------------------------------------------------------


# Thin httpx client for Kapso's WhatsApp API; it never runs in tests.
class KapsoClient:
    # Keeps the credentials and an optional shared httpx client.
    def __init__(
        self, api_key: str, phone_number_id: str, http_client: httpx.AsyncClient | None = None
    ) -> None:
        self._phone_number_id = phone_number_id
        self._http_client = http_client or httpx.AsyncClient(
            headers={API_KEY_HEADER: api_key}, timeout=REQUEST_TIMEOUT_S
        )

    # Posts one ready-made Cloud API message payload; HTTP errors raise.
    async def send_message(self, payload: dict[str, Any]) -> None:
        await self._post(payload)

    # Marks an incoming message as read and turns on the typing indicator.
    async def mark_read_and_typing(self, message_id: str) -> None:
        await self._post(
            {
                "messaging_product": "whatsapp",
                "status": "read",
                "message_id": message_id,
                "typing_indicator": TYPING_INDICATOR,
            }
        )

    # Sends the JSON to the phone number's messages endpoint and raises on a bad status.
    async def _post(self, payload: dict[str, Any]) -> None:
        url = f"{KAPSO_BASE_URL}/{self._phone_number_id}/messages"
        response = await self._http_client.post(url, json=payload)
        response.raise_for_status()

    # Closes the underlying connections.
    async def aclose(self) -> None:
        await self._http_client.aclose()
