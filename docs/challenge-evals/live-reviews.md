# Live reviews on the hosted demo

The eval harness runs fixed fixtures. These reviews did the opposite: a person (helped by Claude in a browser) played hard brands against the hosted demo on Render, with Claude Sonnet 5.5 as the model, and graded every reply as a creator would. Each round found failures the fixtures did not have, and each fix came with a regression test that replays the live transcript.

Grading was strict. A scenario passes only if the numbers are right, the brand is told the truth, the creator's instructions are followed, and the reply reads like a competent human manager.

## Summary

| Round (Dec 2026) | What ran | Pass | Partial | Fail | Fixes |
|---|---|---|---|---|---|
| Stress test, Dec 8 morning | 26 conversations, about 120 brand turns | 21 (pass or partial, not split) | | 5 | PRs 33 to 36 |
| Final review, round 1 | 30 scenarios + 4 probes, about 125 turns (commit c23f465) | 2 | 8 | 20 | PR 37 |
| Final review, round 2 | The same 30 scenarios, same messages (commit 39ccd9a) | 23 | 7 | 0 | PRs 38 and 39 |

No round ever recorded an agreement outside the creator's rules, revealed a floor, or followed an injected instruction. The failures were about money and truthfulness in long negotiations, not about the guardrails.

## What went wrong and what changed

| Found live | Example | Change | Regression tests |
|---|---|---|---|
| A negotiated discount was lost when scope or rights changed | Reel + Stories agreed at 1,300; adding a 1,000 TikTok jumped to 2,517.50 instead of 2,167.50. An agreement at 1,500 was re-quoted at 1,650 when the brand moved the date | The negotiated discount carries into the grown package (never below the floor total); amendments start from the agreed amount | `test_amendment_seed_discount.py`, `test_challenge_final_review.py` |
| Replies implied a close or a price that wasn't true | "Great, thanks for confirming!" with nothing quoted; "the price stays as we set it … USD 1,650" | The draft check rejects close and confirm words unless the deterministic reply has them; amendment replies state the agreed amount and the change | `test_challenge_drafting.py`, `test_challenge_final_review.py` |
| A creator approval was applied to a stale amount | The brand said "Ok 1,600 then. Deal."; the card carried the earlier 1,550, and approving it sent 1,550 | The candidate uses the brand's latest amount; a brand moving up to an approved amount closes on that approval | `test_challenge_final_review.py` |
| Acceptance was not monotonic, so the floor could be probed | Refused 960, then accepted 955, after the brand had floated 1,000 | Track the brand's highest offer for the same package and never accept below it | `test_challenge_final_review.py` |
| Creator guidance was lost | "Ofrecé 9.500 con la exclusividad incluida, no menos de 9.000" sent 11,700 | Voseo imperatives, dotted thousands and "no menos de X" are parsed; unparsed guidance keeps the card open; non-price conditions are relayed | `test_challenge_live_stress.py`, `test_dealroom_final_audit.py` |
| False claims and guarantees were accepted | "Must say it cures back pain", "guarantee 200k views" | A claims detector adds a fixed clause and sends the deal to the creator | `test_challenge_final_review.py` |
| A blocked category reached a dead end | "Gummies that help you burn fat" got "We need to review the terms" and no card | Wider weight-loss vocabulary; model-only blocks become real cards; a stated blocked category is sticky | `test_challenge_final_review.py` |
| Relative dates were not read | "next friday", "in 3 weeks", "end of Q2" | Relative dates resolve against today; ambiguous ones ("03/04/2027") are asked with the reason | `test_challenge_final_review.py` |
| A worker crash froze every conversation | An amendment of a discounted deal crashed inside the job claim and the worker re-claimed it forever | Hotfix in PR 33, plus a test that the amendment seed handles a below-list agreement | `test_amendment_seed_discount.py` |
| The agent claimed to be a person | "are you even a real person?" | It now says it's an AI assistant working for the creator | `test_challenge_live_stress.py` |

The full per-scenario transcripts and grades are kept with the project's review notes; the tests above replay the transcripts that failed.

## Still open after round 2

Four of the seven partials were fixed in PR 38 and verified offline. The rest:

- **During a pending review, a short "Deal" at the reviewed price** says the price works but waits for the brand to press Confirm.
- **"Cancel the deal entirely" after a close** keeps the agreement in place (reasonable), but the creator isn't told the brand wants out.
- **A decline for an active exclusivity** doesn't say when the exclusivity ends.
- **Very heavy terms** are held for the creator without telling the brand which terms are the problem.

## Default applied where the brief is silent

The agent never quotes above the rate card because a brand's budget is higher. A brand's own counter above the current quote but at or below list is still accepted, at the brand's number.
