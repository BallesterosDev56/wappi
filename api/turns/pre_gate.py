from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from api.auth.link_service import is_callback_url
from api.core.allowlist import is_allowed
from api.db_services.inbound_message_db_service import ClaimedMessage

# --- CONSTANTS ----------------------------------------------------------------

# Rappi only redirects to localhost, so the user has to paste that page's address back here.
LINK_REPLY_TEMPLATE = (
    "Vincula tu cuenta aquí: {link}\n\n"
    "1. Ábrelo en el navegador de tu teléfono e inicia sesión en Rappi.\n"
    "2. Al final verás una página que no carga (127.0.0.1). Es normal.\n"
    "3. Copia la dirección completa de esa página y pégala en este chat.\n"
    "El enlace sirve una vez y vence en 10 minutos."
)
LINKED_REPLY = "¡Listo! Tu cuenta de Rappi quedó vinculada. ¿Qué quieres pedir?"
INVALID_LINK_REPLY = (
    "No pude vincular tu cuenta: ese enlace ya se usó, venció o no es de este chat. "
    "Escríbeme cualquier mensaje y te mando uno nuevo."
)
AUTH_OUTCOME_REPLIES = {"LINKED": LINKED_REPLY, "INVALID": INVALID_LINK_REPLY}


@dataclass(frozen=True)
class GateDecision:
    action: str
    text: str | None = None
    reply: str | None = None
    reply_id: str | None = None


class PreGate:
    def __init__(
        self,
        *,
        allowed_wa_ids: set[str],
        inbound: Any,
        credentials: Any,
        links: Any,
        transcriber: Any,
        unlink: Callable[[Any], Awaitable[None]],
        max_messages_per_minute: int = 10,
    ) -> None:
        self.allowed_wa_ids = allowed_wa_ids
        self.inbound = inbound
        self.credentials = credentials
        self.links = links
        self.transcriber = transcriber
        self.unlink = unlink
        self.max_messages_per_minute = max_messages_per_minute

    async def evaluate(self, claimed: ClaimedMessage) -> GateDecision:
        if not is_allowed([claimed.wa_id], self.allowed_wa_ids):
            return GateDecision("IGNORE")

        count = await self.inbound.count_recent(claimed.user_id, claimed.id, 60)
        if count > self.max_messages_per_minute:
            if count == self.max_messages_per_minute + 1:
                return GateDecision(
                    "NOTICE", reply="Has alcanzado el límite de mensajes por minuto."
                )
            return GateDecision("DROP")

        payload = claimed.payload or {}
        message_type = payload.get("type")
        if message_type == "text":
            body = str((payload.get("text") or {}).get("body") or "")
            if is_callback_url(body):
                result = await self.links.complete_from_pasted_url(claimed.user_id, body)
                await self.inbound.clear_payload(claimed.id)
                reply = AUTH_OUTCOME_REPLIES.get(result, INVALID_LINK_REPLY)
                return GateDecision("AUTH_REPLY", reply=reply)
            if body.strip().casefold() == "desvincular":
                await self.unlink(claimed.user_id)
                return GateDecision("UNLINKED", reply="Tu cuenta fue desvinculada.")

        token = await self.credentials.get_access_token(claimed.user_id)
        if token is None:
            link = await self.links.create_link(claimed.user_id)
            return GateDecision("AUTH_REPLY", reply=LINK_REPLY_TEMPLATE.format(link=link))

        if message_type == "audio":
            media_id = str((payload.get("audio") or {}).get("id") or "")
            return GateDecision("PROCEED", text=await self.transcriber.transcribe(media_id))
        if message_type == "interactive":
            interactive = payload.get("interactive") or {}
            list_reply = interactive.get("list_reply") or {}
            return GateDecision(
                "PROCEED", text=list_reply.get("title"), reply_id=list_reply.get("id")
            )
        if message_type == "text":
            return GateDecision("PROCEED", text=(payload.get("text") or {}).get("body"))
        return GateDecision("PROCEED", text=None)
