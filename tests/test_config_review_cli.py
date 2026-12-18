"""`wfctl config review`: reading the panel, writing local overrides, and what
`review start` does with them.
"""
from __future__ import annotations

import json
from pathlib import Path

import click
import pytest
from typer.testing import CliRunner, Result

from tests.test_review import commit, git, push_to_main, report, review_repo
from tests.test_review_cli import state_of
from wfctl.cli import app

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

MIXED = {
    "review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "security", "reviewers": [
            {"name": "claude", "count": 2}, {"name": "codex", "count": 2}]}],
    }
}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    commit(repo, "change")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    # A write outside Claude Code needs a terminal, which CliRunner isn't.
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: True)
    monkeypatch.chdir(repo)
    return repo


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def config(*args: str) -> Result:
    return run("config", "review", *args)


def declare(tmp_path: Path, repo: Path, data: dict) -> None:
    """Put `data` in the trunk's `wfctl.json` and bring it into the branch."""
    push_to_main(tmp_path, repo, "wfctl.json", json.dumps(data))
    git(repo, "merge", "-q", "--no-edit", "origin/main")


def stored(repo: Path) -> Path:
    return repo / ".git" / "wfctl" / "config.json"


def store(repo: Path, clone: dict | None = None, branches: dict | None = None) -> None:
    """Write the override file by hand, for a state no write would produce."""
    stored(repo).parent.mkdir(parents=True, exist_ok=True)
    stored(repo).write_text(json.dumps(
        {"version": 1, "review": {"clone": clone or {}, "branches": branches or {}}}
    ))


def record(tmp_path: Path, group: str = "code") -> dict:
    runs = sorted((state_of(tmp_path) / "reviews" / group / "runs").iterdir())
    return json.loads((runs[-1] / "run.json").read_text())


# --- reading ---------------------------------------------------------------------


@pytest.mark.parametrize("overridden", [False, True])
def test_a_read_lists_every_group_and_writes_nothing(repo: Path, overridden: bool) -> None:
    if overridden:
        store(repo, clone={"code": {"claude": {"model": "sonnet"}}})
    before = stored(repo).read_bytes() if overridden else None

    result = config()

    assert result.exit_code == 0, result.output
    assert "security" in result.output and "c1 c2 c3 claude" in result.output
    assert ("claude sonnet" in result.output) is overridden
    assert (stored(repo).read_bytes() if stored(repo).exists() else None) == before


def test_a_read_of_one_group_shows_only_that_group(repo: Path) -> None:
    result = config("code")

    assert result.exit_code == 0, result.output
    assert "code" in result.output and "security" not in result.output


@pytest.mark.parametrize("flag", ["--show-origin", "-o"])
def test_show_origin_names_where_each_value_comes_from(repo: Path, flag: str) -> None:
    store(repo, clone={"code": {"claude": {"model": "sonnet"}}},
          branches={"637-x": {"code": {"claude": {"count": 2}}}})

    result = config("code", flag)

    assert result.exit_code == 0, result.output
    assert "count 2 (branch)" in result.output
    assert "model sonnet (clone)" in result.output
    assert "model not set" in config("security", flag).output
    assert "count 3 (wfctl.json)" in config("security", flag).output


def test_help_names_every_option_and_what_is_refused(repo: Path) -> None:
    result = run("config", "review", "--help")

    # Under `GITHUB_ACTIONS` typer forces a styled terminal whatever NO_COLOR
    # says, and the escape codes between `--` and a name hide every option.
    out = " ".join(click.unstyle(result.output).split())
    for flag in ("--model", "--agent", "--count", "--rounds", "--local", "--branch",
                 "--unset", "--show-origin"):
        assert flag in out
    assert "review.rounds" in out
    assert "review.commands" in out
    assert "every worktree of this clone" in out


