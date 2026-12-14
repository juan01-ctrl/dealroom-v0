from datetime import UTC, datetime

import pytest
from test_challenge_pricing import PROFILES

from app.challenge import negotiation
from app.challenge.grammar.intent import rights_transfer

NOW = datetime(2026, 12, 2, tzinfo=UTC)
BRIEF = (
    "We sell activewear. One Instagram Reel in English on 2026-12-28, organic only, "
    "no exclusivity, net 30. Budget USD 1,200."
)


@pytest.mark.parametrize(
    ("ask", "kinds"),
    [
        ("We need full ownership of the content.", ["ownership"]),
        ("We'd want a perpetual buyout of the video.", ["buyout", "perpetual"]),
        ("And the right to sublicense it to our retail partners.", ["sublicensing"]),
        ("Necesitamos la cesión de derechos a perpetuidad.", ["ownership", "perpetual"]),
        ("Organic only, please.", []),
    ],
)
def test_rights_no_rate_card_prices_are_recognised(ask, kinds):
    assert rights_transfer(ask) == kinds


def test_an_ownership_ask_gets_an_explicit_answer_not_a_silent_quote():
    outcome = negotiation.negotiate(
        BRIEF + " We need full ownership and the right to sublicense it to retailers.",
        1,
        PROFILES["lucia"],
        NOW,
        language="en",
    )
    assert outcome["sheet"]["status"] == "quoted"
    assert outcome["sheet"]["quote"]["offer_terms"]["paid_usage_days"] == 0
    assert outcome["sheet"]["rights_not_offered"] == ["ownership", "sublicensing"]
    assert "doesn't include ownership" in outcome["reply"]
    assert outcome["reply"].endswith(negotiation.Voice(PROFILES["lucia"], "en").closing())
    # Its own paragraph, so the quote above it is not one block of text.
    quote, note = outcome["reply"].split("\n\n")
    assert "USD" in quote and note.startswith("One note on rights")


def test_the_note_is_said_once_and_the_request_is_remembered():
    first = negotiation.negotiate(BRIEF + " Perpetual rights, please.", 1, PROFILES["lucia"], NOW)
    later = negotiation.negotiate(
        "We can do USD 1,300.", 2, PROFILES["lucia"], NOW, previous=first["sheet"]
    )
    assert "rights" not in later["reply"]
    assert later["sheet"]["rights_not_offered"] == ["perpetual"]


def test_a_brief_without_a_rights_ask_keeps_its_shape():
    outcome = negotiation.negotiate(BRIEF, 1, PROFILES["lucia"], NOW)
    assert "rights_not_offered" not in outcome["sheet"]
