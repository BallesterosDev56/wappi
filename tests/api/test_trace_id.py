import re

from api.core.trace_id_middleware import TRACE_ID_HEADER

# --- CONSTANTS ----------------------------------------------------------------

OTEL_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
CLIENT_SUPPLIED_TRACE_ID = "0" * 32


# --- HELPERS ------------------------------------------------------------------


# True if the text is an OTel trace id: 32 lowercase hex characters.
def is_otel_trace_id(value: str) -> bool:
    return OTEL_TRACE_ID.match(value) is not None


# --- TESTS --------------------------------------------------------------------


# Every response carries an X-Trace-Id header that is an OTel trace id (32 hex).
def test_response_carries_a_uuid_v4_trace_id(client):
    response = client.get("/health")

    assert is_otel_trace_id(response.headers[TRACE_ID_HEADER])


# Two requests in a row get two different trace ids.
def test_two_requests_get_different_trace_ids(client):
    first_trace_id = client.get("/health").headers[TRACE_ID_HEADER]
    second_trace_id = client.get("/health").headers[TRACE_ID_HEADER]

    assert first_trace_id != second_trace_id


# If the client sends its own X-Trace-Id, we ignore it and return ours (only once).
def test_client_supplied_trace_id_is_ignored(client):
    response = client.get("/health", headers={TRACE_ID_HEADER: CLIENT_SUPPLIED_TRACE_ID})

    assert response.status_code == 200
    trace_id = response.headers[TRACE_ID_HEADER]
    assert is_otel_trace_id(trace_id)
    assert trace_id != CLIENT_SUPPLIED_TRACE_ID
    assert response.headers.get_list(TRACE_ID_HEADER) == [trace_id]
