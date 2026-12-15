"""Tests for the definition of done: config, run, record, and staleness.

Exists because `implement` used to report complete on the strength of a file the
implementing agent wrote (#69). Every test here asserts on something wfctl
derives itself — an exit code it collected, a sha it read from git — never on an
artifact the agent under test could have produced.

`NO_COLOR` is pinned globally in `conftest.py`; output assertions below rely on
it and do not set it again.
"""
from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from tests.conftest import pre_opened
from wfctl import _verify
from wfctl.cli import app

runner = CliRunner()


def _write_config(root: Path, payload: str) -> None:
    (root / _verify.CONFIG_PATH).write_text(payload)


# --- load_config: every row of contracts/wfctl-json.md -----------------------

def test_absent_config_is_not_an_error(repo_root: Path) -> None:
    """No wfctl.json means no definition of done — the degrade path (FR-002).

    Reported as "nothing configured", never as a problem: a repo that has not
    adopted the feature must see no change at all.
    """
    assert _verify.load_config(repo_root) == ([], [])


@pytest.mark.parametrize(
    "payload",
    ['{}', '{"verify": []}', '{"verify": [], "future": 1}'],
    ids=["empty-object", "empty-list", "unknown-keys-ignored"],
)
def test_config_shapes_that_mean_nothing_configured(repo_root: Path, payload: str) -> None:
    """Three ways of saying the same thing, all of which must degrade quietly."""
    _write_config(repo_root, payload)
    assert _verify.load_config(repo_root) == ([], [])


def test_one_command_loads(repo_root: Path) -> None:
    _write_config(repo_root, '{"verify": [["pytest", "-q"]]}')
    assert _verify.load_config(repo_root) == ([["pytest", "-q"]], [])


def test_commands_keep_their_declared_order(repo_root: Path) -> None:
    """Order is part of the definition; the record compares by exact equality."""
    _write_config(repo_root, '{"verify": [["a"], ["b"], ["c"]]}')
    commands, errs = _verify.load_config(repo_root)
    assert commands == [["a"], ["b"], ["c"]]
    assert errs == []


@pytest.mark.parametrize(
    "payload",
    [
        '{"verify": "pytest -q"}',
        '{"verify": ["pytest -q"]}',
        '{"verify": [[]]}',
        '{"verify": [["pytest", 3]]}',
        '{"verify": [["ok"], "bad"]}',
        'not json at all',
        '[1, 2, 3]',
    ],
    ids=["string-not-list", "string-element", "empty-argv", "non-string-token",
         "one-good-one-bad", "unparseable", "top-level-not-object"],
)
def test_malformed_config_reports_and_yields_no_commands(repo_root: Path, payload: str) -> None:
    """A half-valid config is not a definition of done.

    Every rejection returns zero commands alongside the problem. Returning the
    parseable half would run a definition of done nobody declared.
    """
    _write_config(repo_root, payload)
    commands, errs = _verify.load_config(repo_root)
    assert commands == []
    assert errs


def test_a_string_command_is_rejected_not_split(repo_root: Path) -> None:
    """Splitting on whitespace is how shell syntax gets in (FR-010).

    The message names the fix, because the reason is not obvious to someone who
    just wants their test command to run.
    """
    _write_config(repo_root, '{"verify": ["pytest && rm -rf /tmp/x"]}')
    commands, errs = _verify.load_config(repo_root)
    assert commands == []
    assert "argv" in errs[0]


def test_an_explicit_shell_is_allowed(repo_root: Path) -> None:
    """The repository may ask for a shell — what it may not do is get one by accident."""
    _write_config(repo_root, '{"verify": [["sh", "-c", "pytest && echo done"]]}')
    commands, errs = _verify.load_config(repo_root)
    assert commands == [["sh", "-c", "pytest && echo done"]]
    assert errs == []


# --- the record --------------------------------------------------------------

def _record(**over: object) -> dict:
    base = {
        "command": [["pytest", "-q"]], "exit": 0, "failed": [],
        "sha": "a" * 40, "dirty": False, "inconclusive": False,
        "at": "2026-08-25T00:00:00Z",
    }
    base.update(over)
    return base


def test_record_round_trips(tmp_path: Path) -> None:
    _verify.write_record(tmp_path, _record())
    assert _verify.load_record(tmp_path) == _record()


def test_absent_record_is_none(tmp_path: Path) -> None:
    assert _verify.load_record(tmp_path) is None


@pytest.mark.parametrize(
    "content",
    ["", "{", "null", "[]", '{"exit": 0}'],
    ids=["empty", "truncated", "json-null", "json-list", "missing-fields"],
)
def test_unusable_record_reads_as_absent(tmp_path: Path, content: str) -> None:
    """Never verified is the safe direction, and it is also the true one.

    A record we cannot fully interpret must not certify anything. Partial trust
    is how a verdict outlives the thing it described.
    """
    _verify.record_path(tmp_path).write_text(content)
    assert _verify.load_record(tmp_path) is None


def test_write_replaces_rather_than_merges(tmp_path: Path) -> None:
    """A run's record is the whole truth about that run, not a patch on the last."""
    _verify.write_record(tmp_path, _record(exit=1, failed=[["pytest", "-q"]]))
    _verify.write_record(tmp_path, _record())
    loaded = _verify.load_record(tmp_path)
    assert loaded is not None and loaded["exit"] == 0 and loaded["failed"] == []


# --- code identity -----------------------------------------------------------

def _commit(root: Path, name: str = "f.txt", body: str = "x") -> None:
    (root / name).write_text(body)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "c"], check=True, capture_output=True
    )


