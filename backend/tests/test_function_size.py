"""No function in the app grows past 150 lines.

negotiate_turn reached 575 lines and build_graph 587 before they were split: past that size every
fix interacts with every branch. The functions still over the limit are listed with their size
today. They may shrink, never grow, and a function that drops under the limit leaves the list.
"""

import ast
from pathlib import Path

LIMIT = 150
APP = Path(__file__).resolve().parents[1] / "app"
# Over the limit when the rule was added: split them when they are next changed.
GRANDFATHERED = {
    "challenge/agreements.py:submit": 176,
    "challenge/api.py:create_app": 223,
    "challenge/negotiation.py:read_turn": 211,
    "challenge/negotiation.py:price": 179,
    "challenge/negotiation.py:cover_questions": 188,
    "challenge/negotiation.py:quote_reply": 153,
    "challenge/negotiation.py:read_and_price": 205,
    "challenge/terms.py:parse_scope_edit": 160,
    "challenge/terms.py:term_patch": 277,
    "challenge/workflow.py:process_one": 156,
}


def function_sizes():
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{path.relative_to(APP).as_posix()}:{node.name}"
                yield name, (node.end_lineno or node.lineno) - node.lineno + 1


def test_no_function_grows_past_the_limit():
    sizes = dict(function_sizes())
    too_long = {
        name: size for name, size in sizes.items() if size > max(LIMIT, GRANDFATHERED.get(name, 0))
    }
    assert not too_long, f"split these functions (limit {LIMIT} lines): {too_long}"


def test_the_grandfathered_list_only_shrinks():
    sizes = dict(function_sizes())
    stale = {name for name in GRANDFATHERED if sizes.get(name, 0) <= LIMIT}
    assert not stale, f"now under the limit, remove from GRANDFATHERED: {sorted(stale)}"
