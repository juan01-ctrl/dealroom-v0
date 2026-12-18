import json
import logging
import os
from collections.abc import AsyncIterator
from datetime import date, datetime
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg import OperationalError
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .approval_policy import DedicatedOffer
from .approvals import Conflict, Missing
from .auth import (
    READ_METHODS,
    conversation_access,
    csrf_valid,
    install_oidc,
    may_make_request,
    require_actor,
)
from .creator_workspace import ActivityItem, InvalidSettings, SettingsUpdate, SettingsView
from .negotiation import ScopedOffer
from .outcomes import Comparison, OutcomeSummary
from .store import ChatStore
from .terms import Terms

logger = logging.getLogger(__name__)
# An idle event stream sends a comment this often, so proxies keep the connection open.
HEARTBEAT_SECONDS = 10.0


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class NewChat(Input):
    creator_id: str = Field(min_length=1, max_length=32)
    brand_name: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class NewMessage(Input):
    message: str = Field(min_length=1, max_length=4000)


class DecisionInput(Input):
    action: Literal["approve", "reject", "instruct"]
    revision: int = Field(gt=0, strict=True)
    instruction: str | None = Field(default=None, min_length=1, max_length=1000)


class PendingApproval(BaseModel):
    id: UUID
    revision: int
    conversation_id: UUID
    brand_name: str
    candidate: DedicatedOffer | ScopedOffer
    source: str
    reasons: list[str]
    created_at: datetime
    expires_at: datetime
    action: Literal["offer", "close"]
    guidance_prompt: str | None


class Creator(BaseModel):
    id: str
    name: str


class Action(BaseModel):
    conversation_id: UUID
    action_id: UUID


class Message(BaseModel):
    id: int
    role: str
    text: str
    kind: Literal["message", "holding", "activity"] = "message"
    created_at: datetime | None = None


class OfferLine(BaseModel):
    code: str
    quantity: int
    amount: str


class QuoteView(BaseModel):
    currency: Literal["USD"]
    lines: list[OfferLine]
    content_subtotal: str
    list_subtotal: str | None = None
    bundle_discount_percentage: str
    paid_usage: str
    exclusivity: str
    total: str
    approval_adjustment: str | None = None
    brand_offer_adjustment: str | None = None
    negotiated_discount: str | None = None
    offer_terms: Terms | None = None


class EvidenceView(BaseModel):
    message_id: int
    text: str


class BrandOfferView(BaseModel):
    first_amount: str | None
    latest_amount: str | None
    product_only: bool


class DealView(BaseModel):
    close_blocker: str | None = None
    policy_stale: bool = False
    comparison: Comparison | None = None
    terms: Terms
    reply_language: Literal["es", "en"] | None = None
    brand: BrandOfferView
    evidence: dict[str, EvidenceView]
    status: Literal["quoted", "awaiting_review", "clarifying", "declined", "withdrawn", "filtered"]
    quote: QuoteView | None
    unresolved: list[str]
    defaults: list[str]
    valid_until: str | None
    offer_id: UUID | None
    revision_id: UUID | None = None
    scope_alternative: QuoteView | None = None
    reschedule_after: date | None = None
    # The creator passed on this product; the brand may still offer another one here.
    rejected_product: dict | None = None
    brief_notes: list[str] | None = None


class InboxView(BaseModel):
    id: UUID
    brand_name: str
    state: str
    amount: str | None
    amount_kind: Literal["agreed", "offer", "brand"] | None = None
    product_only: bool
    score: int
    last_activity_at: datetime | None = None
    # The failed turn the creator can retry from the inbox (audit plan 4.4, R6).
    retry_action_id: UUID | None = None


class AgreementView(BaseModel):
    comparison: Comparison | None = None
    id: UUID
    conversation_id: UUID
    lineage_id: UUID
    parent_agreement_id: UUID | None
    terms: Terms
    amount: str
    currency: Literal["USD"]
    created_at: datetime


