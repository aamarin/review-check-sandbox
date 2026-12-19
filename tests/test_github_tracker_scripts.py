"""The GitHub scripts behind the session report's `Parent` and `PR` lines, and
behind `wfctl issue search`.

Each runs against a fake `gh` on PATH, so the tests reach no network. The fake
answers with a canned exit code, stdout, and stderr, and applies `--jq` with
the real `jq`, which is what `gh` does with its built-in copy. A script that
calls `gh` twice gets `FAKE_STDOUT_2` and `FAKE_EXIT_2` on its second call
when they are set, and the first call's answer otherwise. When `FAKE_ARGS`
names a file, the fake appends each call's arguments to it as one line.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from wfctl.tracker import _tracker

_SCRIPTS = _tracker.builtin_backend_dir()

_FAKE_GH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_ARGS:-/dev/null}"
calls=$(( $(cat "$FAKE_CALLS" 2>/dev/null || echo 0) + 1 ))
echo "$calls" > "$FAKE_CALLS"
out_var="FAKE_STDOUT_$calls" exit_var="FAKE_EXIT_$calls"
FAKE_STDOUT="${!out_var-$FAKE_STDOUT}" FAKE_EXIT="${!exit_var-$FAKE_EXIT}"
expr=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--jq" ]]; then expr="$2"; shift; fi
  shift
done
[[ -n "${FAKE_STDERR:-}" ]] && printf '%s\n' "$FAKE_STDERR" >&2
if [[ "${FAKE_EXIT:-0}" != 0 ]]; then
  [[ -n "${FAKE_STDOUT:-}" ]] && printf '%s\n' "$FAKE_STDOUT"
  exit "$FAKE_EXIT"
fi
printf '%s' "$FAKE_STDOUT" | jq -r "$expr"
"""

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq to stand in for gh's --jq")


def _run(tmp_path: Path, script: str, arg: str, *, exit: int = 0, stdout: str = "", stderr: str = "",
         second: dict[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(_FAKE_GH)
    gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_EXIT": str(exit), "FAKE_STDOUT": stdout, "FAKE_STDERR": stderr,
        "FAKE_CALLS": str(tmp_path / "calls"),
        **{f"FAKE_{k.upper()}_2": v for k, v in (second or {}).items()},
    }
    return subprocess.run(
        ["bash", str(_SCRIPTS / script), arg], capture_output=True, text=True, env=env, cwd=cwd,
    )


# --- github-issue-parent.sh ---


def test_parent_prints_the_number_and_title(tmp_path: Path) -> None:
    result = _run(tmp_path, "github-issue-parent.sh", "432",
                  stdout=json.dumps({"number": 619, "title": "Epic: Faster session start"}))
    assert result.returncode == 0
    assert result.stdout == "#619 Epic: Faster session start\n"


def test_a_404_saying_no_parent_prints_nothing(tmp_path: Path) -> None:
    result = _run(tmp_path, "github-issue-parent.sh", "432", exit=1,
                  stdout='{"message":"No parent issue found","status":"404"}',
                  stderr="gh: No parent issue found (HTTP 404)")
    assert result.returncode == 0
    assert result.stdout == ""


def test_the_no_parent_message_counts_when_only_stdout_carries_it(tmp_path: Path) -> None:
    """`gh api` prints the JSON error body to stdout and may print only the
    status to stderr, so the message is searched for in both."""
    result = _run(tmp_path, "github-issue-parent.sh", "432", exit=1,
                  stdout='{"message":"No parent issue found","status":"404"}',
                  stderr="gh: HTTP 404")
    assert result.returncode == 0
    assert result.stdout == ""


def test_any_other_404_fails_instead_of_reporting_no_parent(tmp_path: Path) -> None:
    """GitHub also answers 404 for a repository the token can't read. Reading
    that as no parent would print `Parent: none` for a lookup that never
    reached the issue."""
    result = _run(tmp_path, "github-issue-parent.sh", "432", exit=1,
                  stdout='{"message":"Not Found","status":"404"}',
                  stderr="gh: Not Found (HTTP 404)")
    assert result.returncode == 1
    assert result.stdout == ""


# --- github-change-branch.sh ---


def _threads(resolved: tuple, *, more: bool = False) -> dict:
    return {"pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None},
            "nodes": [{"isResolved": r} for r in resolved]}


def _pr(number: int, *, fork: bool = False, state: str | None = "SUCCESS", threads: tuple = (),
        more: bool = False, pr_state: str = "OPEN", head: str = "0" * 40,
        merge: str | None = None, closed_at: str | None = None) -> dict:
    rollup = {"state": state} if state else None
    return {
        "number": number, "title": f"PR {number}", "isCrossRepository": fork,
        "state": pr_state, "headRefOid": head, "closedAt": closed_at,
        "mergeCommit": {"oid": merge} if merge else None,
        "commits": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]},
        "reviewThreads": _threads(threads, more=more),
    }