def test_clean_tree_reads_clean(repo_root: Path) -> None:
    _commit(repo_root)
    sha, dirty = _verify.code_identity(repo_root)
    assert len(sha) == 40
    assert dirty is False


def test_modified_tracked_file_reads_dirty(repo_root: Path) -> None:
    _commit(repo_root)
    (repo_root / "f.txt").write_text("changed")
    _, dirty = _verify.code_identity(repo_root)
    assert dirty is True


def test_untracked_file_reads_dirty(repo_root: Path) -> None:
    """A new source file is untracked until added (spec Assumptions).

    Excluding untracked files would let brand-new, never-verified code sit inside
    a passing verdict — the failure this whole feature removes, one layer down.
    """
    _commit(repo_root)
    (repo_root / "brand_new.py").write_text("def f(): ...\n")
    _, dirty = _verify.code_identity(repo_root)
    assert dirty is True


def test_an_untracked_file_reads_dirty_when_git_hides_untracked_files(repo_root: Path) -> None:
    """A user can set `status.showUntrackedFiles` to `no`, which leaves new files
    out of `git status`. A run that tested a new file then read as clean, and
    `wfctl measure` counted it (#1199)."""
    _commit(repo_root)
    subprocess.run(
        ["git", "-C", str(repo_root), "config", "status.showUntrackedFiles", "no"], check=True,
    )
    assert _verify.code_identity(repo_root)[1] is False

    (repo_root / "brand_new.py").write_text("def f(): ...\n")

    assert _verify.code_identity(repo_root)[1] is True


def test_a_failed_git_status_reads_dirty(repo_root: Path) -> None:
    """With a corrupt index, git still names the commit, but `git status` fails
    and prints nothing. Reading that as clean let `wfctl measure` count the run
    as one on committed code (#1199)."""
    _commit(repo_root)
    index = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--path-format=absolute", "--git-path", "index"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    Path(index).write_bytes(b"not an index")

    sha, dirty = _verify.code_identity(repo_root)

    assert len(sha) == 40
    assert dirty is True


def test_commit_moves_the_sha(repo_root: Path) -> None:
    _commit(repo_root)
    first, _ = _verify.code_identity(repo_root)
    _commit(repo_root, body="y")
    second, _ = _verify.code_identity(repo_root)
    assert first != second


def test_repo_with_no_commits_yields_an_empty_sha(repo_root: Path) -> None:
    """Nothing to verify against yet, and an empty sha never matches a later read."""
    sha, _ = _verify.code_identity(repo_root)
    assert sha == ""


# --- run_verification --------------------------------------------------------

def _script(root: Path, name: str, body: str) -> list[str]:
    """A tiny python command, so these tests need no shell and no fixtures on PATH."""
    (root / name).write_text(body)
    return ["python3", str(root / name)]


def _outcome(results: list[_verify.CommandResult]) -> tuple[int, list[list[str]]]:
    """The (exit code, failed argv) pair these tests asserted before results carried more.

    `run_verification` returns one result per command now, so the tests that
    only care about the verdict read it the way `perform` does.
    """
    failed = [r.argv for r in results if r.exit != 0]
    return (1 if failed else 0), failed


def test_every_command_runs_even_after_one_fails(repo_root: Path) -> None:
    """FR-013: one run reports every problem, not just the first.

    Stopping early would make a user re-run to discover the next failure, and
    each re-run costs the full suite.
    """
    a = _script(repo_root, "a.py", "open('a.ran','w').write('1')\n")
    b = _script(repo_root, "b.py", "import sys; open('b.ran','w').write('1'); sys.exit(1)\n")
    c = _script(repo_root, "c.py", "open('c.ran','w').write('1')\n")
    code, failed = _outcome(_verify.run_verification(repo_root, [a, b, c]))
    assert code == 1
    assert failed == [b]
    assert all((repo_root / f"{n}.ran").exists() for n in "abc")


def test_failures_are_collected_in_declared_order(repo_root: Path) -> None:
    a = _script(repo_root, "a.py", "import sys; sys.exit(1)\n")
    b = _script(repo_root, "b.py", "pass\n")
    c = _script(repo_root, "c.py", "import sys; sys.exit(2)\n")
    code, failed = _outcome(_verify.run_verification(repo_root, [a, b, c]))
    assert code == 1
    assert failed == [a, c]


def test_all_passing_yields_exit_zero_and_no_failures(repo_root: Path) -> None:
    ok = _script(repo_root, "ok.py", "pass\n")
    assert _outcome(_verify.run_verification(repo_root, [ok, ok])) == (0, [])


def test_shell_metacharacters_are_literal_arguments(repo_root: Path) -> None:
    """FR-010: argv, never a shell string.

    The command writes its own argv to disk. If a shell had interpreted the
    tokens, the substitution would have run and the recorded argument would not
    be the literal text.
    """
    prog = _script(
        repo_root, "argv.py",
        "import sys, json; open('argv.json','w').write(json.dumps(sys.argv[1:]))\n",
    )
    payload = ["$(touch pwned)", "`touch pwned2`", "; touch pwned3"]
    code, failed = _outcome(_verify.run_verification(repo_root, [prog + payload]))
    assert (code, failed) == (0, [])
    assert json.loads((repo_root / "argv.json").read_text()) == payload
    assert not any((repo_root / f"pwned{s}").exists() for s in ("", "2", "3"))


