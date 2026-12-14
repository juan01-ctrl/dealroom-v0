# Dealroom audit hardening

The baseline audit ran 120 multi-turn scenarios and identified actionable findings in 28. Nine additional flags were expected responses from ended negotiations. These protections stay in place.

## Implementation

- [x] F1 and F5. Separate references to licensed items from package mutations in `terms.py`. Preserve the last valid package during duration clarification, restrict an existing item license when its target disappears, and resolve original-brief references and coordinated edits. Verify R03, R07, R09, A07, A08, S04, S07, S08, and the agreement recorded in V02.
- [x] F2 and F7. Recognize read-only questions before negotiation updates in `store.py` and `negotiation.py`. Keep the current offer ID and approval candidate through informational turns. Verify D03, T01, T06, T10, and V03.
- [x] F3 and F4. Distinguish conversation preferences from required content language. Validate that a model category hint identifies a product or service before treating it as an eligible category. Verify Q03, Q05, M01–M10, and W01–W03.
- [x] F6 and F8. Require a firm total before conceding, improve regional reply-language cues, and accept clear Spanish assent through the existing amount and terms checks. Verify P10 and L01, L03, L05, L07, L10.
- [x] F9. Answer from published facts for license fees, ownership, usage, approvals, and recaps. Acknowledge unknown revision counts, press materials, and invoicing without promising a follow-up. Verify R10 and the T scenarios.

## Verification

- Reproduce each defect before changing its decision path. Run targeted regressions after each change.
- Replay the original 120 scenarios against isolated PostgreSQL and the real local model. Account for expected terminal refusals and check the product-evidence and agreement-impact probes.
- Run the complete backend suite, frontend tests and build, and the real Compose browser suite. Compare the branch with GitHub main before giving the PR command.

## Verification results

- The replay passed all 120 scenarios and 494 steps. Nine expected terminal refusals were scored as successful safeguards.
- All ten model-entry probes and all six targeted agreement-impact replays passed.
- The release and stress suites passed 31 and 14 cases respectively. Both reported zero critical or authorization failures.
- The PostgreSQL backend suite passed 729 tests. The frontend passed five unit tests and built successfully. All seven Compose browser scenarios passed with local Qwen3 4B.