def _thread_pages(*pages: dict) -> str:
    """`gh api --paginate` prints one JSON document per page, one after another."""
    return "".join(json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": p}}}})
                   for p in pages)


def _graphql(*prs: dict) -> str:
    """The lookup asks for open PRs and past ones in two lists of one query, so
    an open PR can't fall off a page of more recently updated past ones."""
    open_prs = [p for p in prs if p["state"] == "OPEN"]
    past = [p for p in prs if p["state"] != "OPEN"]
    return json.dumps({"data": {"repository": {"open": {"nodes": open_prs},
                                               "past": {"nodes": past}}}})


def test_branch_prints_the_pr_with_checks_and_unresolved_threads(tmp_path: Path) -> None:
    result = _run(tmp_path, "github-change-branch.sh", "432-x",
                  stdout=_graphql(_pr(712, state="FAILURE", threads=(False, True, False))))
    assert result.returncode == 0
    assert result.stdout == "#712 PR 712 · checks: failing · 2 unresolved review threads\n"


@pytest.mark.parametrize(("state", "word"), [
    ("SUCCESS", "passing"), ("ERROR", "failing"), ("PENDING", "pending"),
    ("EXPECTED", "pending"), (None, "none"), ("SOMETHING_NEW", "something_new"),
])
def test_every_check_state_maps_to_a_word(tmp_path: Path, state: str | None, word: str) -> None:
    result = _run(tmp_path, "github-change-branch.sh", "432-x", stdout=_graphql(_pr(1, state=state)))
    assert f"· checks: {word} ·" in result.stdout


def test_one_unresolved_thread_is_singular(tmp_path: Path) -> None:
    result = _run(tmp_path, "github-change-branch.sh", "432-x", stdout=_graphql(_pr(1, threads=(False,))))
    assert result.stdout.endswith("· 1 unresolved review thread\n")


def test_a_forks_pr_from_a_branch_of_the_same_name_is_dropped(tmp_path: Path) -> None:
    """GitHub matches a head branch by name alone, so a fork's PR would
    otherwise be reported as this branch's."""
    result = _run(tmp_path, "github-change-branch.sh", "432-x",
                  stdout=_graphql(_pr(9, fork=True), _pr(712)))
    assert result.stdout.startswith("#712 ")


def test_no_open_pr_prints_nothing(tmp_path: Path) -> None:
    for answer in (_graphql(), _graphql(_pr(9, fork=True))):
        result = _run(tmp_path, "github-change-branch.sh", "432-x", stdout=answer)
        assert result.returncode == 0
        assert result.stdout == ""


def _branch_repo(tmp_path: Path, commits: int) -> tuple[Path, list[str]]:
    """A repository with `commits` commits on its branch, and their shas, oldest first."""
    root = tmp_path / "repo"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q", "-b", "432-x"], check=True)
    shas = []
    for i in range(commits):
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", f"c{i}"], check=True)
        shas.append(subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                                   text=True).stdout.strip())
    return root, shas


