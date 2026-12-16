from conftest import isolated_store
from fastapi.testclient import TestClient

from app.challenge.api import create_app


def test_production_fails_closed_without_identity():
    with (
        isolated_store("access_") as (store, _),
        TestClient(create_app(store, require_auth=True)) as client,
    ):
        result = client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"})
        assert result.status_code == 401


def test_resource_isolation():
    import asyncio
    from uuid import UUID, uuid4

    from app.challenge.auth import SESSION_COOKIE, digest

    owner, outsider, creator = uuid4(), uuid4(), uuid4()
    owner_token, outsider_token, creator_token, csrf = "A" * 43, "B" * 43, "C" * 43, "csrf"

    async def provision(store):
        async with store.connection() as db:
            for principal, role, creator_id, token in (
                (owner, "brand", None, owner_token),
                (outsider, "brand", None, outsider_token),
                (creator, "creator", "lucia", creator_token),
            ):
                await db.execute(
                    "INSERT INTO challenge_principal VALUES (%s, 'issuer', %s, %s, %s)",
                    (principal, str(principal), role, creator_id),
                )
                await db.execute(
                    "INSERT INTO challenge_session VALUES (%s, %s, %s, now() + interval '1 hour')",
                    (digest(token), principal, digest(csrf)),
                )

    with isolated_store("owners_") as (store, _):
        asyncio.run(provision(store))
        app = create_app(store, require_auth=True)
        with TestClient(app, base_url="https://testserver") as client:
            client.cookies.set(SESSION_COOKIE, owner_token)
            headers = {"Idempotency-Key": "start-1", "X-CSRF-Token": csrf}
            payload = {"creator_id": "lucia", "brand_name": "Brand", "message": "Interested in a Reel"}
            assert (
                client.post(
                    "/conversations", json=payload, headers={"Idempotency-Key": "start-1"}
                ).status_code
                == 403
            )
            response = client.post("/conversations", json=payload, headers=headers)
            assert response.status_code == 202, response.text
            chat = response.json()["conversation_id"]
            assert asyncio.run(store.claim()) is None
            assert asyncio.run(store.claim(authenticated=True))["conversation_id"] == UUID(chat)
            assert client.get(f"/conversations/{chat}").status_code == 200
            client.cookies.set(SESSION_COOKIE, outsider_token)
            assert client.get(f"/conversations/{chat}").status_code == 404
            assert client.get(f"/conversations/{chat}/events").status_code == 404
            assert (
                client.post(
                    f"/conversations/{chat}/messages", headers=headers, json={"message": "Hello"}
                ).status_code
                == 404
            )
            second = client.post("/conversations", json=payload, headers=headers)
            assert second.status_code == 202
            assert second.json()["conversation_id"] != chat
            client.cookies.set(SESSION_COOKIE, creator_token)
            assert client.get("/auth/me").json() == {"role": "creator", "creator_id": "lucia"}
            assert (
                client.get(
                    "/creators/lucia/approvals", headers={"X-Dealroom-Actor": "tomas"}
                ).status_code
                == 200
            )
            assert (
                client.get(
                    "/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/conversations/{chat}/messages", headers=headers, json={"message": "Hello"}
                ).status_code
                == 403
            )


def test_rate_limit_returns_retry_after(monkeypatch):
    from app.challenge import auth

    monkeypatch.setattr(auth, "IP_REQUESTS_PER_MINUTE", 1)
    with (
        isolated_store("auth_rate_") as (store, _),
        TestClient(create_app(store, require_auth=True)) as client,
    ):
        assert client.get("/creators").status_code == 401
        limited = client.get("/creators")
        assert limited.status_code == 429
        assert 1 <= int(limited.headers["Retry-After"]) <= 60
