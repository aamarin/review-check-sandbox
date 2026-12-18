"""Tests for wfctl._review_notes: the review notes wfctl writes on a commit,
the coverage CI reads from them, and sending them to `origin`."""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.test_review import CODE, SECURITY, commit, complete, git, push_to_main, review_repo
from tests.conftest import BRANCH_ID
from wfctl import _review, _review_config, _review_notes
from wfctl._review_config import Group, Reviewer


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return review_repo(tmp_path, monkeypatch)


@pytest.fixture
def state(tmp_path: Path) -> Path:
    d = tmp_path / "state"
    d.mkdir()
    return d


def note(repo: Path, sha: str, *lines: str) -> None:
    """Append lines to a commit's note by hand, the way another machine's
    wfctl would have."""
    for line in lines:
        git(repo, "notes", "--ref=wfctl-review", "append", "-m", line, sha)


def notes_coverage(
    repo: Path, head: str, groups: list[Group],
) -> tuple[dict[str, str | None], tuple[str, ...], tuple[str, ...]]:
    return _review_notes.coverage_from_notes(repo, head, groups)


# --- reading coverage from the notes ---------------------------------------------


def test_a_groups_last_reviewed_commit_is_its_nearest_noted_ancestor(repo: Path) -> None:
    """A run starts where the last one ended, so the nearest note covers every
    branch commit before it (R1)."""
    older = commit(repo, "a")
    note(repo, older, "reviewed by security")
    newer = commit(repo, "b")
    note(repo, newer, "reviewed by security", "reviewed by code")
    head = commit(repo, "c")

    assert notes_coverage(repo, head, [SECURITY, CODE]) == (
        {"security": newer, "code": newer}, (), (),
    )


def test_a_line_wfctl_does_not_recognize_is_skipped(repo: Path) -> None:
    """An older or newer wfctl may write a line this one can't use, and an
    error would fail every PR that carried one (`627-review-note-line-per-event.md`)."""
    head = commit(repo, "a")
    note(repo, head, "reviewed by security, run 003", "", "  reviewed by code  ")

    assert notes_coverage(repo, head, [SECURITY, CODE]) == (
        {"security": None, "code": head}, (), (),
    )


def test_a_line_for_a_group_no_list_names_is_ignored(repo: Path) -> None:
    """A note left by a group the repository later dropped says nothing about
    the groups CI requires now."""
    head = commit(repo, "a")
    note(repo, head, "reviewed by money-rules")

    assert notes_coverage(repo, head, [SECURITY]) == ({"security": None}, (), ())


def test_every_commit_with_a_sign_off_line_is_returned(repo: Path) -> None:
    """Each sign-off is a person's decision about the commits under it, and
    the notes keep all of them where the state directory keeps one."""
    first = commit(repo, "a")
    note(repo, first, "signed off by a person")
    second = commit(repo, "b")
    note(repo, second, "signed off by a person")

    assert set(notes_coverage(repo, second, [SECURITY])[1]) == {first, second}


def test_notes_on_trunk_commits_are_never_read(tmp_path: Path, repo: Path) -> None:
    """Commits on `main` carry notes from their own PRs. Picking one as this
    branch's last reviewed commit would make the two readers disagree (R3)."""
    on_main = push_to_main(tmp_path, repo, "m")
    git(repo, "fetch", "-q", "origin")
    note(repo, on_main, "reviewed by security", "signed off by a person")
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    head = commit(repo, "a")

    assert notes_coverage(repo, head, [SECURITY]) == ({"security": None}, (), ())


def test_a_note_git_cannot_read_is_an_error_naming_the_commit(repo: Path) -> None:
    """`git log --notes` reads a note whose content is missing as empty, which
    hides the problem. The check names the commit instead, so a person knows
    which note to fix."""
    head = commit(repo, "a")
    note(repo, head, "reviewed by security")
    blob = git(repo, "notes", "--ref=wfctl-review", "list", head)
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    with pytest.raises(_review.ReviewError, match=f"can't read the note on {head[:7]}"):
        notes_coverage(repo, head, [SECURITY])


def test_a_repository_with_no_notes_has_no_coverage(repo: Path) -> None:
    head = commit(repo, "a")

    assert notes_coverage(repo, head, [SECURITY, CODE]) == (
        {"security": None, "code": None}, (), (),
    )


# --- the two readers agree (SC-004) ----------------------------------------------


MONEY = Group("money-rules", "code-review", (Reviewer("m1", "claude", None),))


