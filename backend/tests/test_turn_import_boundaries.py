"""Lower stages cannot import orchestrators or later stages, even lazily."""

import ast
from pathlib import Path

CHALLENGE = Path(__file__).resolve().parents[1] / "app" / "challenge"
STAGES = (
    "turn_common",
    "turn_reading",
    "turn_pricing",
    "turn_questions",
    "turn_replies",
    "negotiation",
)


def test_turn_imports_point_downstream_to_dependencies_only():
    for index, stage in enumerate(STAGES):
        later = set(STAGES[index:])
        imports = ast.walk(ast.parse((CHALLENGE / f"{stage}.py").read_text()))
        for node in imports:
            if isinstance(node, ast.ImportFrom):
                names = {node.module.split(".")[-1]} if node.module else {a.name for a in node.names}
                if node.module == "app.challenge":
                    names = {a.name for a in node.names}
            elif isinstance(node, ast.Import):
                names = {a.name.split(".")[-1] for a in node.names}
            else:
                continue
            assert not (names & later), f"{stage}:{node.lineno} imports {names & later}"
