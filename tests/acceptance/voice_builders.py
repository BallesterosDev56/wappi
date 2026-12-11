import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg

# --- CONSTANTS ----------------------------------------------------------------
# Call payload shapes follow docs/SPEC.md §Receptor de llamadas (verbatim Kapso docs).

PHONE_NUMBER_ID = "PHONE_NUMBER_ID"
OTHER_PHONE_NUMBER_ID = "OTHER_PHONE_NUMBER_ID"
KAPSO_TEST_API_KEY = "kapso-test-api-key-SECRET"
KAPSO_CALLS_URL = f"https://api.kapso.ai/meta/whatsapp/v24.0/{PHONE_NUMBER_ID}/calls"
CALLER_WA_ID = "573001234567"
CALLER_BSUID = "US.13491208655302741918"
STRANGER_WA_ID = "573009999999"
STRANGER_BSUID = "US.99999999999999999999"
REQUEST_ID = "req-kapso-123"
CHECK_ALL_LINES = "\r\n"


# --- META CALL PAYLOADS -------------------------------------------------------


# One calls[] item of a connect event; pass sdp=None to leave the session out.
def connect_event(
    call_id: str,
    sdp: str | None,
    *,
    wa_id: str | None = CALLER_WA_ID,
    bsuid: str | None = CALLER_BSUID,
    direction: str = "USER_INITIATED",
    sdp_type: str = "offer",
) -> dict[str, Any]:
    event: dict[str, Any] = {"id": call_id, "event": "connect", "direction": direction}
    if bsuid is not None:
        event["from_user_id"] = bsuid
    if wa_id is not None:
        event["from"] = wa_id
    if sdp is not None:
        event["session"] = {"sdp_type": sdp_type, "sdp": sdp}
    return event


# One calls[] item of a terminate event (the user hung up or Meta closed the call).
def terminate_event(call_id: str, *, wa_id: str | None = CALLER_WA_ID) -> dict[str, Any]:
    event: dict[str, Any] = {
        "id": call_id,
        "event": "terminate",
        "direction": "USER_INITIATED",
        "from_user_id": CALLER_BSUID,
        "status": "COMPLETED",
    }
    if wa_id is not None:
        event["from"] = wa_id
    return event


# The whole Meta envelope with one field="calls" change, as raw bytes ready to sign.
def calls_webhook_body(
    calls: list[dict[str, Any]],
    *,
    phone_number_id: str = PHONE_NUMBER_ID,
    statuses: list[dict[str, Any]] | None = None,
) -> bytes:
    value: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "metadata": {"phone_number_id": phone_number_id},
        "calls": calls,
    }
    if statuses is not None:
        value["statuses"] = statuses
    envelope = {
        "object": "whatsapp_business_account",
        "entry": [{"id": "waba-1", "changes": [{"field": "calls", "value": value}]}],
    }
    return json.dumps(envelope).encode()


# --- WEBRTC -------------------------------------------------------------------


# A real aiortc peer with an audio track and its SDP offer (no STUN: host candidates only).
async def aiortc_offer() -> tuple[Any, str]:
    from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection

    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    peer.addTrack(AudioStreamTrack())
    offer = await peer.createOffer()
    await peer.setLocalDescription(offer)
    return peer, peer.localDescription.sdp


# Applies an answer to the aiortc peer and waits until ICE+DTLS say "connected".
async def wait_until_connected(peer: Any, answer_sdp: str, timeout_s: float = 15.0) -> str:
    from aiortc import RTCSessionDescription

    await peer.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type="answer"))
    deadline = asyncio.get_running_loop().time() + timeout_s
    while peer.connectionState != "connected":
        if asyncio.get_running_loop().time() > deadline or peer.connectionState == "failed":
            break
        await asyncio.sleep(0.05)
    return peer.connectionState


# The fingerprint lines of an SDP, e.g. ["a=fingerprint:sha-256 AB:..."].
def fingerprint_lines(sdp: str) -> list[str]:
    return [line for line in sdp.splitlines() if line.startswith("a=fingerprint:")]


# True when every line of the SDP ends in CRLF (no bare LF anywhere).
def uses_crlf_only(sdp: str) -> bool:
    return sdp.endswith(CHECK_ALL_LINES) and "\n" not in sdp.replace(CHECK_ALL_LINES, "")


# --- FAKE KAPSO ---------------------------------------------------------------


# One POST the fake Kapso received: URL, headers and JSON body.
@dataclass
class KapsoRequest:
    url: str
    headers: dict[str, str]
    body: dict[str, Any]

    # The Kapso action of the request ("pre_accept", "accept", ...), or "" for chat messages.
    @property
    def action(self) -> str:
        return self.body.get("action", "")