def test_both_readers_give_unreviewed_the_same_coverage(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """The guard reads the state directory and CI reads the notes. If they
    disagree, a PR passes locally and fails in CI, or the other way round
    (`627-unreviewed-takes-coverage.md`).

    The trunk lists `money-rules` and the branch's committed `wfctl.json`
    removes it, so both readers must still count it."""
    money = {"group": "money-rules", "reviewers": [{"name": "claude", "count": 1}]}
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"groups": [money]}}))
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    git(repo, "rm", "-q", "wfctl.json")
    git(repo, "commit", "-q", "-m", "drop money-rules")

    commit(repo, "a")
    reviewed = complete(repo, state, SECURITY).head
    note(repo, reviewed, "reviewed by security")
    complete(repo, state, MONEY)
    note(repo, reviewed, "reviewed by money-rules")
    signed = commit(repo, "b")
    _review.sign_off(state, signed, BRANCH_ID)
    note(repo, signed, "signed off by a person")
    head = commit(repo, "c")

    groups, problems = _review_config.required_at(repo, head, "refs/remotes/origin/main")
    assert problems == []
    assert [g.name for g in groups] == ["security", "code", "money-rules"]

    from_state = _review.coverage_from_state(state, groups)
    from_notes = notes_coverage(repo, head, groups)

    assert from_state == from_notes
    found = _review.unreviewed(repo, groups, head, *from_notes)
    assert found == _review.unreviewed(repo, groups, head, *from_state)
    assert found == {"security": (head,), "code": (head,), "money-rules": (head,)}


# --- recording a line -----------------------------------------------------------


def note_text(repo: Path, sha: str) -> str:
    return git(repo, "notes", "--ref=wfctl-review", "show", sha)


def test_record_creates_a_note_holding_the_line(repo: Path) -> None:
    head = commit(repo, "a")

    assert _review_notes.record(repo, head, "reviewed by security")
    assert note_text(repo, head) == "reviewed by security"


def test_record_appends_a_second_groups_line_to_the_same_note(repo: Path) -> None:
    """Git keeps one note per commit, so a second group completing on the same
    head has to add to the note rather than replace it."""
    head = commit(repo, "a")
    _review_notes.record(repo, head, "reviewed by security")
    _review_notes.record(repo, head, "reviewed by code")

    assert note_text(repo, head).splitlines() == ["reviewed by security", "reviewed by code"]


def test_record_skips_a_line_the_note_already_holds(repo: Path) -> None:
    """`review check` on a run that's already complete records again, and
    `git notes append` would add a second copy every time (R6)."""
    head = commit(repo, "a")
    _review_notes.record(repo, head, "reviewed by security")

    assert not _review_notes.record(repo, head, "reviewed by security")
    assert note_text(repo, head) == "reviewed by security"


# --- sending to origin -----------------------------------------------------------


def test_send_pushes_the_notes_ref_to_origin(tmp_path: Path, repo: Path, state: Path) -> None:
    head = commit(repo, "a")
    _review_notes.record(repo, head, "reviewed by security")

    assert _review_notes.send(repo, state, "637-x") == "sent"

    origin = tmp_path / "origin.git"
    assert git(origin, "notes", "--ref=wfctl-review", "show", head) == "reviewed by security"


def test_send_with_no_origin_raises_naming_it(repo: Path, state: Path) -> None:
    head = commit(repo, "a")
    _review_notes.record(repo, head, "reviewed by security")
    git(repo, "remote", "remove", "origin")

    with pytest.raises(_review_notes.NoOrigin, match="no origin remote to send review notes to"):
        _review_notes.send(repo, state, "637-x")


def test_each_push_is_recorded_as_an_outward_action(repo: Path, state: Path) -> None:
    """The event log is the only trace of a push a restarted session can
    read, and recording it lifts a hold a refused push filed."""
    head = commit(repo, "a")
    _review_notes.record(repo, head, "reviewed by security")

    _review_notes.send(repo, state, "637-x")

    events = [json.loads(line) for line in (state / "events.jsonl").read_text().splitlines()]
    assert {"event": "notify-action", "branch": "637-x", "action": "store-reviews"}.items() <= (
        events[-1].items()
    )


# --- rerunning the failed review job ---------------------------------------------


_GH = """\
#!{python}
import json, os, sys
table = json.load(open(os.environ["GH_STUB"]))
with open(os.environ["GH_STUB"] + ".calls", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
for prefix, answer in table.items():
    if " ".join(args).startswith(prefix):
        print(answer.get("out", ""), end="")
        print(answer.get("err", ""), end="", file=sys.stderr)
        sys.exit(answer.get("code", 0))
print("unknown command", file=sys.stderr)
sys.exit(1)
"""

RUN_LINK = "https://github.com/acme/widgets/actions/runs/111/job/222"


@pytest.fixture
def gh(tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Path]:
    """Put a `gh` on PATH that answers from a table keyed by the start of its
    arguments, and point `origin` at GitHub."""
    import sys

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(_GH.format(python=sys.executable))
    stub.chmod(0o755)
    table = tmp_path / "gh.json"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_STUB", str(table))
    git(repo, "remote", "set-url", "origin", "https://github.com/acme/widgets.git")

    def answer(**answers: dict[str, object]) -> Path:
        table.write_text(json.dumps({k.replace("_", " "): v for k, v in answers.items()}))
        return table

    return answer


def calls(table: Path) -> list[list[str]]:
    log = Path(f"{table}.calls")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def pr_open(number: int = 651) -> dict[str, object]:
    return {"out": json.dumps({"number": number, "state": "OPEN"})}


def checks(*found: dict[str, str], code: int = 0) -> dict[str, object]:
    return {"out": json.dumps(list(found)), "code": code}


