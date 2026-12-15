"""Every review report is found through `ReviewFolders` (#1175).

Reports live in a private folder, and `run.json` stays in the state dir. A
reader that builds a report's path itself looks in only one of the two, and
reports "no report" for a review that finished. A writer that does it puts the
report back in the state repository, which syncs.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import wfctl

PACKAGE = Path(wfctl.__file__).parent
OWNER = PACKAGE / "evidence" / "_folders.py"

# A name only a file or folder under `reviews/` has.
_REVIEW_NAMES = {"reviews", "run.json", "findings.json", "brief.md", "last-reviewed.json", "start.lock"}
# The modules that handle runs. Elsewhere `f"{slug}.md"` names a record or a
# skill, so only here does it name a report.
_HANDLES_RUNS = ("_review.py", "_review_gate.py", "evidence/")


def _text(node: ast.expr) -> str:
    """A string or f-string's text, with `{}` for each value it fills in."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return ""


def _builds_review_path(node: ast.AST, handles_runs: bool) -> bool:
    """Whether `node` joins or globs a path that belongs under `reviews/`."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts = [node.right]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
        "glob", "rglob", "joinpath", "with_name",
    ):
        parts = list(node.args)
    else:
        return False
    for part in parts:
        # The brief's file name has a constant of its own.
        name = part.id if isinstance(part, ast.Name) else part.attr if isinstance(part, ast.Attribute) else ""
        text = _text(part)
        if name == "BRIEF_FILE" or _REVIEW_NAMES & set(text.split("/")):
            return True
        if handles_runs and text.startswith("{}") and text.endswith(".md"):
            return True
    return False


def _found_in(source: str, handles_runs: bool) -> list[int]:
    return [
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.expr) and _builds_review_path(node, handles_runs)
    ]


@pytest.mark.parametrize("line", [
    'agent_dir / "reviews" / group',
    'agent_dir.glob("reviews/*/runs/*/run.json")',
    'run.path / f"{slot}.md"',
    'run.path / f"{slot}.before-format.md"',
    'folder / "findings.json"',
    "path / BRIEF_FILE",
])
def test_the_scan_sees_each_way_a_report_path_was_built(line: str) -> None:
    """The scan below passes on a module it can't read as well as on a clean
    one, so each form the code used before #1175 has to be seen here first."""
    assert _found_in(line, handles_runs=True)


def test_only_the_folders_module_builds_a_path_under_reviews() -> None:
    """Eleven places built a report's path before #1175. One that's missed when
    the reports move gives a wrong answer with no error."""
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == OWNER:
            continue
        name = path.relative_to(PACKAGE).as_posix()
        handles_runs = name.startswith(_HANDLES_RUNS)
        found += [f"{name}:{n}" for n in _found_in(path.read_text(encoding="utf-8"), handles_runs)]
    assert found == []
