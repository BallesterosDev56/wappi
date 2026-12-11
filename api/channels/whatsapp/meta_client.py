from typing import Any

import httpx

# --- CONSTANTS ----------------------------------------------------------------

META_GRAPH_URL = "https://graph.facebook.com"
REQUEST_TIMEOUT_S = 10.0
TYPING_INDICATOR = {"type": "text"}


# --- CLIENT -------------------------------------------------------------------


# Thin httpx client for the WhatsApp Cloud API straight from Meta; it never runs in tests.
class MetaClient:
    # Keeps the credentials and an optional shared httpx client.
    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        graph_version: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._messages_url = f"{META_GRAPH_URL}/{graph_version}/{phone_number_id}/messages"
        self._http_client = http_client or httpx.AsyncClient(
            headers={"Authorization": f"Bearer {access_token}"}, timeout=REQUEST_TIMEOUT_S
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
        response = await self._http_client.post(self._messages_url, json=payload)
        response.raise_for_status()

    # Closes the underlying connections.
    async def aclose(self) -> None:
        await self._http_client.aclose()
