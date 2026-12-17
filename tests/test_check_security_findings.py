"""`wfctl check security-findings` says whether the trunk allows a security
finding's details in the plan files (#1190).

`plan.md` and `test-plan.md` are pushed, so the agent asks before it writes a
finding in them. The answer has to come from the trunk, because the agent can
edit the branch's setting. The clones are the ones `test_issue_security.py`
builds for `wfctl issue --security`, so a clone added there is checked here too.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests import test_issue_security as issue_security
from tests.test_review import push_to_main
from wfctl import _review, cli

repo = issue_security.repo

_ALLOWED = ["✓ the trunk allows security details in the plan files"]
_REFUSAL = "✗ keep security details out of the plan files: "


def _check() -> tuple[int, list[str]]:
    result = CliRunner().invoke(cli.app, ["check", "security-findings"])
    return result.exit_code, result.output.splitlines()


def test_the_check_passes_where_the_trunk_turns_the_setting_on(
    tmp_path: Path, repo: Path,
) -> None:
    """C17. A repository that opted in writes a security finding in its plan
    files like any other, so the check has to say yes there."""
    push_to_main(tmp_path, repo, "wfctl.json", '{"file_security_findings": true}')

    assert _check() == (0, _ALLOWED)


@pytest.mark.parametrize(("arrange", "reason"), issue_security._REFUSED)
def test_the_check_refuses_and_says_why(
    tmp_path: Path, repo: Path, arrange: object, reason: str,
) -> None:
    """C18. Each of these clones could otherwise let a branch turn the rule off
    for itself, such as one whose `origin/HEAD` was moved to the feature branch
    with the setting on there."""
    arrange(tmp_path, repo)  # type: ignore[operator]

    code, lines = _check()

    assert code == 1, lines
    assert len(lines) == 1, lines
    assert lines[0].startswith(_REFUSAL + reason), lines


@pytest.mark.parametrize("error", [
    pytest.param(lambda: _review.ReviewError("git ls-tree failed: fatal: bad object"), id="git-fails"),
    pytest.param(lambda: subprocess.TimeoutExpired(["git"], 15), id="git-times-out"),
])
def test_the_check_refuses_a_trunk_git_cannot_read(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, error: object,
) -> None:
    """C18. A check that can't read the setting has no answer, and a yes would
    push the details on an error. It gives git the time `wfctl issue` does, so
    a git call that hangs can't hold an unattended run."""
    push_to_main(tmp_path, repo, "wfctl.json", '{"file_security_findings": true}')
    timeouts = []

    def fail(root: Path, timeout: float | None = None, **kwargs: object) -> object:
        timeouts.append(timeout)
        raise error()  # type: ignore[operator]

    monkeypatch.setattr(_review, "review_trunk", fail)

    code, lines = _check()

    assert code == 1, lines
    assert lines[0].startswith(_REFUSAL), lines
    assert timeouts == [cli._SECURITY_TIMEOUT]


@pytest.mark.parametrize("arrange", [
    pytest.param(issue_security._trunk_sets(True), id="trunk-on"),
    *(pytest.param(case.values[0], id=case.id) for case in issue_security._REFUSED),
])
def test_the_check_agrees_with_filing_the_finding(
    tmp_path: Path, repo: Path, arrange: object,
) -> None:
    """C19. Two commands that disagree about one clone would let the agent put
    details in a pushed file that wfctl refuses to file, or the reverse."""
    arrange(tmp_path, repo)  # type: ignore[operator]

    check_code, check_lines = _check()
    issue_code, issue_lines = issue_security._issue(
        *issue_security._ARGS["create"], "--security",
    )

    assert check_code == issue_code, (check_lines, issue_lines)
    if issue_code:
        reason = issue_lines[0].removeprefix("✗ not filed: ")
        assert check_lines == [_REFUSAL + reason]
    else:
        assert check_lines == _ALLOWED
