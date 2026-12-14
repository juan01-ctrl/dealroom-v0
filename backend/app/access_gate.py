"""Password gate and write limits for the hosted demo.

The hosted app has no accounts, and every brand message can spend model credits. This
ASGI middleware puts one shared password in front of every page and API route, and caps
how many writes (the requests that can start model work) go through per client and per day.
Local Docker Compose does not use it.
"""

import hashlib
import hmac
import json
import time
import uuid
from collections import deque
from html import escape
from urllib.parse import parse_qs

COOKIE = "dealroom_access"
SESSION_SECONDS = 30 * 24 * 3600
OPEN_PATHS = {"/api/ready"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

LOGIN_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dealroom</title>
<style>
  body {{ font-family: system-ui, sans-serif; display: grid; place-items: center;
         min-height: 100vh; margin: 0; background: #f6f6f4; color: #1d1d1b; }}
  form {{ background: #fff; padding: 2rem; border-radius: 12px; width: min(320px, 90vw);
          box-shadow: 0 1px 3px rgb(0 0 0 / 0.12); display: grid; gap: 0.75rem; }}
  h1 {{ font-size: 1.25rem; margin: 0; }}
  input, button {{ font: inherit; padding: 0.6rem 0.75rem; border-radius: 8px; }}
  input {{ border: 1px solid #ccc; }}
  button {{ border: 0; background: #1d1d1b; color: #fff; cursor: pointer; }}
  p {{ margin: 0; color: #b3261e; font-size: 0.9rem; }}
</style>
</head>
<body>
<form method="post" action="/login">
  <h1>Dealroom</h1>
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
  <input type="hidden" name="next" value="{next}">
  {error}
  <button type="submit">Enter</button>
</form>
</body>
</html>
"""


class SlidingWindow:
    def __init__(self, limit, seconds):
        self.limit, self.seconds = limit, seconds
        self.hits = {}

    def allow(self, key, now):
        hits = self.hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.seconds:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True


class PasswordGate:
    def __init__(
        self,
        app,
        password,
        *,
        writes_per_minute=30,
        writes_per_day=500,
        logins_per_15_minutes=10,
        clock=time.monotonic,
    ):
        if len(password) < 16:
            raise ValueError("APP_PASSWORD must be at least 16 characters")
        self.app = app
        self.password = password.encode()
        self.token = hmac.new(self.password, b"dealroom-session-v1", hashlib.sha256).hexdigest()
        self.client_writes = SlidingWindow(writes_per_minute, 60)
        self.daily_writes = SlidingWindow(writes_per_day, 24 * 3600)
        self.logins = SlidingWindow(logins_per_15_minutes, 15 * 60)
        self.clock = clock

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        if path in OPEN_PATHS:
            return await self.app(scope, receive, send)
        if path == "/login":
            if method == "POST":
                return await self.login(scope, receive, send)
            return await self.page(send, scope, error=False, status=200)
        if not self.signed_in(scope):
            if path.startswith("/api/"):
                return await problem(send, 401, "unauthorized", "Sign in again to continue.")
            return await self.page(send, scope, error=False)
        if method in WRITE_METHODS and path.startswith("/api/"):
            now = self.clock()
            if not self.client_writes.allow(client(scope), now):
                return await problem(send, 429, "rate_limited", "Too many messages. Wait a minute.")
            if not self.daily_writes.allow("all", now):
                return await problem(
                    send, 429, "rate_limited", "The demo reached its daily limit. Try tomorrow."
                )
        return await self.app(scope, receive, send)

    def signed_in(self, scope):
        for name, value in scope.get("headers", []):
            if name != b"cookie":
                continue
            for part in value.decode("latin-1").split(";"):
                key, _, token = part.strip().partition("=")
                if key == COOKIE and hmac.compare_digest(token, self.token):
                    return True
        return False

    async def login(self, scope, receive, send):
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if len(body) > 4096:
                return await problem(send, 413, "too_large", "Request too large.")
            if not message.get("more_body"):
                break
        form = parse_qs(body.decode("utf-8", "replace"))
        given = form.get("password", [""])[0].encode()
        target = safe_next(form.get("next", ["/"])[0])
        if not self.logins.allow(client(scope), self.clock()):
            return await problem(send, 429, "rate_limited", "Too many attempts. Wait 15 minutes.")
        if not hmac.compare_digest(
            hashlib.sha256(given).digest(), hashlib.sha256(self.password).digest()
        ):
            return await self.page(send, scope, error=True, status=401, target=target)
        cookie = (
            f"{COOKIE}={self.token}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; Secure; SameSite=Lax"
        )
        await send(
            {
                "type": "http.response.start",
                "status": 303,
                "headers": [
                    (b"location", target.encode()),
                    (b"set-cookie", cookie.encode()),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    async def page(self, send, scope, *, error, status=401, target=None):
        if target is None:
            query = scope.get("query_string", b"").decode("latin-1")
            target = safe_next(scope["path"] + (f"?{query}" if query else ""))
        if target == "/login":
            target = "/"
        message = "<p role='alert'>That password is not right.</p>" if error else ""
        html = LOGIN_PAGE.format(next=escape(target, quote=True), error=message).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"text/html; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": html})


def safe_next(target):
    """Keeps the post-login redirect on this site."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def client(scope):
    headers = dict(scope.get("headers", []))
    for name in (b"true-client-ip", b"x-forwarded-for"):
        if value := headers.get(name):
            return value.decode("latin-1").split(",")[-1].strip()
    return (scope.get("client") or ("unknown",))[0]


async def problem(send, status, code, message):
    body = json.dumps(
        {"error": {"code": code, "message": message, "request_id": str(uuid.uuid4())}}
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")],
        }
    )
    await send({"type": "http.response.body", "body": body})