class DealOutcome(AgreementView):
    brand_name: str


class OutcomesView(BaseModel):
    summary: OutcomeSummary
    deals: list[DealOutcome]


class ConfirmInput(Input):
    offer_id: UUID


class FirmOfferInput(Input):
    revision_id: UUID


class Snapshot(BaseModel):
    id: UUID
    creator_id: str
    brand_name: str
    messages: list[Message]
    last_event_id: int
    pending_action_id: UUID | None
    failed_action_id: UUID | None
    waiting_for_creator: bool = False
    approval_expires_at: datetime | None = None
    approval_expired: bool = False
    deal: DealView | None = None
    agreement: AgreementView | None = None
    parent_agreement: AgreementView | None = None
    current_agreement_id: UUID | None = None
    current_agreement_conversation_id: UUID | None = None
    active_amendment_conversation_id: UUID | None = None
    confirmable: bool = False
    firm_offer_available: bool = False


def protect_routes(app, store, error):
    @app.get("/auth/me")
    async def identity(request: Request):
        principal = request.state.principal
        return {"role": principal.role, "creator_id": principal.creator_id}

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        path = request.url.path.rstrip("/")
        if path in {"/health", "/ready"}:
            return await call_next(request)

        def limited():
            response = error(429, "rate_limited", "Too many requests. Please try again in a minute.")
            response.headers["Retry-After"] = "60"
            return response

        if not await may_make_request(store, request):
            return limited()
        if path in {"/auth/login", "/auth/callback"}:
            return await call_next(request)
        principal = await require_actor(store, request)
        if principal is None:
            return error(401, "unauthenticated", "Sign in to access Dealroom.")
        if not await may_make_request(store, request, principal):
            return limited()
        read = request.method in READ_METHODS
        if not read and not csrf_valid(request, principal):
            return error(403, "forbidden", "The request could not be authorized.")
        parts = path.strip("/").split("/")
        if parts[0] == "creators" and len(parts) > 1:
            if principal.creator_id != parts[1]:
                return error(404, "not_found", "Resource not found.")
        elif parts[0] == "conversations":
            if len(parts) > 1:
                try:
                    conversation_id = UUID(parts[1])
                except ValueError:
                    return error(404, "not_found", "Resource not found.")
                if not await conversation_access(store, principal, conversation_id):
                    return error(404, "not_found", "Resource not found.")
            if not read and principal.role != "brand":
                return error(403, "forbidden", "This action requires a brand session.")
        request.state.principal = principal
        request.scope["headers"] = [
            (name, value) for name, value in request.scope["headers"] if name != b"x-dealroom-actor"
        ] + [(b"x-dealroom-actor", principal.actor.encode())]
        return await call_next(request)


def register_events(app, store, *, require_auth: bool):
    @app.get("/conversations/{conversation_id}/events")
    async def events(
        request: Request,
        conversation_id: UUID,
        action_id: UUID | None = None,
        after: int = 0,
        last_event_id: int | None = Header(None),
    ):
        cursor = max(after, last_event_id or 0)
        pending = await store.events(conversation_id, cursor)

        async def stream() -> AsyncIterator[str]:
            nonlocal cursor, pending
            sent = monotonic()
            while not await request.is_disconnected():
                if require_auth:
                    principal = await require_actor(store, request)
                    if principal is None or not await conversation_access(
                        store, principal, conversation_id
                    ):
                        return
                for event in pending:
                    cursor = event["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, default=str)}\n\n"
                    if (
                        action_id
                        and str(event["action_id"]) == str(action_id)
                        and event["type"] in {"reply.done", "failed"}
                    ):
                        return
                if pending:
                    sent = monotonic()
                elif monotonic() - sent >= HEARTBEAT_SECONDS:
                    yield ": heartbeat\n\n"
                    sent = monotonic()
                # Woken by the conversation's next event (audit plan 4.2); the timeout is the
                # fallback read and paces the heartbeat.
                with store.watch(str(conversation_id)) as ring:
                    pending = await store.events(conversation_id, cursor)
                    if not pending:
                        await ring.wait(HEARTBEAT_SECONDS)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )


