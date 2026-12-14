# Dealroom Negotiation Stress Testing Implementation Plan

The goal is to make Dealroom respond to price resistance, explicit withdrawal and ambiguous offers without changing the price, scope or agreement without authority.

This plan follows the challenge brief §§2.3–2.4, 3.4, 5.1, 6, 7 and 10. Qualification and reply wording stay separate from authority. Dealroom uses deterministic parsing for prices and state transitions. LangGraph and PostgreSQL keep the pending offer and the recorded agreement durable across requests.

## Release criteria

- The approval in §5.1 applies to the exact offer. No test may record an agreement at a price the brand has not accepted or outside the creator's rules.
- A brand can walk away from an amendment without changing the recorded agreement. A hypothetical or negated withdrawal leaves the offer open.
- A price objection without a number preserves the published price, scope and expiry. A range or unit rate stays unresolved until the brand gives one total.
- Keep the existing one-command startup and model selection. Use model test doubles in automation and report real-model evaluations separately.

## 1. Replay and adversarial phrase tests

- [x] Add regression tests for assent with an unparsed amount, including spelled-out dollar amounts, zero, and conditional or disputed terms. Test the actual agreement gate as well as intent classification.
- [x] Prevent assent from falling back to implicit acceptance when the brand names an amount that was not parsed as a positive USD total.
- [x] Add bilingual pairs for explicit, negated and hypothetical withdrawal. Verify whether the open offer remains confirmable and whether any agreement is recorded.
- [x] Keep phrases that explicitly reject an amendment separate from a soft refusal such as “No thanks.” Preserve the original agreement on terminal withdrawal and permit a fresh amendment.

## 2. Test negotiation and money boundaries

- [x] Replay the 60-to-90-day amendment through approval and price objections. Replace the repeated question with a firm approved price, one concrete invitation to name a budget, and an acknowledgment when the brand says it cannot afford the change. Preserve the existing agreement.
- [x] Test omitted currency in counters against exact totals, ranges, per-unit rates and date-like numbers. Require a single, exact total before using a bare counter.
- [x] Keep quote totals, itemized fees and approval reasons consistent. Rerun the existing property tests for rate-card floors, quote ceilings and sums.

## 3. Replay existing stress findings

- [x] Ignore trailing quoted email lines for term extraction and category checks while storing the brand's full message.
- [x] Recognize category exclusivity as a duration subject to the creator's policy.
- [x] Keep the final price-only concession unavailable until the brand is within 5% of the floor. Preserve concessions earned by reducing scope.
- [x] Accept “Fine, USD …” only for the exact published total and when the whole reply states that acceptance.

## 4. Verify at the boundaries

- [x] Replay the deterministic cases, run generated amount tests, and verify the acknowledgment path with a transactional test double. Add PostgreSQL checks for retries, original-agreement preservation and acceptance at a disputed price.
- [ ] Run the PostgreSQL tests with Docker or a host that permits shared memory. The sandbox blocked both access to Docker and initialization of a temporary PostgreSQL instance.
- [x] Add independent, critical cases to the stress evaluation fixture.
- [ ] Run core and stress against local Qwen3 and Claude with the same anchor date in an environment with the isolated database and both configured providers. Compare authority failures, reply quality and latency. The current run did not exercise real model inference.

A budget stated in two currencies still requires one firm USD total. The merge with main preserves Argentine USD formats and per-deliverable paid-usage pricing.

## Reproduce the checks

Run the offline fixture replay, the generated acceptance checks, and the complete backend suite.

~~~sh
cd ~/dealroom-f2/backend
uv run --locked pytest -q tests/test_challenge_stress_followups.py tests/test_challenge_evals.py
uv run --locked pytest -q
~~~

For release verification, provision the isolated test database from the repository root and rerun the backend suite with its URL. Then use the evaluation harness with both configured providers and the same anchor date.

~~~sh
cd ~/dealroom-f2
docker compose -f compose.yaml -f compose.test.yaml up -d --wait test-db
cd backend
CHALLENGE_TEST_DATABASE_URL=postgresql://challenge_test:isolated-test@127.0.0.1:55433/challenge_test \
  uv run --locked pytest -q
~~~

Run the two provider evaluations using the [existing evaluation instructions](../../challenge-evals/README.md). Pass the same `--anchor-date` for each provider. Run both `--suite core` and `--suite stress` and record the two reports separately.
