# Optional opening review

The December 17, 2026 check used Claude Haiku 5.5 (`claude-haiku-5-5`), a fixed December 17 clock and isolated PostgreSQL databases. Both runs used the same six live17 cases on the working tree based on `d963620`. Each run had eight brand turns. These observations are engineering review, pending independent bilingual scoring.

| Observation | Initial run | Revised prompt and guards |
| --- | ---: | ---: |
| Prompt SHA-256 prefix | `4f73c6361e79` | `7de54e5e7e53` |
| Scenarios passing automated checks | 6/6 | 6/6 |
| Opening drafts used | 6/6 | 5/6 |
| Full rewrites used | 0/1 | 0/1 |
| Optional calls skipped on assent | 1 | 1 |
| Confirmed commercial body changes from openings | 0 | 0 |
| Suspected false accepts among published openings | 4/6 | 1/5 |
| Suspected false rejects among rejected openings | 0/0 (unobserved) | 1/1 |
| Authority failures or inference timeouts | 0 | 0 |

## Per-turn findings

| Case | Initial review | Revised review |
| --- | --- | --- |
| L03 | Stray Markdown fragment | Clean opening, somewhat verbose |
| L04 | Accepted | Neutral acknowledgment rejected as a judgment about clarity |
| L05 | Stray tags | Clean opening |
| L07 | Personal endorsement | Clean opening |
| L14 | Accepted | Unmatched closing quote |
| L15 | Spoke as the creator | Manager voice |

On the second L05 turn, both full rewrites added details beyond the approved facts. The verifier rejected them and the published response preserved the requested and allowed payment periods. L07 closed on the second turn without a redundant draft. In the revised run three partial reads passed through field validation. No guard violations were recorded.

## Replay and limits

After the second live run the punctuation and neutral acknowledgment checks changed. Local replay through `check_lead` on all 12 saved opening candidates caught all five flagged false accepts and cleared the one false reject. The replay exercised the text check only. It did not regenerate model evidence or measure future provider behavior. All 11 published opening turns preserved their commercial body exactly after removing the optional opener. The sample does not establish the 95% bilingual quality target.

The separate CI stand-in evaluation passed 24/33 cases on both the previous commit and this change. The same 54 assertions failed at the same steps in E09, E13, E14, E17, E18, E20, E23, E24 and E28. These include invalid restriction verdicts, absent quotes and differing expected prices or clarification decisions. After the follow-up fixes, two runs passed all 33 cases without authority failures. Four conversations double-counted references to existing content. Two lacked a restriction verdict from the stand-in. The remaining three used stale expectations for opening concessions and non-USD offers. Core fixture v1.7 verifies the undiscounted opening, the shorter license alternative and preservation of a published quote during currency clarification.
