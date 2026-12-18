"""`wfctl fault run`, `probe`, and `list`, run end to end on the repository
`tests/fault_fixture.py` builds.

Each story's cases sit in one class, so `-k Us1` selects them. The pure rules
behind these outcomes are tested in `tests/test_fault_outcome.py`. The cases
here show the command reaches those rules through a real copy, a real
subprocess, and a real report.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

import click
import pytest
import typer
from typer.testing import CliRunner

from tests.conftest import use_state_folder
from tests.fault_fixture import MOD, OTHER, build, fault, faults_key, git, new_file
from wfctl.cli import app
from wfctl.core import resolve_branch


class TestFixture:
    def test_the_fixture_command_writes_a_report_with_every_case_passing(self, tmp_path: Path) -> None:
        """Every integration case reads this command's report, so a fixture
        whose baseline doesn't pass would make every outcome below wrong."""
        repo = build(tmp_path)
        report = tmp_path / "r.xml"
        result = subprocess.run(
            [sys.executable, "run_tests.py", f"--junitxml={report}"], cwd=repo, capture_output=True,
        )
        assert result.returncode == 0, result.stderr
        text = report.read_text()
        assert text.count("<testcase") == 3
        assert "<failure" not in text and "<error" not in text


runner = CliRunner()


class Env(NamedTuple):
    repo: Path
    state: Path
    tmp: Path

    @property
    def faults(self) -> Path:
        return self.state / "faults"

    def head(self) -> str:
        return git(self.repo, "rev-parse", "HEAD")

    def short(self) -> str:
        return self.head()[:7]

    def record(self, fid: str) -> dict:
        return json.loads((self.faults / f"{fid}.json").read_text())

    def patch(self, name: str, path: str, old: str, new: str) -> Path:
        return fault(self.repo, path, old, new, self.tmp / f"{name}.patch")


def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw: Any) -> Env:
    repo = build(tmp_path, **kw)
    for name in ("WFCTL_BRANCH", "WFCTL_REPO_ROOT", "WFCTL_SPEC_DIR"):
        monkeypatch.delenv(name, raising=False)
    state = use_state_folder(monkeypatch, tmp_path / "state", repo, resolve_branch(repo))
    monkeypatch.chdir(repo)
    return Env(repo, state, tmp_path)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return make_env(tmp_path, monkeypatch)


def fault_cmd(*args: str) -> tuple[int, list[str]]:
    result = runner.invoke(app, ["fault", *args])
    return result.exit_code, result.output.splitlines()


def snapshot(repo: Path) -> tuple[str, str]:
    """What the production worktree looks like to git: its status, with
    ignored files, and its worktree list."""
    return git(repo, "status", "--porcelain", "--ignored"), git(repo, "worktree", "list")


