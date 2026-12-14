"""Each reply answers the brand's message before asking for anything (DECISIONS: replies follow
the brand). Cases come from a live Lucía conversation that went wrong after PR 59."""

from test_challenge_qualification import decide


def chat(*messages, profile="lucia"):
    sheet, replies = None, []
    for message in messages:
        outcome = decide(message, profile, previous=sheet) if sheet else decide(message, profile)
        sheet = outcome["sheet"]
        replies.append(outcome)
    return replies


def test_a_bare_greeting_gets_a_hello_and_the_formats_not_a_form():
    (outcome,) = chat("hi")
    reply = outcome["reply"]
    assert reply.startswith("Hi!")
    assert "What do you have in mind?" in reply
    assert "TikTok video" in reply
    assert "category" not in reply and "publication date" not in reply


def test_spanish_greeting_is_answered_in_spanish():
    (outcome,) = chat("Hola Lucía!")
    assert outcome["reply"].startswith("¡Hola!")
    assert "¿Qué tienen en mente?" in outcome["reply"]


def test_answering_other_fields_never_sends_an_unnamed_product_to_the_creator():
    outcomes = chat(
        "hi",
        "Oh, i need 2 tiktok videos",
        "it is for the next week",
        "in spanish please",
        "ok dic 11 2026",
    )
    for outcome in outcomes:
        assert outcome["sheet"]["status"] == "clarifying"
        assert outcome["sheet"]["terms"]["category"] is None
    assert outcomes[2]["reply"].startswith("Got it, next week.")
    assert outcomes[-1]["reply"] == "Could you confirm the product category?"


def test_the_category_answer_then_quotes():
    *_, quoted = chat("hi", "2 tiktok videos in Spanish for Dec 11 2026", "It's a protein bar")
    assert quoted["sheet"]["status"] == "quoted"


def test_why_is_a_question_not_a_category_answer():
    *_, why = chat(
        "2 tiktok videos in Spanish for Dec 11 2026",
        "ok",
        "why?",
    )
    assert why["sheet"]["status"] == "clarifying"
    assert why["sheet"]["terms"]["category"] is None
    assert "depend on these details" in why["reply"]
    assert "noted" not in why["reply"]


def test_why_during_a_hold_gives_the_reason_once():
    held, repeat, why = chat(
        "We make pickleball paddles. 2 tiktok videos in Spanish for Dec 11 2026, organic, net 30.",
        "Any news?",
        "why?",
    )
    assert held["sheet"]["status"] == "awaiting_review"
    assert "Let me check" not in repeat["reply"]
    assert "looks at every new product" in why["reply"]
    assert "Let me check" not in why["reply"] and "other question" not in why["reply"]


def test_why_after_a_quote_points_to_the_rate_card():
    *_, why = chat("2 tiktok videos in Spanish for Dec 11 2026. It's a protein bar.", "why?")
    assert "rate card" in why["reply"]
    assert "noted" not in why["reply"]