def test_rerun_reruns_a_failed_review_check_by_its_run_and_job(
    repo: Path, gh: Callable[..., Path],
) -> None:
    """Pushing a notes ref doesn't start a CI run, so the job that failed for
    want of the note has to be rerun. `--job` leaves any other failed job
    alone (R8). `gh pr checks` exits 1 when a check failed, and that's an
    answer."""
    table = gh(
        pr_view=pr_open(),
        pr_checks=checks(
            {"name": "test (3.11)", "state": "FAILURE", "link": RUN_LINK.replace("222", "9")},
            {"name": "review", "state": "FAILURE", "link": RUN_LINK},
            code=1,
        ),
        run_rerun={},
    )

    assert _review_notes.rerun(repo, "637-x") == _review_notes.Rerun(651, True, None)
    assert calls(table)[-1] == ["run", "rerun", "111", "--job", "222"]


@pytest.mark.parametrize("case", ["no-pr", "closed", "no-check", "passed"])
def test_rerun_does_nothing_when_there_is_no_failed_review_check(
    repo: Path, gh: Callable[..., Path], case: str,
) -> None:
    view = {"err": "no pull requests found for branch \"637-x\"", "code": 1}
    found = [{"name": "review", "state": "FAILURE", "link": RUN_LINK}]
    if case == "closed":
        view = {"out": json.dumps({"number": 651, "state": "CLOSED"})}
    elif case != "no-pr":
        view = pr_open()
        found = [] if case == "no-check" else [
            {"name": "review", "state": "SUCCESS", "link": RUN_LINK},
        ]
    table = gh(pr_view=view, pr_checks=checks(*found))

    result = _review_notes.rerun(repo, "637-x")

    assert not result.reran and result.error is None
    assert not any(c[:2] == ["run", "rerun"] for c in calls(table))