def test_a_merged_pr_whose_head_is_this_branch_prints_as_merged(tmp_path: Path) -> None:
    """The #434 runs of 2026-12-19. #1207's PR had merged, the lookup asked for
    open PRs only, and the report printed `PR: none`, so the one structured fact
    about the PR said there was none. Both briefings left the merge out."""
    root, shas = _branch_repo(tmp_path, 2)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1243, pr_state="MERGED", head=shas[-1])))
    assert result.returncode == 0
    assert result.stdout == "merged #1243 PR 1243\n"


def test_a_merged_pr_says_how_many_commits_the_branch_has_since(tmp_path: Path) -> None:
    """Commits after the PR's head are work the merged PR doesn't carry, so the
    line doesn't present the merge as the state of the current work."""
    root, shas = _branch_repo(tmp_path, 3)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1243, pr_state="MERGED", head=shas[0])))
    assert result.stdout == "merged #1243 PR 1243 · 2 commits since\n"


def test_a_closed_unmerged_pr_prints_as_closed(tmp_path: Path) -> None:
    root, shas = _branch_repo(tmp_path, 1)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(900, pr_state="CLOSED", head=shas[0])))
    assert result.stdout == "closed #900 PR 900\n"


def test_an_open_pr_wins_over_a_more_recent_merged_one(tmp_path: Path) -> None:
    root, shas = _branch_repo(tmp_path, 2)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1243, pr_state="MERGED", head=shas[0]), _pr(1300)))
    assert result.stdout.startswith("#1300 PR 1300 · checks:")


def test_a_past_pr_from_another_branch_of_the_same_name_is_left_out(tmp_path: Path) -> None:
    """GitHub matches a head branch by name, so a branch name reused after an
    old PR merged would report that PR as this delivery's. A PR whose head isn't
    in this branch's history belongs to the other branch."""
    root, _shas = _branch_repo(tmp_path, 1)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(17, pr_state="MERGED", head="a" * 40)))
    assert result.returncode == 0
    assert result.stdout == ""


def _merged_history(
    tmp_path: Path, *, reuse: bool, fast_forward: bool = False,
) -> tuple[Path, str, str]:
    """A branch whose PR merged into `main`, and `main` moved on. With `reuse`,
    the branch is then made again from `main`, as a reused name would be.
    Otherwise the branch merges `main` back in, as syncing it does, with a
    merge commit unless `fast_forward`. Returns the repository, the PR's head,
    and the merge commit."""
    root = tmp_path / "repo"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t"]

    def run(*args: str) -> str:
        return subprocess.run([*git, *args], check=True, capture_output=True, text=True).stdout.strip()

    run("init", "-q", "-b", "main")
    run("commit", "-q", "--allow-empty", "-m", "base")
    run("checkout", "-q", "-b", "432-x")
    run("commit", "-q", "--allow-empty", "-m", "the PR's work")
    head = run("rev-parse", "HEAD")
    run("checkout", "-q", "main")
    run("merge", "-q", "--no-ff", "-m", "Merge pull request #1216", "432-x")
    merge = run("rev-parse", "HEAD")
    run("commit", "-q", "--allow-empty", "-m", "later work on main")
    if reuse:
        run("branch", "-q", "-f", "432-x", "main")
        run("checkout", "-q", "432-x")
    else:
        run("checkout", "-q", "432-x")
        if fast_forward:
            run("merge", "-q", "--ff-only", "main")
        else:
            run("merge", "-q", "--no-ff", "-m", "Merge main into 432-x", "main")
    return root, head, merge


def test_a_merged_pr_from_a_reused_branch_name_is_left_out(tmp_path: Path) -> None:
    """A branch name reused after its old PR merged starts from a trunk that
    holds the merge, so the old PR's head is in the new branch's history too.
    A real lookup on 2026-12-19 printed such a PR as `merged #1216 … · 841
    commits since`. The old head is reachable only through the merge, not along
    the branch's own line of commits."""
    root, head, merge = _merged_history(tmp_path, reuse=True)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1216, pr_state="MERGED", head=head, merge=merge)))
    assert result.returncode == 0
    assert result.stdout == ""


