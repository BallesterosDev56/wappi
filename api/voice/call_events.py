import json
from dataclasses import dataclass
from typing import Any

# --- CONSTANTS ----------------------------------------------------------------

CALLS_FIELD = "calls"
USER_INITIATED = "USER_INITIATED"
CONNECT = "connect"
TERMINATE = "terminate"
REJECTED_STATUS = "REJECTED"
OFFER_TYPE = "offer"
SDP_PREFIX = "v=0"


# --- MODELS -------------------------------------------------------------------


# One call event we care about, already validated.
@dataclass(frozen=True)
class CallEvent:
    call_id: str
    event: str
    wa_id: str | None = None
    bsuid: str | None = None
    sdp_offer: str = ""


# --- HELPERS ------------------------------------------------------------------


# The "calls" changes of a body as (value) dicts; broken shapes give an empty list.
def _call_values(raw_body: bytes) -> list[dict[str, Any]]:
    try:
        envelope = json.loads(raw_body)
        entries = envelope.get("entry") or []
        changes = [change for entry in entries for change in entry.get("changes") or []]
        calls = [c for c in changes if c.get("field") == CALLS_FIELD]
        return [c["value"] for c in calls if isinstance(c.get("value"), dict)]
    except (ValueError, AttributeError, TypeError, KeyError):
        return []


# A valid offer SDP or "" when the session block is missing or not an offer.
def _valid_offer(call: dict[str, Any]) -> str:
    session = call.get("session")
    if not isinstance(session, dict) or session.get("sdp_type") != OFFER_TYPE:
        return ""
    sdp = session.get("sdp")
    return sdp if isinstance(sdp, str) and sdp.startswith(SDP_PREFIX) else ""


# Turns one calls[] item into an event, or None when it is not ours to handle.
def _event_from_call(call: Any) -> CallEvent | None:
    if not isinstance(call, dict) or call.get("direction") != USER_INITIATED:
        return None
    call_id, event = call.get("id"), call.get("event")
    if not isinstance(call_id, str) or not call_id:
        return None
    wa_id, bsuid = call.get("from"), call.get("from_user_id")
    wa_id = wa_id if isinstance(wa_id, str) else None
    bsuid = bsuid if isinstance(bsuid, str) else None
    if event == TERMINATE:
        return CallEvent(call_id, TERMINATE, wa_id, bsuid)
    if event != CONNECT:
        return None
    offer = _valid_offer(call)
    return CallEvent(call_id, CONNECT, wa_id, bsuid, offer) if offer else None


# Statuses with REJECTED mean the call is over before we answered.
def _terminates_from_statuses(value: dict[str, Any]) -> list[CallEvent]:
    statuses = value.get("statuses")
    if not isinstance(statuses, list):
        return []
    return [
        CallEvent(item["id"], TERMINATE)
        for item in statuses
        if isinstance(item, dict)
        and item.get("status") == REJECTED_STATUS
        and isinstance(item.get("id"), str)
    ]


# --- EXTRACTOR ----------------------------------------------------------------


# True when the body carries at least one field "calls" change.
def has_call_changes(raw_body: bytes) -> bool:
    return bool(_call_values(raw_body))


# Pulls our call events out of a webhook body: terminates first, then connects.
def extract_call_events(raw_body: bytes, *, phone_number_id: str) -> list[CallEvent]:
    connects: list[CallEvent] = []
    terminates: list[CallEvent] = []
    for value in _call_values(raw_body):
        metadata = value.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("phone_number_id") != phone_number_id:
            continue
        terminates.extend(_terminates_from_statuses(value))
        for call in value.get("calls") or []:
            event = _event_from_call(call)
            if event is None:
                continue
            (connects if event.event == CONNECT else terminates).append(event)
    return terminates + connects