def test_rerun_without_gh_or_off_github_does_nothing(
    repo: Path, gh: Callable[..., Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """There's no check to rerun there, so saying anything would be noise on
    every review in a repository that isn't on GitHub."""
    table = gh(pr_view=pr_open())
    git(repo, "remote", "set-url", "origin", "git@gitlab.com:acme/widgets.git")
    assert _review_notes.rerun(repo, "637-x") == _review_notes.Rerun(None, False, None)
    assert calls(table) == []

    git(repo, "remote", "set-url", "origin", "git@github.com:acme/widgets.git")
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert _review_notes.rerun(repo, "637-x") == _review_notes.Rerun(None, False, None)


def test_rerun_that_fails_returns_gh_s_message_and_is_not_retried(
    repo: Path, gh: Callable[..., Path],
) -> None:
    """wfctl doesn't make up for a GitHub error. The user reruns the check, so
    the message is what they need, and a retry loop would only delay it."""
    table = gh(
        pr_view=pr_open(),
        pr_checks=checks({"name": "review", "state": "FAILURE", "link": RUN_LINK}, code=1),
        run_rerun={"err": "HTTP 403: Resource not accessible", "code": 1},
    )

    result = _review_notes.rerun(repo, "637-x")

    assert result == _review_notes.Rerun(651, False, "HTTP 403: Resource not accessible")
    assert sum(1 for c in calls(table) if c[:2] == ["run", "rerun"]) == 1


# --- a push origin rejects (US4) -------------------------------------------------


def second_clone(tmp_path: Path) -> Path:
    import subprocess

    other = tmp_path / "second"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        git(other, "config", key, val)
    return other


def test_a_rejected_push_joins_origins_notes_and_sends_them(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """Two machines that each record a review on the same commit both push
    the notes ref, and the second is rejected. `cat_sort_uniq` keeps every
    line from both, so neither review is lost (R7)."""
    head = commit(repo, "a")
    git(repo, "push", "-q", "origin", "637-x")
    other = second_clone(tmp_path)
    git(other, "fetch", "-q", "origin", "637-x")
    _review_notes.record(other, head, "reviewed by code")
    _review_notes.send(other, state, "637-x")
    _review_notes.record(repo, head, "reviewed by security")

    assert _review_notes.send(repo, state, "637-x") == "joined"

    origin = tmp_path / "origin.git"
    assert git(origin, "notes", "--ref=wfctl-review", "show", head).splitlines() == [
        "reviewed by code", "reviewed by security",
    ]
    assert git(repo, "for-each-ref", "refs/notes/wfctl-review-remote") == ""


def test_a_second_rejection_raises_with_gits_message(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """One retry is enough for one user. A remote that refuses twice is
    refusing for a reason a loop wouldn't change."""
    hook = tmp_path / "origin.git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'notes are frozen' >&2\nexit 1\n")
    hook.chmod(0o755)
    head = commit(repo, "a")
    _review_notes.record(repo, head, "reviewed by security")

    with pytest.raises(_review.ReviewError, match="notes are frozen"):
        _review_notes.send(repo, state, "637-x")


def test_unsent_compares_the_local_notes_with_origins(repo: Path, state: Path) -> None:
    head = commit(repo, "a")
    assert not _review_notes.unsent(repo)

    _review_notes.record(repo, head, "reviewed by security")
    assert _review_notes.unsent(repo)

    _review_notes.send(repo, state, "637-x")
    assert not _review_notes.unsent(repo)


# --- approving imports (T046) -----------------------------------------------------
#
# `run_approve_imports` runs the default branch's copy of the import check to
# list a branch's additions, and writes the approval note once the person types
# the digest back. Each fixture puts the real script on `origin/main`.

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ".github/scripts/check_imports.py"
_PAGE = "docs/architecture/domain/wfctl.md"
_BASELINE = ".github/scripts/check_imports.baseline"
_REVIEW_YML = ".github/workflows/review.yml"


def _write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)


@pytest.fixture
def imports_repo(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`origin/main` holds the import check, the real domain page, an empty
    baseline, and a `review.yml`. The branch `637-x` adds one baseline line
    and is pushed, so `HEAD` equals `origin/637-x`."""
    git(repo, "checkout", "-q", "main")
    _write(repo, _SCRIPT, (ROOT / _SCRIPT).read_text())
    _write(repo, _PAGE, (ROOT / _PAGE).read_text())
    _write(repo, _BASELINE, "")
    _write(repo, _REVIEW_YML, "name: Review\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the check")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "637-x")
    git(repo, "rebase", "-q", "main")
    _write(repo, _BASELINE, "_new.py session\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "place a module")
    git(repo, "push", "-q", "-u", "origin", "637-x")
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: True)
    monkeypatch.setattr(
        _review_notes, "rerun", lambda *a, **k: _review_notes.Rerun(None, False, None),
    )
    return repo


def approve_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    typed: str = "",
) -> tuple[int, str]:
    monkeypatch.setattr("builtins.input", lambda prompt="": typed)
    code = _review_notes.run_approve_imports(repo)
    return code, capsys.readouterr().out


def head_note(repo: Path) -> str:
    if not git(repo, "for-each-ref", "refs/notes/wfctl-review"):
        return ""
    return subprocess.run(
        ["git", "-C", str(repo), "notes", "--ref=wfctl-review", "show", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()


def listed_digest(repo: Path) -> str:
    done = subprocess.run(
        [sys.executable, "-I", str(repo / _SCRIPT), "--approvals", "--base",
         "origin/main", "--json"], cwd=repo, capture_output=True, text=True, check=True,
    )
    return str(json.loads(done.stdout)["digest"])


def test_approving_writes_the_digest_mains_copy_printed_and_sends_it(
    tmp_path: Path, imports_repo: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """FR-015. The digest is the one `main`'s copy computed, so CI, which runs
    the same copy, finds it. The person types only the first 12 characters,
    and the note keeps all 64. The branch's author controls both the set the
    person approves and the set CI later checks, so matching 12 characters
    takes about 2^24 hashes, and matching 64 isn't feasible."""
    digest = listed_digest(imports_repo)
    assert len(digest) == 64

    code, out = approve_run(imports_repo, monkeypatch, capsys, typed=digest[:12])

    assert code == 0, out
    assert "_new.py session" in out
    assert head_note(imports_repo) == f"imports approved {digest}"
    origin = tmp_path / "origin.git"
    assert git(origin, "notes", "--ref=wfctl-review", "show", "637-x") == (
        f"imports approved {digest}"
    )


def test_typing_anything_but_the_digest_writes_nothing(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = approve_run(imports_repo, monkeypatch, capsys, typed="yes")

    assert code == 1
    assert "nothing written" in out
    assert head_note(imports_repo) == ""


def test_approving_refuses_without_a_terminal(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """A second obstacle behind the guard's text match, the same one the
    person-only review command has. A pseudo-terminal satisfies it."""
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: False)

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "needs a person at an interactive terminal" in out


def test_the_approval_function_itself_refuses_without_a_terminal(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent calling it from a one-line script skips the command's own
    check, so the function repeats it. This narrows the gap and doesn't close
    it, as plan item 6.3.5 states."""
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: False)

    with pytest.raises(_review.ReviewError, match="interactive terminal"):
        _review_notes.approve_imports(imports_repo, "0123456789ab")
    assert head_note(imports_repo) == ""


def test_approving_refuses_when_wfctl_runs_from_a_worktree_of_this_repository(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Under `uv run wfctl` in a branch's worktree, the command is the
    branch's own code. The paths are compared resolved, since macOS reports
    `/tmp` and `/private/tmp` for the same folder."""
    inside = imports_repo / "wfctl"
    inside.mkdir()
    monkeypatch.setattr(_review_notes, "_wfctl_source", lambda: inside)

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "installed wfctl" in out


def test_approving_refuses_on_a_detached_head(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    git(imports_repo, "checkout", "-q", "--detach")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "check out the PR's branch" in out


def test_approving_refuses_a_branch_origin_doesnt_have(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    git(imports_repo, "checkout", "-q", "-b", "637-unpushed")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "push" in out and "origin/637-unpushed" in out


@pytest.mark.parametrize(("move", "says"), [("ahead", "push"), ("behind", "pull")])
def test_approving_refuses_when_head_differs_from_origin(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    move: str, says: str,
) -> None:
    """The approval has to land on the commit CI checks, or the check stays
    red with a matching merge base and nothing on screen saying why."""
    if move == "ahead":
        commit(imports_repo, "later")
    else:
        git(imports_repo, "reset", "-q", "--hard", "HEAD~1")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert says in out


def test_approving_fails_when_origin_head_is_unset(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    git(imports_repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "origin/HEAD" in out


def test_approving_fails_when_the_fetch_fails(
    tmp_path: Path, imports_repo: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    git(imports_repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "fetch" in out


@pytest.mark.parametrize(("verb", "ref", "says"), [
    ("ls-remote", "refs/heads/637-x", "can't reach origin to fetch origin/637-x"),
    ("fetch", "refs/heads/637-x", "git fetch origin/637-x failed"),
    ("fetch", "refs/heads/main", "git fetch origin/main failed"),
], ids=["branch-lookup", "branch-fetch", "trunk-fetch"])
def test_approving_escapes_git_stderr_when_reaching_origin_fails(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    verb: str, ref: str, says: str,
) -> None:
    """These three messages printed git's stderr raw, while the diff beside
    them went through `_shown`. origin and the local repository write that
    stderr, and an erase-line code in it could wipe the error off the screen.
    Each message gets its own case, since a test on one doesn't show the
    other two are escaped."""
    real = subprocess.run

    def fails(cmd: list[str], *args: object, **kwargs: object) -> object:
        if cmd[:2] == ["git", verb] and any(ref in part for part in cmd):
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: gone\r\x1b[2K\n")
        return real(cmd, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(_review_notes.subprocess, "run", fails)

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1, out
    assert "\x1b" not in out and "\r" not in out
    assert f"{says}: fatal: gone\\r\\x1b[2K" in out


@pytest.mark.parametrize(("outcome", "says"), [
    (_review.ReviewError("fatal: gone\x1b[2K"), "✗ fatal: gone\\x1b[2K"),
    (_review_notes.Approval("0" * 40, "fatal: gone\x1b[2K", _review_notes.Rerun(None, False, None)),
     "couldn't send review notes: fatal: gone\\x1b[2K"),
    (_review_notes.Approval("0" * 40, None, _review_notes.Rerun(7, False, "gh: gone\x1b[2K")),
     "couldn't rerun the review check: gh: gone\\x1b[2K"),
], ids=["write", "send", "rerun"])
def test_approving_escapes_git_and_gh_errors_after_the_digest_is_typed(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    outcome: object, says: str,
) -> None:
    """Writing the note, sending it, and rerunning the review job each report
    git's or gh's stderr. These print after the person approves, so they can't
    lead to approving a file nobody read, but a cursor code in them could
    still wipe the error off the screen and leave only the ✓ lines."""
    def approve(repo_root: Path, digest: str, listed: str | None = None) -> object:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(_review_notes, "approve_imports", approve)

    _, out = approve_run(
        imports_repo, monkeypatch, capsys, typed=listed_digest(imports_repo)[:12],
    )

    assert "\x1b" not in out
    assert says in out, out


def test_approving_shows_the_diff_of_a_changed_trusted_file(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The person reads what changed rather than a blob hash."""
    _write(imports_repo, _REVIEW_YML, "name: Review\n# loosened\n")
    git(imports_repo, "commit", "-q", "-am", "loosen")
    git(imports_repo, "push", "-q", "origin", "637-x")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "+# loosened" in out


def test_approving_shows_the_diff_even_when_the_branch_marks_the_file_binary(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """A `-diff` line in the branch's `.gitattributes` makes `git diff` print
    "Binary files differ", and changing `.gitattributes` needs no approval, so
    the person would approve a trusted file they couldn't read."""
    _write(imports_repo, ".gitattributes", "*.yml -diff\n")
    _write(imports_repo, _REVIEW_YML, "name: Review\n# weakened\n")
    git(imports_repo, "add", "-A")
    git(imports_repo, "commit", "-q", "-m", "hide")
    git(imports_repo, "push", "-q", "origin", "637-x")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "+# weakened" in out and "Binary files" not in out


def test_approving_shows_control_characters_in_the_diff_instead_of_running_them(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The branch writes the diff the person approves. A carriage return or an
    erase-line code in a comment could redraw the screen over the real change,
    and the person would then type the code for lines they never saw."""
    _write(imports_repo, _REVIEW_YML, "name: Review\n# weakened\r\x1b[2K# harmless\n")
    git(imports_repo, "commit", "-q", "-am", "hide")
    git(imports_repo, "push", "-q", "origin", "637-x")

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "\x1b" not in out and "\r" not in out
    assert "+# weakened\\r\\x1b[2K# harmless" in out


def test_approving_with_no_script_on_the_trunk_says_to_merge_by_hand(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The first baseline has nothing on the trunk to check it against, so a
    person approves it by merging its PR. The command never reads as an
    approval it didn't write."""
    git(repo, "push", "-q", "-u", "origin", "637-x")
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: True)

    code, out = approve_run(repo, monkeypatch, capsys)

    assert code == 1
    assert "merging its PR by hand" in out


@pytest.mark.parametrize(("stderr", "says"), [
    (b"fatal: unable to read 1a2b\x1b[2K\n", "failed: fatal: unable to read 1a2b\\x1b[2K"),
    (b"", "failed: exit 128"),
    (None, "timed out"),
], ids=["exits", "exits-silently", "hangs"])
def test_approving_stops_before_the_prompt_when_the_diff_fails(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    stderr: bytes | None, says: str,
) -> None:
    """A failed `git diff` prints nothing, so the person saw the file's name
    with no change under it and was still asked for the digest. Typing it out
    of habit approved a trusted file nobody read. A hung diff crashed the
    command with a traceback instead. git's stderr comes from the local
    repository, so it is escaped the same way the diff is, and a failure
    with nothing on stderr still names a reason."""
    _write(imports_repo, _REVIEW_YML, "name: Review\n# loosened\n")
    git(imports_repo, "commit", "-q", "-am", "loosen")
    git(imports_repo, "push", "-q", "origin", "637-x")
    digest = listed_digest(imports_repo)
    real = subprocess.run

    def diff_fails(cmd: list[str], *args: object, **kwargs: object) -> object:
        if cmd[:2] != ["git", "diff"]:
            return real(cmd, *args, **kwargs)  # type: ignore[call-overload]
        if stderr is None:
            raise subprocess.TimeoutExpired(cmd, 60)
        return subprocess.CompletedProcess(cmd, 128, b"", stderr)

    monkeypatch.setattr(_review_notes.subprocess, "run", diff_fails)
    asked: list[str] = []

    def answer(prompt: str = "") -> str:
        asked.append(prompt)
        return digest[:12]

    monkeypatch.setattr("builtins.input", answer)

    code = _review_notes.run_approve_imports(imports_repo)
    out = capsys.readouterr().out

    assert code == 1, out
    assert asked == []
    assert head_note(imports_repo) == ""
    assert "\x1b" not in out
    assert says in out


# --- approving behind Claude Code's prompt (#833) ----------------------------------


def test_approving_with_no_terminal_under_claude_code_skips_the_digest(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Claude Code showed the user the command and waited for a yes, and an
    agent's shell has nowhere to type the digest, so the command lists the
    additions and approves without calling `input()`."""
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: False)
    monkeypatch.setenv("CLAUDECODE", "1")

    def no_input(prompt: str = "") -> str:
        raise AssertionError("approve-imports asked for the digest under Claude Code")

    monkeypatch.setattr("builtins.input", no_input)
    digest = listed_digest(imports_repo)
    head = git(imports_repo, "rev-parse", "HEAD")

    code = _review_notes.run_approve_imports(imports_repo, head[:7])
    out = capsys.readouterr().out

    assert code == 0, out
    assert "_new.py session" in out
    assert head_note(imports_repo) == f"imports approved {digest}"


def test_approving_refuses_when_head_moves_after_the_additions_are_listed(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The additions were listed for one commit and the note was written on
    whatever HEAD was when the write ran, so a commit landing in between got
    an approval nobody read. Found by CodeRabbit on #846."""
    digest = listed_digest(imports_repo)
    listed = git(imports_repo, "rev-parse", "HEAD")

    def commit_then_type(prompt: str = "") -> str:
        _write(imports_repo, "late.txt", "x\n")
        git(imports_repo, "add", "-A")
        git(imports_repo, "commit", "-q", "-m", "late")
        return digest[:12]

    monkeypatch.setattr("builtins.input", commit_then_type)

    code = _review_notes.run_approve_imports(imports_repo)
    out = capsys.readouterr().out

    assert code == 1, out
    assert f"listed at {listed[:7]}" in out
    assert head_note(imports_repo) == ""


def test_approving_under_claude_code_without_head_refuses_and_names_the_sha(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The additions print after the user approves the prompt, so without a
    sha in the command they approve without seeing which commit the approval
    lands on."""
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: False)
    monkeypatch.setenv("CLAUDECODE", "1")
    head = git(imports_repo, "rev-parse", "HEAD")

    code = _review_notes.run_approve_imports(imports_repo)
    out = capsys.readouterr().out

    assert code == 1
    assert out.splitlines()[0] == (
        f"✗ name the commit Claude Code's prompt approves: run "
        f"`wfctl arch approve-imports --head {head[:7]}`."
    )
    assert head_note(imports_repo) == ""


@pytest.mark.parametrize("env", [{}, {"WFCTL_AGENT": "claude"}])
def test_approving_with_no_terminal_and_no_claude_code_still_refuses(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
) -> None:
    """The user's profile sets `WFCTL_AGENT` in every shell, so it says
    nothing about whether a prompt appeared. Both the command and the function
    it calls refuse."""
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "needs a person at an interactive terminal" in out
    with pytest.raises(_review.ReviewError, match="interactive terminal"):
        _review_notes.approve_imports(imports_repo, "0123456789ab")
    assert head_note(imports_repo) == ""


def test_approving_at_a_terminal_still_asks_for_the_digest_with_claudecode_set(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """At a terminal nobody saw a prompt, so typing the digest is still what
    makes the person read what they approve."""
    monkeypatch.setenv("CLAUDECODE", "1")

    code, out = approve_run(imports_repo, monkeypatch, capsys, typed="yes")

    assert code == 1
    assert "nothing written" in out


def test_approving_under_claude_code_still_refuses_from_a_worktree(
    imports_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The prompt says a person agreed, not that the code running is the
    installed wfctl. A branch's own copy could approve its own imports."""
    monkeypatch.setattr(_review_notes, "_at_terminal", lambda: False)
    monkeypatch.setenv("CLAUDECODE", "1")
    inside = imports_repo / "wfctl"
    inside.mkdir()
    monkeypatch.setattr(_review_notes, "_wfctl_source", lambda: inside)

    code, out = approve_run(imports_repo, monkeypatch, capsys)

    assert code == 1
    assert "installed wfctl" in out
    assert head_note(imports_repo) == ""


# --- the first group (#945) ----------------------------------------------------


def test_the_notes_read_a_first_group_sign_off_for_the_first_group_only(repo: Path) -> None:
    """CI reads this line to count the user's sign-off of the first group.
    The guard blocks note writes, but the reader also ignores the line for a
    group that isn't first, in case one names another group."""
    from tests.test_review import RABBIT

    commit(repo, "a")
    b = commit(repo, "b")
    note(repo, b, "signed off for rabbit by a person")
    plain_rabbit = Group("rabbit", "code-review", RABBIT.reviewers)

    assert notes_coverage(repo, b, [RABBIT, SECURITY]) == (
        {"rabbit": None, "security": None}, (), (b,),
    )
    assert notes_coverage(repo, b, [plain_rabbit, SECURITY])[2] == ()


def test_both_readers_give_the_same_coverage_after_a_first_group_sign_off(
    repo: Path, state: Path,
) -> None:
    """SC-004: the guard and CI agree on the first group's sign-off."""
    from tests.test_review import FIRST_PANEL

    a = commit(repo, "a")
    b = commit(repo, "b")
    _review.first_sign_off(state, b, "rabbit")
    note(repo, b, "signed off for rabbit by a person")

    from_state = _review.coverage_from_state(state, FIRST_PANEL)
    from_notes = notes_coverage(repo, b, FIRST_PANEL)

    assert from_state == from_notes
    found = _review.unreviewed(repo, FIRST_PANEL, b, *from_notes)
    assert found == _review.unreviewed(repo, FIRST_PANEL, b, *from_state)
    assert found == {"security": (a, b), "code": (a, b)}


# --- counting the agent's sign-off (#905) ------------------------------------------


AGENT = "signed off by auto-approve"
_ROUND = itertools.count()


def reviewed_rounds(repo: Path, n: int, *groups: str) -> list[str]:
    """`n` commits, each noted as reviewed by every group in `groups`, the
    way `n` completed rounds leave the notes."""
    shas = []
    for _ in range(n):
        sha = commit(repo, f"round-{next(_ROUND)}")
        note(repo, sha, *(f"reviewed by {g}" for g in groups))
        shas.append(sha)
    return shas


def test_an_agent_sign_off_after_the_caps_rounds_covers_its_commit(repo: Path) -> None:
    """CI counts the agent's line only after it counts the rounds again from
    the notes, since the agent writes its own state directory
    (`agent-signs-off-at-round-cap`). Four noted rounds for each group that
    owes the fix commit meet the default cap."""
    reviewed_rounds(repo, 4, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    _, signed, _ = notes_coverage(repo, tip, [SECURITY, CODE])

    assert signed == (tip,)
    assert _review_notes.counted_agent_sign_offs(repo, tip, [SECURITY, CODE]) == (tip,)


def test_an_agent_sign_off_short_of_the_cap_covers_nothing(repo: Path) -> None:
    """Code reviewed on two commits, not four, so CI fails the PR whatever the
    agent's state directory claims."""
    reviewed_rounds(repo, 2, "security", "code")
    reviewed_rounds(repo, 2, "security")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    _, signed, _ = notes_coverage(repo, tip, [SECURITY, CODE])
    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert signed == ()
    assert found.shortfall == ("code", 2, None)


def test_the_window_starts_at_the_persons_latest_sign_off(repo: Path) -> None:
    """Rounds before a person's sign-off were spent before their decision, so
    they don't count toward the agent's."""
    reviewed_rounds(repo, 3, "security", "code")
    person = commit(repo, "signed")
    note(repo, person, "signed off by a person")
    reviewed_rounds(repo, 2, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert found.shortfall == ("security", 2, person)
    assert notes_coverage(repo, tip, [SECURITY, CODE])[1] == (person,)


FIRST = Group("rabbit", "code-review", (Reviewer("r1", "claude", None),), first=True)


def test_a_first_group_that_never_reviewed_blocks_the_agent_sign_off(repo: Path) -> None:
    """The first group reviews once per branch, and the agent's line mustn't
    stand in for it, or the agent could skip the group the trunk put first."""
    reviewed_rounds(repo, 4, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    found = _review_notes.agent_sign_off_counts(repo, tip, [FIRST, SECURITY, CODE], cap=4)

    assert found.first_owed == "rabbit"
    assert notes_coverage(repo, tip, [FIRST, SECURITY, CODE])[1] == ()


def test_a_cap_of_zero_counts_no_agent_sign_off(repo: Path) -> None:
    """A cap of 0 means every change needs a person (record E4)."""
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    assert not _review_notes.agent_sign_off_counts(repo, tip, [SECURITY], cap=0).counted


def test_the_cap_is_read_from_the_trunk(tmp_path: Path, repo: Path) -> None:
    """The branch can edit its own `wfctl.json`, so a branch `rounds: 1`
    must not let one round count (C9)."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps({"review": {"rounds": 2}}))
    git(repo, "merge", "-q", "--no-edit", "origin/main")
    (repo / "wfctl.json").write_text(json.dumps({"review": {"rounds": 1}}))
    git(repo, "commit", "-qam", "lower the cap")
    reviewed_rounds(repo, 1, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    assert notes_coverage(repo, tip, [SECURITY, CODE])[1] == ()
    # An agent line opens a new window, so the first one goes before the
    # second round is counted.
    git(repo, "notes", "--ref=wfctl-review", "remove", tip)
    reviewed_rounds(repo, 1, "security", "code")
    later = commit(repo, "fix again")
    note(repo, later, AGENT)
    assert notes_coverage(repo, later, [SECURITY, CODE])[1] == (later,)


def test_unlisted_leaves_the_agents_sign_off_out(repo: Path, state: Path) -> None:
    """`unlisted` checks one group with a stand-in list, so it can't recount
    the way CI does. Counting the agent's commit there would let `review
    check` write a note over commits CI still counts as unreviewed (plan
    review PR-010)."""
    reviewed_rounds(repo, 4, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    assert notes_coverage(repo, tip, [SECURITY, CODE])[1] == (tip,)
    assert _review_notes.coverage_from_notes(
        repo, tip, [SECURITY, CODE], agent=False,
    )[1] == ()
    found = _review_notes.unlisted(repo, state, "security", tip, branch="637-x")
    assert tip in found.commits


def test_a_round_noted_on_the_persons_sign_off_commit_after_it_counts(repo: Path) -> None:
    """A person can sign off on an unreviewed tip, and the next round then
    notes its head on that same commit. The note keeps its lines in the order
    wfctl appended them, so a group line after the sign-off line is a round in
    the new window. Left out, the notes show one round fewer than the agent's
    state, and the agent can never sign off (PR #996 review)."""
    person = commit(repo, "signed")
    note(repo, person, "signed off by a person", "reviewed by security", "reviewed by code")
    reviewed_rounds(repo, 3, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert found.counted
    assert set(notes_coverage(repo, tip, [SECURITY, CODE])[1]) == {tip, person}


def test_a_round_noted_on_the_persons_commit_before_it_does_not_count(repo: Path) -> None:
    """A group line written before the sign-off line is a round the person
    already decided about."""
    person = commit(repo, "signed")
    note(repo, person, "reviewed by security", "reviewed by code", "signed off by a person")
    reviewed_rounds(repo, 3, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert found.shortfall == ("security", 3, person)


def test_a_note_sorted_by_a_join_refuses_rather_than_counts(repo: Path) -> None:
    """When two machines change one note, `_join` merges them with
    `cat_sort_uniq`, which sorts the lines. A person who signed off on the
    agent's commit then reads as signing before the agent, so the agent's next
    sign-off is refused as a repeat. The order is lost, so the recount reads
    it the way that refuses (code review c1 and c2 on #905, run 012)."""
    reviewed_rounds(repo, 4, "security", "code")
    first = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, first, *sorted([AGENT, "signed off by a person"]))
    reviewed_rounds(repo, 4, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert found.repeat == first


def test_a_second_agent_sign_off_waits_for_a_person(repo: Path) -> None:
    """The agent signs off once between a person's sign-offs. Four more noted
    rounds after its first line mustn't let CI count a second one, since the
    agent writes the state directory that would have refused it (PR #996
    review)."""
    reviewed_rounds(repo, 4, "security", "code")
    first = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, first, AGENT)
    reviewed_rounds(repo, 4, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    found = _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4)

    assert found.repeat == first
    assert not found.counted
    assert _review_notes.counted_agent_sign_offs(repo, tip, [SECURITY, CODE]) == (first,)
    assert notes_coverage(repo, tip, [SECURITY, CODE])[1] == (first,)


def test_an_agent_sign_off_after_a_person_signs_again_counts(repo: Path) -> None:
    """A person's sign-off after the agent's first one gives the agent its
    next sign-off back."""
    reviewed_rounds(repo, 4, "security", "code")
    first = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, first, AGENT)
    person = commit(repo, "signed")
    note(repo, person, "signed off by a person")
    reviewed_rounds(repo, 4, "security", "code")
    tip = commit(repo, f"fix-{next(_ROUND)}")
    note(repo, tip, AGENT)

    assert _review_notes.agent_sign_off_counts(repo, tip, [SECURITY, CODE], cap=4).counted


def test_a_merged_sibling_cant_borrow_the_other_sides_rounds(repo: Path) -> None:
    """The notes are read in topological order, which can place a merged
    sibling after the other side's rounds. Each agent line is recounted from
    its own commit's history, as the agent's command recounts it, so the two
    can't disagree (PR #996 review)."""
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "side", base)
    sibling = commit(repo, f"sibling-{next(_ROUND)}")
    note(repo, sibling, AGENT)
    git(repo, "checkout", "-q", "637-x")
    reviewed_rounds(repo, 4, "security", "code")
    git(repo, "merge", "-q", "--no-ff", "--no-edit", "side")
    tip = git(repo, "rev-parse", "HEAD")

    assert not _review_notes.agent_sign_off_counts(repo, sibling, [SECURITY, CODE], cap=4).counted
    assert sibling not in _review_notes.counted_agent_sign_offs(repo, tip, [SECURITY, CODE])