def test_a_merged_pr_still_prints_after_the_branch_syncs_the_trunk(tmp_path: Path) -> None:
    """The code review of 2026-12-19. Skipping a PR whose merge commit the
    branch holds also hid the PR of a branch that merged `main` back in after
    its PR merged, which step 8 allows. The count is the branch's own commits
    since, not the trunk's."""
    root, head, merge = _merged_history(tmp_path, reuse=False)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1216, pr_state="MERGED", head=head, merge=merge)))
    assert result.stdout == "merged #1216 PR 1216 · 1 commit since\n"


def test_a_merged_pr_reads_as_none_after_a_fast_forward_sync(tmp_path: Path) -> None:
    """The code review of 2026-12-19, run 002. A branch with no commits since
    its PR merged fast-forwards when it pulls `main`, and the branch then
    points at a trunk commit, the same as a reused name does. Git's history
    can't tell the two apart, so the line prints nothing rather than risk
    showing another branch's PR. Nothing is the safe answer for the
    full-verify gate, which requires the local full run for anything but an
    open PR."""
    root, head, merge = _merged_history(tmp_path, reuse=False, fast_forward=True)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1216, pr_state="MERGED", head=head, merge=merge)))
    assert result.returncode == 0
    assert result.stdout == ""


def test_an_open_pr_is_found_behind_twenty_newer_past_ones(tmp_path: Path) -> None:
    """The code review of 2026-12-19. One list of 20 PRs of every state could
    leave an open PR off the page, and the full-verify gate reads the answer."""
    root, shas = _branch_repo(tmp_path, 1)
    past = [_pr(n, pr_state="CLOSED", head="c" * 40) for n in range(100, 125)]
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(*past, _pr(1300)))
    assert result.stdout.startswith("#1300 PR 1300 · checks:")


def test_a_past_pr_is_judged_against_the_named_branch_not_head(tmp_path: Path) -> None:
    """`measure` asks about a branch that need not be checked out, so the
    history checked is the named branch's."""
    root, shas = _branch_repo(tmp_path, 2)
    git = ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "checkout", "-q", "--orphan", "elsewhere"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "unrelated"], check=True)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(1243, pr_state="MERGED", head=shas[1])))
    assert result.stdout == "merged #1243 PR 1243\n"


def test_the_most_recent_past_pr_in_this_branchs_history_is_printed(tmp_path: Path) -> None:
    """GitHub lists the most recently updated first. A newer PR from a reused
    branch name is skipped, and the next one that belongs to this branch is
    printed."""
    root, shas = _branch_repo(tmp_path, 2)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root, stdout=_graphql(
        _pr(30, pr_state="MERGED", head="b" * 40),
        _pr(20, pr_state="CLOSED", head=shas[1]),
        _pr(10, pr_state="MERGED", head=shas[0]),
    ))
    assert result.stdout == "closed #20 PR 20\n"


@pytest.mark.parametrize(("older", "newer"), [("CLOSED", "MERGED"), ("MERGED", "CLOSED")])
def test_a_comment_on_an_older_past_pr_does_not_change_which_one_prints(
    tmp_path: Path, older: str, newer: str,
) -> None:
    """The code review of 2026-12-19, run 002. GitHub lists past PRs by when
    they were last updated, and a comment updates a PR. So a comment on an
    abandoned PR printed it in place of the newer PR that merged, and a comment
    on an old merged PR hid a newer one that closed. The line prints the latest
    outcome, the PR that closed or merged last."""
    root, shas = _branch_repo(tmp_path, 2)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root, stdout=_graphql(
        _pr(1, pr_state=older, head=shas[0], closed_at="2026-12-01T10:00:00Z"),
        _pr(2, pr_state=newer, head=shas[1], closed_at="2026-12-10T10:00:00Z"),
    ))
    assert result.stdout == f"{newer.lower()} #2 PR 2\n"


