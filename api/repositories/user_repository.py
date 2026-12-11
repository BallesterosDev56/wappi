import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# --- CONSTANTS ----------------------------------------------------------------

SELECT_USER_BY_IDENTITY = text(
    "SELECT user_id FROM user_identities "
    "WHERE channel = :channel AND kind = :kind AND value = :value"
)
INSERT_USER = text("INSERT INTO users DEFAULT VALUES RETURNING id")
INSERT_IDENTITY = text(
    "INSERT INTO user_identities (user_id, channel, kind, value) "
    "VALUES (:user_id, :channel, :kind, :value) ON CONFLICT DO NOTHING"
)
DELETE_USER = text("DELETE FROM users WHERE id = :user_id")


# --- QUERIES ------------------------------------------------------------------


# Finds the user behind an identity, or creates both the user and the identity if it is new.
async def get_or_create_user_id(
    session: AsyncSession, *, channel: str, kind: str, value: str
) -> uuid.UUID:
    identity = {"channel": channel, "kind": kind, "value": value}
    # 1. Most messages come from known users, so try the cheap read first.
    existing = (await session.execute(SELECT_USER_BY_IDENTITY, identity)).scalar_one_or_none()
    if existing is not None:
        return existing
    # 2. New sender: create the user and claim the identity; a concurrent request may win the claim.
    new_user_id = (await session.execute(INSERT_USER)).scalar_one()
    claim = await session.execute(INSERT_IDENTITY, {"user_id": new_user_id, **identity})
    if claim.rowcount == 1:
        return new_user_id
    # 3. We lost the race: drop our orphan user and use the winner's.
    await session.execute(DELETE_USER, {"user_id": new_user_id})
    return (await session.execute(SELECT_USER_BY_IDENTITY, identity)).scalar_one()


# Returns the first user found for the identities, checked in the order given.
async def find_user_id_by_identities(
    session: AsyncSession, *, channel: str, identities: list[tuple[str, str]]
) -> uuid.UUID | None:
    for kind, value in identities:
        params = {"channel": channel, "kind": kind, "value": value}
        found = (await session.execute(SELECT_USER_BY_IDENTITY, params)).scalar_one_or_none()
        if found is not None:
            return found
    return None


# Creates a user and claims every identity, or returns the winner's user if another request beat us.
async def create_user_with_identities(
    session: AsyncSession, *, channel: str, identities: list[tuple[str, str]]
) -> uuid.UUID:
    # 1. Create the user and try to claim each identity; a concurrent request may own any of them.
    new_user_id = (await session.execute(INSERT_USER)).scalar_one()
    lost_race = False
    for kind, value in identities:
        params = {"user_id": new_user_id, "channel": channel, "kind": kind, "value": value}
        claim = await session.execute(INSERT_IDENTITY, params)
        lost_race = lost_race or claim.rowcount != 1
    if not lost_race:
        return new_user_id
    # 2. We lost: drop our orphan user (its partial identities go with it) and use the winner's.
    await session.execute(DELETE_USER, {"user_id": new_user_id})
    winner = await find_user_id_by_identities(session, channel=channel, identities=identities)
    if winner is None:
        raise RuntimeError("identity claim failed but no owner was found")
    return winner
