"""A real brief from the live app: "$1,500 USD", "two Story frames", then a bare-language answer."""

from test_challenge_memory import conversation

from app.challenge.terms import term_patch

BRIEF = """Hi,

I’m Lena from Harbor & Pine Coffee. We’re launching a cold brew concentrate and would love to see how you’d work it into a morning routine video.

We can offer $1,500 USD for one Instagram Reel and two Story frames, with one round of revisions. We’d like the content to go live within three weeks of receiving the product. The package includes 30 days of paid usage on Instagram. Payment is net 30 after the content goes live.

Would you be interested? If you price paid usage separately, could you send us a breakdown?

Lena
Partnerships, Harbor & Pine Coffee"""


def test_the_brief_reads_budget_package_and_rights():
    patch, unresolved = term_patch(BRIEF)
    assert patch["brand_amount"][0] == "1500.00"
    assert patch["deliverables"][0] == [
        {"code": "instagram_reel", "quantity": 1},
        {"code": "instagram_story", "quantity": 2},
    ]
    assert patch["paid_usage_days"][0] == 30
    assert patch["payment_days"][0] == 30
    assert "brand_amount" not in unresolved


def test_the_reply_asks_only_for_what_is_missing():
    reply = conversation(BRIEF)["reply"]
    assert "budget" not in reply
    assert "publication date" in reply and "content language" in reply


def test_a_bare_language_answers_the_language_question():
    sheet = conversation(BRIEF, "English, going live March 10, 2027.")["sheet"]
    assert sheet["terms"]["content_language"] == "en"
    assert sheet["terms"]["publication_date"] == "2027-03-10"
    assert "content_language" not in sheet["unresolved"]


def test_an_audience_language_is_not_the_content_language():
    sheet = conversation(BRIEF, "Our audience is English-speaking. Live March 10, 2027.")["sheet"]
    assert sheet["terms"]["content_language"] is None


def test_one_amount_marked_twice_is_one_offer_and_two_amounts_still_ask():
    assert term_patch("$1,500 USD")[0]["brand_amount"][0] == "1500.00"
    assert "brand_amount" in term_patch("$1,500 or 1,800 USD")[1]
