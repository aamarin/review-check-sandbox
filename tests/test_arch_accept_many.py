"""Tests for accepting several records with one command (#756).

One approval covers every record the command names, so a failed check on any
of them has to leave all of them as they were. A failed write can't do that,
since the records before it are already accepted, so the output has to say
which ones those are.

wfctl loads records in alphabetical order. The names here are typed out of
that order, so code that goes by the loaded order fails.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from wfctl.arch import _records as _arch
from wfctl.cli import app

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

_AT_TERMINAL = "confirmed with --yes at a terminal"
_PROPOSED = "- 2026-03-14  proposed    — x"
_ACCEPTED = f"{_PROPOSED}\n- 2026-03-15  accepted    — on #321"
_AMENDED = f"{_ACCEPTED}\n- 2026-03-16  amended     — y"
_FENCE = "```mermaid\nflowchart LR\n  A --> B\n```\n"
_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100">'
    '<text x="10" y="20">writes the file</text></svg>\n'
)
_MOVED = _SVG.replace('x="10"', 'x="20"')
_LISTING = "Proposed, and promotable:"


def _arch_root(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str = "architecture"
) -> Path:
    """The records folder, with the user at their own terminal."""
    root = agent_dir.parent / "docs" / name
    monkeypatch.setenv("WFCTL_ARCH_DIR", str(root))
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    return root


def _record(
    root: Path, slug: str, status: str = "proposed", *,
    log: str = _PROPOSED, supersedes: str = "", boundary: str = _FENCE,
) -> Path:
    """A record that passes every check, unless `boundary` is empty."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    path.write_text(
        f"---\nstatus: {status}\ndiagram: data-flow\n"
        + (f"supersedes: {supersedes}\n" if supersedes else "")
        + f"---\n\n# {slug}\n\n## Decision\n\nx\n\n## Boundary\n\n{boundary}\n## Log\n\n{log}\n"
    )
    return path


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _drawn(root: Path, slug: str, svg: str = _SVG) -> tuple[Path, str]:
    """Write an SVG for `slug`, and return its path and the line that links it."""
    svg_path = root / "drawings" / f"{slug}-data-flow.svg"
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(svg)
    return svg_path, f"![the flow](drawings/{svg_path.name})\n"


def _redrawn(root: Path, slug: str, *, supersedes: str = "") -> tuple[Path, Path]:
    """An accepted record whose drawing changed since the user signed it off."""
    svg_path, link = _drawn(root, slug, _MOVED)
    log = f"{_ACCEPTED} · drawing drawings/{svg_path.name} sha256:{_sha(_SVG)}"
    path = _record(root, slug, "accepted", log=log, boundary=link, supersedes=supersedes)
    return path, svg_path


def _files(root: Path) -> dict[str, bytes]:
    """Every file in the folder, drawings included, so a stray write shows."""
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def _log(root: Path, slug: str) -> list[str]:
    text = (root / f"{slug}.md").read_text()
    return text.split("## Log\n", 1)[1].strip().splitlines()


def _added(root: Path, slug: str, before: dict[str, bytes]) -> list[str]:
    """The `Log` lines the run added, with every earlier line still in place."""
    old = before[f"{slug}.md"].decode().split("## Log\n", 1)[1].strip().splitlines()
    new = _log(root, slug)
    assert new[: len(old)] == old
    return new[len(old):]


def _status(root: Path, slug: str) -> str:
    return _arch.parse_record(root / f"{slug}.md").status


def _accept(*args: str) -> Result:
    return runner.invoke(app, ["arch", "accept", *args])


# --- several records in one run (User Story 1) ------------------------------------


