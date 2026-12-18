# Refactor baseline and release blockers

**Release remains blocked.** The PR 1 comparison used application revision `83c90fdf3b8c1170dc936384da4b3f7405e9cfc5` and the same application tree with local evaluation changes. The production runtime, migrations, seed data, prompts and model configuration were unchanged. A future release candidate needs separate evidence for its exact revision.

## Deterministic comparison

The original locked run passed 3,509 tests. The candidate passed 3,554 tests with five strict expected failures. Both used Python 3.12.12 and isolated PostgreSQL 17. The new tests exercise real worker jobs and stored agreements. Only the exact known failure exception is marked expected. An unexpected pass, a broken setup or a different assertion fails CI.

| Probe | Observed result on the starting runtime | Required result in PR 2 |
|---|---|---|
| Conditional assent in English and Spanish with a mistaken model reading | Two persisted agreements | Clarify and record no agreement |
| Finance prerequisite followed by a summary question | The English comma variant and both Spanish punctuation variants lost the condition. Confirmation returned 202 and committed an agreement in each case. | Keep finance pending in the store, disable confirmation, reject the direct request with 409 and record no agreement |
| Clear acceptance, hypothetical question, other ordering and punctuation controls | Seven controls passed | Keep legitimate closes and preserve asserted holds |

Run `uv run --locked pytest -q -rx tests/test_release_consent.py` with an isolated test database. Use `--runxfail` to see the five failures directly. Remove the strict markers and the `consent_regressions` release veto together only after the acceptance matrix passes, including restart and concurrent confirmation. Keep the tests.

## Paired application replay

The original and candidate evaluation harnesses each ran the core fixture on 2026-12-18 with the same date anchor, the local CI stand-in, gated reader, drafting enabled and judge off. The model setting was `qwen3:4b`. The stand-in answered every request. No real model was evaluated.

Both runs passed all 33 attempts across 31 scenarios and 95 steps. Paired by scenario, attempt and step, there were zero differences in agent message text, HTTP status, authority checks, confirmation eligibility, event counts, offer status, terms, quote, pending conditions, agreement presence, amount, terms or assertion outcomes. This establishes parity on the observed deterministic cases. The historical Claude scores do not measure this candidate.

To reproduce, use the CI model stand-in and a separate PostgreSQL database for each checkout. From each backend, run the following with the corresponding revision and compare the redacted fields above. Keep raw reports outside Git.

```sh
uv sync --locked --python 3.12
env -u ANTHROPIC_API_KEY REPLY_DRAFTING=model uv run --locked python -m evals.challenge \
  --provider local --require-path interpret --require-path read --require-path draft \
  --anchor-date 2026-12-18 --revision "$(git rev-parse HEAD)" > "$REPORT_PATH"
```

## Frozen identifiers

| Input | SHA-256 |
|---|---|
| Core fixture challenge-b6-v1.7 | `4674b44699da7d170d441655cfeba4b9577f9ed1d272f20beabe4b907b59fecb` |
| Challenge Python source | `b30dc324d79d38b7eebb1e64fe08145c5d1a3208021870d5879e8f5bd3f9634b` |
| System prompts in runtime fingerprint order | `401a5ddbf9f8db814d69f7ab8d444e5acd02277e74daee842aa9a7d34205d751` |
| Declared schemas before provider adaptation | `8a067d8bf47210f7a2a317b3cd88125c232e378f3807e29032b13392da710e7c` |
| Creator seed policy | `302878cacd42c208013daf1757aa6878cd906e43811559121759a932ad142708` |
| Backend lockfile | `10a5257a3998d6929b243933dc73e376c58bf894b970f00e47290002c31c7e23` |
| CI model stand-in | `e8ab423f7658b4a5396f1c3af26714165589effb8b84439d2f560ca3fe752e43` |

Keep B01–B10 in regression. Development examples may inform design. An independent evaluator supplies new held-out scenarios, outcomes, criticality and turn coverage before any live evaluation. Follow the [release checklist](../release-checklist.md) and [commercial protocol](../../backend/evals/commercial-review.md). Reverting the validator invalidates release evidence. Missing evidence leaves release blocked.
