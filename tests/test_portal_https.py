from fastapi.testclient import TestClient

from peeki.config import Settings
from peeki.server import create_app


def test_public_http_redirects_but_local_http_and_forwarded_https_work():
    app = create_app(Settings(database_url="", anthropic_key="", portal_password="test-password"))
    with TestClient(app, base_url="http://peeki.tech", follow_redirects=False) as client:
        response = client.get("/api/events?test=1")
        assert response.status_code == 307
        assert response.headers["location"] == "https://peeki.tech/api/events?test=1"
        response = client.get("/api/session", headers={"x-forwarded-proto": "https"})
        assert response.status_code == 200
        assert response.json()["authenticated"] is False
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/session").status_code == 200


def test_https_login_cookie_is_secure_and_authenticates():
    app = create_app(Settings(database_url="", anthropic_key="", portal_password="test-password"))
    with TestClient(app, base_url="https://peeki.tech") as client:
        response = client.post("/api/session", json={"password": "test-password"})
        assert "Secure" in response.headers["set-cookie"]
        assert "HttpOnly" in response.headers["set-cookie"]
        assert client.get("/api/session").json()["authenticated"] is True