# Kapso stand-in for httpx.MockTransport: records calls in order, scripted answers per action.
@dataclass
class FakeKapso:
    requests: list[KapsoRequest] = field(default_factory=list)
    failures: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    gates: dict[str, asyncio.Event] = field(default_factory=dict)
    sent_messages: list[dict[str, Any]] = field(default_factory=list)

    # Makes one action answer with this HTTP status and body (e.g. success=false + error.code).
    def fail(self, action: str, status: int, code: str) -> None:
        body = {"success": False, "error": {"code": code, "message": f"{code} happened"}}
        self.failures[action] = (status, body)

    # Makes one action wait until the returned event is set, to prove the webhook does not wait.
    def hold(self, action: str) -> asyncio.Event:
        self.gates[action] = asyncio.Event()
        return self.gates[action]

    # Actions received so far, in order, e.g. ["pre_accept", "accept"].
    def actions(self) -> list[str]:
        return [request.action for request in self.requests if request.action]

    # The request for one action, or None.
    def request_for(self, action: str) -> KapsoRequest | None:
        return next((r for r in self.requests if r.action == action), None)

    # The async MockTransport handler.
    async def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if "action" not in body:
            self.sent_messages.append(body)
            return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
        self.requests.append(KapsoRequest(str(request.url), dict(request.headers), body))
        gate = self.gates.get(body["action"])
        if gate is not None:
            await gate.wait()
        if body["action"] in self.failures:
            status, failure = self.failures[body["action"]]
            return httpx.Response(status, json=failure, headers={"x-request-id": REQUEST_ID})
        return httpx.Response(200, json={"success": True}, headers={"x-request-id": REQUEST_ID})

    # An httpx client whose every request lands in this fake.
    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


# --- FAKE LAUNCHER / SENDER ---------------------------------------------------


# VoiceSessionLauncher stand-in: records launches and stops; can be told to fail or be unavailable.
class FakeLauncher:
    # Starts empty; set fail_with to make launch raise, or available=False to refuse calls.
    def __init__(self, fail_with: Exception | None = None) -> None:
        self.launched: list[Any] = []
        self.stopped: list[tuple[str, str]] = []
        self.fail_with = fail_with
        self.available = True

    # False means no session can run here (e.g. voice keys missing), so calls must be refused.
    def can_launch(self) -> bool:
        return self.available

    # Records the call (or raises, simulating a session that cannot start).
    async def launch(self, call: Any) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.launched.append(call)

    # Records which call was stopped and why.
    async def stop(self, call_id: str, end_reason: str) -> None:
        self.stopped.append((call_id, end_reason))


# OutboundSender stand-in: keeps every (chat id, OutboundMessage) it was asked to send.
class RecordingSender:
    # Starts with nothing sent.
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    # Same signature as OutboundSender.send.
    async def send(self, wa_id: str, outbound: Any, trace_id: str = "") -> None:
        self.sent.append((wa_id, outbound))

    # Every part of every message sent, flattened, optionally only of one type.
    def parts(self, part_type: type | None = None) -> list[Any]:
        found = [part for _, outbound in self.sent for part in outbound.parts]
        return [part for part in found if part_type is None or isinstance(part, part_type)]


# --- DATABASE SEEDS -----------------------------------------------------------


# Adds one more identity (e.g. kind="bsuid") to an existing user.
def add_identity(connection: psycopg.Connection, user_id: uuid.UUID, kind: str, value: str) -> None:
    connection.execute(
        "INSERT INTO user_identities (user_id, channel, kind, value) "
        "VALUES (%s, 'whatsapp', %s, %s)",
        (user_id, kind, value),
    )


# Inserts a call_sessions row directly, started the given seconds ago.
def seed_call_session(
    connection: psycopg.Connection,
    call_id: str,
    status: str,
    *,
    source: str = "kapso",
    started_seconds_ago: int = 0,
) -> None:
    connection.execute(
        "INSERT INTO call_sessions (call_id, source, status, started_at) "
        "VALUES (%s, %s, %s, now() - make_interval(secs => %s))",
        (call_id, source, status, started_seconds_ago),
    )


# The call_sessions row of one call as a dict, or None.
def call_session_row(connection: psycopg.Connection, call_id: str) -> dict[str, Any] | None:
    cursor = connection.execute(
        "SELECT call_id, user_id, source, status, end_reason, started_at, ended_at "
        "FROM call_sessions WHERE call_id = %s",
        (call_id,),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(zip([column.name for column in cursor.description], row, strict=True))


# Every events row with one of the voice names, oldest first.
def voice_event_rows(connection: psycopg.Connection) -> list[dict[str, Any]]:
    cursor = connection.execute(
        "SELECT name, user_id, channel, properties, latency_ms, trace_id FROM events "
        "WHERE name LIKE 'voice_%' ORDER BY id"
    )
    columns = [column.name for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


# Polls a condition while the event loop runs background tasks; False on timeout.
async def eventually(condition: Callable[[], bool], timeout_s: float = 5.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.02)
    return True
