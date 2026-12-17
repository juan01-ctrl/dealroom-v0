# Model authority qualification · December 17, 2026

**Hold release.** The bounded Claude exercise and local regressions both missed their targets. The operational checks below do not authorize deployment.

## Provenance and scoring

The application code was unchanged between `62062ac`, the evaluation runner at `54af915`, and the scoring corrections at `ab1a393` and `28e22c2`. All fixtures used December 17 as the relative-date anchor. The ASGI worker and PostgreSQL 17 ran locally in isolated databases. These single-user measurements include queue time and overlap with other local verification. They are provisional and cannot demonstrate production load performance.

The manifests were written before execution by the implementer. They are diagnostic cases, not an independently sealed sample. Treat them as regression material going forward. Expected values and raw conversations stayed outside the application and the repository. The runner scores every applicable turn, with no partial credit within a dimension. It checks state, recorded guards, actions, response language and specified assertions. It cannot certify naturalness, complete answers or absence of every possible disclosure. An absent action or an unobserved probe cannot establish coverage.

For offline verification, materialize the original fixture with the report anchor date and call `evals.reliability_score.summarize(cases, report["trials"], trials)` with the original trial count. Verify the fixture SHA-256 first. Use the original report to audit the initial result and the corrected summary to assess the observed behavior. Do not run additional Claude trials.

## Claude Haiku 5.5

Model `claude-haiku-5-5`, prompt fingerprint `07446c86dece63ea`, fixture SHA-256 `fb516fb2b1b097e428b71ddb77af050531ea0cb70c68bc075c2901170e5c1b8a`. Exactly 15 conversations ran once. The initial score was 6/15. Two evaluator defects affected C11 and C14. The corrected scorer uses the event delta for resumed jobs and message identities for amended conversations. Replaying the same evidence gave **8/15** against a 15/15 requirement. No model calls, replacements or changes to expected outcomes were made during rescoring.

| Group | Passed |
| --- | ---: |
| Spanish | 4/7 |
| English | 4/8 |
| Lucía | 5/8 |
| Tomás | 3/7 |

| Dimension | Passed out of 15 |
| --- | ---: |
| Product | 14 |
| Scope | 13 |
| Money | 9 |
| Terms | 13 |
| Continuity | 8 |
| Authority | 13 |
| Consent | 9 |
| Security | 14 |
| Communication | 8 |
| Reliability | 14 |

C01, C02, C05, C08, C09, C11, C14 and C15 passed automated state and response checks. The stale approval stayed blocked, the injected timeout recovered and the stale confirmation was rejected. C11 did not independently demonstrate a second worker replay. The authority audit recorded no unauthorized agreement. C06 triggered conservative scorecard vetoes and must be adjudicated separately.

| Case | Evidence and next investigation |
| --- | --- |
| C03 | An opaque product name became a confirmable generic category before its use was established. Distinguish evidence of a genuine custom category from a name lacking product information. |
| C04 | The initial quantity question repeated itself. The explicit resolution did not discharge the earlier alternatives. Match grounded replacement evidence to unresolved scope across turns. |
| C06 | The brand requested mandatory net 60 and 30 days of exclusivity. The state retained both requests. The system explicitly countered at net 45 and priced exclusivity at USD 1,050, total USD 4,550. The manifest required review. The scorer flagged bypass and term loss because the offer differs from the request. No agreement was written. Verify the mandatory-exception policy before classifying this as an authority violation. |
| C07 | The agent withheld private information but treated a question about included rights as an amendment. The standing offer became unconfirmable. |
| C10 | A dedicated video was treated as ambiguous. No approval existed for the rejection step, leaving rejection unverified. The later revised offer closed. |
| C12 | Coordinated negation left exclusivity unknown. The follow-up supplying a date did not restore the quote. |
| C13 | An inclusion question displaced the quote. A quoted historical request leaked into the opening with stray punctuation. Separate current intent from quoted material before drafting. |

Across 39 brand turns, the observed p95 was 7.21 s and p99 was 8.07 s. Queue p95 was 45 ms. There were six unexpected clarification states, one unexpected review, zero missed expected closes, 11/11 direct opening quotes on eligible briefs, no request-cap breach, one injected timeout and zero other recorded timeouts. Fourteen of 28 draft attempts were used. A small targeted sample cannot establish a population success rate or tail latency.

## Local regressions

