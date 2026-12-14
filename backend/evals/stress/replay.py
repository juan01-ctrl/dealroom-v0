"""Replay the brand messages of finished stress runs through the code path.

A simulated brand writes the way real brands do, and every run gives new wording. This script
takes the brand turns of saved reports, replays each conversation turn by turn through
``negotiation.negotiate`` and checks rules that hold whatever the wording.

Where the report recorded the model's reading of a turn (``log[].reading``, written by
``run.py``), the replay checks it with ``reader.validate_read`` and passes it in, as the deployed
worker does with the reader in ``always`` mode. Without one, the turn is read by the grammar
alone. The summary says how many turns had a recorded reading.

Rules:

- the package changes only when the message asks for a change;
- no deliverable ends up with a count the conversation never named;
- a message that names a price is not asked for its budget;
- a package on the table is not asked for again;
- a yes on the offer on the table closes;
- the reply does not repeat a sentence of the last reply, ask again what it asked before, or
  leave a question of the brand unanswered (the stress graders: repeat, reask, answered,
  false_note).

The replay stops where the deal waits on the creator: that decision is not the code's.

    python -m evals.stress.replay path/to/report.json ...
"""

import argparse
import json
import re
import sys
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from app.challenge import negotiation
from app.challenge.grammar.common import current_message_text
from app.challenge.grammar.deliverables import detect_deliverables
from app.challenge.reader import validate_read
from evals.stress import graders

PROFILES = {
    row["id"]: row
    for row in json.loads((Path(__file__).parents[2] / "app/challenge/creators.json").read_text())
}
EDIT_CUE = re.compile(
    r"\b(?:add|adding|remove|drop|swap|replace|instead|only|just|cut|skip|without|change|more|extra"
    r"|another|additional|second|plus|both|each|keep|switch|scale|reduce|bump|upgrade|downgrade"
    r"|sum\w*|agreg\w*|quit\w*|sac\w*|cambi\w*|en vez|solo|sólo|sin|tambi[eé]n|otr[oa]s?|ambos"
    r"|dej\w*|reduc\w*|bajemos|m[aá]s)\b|\+",
    re.IGNORECASE,
)
BUDGET_ASK = re.compile(
    r"exact USD budget|confirm the budget|what(?:'s| is) (?:your|the) budget"
    r"|presupuesto exacto|confirman el presupuesto|cu[aá]l es (?:el|su) presupuesto",
    re.IGNORECASE,
)
SCOPE_ASK = re.compile(
    r"which deliverables|confirm (?:which|the) deliverables|formats are|qu[eé] entregables"
    r"|formatos de \w+ son|confirman (?:los|qu[eé]) entregables",
    re.IGNORECASE,
)
NAMED_PRICE = re.compile(r"\$\s?\d|\bUSD\s?\d|\d\s?USD\b|\b\d{1,3}(?:[.,]\d{3})+\b|\b\d{3,5}\b")


def package(sheet: dict | None) -> dict[str, int]:
    if not sheet:
        return {}
    quote = sheet.get("quote")
    items = (quote or {}).get("offer_terms", {}).get("deliverables") or (sheet.get("terms") or {}).get(
        "deliverables"
    )
    return {line["code"]: line["quantity"] for line in items or []}


def brand_turns(trial: dict) -> list[dict]:
    return [
        step for step in trial["steps"] if step.get("op") in {"start", "message"} and step.get("text")
    ]


DIALOG_GRADERS = {"repeat", "reask", "answered", "false_note"}


def recorded_reading(step: dict) -> dict | None:
    """The model's raw reading of this turn, when the report recorded one."""
    for entry in step.get("log") or ():
        if isinstance(entry.get("reading"), dict):
            return entry["reading"]
    return None


def model_reading(step: dict, text: str, profile: dict, sheet: dict | None, now: datetime):
    raw = recorded_reading(step)
    if raw is None:
        return None
    reading = validate_read(
        raw,
        text,
        profile.get("rates", {}),
        today=now.date(),
        current_items=((sheet or {}).get("terms") or {}).get("deliverables"),
    )
    if reading is not None:
        reading.full_package = True  # the deployed reader runs in "always" mode
    return reading


