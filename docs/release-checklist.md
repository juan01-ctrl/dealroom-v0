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
