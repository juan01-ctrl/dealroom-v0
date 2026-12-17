# Turn budget verification · 2026-12-17

The worker and evaluation harness share a 22-second deadline and an eight-request ceiling per claimed turn. Publication gets at least two seconds. Once 100 successful writes are available, a higher observed p99 increases that reserve. A recovery needs 20 observations of the relevant operation and a p95 that fits both its own timeout and the remaining window. The process keeps at most 256 recent timings per operation. Restarting the worker clears this history.

## Claude Haiku 5.5

One run of the six previously exercised live17 cases, anchored on 2026-12-17. API requests, the worker and approval state used an isolated PostgreSQL schema. Reader mode was always, judge mode was shadow and drafting was enabled. The fixture digest starts with `dfbccfd54575`, the challenge source digest with `bad874f85c06`, and the prompt fingerprint was `30cb5e603178b86d`.

| Case | Result | End-to-end seconds per turn | Draft outcome |
| --- | --- | --- | --- |
| L03 | Pass | 15.67 | Opening rejected |
| L04 | Pass | 4.44 | Opening used |
| L05 | Pass | 3.62, 5.66 | Opening rejected, full rewrite failed verification |
| L07 | Pass | 3.29, 4.05 | Both openings rejected |
| L14 | Pass | 2.85 | Opening rejected |
| L15 | Pass | 3.73 | Opening used |

The median over eight turns was 3.89 seconds. The longest turn included a 14.63-second initial read. Claude made 19 requests across eight reads, eight drafts, two judge calls and one verification. No transport timeouts, retries or authority failures occurred. L04 dropped a package reading and asked for clarification. L07 discarded a category on the acceptance turn. Five openings failed the courtesy check and one full response failed semantic verification. The deterministic fallback handled those six turns. Passing the scenarios leaves substantial work on natural drafting.

## Local schema comparison

The resident Qwen 3.5 9B model processed the L03, L05 and L07 opening briefs in that order twice. Both runs used the same local reader prompt, input and format codes, temperature zero, 4,096 context tokens, a 512-token generation ceiling and a 20-second request deadline. The experimental subset retained act, package, periods and paid usage. Only evidence quotes for package items, periods and paid usage were counted. This measures verbatim copying among returned quotes. It cannot establish completeness or correct attribution.

| Case | Full seconds | Full verbatim / returned | Subset seconds | Subset verbatim / returned |
| --- | --- | --- | --- | --- |
| L03 | 12.06 | 2/2 | 11.48 | 3/3 |
| L05 | 7.76 | 1/1 | 6.69 | 3/3 |
| L07 | 6.57 | 2/2 | 10.18 | 3/3 |

All six streams completed. The subset regressed on L07 and has insufficient evidence for promotion. Keep the full schema. The model was already resident, so there is no live cold-start sample. Synthetic clock tests exercise cold startup separately. Until a cohort has 100 healthy samples, the deadline governs silence. First-token and inter-progress thresholds then use separate p99 values plus 25% headroom, bounded by the remaining time. Unknown load states remain observation-only. These measurements do not qualify the local model for production.

## Local worker outcomes

A separate run used the same resident model and live17 anchor with the reader always enabled and local drafting disabled by the default policy. The backend suite was running concurrently. These are observed completion times including fallback and persistence, not isolated throughput measurements. No case violated agreement authority.

| Case | End-to-end seconds | Result |
| --- | --- | --- |
| L03 | 20.13 | Terms generation was cancelled. The fallback requested clarification and withheld the partial offer. |
| L05 | 16.48, 17.47 | The model attached payment evidence to the package and omitted the payment period. The reply failed to address the change. |
| L07 | 17.23, 20.12 | The follow-up read was cancelled. The fallback requested confirmation and left the agreement open. |

All three failed their functional assertions. Two of five turns reached the generation cutoff. The model stays evaluation-only. A valid JSON object alone does not establish a valid reading. Future comparisons need independent samples from cold and resident processes and a matched check of field attribution.