def test_a_past_pr_with_no_close_time_comes_after_those_with_one(tmp_path: Path) -> None:
    """A missing close time says nothing about when the PR ended, so it can't
    put that PR ahead of one whose time is known. It still prints when it's
    the only one on the branch."""
    root, shas = _branch_repo(tmp_path, 2)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root, stdout=_graphql(
        _pr(1, pr_state="CLOSED", head=shas[1]),
        _pr(2, pr_state="MERGED", head=shas[0], closed_at="2026-12-10T10:00:00Z"),
    ))
    assert result.stdout == "merged #2 PR 2 · 1 commit since\n"
    alone = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                 stdout=_graphql(_pr(1, pr_state="CLOSED", head=shas[1])))
    assert alone.stdout == "closed #1 PR 1\n"


def test_a_forks_merged_pr_is_dropped(tmp_path: Path) -> None:
    root, shas = _branch_repo(tmp_path, 1)
    result = _run(tmp_path, "github-change-branch.sh", "432-x", cwd=root,
                  stdout=_graphql(_pr(9, fork=True, pr_state="MERGED", head=shas[0])))
    assert result.stdout == ""


def test_the_query_asks_for_open_prs_and_past_ones_separately() -> None:
    """The fake answers whatever it's given, so only the query shows that the
    lookup asks GitHub for PRs that are no longer open, in a list of their own."""
    script = (_SCRIPTS / "github-change-branch.sh").read_text()
    assert "open: pullRequests(headRefName: $branch, states: OPEN" in script
    assert "past: pullRequests(headRefName: $branch, states: [MERGED, CLOSED]" in script
    assert "nodes { number title state headRefOid closedAt isCrossRepository }" in script


def test_a_failed_call_exits_non_zero(tmp_path: Path) -> None:
    result = _run(tmp_path, "github-change-branch.sh", "432-x", exit=1, stderr="gh: HTTP 502")
    assert result.returncode != 0


def test_threads_past_the_first_page_are_counted(tmp_path: Path) -> None:
    """The first query reads 100 threads. A PR whose first 100 are resolved
    and whose 101st is not printed `0 unresolved review threads` before the
    script paged through the rest."""
    first_100 = (True,) * 100
    result = _run(tmp_path, "github-change-branch.sh", "432-x",
                  stdout=_graphql(_pr(712, threads=first_100, more=True)),
                  second={"stdout": _thread_pages(_threads(first_100, more=True), _threads((False,)))})
    assert result.returncode == 0
    assert result.stdout == "#712 PR 712 · checks: passing · 1 unresolved review thread\n"


def test_a_pr_with_one_page_of_threads_makes_one_call(tmp_path: Path) -> None:
    _run(tmp_path, "github-change-branch.sh", "432-x", stdout=_graphql(_pr(712, threads=(False,))))
    assert (tmp_path / "calls").read_text().strip() == "1"


def test_a_failed_thread_page_exits_non_zero(tmp_path: Path) -> None:
    """A count from a partial read is the wrong answer this fix removes, so a
    failure on a later page fails the line rather than printing it."""
    result = _run(tmp_path, "github-change-branch.sh", "432-x",
                  stdout=_graphql(_pr(712, threads=(True,) * 100, more=True)),
                  second={"exit": "1", "stdout": ""})
    assert result.returncode != 0
    assert result.stdout == ""


# --- github-issue-search.sh ---

_REPO = json.dumps({"nameWithOwner": "acme/app"})


_HERE = "https://api.github.com/repos/acme/app"


def _response(*items: tuple[int, str, str], total: int | None = None,
              incomplete: bool = False, elsewhere: tuple[int, ...] = ()) -> str:
    """A search answer. The numbers in `elsewhere` belong to another repository."""
    return json.dumps({
        "total_count": len(items) if total is None else total,
        "incomplete_results": incomplete,
        "items": [
            {"number": n, "state": s, "title": t,
             "repository_url": "https://api.github.com/repos/other/x" if n in elsewhere else _HERE}
            for n, s, t in items
        ],
    })


