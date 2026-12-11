# ruff: noqa: E501
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from api.auth.rappi_oauth_client import InvalidGrantError, TokenSet


class CredentialStore:
    def __init__(self, auth_db: Any, cipher: Any, oauth: Any) -> None:
        self.auth_db, self.cipher, self.oauth = auth_db, cipher, oauth

    async def save(self, user_id: UUID, token_set: TokenSet) -> None:
        await self.auth_db.save_credentials(user_id, self.cipher.encrypt(token_set.access_token, user_id),
                                            self.cipher.encrypt(token_set.refresh_token, user_id),
                                            datetime.now(UTC) + timedelta(seconds=token_set.expires_in),
                                            self.cipher.key_version)

    async def get_access_token(self, user_id: UUID) -> str | None:
        row = await self.auth_db.get_credentials(user_id, lock=True)
        if not row:
            return None
        if row["expires_at"] - datetime.now(UTC) < timedelta(days=1):
            try:
                token_set = await self.oauth.refresh(self.cipher.decrypt(bytes(row["refresh_token_enc"]), user_id))
            except InvalidGrantError:
                await self.auth_db.delete_credentials(user_id)
                return None
            await self.save(user_id, token_set)
            return token_set.access_token
        return self.cipher.decrypt(bytes(row["access_token_enc"]), user_id)

    async def delete(self, user_id: UUID) -> None:
        await self.auth_db.delete_credentials(user_id)
