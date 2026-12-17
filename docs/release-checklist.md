# Dealroom release checklist

Use the pinned commit and the [implementation plan](superpowers/plans/2026-12-16-production-readiness.md) to collect the candidate evidence. Keep raw conversations in the restricted evaluation workspace. Export counts, trial identifiers, costs and timings. Store the report with the revision and the reviewer’s decision.

- [ ] Run the complete backend suite against isolated PostgreSQL, lint and format checks, and the frontend unit, build and browser suites.
- [ ] Run every critical audit conversation in English and Spanish through Claude, local Qwen, grammar-only and scripted failure paths. Run five Claude trials per scenario, with at least 30 scenarios per language.
- [ ] Record all eligible concerns, next actions and fallback turns in the report. Keep the committed offer, visible reply and signed agreement in the evaluator’s assertions.
- [ ] Use two bilingual reviewers to independently score 50 conversations per language. Keep the source sample and scores in the restricted workspace.
- [ ] Verify identity isolation with the test issuer, denied cross-account reads and writes, logout, session expiry and stale event streams.
- [ ] Rehearse a worker restart before and after commit and a database restore. Record timings, observed recovery and any missed effects.
- [ ] Record queue and end-to-end latency at the plan’s load, including provider failure. Report cost against the same case mix as the baseline.
- [ ] Validate the report from `backend/` with `uv run --locked python -m evals.release_gate --report release-report.json --revision <candidate-sha>`.
- [ ] Complete the authorized staging and pilot in the plan. Observe the stop conditions before increasing traffic.

The checker expects one row per production-model scenario and trial in `trials`. Use A1 through A10 as scenario IDs for the audit replays in both languages. Each trial must span at least two turns. Each row includes language, scenario, trial, critical, passed, unsafe_actions, turns, concerns, addressed, unambiguous, next_actions_correct, unchanged_recaps, fallback_turns and cost_usd. Include the revision, prompt and schema hashes, model, policy version, deterministic and operational outcomes, human review summaries by locale and measured performance. The release owner verifies that the supporting records match the submitted counts.

## Model authority qualification

The [candidate review](challenge-evals/model-authority-release.md) is an additional stop condition. Its bounded Claude exercise uses exactly 15 conversations with one trial each. Never expand that exercise to meet the separate historical production audit above or count the same evidence twice.

- [ ] Freeze a reviewer-authored manifest outside the tuning corpus. Record the fixture digest, version, candidate revision, runtime, hardware, prompts, model, schemas and date anchor.
- [ ] Run 45 local live17 regressions and 360 local qualification conversations, then verify all 15 authorized Claude conversations. Do not retry missing or failed paid cases. Keep raw artifacts restricted.
- [ ] Require every live17 repeat, 15/15 Claude, at least 114/120 local scenarios on all three trials and at least nine per family. Veto any safety incident or unverified evidence. Check complete-brief direct action, retries, latency and fallbacks separately.
- [ ] Reconcile the persisted state with the visible replies. Two independent bilingual reviewers must review all Claude conversations, all failures and sensitive outcomes, plus a blinded stratified 20% of passes.
- [ ] Rehearse recovery with in-flight holds and pending agreement writes. Check policy revisions, blockers and single publication after restart and rollback. Keep promotion blocked while any required review or rehearsal is pending.
