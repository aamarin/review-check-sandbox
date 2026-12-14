"""Tests for `wfctl corrections`, the count M2's trigger reads (#1167).

The count used to be git commands the agent ran by hand from the skill's text,
and it broke on each case the text didn't cover. These tests build real
repositories with a remote, so each one runs the history shape that broke it:
an example trailer quoted in a body, a fix merged in from a side branch, and a
shallow clone. Each case also has the outcome the count must keep, such as a
real reassessment still restarting it (M1).
"""
from __future__ import annotations

import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wfctl.cli import app
from wfctl.evidence import BadJudgment, CountNotRun, count_corrections

runner = CliRunner()
_RULE = "guard/notes-write"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    # One new file per commit, so merging a side branch never conflicts.
    name = f"f{uuid.uuid4().hex}"
    (repo / name).write_text(message)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _fix(repo: Path, *rules: str, reassessed: str | None = None, extra: str = "") -> str:
    lines = [f"Reassessed: {reassessed}"] if reassessed else []
    lines += [f"Corrects: {r}" for r in rules]
    lines += [extra] if extra else []
    lines.append("Co-Authored-By: Someone <s@example.com>")
    return _commit(repo, "fix: something\n\nWhat changed.\n\n" + "\n".join(lines))


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A bare `origin` whose `main` has two commits, so a depth-1 clone is
    shallow."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "config", "user.email", "t@example.com")
    _git(seed, "config", "user.name", "t")
    _commit(seed, "first")
    _commit(seed, "second")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    return origin


def _clone(origin: Path, dest: Path, *flags: str) -> Path:
    _git(origin.parent, "clone", "-q", *flags, f"file://{origin}", str(dest))
    _git(dest, "config", "user.email", "t@example.com")
    _git(dest, "config", "user.name", "t")
    _git(dest, "checkout", "-q", "-b", "work")
    return dest


@pytest.fixture
def branch(remote: Path, tmp_path: Path) -> Path:
    return _clone(remote, tmp_path / "work")


def _push_to_trunk(origin: Path, tmp_path: Path, message: str) -> None:
    other = _clone(origin, tmp_path / f"other{len(list(tmp_path.glob('other*')))}")
    _git(other, "checkout", "-q", "main")
    _commit(other, message)
    _git(other, "push", "-q", "origin", "main")


def test_each_earlier_correction_of_the_rule_counts_and_two_call_a_reassessment(
    branch: Path,
) -> None:
    """Two earlier corrections are M2's trigger. The count is the number of
    them, so one below the trigger must not read as due."""
    _fix(branch, _RULE)
    assert not count_corrections(branch, _RULE).due
    _fix(branch, _RULE)
    found = count_corrections(branch, _RULE)
    assert found.total == 2
    assert found.due


def test_a_reassessed_line_quoted_in_a_body_does_not_restart_the_count(branch: Path) -> None:
    """The recipe's `git log --grep` matched this docs commit's example line,
    restarted the count at zero after two real corrections, and let a third
    correction through with no reassessment (PR #1174, finding A). git parses
    no trailer from that commit, so neither does the count."""
    _fix(branch, _RULE)
    _fix(branch, _RULE)
    _commit(branch, f"docs: explain trailer syntax\n\nReassessed: {_RULE}\n\n"
                    "This line is an example, not a reassessment.")
    found = count_corrections(branch, _RULE)
    assert found.reassessed_at is None
    assert found.total == 2


def test_a_real_reassessment_trailer_still_restarts_the_count_at_one(branch: Path) -> None:
    """The other outcome of reading parsed trailers: a reassessment in the
    trailer paragraph restarts the count, and the reassessing commit counts."""
    _fix(branch, _RULE)
    _fix(branch, _RULE)
    reassessing = _fix(branch, _RULE, reassessed=_RULE)
    found = count_corrections(branch, _RULE)
    assert found.reassessed_at is not None and found.reassessed_at.sha == reassessing
    assert [c.sha for c in found.tagged] == [reassessing]
    assert not found.due


