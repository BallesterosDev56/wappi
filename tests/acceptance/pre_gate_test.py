import uuid
from typing import Any

import psycopg
import pytest

from tests.acceptance.builders import (
    audio_message,
    list_reply_message,
    seed_inbound_message,
    seed_user,
    text_message,
)
from tests.acceptance.fakes import FAKE_ACCESS_TOKEN

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

ALLOWED_WA_ID = "573001112233"
STRANGER_WA_ID = "573009999999"
LINK_URL = "https://wappi.test/link/tok-123"
TRANSCRIPT = "quiero unas alitas picantes"
MAX_PER_MINUTE = 10
CALLBACK_TEXT = "http://127.0.0.1:8765/callback?code=abc&state=xyz"


# --- MODELS -------------------------------------------------------------------


# Credential store stand-in: linked users get a token, others get None.
class FakeCredentials:
    # Remembers which users are linked.
    def __init__(self, linked_users: set[uuid.UUID]) -> None:
        self.linked_users = linked_users

    # Same contract as CredentialStore.get_access_token.
    async def get_access_token(self, user_id: uuid.UUID) -> str | None:
        return FAKE_ACCESS_TOKEN if user_id in self.linked_users else None


# Link service stand-in: hands out a fixed link and accepts any pasted callback.
class FakeLinks:
    # Starts with no pasted URLs recorded.
    def __init__(self) -> None:
        self.pasted: list[tuple[uuid.UUID, str]] = []

    # Same contract as LinkService.create_link.
    async def create_link(self, user_id: uuid.UUID) -> str:
        return LINK_URL

    # Same contract as LinkService.complete_from_pasted_url.
    async def complete_from_pasted_url(self, user_id: uuid.UUID, text: str) -> str:
        self.pasted.append((user_id, text))
        return "LINKED"


# Transcriber stand-in: always hears the same sentence.
class FakeTranscriber:
    # Starts with no media transcribed.
    def __init__(self) -> None:
        self.media_ids: list[str] = []

    # Same contract as VoiceTranscriber.transcribe.
    async def transcribe(self, media_id: str) -> str:
        self.media_ids.append(media_id)
        return TRANSCRIPT


# --- FIXTURES -----------------------------------------------------------------


# A linked, allowed user.
@pytest.fixture
def linked_user(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, ALLOWED_WA_ID)


# The queue service on the test database.
@pytest.fixture
def inbound(session_factory: Any) -> Any:
    from api.db_services.inbound_message_db_service import InboundMessageDbService

    return InboundMessageDbService(session_factory)


# Everything the gate depends on, with fakes where the network would be.
@pytest.fixture
def gate_parts(linked_user: uuid.UUID, inbound: Any) -> dict[str, Any]:
    unlinked_users: list[uuid.UUID] = []

    # Records unlink requests instead of touching credentials.
    async def fake_unlink(user_id: uuid.UUID) -> None:
        unlinked_users.append(user_id)

    return {
        "credentials": FakeCredentials({linked_user}),
        "links": FakeLinks(),
        "transcriber": FakeTranscriber(),
        "unlink": fake_unlink,
        "unlinked_users": unlinked_users,
        "inbound": inbound,
    }


# The pre-gate wired with the fakes and the allow-list.
@pytest.fixture
def gate(gate_parts: dict[str, Any]) -> Any:
    from api.turns.pre_gate import PreGate

    return PreGate(
        allowed_wa_ids={ALLOWED_WA_ID},
        inbound=gate_parts["inbound"],
        credentials=gate_parts["credentials"],
        links=gate_parts["links"],
        transcriber=gate_parts["transcriber"],
        unlink=gate_parts["unlink"],
        max_messages_per_minute=MAX_PER_MINUTE,
    )


# Seeds one message, claims it and runs it through the gate.
async def evaluate_new_message(
    gate: Any, inbound: Any, connection: psycopg.Connection, user_id: uuid.UUID, payload: dict
) -> Any:
    seed_inbound_message(
        connection,
        user_id,
        payload["id"],
        kind=payload["type"] if payload["type"] != "interactive" else "list_reply",
        payload=payload,
    )
    claimed = await inbound.claim_next()
    decision = await gate.evaluate(claimed)
    await inbound.mark_done(claimed.id)
    return decision


# --- TESTS --------------------------------------------------------------------


# A number outside ALLOWED_WA_IDS is ignored without any reply.
async def test_number_outside_allow_list_is_ignored(
    gate: Any, inbound: Any, db_connection: psycopg.Connection
) -> None:
    stranger = seed_user(db_connection, STRANGER_WA_ID)
    message = text_message("wamid.s", STRANGER_WA_ID, "hola")
    decision = await evaluate_new_message(gate, inbound, db_connection, stranger, message)
    assert decision.action == "IGNORE"
    assert decision.reply is None