def test_every_named_record_is_accepted_in_the_order_named(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1. The issue: accepting three records took three commands and three
    approvals. The whole output is compared, so a missing line, an extra one,
    or the loaded order fails. `record-c` could be accepted too and nobody
    named it, so it has to stay as it was."""
    root = _arch_root(agent_dir, monkeypatch)
    for slug in ("record-a", "record-b", "record-c"):
        _record(root, slug)
    before = _files(root)

    result = _accept("record-b", "record-a", "--yes")

    assert result.exit_code == 0, result.output
    [line_b] = _added(root, "record-b", before)
    [line_a] = _added(root, "record-a", before)
    for line in (line_a, line_b):
        assert re.fullmatch(rf"- \d{{4}}-\d{{2}}-\d{{2}}  accepted    — {_AT_TERMINAL}", line)
    assert result.output == (
        f"✓ record-b is accepted — {_AT_TERMINAL}\n  Logged: {line_b}\n"
        f"✓ record-a is accepted — {_AT_TERMINAL}\n  Logged: {line_a}\n"
        "2 of 2 accepted\n"
    )
    assert _status(root, "record-a") == _status(root, "record-b") == "accepted"
    assert _files(root)["record-c.md"] == before["record-c.md"]


@pytest.mark.parametrize("failing_first", [True, False], ids=["first", "last"])
@pytest.mark.parametrize("kind", ["no-drawing", "misspelled"])
def test_one_failing_record_accepts_none_of_them(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, kind: str, failing_first: bool,
) -> None:
    """C2. The user approved the set they named. Accepting the ones that pass
    would put part of it in force, and leave them to work out which part."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "one-store")
    _record(root, "a-decision", boundary="" if kind == "no-drawing" else _FENCE)
    failing = "a-decision" if kind == "no-drawing" else "a-decisoin"
    before = _files(root)

    names = [failing, "one-store"] if failing_first else ["one-store", failing]
    result = _accept(*names, "--yes")

    assert result.exit_code == 1, result.output
    if kind == "no-drawing":
        assert "✗ a-decision cannot be accepted yet.\n    no drawing: " in result.output
    else:
        assert (
            "✗ No record 'a-decisoin' — did you mean one of these?\n    a-decision\n"
            in result.output
        )
    assert "one-store" not in result.output
    assert result.output.endswith("\nNothing was accepted.\n")
    assert _files(root) == before


def test_every_failing_record_prints_its_problem_in_one_run(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C3. Stopping at the first failure would send the user back once for
    each record they still have to fix."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "no-picture", boundary="")
    _record(root, "in-force", "accepted", log=_ACCEPTED)
    before = _files(root)

    result = _accept("no-picture", "in-force", "--yes")

    assert result.exit_code == 1, result.output
    first = result.output.index("✗ no-picture cannot be accepted yet.")
    second = result.output.index("✗ in-force is already accepted (2026-03-15).")
    assert first < second < result.output.index("Nothing was accepted.")
    assert result.output.count("Nothing was accepted.") == 1
    assert _files(root) == before


def test_a_name_given_twice_counts_once_at_its_first_position(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8. Without this, the second mention fails its check, since the first
    one already accepted the record, and the whole run is refused."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "record-a")
    _record(root, "record-b")
    before = _files(root)

    result = _accept("record-b", "record-a", "record-b", "--yes")

    assert result.exit_code == 0, result.output
    assert len(_added(root, "record-a", before)) == 1
    assert len(_added(root, "record-b", before)) == 1
    assert result.output.index("✓ record-b") < result.output.index("✓ record-a")
    assert result.output.endswith("\n2 of 2 accepted\n")


@pytest.mark.parametrize("order", [("old", "new"), ("new", "old")], ids=["older-first", "newer-first"])
def test_a_record_and_its_successor_end_as_two_separate_accepts_would(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str],
) -> None:
    """C9. Whether the older record is marked superseded depends on its status
    when the newer one is accepted, and the same run may have just changed it.
    A run that used the status from before would disagree with the one-record
    command, which is what anyone would compare it with."""
    ended = {}
    for name, runs in (("together", [order]), ("apart", [(slug,) for slug in order])):
        root = _arch_root(agent_dir, monkeypatch, name)
        _record(root, "old")
        _record(root, "new", supersedes="old")
        for names in runs:
            result = _accept(*names, "--yes")
            assert result.exit_code == 0, result.output
            assert result.output.endswith(f"{len(names)} of {len(names)} accepted\n")
        # Without the dates, so a run over midnight UTC still compares equal.
        ended[name] = {
            path: re.sub(rb"\d{4}-\d{2}-\d{2}", b"DATE", text)
            for path, text in _files(root).items()
        }

    assert ended["together"] == ended["apart"]
    assert _status(root, "old") == ("superseded" if order[0] == "old" else "accepted")


def test_each_kind_of_record_gets_its_own_log_line_in_one_run(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C24. One approval can cover a new record, an amendment, and a changed
    drawing. Each gets the line it would get alone, and each one counts."""
    root = _arch_root(agent_dir, monkeypatch)
    _redrawn(root, "moved")
    _record(root, "amended", "accepted", log=_AMENDED)
    _record(root, "fresh")
    before = _files(root)

    result = _accept("moved", "fresh", "amended", "--yes")

    assert result.exit_code == 0, result.output
    [moved] = _added(root, "moved", before)
    [fresh] = _added(root, "fresh", before)
    [amended] = _added(root, "amended", before)
    assert f"  redrawn     — {_AT_TERMINAL} · drawing " in moved
    assert fresh.endswith(f"  accepted    — {_AT_TERMINAL}")
    assert amended.endswith(f"  accepted    — {_AT_TERMINAL}")
    assert result.output.endswith("\n3 of 3 accepted\n")


@pytest.mark.parametrize("kind", ["amended", "redrawn"])
def test_an_accepted_record_named_after_its_successor_is_refused(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """C26. Accepting `new` marks `old` superseded, so by the time `old` had
    its turn there would be nothing left to accept. The check has to find that
    before any write, and say which order works."""
    root = _arch_root(agent_dir, monkeypatch)
    if kind == "amended":
        _record(root, "old", "accepted", log=_AMENDED)
    else:
        _redrawn(root, "old")
    _record(root, "new", supersedes="old")
    before = _files(root)
    refusal = (
        "✗ old would already be superseded by new, which you named first.\n"
        "  Name old before it, or leave it out.\n"
    )

    real = _accept("new", "old", "--yes")
    dry = _accept("new", "old", "--dry-run")

    assert real.exit_code == 1, real.output
    assert real.output == f"{refusal}Nothing was accepted.\n"
    assert dry.exit_code == 1, dry.output
    assert dry.output.endswith(refusal)
    assert _files(root) == before


def test_several_unknown_names_print_the_listing_once(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C40. The listing answers "what could I have meant", so one copy after
    every problem is enough. Printed under each unknown name, it would bury
    the record that fails for its own reason."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "no-picture", boundary="")
    _record(root, "waiting")
    before = _files(root)

    result = _accept("zzzz", "no-picture", "qqqq", "--yes")

    assert result.exit_code == 1, result.output
    assert result.output.count(_LISTING) == 1
    listing = result.output.index(_LISTING)
    for problem in (
        "✗ No record 'zzzz'.\n", "✗ no-picture cannot be accepted yet.\n", "✗ No record 'qqqq'.\n",
    ):
        assert result.output.index(problem) < listing
    assert "    waiting\n" in result.output[listing:]
    assert result.output.endswith("\nNothing was accepted.\n")
    assert _files(root) == before


@pytest.mark.parametrize("blank_first", [True, False], ids=["first", "last"])
def test_a_blank_name_beside_a_valid_one_accepts_nothing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, blank_first: bool,
) -> None:
    """C41. An unset shell variable arrives as a blank name. The user meant
    two records, so dropping the blank one would accept half of what they
    asked for and say that it worked."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "record-a")
    before = _files(root)
    names = ["", "record-a"] if blank_first else ["record-a", ""]

    real = _accept(*names, "--yes")
    dry = _accept(*names, "--dry-run")

    for result in (real, dry):
        assert result.exit_code == 1, result.output
        assert "✗ No record ''.\n" in result.output
        assert result.output.count(_LISTING) == 1
    assert real.output.endswith("\nNothing was accepted.\n")
    assert "Nothing was accepted." not in dry.output
    assert _files(root) == before