def test_a_corrects_line_quoted_in_a_body_is_not_a_correction(branch: Path) -> None:
    """A commit that explains the convention isn't a fix, so a quoted
    `Corrects` line must not push the rule toward a reassessment it hasn't
    earned."""
    _fix(branch, _RULE)
    _commit(branch, f"docs: the trailers\n\nCorrects: {_RULE}\n\nAn example only.\n\n"
                    "Corrects: other/rule")
    found = count_corrections(branch, _RULE)
    assert found.total == 1


def test_a_correction_of_another_rule_is_left_out(branch: Path) -> None:
    """The negative control the issue asks for: fixes to distinct rules never
    add up to a false trigger."""
    _fix(branch, _RULE)
    _fix(branch, "guard/push-refspec")
    assert count_corrections(branch, _RULE).total == 1


def test_a_fix_merged_from_a_side_branch_before_adoption_waits_on_a_judgment(
    branch: Path, remote: Path, tmp_path: Path,
) -> None:
    """A fix with no trailer, made on a side branch and merged after the first
    tagged fix, was outside the recipe's `base..<first>` listing, so the count
    read one where it was two (PR #1174, finding B). The trunk commit merged in
    is the trunk's work and stays out."""
    _git(branch, "checkout", "-q", "-b", "side")
    side_fix = _commit(branch, "fix(guard): refuse a notes write through an alias")
    _git(branch, "checkout", "-q", "work")
    _fix(branch, _RULE)
    _git(branch, "merge", "-q", "--no-edit", "side")
    _push_to_trunk(remote, tmp_path, "trunk: unrelated")
    _git(branch, "fetch", "-q")
    _git(branch, "merge", "-q", "--no-edit", "origin/main")

    found = count_corrections(branch, _RULE)
    assert [c.sha for c in found.pending] == [side_fix]

    judged = count_corrections(branch, _RULE, answer=[side_fix[:10]])
    assert judged.total == 2
    assert judged.due
    assert judged.counted_trailers() == [f"Counted: {_RULE} {side_fix[:8]}"]


def test_an_answer_of_none_counts_only_the_tagged_fixes(branch: Path) -> None:
    """The judgment can find that no earlier commit corrected the rule, and the
    fix commit then records that, so a later count doesn't ask again."""
    _commit(branch, "test: something unrelated")
    _fix(branch, _RULE)
    found = count_corrections(branch, _RULE, answer=["none"])
    assert found.total == 1
    assert found.counted_trailers() == [f"Counted: {_RULE} none"]


def test_a_later_count_reads_the_judgment_from_the_counted_trailer(branch: Path) -> None:
    """Judging the same commits twice can give two answers, so the first
    judgment is read back from the fix commit that recorded it."""
    early = _commit(branch, "fix(guard): an early fix with no trailer")
    _fix(branch, _RULE, extra=f"Counted: {_RULE} {early[:8]}")
    found = count_corrections(branch, _RULE)
    assert found.pending == []
    assert [c.sha for c in found.judged] == [early]
    assert found.total == 2
    assert found.counted_trailers() == []


def test_an_answer_naming_a_commit_that_is_not_waiting_is_refused(branch: Path) -> None:
    """A tagged fix, or a trunk commit, isn't the agent's to judge, and taking
    one would count a commit twice or count the trunk's work."""
    tagged = _fix(branch, _RULE)
    with pytest.raises(BadJudgment):
        count_corrections(branch, _RULE, answer=[tagged])


def test_a_shallow_clone_means_the_count_has_not_run(remote: Path, tmp_path: Path) -> None:
    """A shallow clone can drop an earlier correction while every git command
    still succeeds, so it gets no count at all rather than a low one."""
    shallow = _clone(remote, tmp_path / "shallow", "--depth", "1")
    _fix(shallow, _RULE)
    with pytest.raises(CountNotRun) as caught:
        count_corrections(shallow, _RULE)
    assert caught.value.remedy == "git fetch --unshallow"


