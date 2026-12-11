from typing import Any
from uuid import UUID

import api.repositories.user_repository as user_repository

# --- CONSTANTS ----------------------------------------------------------------

WHATSAPP_CHANNEL = "whatsapp"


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
            # 1. Known caller: nothing to write, so skip the commit.
            found = await user_repository.find_user_id_by_identities(
                session, channel=WHATSAPP_CHANNEL, identities=identities
            )
            if found is not None:
                return found
            # 2. Unknown caller: the repository creates it and settles any race; we just commit.
            user_id = await user_repository.create_user_with_identities(
                session, channel=WHATSAPP_CHANNEL, identities=identities
            )
            await session.commit()
            return user_id
