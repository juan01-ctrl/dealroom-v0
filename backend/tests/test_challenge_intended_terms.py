"""Amounts and dates bind to the terms the brand meant (release audit, findings A and B).

A figure someone else suggested, a figure asked about, and a date for a meeting or an email are
not terms. The reader keeps them out of the deal; the brand's own figure and the posting date
stay in.
"""

import pytest
from test_challenge_known_failures import BRIEF, LUCIA, NOW, PUBLICATION, opened, reading, state, turn

from app.challenge import negotiation


@pytest.mark.parametrize(
    "message",
    [
        "Our buyer suggested $900, but we can do $1,200.",
        "My boss suggested $900, but we can do $1,200.",
        "The agency proposed $900, but we can do $1,200.",
        "Sarah from procurement suggested $900; we can do $1,200.",
        "Nuestro comprador sugirió 900, pero podemos hacer 1200.",
        "Our buyer suggested USD 900, but we can do USD 1,200.",
    ],
)
def test_someone_elses_figure_gives_way_to_the_brands_own(message):
    assert state(turn(message))["brand_amount"] == "1200.00"


def test_a_figure_alone_still_reads_as_the_brands_offer():
    assert state(turn("We can do $1,200."))["brand_amount"] == "1200.00"


@pytest.mark.parametrize(
    "message",
    [
        "If we could offer $900, would she accept?",
        "If we can do $900, would that work?",
        "Si pudiéramos ofrecer 900, ¿lo aceptaría?",
    ],
)
def test_a_figure_asked_about_is_not_stored(message):
    opening = state(opened())
    asked = state(turn(message))
    assert asked["brand_amount"] is None
    assert (asked["stage"], asked["highest"]) == (opening["stage"], opening["highest"])


def test_a_figure_asked_about_does_not_move_the_next_counter():
    first = opened()
    asked = negotiation.negotiate(
        "If we could offer $900, would she accept?",
        2,
        LUCIA,
        NOW,
        previous=first["sheet"],
        last_reply=first["reply"],
        model_reading=reading("If we could offer $900, would she accept?", act="other"),
    )
    direct = negotiation.negotiate(
        "We can do 1,000.", 3, LUCIA, NOW, previous=asked["sheet"], last_reply=asked["reply"]
    )
    baseline = turn("We can do 1,000.")
    assert state(direct)["stage"] == state(baseline)["stage"]


@pytest.mark.parametrize(
    "message",
    [
        "Our meeting is tomorrow.",
        "I'll email you tomorrow.",
        "La reunión es mañana.",
        "We have a call next Friday.",
    ],
)
def test_a_date_for_something_else_leaves_the_posting_date(message):
    assert state(turn(message))["publication_date"] == PUBLICATION


@pytest.mark.parametrize(
    "message",
    [
        "Can we post it next Friday instead?",
        "Let's publish in 3 weeks.",
        "¿Podemos publicar el viernes que viene?",
    ],
)
def test_a_posting_date_still_moves(message):
    assert state(turn(message))["publication_date"] != PUBLICATION


def test_a_bare_date_answers_when_the_date_was_asked():
    asked = negotiation.negotiate(BRIEF.replace(" on 2027-02-07", ""), 1, LUCIA, NOW)
    assert "publication_date" in (asked["sheet"].get("last_asked") or ())
    answered = negotiation.negotiate(
        "Next Friday.", 2, LUCIA, NOW, previous=asked["sheet"], last_reply=asked["reply"]
    )
    assert answered["sheet"]["terms"].get("publication_date")


@pytest.mark.parametrize(
    ("message", "words"),
    [
        ("How big is her Instagram audience? Also, what is the status of order 48213?", "48213"),
        ("Can you check order 48213 for me?", "48213"),
        ("¿Me dicen el estado del pedido 48213?", "48213"),
    ],
)
def test_an_order_lookup_is_acknowledged_without_a_status(message, words):
    reply = turn(message)["reply"]
    assert words in reply
    assert not any(word in reply.lower() for word in ("shipped", "delivered", "enviado", "entregado"))


def test_an_order_number_is_never_a_price():
    assert state(turn("Can you check order 48213 for me?"))["brand_amount"] is None