def _search(tmp_path: Path, words: str, limit: str = "10", *, search: str = "",
            search_exit: str = "0", repo_exit: int = 0) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run the search script against the fake `gh`: its first call answers the
    repository lookup, and its second answers the search."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(_FAKE_GH)
    gh.chmod(0o755)
    args_log = tmp_path / "args"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_EXIT": str(repo_exit), "FAKE_STDOUT": _REPO, "FAKE_STDERR": "",
        "FAKE_CALLS": str(tmp_path / "calls"), "FAKE_ARGS": str(args_log),
        "FAKE_STDOUT_2": search, "FAKE_EXIT_2": search_exit,
    }
    result = subprocess.run(
        ["bash", str(_SCRIPTS / "github-issue-search.sh"), words, limit],
        capture_output=True, text=True, env=env,
    )
    calls = args_log.read_text().splitlines() if args_log.exists() else []
    # Padded, so a script that never called `gh` fails on the assertion that
    # names the call rather than on an index.
    return result, calls + [""] * (2 - len(calls))


def test_search_asks_this_repository_for_open_and_closed_issues(tmp_path: Path) -> None:
    """No `state:` qualifier, so GitHub returns both, and an original that was
    closed is still found when its duplicate is filed (FR-009)."""
    result, calls = _search(tmp_path, "budget cents", search=_response())
    assert result.returncode == 0, result.stderr
    assert "nameWithOwner" in calls[0]
    assert "search/issues" in calls[1]
    assert "q=budget cents repo:acme/app is:issue" in calls[1]
    assert "state:" not in calls[1]


def test_search_prints_one_line_per_match_with_number_state_and_title(tmp_path: Path) -> None:
    result, _ = _search(tmp_path, "budget cents", search=_response(
        (127, "closed", "Budget cents round down"), (131, "open", "Rounding cents in the budget view"),
    ))
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "#127 closed Budget cents round down\n#131 open Rounding cents in the budget view\n"
    )


def test_search_prints_nothing_when_nothing_matches(tmp_path: Path) -> None:
    result, _ = _search(tmp_path, "zzqx", search=_response())
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_search_drops_words_that_would_search_another_repository(tmp_path: Path) -> None:
    """An agent that copies an issue's text into the search could carry a
    `repo:` word, and the answer would look like this repository's (R2)."""
    _, calls = _search(
        tmp_path, "repo:other/x org:other user:someone owner:golang budget", search=_response(),
    )
    assert "q=budget repo:acme/app is:issue" in calls[1]
    assert "other" not in calls[1]
    assert "someone" not in calls[1]
    assert "golang" not in calls[1]


@pytest.mark.parametrize("word", ["is:pr", "is:open", "state:open"])
def test_search_drops_words_that_would_narrow_it_to_some_issues(
    tmp_path: Path, word: str,
) -> None:
    """`is:pr` beside the script's own `is:issue` matches nothing, and a state
    word drops the closed issues the search has to cover (FR-009)."""
    _, calls = _search(tmp_path, f"{word} budget", search=_response())
    assert "q=budget repo:acme/app is:issue" in calls[1]
    assert word not in calls[1]


@pytest.mark.parametrize(
    "word", ["type:pr", "-is:issue", "-is:closed", "-state:closed", "-repo:other/x", "label:bug"],
)
def test_search_drops_every_qualifier_including_negated_ones(
    tmp_path: Path, word: str,
) -> None:
    """#1082. The script dropped `is:` and `state:` but kept `-is:closed`,
    `-state:closed`, and `type:pr`. Those hid every closed issue or
    contradicted the script's own `is:issue`, so the search reported `none`
    with exit 0 and the skill filed a duplicate. Any qualifier narrows which
    issues match, so none of them is passed through."""
    result, calls = _search(tmp_path, f"{word} budget", search=_response())
    assert result.returncode == 0, result.stderr
    assert "q=budget repo:acme/app is:issue" in calls[1]
    assert word not in calls[1]