def test_a_clone_with_no_trunk_means_the_count_has_not_run(tmp_path: Path) -> None:
    """With no trunk, there is no telling which commits are the branch's, and a
    zero there would let a third correction through."""
    repo = tmp_path / "lonely"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "work")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _fix(repo, _RULE)
    with pytest.raises(CountNotRun):
        count_corrections(repo, _RULE)


def test_a_renamed_rule_counts_under_both_names_and_restarts_together(branch: Path) -> None:
    """A rule fixed under an old name and then a new one is still one rule, and
    a reassessment under either name restarts the count for both."""
    _fix(branch, "x/old")
    _fix(branch, "x/new")
    assert count_corrections(branch, "x/new", ["x/old"]).total == 2
    _fix(branch, "x/new", "x/old", reassessed="x/new")
    assert count_corrections(branch, "x/old", ["x/new"]).total == 1


def test_a_fix_merged_in_after_a_reassessment_still_counts(branch: Path) -> None:
    """A fix made on a side branch and merged after the reassessment wasn't
    seen by it. Restarting from the reassessment's first parent alone would
    drop it."""
    base = _git(branch, "rev-parse", "HEAD")
    _fix(branch, _RULE, reassessed=_RULE)
    _git(branch, "checkout", "-q", "-b", "side", base)
    side = _fix(branch, _RULE)
    _git(branch, "checkout", "-q", "work")
    _git(branch, "merge", "-q", "--no-edit", "side")
    found = count_corrections(branch, _RULE)
    assert side in {c.sha for c in found.tagged}
    assert found.total == 2


def test_the_command_exits_1_and_never_prints_a_count_in_a_shallow_clone(
    remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent reads the command's output, not the function, so the refusal
    has to name the remedy and leave no number to misread."""
    shallow = _clone(remote, tmp_path / "shallow", "--depth", "1")
    monkeypatch.chdir(shallow)
    result = runner.invoke(app, ["corrections", _RULE], env={**os.environ, "NO_COLOR": "1"})
    assert result.exit_code == 1
    assert "has not run" in result.output
    assert "git fetch --unshallow" in result.output
    assert not re.search(r"\d+ earlier correction", result.output)


def test_the_command_exits_2_while_commits_wait_and_0_once_judged(
    branch: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exit 2 keeps a count with commits still unjudged from reading as final,
    and the judged run prints the trailers the fix commit carries."""
    early = _commit(branch, "fix(guard): an early fix with no trailer")
    _fix(branch, _RULE)
    monkeypatch.chdir(branch)
    env = {**os.environ, "NO_COLOR": "1"}

    waiting = runner.invoke(app, ["corrections", _RULE], env=env)
    assert waiting.exit_code == 2
    assert early[:8] in waiting.output

    judged = runner.invoke(app, ["corrections", _RULE, "--counted", early], env=env)
    assert judged.exit_code == 0
    assert "2 earlier corrections" in judged.output
    assert "reassess before the next correction" in judged.output
    assert f"Counted: {_RULE} {early[:8]}" in judged.output


def test_fixes_on_the_trunk_merged_into_the_branch_are_left_out(
    branch: Path, remote: Path, tmp_path: Path,
) -> None:
    """The trunk's own fixes reach the branch through a merge, and counting
    them would trigger a reassessment for work the branch never did."""
    _fix(branch, _RULE)
    other = _clone(remote, tmp_path / "trunkwork")
    _git(other, "checkout", "-q", "main")
    _fix(other, _RULE)
    _fix(other, _RULE)
    _git(other, "push", "-q", "origin", "main")
    _git(branch, "fetch", "-q")
    _git(branch, "merge", "-q", "--no-edit", "origin/main")
    assert count_corrections(branch, _RULE).total == 1