@pytest.mark.parametrize("declared", [False, True])
def test_tab_completes_the_group_name(repo: Path, declared: bool) -> None:
    # typer ships its own copy of click, and click's completion can't walk it.
    from typer._completion_classes import BashComplete
    from typer.main import get_command

    if declared:
        (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
            {"group": "money", "reviewers": [{"name": "claude", "count": 1}]}]}}))

    completion = BashComplete(get_command(app), {}, "wfctl", "_WFCTL_COMPLETE")
    values = {c.value for c in completion.get_completions(["config", "review"], "")}

    assert {"security", "code"} <= values
    assert ("money" in values) is declared


# --- writing ---------------------------------------------------------------------


@pytest.mark.parametrize("flags", [("--model", "sonnet"), ("-m", "sonnet"),
                                   ("-a", "claude", "-m", "sonnet", "-l")])
def test_a_write_says_what_changed_and_how_to_undo_it(repo: Path, flags) -> None:
    result = config("code", *flags)

    assert result.exit_code == 0, result.output
    assert "code: claude reviewers use sonnet in every worktree of this clone" in result.output
    assert "undo: wfctl config review code --unset" in result.output
    assert "c1 c2 c3 claude sonnet" in config("code").output
    assert "sonnet" not in config("security").output


def test_a_branch_write_applies_on_that_branch_only(repo: Path) -> None:
    result = config("code", "-b", "-c", "1")

    assert "on branch 637-x" in result.output
    assert "undo: wfctl config review code --unset -b" in result.output
    git(repo, "checkout", "-q", "-b", "99-other")
    assert "c1 c2 c3 claude" in config("code").output


def test_a_write_hidden_by_a_branch_override_says_so(repo: Path) -> None:
    config("code", "-b", "-m", "opus")

    result = config("code", "-m", "sonnet")

    assert result.exit_code == 0, result.output
    assert "this branch keeps opus (branch override)" in result.output


def test_a_default_write_reaches_every_worktree_and_no_other_clone(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("101-a", "102-b"):
        git(repo, "worktree", "add", "-q", "-b", name, str(tmp_path / name))
    git(repo, "push", "-q", "origin", "637-x")
    other = tmp_path / "unrelated"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    monkeypatch.chdir(tmp_path / "101-a")

    assert config("code", "-m", "sonnet").exit_code == 0

    for place in (repo, tmp_path / "102-b"):
        monkeypatch.chdir(place)
        assert "claude sonnet" in config("code").output
    monkeypatch.chdir(other)
    assert "sonnet" not in config("code").output


def test_an_agent_the_group_lacks_is_added_with_the_trunks_command(
    repo: Path, tmp_path: Path,
) -> None:
    declare(tmp_path, repo, {"review": {"commands": {"codex": "codex exec"}}})

    result = config("code", "-a", "codex", "-c", "1")

    assert result.exit_code == 0, result.output
    assert "c4 codex" in config("code").output


@pytest.mark.parametrize(
    "args, needle",
    [
        (("-m", "sonnet"), "name a review group"),
        (("code", "-l", "-b", "-m", "sonnet"), "-l and -b"),
        (("code", "-l"), "nothing to change"),
        (("code", "-b"), "nothing to change"),
        (("code", "-a", "claude"), "nothing to change"),
        (("code", "-r", "2"), "review.rounds"),
        (("code", "-a", "codex", "-m", "sonnet"), "review.commands"),
        (("nope", "-m", "sonnet"), "no review group named 'nope'"),
        (("code", "-a", "gemini", "-c", "1"), "no agent named 'gemini'"),
        (("code", "-m", "gpt"), "no model named 'gpt'"),
        (("code", "-a", "codex", "-c", "1"), "review.commands"),
        (("code", "-c", "0"), "0 reviewers"),
        (("code", "-c", "21"), "21 reviewers"),
        (("code", "-c", "-1"), "0 or more"),
        (("code", "-u", "-m", "sonnet"), "--unset takes no"),
        (("code", "-u", "-c", "1"), "--unset takes no"),
    ],
)
@pytest.mark.parametrize("existing", [False, True])
def test_a_refused_write_names_the_fix_and_changes_nothing(
    repo: Path, args: tuple[str, ...], needle: str, existing: bool,
) -> None:
    if existing:
        store(repo, clone={"security": {"claude": {"count": 2}}})
    before = stored(repo).read_bytes() if existing else None

    result = config(*args)

    assert result.exit_code == 1, result.output
    assert needle in " ".join(result.output.split())
    assert (stored(repo).read_bytes() if stored(repo).exists() else None) == before


def test_a_command_only_the_branch_declares_is_refused(repo: Path) -> None:
    (repo / "wfctl.json").write_text(json.dumps({"review": {"commands": {"codex": "mine"}}}))

    result = config("code", "-a", "codex", "-c", "1")

    assert result.exit_code == 1, result.output
    assert not stored(repo).exists()


def test_a_count_on_a_mixed_group_needs_an_agent(repo: Path, tmp_path: Path) -> None:
    declare(tmp_path, repo, MIXED)

    result = config("security", "-c", "1")

    assert result.exit_code == 1, result.output
    assert "-a" in result.output and "claude, codex" in result.output
    assert not stored(repo).exists()


@pytest.mark.parametrize("flags", [("-a", "claude", "-m", "sonnet"), ("-m", "sonnet")])
def test_a_new_agent_needs_a_count(repo: Path, tmp_path: Path, flags) -> None:
    declare(tmp_path, repo, {"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [{"name": "codex", "count": 1}]}],
    }})

    result = config("code", *flags)

    assert result.exit_code == 1, result.output
    assert "-c" in result.output
    assert not stored(repo).exists()