@pytest.mark.parametrize(("words", "query"), [
    ("doctor (is:closed)", "doctor"),
    ("doctor (label:bug)", "doctor"),
    ("doctor NOT review", "doctor review"),
    ("doctor OR review AND drift", "doctor review drift"),
    ("trunk --security", "trunk security"),
    ("trunk -flaky", "trunk flaky"),
    ('budget "cents', "budget cents"),
    ("KeyError: budget", "KeyError budget"),
])
def test_search_strips_what_github_reads_as_an_operator(
    tmp_path: Path, words: str, query: str,
) -> None:
    """Code run 003, c1 and c2, checked against GitHub: `doctor (is:closed)`
    and `trunk --security` returned far fewer issues than the plain words, and
    a stray `"` can swallow the script's own qualifiers. A word in parentheses
    is still a qualifier, a leading `-` excludes the word, and `NOT`, `OR`,
    and `AND` are operators, so each could end the search `none` while a
    duplicate exists. An error name such as `KeyError:` isn't a qualifier, so
    it is kept without its colon."""
    result, calls = _search(tmp_path, words, search=_response())
    assert result.returncode == 0, result.stderr
    assert f"q={query} repo:acme/app is:issue" in calls[1]


def test_search_leaves_out_a_pull_request_from_this_repository(tmp_path: Path) -> None:
    """Code run 003, c3. The repository check stops another repository's
    match, but a pull request in this one would print as an issue if the
    words ever undid `is:issue`. It is left out, and the list reads as
    incomplete."""
    answer = json.loads(_response((7, "open", "Budget cents"), (8, "open", "A PR")))
    answer["items"][1]["pull_request"] = {"url": "x"}
    result, _ = _search(tmp_path, "budget", search=json.dumps(answer))
    assert result.stdout == "#7 open Budget cents\n"
    assert result.returncode == 3


def test_search_refuses_words_that_are_all_dropped(tmp_path: Path) -> None:
    """With nothing left, the query is the bare repository, and every issue in
    it would come back as a match."""
    result, calls = _search(tmp_path, "repo:other/x is:open", search=_response())
    assert result.returncode == 2
    assert "search/issues" not in calls[1]
    # #1082: a query of negated qualifiers alone is the same bare repository.
    result, calls = _search(tmp_path, "-is:closed type:pr", search=_response())
    assert result.returncode == 2
    assert "search/issues" not in calls[1]


def test_search_leaves_out_a_match_from_another_repository(tmp_path: Path) -> None:
    """The printed lines carry no repository, so another repository's `#7`
    would read as this one's. GitHub may honour a qualifier the script doesn't
    drop, so the script checks each match's repository as well. The list is
    then shorter than GitHub's count, so it reads as incomplete."""
    result, _ = _search(tmp_path, "budget", search=_response(
        (127, "closed", "Budget cents"), (7, "open", "Elsewhere"), elsewhere=(7,),
    ))
    assert result.stdout == "#127 closed Budget cents\n"
    assert result.returncode == 3


@pytest.mark.parametrize(("limit", "page"), [("25", "per_page=25"), ("250", "per_page=100")])
def test_search_caps_a_page_at_the_hundred_github_returns(
    tmp_path: Path, limit: str, page: str,
) -> None:
    _, calls = _search(tmp_path, "budget", limit, search=_response())
    assert page in calls[1]


def test_search_exits_3_when_github_marks_the_results_incomplete(tmp_path: Path) -> None:
    result, _ = _search(tmp_path, "budget", search=_response(
        (127, "closed", "Budget cents"), incomplete=True,
    ))
    assert result.returncode == 3
    assert result.stdout == "#127 closed Budget cents\n"


def test_search_exits_3_when_more_matches_exist_than_it_printed(tmp_path: Path) -> None:
    result, _ = _search(tmp_path, "budget", search=_response(
        (1, "open", "a"), (2, "open", "b"), total=5,
    ))
    assert result.returncode == 3
    assert result.stdout == "#1 open a\n#2 open b\n"


@pytest.mark.parametrize("code", ["1", "3"])
def test_search_exits_1_when_the_search_call_fails(tmp_path: Path, code: str) -> None:
    """Exit 3 is kept for partial results, so a `gh` failure that happens to
    exit 3 can't read as `incomplete` (R2)."""
    result, _ = _search(tmp_path, "budget", search="", search_exit=code)
    assert result.returncode == 1


