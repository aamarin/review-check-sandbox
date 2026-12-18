"""Helpers for tests that run review rounds to the cap and read the notes
they leave, shared so no test module imports another's tests.
"""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from tests.conftest import BRANCH_ID
from tests.test_review import commit, git, review_repo
from tests.test_review_cli import run, state_of
from wfctl import evidence

_N = itertools.count()
NOTES = "refs/notes/wfctl-review"


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)


def note(repo: Path, sha: str) -> list[str]:
    shown = git(repo, "notes", f"--ref={NOTES}", "show", sha) if _has_note(repo, sha) else ""
    return [line.strip() for line in shown.splitlines() if line.strip()]


def _has_note(repo: Path, sha: str) -> bool:
    listed = git(repo, "notes", f"--ref={NOTES}", "list")
    return any(line.endswith(sha) for line in listed.splitlines())


def round_of(repo: Path, group: str, findings: dict[str, str] | None = None) -> None:
    """Start a run of `group` at HEAD, write every reviewer's report, and
    complete it with `review check`, which writes the note."""
    started = run("review", "start", group)
    assert started.exit_code == 0, started.output
    lines = started.output.splitlines()
    reports = Path(lines[2].removeprefix("reports: "))
    head = git(repo, "rev-parse", "HEAD")
    for line in lines[3:]:
        rid = line.split()[0]
        body = (findings or {}).get(rid, "No findings.")
        verdict = "Request changes" if rid in (findings or {}) else "Approve"
        (reports / f"{rid}.md").write_text(
            f"Reviewed: {head[:7]}\n\n{body}\n\nVerdict: {verdict}\n"
        )
    checked = run("review", "check", group)
    assert checked.exit_code == 0, checked.output


def rounds(repo: Path, n: int, *, code: dict[str, str] | None = None) -> None:
    """`n` rounds of security and code, each on a new commit. `code` holds the
    findings for code's last round."""
    for i in range(n):
        commit(repo, f"round-{next(_N)}")
        round_of(repo, "security")
        round_of(repo, "code", code if i == n - 1 else None)


def fix(repo: Path) -> str:
    return commit(repo, f"fix-{next(_N)}")


def sign(head: str) -> object:
    return run("review", "agent-sign-off", "--head", head[:7])


# The first line of the cap message that asks the user what to do, which an
# attended run sees.
ASK = (
    "  Before you mention this stop to the user, even beside another question, read each "
    "commit listed below (using `git show`). Then tell them:"
)


def review_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`review_repo` as the working directory. The state folder is the branch's
    own rather than a shared `WFCTL_STATE_DIR`, since only the branch's own
    folder keeps the delivery record the cap message offers its choices from."""
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    return repo


def at_the_review_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the pipeline at `review`. Before that step, status names no review
    hold, so a check that one is there or missing would prove nothing."""
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(tmp_path / "specs"))
    assert run("spec", "none", "--reason", "a test of the review step").exit_code == 0


def capped_under_auto_approve(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> str:
    """Auto-approve granted, four clean rounds of each group, and a fix commit
    after them that no round reviewed. Returns the fix commit, the tip an older
    wfctl let the agent sign off on."""
    at_the_review_step(tmp_path, monkeypatch)
    evidence.grant_auto_approve(state_of(tmp_path), True, BRANCH_ID)
    rounds(repo, 4)
    return fix(repo)
