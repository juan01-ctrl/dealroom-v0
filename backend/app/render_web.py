"""Single-origin entry point for hosted deploys (Render).

Locally, nginx serves the built frontend and proxies /api to the API. On Render the
API serves both, so the browser keeps one origin and the event stream needs no proxy.
"""

import os
from pathlib import Path

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from app.access_gate import PasswordGate
from app.challenge.api import app as api

STATIC_DIR = Path(os.getenv("STATIC_DIR", "/app/static"))


class SinglePageApp(StaticFiles):
    """Serves index.html for unknown paths so client-side routes survive a reload."""

    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            return await super().get_response("index.html", scope)


site = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
site.mount("/api", api)
site.mount("/", SinglePageApp(directory=STATIC_DIR, html=True), name="web")

# Fails closed: a hosted deploy without APP_PASSWORD does not start.
if password := os.getenv("APP_PASSWORD"):
    app = PasswordGate(
        site,
        password,
        writes_per_minute=int(os.getenv("WRITES_PER_MINUTE", "30")),
        writes_per_day=int(os.getenv("WRITES_PER_DAY", "500")),
    )
elif os.getenv("ALLOW_OPEN_ACCESS") == "1":
    app = site
else:
    raise RuntimeError("Set APP_PASSWORD, or ALLOW_OPEN_ACCESS=1 to run without a password")
