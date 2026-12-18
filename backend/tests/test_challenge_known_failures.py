"""Four readings that moved money or terms on their own (plan: intent resolution v2, C1).

A grammar match is only evidence when the clause around it commits to it: a negated "final
offer" is not firmness, a figure inside a hypothetical question is not an offer, a figure the
brand attributes to someone else gives way to the brand's own figure, and a date the brand will
confirm later is not a new publication date. Each case runs with no reading, a malformed
reading, a silent reading and a misleading one, and checks the persisted sheet, not the reply.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation
from app.challenge.reader import validate_read

LUCIA = PROFILES["lucia"]
BRIEF = (
    "We're a fitness apparel brand. One Instagram Reel in Spanish on 2027-02-07, "
    "organic, no exclusivity, net 30."
)
PUBLICATION = "2027-02-07"


def opened():
    return negotiation.negotiate(BRIEF, 1, LUCIA, NOW)


def turn(message, reading=None):
    first = opened()
    return negotiation.negotiate(
        message,
        2,
        LUCIA,
        NOW,
        previous=first["sheet"],
        last_reply=first["reply"],
        model_reading=reading,
    )


def state(outcome):
    sheet = outcome["sheet"]
    terms = sheet.get("terms") or {}
    return {
        "status": sheet["status"],
        "brand_amount": terms.get("brand_amount"),
        "publication_date": str(terms.get("publication_date")),
        "total": (sheet.get("quote") or {}).get("total"),
        "stage": sheet.get("stage") or 0,
        "highest": sheet.get("highest_brand_amount"),
        "anchor": sheet.get("concession_anchor"),
        "final_countered": bool(sheet.get("final_countered")),
        "pending": sheet.get("pending_question"),
        "review": sheet.get("review_reasons") or [],
        "accept": bool(outcome.get("accept")),
    }


def reading(message, **raw):
    language = "es" if any(mark in message for mark in "¿ñáéíóú") else "en"
    return validate_read(
        {"act": raw.pop("act", "counter"), "intent": "business", "language": language} | raw,
        message,
        LUCIA["rates"],
        today=NOW.date(),
    )


def conditions(message, misleading):
    """No reading, a malformed one (code drops it whole), a silent one, and a misleading one."""
    return {
        "none": None,
        "malformed": validate_read({}, message, LUCIA["rates"], today=NOW.date()),
        "silent": reading(message, act="other"),
        "misleading": reading(message, **misleading),
    }


def each_condition(message, misleading):
    return pytest.mark.parametrize(
        "condition", list(conditions(message, misleading)), ids=list(conditions(message, misleading))
    )


# --- 1. A negated "final offer" is a plain offer -------------------------------------------

NEGATED_FINAL = [
    "We can do 1,000. This is not our final offer.",
    "We can do 1,000. That isn't our final number.",
    "We can do 1,000. It's not the best we can do.",
]


@pytest.mark.parametrize("message", NEGATED_FINAL)
def test_negated_final_offer_is_a_plain_offer(message):
    plain = state(turn("We can do 1,000."))
    outcome = state(turn(message))
    assert not negotiation.is_firm_offer(message)
    assert outcome == plain
    assert outcome["total"] == "1125.00" and not outcome["final_countered"]


@pytest.mark.parametrize(
    "message",
    [
        "This is not our final offer.",
        "Esta no es nuestra oferta final.",
        "No es nuestro tope, podemos hablarlo.",
    ],
)
def test_a_negated_final_offer_is_not_firm(message):
    assert not negotiation.is_firm_offer(message)


@pytest.mark.parametrize(
    "message",
    [
        "1,000 is our final offer.",
        "No, 1,000 is our final offer.",
        "We can't go higher, final offer at 1,000.",
        "Not a dollar more, that's our final offer.",
        "1.000 es nuestra oferta final.",
        "We are not moving from 1,000.",
    ],
)
def test_a_final_offer_is_still_firm(message):
    assert negotiation.is_firm_offer(message)


def test_a_stated_final_offer_still_gets_the_final_counter():
    outcome = state(turn("1,000 is our final offer."))
    assert outcome["total"] == "1100.00" and outcome["final_countered"]


# --- 2. A figure inside a hypothetical question is not an offer ----------------------------

HYPOTHETICAL = {
    "Si fueran 900, ¿lo aceptaría?": {"budget": {"amount": 900, "quote": "900", "kind": "offer"}},
    "If we said $900 was final, would she accept?": {
        "budget": {"amount": 900, "quote": "$900", "kind": "offer"}
    },
    "Hypothetically, if it were 900, would she take it?": {
        "budget": {"amount": 900, "quote": "900", "kind": "offer"}
    },
}


@pytest.mark.parametrize("message", list(HYPOTHETICAL))
@pytest.mark.parametrize("condition", ["none", "malformed", "silent", "misleading"])
def test_hypothetical_figure_is_not_an_offer(message, condition):
    outcome = state(turn(message, conditions(message, HYPOTHETICAL[message])[condition]))
    assert outcome["brand_amount"] is None
    assert outcome["total"] == "1200.00"
    assert outcome["stage"] == 0
    assert outcome["highest"] is None and outcome["anchor"] is None
    assert not outcome["final_countered"] and not outcome["accept"]
    assert outcome["publication_date"] == PUBLICATION


def test_hypothetical_final_is_not_firm():
    assert not negotiation.is_firm_offer("If we said $900 was final, would she accept?")


@pytest.mark.parametrize(
    "message",
    ["Si fueran 900 lo cerramos hoy.", "Would 900 work?", "Can you ask her if $900 would work?"],
)
def test_a_proposed_figure_is_still_an_offer(message):
    outcome = state(turn(message))
    assert outcome["brand_amount"] == "900.00"
    assert outcome["total"] == "1200.00"
    assert not outcome["final_countered"] and not outcome["accept"]


# --- 3. A figure attributed to someone else gives way to the brand's own ------------------

REPORTED = {
    "My boss suggested $900, but we can do $1,200.": "$1,200",
    "Mi jefe sugirió 900, pero podemos llegar a 1.200.": "1.200",
}


@pytest.mark.parametrize("message", list(REPORTED))
@pytest.mark.parametrize("condition", ["none", "malformed", "silent", "misleading", "correct"])
def test_reported_figure_does_not_override_own_figure(message, condition):
    readings = conditions(
        message, {"budget": {"amount": 900, "quote": message.split(",")[0], "kind": "offer"}}
    ) | {
        "correct": reading(message, budget={"amount": 1200, "quote": REPORTED[message], "kind": "offer"})
    }
    outcome = state(turn(message, readings[condition]))
    assert outcome["brand_amount"] == "1200.00"
    assert outcome["highest"] == "1200.00"
    assert outcome["total"] == "1200.00"
    assert outcome["anchor"] is None and not outcome["final_countered"]


@pytest.mark.parametrize(
    ("message", "amount", "total"),
    [
        ("We previously offered $900. We can now do $1,100.", "1100.00", "1150.00"),
        ("No son 900, podemos llegar a 1.200.", "1200.00", "1200.00"),
    ],
)
def test_a_corrected_figure_keeps_the_latest_one(message, amount, total):
    outcome = state(turn(message))
    assert (outcome["brand_amount"], outcome["total"]) == (amount, total)


# --- 4. A date the brand will confirm later is not the publication date -------------------

CONFIRM_LATER = [
    "Tomorrow I'll confirm whether we can publish next month.",
    "We'll let you know tomorrow if we can publish next week.",
    "Mañana te confirmo si podemos publicar el mes que viene.",
]


@pytest.mark.parametrize("message", CONFIRM_LATER)
@pytest.mark.parametrize("condition", ["none", "malformed", "silent", "misleading"])
def test_confirmation_date_is_not_publication_date(message, condition):
    misleading = {
        "act": "info",
        "publication_date": {"year": 2026, "month": 12, "day": 3, "quote": message},
    }
    outcome = state(turn(message, conditions(message, misleading)[condition]))
    assert outcome["publication_date"] == PUBLICATION
    assert outcome["review"] == []
    assert outcome["total"] == "1200.00" and outcome["brand_amount"] is None


@pytest.mark.parametrize(
    ("message", "publication"),
    [
        ("Can we move the publication to 2027-03-10?", "2027-03-10"),
        ("I'll confirm the budget tomorrow, but we want to publish on 2027-03-10.", "2027-03-10"),
        ("I'll let you know if the budget works. We want to publish on 2027-03-10.", "2027-03-10"),
    ],
)
def test_a_stated_publication_date_still_moves(message, publication):
    assert state(turn(message))["publication_date"] == publication


# --- Cases that are already right: kept as guards -------------------------------------------


@pytest.mark.parametrize(
    "message", ["We don't want to cancel.", "No queremos cancelar, solamente cambiar la fecha."]
)
def test_not_cancelling_keeps_the_offer(message):
    outcome = state(turn(message))
    assert outcome["status"] == "quoted" and outcome["total"] == "1200.00"
    assert outcome["publication_date"] == PUBLICATION


def test_a_reported_figure_alone_still_reads_as_the_brands_figure():
    # "She said 1,300 is fine": with no figure of its own, the brand is putting 1,300 forward.
    message = "She said 1,300 for both is fine."
    read = reading(message, budget={"amount": 1300, "quote": "1,300", "kind": "offer"})
    assert read is not None and read.brand_amount == "1300.00"