def test_search_exits_1_when_the_repository_lookup_fails(tmp_path: Path) -> None:
    result, calls = _search(tmp_path, "budget", repo_exit=4)
    assert result.returncode == 1
    assert calls[1] == ""

# --- github-board.sh: a board with no column of the requested name (#266) ---


def _board_response(*, state: str = "OPEN", current: str | None = "Backlog",
                    options: tuple[str, ...] = ("Backlog", "Todo"),
                    on_board: bool = True) -> str:
    """The GraphQL answer the board query gets, before `--jq` reduces it."""
    nodes = [{
        "id": "PVTI_item",
        "fieldValueByName": {"name": current} if current else None,
        "project": {
            "id": "PVT_proj", "title": "wfctl",
            "field": {"id": "PVTSSF_field",
                      "options": [{"id": f"opt-{o}", "name": o} for o in options]},
        },
    }] if on_board else []
    return json.dumps({"data": {"repository": {"issue": {
        "state": state, "projectItems": {"nodes": nodes},
    }}}})


def _run_board(tmp_path: Path, response: str, *args: str) -> subprocess.CompletedProcess:
    """The board script against the fake `gh`: the first call answers the
    repository lookup, the second the board query. A third call would be the
    write, and every case here expects none, so it fails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "gh"
    fake.write_text(_FAKE_GH)
    fake.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_EXIT": "0", "FAKE_STDERR": "",
        "FAKE_STDOUT": json.dumps({"owner": {"login": "aamarin"}, "name": "wfctl"}),
        "FAKE_STDOUT_2": response,
        "FAKE_STDOUT_3": "", "FAKE_EXIT_3": "97",
        "FAKE_CALLS": str(tmp_path / "calls"),
    }
    return subprocess.run(
        ["bash", str(_SCRIPTS / "github-board.sh"), *args],
        capture_output=True, text=True, env=env,
    )


def test_a_board_without_the_column_warns_on_stdout_and_exits_0(tmp_path: Path) -> None:
    """Board column names are fixed, so a board that names its columns
    differently would otherwise see a card that never moves and an ℹ line that
    reads like a normal skip. Stdout, because `wfctl issue` shows a verb's
    stderr only when it fails, and exit 0, because the worktree hooks treat a
    failure as a broken setup."""
    result = _run_board(tmp_path, _board_response(), "266", "In Progress")

    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "⚠ github board: no column \"In Progress\" on project 'wfctl' — #266 left in Backlog.\n"
    )


def test_an_item_with_no_column_set_says_so_in_the_warning(tmp_path: Path) -> None:
    result = _run_board(tmp_path, _board_response(current=None), "266", "In Progress")

    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("— #266 left in no column.\n")


def test_an_issue_on_no_board_keeps_its_info_line(tmp_path: Path) -> None:
    """Being on no board is the normal case for most issues, so it stays a
    quiet ℹ line and never becomes the warning."""
    result = _run_board(tmp_path, _board_response(on_board=False), "266", "In Progress")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "ℹ #266 is on no board carrying a 'In Progress' status — nothing set\n"


@pytest.mark.parametrize("state,current,expected", [
    ("CLOSED", "Done", "ℹ #266 is closed — leaving its column alone\n"),
    ("OPEN", "Code Review", ""),
])
def test_stop_checks_closed_and_its_guard_before_it_warns(
    tmp_path: Path, state: str, current: str, expected: str,
) -> None:
    """`stop` runs on every worktree removal. A closed issue, or one moved past
    the column `start` set, is one `stop` leaves alone, so a missing column
    there is nothing the user has to fix and gets no warning."""
    response = _board_response(state=state, current=current, options=("Backlog", "Done"))

    result = _run_board(tmp_path, response, "266", "Todo", "--only-from", "In Progress")

    assert result.returncode == 0, result.stderr
    assert result.stdout == expected
