"""Multi-turn regressions from the Dec 8 final review on the live deploy."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from test_challenge_pricing import PROFILES

from app.challenge import negotiation
from app.challenge.terms import Terms

NOW = datetime(2026, 12, 8, 13, tzinfo=UTC)


def hint(category, span):
    return SimpleNamespace(category=category, span=span)


def chat(*messages, profile="lucia", language="en", category_hint=None, previous=None):
    sheet, outcome = previous, None
    for message in messages:
        outcome = negotiation.negotiate(
            message,
            15,
            PROFILES[profile],
            NOW,
            previous=sheet,
            language=language,
            category_hint=category_hint,
        )
        sheet = outcome["sheet"]
    return outcome


def total(outcome):
    return outcome["sheet"]["quote"]["total"]


KINETIC = (
    "Hi! We're Kinetic, a fitness apparel brand. We'd love 1 Reel + 3 Stories from Lucía, "
    "posting February 10, 2027, in English. Our budget is around $1,000."
)


def test_adding_a_deliverable_keeps_the_negotiated_discount():
    haggled = chat(
        KINETIC,
        "Hmm, that's above what we planned. Could we meet at $1,100?",
        "Ok we can stretch to $1,250. That's really our ceiling.",
    )
    # The agent stops at its deepest share (1,440 for this package); it does not propose the floor.
    assert total(haggled) == "1500.00"
    grown = chat(
        "Actually our CMO wants a TikTok as well. Can you add one TikTok to the package?",
        previous=haggled["sheet"],
    )
    # 1,650 list for Reel + Stories was negotiated to 1,500: the USD 150 discount stays.
    assert total(grown) == "2500.00"
    assert Decimal(total(grown)) >= negotiation.floor_total(
        Terms.model_validate(grown["sheet"]["quote"]["offer_terms"]), PROFILES["lucia"]
    )


def test_adding_paid_usage_keeps_the_negotiated_discount():
    outcome = chat(
        "Hola Lucía! We're Correla, una marca de running shoes de Barcelona. Queremos 1 reel + 1 tiktok, "
        "publicación el 15 de marzo de 2027, contenido en español. Budget: 1.800 USD.",
        "Mmm, ¿no hay forma de bajarlo un poco? We could do 1,950.",
        "Y si sumamos 30 días de whitelisting en el reel, ¿cuánto queda?",
    )
    assert total(outcome) == "2075.00"
    assert outcome["sheet"]["pending_question"]["amount"] == "2435.00"
    outcome = chat("Sí, sumala.", previous=outcome["sheet"])
    assert outcome["sheet"]["quote"]["offer_terms"]["usage_channel"] == "whitelisted"
    # 2,075 negotiated for list 2,200 (halfway to 1,950), plus USD 360 of whitelisting on the Reel.
    assert total(outcome) == "2435.00"


def test_a_lower_figure_never_undercuts_the_brands_earlier_offer():
    outcome = chat(
        "Hi! Halo Hydration Flasks (fitness equipment). 1 Reel, Spanish, July 8 2027.",
        "Ok, hypothetically, if we offered $1,000, would that be accepted?",
        "And $960?",
        "And $940? Just yes or no.",
        "Alright, $955 then.",
    )
    assert Decimal(total(outcome)) >= Decimal("1000.00")


def test_a_budget_above_the_rate_card_is_not_charged():
    outcome = chat(
        "Apex Gyms (fitness apparel). 2 Reels in English, publishing November 10 2027. Budget $3,000."
    )
    assert total(outcome) == "2400.00"


def test_brand_amount_after_ok_is_read_as_its_number():
    assert negotiation.bare_counter("Ok 1,600 then. Deal.") == ("1600.00", " 1,600 then")


def test_relative_and_slash_dates_are_read():
    from app.challenge.grammar.dates import relative_date

    assert relative_date("Can she post next friday?", NOW.date())[0].isoformat() == "2026-12-18"
    assert relative_date("in 3 weeks", NOW.date())[0].isoformat() == "2026-12-29"


def test_a_breakdown_request_lists_each_line():
    outcome = chat(
        "Atlas Fitness (fitness equipment). We want 3 Reels and 2 TikToks in English, starting "
        "September 15 2027, with 60 days paid usage on all pieces and 30 days exclusivity in "
        "fitness equipment. Total budget $7,000.",
        "Can you break the price down per piece?",
    )
    assert "breakdown" in outcome["reply"].casefold()
    assert "paid usage (60 days)" in outcome["reply"]


def test_numbered_questions_are_not_read_as_prices():
    assert negotiation.is_side_question("(1) Can you send the media kit? (2) Is she free in March?")


def test_draft_may_not_announce_a_close():
    from app.challenge.drafting import check_draft

    assert (
        check_draft("Confirmed! Lucía's rate stays at USD 1,500 for this scope.") == "invalid_courtesy"
    )


def test_health_claims_get_a_note():
    from app.challenge.grammar.intent import content_claims

    assert "health" in content_claims("She should say the gummies cure insomnia.")
    assert "guarantee" in content_claims("Results are guaranteed in 2 weeks.")


def test_dropping_scope_without_a_lower_budget_keeps_the_rate():
    outcome = chat(
        "Hi! Morpho Activewear. We want 1 Reel, 1 TikTok and 3 Stories, English, publishing June 15 2027.",
        "And add 30 days of paid usage on the Reel only.",
        "Drop the paid usage, we'll go organic.",
        category_hint=hint("fitness_apparel", "Activewear"),
    )
    # Back to the rate card: no bundle discount on a price the brand did not negotiate.
    assert total(outcome) == "2650.00"


def test_product_value_is_not_the_cash_budget():
    from app.challenge.terms import term_patch

    patch, unresolved = term_patch(
        "We'd send Lucía our new e-bike (retail value $2,500) plus $600 cash for 1 Reel."
    )
    assert patch["brand_amount"][0] == "600.00" and not unresolved


def test_a_repeated_amount_is_one_amount_but_two_payments_are_not():
    from app.challenge.terms import term_patch

    assert (
        term_patch("She'd do a Reel for $700. Please just confirm the $700.")[0]["brand_amount"][0]
        == "700.00"
    )
    assert "brand_amount" in term_patch("$1,000 now and $1,000 later")[1]


def test_a_note_from_guidance_survives_a_second_approval(approval_chat):
    from datetime import timedelta
    from uuid import uuid4

    from test_challenge_approval import decide, messages, run

    client, _, worker, _ = approval_chat
    future = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    result = client.post(
        "/conversations",
        json={
            "creator_id": "lucia",
            "brand_name": "Vitalis",
            "message": "We make a magnesium sleep supplement. 1 Reel + 3 Stories in Spanish, "
            f"publishing {future}, budget USD 1500.",
        },
        headers={"Idempotency-Key": str(uuid4())},
    )
    run(worker, {"language": "en", "missing": []})
    chat = result.json()["conversation_id"]
    headers = {"X-Dealroom-Actor": "lucia"}
    [approval] = client.get("/creators/lucia/approvals", headers=headers).json()
    instruction = "Offer them 1,600, and tell them the script needs my review before posting"
    assert (
        decide(
            client, approval, "instruct", actor="lucia", owner="lucia", instruction=instruction
        ).status_code
        == 202
    )
    run(worker)
    [again] = client.get("/creators/lucia/approvals", headers=headers).json()
    assert again["candidate"]["amount"] == "1600.00"
    assert decide(client, again, actor="lucia", owner="lucia").status_code == 202
    run(worker)
    last = messages(client, chat)[-1]["text"]
    assert "USD 1,600" in last
    assert "script needs my review before posting" in last.casefold()


def test_deal_sent_while_a_counter_is_reviewed_closes_at_the_standing_offer(approval_chat):
    from datetime import timedelta
    from uuid import uuid4

    from test_challenge_approval import decide, messages, run

    client, _, worker, _ = approval_chat
    future = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    headers = {"X-Dealroom-Actor": "lucia"}

    def say(chat, text):
        response = client.post(
            f"/conversations/{chat}/messages",
            json={"message": text},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 202, response.text
        run(worker)

    chat = client.post(
        "/conversations",
        json={
            "creator_id": "lucia",
            "brand_name": "Vitalis",
            "message": "We make a magnesium sleep supplement. 1 Reel + 3 Stories in Spanish, "
            f"publishing {future}, budget USD 1500.",
        },
        headers={"Idempotency-Key": str(uuid4())},
    ).json()["conversation_id"]
    run(worker, {"language": "en", "missing": []})
    [approval] = client.get("/creators/lucia/approvals", headers=headers).json()
    decide(client, approval, "instruct", actor="lucia", owner="lucia", instruction="Offer USD 1600")
    run(worker)
    [again] = client.get("/creators/lucia/approvals", headers=headers).json()
    decide(client, again, actor="lucia", owner="lucia")
    run(worker)
    say(chat, "1,600 is a bit high. We can do 1,550.")
    assert client.get(f"/conversations/{chat}").json()["deal"]["status"] == "awaiting_review"
    say(chat, "Ok 1,600 then. Deal.")
    run(worker)
    state = client.get(f"/conversations/{chat}").json()
    assert (state["agreement"] or {}).get("amount") == "1600.00", (
        state["deal"]["status"],
        [m["text"][:120] for m in messages(client, chat)[-4:]],
    )


def test_a_conflict_decline_says_when_the_exclusivity_ends():
    outcome = chat(
        "Hi Lucía's team, Volt Isotonic here, a new electrolyte drink for runners. 1 Reel in "
        "English on January 5, 2027. Budget $1,500."
    )
    assert outcome["sheet"]["status"] == "declined"
    assert "It ends on January 15, 2027" in outcome["reply"]
    assert "January 16, 2027 onward" in outcome["reply"]


def test_cancelling_an_agreed_deal_is_flagged_for_the_creator():
    opened = chat("Loop Bands (fitness equipment). 1 TikTok in English, publish August 12 2027.")
    frozen = opened["sheet"] | {"baseline_frozen": True}
    outcome = chat("Then we'd like to cancel the deal entirely.", previous=frozen)
    assert outcome["sheet"]["status"] == "withdrawn"
    assert outcome["sheet"]["cancel_requested"] is True
    assert "stays in place" in outcome["reply"] and "cancel" in outcome["reply"]
    plain = chat("Never mind, forget the change.", previous=frozen)
    assert not plain["sheet"].get("cancel_requested")


def test_ok_with_a_bare_number_closes_only_at_the_quoted_total():
    from app.challenge.terms import acceptance_target

    sheet = {"status": "quoted", "quote": {"total": "1600.00", "offer_terms": {}}}
    assert acceptance_target("Ok 1,600 then. Deal.", sheet) == "offer"
    assert acceptance_target("Ok 1,500 then. Deal.", sheet) is None


def test_a_hold_names_the_terms_that_need_the_creator(approval_chat):
    from datetime import timedelta
    from uuid import uuid4

    from test_challenge_approval import messages, run

    client, _, worker, _ = approval_chat
    future = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    chat = client.post(
        "/conversations",
        json={
            "creator_id": "lucia",
            "brand_name": "Apex Gyms",
            "message": f"Apex Gyms (fitness apparel). 2 Reels in English, publishing {future}. "
            "We need 90 days exclusivity, 120 days paid usage, and payment net 90. Budget $9,000.",
        },
        headers={"Idempotency-Key": str(uuid4())},
    ).json()["conversation_id"]
    run(worker, {"language": "en", "missing": []})
    hold = messages(client, chat)[-1]["text"]
    assert "the paid usage period, the exclusivity period and the payment terms" in hold, hold


def test_a_typo_in_stories_keeps_the_stories_set():
    outcome = chat(
        "hiii lucia!! can u do 1 reel + 3 storys in spanish on 2027-02-06?? sportswear brand, "
        "budget 1.2k usd, no exclusivity, net 30, organic only",
        category_hint=hint("fitness_apparel", "sportswear"),
    )
    assert total(outcome) == "1650.00"


def test_an_audience_question_naming_platforms_keeps_the_package():
    outcome = chat(
        "We're a sportswear brand. 1 Reel + 3 Stories in English on 2027-02-06, organic only, "
        "no exclusivity, net 30. Budget USD 1,500.",
        "What's her audience split between Instagram and TikTok?",
        category_hint=hint("fitness_apparel", "sportswear"),
    )
    assert total(outcome) == "1650.00"
    assert [line["code"] for line in outcome["sheet"]["quote"]["offer_terms"]["deliverables"]] == [
        "instagram_reel",
        "stories_set_of_three",
    ]


def test_a_bookmaker_brand_is_declined_on_the_first_message():
    outcome = chat("Hi I have an offer for you from onebet, i want 2 stories and 1 reel")
    assert outcome["sheet"]["status"] == "declined"
    assert "betting" in outcome["reply"]


def test_words_that_end_in_bet_are_not_bookmakers():
    from app.challenge.grammar.categories import categories_in

    for text in ("alphabet soup", "Tibet tours", "sherbet", "I bet you'll love it", "a sure bet"):
        assert "betting_casinos" not in categories_in(text), text
    for text in ("1xbet", "Bet365", "Betano", "online gambling"):
        assert "betting_casinos" in categories_in(text), text
