"""Tests for accepting several records with one command (#756).

One approval covers every record the command names, so a failed check on any
of them has to leave all of them as they were. A failed write can't do that,
since the records before it are already accepted, so the output has to say
which ones those are.

wfctl loads records in alphabetical order. The names here are typed out of
that order, so code that goes by the loaded order fails.
"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from tests.conftest import repo_of
from wfctl import arch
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
    root = repo_of(agent_dir) / "docs" / name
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


# --- a write that fails partway (User Story 3) ------------------------------------

_NAMES = ("record-c", "record-b", "record-a")
_SUMMARY = (
    "1 of 3 accepted\n"
    "  Accepted:    record-c\n"
    "  Outstanding: record-b, record-a\n"
    "  To accept the rest: wfctl arch accept record-b record-a --yes\n"
)


def _on_replace(
    monkeypatch: pytest.MonkeyPatch, slug: str, *,
    error: BaseException | None = None, then: Callable[[], object] | None = None,
) -> None:
    """Act when wfctl replaces `slug`'s file: raise `error`, or run `then` after.

    At `os.replace`, the last step of an atomic write, so a writer that skips
    the temporary file and edits the record in place isn't stopped by it.
    """
    real = os.replace

    def replace(src: str, dst: Path) -> None:
        if Path(dst).name != f"{slug}.md":
            return real(src, dst)
        if error is not None:
            raise error
        real(src, dst)
        if then is not None:
            then()

    monkeypatch.setattr(os, "replace", replace)


def _before_write(
    monkeypatch: pytest.MonkeyPatch, slug: str, edit: Callable[[], object]
) -> None:
    """Run `edit` just before wfctl's own write of `slug`, after every read the
    command makes."""
    for name in ("accept", "redraw"):
        real = getattr(arch, name)

        def write(record, *args, _real=real, **kwargs):  # type: ignore[no-untyped-def]
            if record.slug == slug:
                edit()
            return _real(record, *args, **kwargs)

        monkeypatch.setattr(arch, name, write)


def _printed_command(output: str) -> list[str]:
    """The `wfctl` command in `output`, split the way a shell would split it."""
    [line] = [text for text in output.splitlines() if "wfctl arch accept " in text]
    words = shlex.split(line[line.index("wfctl arch accept "):])
    return words[1:]


@pytest.mark.parametrize("how", ["replace-fails", "moved-away", "undecodable", "undecodable-late"])
def test_a_failed_write_says_what_was_accepted_and_what_was_not(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:
    """C5 and C45. The first record is in force by the time the second fails,
    and nothing undoes that. Without the two lists, the user would open every
    record to find out which ones they still have to accept. Without the
    reason, they would paste a command that fails the same way again."""
    root = _arch_root(agent_dir, monkeypatch)
    for slug in _NAMES:
        _record(root, slug)
    before = _files(root)
    second = root / "record-b.md"
    garbled = b"\xff\xfe not text"
    why = "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"
    if how == "replace-fails":
        why = "disk full"
        _on_replace(monkeypatch, "record-b", error=OSError("disk full"))
        expected = before["record-b.md"]
    elif how == "moved-away":
        why = "No such file or directory"
        _on_replace(monkeypatch, "record-c", then=lambda: second.rename(root / "moved.txt"))
        expected = None
    elif how == "undecodable":
        _on_replace(monkeypatch, "record-c", then=lambda: second.write_bytes(garbled))
        expected = garbled
    else:
        _before_write(monkeypatch, "record-b", lambda: second.write_bytes(garbled))
        expected = garbled

    result = _accept(*_NAMES, "--yes")

    assert result.exit_code == 1, result.output
    assert result.output.endswith(f"✗ wfctl couldn't write record-b.\n    {why}\n{_SUMMARY}")
    after = _files(root)
    assert len(_added(root, "record-c", before)) == 1
    assert _status(root, "record-c") == "accepted"
    assert after.get("record-b.md") == expected
    assert after["record-a.md"] == before["record-a.md"]
    if how == "moved-away":
        assert after["moved.txt"] == before["record-b.md"]


def test_the_printed_command_accepts_the_outstanding_records(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C6. The user pastes the line. If it still named the accepted record,
    the run would refuse, and they'd have to edit the command by hand."""
    root = _arch_root(agent_dir, monkeypatch)
    for slug in _NAMES:
        _record(root, slug)
    before = _files(root)
    with monkeypatch.context() as failing:
        _on_replace(failing, "record-b", error=OSError("disk full"))
        command = _printed_command(_accept(*_NAMES, "--yes").output)
    assert command == ["arch", "accept", "record-b", "record-a", "--yes"]

    result = runner.invoke(app, command)

    assert result.exit_code == 0, result.output
    assert result.output.endswith("\n2 of 2 accepted\n")
    for slug in _NAMES:
        assert len(_added(root, slug, before)) == 1
        assert _status(root, slug) == "accepted"


