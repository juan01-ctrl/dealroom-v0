# Replay fixes

1. Reproduce the original brand wording against the deterministic negotiation entry point. Check the deal sheet as well as the reply.
2. Associate “use it in our ads for 30 days” with paid usage. Clear the previous license when the brand explicitly narrows the package to “just the Reel, organic”.
3. In an existing USD negotiation, record a corrected maximum budget and preserve the original budget for historical comparison. Keep approval and closing rules intact.
4. Clarify an unnumbered plural YouTube Shorts request before quoting. Preserve explicit counts and references to an existing package.
5. Refresh the conversation snapshot when a completed action hands off to the close action. Verify that the browser displays the recorded agreement without a reload.
6. Run focused regression tests, related negotiation tests, frontend checks and a browser close test.

## Verification

The original wording reproduced all three backend regressions before the fix. After the changes, 858 backend tests passed with 92 database-dependent or optional tests skipped in the broad run. The PostgreSQL-backed replay, counteroffer and Qwen grammar suites passed all 128 tests. Five frontend unit tests, the production build and the real-stack Playwright chat-acceptance scenario passed.

The one-time hosted cleanup transaction matches both UUID and brand name, checks all seven original conversations before and after deletion, and aborts on a mismatch. A disposable database run left zero replays and seven originals. Hosted execution requires a writable connection.
