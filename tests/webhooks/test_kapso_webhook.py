from tests.webhooks.conftest import (
    SENDER_ID,
    WEBHOOK_PATH,
    build_meta_body,
    build_text_message,
    signed_headers,
)

# --- SIGNATURE ----------------------------------------------------------------


# Unsigned requests are rejected and nothing is queued.
def test_missing_signature_is_rejected(client, fake_inbound_messages):
    body = build_meta_body([build_text_message("wamid.1")])

    response = client.post(WEBHOOK_PATH, content=body)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert fake_inbound_messages.stored == {}


# A signature made with another secret is rejected.
def test_wrong_signature_is_rejected(client):
    body = build_meta_body([build_text_message("wamid.1")])
    headers = signed_headers(body) | {"X-Webhook-Signature": "0" * 64}

    assert client.post(WEBHOOK_PATH, content=body, headers=headers).status_code == 401


# Changing the body after signing breaks the signature (it covers the raw bytes).
def test_tampered_body_is_rejected(client):
    body = build_meta_body([build_text_message("wamid.1")])

    assert (
        client.post(WEBHOOK_PATH, content=body + b" ", headers=signed_headers(body)).status_code
        == 401
    )


# With no secret configured the endpoint fails closed instead of accepting unsigned traffic.
def test_missing_secret_fails_closed(make_client, webhook_settings):
    settings = webhook_settings.model_copy(update={"KAPSO_WEBHOOK_SECRET": None})
    body = build_meta_body([build_text_message("wamid.1")])

    response = make_client(settings).post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.status_code == 503


# --- INGESTION ----------------------------------------------------------------


# A valid delivery is stored with its sender and answered with "accepted".
def test_valid_delivery_is_accepted(client, fake_inbound_messages):
    body = build_meta_body([build_text_message("wamid.1")])

    response = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert fake_inbound_messages.stored[("kapso", "wamid.1")]["wa_id"] == SENDER_ID


# Delivering the same message twice stores it once and reports a duplicate.
def test_repeated_delivery_is_reported_as_duplicate(client, fake_inbound_messages):
    body = build_meta_body([build_text_message("wamid.1")])

    client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))
    second = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert second.json() == {"status": "duplicate"}
    assert len(fake_inbound_messages.stored) == 1


# Deliveries without messages (only statuses) get a 200 and store nothing.
def test_status_only_delivery_is_ignored(client, fake_inbound_messages):
    statuses = [{"id": "wamid.9", "status": "read", "recipient_id": SENDER_ID, "timestamp": "1"}]
    body = build_meta_body(statuses=statuses)

    response = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.json() == {"status": "ignored"}
    assert fake_inbound_messages.stored == {}


# A body that is not JSON still gets a 200 so Kapso does not retry forever.
def test_garbage_body_is_ignored(client):
    body = b"not json"

    response = client.post(WEBHOOK_PATH, content=body, headers=signed_headers(body))

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}
