from api.core.trace_id_middleware import TRACE_ID_HEADER


# GET /health answers 200 {"status": "ok"} with no Authorization header.
def test_health_returns_ok_without_authorization(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "Authorization" not in response.request.headers
    assert TRACE_ID_HEADER in response.headers
