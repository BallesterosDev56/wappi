from typing import Any
from uuid import UUID

from sqlalchemy import text

# --- CONSTANTS ----------------------------------------------------------------

WHATSAPP_CHANNEL = "whatsapp"
SELECT_USER_BY_IDENTITY = text(
    "SELECT user_id FROM user_identities "
    "WHERE channel = :channel AND kind = :kind AND value = :value"
)
INSERT_USER = text("INSERT INTO users DEFAULT VALUES RETURNING id")
INSERT_IDENTITY = text(
    "INSERT INTO user_identities (user_id, channel, kind, value) "
    "VALUES (:user_id, :channel, :kind, :value) ON CONFLICT DO NOTHING"
)


# --- SERVICE ------------------------------------------------------------------


# Finds or creates the user behind a phone call from its BSUID and/or phone number.
class CallerIdentityDbService:
    # Keeps the session factory it opens one session per call from.
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    # BSUID first, then wa_id; a caller we never saw becomes a new user with the identities given.
    async def resolve_caller(self, *, bsuid: str | None, wa_id: str | None) -> UUID:
        identities = [(k, v) for k, v in (("bsuid", bsuid), ("wa_id", wa_id)) if v]
        if not identities:
            raise ValueError("a caller needs a bsuid or a wa_id")
        async with self.session_factory() as session:
            # 1. Look up in priority order so the BSUID wins over the phone number.
            for kind, value in identities:
                params = {"channel": WHATSAPP_CHANNEL, "kind": kind, "value": value}
                result = await session.execute(SELECT_USER_BY_IDENTITY, params)
                found = result.scalar_one_or_none()
                if found is not None:
                    return found
            # 2. Unknown caller: create the user and attach every identity we were given.
            new_user_id = (await session.execute(INSERT_USER)).scalar_one()
            for kind, value in identities:
                identity = {"channel": WHATSAPP_CHANNEL, "kind": kind, "value": value}
                await session.execute(INSERT_IDENTITY, {"user_id": new_user_id, **identity})
            await session.commit()
            return new_user_id
