"""Reading gaps: what the brand said is kept even when it was said in words, or only in part.

- A duration written in words, digits or months survives validation, in both languages.
- A reading code cannot confirm is asked back as a confirmation; only a yes puts it on the sheet.
- A format named without a count is remembered; with a budget, the count is the most the
  budget covers at the standard rate, and that quote goes through pricing like any other.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_challenge_qualification import NOW, PROFILES
from test_conversation_closing import brief

from app.challenge import negotiation
from app.challenge.reader import ReadUsage, valid_usage
from app.challenge.terms import Deliverable, Terms

EN_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
EN_TENS = {
    2: "twenty",
    3: "thirty",
    4: "forty",
    5: "fifty",
    6: "sixty",
    7: "seventy",
    8: "eighty",
    9: "ninety",
}
ES_UNITS = [
    "cero",
    "un",
    "dos",
    "tres",
    "cuatro",
    "cinco",
    "seis",
    "siete",
    "ocho",
    "nueve",
    "diez",
    "once",
    "doce",
    "trece",
    "catorce",
    "quince",
    "dieciséis",
    "diecisiete",
    "dieciocho",
    "diecinueve",
    "veinte",
    "veintiún",
    "veintidós",
    "veintitrés",
    "veinticuatro",
    "veinticinco",
    "veintiséis",
    "veintisiete",
    "veintiocho",
    "veintinueve",
]
ES_TENS = {
    3: "treinta",
    4: "cuarenta",
    5: "cincuenta",
    6: "sesenta",
    7: "setenta",
    8: "ochenta",
    9: "noventa",
}


def english(n):
    if n >= 100:
        return "one hundred" + (f" {english(n - 100)}" if n > 100 else "")
    if n < 20:
        return EN_UNITS[n]
    tens, unit = divmod(n, 10)
    return EN_TENS[tens] + (f"-{EN_UNITS[unit]}" if unit else "")


def spanish(n):
    """Spanish before a noun: "un", "veintiún", "treinta y un"."""
    if n >= 100:
        return "cien" if n == 100 else f"ciento {spanish(n - 100)}"
    if n < 30:
        return ES_UNITS[n]
    tens, unit = divmod(n, 10)
    return ES_TENS[tens] + (f" y {ES_UNITS[unit]}" if unit else "")


def durations(days):
    yield f"{days} days of ads"
    yield f"{english(days)} {'day' if days == 1 else 'days'} of paid usage"
    if days > 1:
        yield f"{spanish(days)} días de pauta"
    if days % 30 == 0:
        months = days // 30
        yield f"{english(months)} {'month' if months == 1 else 'months'} of ads"
        yield f"{spanish(months)} {'mes' if months == 1 else 'meses'} de pauta"


@pytest.mark.parametrize("days", range(1, 181))
def test_a_duration_in_words_digits_or_months_survives_validation(days):
    for quote in durations(days):
        assert valid_usage(ReadUsage(days=days, quote=quote), quote) == days, quote


def quoted(conversation):
    chat = conversation()
    chat.say(brief())
    assert chat.snapshot["deal"]["quote"]["total"] == "1200.00"
    return chat


def usage_reading(message, days):
    return {"act": "change", "paid_usage": {"days": days, "quote": message.rstrip(".?!")}}


def test_a_spoken_duration_is_applied_without_asking(conversation):
    chat = quoted(conversation)
    message = "We'd like sixty days of ads on it."
    reply = chat.say(message, reading=usage_reading(message, 60))
    assert "Just to confirm" not in reply
    assert chat.state["terms"]["paid_usage_days"] == 60


@pytest.mark.parametrize(("answer", "days"), [("Yes.", 90), ("Correct", 90), ("No, 30 days.", 30)])
def test_a_reading_code_cannot_confirm_is_asked_back_and_applied_only_on_the_answer(
    conversation, answer, days
):
    chat = quoted(conversation)
    message = "We'd like to run it as an ad for the whole summer."
    reply = chat.say(message, reading=usage_reading(message, 90))
    assert "Just to confirm: 90 days of paid usage, right?" in reply
    assert not chat.state["terms"]["paid_usage_days"]
    assert not chat.notes
    chat.say(answer)
    assert chat.state["terms"]["paid_usage_days"] == days
    assert chat.snapshot["deal"]["quote"]["total"] != "1200.00"
    assert not chat.snapshot.get("agreement")


@pytest.mark.parametrize(
    "opening",
    [
        "Hi, we're a tech accessories brand.",
        "We sell laptop sleeves and cables.",
        "Somos una marca de accesorios tecnológicos.",
    ],
)
def test_a_tech_accessories_brand_is_read_in_the_first_message(opening):
    outcome = negotiation.negotiate(
        f"{opening} One Instagram Reel in English on 2027-02-07, organic.", 1, PROFILES["lucia"], NOW
    )
    assert outcome["sheet"]["terms"]["category"] == "consumer_electronics"


DAY = (NOW.date() + timedelta(days=45)).isoformat()


def cases():
    for creator, profile in PROFILES.items():
        for code in profile["rates"]:
            rate = Decimal(str(negotiation.rate_for(profile, code)[0]))
            for budget in (rate / 2, rate, rate * Decimal("2.5"), rate * 3, rate * 7):
                yield creator, code, budget.quantize(Decimal(1))


@pytest.mark.parametrize(("creator", "code", "budget"), list(cases()))
def test_the_count_for_a_budget_is_the_most_that_fits_at_the_standard_rate(creator, code, budget):
    policy = PROFILES[creator]
    terms = Terms(content_language="es")

    def standard(n):
        scope = terms.model_copy(update={"deliverables": [Deliverable(code=code, quantity=n)]})
        return Decimal(negotiation.compute_quote(scope, policy, 0)["total"])

    count, quote = negotiation.units_for_budget(terms, code, policy, budget)
    assert Decimal(quote["total"]) == standard(count)
    if standard(1) <= budget:
        assert standard(count) <= budget < standard(count + 1)
    else:
        assert count == 1


@pytest.mark.parametrize("budget", [400, 900, 2_000, 2_700, 6_300])
def test_a_budget_and_shorts_without_a_count_quote_what_the_budget_covers(budget):
    policy = PROFILES["tomas"]
    outcome = negotiation.negotiate(
        f"We sell skincare. We'd like some YouTube Shorts in Spanish on {DAY}, organic. "
        f"Our budget is USD {budget:,}.",
        1,
        policy,
        NOW,
    )
    lines = outcome["sheet"]["terms"]["deliverables"]
    assert [line["code"] for line in lines] == ["youtube_short"]
    expected, _ = negotiation.units_for_budget(
        Terms.model_validate(outcome["sheet"]["terms"]), "youtube_short", policy, Decimal(budget)
    )
    assert lines[0]["quantity"] == expected
    assert "covers" in outcome["reply"] or "doesn't cover" in outcome["reply"]
    quote = outcome["sheet"].get("quote")
    assert quote
    offered = Terms.model_validate(quote["offer_terms"])
    assert Decimal(quote["total"]) >= negotiation.floor_total(offered, policy)


def test_a_format_without_a_count_is_remembered_on_the_next_turn(conversation):
    chat = conversation(creator="tomas")
    day = (datetime.now(UTC).date() + timedelta(days=45)).isoformat()
    chat.say(f"We sell skincare. We'd like some YouTube Shorts in Spanish on {day}, organic.")
    reply = chat.say("Not sure yet.")
    assert "Each YouTube Short is USD 900" in reply
    assert "how many" in reply
    assert "formats are" not in reply


def test_how_many_a_budget_buys_is_answered_by_the_quote(conversation):
    chat = conversation(creator="tomas")
    day = (datetime.now(UTC).date() + timedelta(days=45)).isoformat()
    chat.say(f"We sell skincare. We'd like some YouTube Shorts in Spanish on {day}, organic.")
    reply = chat.say("Our budget is USD 2,000. How many can we get for that?")
    assert "covers" in reply, reply
    assert chat.snapshot["deal"]["quote"]
    assert not chat.notes
