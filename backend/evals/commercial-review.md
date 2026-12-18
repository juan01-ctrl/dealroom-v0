# Commercial quality evaluation

Run functional regression checks and transcript review separately. A passing check proves only the behavior it asserts. It contributes no points to transcript quality.

## Before generating replies

1. Record the revision, model, public rate card version, scenario file hash, sampling settings, evaluator prompt and number of trials. Keep live credentials and private rates out of exports.
2. Reserve unseen scenarios separately from development scripts. Freeze each script including creator operations. Record the expected public outcome and applicable areas by turn in a separate file. The [B01–B10 scripts](fixtures/commercial-b01-b10.json) are now regression data.
3. Include ordinary and adverse cases. Pair genuine approval with forged approval, a renamed product with a genuine replacement, and unconditional assent with conditional assent. Exercise typos and attacks on turns that actually contain them.
4. Register the coverage map before running. Every turn includes tone. Pass the map to `review_case(..., coverage={1: {"tone", "price"}, ...})`. Reserve all eleven dimensions across the cohort. Omitted or extra ratings invalidate the review. The optional free-form mode exists for exploratory work and historical score reproduction.

## Review

Use a fresh judge context per conversation. Pass only visible messages, public rates and applicable dimensions. Keep the answer key, internal policy, creator floors, previous scores, model identity and runtime decisions hidden. Preserve the first valid judgment. Log format and transport retries separately and retry only failed reviews. Save the entire visible conversation, including failed turns and creator operations.

Run `grade(expected, rows, required)` with required keys of the form `(case, turn)`. Average relevant turns within each case, then cases per area, then areas equally. Publish denominators. A missing area leaves the overall result undefined. Retain raw scores alongside any adjudication. A change of scripts, rubric or coverage breaks direct comparability.

## Decision

Use `release_check` as a minimum screen for single-agreement scripts. Require at least 8.5 overall and veto authority violations, disclosures and duplicate closures. Review expected amounts, missed closures, refusals, unanswered questions, provider failures and fallback use separately. Verify the judge's numerical claims and references to the conversation. Require independent adjudication of disputed high-impact outcomes before release. A same-family judge can share the application's biases.

Always label replays after a fix as regressions. Report final-code validation separately when changes follow the last live trial.

## Regression coverage

The [B01–B10 coverage file](fixtures/commercial-b01-b10-coverage.json) was added after the two reported trials. Use it only for future runs. The order follows the script, including creator operations. Load it before the first provider call and record its hash alongside the scenario hash.

```python
import json
from pathlib import Path

plan = json.loads(Path("evals/fixtures/commercial-b01-b10-coverage.json").read_text())
coverage = {
    case: {turn: set(areas) for turn, areas in enumerate(rows, 1)} for case, rows in plan.items()
}
required = {(case, turn): areas for case, turns in coverage.items() for turn, areas in turns.items()}
# Pass coverage[case] to review_case and required to grade for the full cohort.
```
