import logging

from api.core.trace_id_middleware import TRACE_ID_HEADER
from tests.api.conftest import EXPLODING_PATH, LEAKY_EXCEPTION_MESSAGE, VALIDATED_PATH

# --- CONSTANTS ----------------------------------------------------------------

CLIENT_SECRET_INPUT = "client-sent-secret-value"
LEAK_MARKERS = ["secret", "/app/", "Traceback", "RuntimeError"]


# --- HELPERS ------------------------------------------------------------------


# Checks the trace_id in the error body matches the X-Trace-Id header.
def assert_trace_id_matches_header(response):
    assert response.json()["trace_id"] == response.headers[TRACE_ID_HEADER]


# --- TESTS --------------------------------------------------------------------


# An unknown route answers 404 with our error JSON instead of FastAPI's default.
def test_unknown_route_returns_not_found_envelope(client):
    response = client.get("/no-existe")

    assert response.status_code == 404
    assert response.json()["error"] == {"code": "NOT_FOUND", "message": "Resource not found"}
    assert_trace_id_matches_header(response)


# Using the wrong HTTP method (POST /health) answers 405 with our error JSON.
def test_wrong_method_returns_method_not_allowed_envelope(client):
    response = client.post("/health")

    assert response.status_code == 405
    expected_error = {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed"}
    assert response.json()["error"] == expected_error
    assert_trace_id_matches_header(response)


# A body missing a required field answers 422 and says which field is wrong.
def test_missing_field_returns_validation_error_with_field_paths(client):
    response = client.post(VALIDATED_PATH, json={})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"] == [{"field": "body.text", "message": "Field required"}]
    assert_trace_id_matches_header(response)


# A 422 never echoes back what the client sent.
def test_validation_error_never_echoes_client_input(client):
    response = client.post(VALIDATED_PATH, json={"text": {"nested": CLIENT_SECRET_INPUT}})

    assert response.status_code == 422
    assert CLIENT_SECRET_INPUT not in response.text
    for detail in response.json()["error"]["details"]:
        assert set(detail) == {"field", "message"}


# A crash answers a generic 500 with no secret, path, stack or exception name.
def test_unhandled_exception_returns_generic_internal_error(client):
    response = client.get(EXPLODING_PATH)

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "Internal server error"},
        "trace_id": response.headers[TRACE_ID_HEADER],
    }
    for marker in LEAK_MARKERS:
        assert marker not in response.text


# A crash is logged on the server with its trace id and the real error.
def test_unhandled_exception_is_logged_with_its_trace_id(client, caplog):
    with caplog.at_level(logging.ERROR):
        response = client.get(EXPLODING_PATH)

    trace_id = response.headers[TRACE_ID_HEADER]
    logged_crashes = [record for record in caplog.records if record.exc_info]
    assert any(
        trace_id in record.getMessage() and LEAKY_EXCEPTION_MESSAGE in str(record.exc_info[1])
        for record in logged_crashes
    )