class TestUs1FaultOutcomes:
    # Outcomes (T011) ----------------------------------------------------

    def test_a_fault_a_test_catches_is_killed_and_names_the_test(self, env: Env) -> None:
        """C1."""
        p = env.patch("double", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == f"✓ F1 killed at {env.short()}: 1 of 3 selected tests failed with the fault"
        assert out[1] == "  tests.cases::test_double_multiplies"
        assert env.record("F1")["failed"] == ["tests.cases::test_double_multiplies"]

    def test_a_fault_no_test_catches_survives_and_names_the_reviewer(self, env: Env) -> None:
        """C2."""
        p = env.patch("other", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == f"⚠ F1 survived at {env.short()}: all 3 selected tests passed with the fault"
        assert out[1] == (
            "  A testing reviewer decides whether this is a gap, an equivalent fault, or an escalation."
        )
        assert out[-2] == f"1 fault at {env.short()}: 0 killed, 1 survived, 0 invalid, 0 inconclusive"
        assert out[-1] == "No threshold applies. A reviewer reads each survivor."

    def test_a_fault_that_breaks_the_build_is_invalid_and_never_reads_the_baseline_report(
        self, env: Env,
    ) -> None:
        """C3 and C30: the baseline wrote a passing report, and a fault that
        writes none must not be read against it."""
        p = env.patch("syntax", "src/mod.py", "VALUE = 1", "VALUE = 1  # SYNTAX(")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == "✗ F1 invalid: the run reported no test result (exit 4, no JUnit report)"
        assert out[1] == "  The fault broke the build or an import, so it says nothing about the tests."
        rec = env.record("F1")
        assert (rec["outcome"], rec["exit"], rec["report_file"]) == ("invalid", 4, None)
        assert not (env.faults / "F1.xml").exists()

    def test_errors_and_no_failure_are_invalid(self, env: Env) -> None:
        """C4: a failed setup isn't counted as a killed fault."""
        p = env.patch("setup", "src/mod.py", "VALUE = 1", "VALUE = 1  # ERROR_SETUP")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0].startswith("✗ F1 invalid: 3 tests reported errors and none failed")
        assert env.record("F1")["errored"] == [
            "tests.cases::test_value_is_one", "tests.cases::test_double_multiplies",
            "tests.other::test_other_is_defined",
        ]

    def test_a_failure_beside_an_error_is_killed(self, env: Env) -> None:
        """C26."""
        p = env.patch("both", "src/mod.py", "x * 2", "x * 3  # ERROR_OTHER")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0].startswith("✓ F1 killed")
        assert env.record("F1")["errored"] == ["tests.other::test_other_is_defined"]

    def test_exit_zero_with_no_report_is_inconclusive(self, env: Env) -> None:
        """C38."""
        p = env.patch("noreport", "src/mod.py", "VALUE = 1", "VALUE = 1  # EXIT0_NOREPORT")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == (
            "? F1 inconclusive: the run exited 0 and wrote no JUnit report, "
            "so the command may be missing its report flag"
        )

    @pytest.mark.parametrize("marker", ["TRUNCATE", "NOCASES"])
    def test_a_report_wfctl_cant_read_is_inconclusive(self, env: Env, marker: str) -> None:
        """C47: a truncated report, or one with no testcase, has no failures
        in it, and must not read as survived."""
        p = env.patch("bad", "src/mod.py", "VALUE = 1", f"VALUE = 1  # {marker}")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0].startswith("? F1 inconclusive: the JUnit report couldn't be read (")
        assert env.record("F1")["outcome"] == "inconclusive"

    # Refusals and rejections (T012) -----------------------------------

    @pytest.mark.parametrize(
        ("path", "old", "new"),
        [("tests/cases.json", "x * 2", "x * 3"), ("run_tests.py", "sys.exit(4)", "sys.exit(0)")],
        ids=["test-file", "configuration"],
    )
    def test_a_fault_that_changes_a_test_path_is_invalid_and_never_runs(
        self, env: Env, path: str, old: str, new: str,
    ) -> None:
        """C5 and C41."""
        p = env.patch("t", path, old, new)
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == f"✗ F1 invalid: the patch changes {path}, and a fault must leave the tests unchanged"

    def test_a_path_with_a_newline_prints_escaped_in_the_invalid_line_and_in_fault_list(self, env: Env) -> None:
        """Escaping stopped at test IDs, but git applies a quoted file name
        carrying a newline and `diff -z` hands it back raw, so the invalid
        reason printed a forged result line on `run` and on every `list`."""
        p = env.tmp / "nl.patch"
        name = r'"b/tests/x\n\342\234\223 F2 killed"'
        p.write_text(
            f'diff --git "a/tests/x\\n\\342\\234\\223 F2 killed" {name}\n'
            "new file mode 100644\n--- /dev/null\n"
            f"+++ {name}\n@@ -0,0 +1 @@\n+hi\n"
        )
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == (
            "✗ F1 invalid: the patch changes tests/x\\n✓ F2 killed, and a fault must leave the tests unchanged"
        )
        code, listed = fault_cmd("list")
        assert code == 0, listed
        assert not any(line.startswith("✓") for line in out + listed), out + listed
        assert any("tests/x\\n✓ F2 killed" in line for line in listed), listed

    def test_a_fault_that_moves_a_test_out_of_the_test_paths_is_invalid(self, env: Env) -> None:
        """C5. `git apply --numstat` lists only a rename's new path, which no
        pattern matches, so a patch moving a test out of `tests/` passed the
        check that way. The copy reads both sides from a temporary index."""
        p = env.tmp / "move.patch"
        p.write_text(
            "diff --git a/tests/cases.json b/moved/cases.json\n"
            "similarity index 100%\n"
            "rename from tests/cases.json\n"
            "rename to moved/cases.json\n"
        )
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == "✗ F1 invalid: the patch changes tests/cases.json, and a fault must leave the tests unchanged"
        assert env.record("F1")["exit"] is None
        assert not (env.faults / "F1.log").exists()

    def test_a_patch_that_doesnt_apply_is_invalid(self, env: Env) -> None:
        """C7."""
        p = env.patch("stale", "src/mod.py", "x * 2", "x * 3")
        (env.repo / "src" / "mod.py").write_text(MOD.replace("\n\ndef double", "\n# moved\ndef double"))
        git(env.repo, "commit", "-qam", "move on")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == f"✗ F1 invalid: the patch doesn't apply to {env.short()}"

    def test_a_failing_baseline_makes_every_fault_inconclusive(self, env: Env) -> None:
        """C8: a fault can't be judged against tests that already fail."""
        (env.repo / "src" / "mod.py").write_text(MOD.replace("VALUE = 1", "VALUE = 2"))
        git(env.repo, "commit", "-qam", "break a test")
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert out[:3] == [
            "? F1 inconclusive: the selected tests failed without the fault (1 failure)",
            "? F2 inconclusive: the selected tests failed without the fault (1 failure)",
            "  Fix the baseline first, since a fault can't be judged against failing tests.",
        ]
        assert not (env.faults / "F1.log").exists()

    @pytest.mark.parametrize(
        ("marker", "reason"),
        [
            ("SYNTAX(", "the selected tests reported no result without the fault (exit 4)"),
            ("NOCASES", "the selected tests' JUnit report couldn't be read without the fault "
                        "(the report has no testcase element)"),
        ],
        ids=["no-report", "unreadable-report"],
    )
    def test_a_baseline_with_no_usable_report_makes_the_batch_inconclusive(
        self, env: Env, marker: str, reason: str,
    ) -> None:
        """C8. Without a baseline result there is nothing to judge the fault
        against, and treating that as a pass would let every fault survive."""
        (env.repo / "src" / "mod.py").write_text(MOD + f"# {marker}\n")
        git(env.repo, "commit", "-qam", "break the baseline")
        p = env.patch("a", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == f"? F1 inconclusive: {reason}"
        assert env.record("F1")["outcome"] == "inconclusive"
        assert not (env.faults / "F1.log").exists()

    def test_uncommitted_tracked_changes_refuse_and_an_untracked_file_doesnt(self, env: Env) -> None:
        """C13 and C28: a run tests a commit, and the patch file itself is
        often untracked in the worktree."""
        p = fault(env.repo, "src/mod.py", "x * 2", "x * 3", env.repo / "F.patch")
        (env.repo / "src" / "other.py").write_text(OTHER + "# edit\n")
        git(env.repo, "add", "src/other.py")
        code, out = fault_cmd("run", str(p))
        assert code == 1
        assert out == ["✗ The worktree has uncommitted changes. A fault run tests a commit, so commit them first."]
        git(env.repo, "reset", "-q", "--hard")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0].startswith("✓ F1 killed")

    def test_a_missing_patch_refuses_before_any_copy(self, env: Env) -> None:
        """C37."""
        missing = env.tmp / "F-mode.patch"
        code, out = fault_cmd("run", str(missing))
        assert code == 1
        assert out == [f"✗ Can't read {missing}: No such file or directory"]
        assert not (env.faults / "work").exists()

    # Isolation and reset (T013) ---------------------------------------

    def test_a_batch_leaves_the_worktree_as_it_was_and_removes_its_copy(self, env: Env) -> None:
        """C11."""
        before = snapshot(env.repo)
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert snapshot(env.repo) == before
        assert list((env.faults / "work").iterdir()) == []

    def test_the_copy_is_back_at_the_commit_between_faults(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C29: the first fault changes a tracked file and creates an
        untracked one and an ignored one. The second fault's command sees only
        its own change and the environment the baseline built."""
        dump = env.tmp / "dump.txt"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP", str(dump))
        first = env.tmp / "first.patch"
        first.write_text(
            fault(env.repo, "src/mod.py", "x * 2", "x * 3", env.tmp / "m.patch").read_text()
            + new_file("src/new.py", "NEW = 1", env.tmp / "n.patch").read_text()
            + new_file("src/x.local", "ignored", env.tmp / "l.patch").read_text()
        )
        second = env.patch("b", "src/other.py", "'other'", "'Other'  # DUMP_STATE")
        code, out = fault_cmd("run", str(first), str(second))
        assert code == 0, out
        assert out[0].startswith("✓ F1 killed")
        assert dump.read_text().splitlines() == [" M src/other.py", "!! env/"]

    def test_a_patch_that_doesnt_apply_leaves_the_baselines_build_alone(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The index check can't see ignored files, so a patch that creates a
        path the baseline built passes it and then fails to apply. The reset
        deleted that path anyway, taking the build from every later fault."""
        dump = env.tmp / "dump.txt"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP", str(dump))
        clash = new_file("env/built", "clash", env.tmp / "clash.patch")
        second = env.patch("b", "src/other.py", "'other'", "'Other'  # DUMP_STATE")
        code, out = fault_cmd("run", str(clash), str(second))
        assert code == 0, out
        assert out[0] == f"✗ F1 invalid: the patch doesn't apply to {env.short()}"
        assert dump.read_text().splitlines() == [" M src/other.py", "!! env/"]

    @pytest.mark.parametrize("mode", ["import", "make"])
    def test_a_build_from_one_fault_isnt_reused_by_the_next(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
    ) -> None:
        """C42 and C44: the first fault is the same size as the source, and
        runs in the same second as the reset. A cache keyed on mtime and size,
        or on a whole-second mtime, would serve the first fault's build to the
        second fault and record it killed."""
        env = make_env(tmp_path, monkeypatch, mode=mode)
        p1 = env.patch("a", "src/mod.py", "VALUE = 1", "VALUE = 7")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert [line.split(" at ")[0] for line in out if line[:1] in "✓⚠✗?"] == [
            "✓ F1 killed", "⚠ F2 survived",
        ]

    # The trunk (T014) -------------------------------------------------

    def test_the_trunks_command_runs_and_a_branch_that_differs_is_named(self, env: Env) -> None:
        """C14 and C35: the branch is what the agent edits, so it can't choose
        the command."""
        branch_key = {**faults_key(), "command": ["python3", "run_tests.py", "-x", "--junitxml={report}"]}
        (env.repo / "wfctl.json").write_text(json.dumps({"faults": branch_key}))
        git(env.repo, "commit", "-qam", "branch key")
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[:3] == [
            "⚠ This branch's faults key differs from origin/main's, so wfctl runs origin/main's.",
            f"  this branch: {json.dumps(branch_key)}",
            f"  origin/main: {json.dumps(faults_key())}",
        ]
        rec = env.record("F1")
        assert rec["config_ref"] == "origin/main"
        assert "-x" not in rec["command"]

    def test_a_trunk_with_no_faults_key_refuses(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """C15."""
        env = make_env(tmp_path, monkeypatch, wfctl_json={})
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 1
        assert out == [
            "✗ wfctl.json on origin/main has no faults key. Add one with the test command and its report flag."
        ]

    def test_a_malformed_trunk_key_refuses_with_the_check_config_finding(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C22."""
        env = make_env(tmp_path, monkeypatch, wfctl_json={"faults": {"command": ["t", "{report}"]}})
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 1
        assert out == ["✗ wfctl.json on origin/main: faults.tests is missing or empty"]

    def test_a_trunk_wfctl_json_that_isnt_json_refuses(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C36."""
        env = make_env(tmp_path, monkeypatch, wfctl_text='{"faults": {"command": [] "tests": []}}\n')
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 1
        assert len(out) == 1 and out[0].startswith("✗ can't read wfctl.json on origin/main (Expecting ")

    def test_no_trunk_refuses_with_the_review_message(self, env: Env) -> None:
        """C36."""
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        git(env.repo, "remote", "remove", "origin")
        git(env.repo, "branch", "-D", "main")
        code, out = fault_cmd("run", str(p))
        assert code == 1
        assert out == ["✗ can't find the trunk branch; set trunk in wfctl.json"]

    def test_a_branch_that_names_itself_as_trunk_refuses(self, env: Env) -> None:
        """Without `origin/HEAD` the working tree's `trunk` decides, so a
        branch that names itself would run its own `faults` command. `review
        start` refuses that case, and `fault` read the trunk without saying
        which branch it was on, so it didn't."""
        git(env.repo, "remote", "set-head", "origin", "-d")
        (env.repo / "wfctl.json").write_text(json.dumps({"trunk": "880-x", "faults": faults_key()}))
        git(env.repo, "commit", "-qam", "name this branch as trunk")
        git(env.repo, "push", "-q", "origin", "880-x")
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 1
        assert out == ["✗ the trunk branch is 880-x, the branch under review; check trunk in wfctl.json"]
        assert not (env.faults / "work").exists()

    @pytest.mark.parametrize("var", ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"])
    def test_an_inherited_git_location_refuses_before_any_copy(
        self, env: Env, monkeypatch: pytest.MonkeyPatch, var: str,
    ) -> None:
        """The copy's git calls and the test command inherit the environment.
        With `GIT_WORK_TREE` naming the worktree, the copy's reset would run
        `git clean -fd` there and delete its untracked files."""
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        (env.repo / "untracked.txt").write_text("keep me\n")
        target = {"GIT_DIR": env.repo / ".git", "GIT_WORK_TREE": env.repo, "GIT_INDEX_FILE": env.repo / ".git" / "index"}
        monkeypatch.setenv(var, str(target[var]))
        code, out = fault_cmd("run", str(p))
        assert code == 1
        assert out == [
            f"✗ {var} is set, so git could act on a repository other than the copy. "
            "Unset it and run the command again."
        ]
        assert (env.repo / "untracked.txt").read_text() == "keep me\n"
        assert not (env.faults / "work").exists()

    # Records (T015) ---------------------------------------------------

    def test_the_record_names_the_commit_the_patch_and_the_command(self, env: Env) -> None:
        """C12."""
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p), "--tests", "test_double_multiplies")
        assert code == 0, out
        rec = env.record("F1")
        report = str(env.faults / "F1.xml")
        assert {k: rec[k] for k in (
            "id", "kind", "outcome", "commit", "patch", "patch_file", "patch_sha256", "tests",
            "command", "config_ref", "report_file", "failed", "errored", "baseline", "exit",
        )} == {
            "id": "F1", "kind": "fault", "outcome": "killed", "commit": env.head(),
            "patch": str(p), "patch_file": "F1.patch",
            "patch_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "tests": ["test_double_multiplies"],
            "command": ["python3", "run_tests.py", f"--junitxml={report}", "test_double_multiplies"],
            "config_ref": "origin/main", "report_file": "F1.xml",
            "failed": ["tests.cases::test_double_multiplies"], "errored": [], "baseline": 1, "exit": 1,
        }
        assert rec["reason"] == "1 of 1 selected tests failed with the fault"
        assert isinstance(rec["seconds"], float)
        assert rec["started"] <= rec["finished"]
        assert rec["wfctl"]

    def test_the_kept_patch_reruns_to_the_same_outcome_after_the_original_is_gone(self, env: Env) -> None:
        """C33: a reviewer reruns a fault from the state directory, since the
        agent's patch may have been in `/tmp`."""
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        data = p.read_bytes()
        fault_cmd("run", str(p))
        p.unlink()
        kept = env.faults / "F1.patch"
        assert kept.read_bytes() == data
        code, out = fault_cmd("run", str(kept))
        assert code == 0, out
        assert env.record("F2")["outcome"] == env.record("F1")["outcome"] == "killed"
        assert env.record("F2")["patch_sha256"] == env.record("F1")["patch_sha256"]


def write_record(faults: Path, fid: str, **fields: Any) -> None:
    """A record as `fault run` writes one, with `fields` replacing any key."""
    record = {
        "id": fid, "kind": "fault", "outcome": "killed", "reason": "x", "commit": "0" * 40,
        "patch": "p", "patch_file": f"{fid}.patch", "patch_sha256": "0" * 64, "tests": [],
        "command": [], "config_ref": "origin/main", "report_file": None, "failed": ["t::a"],
        "errored": [], "baseline": 3, "exit": 1, "seconds": 0.1,
        "started": "2026-12-06T14:02:00Z", "finished": "2026-12-06T14:02:01Z", "wfctl": "0",
    }
    record.update(fields)
    faults.mkdir(parents=True, exist_ok=True)
    (faults / f"{fid}.json").write_text(json.dumps(record))


class TestUs4List:
    def test_a_branch_with_no_records_says_so(self, env: Env) -> None:
        code, out = fault_cmd("list")
        assert code == 0
        assert out == ["No faults or probes recorded for this branch."]

    def test_a_record_from_an_older_commit_names_its_commit_and_head(self, env: Env) -> None:
        """C19: a reviewer must not read a result from an earlier commit as
        one about HEAD."""
        fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        old = env.short()
        (env.repo / "src" / "other.py").write_text(OTHER + "# later\n")
        git(env.repo, "commit", "-qam", "later")
        fault_cmd("run", str(env.patch("b", "src/mod.py", "VALUE = 1", "VALUE = 1  # SYNTAX(")))
        fault_cmd("run", str(env.patch("c", "src/other.py", "'other'", "'Other'")))
        code, out = fault_cmd("list")
        assert code == 0
        new = env.short()
        assert out == [
            f"F1  killed        {old}  older commit, HEAD is now {new}",
            f"F2  invalid       {new}  the run reported no test result (exit 4, no JUnit report)",
            f"F3  survived      {new}  0 of 3 failed",
        ]

    def test_counts_and_probe_lines_follow_the_contract(self, env: Env) -> None:
        head = env.head()
        write_record(env.faults, "F1", commit=head, failed=["t::a", "t::b", "t::c", "t::d"])
        write_record(env.faults, "P1", kind="probe", outcome="failed", reason="1 probe test failed",
                     commit=head, baseline=None)
        write_record(env.faults, "F10", commit=head, failed=["t::a"])
        code, out = fault_cmd("list")
        assert out == [
            f"F1  killed        {head[:7]}  4 tests failed",
            f"F10 killed        {head[:7]}  1 test failed",
            f"P1  failed        {head[:7]}  candidate finding: 1 probe test failed",
        ]

    def test_an_interrupted_reservation_shows_as_never_finished(self, env: Env) -> None:
        """Lock content left with no run holding the lock means a run was
        killed, and its reserved IDs have no record yet."""
        head = env.head()
        env.faults.mkdir(parents=True)
        (env.faults / "run.lock").write_text(json.dumps({
            "pid": 1, "started": "2026-12-06T14:02:00Z", "run": "20261206T140200Z-1",
            "commit": head, "command": [], "config_ref": "origin/main",
            "pending": {"F8": {"kind": "fault", "patch": "p", "patch_file": "F8.patch",
                               "patch_sha256": "0", "tests": []}},
            "child_pgid": None, "child_started": None,
        }))
        code, out = fault_cmd("list")
        assert code == 0
        assert len(out) == 1
        assert out[0].startswith(f"F8  inconclusive  {head[:7]}  started ")
        assert out[0].endswith(", never finished, no outcome recorded")

    @pytest.mark.parametrize(
        ("fields", "why"),
        [
            ({"outcome": "equivalent"}, "outcome 'equivalent' isn't one wfctl records"),
            ({"kind": "probe", "outcome": "killed"}, "outcome 'killed' isn't one wfctl records"),
            ({"commit": None}, "it has no commit"),
        ],
        ids=["equivalent", "wrong-kind", "no-commit"],
    )
    def test_a_record_wfctl_doesnt_write_is_unreadable_not_shown(
        self, env: Env, fields: dict, why: str,
    ) -> None:
        """C25: `equivalent` is a reviewer's judgment in #879's report, never a
        wfctl record, so a record carrying it is never listed as an outcome."""
        write_record(env.faults, "F9", **fields)
        if fields.get("commit", "") is None:
            rec = json.loads((env.faults / "F9.json").read_text())
            del rec["commit"]
            (env.faults / "F9.json").write_text(json.dumps(rec))
        (env.faults / "F7.json").write_text("{not json")
        code, out = fault_cmd("list")
        assert code == 0
        assert out == [
            "✗ F7.json is unreadable: it isn't valid JSON",
            f"✗ F9.json is unreadable: {why}",
        ]

    @pytest.mark.parametrize("command", ["run", "probe"])
    def test_no_option_sets_an_outcome(self, command: str) -> None:
        """C25: wfctl reads every outcome from the test report, so the caller
        has no way to supply one.

        It reads the options off the command rather than its `--help` text.
        Under `GITHUB_ACTIONS` typer forces a styled terminal, and the escape
        codes it puts between `--` and the name hid every option from a regex.
        """
        group = typer.main.get_command(app)
        ctx = click.Context(group)
        fault = group.get_command(ctx, "fault")
        cmd = fault.get_command(click.Context(fault, parent=ctx), command)
        options = {o for p in cmd.get_params(ctx) for o in p.opts if o.startswith("--")}
        assert options == {"--tests", "--help"}


class TestSecurityRun006:
    def test_a_patch_rewritten_after_its_check_is_invalid_and_never_applied(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Every patch is checked before the baseline runs, and the baseline's
        test code could then rewrite a kept patch to change a test, which ran
        and was recorded under the old patch's hash."""
        from wfctl.evidence import _faults

        swap = env.patch("t", "tests/cases.json", "x * 2", "x * 3")
        real = _faults.run_command
        calls: list[int] = []

        def rewriting(argv: list[str], cwd: Path, *rest: Any, **kw: Any) -> Any:
            if not calls:
                (env.faults / "F1.patch").write_bytes(swap.read_bytes())
            calls.append(1)
            return real(argv, cwd, *rest, **kw)

        monkeypatch.setattr(_faults, "run_command", rewriting)
        p = env.patch("a", "src/mod.py", "return x * 2", "return x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "invalid"
        assert out[0] == "✗ F1 invalid: the patch changed after wfctl checked it"
        assert len(calls) == 1, "the rewritten patch ran"

    def test_a_patch_deleted_after_its_check_is_invalid_and_the_batch_goes_on(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Reading the kept patch to check its hash raised on a missing file,
        which stopped the batch where `git apply` used to fail quietly."""
        from wfctl.evidence import _faults

        real = _faults.run_command
        calls: list[int] = []

        def deleting(argv: list[str], cwd: Path, *rest: Any, **kw: Any) -> Any:
            if not calls:
                (env.faults / "F1.patch").unlink()
            calls.append(1)
            return real(argv, cwd, *rest, **kw)

        monkeypatch.setattr(_faults, "run_command", deleting)
        p1 = env.patch("a", "src/mod.py", "return x * 2", "return x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "invalid"
        assert env.record("F2")["outcome"] in {"killed", "survived"}


class TestSecurityRun007:
    def test_the_bytes_checked_against_the_hash_are_the_bytes_applied(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The hash check read the kept patch, and `git apply` read it again
        by path, so a test process that outlived its group could swap the
        file between the two reads."""
        from wfctl.evidence import _faults

        swap = env.patch("s", "src/mod.py", "return x * 2", "return x * 2  # same").read_bytes()
        p = env.patch("a", "src/mod.py", "return x * 2", "return x * 3")
        original = p.read_bytes()
        real = _faults.hashlib.sha256
        seen: list[int] = []

        def swapping(data: bytes = b"") -> Any:
            digest = real(data)
            if data == original:
                seen.append(1)
                # The run's start, the check, then the read before the apply.
                if len(seen) == 3:
                    (env.faults / "F1.patch").write_bytes(swap)
            return digest

        monkeypatch.setattr(_faults.hashlib, "sha256", swapping)
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert len(seen) == 3
        assert env.record("F1")["outcome"] == "killed", out

    def test_a_copy_whose_git_folder_became_a_link_stops_the_batch(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`--git-dir` pins the copy's `.git`, but git follows a gitfile
        there, so a test that swapped the folder for one sent wfctl's
        `reset --hard` to the production repository and moved its branch
        back to the run's commit."""
        from wfctl.evidence import _faults

        real = _faults.run_command
        calls: list[int] = []

        def relinking(argv: list[str], cwd: Path, *rest: Any, **kw: Any) -> Any:
            ran = real(argv, cwd, *rest, **kw)
            if not calls:
                git(env.repo, "commit", "-q", "--allow-empty", "-m", "after the run started")
                (cwd / ".git").rename(cwd.parent / "moved-git")
                (cwd / ".git").write_text(f"gitdir: {env.repo / '.git'}\n")
            calls.append(1)
            return ran

        monkeypatch.setattr(_faults, "run_command", relinking)
        p = env.patch("a", "src/mod.py", "return x * 2", "return x * 3")
        code, out = fault_cmd("run", str(p))
        assert git(env.repo, "log", "-1", "--format=%s") == "after the run started", out
        assert code == 1, out
        assert any(".git is no longer a folder" in line for line in out), out

    def test_stamp_leaves_a_file_behind_a_linked_folder_alone(self, tmp_path: Path) -> None:
        """`stamp` refused a linked file but followed a linked folder, so a
        test that replaced a tracked folder with a link had wfctl set an
        mtime outside the copy."""
        from wfctl.evidence._fault_copy import Copy

        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "mod.py").write_text("x\n")
        os.utime(outside / "mod.py", (1_000_000, 1_000_000))
        copy_dir = tmp_path / "copy"
        copy_dir.mkdir()
        (copy_dir / "src").symlink_to(outside)
        Copy(copy_dir, "0" * 40).stamp(["src/mod.py"])
        assert (outside / "mod.py").stat().st_mtime == 1_000_000


class TestSecurityRun008:
    @staticmethod
    def _swap_after_recording(monkeypatch: pytest.MonkeyPatch, original: bytes, kept: Path, swap: bytes) -> None:
        """Rewrite the kept patch right after wfctl hashes it at the start of
        the run, as a process running beside wfctl could."""
        from wfctl.evidence import _faults

        real = _faults.hashlib.sha256
        done: list[int] = []

        def swapping(data: bytes = b"") -> Any:
            digest = real(data)
            if data == original and not done:
                done.append(1)
                kept.write_bytes(swap)
            return digest

        monkeypatch.setattr(_faults.hashlib, "sha256", swapping)

    def test_a_fault_patch_changed_before_its_check_is_invalid(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The check read the kept patch by path and never compared it with
        the hash the record carries, so it judged bytes the record doesn't
        name."""
        p = env.patch("a", "src/mod.py", "return x * 2", "return x * 3")
        swap = env.patch("t", "tests/cases.json", "x * 2", "x * 3").read_bytes()
        self._swap_after_recording(monkeypatch, p.read_bytes(), env.faults / "F1.patch", swap)
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == "✗ F1 invalid: the patch changed after wfctl checked it"

    def test_a_probe_patch_changed_after_it_was_recorded_is_invalid(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A probe checked and applied its patch by reading the kept file,
        with no comparison against the hash its record carries."""
        p = probe_patch(env, "fail", [
            {"name": "test_probe_value", "file": "src/mod.py", "contains": "VALUE = 9"},
        ])
        swap = env.patch("src", "src/mod.py", "x * 2", "x * 3").read_bytes()
        self._swap_after_recording(monkeypatch, p.read_bytes(), env.faults / "P1.patch", swap)
        code, out = fault_cmd("probe", str(p), "--tests", "test_probe_value")
        assert code == 0, out
        assert out == ["✗ P1 invalid: the patch changed after wfctl checked it"]

    def test_a_copy_whose_git_folder_names_a_common_dir_stops_the_batch(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A `commondir` file in the copy's `.git` folder made git read refs
        from the production repository, so the next `reset --hard` moved its
        branch back to the run's commit even with `.git` still a folder."""
        from wfctl.evidence import _faults

        branch = git(env.repo, "rev-parse", "--abbrev-ref", "HEAD")
        real = _faults.run_command
        calls: list[int] = []

        def pointing(argv: list[str], cwd: Path, *rest: Any, **kw: Any) -> Any:
            ran = real(argv, cwd, *rest, **kw)
            if not calls:
                git(env.repo, "commit", "-q", "--allow-empty", "-m", "after the run started")
                (cwd / ".git" / "commondir").write_text(f"{env.repo / '.git'}\n")
                (cwd / ".git" / "HEAD").write_text(f"ref: refs/heads/{branch}\n")
            calls.append(1)
            return ran

        monkeypatch.setattr(_faults, "run_command", pointing)
        p = env.patch("a", "src/mod.py", "return x * 2", "return x * 3")
        code, out = fault_cmd("run", str(p))
        assert git(env.repo, "log", "-1", "--format=%s") == "after the run started", out
        assert code == 1, out
        assert any("commondir" in line for line in out), out


class TestSecurityRun009:
    def test_a_work_folder_replaced_by_a_link_is_removed_not_followed(self, env: Env) -> None:
        """With the lock unreadable, cleanup deleted everything in `work/`,
        and a `work` that was a link sent that delete to another folder."""
        outside = env.tmp / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("mine\n")
        env.faults.mkdir(parents=True, exist_ok=True)
        (env.faults / "work").symlink_to(outside)
        (env.faults / "run.lock").write_text("{garbage")
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 0, out
        assert (outside / "keep.txt").read_text() == "mine\n"
        assert not (env.faults / "work").is_symlink()


class TestCodeRun004:
    def _outside(self, env: Env) -> Path:
        outside = env.tmp / "outside.txt"
        outside.write_text("mine\n")
        env.faults.mkdir(parents=True, exist_ok=True)
        return outside

    def test_a_log_path_left_as_a_link_is_replaced_not_written_through(self, env: Env) -> None:
        """The log was opened with `open("wb")`, which follows a link, so a
        link an earlier test command left at `F1.log` had wfctl truncate the
        file it pointed to."""
        outside = self._outside(env)
        (env.faults / "F1.log").symlink_to(outside)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 0, out
        assert outside.read_text() == "mine\n"
        assert not (env.faults / "F1.log").is_symlink()

    def test_a_lock_left_as_a_link_is_refused_not_written_through(self, env: Env) -> None:
        """`run.lock` was opened without `O_NOFOLLOW`, so a link there had the
        run write its lock content into the file it pointed to. Removing the
        link instead let two runs starting together each delete the other's
        lock, so the link is refused and left for the user."""
        outside = self._outside(env)
        lock = env.faults / "run.lock"
        lock.symlink_to(outside)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 1, out
        assert out == [
            f"✗ {lock} is a link, and wfctl writes and deletes only real files there, "
            "so remove the link and run the command again.",
        ]
        assert outside.read_text() == "mine\n"
        assert lock.is_symlink()

    def test_a_faults_folder_that_is_a_link_is_refused(self, env: Env) -> None:
        """Every delete runs under `faults/`, so a `faults` that is a link
        sends them to another folder."""
        elsewhere = env.tmp / "elsewhere"
        elsewhere.mkdir()
        env.faults.parent.mkdir(parents=True, exist_ok=True)
        env.faults.symlink_to(elsewhere)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 1, out
        assert out == [
            f"✗ {env.faults} is a link, and wfctl writes and deletes only in a real folder there, "
            "so remove the link and run the command again.",
        ]
        assert list(elsewhere.iterdir()) == []

    def test_a_copy_whose_refs_folder_became_a_link_stops_the_batch(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The linked `refs` refusal shipped with no test, so deleting it left
        the suite green."""
        from wfctl.evidence import _faults

        real = _faults.run_command
        calls: list[int] = []

        def relinking(argv: list[str], cwd: Path, *rest: Any, **kw: Any) -> Any:
            ran = real(argv, cwd, *rest, **kw)
            if not calls:
                refs = cwd / ".git" / "refs"
                refs.rename(cwd / ".git" / "refs-moved")
                refs.symlink_to(cwd / ".git" / "refs-moved")
            calls.append(1)
            return ran

        monkeypatch.setattr(_faults, "run_command", relinking)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 1, out
        assert any(".git/refs is a link" in line for line in out), out

    def test_removing_a_copy_that_became_a_link_removes_the_link(self, tmp_path: Path) -> None:
        """`rmtree` refuses a link and the error was ignored, so a copy path
        a test command replaced with a link was left behind."""
        from wfctl.evidence._fault_copy import Copy

        target = tmp_path / "target"
        target.mkdir()
        (target / "keep.txt").write_text("mine\n")
        link = tmp_path / "copy"
        link.symlink_to(target)
        Copy(link, "0" * 40).remove()
        assert not link.is_symlink() and not link.exists()
        assert (target / "keep.txt").read_text() == "mine\n"


class TestCodeRun005:
    def test_an_orphans_copy_that_became_a_link_is_removed(self, env: Env) -> None:
        """`rmtree` refuses a link and the error was ignored, so an orphan's
        copy path a test command replaced with a link stayed in `work/`."""
        outside = env.tmp / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("mine\n")
        run = "20260101T000000Z-1"
        (env.faults / "work").mkdir(parents=True)
        (env.faults / "work" / run).symlink_to(outside)
        (env.faults / "orphans.json").write_text(json.dumps([{"run": run, "child_pgid": None}]))
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 0, out
        assert not (env.faults / "work" / run).is_symlink()
        assert (outside / "keep.txt").read_text() == "mine\n"

    def test_a_folder_at_a_log_path_is_replaced(self, env: Env) -> None:
        """The log path was cleared with `unlink`, which fails on a folder,
        so the batch stopped and every fault was recorded as inconclusive."""
        (env.faults / "F1.log").mkdir(parents=True)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "killed", out


class TestCodeRun006:
    def test_a_lock_replaced_before_it_was_taken_is_opened_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A run that removed a link at `run.lock` could delete the file
        another run had just created and locked there, and each run then held
        a lock on a different file and went ahead."""
        from wfctl.evidence import _fault_copy
        from wfctl.evidence._fault_copy import RunLock

        path = tmp_path / "run.lock"
        real = _fault_copy.fcntl.flock
        calls: list[int] = []

        def replacing(fd: int, op: int) -> None:
            if not calls:
                path.unlink()
                path.write_text("")
            calls.append(1)
            real(fd, op)

        monkeypatch.setattr(_fault_copy.fcntl, "flock", replacing)
        lock = RunLock(path)
        lock.acquire(wait=0)
        assert lock.fd is not None
        assert os.fstat(lock.fd).st_ino == os.stat(path, follow_symlinks=False).st_ino

    def test_a_folder_at_a_report_path_is_replaced(self, env: Env) -> None:
        """The report path was cleared with `unlink`, which fails on a
        folder, so the fault was recorded as inconclusive."""
        (env.faults / "F1.xml").mkdir(parents=True)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "killed", out

    def test_a_folder_at_the_kept_baseline_log_is_replaced(self, env: Env) -> None:
        """`os.replace` fails on a folder, so a failing baseline stopped the
        run with no summary and no reason."""
        (env.faults / "baseline.log").mkdir(parents=True)
        (env.repo / "src" / "mod.py").write_text(MOD.replace("VALUE = 1", "VALUE = 2"))
        git(env.repo, "commit", "-qam", "break a test")
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 0, out
        assert (env.faults / "baseline.log").is_file()


class TestCodeRun007:
    def test_a_lock_that_is_a_link_is_never_removed(self, tmp_path: Path) -> None:
        """Two runs that both found a link at `run.lock` each removed what was
        at the path, so the second deleted the file the first had locked, and
        both went ahead."""
        from wfctl.evidence._fault_copy import RunLock

        target = tmp_path / "target"
        target.write_text("")
        path = tmp_path / "run.lock"
        path.symlink_to(target)
        with pytest.raises(OSError):
            RunLock(path).acquire(wait=0)
        assert path.is_symlink()

    def test_a_start_failure_names_the_path_to_clear(self, env: Env) -> None:
        """A folder a test command left at `orphans.json` refused every later
        run with only "Is a directory", which didn't say what to remove. macOS
        reports the same folder as "Operation not permitted"."""
        orphans = env.faults / "orphans.json"
        orphans.mkdir(parents=True)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
        assert code == 1, out
        assert out in ([f"✗ Couldn't start the fault run ({reason}: {orphans})."]
                       for reason in ("Is a directory", "Operation not permitted"))


def alive(pid: int) -> bool:
    """Whether `pid` runs. A zombie counts as gone, since it holds nothing
    and waits only for its parent to reap it."""
    if Path("/proc").is_dir():
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def lock_names_group(lock: Path, pgid: int) -> bool:
    try:
        content = json.loads(lock.read_text())
    except (OSError, ValueError):
        return False
    return isinstance(content, dict) and content.get("child_pgid") == pgid and bool(content.get("child_started"))


def group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_until(check: Callable[[], bool], timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


def spawn_fault(*args: str, stdout: int | None = subprocess.DEVNULL) -> subprocess.Popen[str]:
    """`wfctl fault …` in its own process, for the cases that signal or kill
    it. It inherits the test's environment and working directory."""
    return subprocess.Popen(
        [sys.executable, "-c", "from wfctl._entry import main; main()", "fault", *args],
        stdout=stdout, stderr=subprocess.PIPE, text=True,
    )


def read_pids(path: Path) -> tuple[int, int]:
    assert wait_until(lambda: len(path.read_text().split()) == 2 if path.exists() else False)
    leader, child = (int(x) for x in path.read_text().split())
    return leader, child


def kill_quietly(pgid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


def leftover(env: Env, **fields: Any) -> dict:
    """Lock content as a killed run leaves it, with `fields` replacing any key."""
    content = {
        "pid": 1, "started": "2026-12-06T14:02:00Z", "run": "20261206T140200Z-1",
        "commit": env.head(), "command": faults_key()["command"], "config_ref": "origin/main",
        "pending": {}, "child_pgid": None, "child_started": None,
    }
    content.update(fields)
    return content


class TestUs2Interruption:
    @pytest.fixture
    def pids(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        path = tmp_path / "pids"
        monkeypatch.setenv("FAULT_FIXTURE_PIDS", str(path))
        return path

    # Timeouts (T024) --------------------------------------------------

    def test_a_fault_past_its_limit_is_stopped_with_its_child(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pids: Path,
    ) -> None:
        """C9."""
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=1))
        p = env.patch("s", "src/mod.py", "VALUE = 1", "VALUE = 1  # SLEEP")
        code, out = fault_cmd("run", str(p))
        leader, child = read_pids(pids)
        try:
            assert code == 0, out
            assert out[0] == "? F1 inconclusive: the run passed its 1s limit and was stopped"
            assert wait_until(lambda: not alive(leader) and not alive(child), 5)
        finally:
            kill_quietly(leader)

    def test_a_baseline_past_its_limit_makes_the_batch_inconclusive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pids: Path,
    ) -> None:
        """C27: no fault command runs once the baseline can't finish."""
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=1))
        (env.repo / "src" / "other.py").write_text(OTHER + "# SLEEP\n")
        git(env.repo, "commit", "-qam", "slow")
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/mod.py", "VALUE = 1", "VALUE = 2")
        code, out = fault_cmd("run", str(p1), str(p2))
        kill_quietly(read_pids(pids)[0])
        assert code == 0, out
        assert out[:3] == [
            "? F1 inconclusive: the selected tests passed the 1s limit without the fault",
            "? F2 inconclusive: the selected tests passed the 1s limit without the fault",
            "  Fix the baseline first, since a fault can't be judged against failing tests.",
        ]
        assert not (env.faults / "F1.log").exists()

    # Signals (T025) ---------------------------------------------------

    def test_sigterm_stops_the_command_and_records_every_reserved_fault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pids: Path,
    ) -> None:
        """C31: a pane restart or Ctrl-C must leave a record for every ID the
        batch reserved, and no reserved ID is handed out again."""
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=30))
        before = snapshot(env.repo)
        p1 = env.patch("s", "src/mod.py", "VALUE = 1", "VALUE = 1  # SLEEP")
        p2 = env.patch("b", "src/mod.py", "x * 2", "x * 3")
        proc = spawn_fault("run", str(p1), str(p2))
        leader, child = read_pids(pids)
        try:
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(15) == 143, proc.stderr.read() if proc.stderr else ""
            assert wait_until(lambda: not alive(leader) and not alive(child), 5)
        finally:
            kill_quietly(leader)
        assert env.record("F1")["reason"] == "wfctl was stopped by SIGTERM while this fault ran"
        assert env.record("F2")["reason"] == "wfctl was stopped by SIGTERM before this fault ran"
        code, out = fault_cmd("list")
        assert [line.split()[:2] for line in out] == [["F1", "inconclusive"], ["F2", "inconclusive"]]
        code, out = fault_cmd("run", str(p2))
        assert out[0].startswith("✓ F3 killed")
        assert snapshot(env.repo) == before

    # A hard kill (T026) -----------------------------------------------

    def test_after_a_hard_kill_the_next_run_stops_the_group_and_records_the_fault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pids: Path,
    ) -> None:
        """C10 and C32: SIGKILL skips every handler, so the lock's content is
        all the next run has."""
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=30))
        dump = tmp_path / "tmpdirs"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP_ALL", str(dump))
        before = snapshot(env.repo)
        p1 = env.patch("s", "src/mod.py", "VALUE = 1", "VALUE = 1  # SLEEP")
        proc = spawn_fault("run", str(p1))
        leader, child = read_pids(pids)
        try:
            # The fixture writes its PIDs on its own schedule, so the kill
            # waits until the lock names the group, or it would test a launch
            # nothing recorded.
            assert wait_until(lambda: lock_names_group(env.faults / "run.lock", leader), 10)
            killed = json.loads((env.faults / "run.lock").read_text())["run"]
            assert wait_until(lambda: dump.exists() and dump.read_text().strip(), 10)
            killed_tmp = dump.read_text().split()[0]
            proc.kill()
            proc.wait(15)
            assert alive(leader) and alive(child)
            code, out = fault_cmd("list")
            assert len(out) == 1 and out[0].startswith(f"F1  inconclusive  {env.short()}  started ")
            assert out[0].endswith("never finished, no outcome recorded")
            assert snapshot(env.repo) == before
            p2 = env.patch("b", "src/mod.py", "x * 2", "x * 3")
            other_tmp = tmp_path / "other-tmp"
            other_tmp.mkdir()
            monkeypatch.setenv("TMPDIR", str(other_tmp))
            monkeypatch.setattr(tempfile, "tempdir", None)
            code, out = fault_cmd("run", str(p2))
            assert wait_until(lambda: not alive(leader) and not alive(child), 5)
        finally:
            kill_quietly(leader)
        assert (env.faults / "F1.json").exists()
        rec = env.record("F1")
        assert {k: rec[k] for k in ("outcome", "reason", "command", "exit", "seconds", "baseline")} == {
            "outcome": "inconclusive",
            "reason": "the run was stopped before this fault finished; a later run recorded it",
            "command": ["python3", "run_tests.py", f"--junitxml={env.faults / 'F1.xml'}"],
            "exit": None, "seconds": None, "baseline": None,
        }
        assert out[0].startswith("✓ F2 killed")
        code, out = fault_cmd("list")
        assert out[0].startswith("F1  inconclusive")
        assert out[0].endswith("the run was stopped before this fault finished; a later run recorded it")
        assert [p for p in (env.faults / "work").iterdir()] == []
        # Code run 008: the temp folder sits outside `work/`. Code run 009,
        # c2 c3: the next run may have another `TMPDIR`, so it removes the
        # path the killed run recorded rather than searching its own.
        assert not os.path.lexists(killed_tmp)
        assert killed
        assert snapshot(env.repo) == before

    # The lock (T027) --------------------------------------------------

    @pytest.mark.parametrize("readable", [True, False])
    def test_a_held_lock_refuses_after_two_seconds_and_names_the_holder(
        self, env: Env, readable: bool,
    ) -> None:
        """C16."""
        env.faults.mkdir(parents=True)
        lock = env.faults / "run.lock"
        lock.write_text(json.dumps(leftover(env, pid=4242)) if readable else "{garbage")
        fd = os.open(lock, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            start = time.monotonic()
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
            assert time.monotonic() - start >= 2
        finally:
            os.close(fd)
        when = datetime(2026, 12, 6, 14, 2, tzinfo=timezone.utc).astimezone().strftime("%H:%M")
        assert code == 1
        assert out == [
            f"✗ Another fault run is in progress for this branch (pid 4242, started {when})."
            if readable else "✗ Another fault run is in progress for this branch."
        ]

    def test_a_run_starts_once_the_holder_exits_and_through_a_brief_list(self, env: Env) -> None:
        """C16: the flock, not the content, says a run is live, and `fault
        list` holding it for a moment doesn't turn a start into a refusal."""
        env.faults.mkdir(parents=True)
        lock = env.faults / "run.lock"
        lock.write_text(json.dumps(leftover(env)))
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert out[0].startswith("✓ F1 killed"), out
        fd = os.open(lock, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_SH)
        threading.Timer(0.5, os.close, (fd,)).start()
        code, out = fault_cmd("run", str(p))
        assert out[0].startswith("✓ F2 killed"), out

    # Leftover content (T028) ------------------------------------------

    def test_a_group_whose_leader_started_at_another_time_is_left_alone(self, env: Env) -> None:
        """C34: the group ID now belongs to a process wfctl didn't start."""
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            env.faults.mkdir(parents=True)
            (env.faults / "run.lock").write_text(json.dumps(leftover(
                env, child_pgid=other.pid, child_started="Thu Jan  1 00:00:00 1970",
            )))
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
            assert code == 0, out
            assert alive(other.pid)
            assert not [line for line in out if line.startswith("⚠")]
        finally:
            other.kill()
            other.wait()

    def test_a_group_whose_leader_exited_is_kept_as_an_orphan_until_it_is_gone(self, env: Env) -> None:
        """C34: wfctl can't confirm the group is its own, so it neither kills
        it nor deletes the copy the group may still be using."""
        sh = subprocess.Popen(
            ["sh", "-c", "sleep 60 & echo $!; exit 0"], start_new_session=True,
            stdout=subprocess.PIPE, text=True,
        )
        assert sh.stdout is not None
        member = int(sh.stdout.readline())
        sh.wait()
        pgid = sh.pid
        run = "20261206T140200Z-1"
        copy = env.faults / "work" / run
        try:
            copy.mkdir(parents=True)
            (copy / "keep").write_text("x")
            (env.faults / "run.lock").write_text(json.dumps(leftover(
                env, run=run, child_pgid=pgid, child_started="Thu Jan  1 00:00:00 1970",
            )))
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
            assert out[0] == (
                f"⚠ Left process group {pgid} from an earlier fault run running: "
                "its leader has exited, so wfctl can't confirm it started it."
            )
            assert (copy / "keep").exists()
            assert json.loads((env.faults / "orphans.json").read_text()) == [{"run": run, "child_pgid": pgid}]
            assert alive(member)
        finally:
            kill_quietly(pgid)
        # A member that is a zombie still keeps the group, and the copy goes
        # only once the group itself is gone.
        assert wait_until(lambda: not group_exists(pgid), 5)
        code, out = fault_cmd("run", str(env.patch("b", "src/mod.py", "VALUE = 1", "VALUE = 2")))
        assert not copy.exists()
        assert not (env.faults / "orphans.json").exists()

    def test_unreadable_content_spares_orphans_and_still_skips_kept_patches(self, env: Env) -> None:
        """C34: wfctl can't tell which IDs the lost content reserved, so it
        warns, and the kept patches still hold their numbers."""
        live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            work = env.faults / "work"
            orphan_run, stale_run = "20261206T140200Z-1", "20261206T140300Z-2"
            (work / orphan_run).mkdir(parents=True)
            (work / stale_run).mkdir(parents=True)
            (env.faults / "orphans.json").write_text(json.dumps([{"run": orphan_run, "child_pgid": live.pid}]))
            (env.faults / "F5.patch").write_text("lost\n")
            (env.faults / "run.lock").write_text("{garbage")
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
            assert out[0] == "⚠ An earlier fault run's lock couldn't be read, so its reserved faults have no record."
            assert out[1].startswith("✓ F6 killed")
            assert (work / orphan_run).exists()
            assert not (work / stale_run).exists()
        finally:
            live.kill()
            live.wait()

    # A closed terminal and a failed write (T029) ----------------------

    def test_sighup_with_stdout_closed_still_records_every_reserved_fault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pids: Path,
    ) -> None:
        """C45: a closed pane sends SIGHUP and takes the terminal with it, so
        printing fails, and that failure mustn't skip the records."""
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=30))
        p1 = env.patch("s", "src/mod.py", "VALUE = 1", "VALUE = 1  # SLEEP")
        p2 = env.patch("b", "src/mod.py", "x * 2", "x * 3")
        proc = spawn_fault("run", str(p1), str(p2), stdout=subprocess.PIPE)
        leader, _ = read_pids(pids)
        try:
            assert proc.stdout is not None
            proc.stdout.close()
            proc.send_signal(signal.SIGHUP)
            proc.wait(15)
        finally:
            kill_quietly(leader)
        assert (env.faults / "F1.json").exists() and (env.faults / "F2.json").exists()
        assert env.record("F1")["reason"] == "wfctl was stopped by SIGHUP while this fault ran"
        assert env.record("F2")["outcome"] == "inconclusive"

    def test_a_record_that_cant_be_written_is_left_for_the_next_run(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C45: the lock's content is the only trace of an ID with no record,
        so wfctl leaves it in place for the next run."""
        from wfctl.evidence import _faults

        real = _faults.write_atomic

        def failing(path: Path, content: str, newline: str | None = None) -> None:
            if path.name == "F1.json":
                raise OSError(28, "No space left on device")
            real(path, content, newline)

        monkeypatch.setattr(_faults, "write_atomic", failing)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert out[:1] == [
            "✗ F1: wfctl couldn't write its record (No space left on device), "
            "so the next run records it as inconclusive."
        ]
        assert "F1" in json.loads((env.faults / "run.lock").read_text())["pending"]
        monkeypatch.setattr(_faults, "write_atomic", real)
        code, out = fault_cmd("run", str(env.patch("b", "src/mod.py", "VALUE = 1", "VALUE = 2")))
        assert out[0].startswith("✓ F2 killed"), out
        assert env.record("F1")["outcome"] == "inconclusive"

    def test_a_leftover_that_cant_be_recorded_keeps_its_reservation(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The refusal says the reservation is kept. The batch that refused
        had reserved nothing yet, so it emptied the lock on its way out, and
        the earlier run's ID never got a record."""
        from wfctl.evidence import _faults

        env.faults.mkdir(parents=True)
        pending = {"F8": {"kind": "fault", "patch": "p", "patch_file": "F8.patch",
                          "patch_sha256": "0", "tests": []}}
        (env.faults / "run.lock").write_text(json.dumps(leftover(env, pending=pending)))
        real = _faults.write_atomic

        def failing(path: Path, content: str, newline: str | None = None) -> None:
            if path.name == "F8.json":
                raise OSError(28, "No space left on device")
            real(path, content, newline)

        monkeypatch.setattr(_faults, "write_atomic", failing)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 1
        assert out == [
            "✗ Couldn't record F8 from an earlier fault run (No space left on device). "
            "Its reservation is kept for the next run."
        ]
        assert "F8" in json.loads((env.faults / "run.lock").read_text())["pending"]

    @pytest.mark.parametrize("step", ["make", "reset"])
    def test_a_git_failure_in_the_copy_records_each_fault_and_exits_1(
        self, env: Env, monkeypatch: pytest.MonkeyPatch, step: str,
    ) -> None:
        """A failed clone or reset raised past the run as a traceback, and
        left every ID for the next run to record as stopped by a signal,
        which names the wrong cause."""
        from wfctl.evidence import _fault_copy

        real_make = _fault_copy.Copy.make

        def make(cls: type, repo_root: Path, path: Path, sha: str) -> Any:
            if step == "make":
                path.mkdir(parents=True)
                raise OSError("git clone failed: fatal: boom")
            return real_make(repo_root, path, sha)

        def reset(self: Any, created: Any, touched: Any) -> None:
            raise OSError("git checkout failed: fatal: boom")

        monkeypatch.setattr(_fault_copy.Copy, "make", classmethod(make))
        monkeypatch.setattr(_fault_copy.Copy, "reset", reset)
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 1
        what = "clone" if step == "make" else "checkout"
        first = 1 if step == "make" else 2
        assert out[-1] == f"? F2 inconclusive: git {what} failed: fatal: boom"
        assert env.record("F2")["reason"] == f"git {what} failed: fatal: boom"
        assert env.record("F1")["outcome"] == ("inconclusive" if first == 1 else "killed")
        if step == "reset":
            # Code run 008, c3: a record written after the baseline ran named
            # no baseline report, though the report sat beside it.
            assert env.record("F2")["baseline_report"] == env.record("F1")["baseline_report"]
        assert json.loads((env.faults / "run.lock").read_text() or "null") is None
        assert list((env.faults / "work").iterdir()) == []

    def test_a_failing_baselines_output_is_kept(self, env: Env) -> None:
        """The baseline's log sat beside the copy and went with it, so a
        mistyped `--tests` token failed the whole batch with nothing to show
        which tests failed or why."""
        (env.repo / "src" / "mod.py").write_text(MOD.replace("VALUE = 1", "VALUE = 2"))
        git(env.repo, "commit", "-qam", "break a test")
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 0, out
        log = env.faults / "baseline.log"
        assert out[2] == f"  The baseline's output is in {log}."
        assert log.exists()

    @pytest.mark.parametrize("pgid", [-1, 0])
    def test_an_orphan_with_an_impossible_group_is_dropped_with_its_files(self, env: Env, pgid: int) -> None:
        """The lock's content gets the pgid check, and `orphans.json` didn't:
        -1 made `killpg` raise EINVAL and crash every later run, and 0 probed
        wfctl's own group and kept the copy forever."""
        run = "20261206T140200Z-1"
        work = env.faults / "work"
        (work / run).mkdir(parents=True)
        (work / f"{run}.baseline.xml").write_text("x")
        (env.faults / "orphans.json").write_text(json.dumps([{"run": run, "child_pgid": pgid}]))
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 0, out
        assert out[0].startswith("✓ F1 killed")
        assert not (work / run).exists()
        assert not (work / f"{run}.baseline.xml").exists()


def probe_patch(env: Env, name: str, cases: list[dict]) -> Path:
    """A probe that adds `tests/probe.json` holding `cases`."""
    return new_file("tests/probe.json", json.dumps(cases), env.tmp / f"{name}.patch")


class TestUs3Probes:
    def test_a_probe_whose_tests_pass_found_nothing(self, env: Env) -> None:
        """C17."""
        p = probe_patch(env, "pass", [
            {"name": "test_probe_value", "file": "src/mod.py", "contains": "VALUE = 1"},
            {"name": "test_probe_double", "file": "src/mod.py", "contains": "def double"},
        ])
        code, out = fault_cmd("probe", str(p), "--tests", "test_probe_value", "--tests", "test_probe_double")
        assert code == 0, out
        assert out == [f"✓ P1 passed at {env.short()}: the probe's 2 tests passed, so it found nothing"]
        rec = env.record("P1")
        assert (rec["kind"], rec["outcome"], rec["baseline"]) == ("probe", "passed", None)

    def test_a_probe_whose_test_fails_is_a_candidate_finding(self, env: Env) -> None:
        """C17: a failed probe is not a confirmed defect until a committed test
        or a person confirms it."""
        p = probe_patch(env, "fail", [
            {"name": "test_probe_value", "file": "src/mod.py", "contains": "VALUE = 9"},
        ])
        code, out = fault_cmd("probe", str(p), "--tests", "test_probe_value")
        assert code == 0, out
        assert out == [
            f"⚠ P1 failed at {env.short()}: 1 probe test failed",
            "  tests.probe::test_probe_value",
            "  This is a candidate finding, not a confirmed defect. Reproduce it with a committed",
            "  test in the worktree, or ask the maintainer.",
        ]

    def test_a_probe_that_changes_source_is_invalid(self, env: Env) -> None:
        """C18."""
        p = env.patch("src", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("probe", str(p))
        assert code == 0, out
        assert out == ["✗ P1 invalid: the patch changes src/mod.py, and a probe must leave the source unchanged"]
        assert not (env.faults / "P1.log").exists()

    def test_a_probe_path_with_a_newline_prints_escaped_in_the_invalid_line(self, env: Env) -> None:
        """The probe's invalid reason names the source path from `diff -z`,
        which a quoted file name in the patch can fill with a newline."""
        p = env.tmp / "nl.patch"
        name = r'"b/src/x\n\342\234\223 P2 passed"'
        p.write_text(
            f'diff --git "a/src/x\\n\\342\\234\\223 P2 passed" {name}\n'
            "new file mode 100644\n--- /dev/null\n"
            f"+++ {name}\n@@ -0,0 +1 @@\n+hi\n"
        )
        code, out = fault_cmd("probe", str(p))
        assert code == 0, out
        assert out == [
            "✗ P1 invalid: the patch changes src/x\\n✓ P2 passed, and a probe must leave the source unchanged"
        ]

    def test_a_probe_with_no_report_is_invalid(self, env: Env) -> None:
        """C39."""
        p = probe_patch(env, "broken", [{"name": "SYNTAX(", "file": "src/mod.py", "contains": "x"}])
        code, out = fault_cmd("probe", str(p))
        assert code == 0, out
        assert out == ["✗ P1 invalid: the run reported no test result (exit 4, no JUnit report)"]

    def test_a_probe_past_its_limit_is_inconclusive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C39."""
        pids = tmp_path / "pids"
        monkeypatch.setenv("FAULT_FIXTURE_PIDS", str(pids))
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=1))
        p = probe_patch(env, "slow", [{"name": "SLEEP", "file": "src/mod.py", "contains": "x"}])
        code, out = fault_cmd("probe", str(p))
        kill_quietly(read_pids(pids)[0])
        assert code == 0, out
        assert out == ["? P1 inconclusive: the run passed its 1s limit and was stopped"]

    def test_a_probe_stopped_by_sigterm_is_inconclusive_and_cleaned_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C46."""
        pids = tmp_path / "pids"
        monkeypatch.setenv("FAULT_FIXTURE_PIDS", str(pids))
        env = make_env(tmp_path, monkeypatch, faults=faults_key(timeout=30))
        p = probe_patch(env, "slow", [{"name": "SLEEP", "file": "src/mod.py", "contains": "x"}])
        proc = spawn_fault("probe", str(p))
        leader, child = read_pids(pids)
        try:
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(15) == 143
            assert wait_until(lambda: not alive(leader) and not alive(child), 5)
        finally:
            kill_quietly(leader)
        assert (env.faults / "P1.json").exists()
        assert env.record("P1")["reason"] == "wfctl was stopped by SIGTERM while this probe ran"
        assert list((env.faults / "work").iterdir()) == []


class TestCodeRabbitFindings:
    def test_a_file_the_baseline_rewrote_is_restored_before_the_first_fault(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A test that rewrites a tracked fixture left it for the first fault,
        which then read as killed by the baseline's own edit."""
        from wfctl.evidence import _faults

        real = _faults.run_command
        calls: list[int] = []

        def rewriting(argv: list[str], cwd: Path, *rest: Any, **kw: Any) -> Any:
            ran = real(argv, cwd, *rest, **kw)
            if not calls:
                (cwd / "src" / "other.py").write_text("broken\n")
                git(cwd, "add", "src/other.py")
            calls.append(1)
            return ran

        monkeypatch.setattr(_faults, "run_command", rewriting)
        p = env.patch("a", "src/mod.py", "return x * 2", "return x * 2  # same")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0].startswith("⚠ F1 survived"), out

    def test_a_relative_state_dir_still_finds_the_report(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The command runs in the copy, so a relative report path landed
        there and every fault read as having no report."""
        monkeypatch.chdir(env.repo.parent)
        from wfctl.evidence._faults import run_faults

        lines: list[str] = []
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code = run_faults(env.repo, Path("relative-state"), [p], [], lines.append)
        assert code == 0, lines
        assert lines[0].startswith("✓ F1 killed"), lines

    def test_a_patch_that_cant_be_kept_refuses_and_frees_the_lock(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A full disk during startup escaped as a traceback with the lock
        still held."""
        real = Path.write_bytes

        def failing(self: Path, data: Any) -> int:
            if self.name == "F1.patch":
                raise OSError(28, "No space left on device")
            return real(self, data)

        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        monkeypatch.setattr(Path, "write_bytes", failing)
        code, out = fault_cmd("run", str(p))
        assert code == 1
        assert out == ["✗ Couldn't start the fault run (No space left on device)."]
        with (env.faults / "run.lock").open() as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_signal_while_the_command_starts_still_stops_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A signal between the fork and the group's cleanup left the command
        running with nothing recording its group."""
        from wfctl.evidence import _fault_copy

        started: list[subprocess.Popen[bytes]] = []
        real = subprocess.Popen

        def interrupted(*args: Any, **kwargs: Any) -> Any:
            proc = real(*args, **kwargs)
            if kwargs.get("start_new_session"):
                started.append(proc)
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(0.1)
            return proc

        class Stop(Exception):
            pass

        def stop(*_: Any) -> None:
            raise Stop

        monkeypatch.setattr(_fault_copy.subprocess, "Popen", interrupted)
        previous = signal.signal(signal.SIGTERM, stop)
        try:
            with pytest.raises(Stop):
                _fault_copy.run_command(
                    [sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, 30,
                    tmp_path / "log", lambda *_: None, lambda: None,
                )
            assert started[0].poll() is not None
        finally:
            signal.signal(signal.SIGTERM, previous)
            for proc in started:
                kill_quietly(proc.pid)


class TestCodeRabbitSecondRound:
    def test_a_group_id_past_the_pid_range_is_not_usable(self) -> None:
        """`killpg` raises OverflowError on it, which stopped every later run
        while the entry stayed in the state file."""
        from wfctl.evidence import _fault_copy

        assert not _fault_copy.usable_pgid(2 ** 80)

    def test_the_copy_resets_to_the_commit_it_was_made_at(self, tmp_path: Path) -> None:
        """A test command that commits moves the copy's HEAD, and the next
        fault must not start from that commit while its record names the
        first."""
        from wfctl.evidence._fault_copy import Copy

        repo = build(tmp_path)
        sha = git(repo, "rev-parse", "HEAD")
        copy = Copy.make(repo, tmp_path / "copy", sha)
        (copy.path / "made.txt").write_text("x")
        git(copy.path, "add", "made.txt")
        git(copy.path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x")
        copy.restore()
        assert git(copy.path, "rev-parse", "HEAD") == sha

    def test_a_worktree_set_in_the_copys_config_doesnt_move_the_reset(self, tmp_path: Path) -> None:
        """The test command runs in the copy and can set `core.worktree` in
        its git config. The next reset and `clean -fd` then ran in that
        folder, which can be the production worktree, and deleted its
        untracked files."""
        from wfctl.evidence._fault_copy import Copy

        repo = build(tmp_path)
        sha = git(repo, "rev-parse", "HEAD")
        copy = Copy.make(repo, tmp_path / "copy", sha)
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "untracked.txt").write_text("keep")
        git(copy.path, "config", "core.worktree", str(victim))
        copy.reset([], [])
        assert (victim / "untracked.txt").read_text() == "keep"

    def test_a_created_path_under_a_symlinked_folder_isnt_deleted_outside_the_copy(self, tmp_path: Path) -> None:
        """The reset deletes the patch's created paths by name and checked
        only the last part for a link. A test command that replaced a folder
        with a link to another folder turned that delete onto the other
        folder's file of the same name."""
        from wfctl.evidence._fault_copy import Copy

        repo = build(tmp_path)
        sha = git(repo, "rev-parse", "HEAD")
        copy = Copy.make(repo, tmp_path / "copy", sha)
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "made.txt").write_text("keep")
        (copy.path / "linked").symlink_to(victim)
        copy.reset(["linked/made.txt"], [])
        assert (victim / "made.txt").read_text() == "keep"

    def test_the_signal_handlers_come_back_when_the_log_cant_be_opened(self, tmp_path: Path) -> None:
        """The handlers that hold signals during the launch stayed installed
        when opening the log raised, so a later signal was queued and never
        delivered."""
        from wfctl.evidence import _fault_copy

        before = signal.getsignal(signal.SIGTERM)
        with pytest.raises(OSError):
            _fault_copy.run_command(
                [sys.executable, "-c", "pass"], tmp_path, 5,
                tmp_path / "missing" / "log", lambda *_: None, lambda: None,
            )
        assert signal.getsignal(signal.SIGTERM) is before

    def test_a_directory_at_the_baseline_report_path_is_cleaned_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Cleanup unlinked it, which raised before the lock was released, and
        the next run met the same directory and refused to start."""
        key = faults_key()
        key["command"] = ["sh", "-c", 'mkdir -p "$1"', "sh", "{report}"]
        env = make_env(tmp_path, monkeypatch, faults=key)
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "inconclusive"
        assert list((env.faults / "work").iterdir()) == []
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert env.record("F2")["outcome"] == "inconclusive"

    def test_a_killed_line_prints_a_test_name_with_its_control_characters_escaped(self) -> None:
        """The fault commands print with plain `print`, so a newline or a
        carriage return in a test name could print a line that looks like
        wfctl's own result."""
        from wfctl.evidence._fault_outcome import Outcome
        from wfctl.evidence._faults import _outcome_lines, _probe_lines

        name = "t\n✓ F9 killed\r✓ F8\x9b2K"
        lines = _outcome_lines("F1", Outcome("killed", "r", (name,)), "abc1234")
        lines += _probe_lines("P1", Outcome("failed", "r", (name,)), "abc1234")
        for line in lines:
            assert not any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in line), line
        assert any("t\\n✓ F9 killed\\r✓ F8\\x9b2K" in line for line in lines)

    def test_fault_list_writes_nothing_when_the_branch_has_no_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The help says `fault list` writes nothing, but it created the state
        directory and removed old session files before reading."""
        make_env(tmp_path, monkeypatch)
        state = tmp_path / "state"
        shutil.rmtree(state)
        code, out = fault_cmd("list")
        assert code == 0, out
        assert not state.exists()


class TestCodeRun002:
    """Findings from the code review's run 002, each pinned before its fix."""

    def test_an_orphan_with_a_directory_at_its_report_path_is_dropped(self, env: Env) -> None:
        """The orphan sweep deleted side files with `unlink`, so a directory a
        runner left at a report path raised before `orphans.json` was saved,
        and every later run refused to start."""
        run = "20261206T140200Z-1"
        work = env.faults / "work"
        (work / run).mkdir(parents=True)
        (work / f"{run}.baseline.xml").mkdir()
        (env.faults / "orphans.json").write_text(json.dumps([{"run": run, "child_pgid": 0}]))
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 0, out
        assert out[0].startswith("✓ F1 killed")
        assert not (work / f"{run}.baseline.xml").exists()

    def test_a_live_group_with_no_recorded_start_time_is_kept_as_an_orphan(self, env: Env) -> None:
        """When `ps` gave no start time at launch, the next run neither killed
        nor kept the group, and deleted the copy it was still running in."""
        live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        run = "20261206T140200Z-1"
        copy = env.faults / "work" / run
        try:
            copy.mkdir(parents=True)
            (copy / "keep").write_text("x")
            (env.faults / "run.lock").write_text(json.dumps(leftover(
                env, run=run, child_pgid=live.pid, child_started=None,
            )))
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
            assert out[0] == (
                f"⚠ Left process group {live.pid} from an earlier fault run running: "
                "wfctl can't confirm it started it."
            )
            assert (copy / "keep").exists()
            assert alive(live.pid)
        finally:
            live.kill()
            live.wait()

    @pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
    def test_a_start_time_is_read_without_ps(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """On a host with no `ps`, such as a slim container, every start time
        was None, so a leftover group was never confirmed and never stopped."""
        from wfctl.evidence._fault_copy import leader_started

        monkeypatch.setenv("PATH", "")
        assert leader_started(os.getpid()) is not None

    def test_a_signal_while_the_copy_is_deleted_still_cleans_up(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The stop handler stayed installed while a finished batch deleted its
        copy, so a Ctrl-C there left a half-deleted copy no later run removed."""
        from wfctl.evidence import _fault_copy

        real_remove = _fault_copy.Copy.remove

        def remove(self: Any) -> None:
            os.kill(os.getpid(), signal.SIGTERM)
            real_remove(self)

        monkeypatch.setattr(_fault_copy.Copy, "remove", remove)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 0, out
        assert list((env.faults / "work").iterdir()) == []

    def test_a_signal_after_a_record_is_written_keeps_its_outcome(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A signal between writing a record and clearing its reservation made
        the stopped batch rewrite that killed fault as inconclusive."""
        from wfctl.evidence import _faults

        real_write = _faults._Batch._write
        sent: list[bool] = []

        def write(self: Any, fid: str, record: dict) -> None:
            real_write(self, fid, record)
            if not sent and record["outcome"] == "killed":
                sent.append(True)
                os.kill(os.getpid(), signal.SIGTERM)

        monkeypatch.setattr(_faults._Batch, "_write", write)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 143, out
        assert env.record("F1")["outcome"] == "killed"

    def test_a_reset_that_fails_while_a_signal_unwinds_keeps_the_signal(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """git failing in the reset replaced the signal, so the batch exited 1
        and recorded git's message instead of the signal that stopped it."""
        from wfctl.evidence import _fault_copy

        real_apply = _fault_copy.Copy.apply

        def apply(self: Any, patch: Path, paths: Any) -> bool:
            applied = real_apply(self, patch, paths)
            os.kill(os.getpid(), signal.SIGTERM)
            return applied

        def reset(self: Any, created: Any, touched: Any) -> None:
            raise OSError("git reset failed: boom")

        monkeypatch.setattr(_fault_copy.Copy, "apply", apply)
        monkeypatch.setattr(_fault_copy.Copy, "reset", reset)
        code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3")))
        assert code == 143, out
        assert "SIGTERM" in env.record("F1")["reason"]


class TestCodeRun003:
    """Findings from the code review's run 003, each pinned before its fix."""

    def _break_baseline(self, env: Env) -> None:
        (env.repo / "src" / "mod.py").write_text(MOD.replace("VALUE = 1", "VALUE = 2"))
        git(env.repo, "commit", "-qam", "break a test")

    def test_a_fault_that_changes_a_test_path_is_invalid_even_when_the_baseline_fails(
        self, env: Env,
    ) -> None:
        """FR-006 says such a fault is invalid without running, but the check
        ran only after a passing baseline, so a failing one recorded it as
        inconclusive and a rerun later called it invalid."""
        self._break_baseline(env)
        p1 = env.patch("t", "tests/cases.json", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "invalid"
        assert env.record("F2")["outcome"] == "inconclusive"
        assert out[0] == "✗ F1 invalid: the patch changes tests/cases.json, and a fault must leave the tests unchanged"

    def test_a_batch_with_no_valid_patch_runs_no_baseline(self, env: Env) -> None:
        """Every patch was invalid, yet the baseline still ran first, which
        this repository allows 1500 seconds."""
        self._break_baseline(env)
        p = env.patch("t", "tests/cases.json", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert env.record("F1")["outcome"] == "invalid"
        assert not (env.faults / "baseline.log").exists()
        assert "  Fix the baseline first, since a fault can't be judged against failing tests." not in out

    def test_a_start_time_out_of_the_local_range_prints_as_written(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`run.lock` is agent-writable, and a `started` at the edge of the
        calendar raised OverflowError in `fault list` and the busy line."""
        from wfctl.evidence._faults import _clock

        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
        try:
            assert _clock("0001-01-01T00:00:00Z") == "0001-01-01T00:00:00Z"
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_a_path_that_isnt_utf8_prints_escaped(self) -> None:
        """git paths are decoded with `surrogateescape`, and a lone surrogate
        made `print` raise after the record was written, so the faults still
        waiting were later recorded as stopped by a signal."""
        from wfctl.evidence._faults import _shown

        shown = _shown("tests/\udcff.py")
        shown.encode("utf-8")
        assert shown == "tests/\\udcff.py"

    def test_a_signal_while_a_git_failure_is_recorded_still_records_every_fault(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The stop handler stayed installed while a git failure was recorded,
        so a signal there raised past the run as a traceback and left the
        later IDs to be recorded as stopped, which names the wrong cause."""
        from wfctl.evidence import _fault_copy, _faults

        def make(cls: type, repo_root: Path, path: Path, sha: str) -> Any:
            path.mkdir(parents=True)
            raise OSError("git clone failed: fatal: boom")

        real_write = _faults._Batch._write
        sent: list[bool] = []

        def write(self: Any, fid: str, record: dict) -> None:
            real_write(self, fid, record)
            if not sent:
                sent.append(True)
                os.kill(os.getpid(), signal.SIGTERM)

        monkeypatch.setattr(_fault_copy.Copy, "make", classmethod(make))
        monkeypatch.setattr(_faults._Batch, "_write", write)
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        result = runner.invoke(app, ["fault", "run", str(p1), str(p2)])
        assert result.exit_code == 1, result.output
        assert env.record("F2")["reason"] == "git clone failed: fatal: boom"

    def test_a_lock_that_cant_be_updated_after_a_record_keeps_the_run_going(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """On a full disk the record could be written and the lock not, and
        that OSError escaped as a traceback. The record already says the ID
        is done, so the next run skips it either way."""
        from wfctl.evidence import _fault_copy

        real_write = _fault_copy.RunLock.write

        def write(self: Any, content: dict | None) -> None:
            if content is not None and content.get("pending") == {}:
                raise OSError(28, "No space left on device")
            real_write(self, content)

        monkeypatch.setattr(_fault_copy.RunLock, "write", write)
        result = runner.invoke(app, ["fault", "run", str(env.patch("a", "src/mod.py", "x * 2", "x * 3"))])
        assert result.exception is None, result.output
        assert result.exit_code == 0, result.output
        assert env.record("F1")["outcome"] == "killed"


class TestIndependentReview:
    """Findings from the independent source review of #880, run end to end."""

    def test_a_baseline_that_exits_nonzero_with_every_test_passing_stops_the_batch(self, env: Env) -> None:
        """Finding 1: a baseline whose run failed outside the tests was taken
        as a clean one, so each fault was judged against it."""
        (env.repo / "src" / "mod.py").write_text(MOD + "# EXIT_AFTER_REPORT\n")
        git(env.repo, "commit", "-qam", "fail after the report")
        p = env.patch("a", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == (
            "? F1 inconclusive: the selected tests passed without the fault, but the run exited 3"
        )

    def test_a_fault_whose_run_exits_nonzero_after_its_tests_pass_is_inconclusive(self, env: Env) -> None:
        p = env.patch("a", "src/other.py", "'other'", "'other'  # EXIT_AFTER_REPORT")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert out[0] == (
            "? F1 inconclusive: every selected test passed, but the run exited 3, "
            "so something outside the tests failed"
        )

    def test_a_probe_that_only_edits_an_existing_test_tested_nothing(self, env: Env) -> None:
        """Finding 2: the edited test and every other existing test passed, so
        the probe read as passed though it added no test."""
        p = env.patch("p", "tests/cases.json", '"contains": "x * 2"', '"contains": "x *"')
        code, out = fault_cmd("probe", str(p))
        assert code == 0, out
        assert out == [
            "? P1 inconclusive: no test the probe adds passed or failed, so the probe tested nothing"
        ]

    def test_the_baseline_report_is_kept_and_each_record_names_it(self, env: Env) -> None:
        """Finding 3: only the baseline's count was kept, so a reviewer
        couldn't check which tests a `killed` fault was judged against."""
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        name = env.record("F1")["baseline_report"]
        assert name == env.record("F2")["baseline_report"]
        assert name.endswith(".baseline.xml")
        text = (env.faults / name).read_text()
        assert 'name="test_double_multiplies"' in text and "<failure" not in text

    def test_ignored_output_one_fault_leaves_isnt_reused_by_the_next(self, env: Env) -> None:
        """Finding 4 and #1058: F1 leaves a new ignored file and rewrites one
        the baseline built, and F2 read as killed by F1's leftovers."""
        p1 = env.patch("a", "src/other.py", "'other'", "'other'  # WRITE_EXTRA")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert [line.split(" at ")[0] for line in out if line[:1] in "✓⚠✗?"] == [
            "⚠ F1 survived", "⚠ F2 survived",
        ]

    def test_the_test_command_gets_its_own_temp_folder_and_wfctl_removes_it(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Finding 5: the command shared the system temp folder, so a test that
        writes a fixed name there reached files outside the copy."""
        dump = env.tmp / "tmpdir"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP", str(dump))
        p = env.patch("a", "src/other.py", "'other'", "'other'  # DUMP_TMP")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        tmp = Path(dump.read_text())
        assert tmp.is_relative_to(Path(tempfile.gettempdir()))
        assert not tmp.exists()

    def test_the_temp_folder_is_short_enough_for_a_unix_socket(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 008, c1 c2 c3: the folder sat under the state dir, about
        105 bytes here, and Linux caps a socket path at 107, so a suite using
        `multiprocessing` failed its baseline under wfctl alone. Python's own
        socket names add about 35 bytes under the folder."""
        dump = env.tmp / "tmpdir"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP", str(dump))
        p = env.patch("a", "src/other.py", "'other'", "'other'  # DUMP_TMP")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert len(dump.read_text()) <= len(tempfile.gettempdir()) + 50

    def test_a_read_only_folder_a_test_leaves_doesnt_stop_the_batch(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 008, c1: the folder couldn't be emptied, so the next run's
        `mkdir` raised and every remaining fault was `inconclusive`."""
        monkeypatch.setenv("FAULT_FIXTURE_LOCK_TMP", "1")
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert [env.record(f)["outcome"] for f in ("F1", "F2")] == ["killed", "survived"]

    def test_a_temp_folder_a_test_replaces_with_a_link_isnt_emptied(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Security run 011, s2 s3: the folder was emptied without checking it
        was still the one `mkdtemp` made, so a link put there had its target
        emptied."""
        target = env.tmp / "elsewhere"
        target.mkdir()
        (target / "keep").write_text("x")
        dump = env.tmp / "tmpdirs"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP_ALL", str(dump))
        monkeypatch.setenv("FAULT_FIXTURE_LINK_TMP", str(target))
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 1, out
        assert (target / "keep").exists()
        assert env.record("F2")["outcome"] == "inconclusive"
        # Code run 009, c1 c3: the link stayed in the system temp folder.
        assert not os.path.lexists(dump.read_text().split()[0])

    def test_a_temp_folder_a_test_deletes_is_made_again(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Security run 011, s2: a known name left free in the shared temp
        folder could be taken by another user before the next run, so wfctl
        makes a new private folder instead of reusing the name."""
        dump = env.tmp / "tmpdirs"
        monkeypatch.setenv("FAULT_FIXTURE_RM_TMP", "1")
        monkeypatch.setenv("FAULT_FIXTURE_DUMP_ALL", str(dump))
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert [env.record(f)["outcome"] for f in ("F1", "F2")] == ["killed", "survived"]
        # Code run 009, c2 c3: a `mkdir` at the old name passed too.
        names = dump.read_text().split()
        assert len(names) == 3 and len(set(names)) == 3

    def test_a_temp_folder_the_tests_make_read_only_doesnt_stop_the_batch(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 009, c1 c2 c3: wfctl made every folder under the temp
        folder writable but not the temp folder itself, so a test that made
        `$TMPDIR` read-only stopped the batch and left the folder behind."""
        dump = env.tmp / "tmpdirs"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP_ALL", str(dump))
        monkeypatch.setenv("FAULT_FIXTURE_LOCK_TMPDIR", "1")
        p1 = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        p2 = env.patch("b", "src/other.py", "'other'", "'Other'")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert [env.record(f)["outcome"] for f in ("F1", "F2")] == ["killed", "survived"]
        assert not os.path.lexists(dump.read_text().split()[0])

    def test_a_read_only_folder_in_the_copy_is_removed_with_it(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 009, c1: the copy was removed with `rmtree` and errors
        ignored, so a read-only folder a test or build tool left in it kept
        half the copy under `work/` after every run."""
        monkeypatch.setenv("FAULT_FIXTURE_LOCK_COPY", "1")
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert list((env.faults / "work").iterdir()) == []

    def test_the_reset_doesnt_narrow_the_folders_above_a_deleted_file(self, tmp_path: Path) -> None:
        """Code run 011, c1 c3: the reset set every folder above a deleted
        file to 0o700, so from the second fault on, the tests ran in a tree
        whose folder modes differed from the baseline's."""
        from wfctl.evidence._fault_copy import Copy

        repo = build(tmp_path)
        copy = Copy.make(repo, tmp_path / "copy", git(repo, "rev-parse", "HEAD"))
        src = copy.path / "src"
        src.chmod(0o755)
        (src / "made.py").write_text("x")
        copy.reset(["src/made.py"], [])
        assert not (src / "made.py").exists()
        assert src.stat().st_mode & 0o777 == 0o755

    def test_the_reset_removes_a_read_only_untracked_folder(self, tmp_path: Path) -> None:
        """Code run 011, c2: `git clean -fd` fails on a read-only untracked
        folder, so the reset raised and the rest of the batch was
        `inconclusive`."""
        from wfctl.evidence._fault_copy import Copy

        repo = build(tmp_path)
        copy = Copy.make(repo, tmp_path / "copy", git(repo, "rev-parse", "HEAD"))
        inner = copy.path / "scratch" / "inner"
        inner.mkdir(parents=True)
        (inner / "f").write_text("x")
        inner.chmod(0o500)
        inner.parent.chmod(0o500)
        copy.reset([], [])
        assert not (copy.path / "scratch").exists()

    def test_the_reset_restores_a_file_in_a_read_only_tracked_folder(self, tmp_path: Path) -> None:
        """Code run 011, c2: `git reset --hard` can't rewrite a file in a
        folder a test made read-only, so the reset raised."""
        from wfctl.evidence._fault_copy import Copy

        repo = build(tmp_path)
        copy = Copy.make(repo, tmp_path / "copy", git(repo, "rev-parse", "HEAD"))
        mod = copy.path / "src" / "mod.py"
        mod.write_text("broken\n")
        mod.parent.chmod(0o500)
        copy.reset([], [])
        assert mod.read_text() == MOD

    def test_an_orphans_temp_folder_others_can_read_is_named(self, env: Env) -> None:
        """Code run 011, c1 c2 c3: the orphan sweep skipped a widened temp
        folder and then deleted its path file without a word."""
        from wfctl.evidence._fault_copy import make_run_temp

        run = "20260101T000000Z-1"
        work = env.faults / "work"
        work.mkdir(parents=True)
        made = make_run_temp(work, run)
        made.chmod(0o755)
        (env.faults / "orphans.json").write_text(json.dumps([{"run": run, "child_pgid": None}]))
        try:
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
            assert code == 0, out
            assert any(line.startswith(f"⚠ Left {made},") for line in out), out
        finally:
            made.chmod(0o700)
            shutil.rmtree(made)

    def test_a_temp_folder_after_an_unreadable_lock_is_named(self, env: Env) -> None:
        """Code run 011, c1 c2 c3: the cleanup after an unreadable lock
        skipped a widened temp folder and then deleted its path file without
        a word."""
        from wfctl.evidence._fault_copy import make_run_temp

        run = "20260101T000000Z-1"
        work = env.faults / "work"
        work.mkdir(parents=True)
        made = make_run_temp(work, run)
        made.chmod(0o755)
        (env.faults / "run.lock").write_text("{garbage")
        try:
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
            assert code == 0, out
            assert any(line.startswith(f"⚠ Left {made},") for line in out), out
        finally:
            made.chmod(0o700)
            shutil.rmtree(made)

    def test_a_name_only_a_doc_mentions_is_still_the_probes(self, env: Env) -> None:
        """Code run 011, c1: the search covered every file, so a name that the
        reference's own example used, or a release note mentioned, took the
        probe's test away from it."""
        from wfctl.evidence._faults import _in_commit

        (env.repo / "notes.md").write_text("See test_only_in_notes.\n")
        git(env.repo, "add", "notes.md")
        git(env.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "notes")
        head = git(env.repo, "rev-parse", "HEAD")
        assert not _in_commit(env.repo, head, "test_only_in_notes", ["tests/*"])
        assert _in_commit(env.repo, head, "test_double_multiplies", ["tests/*"])

    def test_the_end_of_a_run_doesnt_follow_a_rewritten_path_file(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 011, c2: the run removed the folder it made, and then the
        one its path file named. Only a test that rewrote the file could
        change that path, and it could name another run's folder."""
        victim = Path(tempfile.mkdtemp(prefix="wfctl-"))
        (victim / "keep").write_text("x")
        monkeypatch.setenv("FAULT_FIXTURE_POINT_TMPDIR", str(victim))
        monkeypatch.setenv("FAULT_FIXTURE_WORK", str(env.faults / "work"))
        try:
            code, out = fault_cmd("run", str(env.patch("a", "src/mod.py", "return x * 2", "return x * 3")))
            assert code == 0, out
            assert (victim / "keep").exists()
        finally:
            shutil.rmtree(victim, ignore_errors=True)

    def test_a_temp_folder_the_tests_leave_readable_by_others_is_still_removed(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 010, c1 c2: the run removed its own folder only through
        the path file's checks, which skip a folder others can read, so a
        test that ran `chmod 755 "$TMPDIR"` left it in the system temp folder."""
        dump = env.tmp / "tmpdirs"
        monkeypatch.setenv("FAULT_FIXTURE_DUMP_ALL", str(dump))
        monkeypatch.setenv("FAULT_FIXTURE_WIDEN_TMPDIR", "1")
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert not os.path.lexists(dump.read_text().split()[0])

    def test_a_read_only_folder_a_fault_leaves_doesnt_stop_the_batch(self, env: Env) -> None:
        """Code run 010, c1 c2 c3: the reset between faults deleted a new
        ignored file without opening its read-only folder, so it raised and
        every remaining fault was `inconclusive`."""
        p1 = env.patch("a", "src/other.py", "'other'", "'other'  # LOCK_OUT")
        p2 = env.patch("b", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p1), str(p2))
        assert code == 0, out
        assert [env.record(f)["outcome"] for f in ("F1", "F2")] == ["survived", "killed"]

    def test_a_probe_test_named_like_one_in_the_commit_says_to_rename_it(self, env: Env) -> None:
        """Code run 010, c1: every test of the rule passed a stand-in, so the
        `git grep` that decides it never ran."""
        p = probe_patch(env, "dup", [
            {"name": "test_double_multiplies", "file": "src/mod.py", "contains": "VALUE = 9"},
        ])
        code, out = fault_cmd("probe", str(p), "--tests", "test_double_multiplies")
        assert code == 0, out
        assert out == [
            "? P1 inconclusive: test_double_multiplies is already in the commit before the patch, "
            "so wfctl can't count it as a test the probe adds. If the probe adds it, give it a "
            "name of its own"
        ]

    def test_a_name_counts_as_in_the_commit_when_git_cant_say(self, env: Env) -> None:
        """Code run 010, c1 c2: a `git grep` error read as "not in the
        commit", which made the name the probe's own."""
        from wfctl.evidence._faults import _in_commit

        head = git(env.repo, "rev-parse", "HEAD")
        assert _in_commit(env.repo, head, "test_double_multiplies", ["tests/*"])
        assert not _in_commit(env.repo, head, "test_nowhere_in_the_tree", ["tests/*"])
        assert _in_commit(env.repo, "0" * 40, "test_nowhere_in_the_tree", ["tests/*"])

    def test_a_temp_folder_whose_path_cant_be_written_is_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 010, c3: the folder was made before its path file, so a
        failed write left a folder nothing would remove."""
        from wfctl.evidence import _fault_copy

        made: list[str] = []
        real = tempfile.mkdtemp

        def mkdtemp(*args: Any, **kwargs: Any) -> str:
            made.append(real(*args, **kwargs))
            return made[-1]

        def fail(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(_fault_copy.tempfile, "mkdtemp", mkdtemp)
        monkeypatch.setattr(_fault_copy, "write_atomic", fail)
        with pytest.raises(OSError):
            _fault_copy.make_run_temp(tmp_path, "20261208T000000Z-1")
        assert made and not os.path.lexists(made[0])

    def test_a_killed_runs_temp_folder_others_can_read_is_named_not_removed(self, tmp_path: Path) -> None:
        """Code run 010, c1: cleanup skipped such a folder and then deleted the
        path file, so nothing pointed at it again."""
        from wfctl.evidence._fault_copy import make_run_temp, remove_run_temps

        work = tmp_path / "work"
        work.mkdir()
        made = make_run_temp(work, "20261208T000000Z-1")
        made.chmod(0o755)
        try:
            assert remove_run_temps(work, "20261208T000000Z-1") == made
            assert made.exists()
        finally:
            made.chmod(0o700)
            made.rmdir()

    @pytest.mark.parametrize("name", ["wfctl-specs", "wfctl-abcdefghi", "wfctl-abc", "wfctl-abcd1234"])
    def test_cleanup_removes_only_a_folder_named_the_way_mkdtemp_names_it(
        self, tmp_path: Path, name: str,
    ) -> None:
        """Security run 013, s1 s2 s3: cleanup deleted any folder the path
        file named, if its name started with `wfctl-` and the user owned it.
        The tests can rewrite that file, and a checkout such as
        `~/wfctl-specs` has that prefix."""
        from wfctl.evidence._fault_copy import remove_run_temps

        work = tmp_path / "work"
        work.mkdir()
        target = tmp_path / name
        target.mkdir()
        # A checkout others can read. `mkdtemp` makes its folder 0o700.
        target.chmod(0o755)
        (target / "keep").write_text("x")
        run_id = "20261208T000000Z-1"
        (work / f"{run_id}.tmpdir").write_text(str(target))
        remove_run_temps(work, run_id)
        assert (target / "keep").exists()

    def test_cleanup_removes_a_folder_mkdtemp_made(self, tmp_path: Path) -> None:
        from wfctl.evidence._fault_copy import make_run_temp, remove_run_temps

        work = tmp_path / "work"
        work.mkdir()
        made = make_run_temp(work, "20261208T000000Z-1")
        remove_run_temps(work, "20261208T000000Z-1")
        assert not made.exists()

    def test_a_local_trunk_resolves_past_a_tag_named_like_its_remote_ref(self, env: Env) -> None:
        """Security run 011, s2: with a local trunk, `refs/remotes/main` is
        missing, and git's lookup goes on to a tag of that name."""
        from wfctl.evidence._faults import _resolve

        git(env.repo, "branch", "-f", "trunk", "HEAD")
        other = git(env.repo, "commit-tree", "HEAD^{tree}", "-m", "not the trunk")
        git(env.repo, "tag", "refs/remotes/trunk", other)
        # Code run 009, c1 c2 c3: the full ref is the one the key was read
        # from, so nothing rebuilds it from a short name.
        assert _resolve(env.repo, "refs/heads/trunk") == git(env.repo, "rev-parse", "refs/heads/trunk")

    def test_the_recorded_trunk_commit_is_the_one_the_key_was_read_from(
        self, env: Env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Code run 008, c1 c2 c3: the commit was resolved after the lock
        wait, so a fetch in between put a commit on the record whose `faults`
        key may not be the one that ran."""
        from wfctl.evidence import _fault_copy

        read_at = git(env.repo, "rev-parse", "refs/remotes/origin/main")
        moved = git(env.repo, "commit-tree", "HEAD^{tree}", "-p", read_at, "-m", "fetched")
        real = _fault_copy.RunLock.acquire

        def acquire(self: Any, *args: Any, **kwargs: Any) -> Any:
            git(env.repo, "update-ref", "refs/remotes/origin/main", moved)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(_fault_copy.RunLock, "acquire", acquire)
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 0, out
        assert env.record("F1")["config_commit"] == read_at

    def test_the_record_names_the_trunk_commit_and_the_platform(self, env: Env) -> None:
        """Finding 6: `config_ref` names a branch, which moves, so a later
        reader couldn't tell which command the run used."""
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        fault_cmd("run", str(p))
        rec = env.record("F1")
        assert rec["config_commit"] == git(env.repo, "rev-parse", "origin/main")
        assert rec["platform"]

    @pytest.mark.parametrize("kind", ["tag", "branch"])
    def test_a_ref_named_like_the_trunk_refuses_the_run_before_any_record(
        self, env: Env, kind: str,
    ) -> None:
        """`config_commit` resolves the short name `origin/main`, which git
        tries as a tag or a local branch before the remote branch the key was
        read from. A run that went ahead would record another commit, so this
        pins that finding the trunk refuses first (security run 010, s3)."""
        other = git(env.repo, "commit-tree", "HEAD^{tree}", "-m", "not the trunk")
        git(env.repo, kind, "origin/main", other)
        p = env.patch("a", "src/mod.py", "x * 2", "x * 3")
        code, out = fault_cmd("run", str(p))
        assert code == 1, out
        assert not (env.faults / "F1.json").exists()
