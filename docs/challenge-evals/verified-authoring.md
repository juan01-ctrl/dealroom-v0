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