def test_a_write_on_a_detached_head_cant_be_for_the_branch(repo: Path) -> None:
    git(repo, "checkout", "-q", "--detach")

    result = config("code", "-b", "-m", "sonnet")

    assert result.exit_code == 1, result.output
    assert "detached HEAD" in result.output
    assert not stored(repo).exists()


# --- who may write ---------------------------------------------------------------


@pytest.mark.parametrize("marker", ["CODEX_THREAD_ID", "BOBSHELL_CLI"])
def test_codex_and_bob_shell_cannot_write(
    repo: Path, monkeypatch: pytest.MonkeyPatch, marker: str,
) -> None:
    monkeypatch.setenv(marker, "1")

    result = config("code", "-m", "sonnet")

    assert result.exit_code == 1, result.output
    assert not stored(repo).exists()
    assert config("code").exit_code == 0


def test_a_shell_with_no_terminal_cannot_write(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)

    result = config("code", "-m", "sonnet")

    assert result.exit_code == 1, result.output
    assert "terminal" in result.output
    assert not stored(repo).exists()


def test_claude_code_writes_with_the_guard_and_not_without_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr("wfctl.cli._at_terminal", lambda: False)
    assert config("code", "-m", "sonnet").exit_code == 0
    before = stored(repo).read_bytes()
    monkeypatch.setattr(
        "wfctl.cli._protection_gaps",
        lambda root, agent="claude": ["the worktree guard hook"],
    )

    result = config("code", "-m", "opus")

    assert result.exit_code == 1, result.output
    assert "the worktree guard hook" in result.output
    assert stored(repo).read_bytes() == before


# --- unset -----------------------------------------------------------------------


def both_scopes(repo: Path) -> None:
    store(
        repo,
        clone={"code": {"claude": {"model": "sonnet"}}, "security": {"claude": {"count": 1}}},
        branches={"637-x": {"code": {"claude": {"count": 2}, "codex": {"count": 1}}}},
    )


def kept(repo: Path) -> dict:
    return json.loads(stored(repo).read_text())["review"] if stored(repo).exists() else {}


def test_unset_removes_only_the_group_at_its_scope(repo: Path) -> None:
    both_scopes(repo)

    result = config("code", "--unset")

    assert result.exit_code == 0, result.output
    assert kept(repo)["clone"] == {"security": {"claude": {"count": 1}}}
    assert "code" in kept(repo)["branches"]["637-x"]


