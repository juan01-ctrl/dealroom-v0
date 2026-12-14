from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.access_gate import PasswordGate

PASSWORD = "correct-horse-battery-staple"


def make_client(**limits):
    inner = FastAPI()

    @inner.get("/api/ready")
    def ready():
        return {"status": "ready"}

    @inner.get("/api/creators")
    def creators():
        return []

    @inner.post("/api/conversations")
    def start():
        return {"ok": True}

    @inner.get("/")
    def home():
        return {"page": "app"}

    gate = PasswordGate(inner, PASSWORD, **limits)
    return TestClient(gate, base_url="https://testserver")


def sign_in(client, password=PASSWORD, target="/"):
    return client.post("/login", data={"password": password, "next": target}, follow_redirects=False)


def test_everything_but_health_needs_the_password():
    client = make_client()
    assert client.get("/api/ready").status_code == 200
    assert client.get("/api/creators").status_code == 401
    assert client.post("/api/conversations", json={}).status_code == 401
    page = client.get("/creator/lucia")
    assert page.status_code == 401 and 'name="password"' in page.text


def test_wrong_password_is_refused():
    client = make_client()
    response = sign_in(client, "nope")
    assert response.status_code == 401 and "not right" in response.text
    assert client.get("/api/creators").status_code == 401


def test_right_password_sets_a_session_and_redirects_on_site():
    client = make_client()
    response = sign_in(client, target="/creator/lucia")
    assert response.status_code == 303
    assert response.headers["location"] == "/creator/lucia"
    assert "HttpOnly" in response.headers["set-cookie"]
    assert client.get("/api/creators").status_code == 200
    assert client.get("/").json() == {"page": "app"}


def test_redirect_after_login_stays_on_this_site():
    assert sign_in(make_client(), target="//evil.example").headers["location"] == "/"
    assert sign_in(make_client(), target="https://evil.example").headers["location"] == "/"


def test_login_attempts_are_limited():
    client = make_client(logins_per_15_minutes=3)
    for _ in range(3):
        sign_in(client, "nope")
    assert sign_in(client).status_code == 429


def test_writes_are_limited_per_client_and_per_day():
    client = make_client(writes_per_minute=2, writes_per_day=100)
    sign_in(client)
    assert [client.post("/api/conversations", json={}).status_code for _ in range(3)] == [
        200,
        200,
        429,
    ]
    assert client.get("/api/creators").status_code == 200

    daily = make_client(writes_per_minute=100, writes_per_day=1)
    sign_in(daily)
    assert daily.post("/api/conversations", json={}).status_code == 200
    assert daily.post("/api/conversations", json={}).status_code == 429


def test_short_passwords_are_rejected():
    try:
        PasswordGate(FastAPI(), "short")
    except ValueError:
        return
    raise AssertionError("expected a ValueError")
