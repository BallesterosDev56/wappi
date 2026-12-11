# ruff: noqa: E501
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import UUID

CALLBACK_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1):8765/callback\?")


class LinkUnavailableError(Exception):
    pass


def is_callback_url(text: str) -> bool:
    return CALLBACK_RE.match(text) is not None


class LinkService:
    def __init__(self, auth_db: object, cipher: object, oauth: object, credentials: object, public_base_url: str) -> None:
        self.auth_db, self.cipher, self.oauth, self.credentials = auth_db, cipher, oauth, credentials
        self.public_base_url = public_base_url.rstrip("/")

    async def create_link(self, user_id: UUID) -> str:
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).digest()
        await self.auth_db.create_link(user_id, token_hash, "pending-" + secrets.token_urlsafe(12), b"pending", datetime.now(UTC) + timedelta(minutes=10))
        return f"{self.public_base_url}/link/{token}"

    async def open_link(self, token: str) -> str:
        row = await self.auth_db.consume_link(hashlib.sha256(token.encode()).digest(), datetime.now(UTC))
        if not row:
            raise LinkUnavailableError
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        # Replace the placeholder values while retaining the one-use consumption.
        await self.auth_db.set_link_challenge(bytes(row["token_hash"]), state, self.cipher.encrypt(verifier, row["user_id"]))
        from api.auth.rappi_oauth_client import code_challenge
        return self.oauth.authorize_url(state, code_challenge(verifier))

    async def complete_from_pasted_url(self, user_id: UUID, text: str) -> str:
        if not is_callback_url(text):
            return "INVALID"
        params = parse_qs(urlparse(text).query)
        state, code = params.get("state", [None])[0], params.get("code", [None])[0]
        if not state or not code:
            return "INVALID"
        row = await self.auth_db.get_state(user_id, state, datetime.now(UTC))
        if not row:
            return "INVALID"
        verifier = self.cipher.decrypt(bytes(row["code_verifier_enc"]), user_id)
        token_set = await self.oauth.exchange_code(code, verifier)
        await self.credentials.save(user_id, token_set)
        return "LINKED"


async def unlink_user(*, user_id: UUID, credentials: object, intents: object, checkpointer: object) -> None:
    await credentials.delete(user_id)
    intent = await intents.get_live_intent(user_id)
    if intent:
        await intents.cancel(intent.id)
    await checkpointer.adelete_thread(str(user_id))
