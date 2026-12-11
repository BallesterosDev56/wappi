from collections.abc import Iterable

# --- CONSTANTS ----------------------------------------------------------------

ALLOW_ALL_WILDCARD = "*"


# --- HELPERS ------------------------------------------------------------------


# Says whether the allowlist is open to everybody (a lone "*" entry turns it on).
def allows_everyone(allowed_ids: set[str]) -> bool:
    return ALLOW_ALL_WILDCARD in allowed_ids


# Says whether any of the caller identifiers (wa_id, bsuid...) may talk to the bot.
def is_allowed(identifiers: Iterable[str | None], allowed_ids: set[str]) -> bool:
    # 1. The wildcard opens the bot to everybody, so no need to look at the ids.
    if allows_everyone(allowed_ids):
        return True
    # 2. Otherwise at least one real identifier must be listed; None values are skipped.
    return any(identifier in allowed_ids for identifier in identifiers if identifier)
