"""Small units behind the conversation-quality fixes: guidance prices and the replies' wording."""

import pytest

from app.challenge.approval_policy import guidance_prices
from app.challenge.voice import Voice


@pytest.mark.parametrize(
    ("instruction", "prices"),
    [
        ("Offer 1500 or 1800", ["1500.00", "1800.00"]),
        # "hasta" ends in "a" but is not the preposition: both figures are the creator's.
        ("Ofrecé 1500 o hasta 1200", ["1500.00", "1200.00"]),
        ("Offer 1,500 net 30", ["1500.00"]),
        ("Ofrecé 1500 a 30 días", ["1500.00"]),
    ],
)
def test_guidance_prices_reads_every_price_and_skips_terms(instruction, prices):
    assert guidance_prices(instruction) == prices


LUCIA = {"id": "lucia", "name": "Lucía"}


def test_a_spanish_status_reply_names_who_owes_the_sign_off_grammatically():
    reply = Voice(LUCIA, "es").clearance_status(["legal"])
    assert "su área legal" in reply
    assert "aprobación legales" not in reply


def test_a_budget_above_the_current_total_is_not_called_below_the_rate():
    voice = Voice(LUCIA, "en")
    reply = voice.price_feedback("lower", "900.00", amendment=False, budget="1000.00")
    assert "below" not in reply