# More than 10 messages in a minute: one notice, then the rest are dropped silently.
async def test_rate_limit_sends_one_notice_then_drops(
    gate: Any, inbound: Any, db_connection: psycopg.Connection, linked_user: uuid.UUID
) -> None:
    actions = []
    for index in range(MAX_PER_MINUTE + 3):
        message = text_message(f"wamid.r{index}", ALLOWED_WA_ID, f"mensaje {index}")
        decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, message)
        actions.append(decision)
    assert [d.action for d in actions[:MAX_PER_MINUTE]] == ["PROCEED"] * MAX_PER_MINUTE
    assert actions[MAX_PER_MINUTE].action == "NOTICE" and actions[MAX_PER_MINUTE].reply
    assert [d.action for d in actions[MAX_PER_MINUTE + 1 :]] == ["DROP", "DROP"]
    assert all(d.reply is None for d in actions[MAX_PER_MINUTE + 1 :])


# Messages older than a minute do not count against the limit.
async def test_old_messages_do_not_count(
    gate: Any, inbound: Any, db_connection: psycopg.Connection, linked_user: uuid.UUID
) -> None:
    for index in range(MAX_PER_MINUTE + 5):
        message_id = seed_inbound_message(
            db_connection, linked_user, f"wamid.old{index}", received_seconds_ago=120
        )
        db_connection.execute(
            "UPDATE inbound_messages SET status = 'done' WHERE id = %s", (message_id,)
        )
    message = text_message("wamid.fresh", ALLOWED_WA_ID, "hola")
    decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, message)
    assert decision.action == "PROCEED"


# An allowed user without Rappi credentials gets the link instead of the agent.
async def test_unlinked_user_gets_link(
    gate: Any, inbound: Any, db_connection: psycopg.Connection
) -> None:
    newcomer_wa_id = "573005550000"
    gate.allowed_wa_ids.add(newcomer_wa_id)
    newcomer = seed_user(db_connection, newcomer_wa_id)
    message = text_message("wamid.n", newcomer_wa_id, "hola")
    decision = await evaluate_new_message(gate, inbound, db_connection, newcomer, message)
    assert decision.action == "AUTH_REPLY"
    assert LINK_URL in decision.reply


# A pasted callback URL completes the link, never reaches the agent and its payload is wiped.
async def test_pasted_callback_url_completes_auth_and_wipes_payload(
    gate: Any,
    gate_parts: dict[str, Any],
    inbound: Any,
    db_connection: psycopg.Connection,
    linked_user: uuid.UUID,
) -> None:
    message = text_message("wamid.cb", ALLOWED_WA_ID, CALLBACK_TEXT)
    decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, message)
    assert decision.action == "AUTH_REPLY"
    assert decision.text is None
    assert gate_parts["links"].pasted == [(linked_user, CALLBACK_TEXT)]
    payload = db_connection.execute(
        "SELECT payload FROM inbound_messages WHERE external_id = 'wamid.cb'"
    ).fetchone()[0]
    assert payload is None


# "desvincular" unlinks the account instead of going to the agent.
async def test_unlink_command(
    gate: Any,
    gate_parts: dict[str, Any],
    inbound: Any,
    db_connection: psycopg.Connection,
    linked_user: uuid.UUID,
) -> None:
    message = text_message("wamid.u", ALLOWED_WA_ID, "desvincular")
    decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, message)
    assert decision.action == "UNLINKED"
    assert gate_parts["unlinked_users"] == [linked_user]
    assert decision.reply


# A voice note is turned into text by the transcriber before the agent sees it.
async def test_voice_note_is_transcribed(
    gate: Any,
    gate_parts: dict[str, Any],
    inbound: Any,
    db_connection: psycopg.Connection,
    linked_user: uuid.UUID,
) -> None:
    message = audio_message("wamid.v", ALLOWED_WA_ID, media_id="media-77")
    decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, message)
    assert (decision.action, decision.text) == ("PROCEED", TRANSCRIPT)
    assert gate_parts["transcriber"].media_ids == ["media-77"]


# A plain text message proceeds with its body; a list tap proceeds with its reply id.
async def test_text_and_list_reply_proceed(
    gate: Any, inbound: Any, db_connection: psycopg.Connection, linked_user: uuid.UUID
) -> None:
    text = text_message("wamid.t", ALLOWED_WA_ID, "algo picante")
    tap = list_reply_message("wamid.l", ALLOWED_WA_ID, "opt:p2", "Tacos al pastor")
    text_decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, text)
    tap_decision = await evaluate_new_message(gate, inbound, db_connection, linked_user, tap)
    assert (text_decision.action, text_decision.text) == ("PROCEED", "algo picante")
    assert (tap_decision.action, tap_decision.reply_id) == ("PROCEED", "opt:p2")