def test_unset_with_an_agent_removes_that_agent_only(repo: Path) -> None:
    both_scopes(repo)

    assert config("code", "-u", "-b", "-a", "codex").exit_code == 0

    assert kept(repo)["branches"]["637-x"]["code"] == {"claude": {"count": 2}}


def test_unset_with_no_group_clears_the_scope(repo: Path) -> None:
    both_scopes(repo)

    assert config("--unset").exit_code == 0
    assert "clone" not in kept(repo)
    assert config("-u", "-b").exit_code == 0

    assert not stored(repo).exists()


def test_the_command_a_stale_entry_names_removes_it(repo: Path) -> None:
    store(repo, clone={"gone": {"claude": {"count": 1}}})

    stopped = run("review", "start", "code")

    assert stopped.exit_code == 1, stopped.output
    assert "wfctl config review gone --unset" in stopped.output
    assert config("gone", "--unset").exit_code == 0
    assert not stored(repo).exists()


# --- review start ----------------------------------------------------------------


def test_start_runs_the_applied_panel_and_records_it(repo: Path, tmp_path: Path) -> None:
    config("code", "-m", "sonnet")

    result = run("review", "start", "code")

    assert result.exit_code == 0, result.output
    line = ("code: claude reviewers use sonnet (clone override). "
            "Remove it with `wfctl config review code --unset`")
    assert f"⚠ {line}" in result.output
    assert "c1 claude model=sonnet" in result.output
    assert record(tmp_path)["overrides"] == [line]
    assert {r["requested_model"] for r in record(tmp_path)["reviewers"]} == {"sonnet"}

    config("code", "-m", "opus")

    assert record(tmp_path)["overrides"] == [line]


def test_start_without_an_override_prints_and_records_neither(
    repo: Path, tmp_path: Path,
) -> None:
    result = run("review", "start", "code")

    # Not the bare word: the printed run path holds this test's name.
    assert "model=" not in result.output and " override)" not in result.output
    assert "overrides" not in record(tmp_path)
    assert all("requested_model" not in r for r in record(tmp_path)["reviewers"])


@pytest.mark.parametrize(
    "clone, branches, line",
    [
        ({"security": {"claude": {"count": 1}}}, None,
         "security: 1 claude reviewer instead of 2 (clone override). "
         "Remove it with `wfctl config review security --unset`"),
        ({"security": {"codex": {"count": 0}}}, None,
         "security: codex reviewers dropped (clone override). "
         "Remove it with `wfctl config review security --unset`"),
        ({"code": {"codex": {"count": 2}}}, None,
         "code: 2 codex reviewers added (clone override). "
         "Remove it with `wfctl config review code --unset`"),
        (None, {"637-x": {"security": {"claude": {"count": 1}}}},
         "security: 1 claude reviewer instead of 2 (branch override). "
         "Remove it with `wfctl config review security --unset -b`"),
    ],
)
def test_start_says_each_kind_of_override(
    repo: Path, tmp_path: Path, clone, branches, line: str,
) -> None:
    declare(tmp_path, repo, MIXED)
    store(repo, clone, branches)
    group = line.split(":")[0]

    result = run("review", "start", group)

    assert result.exit_code == 0, result.output
    assert f"⚠ {line}" in result.output
    assert record(tmp_path, group)["overrides"] == [line]


def test_review_groups_and_relay_use_the_applied_panel(repo: Path, tmp_path: Path) -> None:
    config("code", "-c", "4", "-m", "sonnet")

    assert "c1 c2 c3 c4 claude sonnet" in run("review", "groups").output

    head = git(repo, "rev-parse", "HEAD")
    assert run("review", "start", "code").exit_code == 0
    source = tmp_path / "c4.md"
    source.write_text(report(head))
    relayed = run("relay", "c4", "--reason", "blocked", "--from", str(source))
    assert relayed.exit_code == 0, relayed.output


