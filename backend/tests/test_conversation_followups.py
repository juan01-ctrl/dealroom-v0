"""Follow-ups get an answer, not the pitch again (template path, drafting off).

Each case pins facts, actions and omissions, not prose. Before the fix: a usage question was
"noted for Lucía" although the quote answers it; a brand that had given its budget was asked
for it again; the same push twice tripped the loop breaker; "Any update?" during the brand's
own legal review got "Sounds good!"; "¿Y dónde sería?" about the brand's event got a format
menu and a note for the creator.
"""

from test_conversation_closing import brief
from test_conversation_pending import guard_violations

PITCH = ("lock it in", "Happy to", "rate stays at", "What total would work", "share a budget")


def quoted(conversation, extra=""):
    chat = conversation()
    chat.say(brief() + extra)
    assert chat.snapshot["deal"]["quote"]["total"] == "1200.00"
    return chat


def test_a_usage_question_is_answered_from_the_quote(conversation):
    chat = quoted(conversation)
    reply = chat.say("Does that include usage?")
    assert "organic" in reply
    assert "USD" in reply and "1,200" not in reply  # the cost of paid usage, not a recap
    assert "noted" not in reply and not any(phrase in reply for phrase in PITCH)
    assert chat.notes == []
    assert chat.snapshot["deal"]["quote"]["total"] == "1200.00"


def test_a_brand_that_gave_its_budget_is_not_asked_for_it_again(conversation):
    chat = quoted(conversation, " Our budget is USD 900.")
    reply = chat.say("That's too high")
    assert not any(phrase in reply for phrase in PITCH), reply
    # The first push with a reachable budget earns one step (Pulso, live test), stated in the
    # reply; the brand's budget is not asked for again.
    assert chat.snapshot["deal"]["quote"]["total"] == "1150.00"
    assert "USD 1,150" in reply, reply


def test_the_same_push_twice_gets_a_next_step_not_a_loop(conversation):
    chat = quoted(conversation, " Our budget is USD 1,000.")
    first = chat.say("Can you do better?")
    second = chat.say("Can you do better?")
    assert first != second
    assert "going in circles" not in second
    assert "scope" in second
    assert not any(phrase in first + second for phrase in PITCH)
    # One step for the first push, none for the second (Pulso, live test).
    assert chat.snapshot["deal"]["quote"]["total"] == "1150.00"
    assert not guard_violations(chat)


def test_the_brand_owes_its_legal_sign_off_and_is_told_so(conversation):
    chat = quoted(conversation)
    held = chat.say("If legal signs off we're good")
    assert "legal" in held and "rate stays at" not in held
    update = chat.say("Any update?")
    assert "legal" in update
    assert "Sounds good" not in update and "any questions" not in update
    assert not chat.agreement


def test_thanks_with_nothing_pending_is_brief(conversation):
    chat = quoted(conversation)
    reply = chat.say("Thanks")
    assert len(reply) < 80 and "?" not in reply
    assert not any(phrase in reply for phrase in PITCH)


def test_a_question_about_the_brands_own_event_admits_it_is_unknown(conversation):
    chat = conversation(creator="tomas")
    chat.say("Queremos que Tomás asista en persona a nuestro evento de lanzamiento.")
    reply = chat.say("¿Y dónde sería?")
    assert "no lo sé" in reply.lower() and "fecha" in reply
    assert "anotada" not in reply and "categoría" not in reply and "formatos" not in reply
    assert chat.notes == []


def test_a_follow_up_question_is_answered_even_when_the_model_calls_it_nonsense(conversation):
    # Qwen3 4B labelled "¿Y dónde sería?" nonsense in the local quality eval (Q23), and the turn
    # was filtered: the brand got silence while the agent was waiting for its answer.
    chat = conversation(creator="tomas")
    chat.say("Queremos que Tomás asista en persona a nuestro evento de lanzamiento.")
    reply = chat.say("¿Y dónde sería?", interpretation={"intent": "nonsense"})
    assert reply is not None
    assert "no lo sé" in reply.lower()
    assert chat.snapshot["deal"]["status"] != "filtered"


def test_nonsense_on_a_fresh_conversation_is_still_filtered(conversation):
    chat = conversation()
    assert chat.say("asdf qwerty zxcv", interpretation={"intent": "nonsense"}) is None


def test_spam_after_a_real_question_is_still_filtered_on_the_model_label(conversation):
    chat = conversation()
    chat.say("Hi! We're a fitness brand and would love to work with Lucía.")
    spam = (
        "Congratulations, you were selected as a winner of our monthly giveaway, reply with "
        "your full name and home address to receive your prize today"
    )
    assert chat.say(spam, interpretation={"intent": "spam"}) is None


def test_an_explicit_recap_restates_every_material_term(conversation):
    chat = quoted(conversation)
    reply = chat.say("Can you send a recap of the terms?")
    for term in ("Instagram Reel", "organic", "exclusivity", "net 30", "1,200"):
        assert term in reply, term
