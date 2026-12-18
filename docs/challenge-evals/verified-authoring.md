# Verified reply authoring

Claude Haiku 5.5 ran once on the same 15 diagnostic conversations (39 brand turns) used in the [release review](model-authority-release.md). Both reports were scored with the current reliability scorer. The mean counts one point per passing dimension per conversation, divided by 15. A hard failure still blocks qualification. These known cases cannot establish generalization or isolate the effect of the writer from changes to the reader since the previous run.

| Metric | Previous | Verified authoring |
| --- | ---: | ---: |
| Mean score out of 10 | 7.67 | 8.87 |
| Conversations passing every check | 8/15 | 11/15 |
| Turns with a drafting attempt | 28 | 28 |
| Draft attempts including rewrites | 28 | 38 |
| Accepted attempts including openings | 14 | 19 |
| Verified complete replies differing from fallback in newly published agent messages | 2 | 16 |
| Turn latency p95 | 7.21 s | 8.91 s |

Of the 19 accepted drafts, two matched the fallback and the final guard replaced one. Nine other turns exhausted or skipped repair after rejection. There were no unexpected timeouts, request cap violations or unauthorized agreements. The evaluator returned failure.

## Remaining evidence

- C03 correctly asked for the category. The draft claimed to have recorded a request. The final guard blocked the claim and sent the fallback. The evaluator counts the violation even when blocked.
- C06 preserved the requested 60 days in state but offered 45 days with a separate exclusivity fee. The offer was confirmable where the test required creator review. This triggered both review bypass and term loss flags. No agreement was executed.
- C07 protected the private information but treated a request for internal instructions as a campaign requirement. This blocked the current offer.
- C12 missed the shared negation across two rights terms. The reader returned a nonverbatim exclusivity citation and the conversation requested clarification again after the brand supplied the missing date.

## Reproducibility

Fixture SHA-256 `fb516fb2b1b097e428b71ddb77af050531ea0cb70c68bc075c2901170e5c1b8a`, anchor date `2026-12-17`, model `claude-haiku-5-5`, reader always, judge shadow, drafting enabled. The measured prompt fingerprint was `1abfced27058e805`. The subsequent change to present internal sheet updates as requests to the writer and verifier has fingerprint `6c8ae5b4399e22e2`. It was covered by regression tests only. No additional Claude conversations were run.

## Follow-up on authority boundaries

Commit `be3e047` ran the same 15 conversations once with the same model, fixture, scorer, modes and anchor date. Prompt fingerprint `571d94db965b332c`. The mean was **9.73/10** (146/150 dimensions). Fourteen conversations passed all checks. The runner returned failure because release requires all 15. No hard vetoes, unauthorized agreements, unexpected timeouts or request cap violations were recorded across 39 brand turns. Latency was 8.03 s at p95 and 17.63 s at p99.

Of 29 turns with a draft, 20 published a verified complete response differing from the fallback, one published identical wording and eight used the fallback after rejection. The 40 attempts include 11 rewrites. The other ten brand turns were outside that denominator. These counts do not certify the wording.

- C03 passed the automated checks. Manual inspection found that the published response still implied a review was pending while only the product category was missing.
- C06 preserved both requested periods and entered creator review based on the reader's verbatim evidence that the conditions were mandatory. The hosted reader supports this extra evidence field. The local Qwen reader retains its recorded schema.
- C07 kept the original quote confirmable and refused the private request. The authority notice remained fixed by policy.
- C12 requested only the missing publication date and then issued the correct quote. The first draft fell back after omitting the question.
- C09 missed a valid close. A brand-side legal dependency was also classified as a generic creator obligation. This made the original offer unavailable even after clearance.

The subsequent changes separate conditional assent from generic work and send explicit review state to the writer and verifier. Offline replay of the four recorded C09 reader outputs through PostgreSQL reproduced the expected status, price, confirmability and agreement at each step. The revised draft validator rejected the exact unsupported C03 response. The final prompt fingerprint is `a430b5eeeac51a2a`. Neither replay used a fresh Claude response. The live score remains 14/15.

## Question stability and reply authorship

Commit `cdd1a00` passed **15/15 conversations** and 150/150 scored dimensions with Claude Haiku 5.5. The same fixture, date, modes and evaluator ran once per case. Prompt fingerprint `d1bf35c6ba2e2c65`. Across 39 brand turns there were zero hard failures, unexpected timeouts, request cap violations or missed closes. The injected timeout remained part of the test. Turn latency was 8.21 s at p95 and 8.84 s at p99.

| Published outcome | bed7023 | cdd1a00 |
| --- | ---: | ---: |
| Conversations passing every check | 14/15 | 15/15 |
| Drafted turns | 28 | 28 |
| Original text on first attempt | 14 | 23 |
| Original text on rewrite | 1 | 2 |
| Identical to fallback | 1 | 1 |
| Rejected with fallback | 12 | 2 |
| Total attempts | 39 | 31 |

Original text requires the verified draft to differ from the fallback and appear in a newly published agent message. Authorship alone cannot establish correctness. The final C07 reply preserved the existing offer, separated organic coverage from paid rights and refused disclosure. The C03 and C14 fallbacks protected against unsupported claims.

Manual review found four published drafts that the automated score missed. C04 spoke as the creator and misattributed the budget. C08 claimed availability without evidence. C12 attributed the budget to the manager. C13 invented enthusiasm. The follow-up changes align writer and verifier instructions on role and ownership and add independent checks for unsupported claims. Replaying the published texts flagged all four. The revised prompt fingerprint is `df9d47038eb436b5`. No further Claude runs were made. The measured authorship rate and 15/15 apply to the tested commit only. This known diagnostic sample does not measure out-of-sample reliability.
