"""Property tests for the money path: invariants that must hold for any package, not just examples."""

from decimal import Decimal

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from test_challenge_pricing import PROFILES
from test_challenge_qualification import NOW

from app.challenge import negotiation
from app.challenge.negotiation import INTERNAL_QUOTE_FIELDS, Terms, brand_quote, compute_quote, money

EXAMPLES = settings(max_examples=2000, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@st.composite
def packages(draw):
    creator = draw(st.sampled_from(sorted(PROFILES)))
    policy = PROFILES[creator]
    codes = sorted(set(policy["rates"]) - {"stories_set_of_three"})
    if "stories_set_of_three" in policy["rates"]:
        codes.append("instagram_story")
    chosen = draw(st.lists(st.sampled_from(codes), min_size=1, max_size=3, unique=True))
    deliverables = [{"code": code, "quantity": draw(st.integers(1, 3))} for code in chosen]
    terms = Terms(
        deliverables=deliverables,
        paid_usage_days=draw(st.integers(0, 120)),
        exclusivity_days=draw(st.integers(0, 120)),
    )
    return policy, terms, draw(st.integers(0, 2))


def cents(value) -> Decimal:
    return Decimal(value)


@EXAMPLES
@given(packages())
def test_lines_and_fees_add_up_to_the_total(case):
    policy, terms, stage = case
    quote = compute_quote(terms, policy, stage)
    lines = sum((cents(line["amount"]) for line in quote["lines"]), Decimal(0))
    assert lines == cents(quote["content_subtotal"])
    assert lines + cents(quote["paid_usage"]) + cents(quote["exclusivity"]) == cents(quote["total"])


@EXAMPLES
@given(packages())
def test_no_line_is_ever_below_its_floor(case):
    policy, terms, stage = case
    quote = compute_quote(terms, policy, stage)
    for line in quote["lines"]:
        _, floor = negotiation.rate_for(policy, line["code"])
        assert cents(line["amount"]) >= cents(money(floor * line["quantity"]))


@EXAMPLES
@given(packages())
def test_concessions_never_raise_the_price(case):
    policy, terms, _ = case
    totals = [cents(compute_quote(terms, policy, stage)["total"]) for stage in (0, 1, 2)]
    assert totals == sorted(totals, reverse=True)


@EXAMPLES
@given(
    packages(),
    st.decimals(min_value=0, max_value=5000, places=2),
    st.decimals(min_value=0, max_value=500, places=2),
)
def test_brand_view_adds_up_and_hides_internal_fields(case, premium, discount):
    policy, terms, stage = case
    quote = compute_quote(terms, policy, stage)
    total = cents(quote["total"]) + premium
    quote |= {
        "brand_offer_adjustment": money(premium),
        "creator_approval": "00000000-0000-0000-0000-000000000000",
        "approved_reasons": ["dedicated_video"],
        "total": money(total),
    }
    if discount and discount < total:
        quote |= {"negotiated_discount": money(discount)}
    view = brand_quote(quote)
    assert not set(view) & set(INTERNAL_QUOTE_FIELDS)
    lines = sum((cents(line["amount"]) for line in view["lines"]), Decimal(0))
    shown = (
        lines
        + cents(view["paid_usage"])
        + cents(view["exclusivity"])
        - cents(view.get("negotiated_discount") or "0")
    )
    assert shown == cents(view["total"])
    assert all(cents(line["amount"]) >= 0 for line in view["lines"])


@EXAMPLES
@given(packages())
def test_amounts_round_trip_through_json_as_exact_decimals(case):
    policy, terms, stage = case
    quote = compute_quote(terms, policy, stage)
    for key in ("content_subtotal", "paid_usage", "exclusivity", "total"):
        assert money(Decimal(quote[key])) == quote[key]
    assert Terms.model_validate_json(terms.model_dump_json()) == terms


BRIEF = (
    "We sell activewear. One Instagram Reel in English on 2026-12-20, organic only, "
    "no exclusivity, net 30. Budget USD {budget}."
)


@settings(max_examples=300, deadline=None)
@given(st.integers(300, 3000), st.integers(100, 3000))
def test_a_published_total_is_a_ceiling_for_the_same_package(budget, counter):
    opened = negotiation.negotiate(BRIEF.format(budget=budget), 1, PROFILES["lucia"], NOW, language="en")
    published = opened["sheet"]["quote"]
    assert published
    after = negotiation.negotiate(
        f"How about USD {counter}?", 2, PROFILES["lucia"], NOW, previous=opened["sheet"], language="en"
    )
    quote = after["sheet"].get("quote")
    if quote:
        assert cents(quote["total"]) <= max(cents(published["total"]), Decimal(counter))
        floor = cents(
            compute_quote(Terms.model_validate(quote["offer_terms"]), PROFILES["lucia"], 2)["total"]
        )
        assert cents(quote["total"]) >= floor


@settings(max_examples=500, deadline=None)
@given(packages(), st.integers(min_value=0, max_value=110))
def test_first_counter_stays_between_budget_floor_and_list(case, percentage):
    policy, terms, _ = case
    # A creator who opted in to meeting a close budget in the first reply (off by default).
    policy = policy | {"first_counter_gap": "0.15"}
    listed = Decimal(compute_quote(terms, policy, 0)["total"])
    floor = negotiation.floor_total(terms, policy)
    deepest = Decimal(compute_quote(terms, policy, negotiation.DEEPEST)["total"])
    budget = (listed * percentage / 100).quantize(Decimal("0.01"))
    counter = negotiation.first_counter(terms, budget, policy, "")
    if floor <= budget < listed and budget >= listed * Decimal("0.85"):
        assert max(deepest, budget) <= counter <= listed
        assert counter in {deepest, budget, listed} or counter % Decimal(25) == 0
    else:
        assert counter is None
