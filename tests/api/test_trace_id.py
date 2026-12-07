from uuid import UUID

from api.core.trace_id_middleware import TRACE_ID_HEADER

# --- CONSTANTS ----------------------------------------------------------------

UUID_V4 = 4
CLIENT_SUPPLIED_TRACE_ID = "00000000-0000-4000-8000-000000000000"


# --- HELPERS ------------------------------------------------------------------


# True if the text is a standard UUID version 4.
def is_uuid_v4(value: str) -> bool:
    parsed = UUID(value)
    return parsed.version == UUID_V4 and str(parsed) == value


# --- TESTS --------------------------------------------------------------------


# Every response carries an X-Trace-Id header that is a valid UUID v4.
def test_response_carries_a_uuid_v4_trace_id(client):
    response = client.get("/health")

    assert is_uuid_v4(response.headers[TRACE_ID_HEADER])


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
    assert is_uuid_v4(trace_id)
    assert trace_id != CLIENT_SUPPLIED_TRACE_ID
    assert response.headers.get_list(TRACE_ID_HEADER) == [trace_id]