def create_app(store: ChatStore, *, require_auth: bool = False, oidc: dict | None = None) -> FastAPI:
    app = FastAPI(title="Dealroom challenge")

    def error(status: int, code: str, message: str) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content={"error": {"code": code, "message": message, "request_id": str(uuid4())}},
        )

    if require_auth:
        protect_routes(app, store, error)

    @app.exception_handler(Missing)
    async def missing(_request, _error):
        return error(404, "not_found", "Resource not found.")

    @app.exception_handler(Conflict)
    async def conflict(_request, problem):
        return error(409, "conflict", str(problem))

    @app.exception_handler(InvalidSettings)
    async def invalid_settings(_request, problem):
        return error(422, "invalid_settings", str(problem))

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, _error):
        return error(422, "invalid_request", "Check the submitted fields and try again.")

    @app.exception_handler(OperationalError)
    async def database_unavailable(_request, _error):
        return error(503, "unavailable", "The conversation store is temporarily unavailable.")

    @app.exception_handler(StarletteHTTPException)
    async def http_problem(_request, problem):
        codes = {
            404: ("not_found", "Resource not found."),
            405: ("method_not_allowed", "Method not allowed."),
        }
        code, message = codes.get(problem.status_code, ("http_error", str(problem.detail)))
        return error(problem.status_code, code, message)

    @app.exception_handler(Exception)
    async def unexpected(request, problem):
        logger.error("Unhandled error on %s %s", request.method, request.url.path, exc_info=problem)
        return error(500, "internal_error", "Something went wrong. Try again in a moment.")

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/ready")
    async def ready():
        await store.creators()
        return {"status": "ready", "provider": os.getenv("MODEL_PROVIDER", "local")}

    @app.get("/creators", response_model=list[Creator])
    async def creators():
        return await store.creators()

    @app.post("/conversations", status_code=202, response_model=Action)
    async def start(
        request: Request, payload: NewChat, idempotency_key: str = Header(min_length=1, max_length=128)
    ):
        principal = getattr(request.state, "principal", None)
        owner = {"brand_principal_id": principal.id} if principal else {}
        return await store.start(
            payload.creator_id, payload.brand_name, payload.message, idempotency_key, **owner
        )

    @app.get(
        "/conversations/{conversation_id}", response_model=Snapshot, response_model_exclude_unset=True
    )
    async def snapshot(conversation_id: UUID):
        return await store.snapshot(conversation_id)

    @app.post("/conversations/{conversation_id}/messages", status_code=202, response_model=Action)
    async def message(
        conversation_id: UUID,
        payload: NewMessage,
        idempotency_key: str = Header(min_length=1, max_length=128),
    ):
        return await store.add_message(conversation_id, payload.message, idempotency_key)

    @app.post(
        "/conversations/{conversation_id}/actions/{action_id}/retry",
        status_code=202,
        response_model=Action,
    )
    async def retry(
        conversation_id: UUID,
        action_id: UUID,
        idempotency_key: str = Header(min_length=1, max_length=128),
    ):
        return await store.retry(conversation_id, action_id, idempotency_key)

    @app.post("/conversations/{conversation_id}/confirm", status_code=202, response_model=Action)
    async def confirm(
        conversation_id: UUID,
        payload: ConfirmInput,
        x_dealroom_actor: str = Header(min_length=1, max_length=32),
        idempotency_key: str = Header(min_length=1, max_length=128),
    ):
        return await store.agreements.submit(
            conversation_id, payload.offer_id, "confirm", x_dealroom_actor, idempotency_key
        )

    @app.post(
        "/conversations/{conversation_id}/scope-alternative", status_code=202, response_model=Action
    )
    async def request_scope_alternative(
        conversation_id: UUID,
        payload: ConfirmInput,
        x_dealroom_actor: str = Header(min_length=1, max_length=32),
        idempotency_key: str = Header(min_length=1, max_length=128),
    ):
        return await store.request_scope_alternative(
            conversation_id, payload.offer_id, x_dealroom_actor, idempotency_key
        )

    @app.post("/conversations/{conversation_id}/firm-offer", status_code=202, response_model=Action)
    async def firm_offer(
        conversation_id: UUID,
        payload: FirmOfferInput,
        x_dealroom_actor: str = Header(min_length=1, max_length=32),
        idempotency_key: str = Header(min_length=1, max_length=128),
    ):
        return await store.agreements.submit(
            conversation_id, payload.revision_id, "firm_offer", x_dealroom_actor, idempotency_key
        )

    @app.get("/creators/{creator_id}/inbox", response_model=list[InboxView])
    async def inbox(
        creator_id: str,
        filtered: bool = False,
        x_dealroom_actor: str = Header(min_length=1, max_length=32),
    ):
        if creator_id != x_dealroom_actor:
            raise Missing
        return await store.inbox(creator_id, filtered=filtered)

    @app.get("/creators/{creator_id}/settings", response_model=SettingsView)
    async def settings(creator_id: str, x_dealroom_actor: str = Header(min_length=1, max_length=32)):
        return await store.workspace.settings(creator_id, x_dealroom_actor)

    @app.put("/creators/{creator_id}/settings", response_model=SettingsView)
    async def save_settings(
        creator_id: str,
        payload: SettingsUpdate,
        x_dealroom_actor: str = Header(min_length=1, max_length=32),
    ):
        return await store.workspace.save(creator_id, x_dealroom_actor, payload)

    @app.get("/creators/{creator_id}/outcomes", response_model=OutcomesView)
    async def outcomes(creator_id: str, x_dealroom_actor: str = Header(min_length=1, max_length=32)):
        return await store.workspace.outcomes(creator_id, x_dealroom_actor)

    @app.get("/creators/{creator_id}/activity", response_model=list[ActivityItem])
    async def activity(creator_id: str, x_dealroom_actor: str = Header(min_length=1, max_length=32)):
        return await store.workspace.activity(creator_id, x_dealroom_actor)

    @app.get("/creators/{creator_id}/approvals", response_model=list[PendingApproval])
    async def approvals(creator_id: str, x_dealroom_actor: str = Header(min_length=1, max_length=32)):
        if creator_id != x_dealroom_actor:
            raise Missing
        return await store.approvals.pending(creator_id)

    @app.post(
        "/creators/{creator_id}/approvals/{approval_id}/decision", status_code=202, response_model=Action
    )
    async def decision(
        creator_id: str,
        approval_id: UUID,
        payload: DecisionInput,
        x_dealroom_actor: str = Header(min_length=1, max_length=32),
        idempotency_key: str = Header(min_length=1, max_length=128),
    ):
        if (payload.action == "instruct") != (payload.instruction is not None):
            return error(422, "invalid_request", "Provide guidance only when choosing Instruct.")
        return await store.approvals.decide(
            creator_id,
            approval_id,
            payload.revision,
            x_dealroom_actor,
            idempotency_key,
            payload.model_dump(),
        )

    register_events(app, store, require_auth=require_auth)
    if require_auth and oidc is not None:
        install_oidc(app, store, **oidc)
    return app


production = os.getenv("DEALROOM_ENV") == "production"
app = create_app(
    ChatStore(
        os.getenv("DATABASE_URL", "postgresql://localhost/challenge"),
        # Every request and every event-stream read borrows from here (audit plan 4.1, R3).
        pool_size=int(os.getenv("DB_POOL_SIZE", "8")),
        listen=True,
    ),
    require_auth=production,
    oidc={
        name: os.environ.get(f"DEALROOM_OIDC_{name.upper()}", "")
        for name in ("issuer", "client_id", "client_secret", "callback", "state_key")
    }
    if production
    else None,
)