@pytest.mark.parametrize(
    "command", [("review", "start", "code"), ("review", "groups"), ("config", "review"),
                ("config", "review", "--unset"), ("config", "review", "code", "-m", "opus")],
)
def test_an_unreadable_file_stops_every_command_and_names_it(repo: Path, command) -> None:
    stored(repo).parent.mkdir(parents=True)
    stored(repo).write_text("{")

    result = run(*command)

    assert result.exit_code == 1, result.output
    assert "config.json" in result.output
    assert stored(repo).read_text() == "{"


@pytest.mark.parametrize("count", [0, 21])
def test_a_stored_count_that_no_longer_fits_stops_the_start(
    repo: Path, tmp_path: Path, count: int,
) -> None:
    store(repo, clone={"code": {"claude": {"count": count}}})

    result = run("review", "start", "code")

    assert result.exit_code == 1, result.output
    assert "wfctl config review code --unset" in result.output
    assert not (state_of(tmp_path) / "reviews" / "code" / "runs").exists()


def test_an_override_does_not_change_which_groups_are_required(repo: Path) -> None:
    before = run("check", "reviews").output
    store(repo, clone={"code": {"claude": {"count": 1, "model": "sonnet"}}})

    assert run("check", "reviews").output == before


# --- paths the gap analysis found ------------------------------------------------


@pytest.mark.parametrize(
    "flags, said",
    [
        (("-u", "-a", "claude"), "name a review group"),
        (("gone", "-u"), "no review group named 'gone'"),
    ],
)
def test_an_unset_that_names_nothing_usable_is_refused(repo: Path, flags, said: str) -> None:
    result = config(*flags)

    assert result.exit_code == 1, result.output
    assert said in result.output


@pytest.mark.parametrize("flags", [("-u",), ("code", "-u"), ("code", "-u", "-a", "claude")])
def test_unsetting_what_was_never_set_says_so(repo: Path, flags) -> None:
    result = config(*flags)

    assert result.exit_code == 0, result.output
    assert "nothing to remove" in result.output
    assert not stored(repo).exists()


def test_unsetting_an_agent_with_no_override_leaves_the_others(repo: Path) -> None:
    store(repo, clone={"code": {"claude": {"count": 1}}})

    result = config("code", "-u", "-a", "codex")

    assert "nothing to remove" in result.output
    assert kept(repo)["clone"] == {"code": {"claude": {"count": 1}}}


def test_reading_an_unknown_group_lists_the_groups(repo: Path) -> None:
    result = config("gone")

    assert result.exit_code == 1, result.output
    assert "no review group named 'gone'" in result.output
    assert "  security" in result.output and "  code" in result.output


def test_a_read_shows_the_panel_and_then_what_is_wrong_with_it(repo: Path) -> None:
    store(repo, clone={"code": {"claude": {"count": 0}}})

    result = config()

    assert result.exit_code == 1, result.output
    assert "security" in result.output
    assert "wfctl config review code --unset" in result.output


def test_tab_offers_the_default_groups_when_the_config_is_broken(repo: Path) -> None:
    from wfctl.cli import _complete_review_group

    (repo / "wfctl.json").write_text("{")

    assert _complete_review_group("") == ["security", "code"]


def test_a_huge_count_is_refused(repo: Path) -> None:
    result = config("code", "-c", str(10**12))

    assert result.exit_code == 1, result.output
    assert "1 to 20" in result.output
    assert not stored(repo).exists()


# --- what the code review found --------------------------------------------------


def test_a_clone_write_for_a_group_only_this_branch_has_is_refused(repo: Path) -> None:
    (repo / "wfctl.json").write_text(json.dumps({"review": {"groups": [
        {"group": "perf", "reviewers": [{"name": "claude", "count": 2}]}]}}))

    refused = config("perf", "-c", "1")

    assert refused.exit_code == 1, refused.output
    assert "-b" in refused.output
    assert not stored(repo).exists()
    assert config("perf", "-c", "1", "-b").exit_code == 0


