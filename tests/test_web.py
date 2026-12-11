from fastapi.testclient import TestClient

from starforged.web import app


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}


def test_index_serves_development_skeleton():
    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<h1>Starforged development skeleton</h1>" in response.text
    assert 'role="status"' in response.text
    assert 'fetch("/health"' in response.text