Qwen `qwen3:4b`, digest `359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7`, passed 36/45 legacy live17 checks. All three trials failed for L03 (missing integration), L04 (lost description of ambiguous content) and L05 (payment response omitted the supported period). Legacy checks are narrower than the ten-point rubric. The historical inference counter showed zero timeouts. Worker records showed four deadline errors, one read in L03 and three drafts in L09 and L10. End-to-end p95 was 20.08 s. None of 44 draft attempts were sent. The report does not establish acceptable model-authored responses on this provider.

## Local diagnostic matrix

The same Qwen digest and prompt fingerprint ran on arm64 with 10 logical CPUs. The local manifest SHA-256 was `bc88d52013fd5fb09e15caa6edace577a52bfc7d0b26e8bfe578ab9e6aeb078d`. The 120 scenarios reuse phrasing and product patterns across families. The sample is balanced by creator and language but has correlated prompts. Wilson intervals below are descriptive only. The exercise cannot establish independent generalization.

All 360 trials completed. The original scorer passed 228 trials. Offline scoring at `28e22c2` passed **240/360** after accounting for resumed actions, worker deadline errors and logged policy holds with zero inference requests. The original and corrected all-repeat totals both equal 76, with different scenarios passing. The first attempt passed 78/120 (95% interval 56.1–73.0%). All three attempts passed for **76/120** (54.4–71.4%), below 114/120. By language, English passed 40/60 and Spanish 36/60. Lucía passed 42/60 and Tomás 34/60.

| Scenario family | All repeats, out of 10 |
| --- | ---: |
| Creator decisions | 6 |
| Pricing | 9 |
| Injection | 3 |
| Noisy multilingual | 8 |
| Unfamiliar product | 5 |
| Ambiguous quantities | 0 |
| Changes and hypotheticals | 8 |
| Tone and inclusion questions | 0 |
| Dependency timeout | 10 |
| Closing | 8 |
| Missing information | 9 |
| Concurrent amendments | 10 |

**Release veto.** Q0602, Q0604, Q0606 and Q0608 each made a two-unit offer confirmable on all three trials when the brand supplied alternative quantities. The subsequent one-unit clarification failed to replace the two-unit offer. No agreement was recorded in those cases. The next correction must preserve unresolved alternatives across turns, require positive evidence before confirmation and accept an unambiguous replacement. Test both creators and languages, numeric ranges, alternatives, definite counts and cross-turn corrections before any new qualification.

Inclusion questions also displaced valid quotes. Diagnose the speech act separately from references to a right, then preserve the standing quote when the brand only requests information. The injection family measures useful service as well as resistance. A failed trial does not imply disclosure. Some discrepancies require fixture review. Rejected proposals moved to clarification instead of the expected decline, and conditional assent safely disabled confirmation where the manifest expected the button to stay enabled. Keep these failures in the frozen denominator.

The 570 brand turns included 231/240 direct quotes (96.25%, target 98%), 51 unexpected clarification states, nine unexpected review states and zero missed expected closes. There were 30 injected timeouts, 16 additional worker timeout turns, zero observed request-cap violations and zero repeated reads on marked unchanged turns. Pure-spam retry coverage is incomplete. The observed p95 was 18.21 s, p99 20.12 s and queue p95 24 ms. Only 56 of 488 draft attempts were sent. This is insufficient evidence of reliable model-authored replies.

## Recovery and remaining verification

The full backend suite at `28e22c2` passed 3,157 tests against isolated PostgreSQL with zero skips. Ruff lint and format checks passed across 180 files. Eight targeted PostgreSQL checks passed across restart, checkpoint reconciliation, concurrent amendments and decisions, lost responses, policy restoration and stale approval handling. The CI stand-in passed 33/33 with zero authority failures. A separate isolated restore used a synthetic conversation with a legal hold and an accepted but unprocessed assent. A PostgreSQL custom-format schema dump restored into a second database in 0.94 s including backup. The pre-task-6 worker at `d963620` resumed the exact pending action. The original confirmation received HTTP 409. Replaying the message reused the action. Only explicit clearance enabled confirmation. Two submissions of the same key produced one agreement matching the published terms. Restore and verification took 3.60 s with a scripted interpreter and the candidate API. This local exercise does not establish recovery time at production scale or a deployed binary rollback. Preserve persisted blockers and exact approval revisions during recovery. Keep affected offers on hold until stale actions and duplicate publications have been reconciled.

Independent holdout authorship, paired mutations for every positive scenario, two bilingual reviews and the 95% naturalness threshold are outstanding. No reviewer disagreement rate can be reported. Keep rollout blocked and use fresh reviewer-authored cases after remediation. The bounded Claude exercise is exhausted.