def _codex_only(tmp_path: Path, repo: Path) -> None:
    declare(tmp_path, repo, MIXED)
    assert config("code", "-a", "codex", "-c", "1").exit_code == 0
    assert config("code", "-a", "claude", "-c", "0").exit_code == 0


def test_an_unset_that_leaves_no_reviewers_is_refused(repo: Path, tmp_path: Path) -> None:
    _codex_only(tmp_path, repo)
    before = stored(repo).read_text()

    result = config("code", "-u", "-a", "codex")

    assert result.exit_code == 1, result.output
    assert "0 reviewers" in result.output
    assert stored(repo).read_text() == before


def test_a_count_goes_to_the_only_agent_left(repo: Path, tmp_path: Path) -> None:
    _codex_only(tmp_path, repo)

    result = config("code", "-c", "2")

    assert result.exit_code == 0, result.output
    assert kept(repo)["clone"]["code"]["codex"] == {"count": 2}


@pytest.mark.parametrize("flag", ["--model", "--agent"])
def test_an_empty_value_is_not_a_read(repo: Path, flag: str) -> None:
    result = config("code", flag, "")

    assert result.exit_code == 1, result.output
    assert not stored(repo).exists()


def test_undo_says_what_else_it_removes(repo: Path) -> None:
    assert config("code", "-c", "2").exit_code == 0

    result = config("code", "-m", "sonnet")

    assert "also removes its count" in result.output


def test_a_model_and_count_on_a_mixed_group_need_an_agent(
    repo: Path, tmp_path: Path,
) -> None:
    declare(tmp_path, repo, MIXED)

    result = config("security", "-m", "sonnet", "-c", "2")

    assert result.exit_code == 1, result.output
    assert "-a" in result.output
    assert not stored(repo).exists()


def _branch_code_mixed(tmp_path: Path, repo: Path) -> None:
    """The trunk's `code` is the default three Claude reviewers, and this
    branch's `code` is one Claude and one Codex."""
    declare(tmp_path, repo, MIXED)
    (repo / "wfctl.json").write_text(json.dumps({"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [
            {"name": "claude", "count": 1}, {"name": "codex", "count": 1}]}],
    }}))


def test_a_clone_write_that_empties_the_trunks_group_is_refused(
    repo: Path, tmp_path: Path,
) -> None:
    """The size check read this branch's `code`, which keeps a Codex reviewer,
    so the write passed and left the trunk's `code` with no reviewers, which
    stops `review start` in every other worktree."""
    _branch_code_mixed(tmp_path, repo)

    result = config("code", "-a", "claude", "-c", "0")

    assert result.exit_code == 1, result.output
    assert "the trunk's 'code'" in result.output
    assert "0 reviewers" in result.output
    assert not stored(repo).exists()


def test_a_clone_unset_that_empties_the_trunks_group_is_refused(
    repo: Path, tmp_path: Path,
) -> None:
    """The unset checked only this branch's `code`, which keeps a Claude
    reviewer, so it passed and left the trunk's `code`, Codex alone with Codex
    dropped, with no reviewers in every other worktree."""
    declare(tmp_path, repo, {"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [{"name": "codex", "count": 1}]}],
    }})
    (repo / "wfctl.json").write_text(json.dumps({"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [
            {"name": "claude", "count": 1}, {"name": "codex", "count": 1}]}],
    }}))
    assert config("code", "-a", "claude", "-c", "2").exit_code == 0
    assert config("code", "-a", "codex", "-c", "0").exit_code == 0
    before = stored(repo).read_text()

    result = config("code", "--unset", "-a", "claude")

    assert result.exit_code == 1, result.output
    assert "the trunk's 'code'" in result.output
    assert stored(repo).read_text() == before