def test_a_missing_executable_is_a_failed_command(repo_root: Path, capsys) -> None:
    """FR-023. A typo in wfctl.json must not surface as a traceback.

    It is also not "no definition of done" — reporting complete because the
    checker is absent is the exact failure this feature removes.
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    missing = ["definitely-not-a-real-binary-69"]
    code, failed = _outcome(_verify.run_verification(repo_root, [ok, missing]))
    assert code == 1
    assert failed == [missing]
    assert "definitely-not-a-real-binary-69" in capsys.readouterr().out


def test_commands_run_from_the_repository_root(repo_root: Path, tmp_path: Path) -> None:
    """Not the caller's cwd — otherwise a relative path in the config resolves differently
    depending on where the user happened to be standing."""
    prog = _script(repo_root, "cwd.py", "import os; open('cwd.txt','w').write(os.getcwd())\n")
    _verify.run_verification(repo_root, [prog])
    written = (repo_root / "cwd.txt").read_text()
    assert Path(written).resolve() == repo_root.resolve()


def test_a_missing_executable_is_recorded_as_127(repo_root: Path) -> None:
    """The command still has a duration, and every later command still runs (research R2)."""
    ok = _script(repo_root, "ok.py", "pass\n")
    missing = ["definitely-not-a-real-binary-828"]
    results = _verify.run_verification(repo_root, [missing, ok])
    assert results[0].exit == 127
    assert results[0].seconds >= 0
    assert results[1].exit == 0


def test_a_file_without_the_execute_bit_is_recorded_as_126(repo_root: Path) -> None:
    """`PermissionError` is a distinct failure from a missing file, and the commands
    after it still run."""
    plain = repo_root / "plain.sh"
    plain.write_text("#!/bin/sh\n")
    plain.chmod(0o644)
    ok = _script(repo_root, "ok.py", "pass\n")
    results = _verify.run_verification(repo_root, [[str(plain)], ok])
    assert results[0].exit == 126
    assert results[1].exit == 0


def test_an_executable_file_the_system_cannot_run_is_recorded_as_126(repo_root: Path) -> None:
    """A file with the execute bit and no runnable format raises a bare `OSError`
    (`ENOEXEC`), not `PermissionError`, and once aborted the whole run with no
    record and no event, skipping every command after it."""
    garbage = repo_root / "garbage"
    garbage.write_bytes(b"\x00\x01\x02\x03")
    garbage.chmod(0o755)
    ok = _script(repo_root, "ok.py", "pass\n")
    results = _verify.run_verification(repo_root, [[str(garbage)], ok])
    assert results[0].exit == 126
    assert results[1].exit == 0


def test_a_command_s_own_output_still_reaches_the_terminal(
    repo_root: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Output is inherited, so a suite that runs for minutes still prints as it goes (FR-003)."""
    talker = _script(repo_root, "talk.py", "print('streamed line')\n")
    _verify.run_verification(repo_root, [talker])
    assert "streamed line" in capfd.readouterr().out


# --- perform: record, event, interruption, CLI -------------------------------

@pytest.fixture
def verify_repo(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A committed repo with a state dir, ready for `perform`."""
    _commit(repo_root)
    state = repo_root / ".wfctl-state"
    state.mkdir()
    monkeypatch.setenv("WFCTL_STATE_DIR", str(state))
    monkeypatch.setenv("WFCTL_BRANCH", "69-machine-checked-done")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(repo_root))
    return state


def test_a_passing_run_records_the_commands_it_ran(verify_repo: Path, repo_root: Path) -> None:
    """The record stores the definition, not only the verdict.

    Without it, a config change would leave a green record certifying a
    definition of done nobody declared any more.
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    rec = _verify.load_record(verify_repo)
    assert rec is not None
    assert rec["command"] == [ok] and rec["exit"] == 0 and rec["failed"] == []
    assert rec["inconclusive"] is False


def test_a_failing_run_names_every_failed_command(verify_repo: Path, repo_root: Path) -> None:
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(1)\n")
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok, bad]}))
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 1
    rec = _verify.load_record(verify_repo)
    assert rec is not None and rec["failed"] == [bad]


def test_a_command_holding_rich_markup_is_printed_and_recorded(
    verify_repo: Path, repo_root: Path,
) -> None:
    """Commands come from `wfctl.json`, and an argument such as the regex `[/]` is
    a closing tag to rich. Printing it raw raised `MarkupError` before the run was
    recorded, so a failing verify left no record at all."""
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(1)\n") + ["[/]"]
    _write_config(repo_root, json.dumps({"verify": [bad, ["[/]missing"]]}))
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 1
    rec = _verify.load_record(verify_repo)
    assert rec is not None and rec["failed"] == [bad, ["[/]missing"]]


