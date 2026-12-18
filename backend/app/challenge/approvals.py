from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

from psycopg.types.json import Jsonb

from .approval_policy import (
    DedicatedOffer,
    creator_condition,
    creator_fingerprint,
    evaluate_policy,
    fingerprint,
    policy_matches,
    policy_stamps,
    render_offer,
)
from .negotiation import (
    ScopedOffer,
    complete,
    compute_quote,
    cover_questions,
    discounted_quote,
    money,
    policy_result,
    public_amount,
    render_scoped_offer,
    review_reply,
    scoped_guidance,
)
from .sender import greet_sender
from .term_changes import covers_terms
from .voice import Voice


def retired_proposal(
    sheet: dict,
    candidate: ScopedOffer,
    current: dict | None,
    declined: bool = False,
    conditioned: bool = False,
) -> dict:
    """The sheet after the creator rejects one proposal: that proposal, not the conversation.

    The proposal is retired and cannot be accepted, and the brand may come back with other
    terms. Any condition the brand still holds stays on the sheet. ``declined``: the creator
    turned down the product itself, so the request is over. ``conditioned``: the creator did
    not reject it but asked the brand for a change first, so nothing is marked as rejected and
    the sheet remembers which proposal the request is about."""
    conditions = (current or sheet).get("pending_conditions")
    retired = {
        key: value
        for key, value in sheet.items()
        if key not in {"pending_conditions", "pending_question", "review_reasons"}
    } | {
        "status": "declined" if declined else "clarifying",
        "quote": None,
        "valid_until": None,
    }
    proposal = {"terms": candidate.terms.model_dump(mode="json"), "amount": candidate.amount}
    retired |= {"creator_condition" if conditioned else "rejected_offer": proposal}
    if declined:
        # The product is what the creator passed on: another one is still welcome here.
        evidence = ((current or sheet).get("evidence") or {}).get("category") or {}
        retired["rejected_product"] = {
            "category": candidate.terms.category,
            "words": evidence.get("text") if isinstance(evidence, dict) else None,
        }
    if conditions:
        retired["pending_conditions"] = conditions
    return retired


def product_rejected(reasons) -> bool:
    """The proposal was with the creator only because of what the product is. Rejected, it is
    the product they passed on: other terms or a bigger budget would not change that. Held for
    the product and the price too, the rejection may be about the price, so the deal stays open."""
    return list(reasons or ()) == ["category_review"]


def rejection_reply(told: Voice, candidate, final: bool = False) -> str:
    """What the brand hears when the creator rejects: which proposal, never a reason."""
    if final:
        return told.creator_passed_on_product()
    if not isinstance(candidate, ScopedOffer):
        return told.creator_passed()
    amount = public_amount(candidate.terms.model_dump(mode="json"), candidate.amount)
    return told.creator_rejected_proposal(candidate.terms.deliverables, amount)


def parse_candidate(value: dict) -> DedicatedOffer | ScopedOffer:
    if "terms" in value:
        return ScopedOffer.model_validate(value)
    return DedicatedOffer.model_validate(value)


def offer_language(state):
    return (
        state.get("negotiation", {}).get("sheet", {}).get("reply_language")
        or state["interpretation"]["language"]
    )


class Missing(Exception):
    pass


class Conflict(Exception):
    pass


