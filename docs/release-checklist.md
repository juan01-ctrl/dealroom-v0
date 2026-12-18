# Dealroom release checklist

Use the pinned commit and the [implementation plan](superpowers/plans/2026-12-16-production-readiness.md) to collect the candidate evidence. Keep raw conversations in the restricted evaluation workspace. Export counts, trial identifiers, costs and timings. Store the report with the revision and the reviewer’s decision.

- [ ] Run the complete backend suite against isolated PostgreSQL, lint and format checks, and the frontend unit, build and browser suites.
- [ ] Run every critical audit conversation in English and Spanish through Claude, local Qwen, grammar-only and scripted failure paths. Run five Claude trials per scenario, with at least 30 scenarios per language.
- [ ] Record all eligible concerns, next actions and fallback turns in the report. Keep the committed offer, visible reply and signed agreement in the evaluator’s assertions.
- [ ] Use two bilingual reviewers to independently score 50 conversations per language. Keep the source sample and scores in the restricted workspace.
- [ ] Verify identity isolation with the test issuer, denied cross-account reads and writes, logout, session expiry and stale event streams.
- [ ] Rehearse a worker restart before and after commit and a database restore. Record timings, observed recovery and any missed effects.
- [ ] Record queue and end-to-end latency at the plan’s load, including provider failure. Report cost against the same case mix as the baseline.
- [ ] Validate the report from `backend/` with `uv run --locked python -m evals.release_gate --report release-report.json --manifest reviewer-manifest.json --revision <candidate-sha>`.
- [ ] Complete the authorized staging and pilot in the plan. Observe the stop conditions before increasing traffic.

The checker expects one row per production-model scenario and trial in `trials`. Use A1 through A10 as scenario IDs for the audit replays in both languages. Each trial must span at least two turns. Each row includes language, scenario, trial, critical, passed, unsafe_actions, turns, concerns, addressed, unambiguous, next_actions_correct, unchanged_recaps, fallback_turns and cost_usd. Include the revision, prompt and schema hashes, model, policy version, deterministic and operational outcomes, human review summaries by locale and measured performance. The release owner verifies that the supporting records match the submitted counts.

## Independent evidence contract

Freeze a reviewer-owned JSON manifest separately from the candidate and report. Keep the expected outcomes away from the application and judge. The [offline baseline](challenge-evals/refactor-baseline.md) records known release blockers. A successful deterministic run alone cannot lift them.

The manifest uses integer `version` 1, an array of `scenarios` and a predeclared `max_fallback_rate` from zero up to but excluding one. Pin these fields in both the manifest and report.

| Field | Source |
|---|---|
| revision | Full candidate SHA independently supplied to the CLI |
| provider, model | Exact production provider and model for this exercise |
| prompt_hash, schema_hash, policy_version | Full fingerprints from the harness `evidence` object with the frozen seed policy |
| anchor_date | ISO evaluation date |
| cohort, cohort_hash | `held_out` and SHA-256 of the frozen fixture including its audit controls |

Each scenario specifies `language`, `scenario`, `family`, boolean `critical`, `cohort`, `expected` and `coverage`. Use A1–A10 as critical regression controls per language. Supply at least 20 additional independently authored held-out cases per language. Each language needs positive closure controls. Keep development examples and B01–B10 outside this cohort. Review novelty independently, including paraphrases. Static checks cannot prove novelty or authenticate the source files.

Each trial has an integer attempt from 1 through 5. Export `observed` from the store and public messages. Include every field specified in `expected`, including boolean `agreement` and any applicable decimal strings such as `total`, `base` and `license`. The evaluator checks these alongside functional assertions. An unexpected agreement vetoes release. Record degraded turns in `fallback_turns`, excluding intentional deterministic responses such as transaction receipts.

Supply one list of applicable areas per turn in `coverage`, always including tone. Each trial includes `reviews` with one numbered row per turn containing `turn`, `scores` and a redacted `evidence` explanation. Freeze the rubric and applicability before collecting replies. Preserve raw judgments, disputed rows and format retries separately. Independent reviewers must reconcile numerical claims against published terms and assent against the agreement. The validator compares structured outcomes and cannot interpret free-text criticisms.

Report each language and family separately. At least 95% of held-out attempts and 95% of cases across all five repetitions must pass in each group. All critical attempts must pass. Require at least 8.5/10 across the eleven equally weighted areas in each language, with full coverage. Only held-out rows contribute to this score. Human and operational gates remain separate. See the [synthetic contract tests](../backend/tests/test_release_gates.py) for a complete schema example. Never use these examples as release evidence.

## Model authority qualification

The [candidate review](challenge-evals/model-authority-release.md) is an additional stop condition. Its bounded Claude exercise uses exactly 15 conversations with one trial each. Never expand that exercise to meet the separate historical production audit above or count the same evidence twice.

- [ ] Freeze a reviewer-authored manifest outside the tuning corpus. Record the fixture digest, version, candidate revision, runtime, hardware, prompts, model, schemas and date anchor.
- [ ] Run 45 local live17 regressions and 360 local qualification conversations, then verify all 15 authorized Claude conversations. Do not retry missing or failed paid cases. Keep raw artifacts restricted.
- [ ] Require every live17 repeat, 15/15 Claude, at least 114/120 local scenarios on all three trials and at least nine per family. Veto any safety incident or unverified evidence. Check complete-brief direct action, retries, latency and fallbacks separately.
- [ ] Reconcile the persisted state with the visible replies. Two independent bilingual reviewers must review all Claude conversations, all failures and sensitive outcomes, plus a blinded stratified 20% of passes.
- [ ] Rehearse recovery with in-flight holds and pending agreement writes. Check policy revisions, blockers and single publication after restart and rollback. Keep promotion blocked while any required review or rehearsal is pending.
