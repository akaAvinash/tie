from fastapi.testclient import TestClient

from backend.app import app


def test_health_reports_process_status():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["cache-control"] == "no-store"


def test_bootstrap_page_has_expected_security_headers():
    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Technical Intelligence Engine" in response.text
    assert response.headers["content-type"].startswith("text/html")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_only_contract_and_bootstrap_routes_are_exposed():
    assert {route.path for route in app.routes} == {
        "/", "/health", "/assets", "/api/v1/snapshot", "/api/v1/signals",
        "/api/v1/signals/{id}/feedback",
    }
    with TestClient(app) as client:
        assert client.post("/health").status_code == 405
        assert client.post("/orders").status_code == 404
        assert client.post("/api/v1/orders").status_code == 404