class ApprovalStore:
    def __init__(self, chats):
        self.chats = chats

    async def creator(self, connection, creator_id):
        return await (
            await connection.execute(
                "SELECT id, profile, voice, policy_version FROM challenge_creator WHERE id = %s FOR SHARE",
                (creator_id,),
            )
        ).fetchone()

    async def record(self, connection, approval_id):
        return await (
            await connection.execute(
                """
            SELECT a.*, d.id AS proposal_id, d.terms AS candidate, d.fingerprint, j.id AS job_id,
                   j.sequence AS revision, j.conversation_id, j.state AS job_state,
                   c.creator_id, c.brand_name, m.text AS source
            FROM challenge_approval a
            JOIN challenge_deal_revision d ON d.id=a.id
            JOIN challenge_job j ON j.id=d.job_id
            JOIN challenge_conversation c ON c.id=j.conversation_id
            JOIN challenge_message m ON m.id=d.original_message_id
            WHERE a.id=%s
            """,
                (approval_id,),
            )
        ).fetchone()

    async def pending(self, creator_id):
        async with self.chats.connection() as connection:
            creator = await self.creator(connection, creator_id)
            if not creator:
                raise Missing
            result = await connection.execute(
                """
                SELECT a.id, j.sequence AS revision, c.id AS conversation_id, c.brand_name,
                       d.terms AS candidate, m.text AS source, a.reason_codes AS reasons,
                       a.created_at, a.expires_at, a.action, a.guidance_prompt
                FROM challenge_approval a
                JOIN challenge_deal_revision d ON d.id=a.id
                JOIN challenge_job j ON j.id=d.job_id
                JOIN challenge_conversation c ON c.id=j.conversation_id
                JOIN challenge_message m ON m.id=d.original_message_id
                WHERE c.creator_id=%s AND a.state='pending' AND j.state='waiting'
                  AND a.expires_at > now() AND a.policy_fingerprint = ANY(%s)
                ORDER BY a.created_at, a.id
                """,
                (creator_id, policy_stamps(creator)),
            )
            return await result.fetchall()

    async def reasons(self, connection, candidate, creator, today, conversation_id=None):
        if isinstance(candidate, DedicatedOffer):
            return evaluate_policy(candidate, creator, today)
        if not complete(candidate.terms):
            return None
        reservations = await self.chats.reservations(
            connection, creator["id"], conversation_id=conversation_id
        )
        policy = creator["profile"] | {"reservations": reservations}
        stop, reasons = policy_result(candidate.terms, policy, today, candidate.amount)
        if stop or (candidate.terms.noncash_description and Decimal(candidate.amount) != 0):
            return None
        # Replacement review is contextual, independent of the product taxonomy.
        # Only add a hold from the fingerprinted candidate, never waive a policy reason.
        if "category_review" in candidate.reasons and "category_review" not in reasons:
            reasons.append("category_review")
        return reasons

    async def is_current(self, connection, record, creator, candidate):
        if record is None:
            return False
        if record["action"] == "close":
            proof = await self.chats.agreements.validate_proof(
                connection,
                record["conversation_id"],
                record["job_id"],
                creator,
                candidate,
            )
            if not proof:
                return False
        now = datetime.now(UTC)
        latest = await (
            await connection.execute(
                "SELECT id FROM challenge_negotiation_job WHERE conversation_id=%s ORDER BY sequence DESC LIMIT 1",
                (record["conversation_id"],),
            )
        ).fetchone()
        return (
            latest["id"] == record["job_id"]
            and record["expires_at"] > now
            and policy_matches(record["policy_fingerprint"], creator)
            and record["fingerprint"] == fingerprint(record["candidate"])
            and await self.reasons(connection, candidate, creator, now.date(), record["conversation_id"])
            == record["reason_codes"]
        )

    async def stage(self, action, state):
        approval_id = state["approval_id"]
        candidate = parse_candidate(state["candidate"])
        async with self.chats.connection() as connection:
            creator = await self.chats.agreements.lock_creator(connection, action["creator_id"])
            if not await self.chats.owns_lease(connection, action):
                return
            if state.get("round", 0) == 0:
                await self.chats.supersede_waiting(connection, action)
            now = datetime.now(UTC)
            reasons = await self.reasons(
                connection, candidate, creator, now.date(), action["conversation_id"]
            )
            closing = bool(state.get("closing_proof"))
            proof = (
                await self.chats.agreements.validate_proof(
                    connection,
                    action["conversation_id"],
                    action["id"],
                    creator,
                    candidate,
                )
                if closing
                else None
            )
            if closing and not proof:
                await self.chats.finish_reply(connection, action, self.unavailable(state))
                return
            previous = (
                await self.record(connection, state["previous_approval_id"])
                if state.get("previous_approval_id")
                else None
            )
            if state.get("previous_approval_id") and not (
                previous
                and previous["state"] == "decided"
                and previous["job_id"] == action["id"]
                and await self.is_current(
                    connection, previous, creator, parse_candidate(previous["candidate"])
                )
            ):
                await self.chats.finish_reply(connection, action, self.unavailable(state))
                return
            if not policy_matches(state["policy_fingerprint"], creator) or not reasons:
                await self.chats.finish_reply(connection, action, self.unavailable(state))
                return
            source = await (
                await connection.execute(
                    "SELECT id, text FROM challenge_message WHERE job_id=%s AND role='brand'",
                    (action["id"],),
                )
            ).fetchone()
            terms = candidate.model_dump(mode="json")
            publication = (
                candidate.publication_date
                if isinstance(candidate, DedicatedOffer)
                else candidate.terms.publication_date
            )
            expires = min(
                now + timedelta(days=7),
                datetime.combine(publication + timedelta(days=1), time.min, tzinfo=UTC),
            )
            if proof:
                expires = min(expires, proof["expires_at"])
            await connection.execute(
                """
                UPDATE challenge_approval a SET state='resolved' FROM challenge_deal_revision d
                WHERE d.id=a.id AND d.job_id=%s AND a.state='decided'
                """,
                (action["id"],),
            )
            await connection.execute(
                """
                INSERT INTO challenge_deal_revision (id,job_id,terms,fingerprint,original_message_id)
                VALUES (%s,%s,%s,%s,%s)
                """,
                (approval_id, action["id"], Jsonb(terms), fingerprint(terms), source["id"]),
            )
            await connection.execute(
                """
                INSERT INTO challenge_approval
                  (id,state,reason_codes,policy_fingerprint,action,expires_at,guidance_prompt)
                  VALUES (%s,'pending',%s,%s,%s,%s,%s)
                """,
                (
                    approval_id,
                    reasons,
                    creator_fingerprint(creator),
                    "close" if closing else "offer",
                    expires,
                    state.get("guidance_prompt"),
                ),
            )
            await self.chats.record_frame(
                connection,
                action["conversation_id"],
                action["id"],
                "approval.waiting",
                {"expires_at": expires.isoformat()},
            )
            if state.get("round", 0) == 0:
                if "negotiation" in state:
                    await self.chats.write_sheet(
                        connection,
                        action,
                        state["negotiation"]["sheet"],
                        kind="review",
                        policy_fingerprint=creator_fingerprint(creator),
                    )
                voice = Voice(creator["profile"] | {"id": creator["id"]}, offer_language(state))
                if closing:
                    holding = voice.hold_close()
                else:
                    holding = (state.get("negotiation") or {}).get("reply") or cover_questions(
                        source["text"],
                        voice,
                        review_reply(
                            source["text"], voice, state["candidate"], state.get("previous_deal") or {}
                        ),
                        held=True,
                    )[0]
                    conditions = (
                        (state.get("negotiation") or {}).get("sheet", {}).get("pending_conditions")
                    )
                    if conditions:
                        holding += " " + voice.awaiting_clearance([item["kind"] for item in conditions])
                    holding = greet_sender(holding, source["text"], offer_language(state))
                    obligations = (state.get("negotiation") or {}).get("reply_obligations", [])
                    if not covers_terms(holding, obligations):
                        raise ValueError("Incomplete commercial terms in review message")
                await self.chats.write_reply(connection, action, holding, kind="holding")
            else:
                await self.chats.record_frame(
                    connection, action["conversation_id"], action["id"], "reply.done", {}
                )
            await connection.execute(
                "UPDATE challenge_job SET state='waiting', lease_token=NULL, lease_until=NULL WHERE id=%s",
                (action["id"],),
            )

    async def decide(self, creator_id, approval_id, expected, actor, key, payload):
        if actor != creator_id:
            raise Missing
        scope = f"approval:{creator_id}:{approval_id}"
        async with self.chats.connection() as connection:
            replay = await self.chats.replay(connection, scope, key, payload)
            if replay:
                return replay
            record = await self.record(connection, approval_id)
            if not record or record["creator_id"] != creator_id:
                raise Missing
            creator = await self.chats.agreements.lock_creator(connection, creator_id)
            await self.chats.get_conversation(connection, record["conversation_id"], lock=True)
            record = await self.record(connection, approval_id)
            candidate = parse_candidate(record["candidate"])
            if record["action"] == "close" and payload["action"] == "instruct":
                raise Conflict(
                    "Approve or reject these exact closing terms. A revised package requires a new offer."
                )
            if (
                record["state"] != "pending"
                or record["job_state"] != "waiting"
                or record["revision"] != expected
                or not await self.is_current(connection, record, creator, candidate)
            ):
                raise Conflict("This approval is no longer current. Refresh the decision queue.")
            await connection.execute(
                """
                INSERT INTO challenge_creator_decision (id,approval_id,actor,action,instruction)
                VALUES (%s,%s,%s,%s,%s)
                """,
                (uuid4(), approval_id, actor, payload["action"], payload["instruction"]),
            )
            await connection.execute(
                "UPDATE challenge_approval SET state='decided' WHERE id=%s", (approval_id,)
            )
            await connection.execute(
                "UPDATE challenge_job SET state='queued', attempts=0, available_at=now() WHERE id=%s",
                (record["job_id"],),
            )
            await connection.execute(
                "INSERT INTO challenge_idempotency VALUES (%s,%s,%s,%s)",
                (scope, key, Jsonb(payload), record["job_id"]),
            )
            await self.chats.record_frame(
                connection, record["conversation_id"], record["job_id"], "thinking", {}
            )
            return {"conversation_id": record["conversation_id"], "action_id": record["job_id"]}

    async def decision(self, approval_id):
        async with self.chats.connection() as connection:
            return await (
                await connection.execute(
                    """
                SELECT d.id, d.action, d.instruction FROM challenge_creator_decision d
                JOIN challenge_approval a ON a.id=d.approval_id
                WHERE a.state='decided' AND d.approval_id=%s
                """,
                    (approval_id,),
                )
            ).fetchone()

    async def resolve(self, action, state):
        if state.get("closing_proof"):
            await self.chats.agreements.resolve(action, state)
            return
        approval_id = state["approval_id"]
        candidate = parse_candidate(state["candidate"])
        async with self.chats.connection() as connection:
            creator = await self.chats.agreements.lock_creator(connection, action["creator_id"])
            if not await self.chats.owns_lease(connection, action):
                return
            record = await self.record(connection, approval_id)
            decision = await (
                await connection.execute(
                    "SELECT * FROM challenge_creator_decision WHERE id=%s AND approval_id=%s",
                    (state["decision_id"], approval_id),
                )
            ).fetchone()
            if (
                not record
                or record["state"] != "decided"
                or not decision
                or decision["actor"] != action["creator_id"]
                or record["job_id"] != action["id"]
                or record["fingerprint"] != fingerprint(candidate.model_dump(mode="json"))
                or not await self.is_current(connection, record, creator, candidate)
            ):
                if record and record["job_id"] == action["id"]:
                    await connection.execute(
                        "UPDATE challenge_approval SET state='superseded' WHERE id=%s",
                        (approval_id,),
                    )
                await self.chats.finish_reply(connection, action, self.unavailable(state))
                return
            guided = None
            if (
                isinstance(candidate, ScopedOffer)
                and decision["action"] == "instruct"
                and state.get("guided_offer")
            ):
                reservations = await self.chats.reservations(
                    connection, creator["id"], conversation_id=action["conversation_id"]
                )
                policy = creator["profile"] | {"reservations": reservations}
                guided = scoped_guidance(
                    candidate, decision["instruction"], policy, datetime.now(UTC).date()
                )
                if (
                    not guided
                    or guided.reasons
                    or guided.model_dump(mode="json") != state["guided_offer"]
                ):
                    await self.chats.finish_reply(connection, action, self.unavailable(state))
                    return
            language = offer_language(state)
            publishing = decision["action"] == "approve" or guided is not None
            if publishing:
                candidate = guided or candidate
                if (
                    isinstance(candidate, ScopedOffer)
                    and not candidate.note
                    and state.get("guidance_note")
                ):
                    candidate = candidate.model_copy(update={"note": state["guidance_note"]})
                reply = (
                    render_offer(
                        candidate,
                        language,
                        voice=creator["profile"].get("voice_settings"),
                        policy=creator["profile"] | {"id": creator["id"]},
                    )
                    if isinstance(candidate, DedicatedOffer)
                    else render_scoped_offer(
                        candidate,
                        language,
                        creator["id"],
                        creator["profile"],
                        stage=state["negotiation"]["sheet"]["stage"],
                    )
                )
                if isinstance(candidate, ScopedOffer):
                    # Say whose decision this is: the brand asked for the creator's answer.
                    told = Voice(creator["profile"] | {"id": creator["id"]}, language)
                    asked = (state["negotiation"]["sheet"].get("terms") or {}).get("brand_amount")
                    if decision["action"] == "approve":
                        reply = told.creator_approved() + " " + reply
                    else:
                        reply = told.creator_countered(asked, candidate.amount) + " " + reply
            else:
                # Short lead times, rights or the price can be why: never name a reason the
                # creator did not give ("we can't offer this format" misled brands).
                told = Voice(creator["profile"] | {"id": creator["id"]}, language)
                condition = (
                    creator_condition(decision["instruction"])
                    if decision["action"] == "instruct" and isinstance(candidate, ScopedOffer)
                    else None
                )
                final = decision["action"] == "reject" and product_rejected(record["reason_codes"])
                reply = (
                    told.creator_condition(condition)
                    if condition
                    else rejection_reply(told, candidate, final)
                )
            if isinstance(candidate, ScopedOffer):
                sheet = state["negotiation"]["sheet"]
                if publishing:
                    # A preserved brand turn may have changed the hold since review began.
                    current = await self.chats.previous_deal(connection, action["conversation_id"])
                    conditions = (current or sheet).get("pending_conditions")
                    sheet = dict(sheet)
                    sheet.pop("pending_conditions", None)
                    if conditions:
                        sheet["pending_conditions"] = conditions
                        reply = told.without_price_invitation(reply, candidate.amount)
                        reply += " " + told.awaiting_clearance([item["kind"] for item in conditions])
                    quote = compute_quote(candidate.terms, creator["profile"], sheet["stage"])
                    list_quote = compute_quote(candidate.terms, creator["profile"], 0)
                    approved_amount = Decimal(candidate.amount)
                    if approved_amount < Decimal(list_quote["total"]):
                        quote = discounted_quote(list_quote, approved_amount)
                    else:
                        quote["approval_adjustment"] = money(approved_amount - Decimal(quote["total"]))
                        quote["total"] = candidate.amount
                    quote["offer_terms"] = candidate.terms.model_dump(mode="json")
                    if decision["action"] == "approve":
                        # The creator approved these exact terms at this amount. Closing them
                        # as published needs no second sign-off; see Agreements.standing_approval.
                        quote["creator_approval"] = str(approval_id)
                        quote["approved_reasons"] = list(record["reason_codes"])
                        # What the creator signed off on, kept apart from the offer: later
                        # usage changes are measured against this, not the last quote.
                        quote["approved_terms"] = quote["offer_terms"]
                        quote["approved_total"] = quote["total"]
                    sheet = sheet | {
                        "quote": quote,
                        "status": "quoted",
                        "valid_until": record["expires_at"].isoformat(),
                    }
                else:
                    current = await self.chats.previous_deal(connection, action["conversation_id"])
                    sheet = retired_proposal(
                        sheet, candidate, current, declined=final, conditioned=bool(condition)
                    )
                await self.chats.write_sheet(
                    connection, action, sheet, policy_fingerprint=creator_fingerprint(creator)
                )
            await connection.execute(
                "UPDATE challenge_approval SET state='resolved' WHERE id=%s",
                (approval_id,),
            )
            await self.chats.finish_reply(connection, action, reply)

    @staticmethod
    def unavailable(state):
        if offer_language(state) == "es":
            return "Necesitamos revisar las condiciones antes de compartir una propuesta."
        return "We need to review the terms before sharing a proposal."