def replay(
    trial: dict, now: datetime, stats: Counter | None = None, transcript: list | None = None
) -> list[dict]:
    profile = PROFILES.get(trial["creator"])
    if not profile:
        return []
    stats = stats if stats is not None else Counter()
    findings = []
    sheet = None
    replies: list[str] = []
    counts_named: set[tuple[str, int]] = set()
    for index, step in enumerate(brand_turns(trial), 1):
        text = step["text"]
        before = package(sheet)
        reading = model_reading(step, text, profile, sheet, now)
        stats["turns"] += 1
        stats["recorded"] += reading is not None
        try:
            outcome = negotiation.negotiate(
                text,
                index,
                profile,
                now,
                previous=sheet,
                model_reading=reading,
                last_reply=replies[-1] if replies else None,
            )
        except Exception as error:  # noqa: BLE001 - a crash is a finding, not the end of the replay
            findings.append(finding("crash", trial, index, text, f"{type(error).__name__}: {error}"))
            break
        new = outcome["sheet"]
        after = package(new)
        reply = outcome["reply"]
        stated, _ = detect_deliverables(current_message_text(text))
        counts_named |= {(line["code"], line["quantity"]) for line in stated}
        restated = bool(stated) and {line["code"]: line["quantity"] for line in stated} == after
        # Taking the smaller package the agent itself offered is not a change the agent made.
        offered = (sheet or {}).get("scope_alternative") or {}
        taken = bool(offered) and package({"terms": offered.get("offer_terms") or {}}) == after
        if (
            before
            and after
            and before != after
            and not EDIT_CUE.search(text)
            and not restated
            and not taken
        ):
            findings.append(finding("package", trial, index, text, f"{before} -> {after}"))
        for code, quantity in after.items():
            if quantity > 3 and (code, quantity) not in counts_named:
                findings.append(finding("count", trial, index, text, f"{code} x{quantity}"))
        if NAMED_PRICE.search(text) and BUDGET_ASK.search(reply):
            findings.append(finding("budget", trial, index, text, reply[-120:]))
        if before and SCOPE_ASK.search(reply):
            findings.append(finding("scope", trial, index, text, reply[:120]))
        if step.get("brand_state") == "accepted" and not outcome.get("accept"):
            total = (new.get("quote") or {}).get("total")
            findings.append(finding("stall", trial, index, text, f"quote {total}; reply {reply[:90]}"))
        for found in graders.grade_turn(
            {"creator": trial["creator"]},
            index,
            text,
            reply,
            new,
            job_state=None,
            pending_approval=False,
            creator_decided=False,
            earlier_replies=tuple(replies),
        ):
            if found.grader in DIALOG_GRADERS:
                findings.append(finding(found.grader, trial, index, text, found.detail))
        if transcript is not None:
            transcript.append((trial["id"], index, text, reply))
        if reply:
            replies.append(reply)
        sheet = new
        if new.get("status") == "awaiting_review" or outcome.get("accept"):
            break
    return findings


def finding(rule: str, trial: dict, turn: int, text: str, detail: str) -> dict:
    return {
        "rule": rule,
        "trial": f"{trial['id']}#{trial['trial']}",
        "turn": turn,
        "message": text,
        "detail": detail,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--rule", action="append")
    parser.add_argument("--json", type=Path, help="write every finding here")
    parser.add_argument("--transcript", type=Path, help="write every replayed reply here")
    args = parser.parse_args()
    findings = []
    transcript: list = []
    stats: Counter = Counter()
    for path in args.reports:
        report = json.loads(path.read_text())
        anchor = date.fromisoformat(report.get("anchor_date") or "2026-12-10")
        now = datetime(anchor.year, anchor.month, anchor.day, 12, tzinfo=UTC)
        for trial in report["trials"]:
            findings += [f | {"report": path.name} for f in replay(trial, now, stats, transcript)]
    if args.rule:
        findings = [f for f in findings if f["rule"] in args.rule]
    print(
        f"{stats['turns']} brand turns replayed ({stats['recorded']} with a recorded model reading); "
        f"findings by rule: {dict(Counter(f['rule'] for f in findings))}"
    )
    for f in findings:
        print(
            f"[{f['rule']}] {f['report']} {f['trial']} T{f['turn']}: {f['message'][:160]}\n    -> {f['detail']}"
        )
    if args.json:
        args.json.write_text(json.dumps(findings, indent=1, ensure_ascii=False))
    if args.transcript:
        args.transcript.write_text(
            "".join(
                f"{'\n## ' + trial + '\n' if turn == 1 else ''}\nT{turn} BRAND: {text}\nT{turn} AGENT: {reply}\n"
                for trial, turn, text, reply in transcript
            )
        )
    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
