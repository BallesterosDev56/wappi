import re
from typing import Literal

from pydantic import BaseModel

# --- CONSTANTS ----------------------------------------------------------------

REPLY_ID_PATTERN = re.compile(r"(opt|addr):([A-Za-z0-9_]+)")


# --- MODELS -------------------------------------------------------------------


# Raised when a reply id from WhatsApp is not one we sent.
class InvalidReplyIdError(ValueError):
    pass


# The validated choice behind a reply id.
class ReplyChoice(BaseModel):
    kind: Literal["opt", "addr"]
    ref: str


# --- HELPERS ------------------------------------------------------------------


# Validates an untrusted reply id against the refs known for this user.
def resolve_reply_id(
    reply_id: str, *, option_refs: set[str], address_refs: set[str]
) -> ReplyChoice:
    # 1. Full match only, so extra characters or unknown prefixes never slip through.
    match = REPLY_ID_PATTERN.fullmatch(reply_id)
    if match is None:
        raise InvalidReplyIdError("malformed reply id")
    kind, ref = match.group(1), match.group(2)
    # 2. The ref must exist in the set of its own kind, never the other one.
    known_refs = option_refs if kind == "opt" else address_refs
    if ref not in known_refs:
        raise InvalidReplyIdError("unknown ref")
    return ReplyChoice(kind=kind, ref=ref)
