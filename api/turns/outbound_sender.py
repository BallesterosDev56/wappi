import logging
from typing import Any

from api.channels.whatsapp.renderer import render_outbound
from api.core.outbound_message import OutboundMessage

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)


# --- SENDER -------------------------------------------------------------------


# Turns channel-agnostic replies into WhatsApp payloads and pushes them through Kapso.
class OutboundSender:
    # The Kapso client is injected, so tests never touch the network.
    def __init__(self, kapso_client: Any, card_images_enabled: bool) -> None:
        self._kapso_client = kapso_client
        self._card_images_enabled = card_images_enabled

    # Renders the outbound and sends each WhatsApp message in order.
    async def send(self, wa_id: str, outbound: OutboundMessage, trace_id: str) -> None:
        payloads = render_outbound(
            outbound, wa_id=wa_id, card_images_enabled=self._card_images_enabled
        )
        for payload in payloads:
            await self._kapso_client.send_message(payload)
        logger.info("Sent %d WhatsApp message(s) trace=%s", len(payloads), trace_id)

    # Shows the blue ticks and the typing indicator while the agent works.
    async def mark_read_and_typing(self, wa_id: str, external_id: str) -> None:
        await self._kapso_client.mark_read_and_typing(external_id)