def test_a_clone_model_for_an_agent_the_trunks_group_lacks_is_refused(
    repo: Path, tmp_path: Path,
) -> None:
    """A model with no count for an agent the trunk's group doesn't run stops
    `review start` there, the same as on a branch. Here the trunk's `code` is
    Codex alone, and this branch's adds a Claude reviewer."""
    declare(tmp_path, repo, {"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [{"name": "codex", "count": 1}]}],
    }})
    (repo / "wfctl.json").write_text(json.dumps({"review": {
        "commands": {"codex": "codex exec"},
        "groups": [{"group": "code", "reviewers": [
            {"name": "claude", "count": 1}, {"name": "codex", "count": 1}]}],
    }}))

    result = config("code", "-a", "claude", "-m", "sonnet")

    assert result.exit_code == 1, result.output
    assert "no claude reviewers" in result.output
    assert not stored(repo).exists()


def test_an_unset_ignores_another_groups_problem(repo: Path) -> None:
    """The unset checked every group's size, so a broken `security` refused
    removing `code`'s model, which had nothing to do with it."""
    store(repo, clone={"security": {"claude": {"count": 0}},
                       "code": {"claude": {"model": "sonnet"}}})

    result = config("code", "--unset")

    assert result.exit_code == 0, result.output
    assert kept(repo)["clone"] == {"security": {"claude": {"count": 0}}}


def test_a_branch_override_doesnt_excuse_a_clone_write_from_naming_an_agent(
    repo: Path, tmp_path: Path,
) -> None:
    """With Codex dropped on this branch only, `security` still runs both
    agents in every other worktree, so a clone count has to say which one."""
    declare(tmp_path, repo, MIXED)
    assert config("security", "-a", "codex", "-c", "0", "-b").exit_code == 0

    result = config("security", "-c", "1")

    assert result.exit_code == 1, result.output
    assert "-a" in result.output
    assert "security" not in kept(repo).get("clone", {})


def test_a_read_and_a_write_work_on_the_trunk(repo: Path) -> None:
    """The command handed the checked-out branch to the trunk lookups as the
    branch under review, which they refuse when it's the trunk, so the main
    checkout, where a person runs it in their own terminal, got an error."""
    git(repo, "checkout", "-q", "main")

    read = config()
    write = config("code", "-c", "2")

    assert read.exit_code == 0, read.output
    assert "security" in read.output
    assert write.exit_code == 0, write.output
    assert kept(repo)["clone"]["code"]["claude"] == {"count": 2}


def test_the_undo_line_is_a_command_that_runs(repo: Path) -> None:
    """The undo line ended in a parenthetical, so copying it whole was a
    shell syntax error."""
    assert config("code", "-c", "2").exit_code == 0

    result = config("code", "-m", "sonnet")

    undo = next(line for line in result.output.splitlines() if "undo:" in line)
    assert undo.split("undo:", 1)[1].strip() == "wfctl config review code --unset"
    assert "also removes its count" in result.output


def test_show_origin_keeps_the_model_of_a_dropped_agent(repo: Path, tmp_path: Path) -> None:
    declare(tmp_path, repo, MIXED)
    store(repo, clone={"security": {"claude": {"model": "sonnet"}}},
          branches={"637-x": {"security": {"claude": {"count": 0}}}})

    result = config("security", "--show-origin")

    assert "count 0 (branch)  model sonnet (clone)" in result.output


# --- sync_security_findings ----------------------------------------------------


@pytest.mark.parametrize(("value", "reported"), [
    ("yes", True), (1, True), (True, False), (False, False), (None, False),
])
def test_check_config_reports_a_sync_setting_that_isnt_a_boolean(
    repo: Path, value: object, reported: bool,
) -> None:
    """A `"yes"` the maintainer meant as on reads as off, so the reports stay
    local and nothing says why until someone checks (#1175, C24)."""
    data = {} if value is None else {"sync_security_findings": value}
    (repo / "wfctl.json").write_text(json.dumps(data))

    out = run("check", "config").output

    assert ("sync_security_findings must be true or false" in out) is reported