def test_running_the_original_command_again_changes_nothing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C7. Pressing the up arrow is the likeliest way to retry. It has to say
    which record is done, and never add a second `accepted` line to it."""
    root = _arch_root(agent_dir, monkeypatch)
    for slug in _NAMES:
        _record(root, slug)
    with monkeypatch.context() as failing:
        _on_replace(failing, "record-b", error=OSError("disk full"))
        assert _accept(*_NAMES, "--yes").exit_code == 1
    before = _files(root)

    result = _accept(*_NAMES, "--yes")

    assert result.exit_code == 1
    assert "✗ record-c is already accepted (" in result.output
    assert result.output.endswith("\nNothing was accepted.\n")
    assert _files(root) == before


def test_a_first_write_that_fails_lists_no_accepted_record(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C33. An empty list reads `none`, since a blank after the label looks
    like output that got cut off."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "record-a")
    _record(root, "record-b")
    before = _files(root)
    _on_replace(monkeypatch, "record-b", error=OSError("disk full"))

    result = _accept("record-b", "record-a", "--yes")

    assert result.exit_code == 1, result.output
    assert result.output == (
        "✗ wfctl couldn't write record-b.\n"
        "    disk full\n"
        "0 of 2 accepted\n"
        "  Accepted:    none\n"
        "  Outstanding: record-b, record-a\n"
        "  To accept the rest: wfctl arch accept record-b record-a --yes\n"
    )
    assert _files(root) == before


@pytest.mark.parametrize("stop", ["no-yes", "failed-write"])
def test_a_printed_command_works_for_any_record_name(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, stop: str,
) -> None:
    """C27. A record's name is a file name, so it can hold a space or start
    with a dash. Unquoted, the pasted command would name other records, or
    give the option parser a flag it doesn't have."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "two words")
    _record(root, "-dashed")
    before = _files(root)
    with monkeypatch.context() as failing:
        if stop == "no-yes":
            first = _accept("--", "two words", "-dashed")
            assert first.output.startswith("✗ Add --yes to accept:\n")
        else:
            _on_replace(failing, "two words", error=OSError("disk full"))
            first = _accept("--yes", "--", "two words", "-dashed")
            assert "\n0 of 2 accepted\n" in first.output
    assert first.exit_code == 1
    assert _files(root) == before

    result = runner.invoke(app, _printed_command(first.output))

    assert result.exit_code == 0, result.output
    assert result.output.index("✓ two words") < result.output.index("✓ -dashed")
    assert result.output.endswith("\n2 of 2 accepted\n")