def test_interruption_writes_nothing_and_preserves_the_previous_record(
    verify_repo: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-017. A record that exists is proof a run completed.

    Written incrementally, a record interrupted after two of three passing
    commands reads as an unqualified pass, the exact shape of claim this feature
    exists to stop trusting. No event is written either, so `wfctl timings`
    never counts a run that didn't finish.
    """
    _verify.write_record(verify_repo, _record(sha="old" + "0" * 37))
    before = _verify.record_path(verify_repo).read_bytes()

    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok, ok, ok]}))

    calls = {"n": 0}
    real = subprocess.run

    def interrupt_on_second(*args: object, **kw: object):
        if args and isinstance(args[0], list) and args[0] == ok:
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt
        return real(*args, **kw)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", interrupt_on_second)
    with pytest.raises(KeyboardInterrupt):
        _verify.perform(verify_repo, repo_root, "69-machine-checked-done")

    events = verify_repo / "events.jsonl"
    assert not events.exists() or '"event": "verify"' not in events.read_text()
    assert _verify.record_path(verify_repo).read_bytes() == before


def test_the_verify_event_carries_each_command_s_timings(
    verify_repo: Path, repo_root: Path
) -> None:
    """The event gains `seconds` and one `commands` entry per command, in list order,
    and `verify.json` keeps exactly the keys it held (FR-005)."""
    ok = _script(repo_root, "ok.py", "pass\n")
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(3)\n")
    _write_config(repo_root, json.dumps({"verify": [ok, bad]}))
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")

    event = [
        json.loads(line) for line in (verify_repo / "events.jsonl").read_text().splitlines()
    ]
    (verify,) = [e for e in event if e["event"] == "verify"]
    assert isinstance(verify["seconds"], float)
    assert round(verify["seconds"], 1) == verify["seconds"]
    assert [c["command"] for c in verify["commands"]] == [shlex.join(ok), shlex.join(bad)]
    assert [c["exit"] for c in verify["commands"]] == [0, 3]
    assert all(isinstance(c["seconds"], float) for c in verify["commands"])
    assert verify["failed"] == [shlex.join(bad)]

    rec = _verify.load_record(verify_repo)
    assert rec is not None
    assert set(rec) == set(_verify._RECORD_FIELDS)


def test_two_commands_that_split_their_arguments_differently_get_different_keys(
    verify_repo: Path, repo_root: Path
) -> None:
    """`wfctl timings` groups runs by the `command` text. A plain join gave
    `["python3", "f.py", "a b"]` and `["python3", "f.py", "a", "b"]` the same text,
    so their durations were counted as one command's."""
    prog = _script(repo_root, "args.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [prog + ["a b"], prog + ["a", "b"]]}))
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")

    (verify,) = [
        e for e in map(json.loads, (verify_repo / "events.jsonl").read_text().splitlines())
        if e["event"] == "verify"
    ]
    first, second = (c["command"] for c in verify["commands"])
    assert first != second
    assert shlex.split(first) == prog + ["a b"]


def test_a_failed_command_is_logged_and_printed_with_the_same_text_as_its_duration(
    verify_repo: Path, repo_root: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`failed` and the printed lines used a plain join while `commands` used
    `shlex.join`, so a failing command with a quoted argument appeared under two
    different texts in one event, and the printed line couldn't be pasted back
    into a shell."""
    # Wide enough that rich never wraps the temp path, so each line is whole.
    monkeypatch.setattr(_verify, "console", Console(width=1000, highlight=False))
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(1)\n") + ["a b"]
    _write_config(repo_root, json.dumps({"verify": [bad]}))
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")

    (verify,) = [
        e for e in map(json.loads, (verify_repo / "events.jsonl").read_text().splitlines())
        if e["event"] == "verify"
    ]
    assert verify["failed"] == [verify["commands"][0]["command"]] == [shlex.join(bad)]
    lines = capsys.readouterr().out.splitlines()
    assert f"→ {shlex.join(bad)}" in lines
    assert f"    {shlex.join(bad)}" in lines


def test_the_verify_event_names_its_branch(verify_repo: Path, repo_root: Path) -> None:
    """With `WFCTL_STATE_DIR` set every branch shares one log, and `wfctl timings`
    splits it by each event's `branch`. A verify event without one was counted
    under a nameless extra branch."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    _verify.perform(verify_repo, repo_root, branch="69-machine-checked-done")

    events = [json.loads(line) for line in (verify_repo / "events.jsonl").read_text().splitlines()]
    (verify,) = [e for e in events if e["event"] == "verify"]
    assert verify["branch"] == "69-machine-checked-done"


@pytest.mark.parametrize("dirty", [True, False], ids=["dirty", "clean"])
def test_the_verify_event_says_whether_the_tree_was_dirty(
    dirty: bool, verify_repo: Path, repo_root: Path,
) -> None:
    """`wfctl measure` reads the event, not `verify.json`. Without the flag there,
    a run on uncommitted changes confirmed a fix (#1199)."""
    _write_config(repo_root, json.dumps({"verify": [["true"]]}))
    (repo_root / ".gitignore").write_text(".wfctl-state/\n")
    subprocess.run(["git", "-C", str(repo_root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "config"], check=True, capture_output=True,
    )
    if dirty:
        (repo_root / "uncommitted.txt").write_text("x")

    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0

    (verify,) = [
        e for e in map(json.loads, (verify_repo / "events.jsonl").read_text().splitlines())
        if e["event"] == "verify"
    ]
    rec = _verify.load_record(verify_repo)
    assert rec is not None and rec["dirty"] is dirty
    assert verify.get("dirty") is dirty


def test_every_run_reruns_every_command(verify_repo: Path, repo_root: Path) -> None:
    """FR-018: no resume. A prior pass is never reused to skip work."""
    counter = _script(
        repo_root, "count.py",
        "from pathlib import Path\n"
        "p = Path('runs'); p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\n",
    )
    _write_config(repo_root, json.dumps({"verify": [counter]}))
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")
    assert (repo_root / "runs").read_text() == "2"


def test_a_failing_then_passing_run_leaves_two_distinguishable_events(
    verify_repo: Path, repo_root: Path
) -> None:
    """SC-008: the history shows a verdict earned over attempts, not just the last one."""
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(1)\n")
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [bad]}))
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    _verify.perform(verify_repo, repo_root, "69-machine-checked-done")

    events = [
        json.loads(line)
        for line in (verify_repo / "events.jsonl").read_text().splitlines()
        if '"verify"' in line
    ]
    assert [e["exit"] for e in events] == [1, 0]
    assert events[0]["failed"] and not events[1]["failed"]


def test_no_definition_of_done_exits_zero(verify_repo: Path, repo_root: Path, capsys) -> None:
    """FR-019. An unconditional caller — a setup hook, a shared CI step — must not
    break on a repository that has not adopted the feature."""
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    assert "No definition of done configured" in capsys.readouterr().out


def test_a_malformed_config_exits_one_without_running_anything(
    verify_repo: Path, repo_root: Path, capsys
) -> None:
    """FR-012. Never silently treated as absent: silent degradation is
    indistinguishable from the defect."""
    _write_config(repo_root, '{"verify": ["pytest -q"]}')
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 1
    assert _verify.load_record(verify_repo) is None
    assert "wfctl.json" in capsys.readouterr().out


def test_a_dirty_tree_warns_at_the_point_of_running(
    verify_repo: Path, repo_root: Path, capsys
) -> None:
    """Said when it happens, not discovered from a status line later."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    (repo_root / "f.txt").write_text("uncommitted")
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    out = capsys.readouterr().out
    assert "verified" in out and "uncommitted changes" in out


def test_a_tree_that_changes_mid_run_is_inconclusive(
    verify_repo: Path, repo_root: Path, capsys
) -> None:
    """FR-016. The verdict describes a mixture of two states, so it describes neither.

    Reported as its own outcome rather than as a pass or a failure, because
    neither capture supports either.
    """
    mutate = _script(repo_root, "mutate.py", "open('sneaky.txt','w').write('x')\n")
    _write_config(repo_root, json.dumps({"verify": [mutate]}))
    # Commit first: identity is (sha, dirty), and `dirty` is a boolean, so a
    # change made to an already-dirty tree leaves the pair unchanged and reads as
    # conclusive. That is sound rather than a gap — a dirty record never reports
    # complete — but it means this test only says anything from a clean tree.
    subprocess.run(["git", "-C", str(repo_root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_root), "commit", "-m", "scripts"],
        check=True, capture_output=True,
    )
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 1
    rec = _verify.load_record(verify_repo)
    assert rec is not None and rec["inconclusive"] is True
    assert "inconclusive" in capsys.readouterr().out


# --- check-body: the definition of done off the pipeline (#236) --------------

# A description with nothing wrong with it, so what these assert is the
# verification finding alone. `_shape` owns the other source and has its own
# suite; a body that tripped it would make an exit code here unreadable.
_CLEAN_BODY = """# Pull Request

## Summary

**Context:** A tool that tracks where a feature sits in a pipeline.

**What:** A definition of done that reaches changes with no spec.
**Why:** Nothing ran it off the pipeline.
**Impact:** A one-off change stops being certified by the agent that made it.
"""


def _ignore_state_dir(root: Path) -> None:
    """Keep the state dir out of `git status --porcelain`.

    `verify_repo` puts it under the repository root, where a real one never sits
    — `.agents/` is gitignored and the XDG dir is outside the tree entirely. Left
    tracked, the record `perform` writes is itself an untracked file, so a run
    reports the tree dirty because it ran, and nothing downstream can ever read
    clean.
    """
    (root / ".gitignore").write_text(".wfctl-state/\n")


def _body_file(root: Path) -> str:
    """Written *outside* the repository, which is also where one really lives.

    `opening-a-change` Step 5 writes the body to a file and hands the path over;
    an agent puts that in a scratchpad. Inside the repo it is an uncommitted file,
    so the description under test would itself be the reason the tree reads dirty
    — a check reporting on the artifact it was handed.
    """
    path = root.parent / f"{root.name}-body.md"
    path.write_text(_CLEAN_BODY)
    return str(path)


def test_check_body_reports_a_definition_of_done_that_never_ran(
    verify_repo: Path, repo_root: Path
) -> None:
    """#236, and the case that had no coverage anywhere.

    `wfctl verify` had one caller — `speckit-implement` step 9c — which runs only
    when the pipeline runs, and `design-levels` sends bug fixes and copy edits
    around the pipeline. There is no spec dir here and no `implement` step for
    `status` to annotate, so before this the branch could be opened as a change
    with nothing having consulted the record at all.
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 1
    assert "verification: unverified" in result.output


def test_check_body_is_silent_when_the_repository_declares_no_definition_of_done(
    verify_repo: Path, repo_root: Path
) -> None:
    """The degrade clause of `wfctl-runs-the-verification`, reaching this command.

    It is what keeps a copy edit openable: a repo that declares no checks sees no
    change at all. Making a record mandatory for every change would be a worse
    failure than the one #236 names.
    """
    _ignore_state_dir(repo_root)
    _commit(repo_root)
    pre_opened(repo_root, verify_repo)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 0, result.output
    assert "verification" not in result.output


def test_check_body_goes_quiet_once_the_definition_of_done_has_passed(
    verify_repo: Path, repo_root: Path
) -> None:
    """The finding clears by running the checks, not by editing the description.

    That is the whole difference between this and naming `wfctl verify` in a
    skill's prose — the shape that already failed, because a rule whose violation
    is invisible in the artifacts is a comment (`a-rule-is-expressed-as-a-check`).
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    _ignore_state_dir(repo_root)
    _commit(repo_root)
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    pre_opened(repo_root, verify_repo)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 0, result.output


def test_check_body_reports_a_record_the_branch_has_moved_off(
    verify_repo: Path, repo_root: Path
) -> None:
    """A record naming a commit that is no longer HEAD certifies a tree nobody is
    proposing. `verification_block` already drew that line for the `implement`
    step; asserting it here is what says the *same* answer reaches a change with
    no spec, rather than a second, looser one written for this path.
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    _ignore_state_dir(repo_root)
    _commit(repo_root)
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    (repo_root / "later.txt").write_text("a change made after the run\n")
    _commit(repo_root)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 1
    assert "verification: stale" in result.output


def test_check_body_stays_quiet_outside_a_git_repository(
    verify_repo: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`opening-a-change` Step 5 says to skip this command outside a wfctl repo.

    Someone runs it there anyway, and a description that is fine is not the place
    to report that git is missing. `get_repo_root` raises `SystemExit`, which an
    `except Exception` would not catch — the same trap
    `test_a_non_git_checkout_still_exits_zero` was written for.
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    body = _body_file(repo_root)
    assert "verification" in runner.invoke(app, ["check-body", body]).output

    monkeypatch.delenv("WFCTL_REPO_ROOT")

    def not_a_repo() -> Path:
        raise SystemExit("wfctl: not a git repository")

    monkeypatch.setattr("wfctl.cli.get_repo_root", not_a_repo)
    result = runner.invoke(app, ["check-body", body])
    assert result.exit_code == 0
    assert "verification" not in result.output


def test_a_description_written_into_the_worktree_is_what_reads_dirty(
    verify_repo: Path, repo_root: Path
) -> None:
    """Why `opening-a-change` Step 5 names a path outside the repository.

    An untracked file is uncommitted work to `code_identity`, and a description
    is a file. Written into the tree it describes, it makes that tree dirty by
    existing, so the finding reports the artifact it was handed — on a branch
    that verified clean a second earlier. Found by a reviewer following Step 5
    literally, which named no location before this.
    """
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    _ignore_state_dir(repo_root)
    _commit(repo_root)
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    pre_opened(repo_root, verify_repo)
    assert runner.invoke(app, ["check-body", _body_file(repo_root)]).exit_code == 0

    inside = repo_root / "pr-body.md"
    inside.write_text(_CLEAN_BODY)
    result = runner.invoke(app, ["check-body", str(inside)])
    assert result.exit_code == 1
    assert "tree has uncommitted changes" in result.output


# --- the light list and its record (#935) -------------------------------------

def test_a_missing_light_list_means_the_repository_has_not_chosen(repo_root: Path) -> None:
    """`None` and `[]` are different answers. `None` is what prints the notice,
    and `[]` is a repository that chose full runs on purpose and turned it off."""
    _write_config(repo_root, '{"verify": [["pytest"]]}')
    assert _verify.load_light_config(repo_root) == (None, [])


def test_an_empty_light_list_is_a_choice_to_run_full_only(repo_root: Path) -> None:
    _write_config(repo_root, '{"verify": [["pytest"]], "verify_light": []}')
    assert _verify.load_light_config(repo_root) == ([], [])


def test_a_light_list_loads_in_its_declared_order(repo_root: Path) -> None:
    _write_config(
        repo_root, '{"verify": [["pytest"]], "verify_light": [["ruff"], ["mypy"]]}'
    )
    assert _verify.load_light_config(repo_root) == ([["ruff"], ["mypy"]], [])


@pytest.mark.parametrize(
    "light",
    ['"ruff check"', '["ruff check"]', '[[]]', '[["ruff", 3]]', '{"a": 1}'],
    ids=["string-not-list", "string-element", "empty-argv", "non-string-token", "object"],
)
def test_a_malformed_light_list_reports_its_problems_and_loads_nothing(
    repo_root: Path, light: str,
) -> None:
    """The same shape rules as `verify`, named for the key that broke them, so
    `check config` and `verify --light` point at the right list."""
    _write_config(repo_root, f'{{"verify": [["pytest"]], "verify_light": {light}}}')
    commands, errs = _verify.load_light_config(repo_root)
    assert commands is None
    assert errs and all("'verify_light'" in e for e in errs)


def test_a_malformed_light_list_never_blocks_the_full_list(repo_root: Path) -> None:
    """The light list is optional. A typo in it costing the repository the full
    check it already had would make adopting it a risk."""
    _write_config(repo_root, '{"verify": [["pytest"]], "verify_light": ["ruff"]}')
    assert _verify.load_config(repo_root) == ([["pytest"]], [])


def test_the_light_record_is_its_own_file() -> None:
    """A light run at the same commit as a full pass must not erase it
    (`design/935-verify-kinds-in-separate-records`)."""
    assert _verify.LIGHT_RECORD_NAME == "verify-light.json"
    assert _verify.LIGHT_RECORD_NAME != _verify.RECORD_NAME


def test_the_light_record_round_trips_with_the_full_record_s_fields(tmp_path: Path) -> None:
    _verify.write_light_record(tmp_path, _record(command=[["ruff"]]))
    assert _verify.load_light_record(tmp_path) == _record(command=[["ruff"]])
    assert _verify.light_record_path(tmp_path).name == "verify-light.json"
    assert _verify.load_record(tmp_path) is None


def test_a_light_record_missing_a_field_reads_as_absent(tmp_path: Path) -> None:
    rec = _record()
    del rec["dirty"]
    _verify.light_record_path(tmp_path).write_text(json.dumps(rec))
    assert _verify.load_light_record(tmp_path) is None


def _verify_events(state: Path) -> list[dict]:
    return [
        e for e in map(json.loads, (state / "events.jsonl").read_text().splitlines())
        if e["event"] == "verify"
    ]


def test_a_full_run_s_event_says_it_was_full(verify_repo: Path, repo_root: Path) -> None:
    """`wfctl timings` splits runs by this field, so a full run has to say so
    rather than leave it to a reader's default."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done", light=False) == 0
    (event,) = _verify_events(verify_repo)
    assert event["kind"] == "full"
    rec = _verify.load_record(verify_repo)
    assert rec is not None and set(rec) == set(_verify._RECORD_FIELDS)


# --- US4: the repository chooses whether to run light (#935) ------------------

_NOTICE = "wfctl.json declares no verify_light, so every review round runs the full list."
_NOTICE_CHOICES = 'or set "verify_light": [] to keep full runs.'


def test_light_with_no_light_list_refuses_and_records_nothing(
    verify_repo: Path, repo_root: Path,
) -> None:
    """FR-015. Running the full list under `--light` would write a full pass the
    agent never asked for, and running nothing would leave `implement` waiting
    for a record that never comes. Refusing with the two choices is the one
    answer that tells the repository what to do."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 1
    assert _NOTICE in result.output and _NOTICE_CHOICES in result.output
    assert _verify.load_record(verify_repo) is None
    assert _verify.load_light_record(verify_repo) is None
    events = verify_repo / "events.jsonl"
    assert not events.exists() or '"verify"' not in events.read_text()


def test_light_with_a_malformed_light_list_refuses_and_records_nothing(
    verify_repo: Path, repo_root: Path,
) -> None:
    """The problems print in place of the notice, since the notice would tell a
    repository that declared a list that it declared none."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok], "verify_light": ["ruff"]}))
    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 1
    assert "✗ wfctl.json: 'verify_light' entry 1" in result.output
    assert _NOTICE not in result.output
    assert _verify.load_record(verify_repo) is None
    assert _verify.load_light_record(verify_repo) is None
    events = verify_repo / "events.jsonl"
    assert not events.exists() or '"verify"' not in events.read_text()


@pytest.mark.parametrize(
    "verify", [None, [], ["ruff"]], ids=["missing", "empty", "malformed"],
)
def test_light_without_a_valid_full_list_refuses_and_records_nothing(
    verify_repo: Path, repo_root: Path, verify: list | None,
) -> None:
    """PR #940 review. `light_list` ignores a light record unless a valid,
    non-empty full list stands behind it, so a light run here printed a green
    verdict that `status` never counted. Refusing before the run keeps the
    verdict and the pipeline in agreement."""
    ok = _script(repo_root, "ok.py", "pass\n")
    config: dict = {"verify_light": [ok]}
    if verify is not None:
        config["verify"] = verify
    _write_config(repo_root, json.dumps(config))
    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 1
    assert "✗ wfctl.json:" in result.output
    assert _verify.load_record(verify_repo) is None
    assert _verify.load_light_record(verify_repo) is None
    events = verify_repo / "events.jsonl"
    assert not events.exists() or '"verify"' not in events.read_text()


def test_light_with_an_empty_light_list_runs_and_records_the_full_list(
    verify_repo: Path, repo_root: Path,
) -> None:
    """FR-015. An empty list is a repository that runs full every round, so the
    kind comes from the list wfctl ran rather than the flag the agent passed."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok], "verify_light": []}))
    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 0, result.output
    assert (
        "ℹ wfctl.json sets verify_light to [], so this repository runs the full "
        "list every round." in result.output
    )
    rec = _verify.load_record(verify_repo)
    assert rec is not None and rec["command"] == [ok]
    assert _verify.load_light_record(verify_repo) is None
    (event,) = _verify_events(verify_repo)
    assert event["kind"] == "full"


def test_verify_prints_the_notice_after_its_verdict_when_no_light_list_is_declared(
    verify_repo: Path, repo_root: Path,
) -> None:
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 0
    out = result.output
    assert _NOTICE in out and _NOTICE_CHOICES in out
    assert out.index("verified") < out.index(_NOTICE)


def test_verify_keeps_a_failing_exit_code_when_it_prints_the_notice(
    verify_repo: Path, repo_root: Path,
) -> None:
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(1)\n")
    _write_config(repo_root, json.dumps({"verify": [bad]}))
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 1
    assert _NOTICE in result.output


def test_verify_prints_no_notice_once_a_light_list_is_declared_or_set_empty(
    verify_repo: Path, repo_root: Path,
) -> None:
    ok = _script(repo_root, "ok.py", "pass\n")
    for light in ([], [ok]):
        _write_config(repo_root, json.dumps({"verify": [ok], "verify_light": light}))
        result = runner.invoke(app, ["verify"])
        assert result.exit_code == 0
        assert _NOTICE not in result.output


def test_verify_prints_a_malformed_light_list_s_problems_instead_of_the_notice(
    verify_repo: Path, repo_root: Path,
) -> None:
    """The full run still runs and passes, since the light list never blocks it."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok], "verify_light": "ruff"}))
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 0
    assert "'verify_light' must be a list of commands" in result.output
    assert _NOTICE not in result.output


def test_verify_with_no_definition_of_done_prints_no_notice(
    verify_repo: Path, repo_root: Path,
) -> None:
    """The notice says every round runs the full list, which isn't true of a
    repository that has no list to run."""
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 0
    assert _NOTICE not in result.output


def test_doctor_never_prints_the_light_notice(verify_repo: Path, repo_root: Path) -> None:
    """`doctor` reports drift in what wfctl installed, and a repository's own
    `wfctl.json` choice is neither."""
    ok = _script(repo_root, "ok.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [ok]}))
    result = runner.invoke(app, ["doctor"])
    assert "verify_light" not in result.output


# --- US1: a light run after each review fix (#935) ----------------------------

def test_light_runs_only_the_light_list_and_writes_only_the_light_record(
    verify_repo: Path, repo_root: Path,
) -> None:
    """FR-003 and FR-012. The full record stays as it was, so a light run after
    a full pass can't cost the branch the pass the PR needs."""
    _ignore_state_dir(repo_root)
    full = _script(repo_root, "full.py", "open('full-ran','w').write('x')\n")
    light = _script(repo_root, "light.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [full], "verify_light": [light]}))
    _commit(repo_root)
    _verify.write_record(verify_repo, _record(sha="f" * 40))
    before = _verify.record_path(verify_repo).read_bytes()

    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 0, result.output
    sha, _ = _verify.code_identity(repo_root)
    assert f"✓ verified (light) — 1 of 1 passed at {sha[:7]}" in result.output
    assert not (repo_root / "full-ran").exists()
    rec = _verify.load_light_record(verify_repo)
    assert rec is not None and rec["command"] == [light] and rec["sha"] == sha
    assert _verify.record_path(verify_repo).read_bytes() == before
    (event,) = _verify_events(verify_repo)
    assert event["kind"] == "light"


def test_a_failing_light_run_names_its_failed_commands(
    verify_repo: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_verify, "console", Console(width=1000, highlight=False))
    _ignore_state_dir(repo_root)
    ok = _script(repo_root, "ok.py", "pass\n")
    bad = _script(repo_root, "bad.py", "import sys; sys.exit(1)\n")
    _write_config(repo_root, json.dumps({"verify": [ok], "verify_light": [ok, bad]}))
    _commit(repo_root)
    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 1
    sha, _ = _verify.code_identity(repo_root)
    assert f"✗ failed (light) — 1 of 2 at {sha[:7]}" in result.output
    assert f"    {shlex.join(bad)}" in result.output
    rec = _verify.load_light_record(verify_repo)
    assert rec is not None and rec["failed"] == [bad]
    assert _verify.load_record(verify_repo) is None


def test_a_light_run_whose_tree_changes_records_no_pass(
    verify_repo: Path, repo_root: Path,
) -> None:
    """The same rule a full run has (FR-016), since a light pass finishes
    `implement` the same way."""
    _ignore_state_dir(repo_root)
    ok = _script(repo_root, "ok.py", "pass\n")
    mutate = _script(repo_root, "mutate.py", "open('sneaky.txt','w').write('x')\n")
    _write_config(repo_root, json.dumps({"verify": [ok], "verify_light": [mutate]}))
    _commit(repo_root)
    result = runner.invoke(app, ["verify", "--light"])
    assert result.exit_code == 1
    assert "✗ inconclusive — the tree changed while verifying; re-run" in result.output
    rec = _verify.load_light_record(verify_repo)
    assert rec is not None and rec["inconclusive"] is True


# --- check-body reads the full record (#935) -----------------------------------

def _light_branch(verify_repo: Path, repo_root: Path) -> tuple[list[str], list[str], str]:
    """A committed branch with a light list in use and no tracker, so no PR."""
    full = _script(repo_root, "full.py", "pass\n")
    light = _script(repo_root, "light.py", "pass\n")
    _write_config(repo_root, json.dumps({"verify": [full], "verify_light": [light]}))
    _ignore_state_dir(repo_root)
    _commit(repo_root)
    sha, _ = _verify.code_identity(repo_root)
    return full, light, sha


def test_check_body_holds_a_branch_with_only_a_light_pass(
    verify_repo: Path, repo_root: Path,
) -> None:
    """FR-011 and SC-003. A light pass finishes `implement`, so without this the
    branch reaches the PR with the full suite never run locally."""
    _, _, sha = _light_branch(verify_repo, repo_root)
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done", light=True) == 0
    pre_opened(repo_root, verify_repo)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 1
    assert (
        f"verification: light pass at {sha[:7]}; the PR needs a full pass — run `wfctl verify`"
        in result.output
    )


def test_check_body_accepts_a_full_pass_with_a_light_run_after_it(
    verify_repo: Path, repo_root: Path,
) -> None:
    _light_branch(verify_repo, repo_root)
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done") == 0
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done", light=True) == 0
    pre_opened(repo_root, verify_repo)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 0, result.output
    assert "verification" not in result.output


def test_check_body_reports_a_failed_full_run_even_with_a_light_pass(
    verify_repo: Path, repo_root: Path,
) -> None:
    full, _, sha = _light_branch(verify_repo, repo_root)
    _verify.write_record(
        verify_repo, _record(command=[full], sha=sha, exit=1, failed=[full]),
    )
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done", light=True) == 0
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 1
    assert f"verification: failed — 1 of 1 at {sha[:7]}" in result.output


def test_check_body_with_no_run_at_all_reports_the_full_record_s_reason(
    verify_repo: Path, repo_root: Path,
) -> None:
    _light_branch(verify_repo, repo_root)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 1
    assert "verification: unverified — run `wfctl verify`" in result.output


def test_check_body_accepts_a_light_pass_once_the_pr_is_open(
    verify_repo: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 3 in `contracts/cli.md`. CI runs the full suite on every push to an
    open PR, so a push after it opens needs only a light run."""
    from wfctl import _evidence

    calls: list[str] = []
    monkeypatch.setattr(
        _evidence, "_branch_change", lambda root, branch: (calls.append(branch), ("#9", "ok"))[1],
    )
    _light_branch(verify_repo, repo_root)
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done", light=True) == 0
    pre_opened(repo_root, verify_repo)
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 0, result.output
    assert calls


def test_check_body_reports_a_failed_full_run_without_asking_the_tracker(
    verify_repo: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wfctl import _evidence

    calls: list[str] = []
    monkeypatch.setattr(
        _evidence, "_branch_change", lambda root, branch: (calls.append(branch), ("#9", "ok"))[1],
    )
    full, _, sha = _light_branch(verify_repo, repo_root)
    _verify.write_record(verify_repo, _record(command=[full], sha=sha, exit=1, failed=[full]))
    assert _verify.perform(verify_repo, repo_root, "69-machine-checked-done", light=True) == 0
    result = runner.invoke(app, ["check-body", _body_file(repo_root)])
    assert result.exit_code == 1
    assert "verification: failed" in result.output
    assert calls == []
