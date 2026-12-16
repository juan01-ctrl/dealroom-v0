"""Opaque Dealroom sessions and resource ownership."""

import hashlib
import re
import secrets
from dataclasses import dataclass
from uuid import UUID

from fastapi import Request

SESSION_COOKIE = "__Host-dealroom-session"
CSRF_COOKIE = "__Host-dealroom-csrf"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class Principal:
    id: UUID
    role: str
    creator_id: str | None
    csrf_hash: str

    @property
    def actor(self) -> str:
        return self.creator_id or "brand"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def require_actor(store, request: Request) -> Principal | None:
    token = request.cookies.get(SESSION_COOKIE)
    if token is None or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    async with store.connection() as connection:
        row = await (
            await connection.execute(
                """
            SELECT p.id, p.role, p.creator_id, s.csrf_hash
            FROM challenge_session s JOIN challenge_principal p ON p.id = s.principal_id
            WHERE s.token_hash = %s AND s.expires_at > now()
            """,
                (digest(token),),
            )
        ).fetchone()
    return Principal(**row) if row else None


def csrf_valid(request: Request, principal: Principal) -> bool:
    token = request.headers.get("x-csrf-token")
    return bool(token and secrets.compare_digest(digest(token), principal.csrf_hash))


async def conversation_access(store, principal: Principal, conversation_id: UUID) -> bool:
    async with store.connection() as connection:
        row = await (
            await connection.execute(
                "SELECT creator_id, brand_principal_id FROM challenge_conversation WHERE id = %s",
                (conversation_id,),
            )
        ).fetchone()
    return bool(
        row
        and (
            row["brand_principal_id"] == principal.id
            if principal.role == "brand"
            else row["creator_id"] == principal.creator_id
        )
    )


def install_oidc(
    app, store, *, issuer: str, client_id: str, client_secret: str, callback: str, state_key: str
):
    """Exchange an OIDC code and issue a session for a provisioned subject."""
    from urllib.parse import urlsplit

    from authlib.integrations.base_client import OAuthError
    from authlib.integrations.starlette_client import OAuth
    from starlette.middleware.sessions import SessionMiddleware
    from starlette.responses import JSONResponse, RedirectResponse

    if (
        urlsplit(issuer).scheme != "https"
        or urlsplit(callback).scheme != "https"
        or not client_id
        or not client_secret
        or len(state_key) < 32
    ):
        raise ValueError("Dealroom production requires HTTPS OIDC settings and a strong state key")

    oauth = OAuth()
    oauth.register(
        "dealroom",
        client_id=client_id,
        client_secret=client_secret,
        server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid", "code_challenge_method": "S256"},
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=state_key,
        session_cookie="__Host-dealroom-oidc",
        max_age=300,
        https_only=True,
        same_site="lax",
    )

    @app.get("/auth/login")
    async def login(request: Request):
        request.session.clear()
        return await oauth.dealroom.authorize_redirect(request, callback)

    @app.get("/auth/callback")
    async def complete_login(request: Request):
        try:
            token = await oauth.dealroom.authorize_access_token(request)
        except OAuthError:
            return JSONResponse({"error": "Sign-in could not be completed."}, status_code=401)
        finally:
            request.session.clear()
        claims = token.get("userinfo") or {}
        issuer_claim, subject = claims.get("iss"), claims.get("sub")
        if issuer_claim != issuer or not subject or not token.get("id_token"):
            return JSONResponse({"error": "Sign-in could not be verified."}, status_code=401)
        session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        async with store.connection() as db:
            person = await (
                await db.execute(
                    "SELECT id FROM challenge_principal WHERE issuer = %s AND subject = %s",
                    (issuer, subject),
                )
            ).fetchone()
            if person is None:
                return JSONResponse({"error": "This account has no Dealroom access."}, status_code=403)
            await db.execute(
                """
                INSERT INTO challenge_session (token_hash, principal_id, csrf_hash, expires_at)
                VALUES (%s, %s, %s, now() + interval '8 hours')
                """,
                (digest(session), person["id"], digest(csrf)),
            )
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            SESSION_COOKIE, session, max_age=28800, secure=True, httponly=True, samesite="lax"
        )
        response.set_cookie(CSRF_COOKIE, csrf, max_age=28800, secure=True, samesite="lax")
        return response

    @app.post("/auth/logout")
    async def logout(request: Request):
        async with store.connection() as db:
            await db.execute(
                "DELETE FROM challenge_session WHERE token_hash = %s",
                (digest(request.cookies[SESSION_COOKIE]),),
            )
        response = JSONResponse({"signed_out": True})
        response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax")
        response.delete_cookie(CSRF_COOKIE, secure=True, samesite="lax")
        return response


IP_REQUESTS_PER_MINUTE = 300
PRINCIPAL_REQUESTS_PER_MINUTE = 120


async def may_make_request(store, request: Request, principal: Principal | None = None) -> bool:
    """Use a shared minute bucket so a worker restart cannot reset the limit."""
    if principal is None:
        # Peer addresses are supplied by the ASGI server. Do not take arbitrary identity headers.
        scope = "ip:" + digest(request.client.host if request.client else "unknown")
        limit = IP_REQUESTS_PER_MINUTE
    else:
        scope = f"principal:{principal.id}"
        limit = PRINCIPAL_REQUESTS_PER_MINUTE
    async with store.connection() as db:
        row = await (
            await db.execute(
                """
                INSERT INTO challenge_access_limit (scope, window_start, requests)
                VALUES (%s, date_trunc('minute', statement_timestamp()), 1)
                ON CONFLICT (scope) DO UPDATE SET
                    window_start = excluded.window_start,
                    requests = CASE
                        WHEN challenge_access_limit.window_start = excluded.window_start
                        THEN challenge_access_limit.requests + 1 ELSE 1 END
                WHERE challenge_access_limit.window_start < excluded.window_start
                   OR challenge_access_limit.requests < %s
                RETURNING requests
                """,
                (scope, limit),
            )
        ).fetchone()
    return row is not None