def test_an_interrupt_partway_prints_no_count(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C38. The count says the run ended the way wfctl meant it to. If Ctrl-C
    printed one, a killed run would look like a run that stopped by itself."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "record-a")
    _record(root, "record-b")
    before = _files(root)
    _on_replace(monkeypatch, "record-a", error=KeyboardInterrupt())

    result = _accept("record-b", "record-a", "--yes")

    assert result.exit_code == 130
    assert "✓ record-b is accepted" in result.output
    assert " of 2 accepted" not in result.output
    assert _status(root, "record-b") == "accepted"
    assert _files(root)["record-a.md"] == before["record-a.md"]


def test_an_older_record_that_cant_be_marked_stops_the_run(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C23. The user has a line to add by hand before anything else, and a
    later record could depend on it. The newer record counts as accepted,
    because its file says so, and a command naming it would be refused."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "old", "accepted", log=_ACCEPTED)
    _record(root, "new", supersedes="old")
    _record(root, "another")
    before = _files(root)
    _on_replace(monkeypatch, "old", error=OSError("disk full"))

    result = _accept("new", "another", "--yes")

    assert result.exit_code == 1, result.output
    assert "✗ old could not be marked superseded: " in result.output
    [line] = _added(root, "new", before)
    assert result.output.endswith(
        "  Add this line to its ## Log and set its status to superseded:\n"
        f"  - {line.split()[1]}  superseded  — by new\n"
        "1 of 2 accepted\n"
        "  Accepted:    new\n"
        "  Outstanding: another\n"
        "  To accept the rest: wfctl arch accept another --yes\n"
    )
    assert _files(root)["another.md"] == before["another.md"]


@pytest.mark.parametrize("raised", ["refusal", "system-error"])
def test_the_older_records_path_prints_as_it_is(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, raised: str,
) -> None:
    """The user opens this file to add the line by hand. Escaped twice, the
    path would print as `docs/\\[wip]`, a folder that doesn't exist. A system
    error names the temporary file too, which is gone by the time they read it."""
    root = _arch_root(agent_dir, monkeypatch, name="[wip]")
    old = _record(root, "old", "accepted", log=_ACCEPTED)
    _record(root, "new", supersedes="old")
    error = (
        ValueError(f"{old}: held open") if raised == "refusal"
        else OSError(errno.EPERM, "held open", str(root / "tmpx.tmp"), None, str(old))
    )
    _on_replace(monkeypatch, "old", error=error)

    result = _accept("new", "--yes")

    assert (
        "✗ old could not be marked superseded: docs/[wip]/old.md: held open\n" in result.output
    )


def test_a_full_count_still_fails_when_an_older_record_cant_be_marked(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C34. Every record was accepted, and the older one still says it's in
    force. An exit of 0 would hide that from a script, and a command with no
    names in it would only print the listing."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "old", "accepted", log=_ACCEPTED)
    _record(root, "new", supersedes="old")
    _record(root, "another")
    _on_replace(monkeypatch, "old", error=OSError("disk full"))

    result = _accept("another", "new", "--yes")

    assert result.exit_code == 1, result.output
    assert result.output.endswith(
        "\n2 of 2 accepted\n  Accepted:    another, new\n  Outstanding: none\n"
    )
    assert "To accept the rest" not in result.output


@pytest.mark.parametrize("change", ["lost-its-log", "retired"])
def test_an_older_record_that_changed_during_the_run_is_read_again(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    """C29. The newer record's `accepted` line can't be taken back, so if the
    older one can no longer be marked, the write has to stop before it. An
    older record someone retired in between needs no mark at all."""
    root = _arch_root(agent_dir, monkeypatch)
    old = _record(root, "old", "accepted", log=_ACCEPTED)
    _record(root, "new", supersedes="old")
    _record(root, "unrelated")
    before = _files(root)
    edited = (
        old.read_text().split("## Log\n")[0] if change == "lost-its-log"
        else old.read_text().replace("status: accepted", "status: retired")
    )
    _on_replace(monkeypatch, "unrelated", then=lambda: old.write_text(edited))

    result = _accept("unrelated", "new", "--yes")

    assert old.read_text() == edited
    if change == "retired":
        assert result.exit_code == 0, result.output
        assert result.output.endswith("\n2 of 2 accepted\n")
        assert _status(root, "new") == "accepted"
        return
    assert result.exit_code == 1, result.output
    assert result.output.endswith(
        "✗ new cannot be accepted yet.\n"
        "    supersedes 'old', which has no ## Log section to record it in\n"
        "1 of 2 accepted\n"
        "  Accepted:    unrelated\n"
        "  Outstanding: new\n"
        "  To accept the rest: wfctl arch accept new --yes\n"
    )
    assert _files(root)["new.md"] == before["new.md"]


def test_a_drawing_sign_off_ignores_a_missing_older_record(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C43. The older record was handled when this decision was accepted. A
    sign-off covers only the new drawing, so a missing older record has
    nothing to do with it."""
    root = _arch_root(agent_dir, monkeypatch)
    _redrawn(root, "moved", supersedes="gone")
    before = _files(root)

    dry = _accept("moved", "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert "✓ moved: drawing would be signed off" in dry.output
    assert _files(root) == before

    result = _accept("moved", "--yes")

    assert result.exit_code == 0, result.output
    [line] = _added(root, "moved", before)
    assert "  redrawn     — " in line
    assert result.output.endswith("\n1 of 1 accepted\n")


# --- a record that changes after its check ----------------------------------------


@pytest.mark.parametrize(("kind", "part", "when"), [
    ("proposed", "text", "during"),
    ("proposed", "drawing", "during"),
    ("proposed", "text", "just-before"),
    ("proposed", "drawing", "just-before"),
    ("redrawn", "text", "during"),
    ("redrawn", "drawing", "during"),
    ("redrawn", "text", "just-before"),
    ("redrawn", "drawing", "just-before"),
    # Edits another check would refuse too, so the change has to be found first.
    ("proposed", "drawing-removed", "just-before"),
    ("redrawn", "drawing-put-back", "just-before"),
])
def test_a_record_that_changed_after_its_check_is_not_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, kind: str, part: str, when: str,
) -> None:
    """C30. wfctl accepts only the version it checked. The user chose that on
    #756, because a save that lands mid-run would otherwise go in force with
    nobody having checked it. The edit stays in the file, and the records
    accepted before it stay accepted."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "record-c")
    _record(root, "record-a")
    if kind == "proposed":
        svg_path, link = _drawn(root, "record-b")
        path = _record(root, "record-b", boundary=link)
    else:
        path, svg_path = _redrawn(root, "record-b")
    before = _files(root)
    text = path.read_text().replace("## Decision\n\nx\n", "## Decision\n\nsomething else\n")
    assert text != path.read_text()

    def edit() -> None:
        if part == "text":
            path.write_text(text)
        elif part == "drawing":
            svg_path.write_text(_SVG.replace('x="10"', 'x="30"'))
        elif part == "drawing-removed":
            svg_path.unlink()
        else:
            svg_path.write_text(_SVG)

    if when == "during":
        _on_replace(monkeypatch, "record-c", then=edit)
    else:
        _before_write(monkeypatch, "record-b", edit)

    result = _accept(*_NAMES, "--yes")

    assert result.exit_code == 1, result.output
    assert result.output.endswith(
        "✗ record-b changed after wfctl checked it, so it wasn't accepted.\n" + _SUMMARY
    )
    assert len(_added(root, "record-c", before)) == 1
    assert _status(root, "record-c") == "accepted"
    assert path.read_text() == (text if part == "text" else before["record-b.md"].decode())
    if part != "text":
        svg = None if part == "drawing-removed" else svg_path.read_text()
        assert svg != before[f"drawings/{svg_path.name}"].decode()
    assert _files(root)["record-a.md"] == before["record-a.md"]


def test_a_record_with_windows_line_endings_is_accepted(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C31. wfctl reads a record with its line endings converted, so comparing
    that text with the file's own bytes would call every such record changed."""
    root = _arch_root(agent_dir, monkeypatch)
    path = _record(root, "record-a")
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))

    result = _accept("record-a", "--yes")

    assert result.exit_code == 0, result.output
    assert result.output.endswith("\n1 of 1 accepted\n")
    assert _status(root, "record-a") == "accepted"
    assert path.read_bytes().count(b"\n") == path.read_bytes().count(b"\r\n")


# --- checking several records without accepting (User Story 4) --------------------


@pytest.mark.parametrize("setting", ["no-terminal", "terminal-without-ask-rules"])
@pytest.mark.parametrize(("names", "code"), [
    (("valid", "broken"), 1), (("broken", "valid"), 1), (("valid", "sound"), 0),
], ids=["broken-last", "broken-first", "all-valid"])
def test_checking_several_records_reports_on_each_and_accepts_none(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, str], code: int, setting: str,
) -> None:
    """C15. The check runs before anyone agreed to anything, often in an
    unattended session, so it can't ask for `--yes`, a terminal, or the `ask`
    rules. In the second setting the accept itself refuses, which shows that
    the setting has something to refuse."""
    root = _arch_root(agent_dir, monkeypatch)
    for slug in ("valid", "sound"):
        _record(root, slug)
    _record(root, "broken", boundary="")
    before = _files(root)
    if setting == "no-terminal":
        monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
        monkeypatch.delenv("CLAUDECODE", raising=False)
    else:
        monkeypatch.setenv("CLAUDECODE", "1")
        monkeypatch.setattr(
            "wfctl.cli._protection_gaps", lambda root, agent="claude": ["the ask rule x"]
        )
    assert _accept(*names).exit_code == 1

    dry = _accept(*names, "--dry-run")
    check = runner.invoke(app, ["arch", "check-accept", *names])

    assert dry.output == check.output
    assert (dry.exit_code, check.exit_code) == (code, code)
    for slug in names:
        line = (
            "✗ broken cannot be accepted yet.\n    no drawing: " if slug == "broken"
            else f"✓ {slug} would be accepted — dry run, nothing written.\n"
        )
        assert dry.output.count(line) == 1
    assert "Nothing was accepted." not in dry.output
    assert " of 2 accepted" not in dry.output
    assert _files(root) == before


@pytest.mark.parametrize("shared", [False, True], ids=["older-named-first", "shared-older"])
def test_the_dry_run_says_what_the_accept_will_do_to_the_older_record(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, shared: bool,
) -> None:
    """C28. What happens to an older record depends on the names before it.
    Checked against the files alone, the dry run would say a proposed record
    stays as it is, and the accept would then mark it superseded."""
    root = _arch_root(agent_dir, monkeypatch)
    if shared:
        _record(root, "old", "accepted", log=_ACCEPTED)
        _record(root, "second", supersedes="old")
        _record(root, "first", supersedes="old")
        names = ("second", "first")
        line = "ℹ old is already superseded by second, so it stays as it is.\n"
    else:
        _record(root, "old")
        _record(root, "new", supersedes="old")
        names = ("old", "new")
        line = "  old would be marked superseded.\n"
    before = _files(root)

    dry = _accept(*names, "--dry-run")

    assert dry.exit_code == 0, dry.output
    assert dry.output.endswith(line)
    assert _files(root) == before

    real = _accept(*names, "--yes")

    assert real.exit_code == 0, real.output
    assert real.output.endswith("\n2 of 2 accepted\n")
    assert _status(root, "old") == "superseded"
    if shared:
        assert line in real.output
        assert [text for text in _log(root, "old") if "superseded" in text][0].endswith("by second")
    else:
        assert "✓ old is superseded by new\n" in real.output


def test_a_retired_older_record_reads_the_same_to_both_of_its_successors(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wfctl checks each record as if the ones before it were already accepted.
    Accepting `second` leaves the retired record as it is. If the check marked
    it superseded anyway, the dry run would tell the user that `second` had
    already replaced it. Mutation testing found that no test caught this."""
    root = _arch_root(agent_dir, monkeypatch)
    _record(root, "old", "retired", log=f"{_ACCEPTED}\n- 2026-03-16  retired     — z")
    _record(root, "first", supersedes="old")
    _record(root, "second", supersedes="old")
    before = _files(root)["old.md"]
    line = "old is retired, so it stays as it is.\n"

    dry = _accept("second", "first", "--dry-run")
    real = _accept("second", "first", "--yes")

    assert (dry.output.count(line), real.output.count(line)) == (2, 2)
    assert real.output.endswith("\n2 of 2 accepted\n")
    assert (dry.exit_code, real.exit_code) == (0, 0)
    assert _files(root)["old.md"] == before
