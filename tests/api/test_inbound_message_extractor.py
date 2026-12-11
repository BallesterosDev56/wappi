import json

from api.services.inbound_message_extractor import extract_inbound_messages

# --- CONSTANTS ----------------------------------------------------------------

USER_PHONE = "573001112233"
MESSAGE_ID = "wamid.TEST1"


# --- HELPERS ------------------------------------------------------------------


# Builds a Kapso payload v2 body with the given direction.
def kapso_body(direction: str = "inbound") -> bytes:
    message = {
        "id": MESSAGE_ID,
        "from": USER_PHONE,
        "type": "text",
        "text": {"body": "hola"},
        "kapso": {"direction": direction},
    }
    return json.dumps({"message": message, "conversation": {"id": "c1"}}).encode()


# Builds a Meta payload body with one text message.
def meta_body() -> bytes:
    message = {"id": MESSAGE_ID, "from": USER_PHONE, "type": "text", "text": {"body": "hola"}}
    change = {"field": "messages", "value": {"messages": [message]}}
    return json.dumps(
        {"object": "whatsapp_business_account", "entry": [{"changes": [change]}]}
    ).encode()


# --- TESTS --------------------------------------------------------------------


def test_kapso_v2_inbound_message_is_extracted() -> None:
    [item] = extract_inbound_messages(kapso_body())
    assert (item.external_id, item.wa_id, item.kind) == (MESSAGE_ID, USER_PHONE, "text")


def test_kapso_v2_outbound_message_is_ignored() -> None:
    assert extract_inbound_messages(kapso_body("outbound")) == []


def test_meta_payload_still_works_as_fallback() -> None:
    [item] = extract_inbound_messages(meta_body())
    assert (item.external_id, item.wa_id) == (MESSAGE_ID, USER_PHONE)


def test_garbage_bodies_give_nothing() -> None:
    assert extract_inbound_messages(b"not json") == []
    assert extract_inbound_messages(b"[1, 2]") == []
