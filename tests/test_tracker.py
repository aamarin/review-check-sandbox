"""Tests for the wfctl issue dispatcher (_tracker) and install --tracker."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import repo_of, stub_commands
import wfctl.tracker._tracker as _tracker
from wfctl.cli import app

runner = CliRunner()

_GITHUB_VERBS = {
    "verbs": {
        "list": ["gh", "issue", "list", "--state", "open"],
        "view": ["gh", "issue", "view", "{id}"],
        "close": ["gh", "issue", "close", "{id}", "--comment", "{comment}"],
        "comment": ["gh", "issue", "comment", "{id}", "--body", "{body}"],
        "create": ["gh", "issue", "create", "--title", "{title}", "--body", "{body}"],
        "label": ["gh", "issue", "edit", "{id}", "--{action}-label", "{label}"],
    }
}


def _configure_tracker(repo_root: Path, name: str, config: object) -> None:
    """Write a tracker config + point the manifest at it."""
    tdir = repo_root / ".agents" / "trackers"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / f"{name}.json").write_text(json.dumps(config))
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": name}))


@pytest.fixture
def captured_argv(monkeypatch: pytest.MonkeyPatch) -> list:
    """Capture argv passed to subprocess.run instead of executing it."""
    calls: list = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    stub_commands(monkeypatch, fake_run)
    return calls


@pytest.mark.parametrize("section,event", [("verbs", "issue"), ("changes", "change")])
def test_a_write_with_a_missing_program_reports_failure_without_recording_success(
    agent_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    section: str, event: str,
) -> None:
    """A configured but unavailable backend must not crash or claim a write (#750)."""
    program = "wfctl-test-backend-not-installed-750"
    monkeypatch.setenv("PATH", "")
    verb = "comment" if section == "verbs" else "view"
    params = {"body": "private comment"} if section == "verbs" else {"id": "71"}
    _configure_tracker(repo_of(agent_dir), "fake", {section: {verb: [program]}})
    events: list = []
    writes: list[str] = []
    monkeypatch.setattr(_tracker, "append_event", lambda *a, **kw: events.append((a, kw)))

    code = _tracker.dispatch(
        agent_dir, repo_of(agent_dir), verb, params,
        section=section, event=event, wrote=writes.append,
    )

    output = capsys.readouterr().out
    assert code == 1
    assert "✗" in output
    assert program in output
    assert "private comment" not in output
    assert events == []
    assert writes == []


@pytest.mark.parametrize("command", ["issue", "change"])
def test_a_missing_write_program_exits_the_cli_without_a_traceback(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, command: str,
) -> None:
    """The CLI must turn a spawn failure into its normal nonzero exit (#750)."""
    program = "wfctl-test-backend-not-installed-750"
    # Only git, which finding the state folder needs.
    only_git = repo_of(agent_dir) / "bin"
    only_git.mkdir()
    (only_git / "git").symlink_to(shutil.which("git") or "git")
    monkeypatch.setenv("PATH", str(only_git))
    section = "verbs" if command == "issue" else "changes"
    verb = "comment" if command == "issue" else "view"
    _configure_tracker(repo_of(agent_dir), "fake", {section: {verb: [program]}})
    args = [command, verb, "71"]
    if command == "issue":
        args += ["--body", "private comment"]
    result = runner.invoke(app, args)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert program in result.output
    assert "✗" in result.output
    assert "Traceback" not in result.output


def test_a_write_spawn_permission_error_is_reported_as_a_failure(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing executables are only one of the OS failures subprocess.run can raise."""
    _configure_tracker(repo_of(agent_dir), "fake", {"verbs": {"comment": ["tracker[750]"]}})

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("permission denied")

    stub_commands(monkeypatch, denied)
    writes: list[str] = []
    assert _tracker.dispatch(
        agent_dir, repo_of(agent_dir), "comment", {}, wrote=writes.append,
    ) == 1
    output = capsys.readouterr().out
    assert "tracker[750]" in output
    assert "permission denied" in output
    assert writes == []


def test_close_builds_expected_argv(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)
    result = runner.invoke(app, ["issue", "close", "71", "--comment", "Done in abc"])
    assert result.exit_code == 0
    assert captured_argv == [["gh", "issue", "close", "71", "--comment", "Done in abc"]]


def test_free_text_lands_as_single_inert_argv_token(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)
    payload = '$(rm -rf /); "quoted" & backtick`x`'
    runner.invoke(app, ["issue", "comment", "9", "--body", payload])
    # The dangerous string is exactly one argv element, never shell-interpreted.
    #
    # The backend's call, not the whole capture. The fixture patches the
    # `subprocess` module rather than one module's reference to it, so any git
    # call made on the way to the write lands here too. What this test is about
    # is the shape of the token, and that is the last call.
    assert captured_argv[-1] == ["gh", "issue", "comment", "9", "--body", payload]


def test_within_token_substitution_for_label(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)
    runner.invoke(app, ["issue", "label", "5", "--action", "add", "--label", "in-progress"])
    assert captured_argv[-1] == ["gh", "issue", "edit", "5", "--add-label", "in-progress"]


def test_unsupported_verb_skips_gracefully(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    minimal = {"verbs": {"list": ["gh", "issue", "list"], "view": ["gh", "issue", "view", "{id}"]}}
    _configure_tracker(repo_root, "jira", minimal)
    result = runner.invoke(app, ["issue", "create", "--title", "x", "--body", "y"])
    assert result.exit_code == 0
    assert "does not support 'create'" in result.output
    assert captured_argv == []


def test_no_tracker_configured_skips(agent_dir: Path, captured_argv: list) -> None:
    result = runner.invoke(app, ["issue", "view", "1"])
    assert result.exit_code == 0
    assert "No tracker configured" in result.output
    assert captured_argv == []


def test_missing_config_file_degrades(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "jira"}))
    result = runner.invoke(app, ["issue", "view", "1"])
    assert result.exit_code == 0
    assert "missing or invalid" in result.output
    assert captured_argv == []


def test_a_broken_built_in_github_config_says_to_reinstall_wfctl(
    agent_dir: Path, captured_argv: list, stub_github_backend: Callable[..., Path],
) -> None:
    """The GitHub config ships inside wfctl, so a broken one means a broken
    install. Sending the user to /scaffold-tracker would have them author a
    `github` config, which that skill says never to do."""
    repo_root = repo_of(agent_dir)
    stub_github_backend([{"list": ["gh", "issue", "list"]}])
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "github"}))
    result = runner.invoke(app, ["issue", "view", "1"])
    assert result.exit_code == 0
    # rich wraps at the terminal width, and macOS's long temp path in the
    # message pushes the wrap into the middle of the phrase.
    output = " ".join(result.output.split())
    assert "Reinstall or upgrade wfctl" in output
    assert "scaffold-tracker" not in output
    assert captured_argv == []


def test_non_object_config_degrades(agent_dir: Path, captured_argv: list) -> None:
    """A config whose top level is not an object degrades like a missing one.

    `json.loads` returns whatever the document is, so a file holding a list —
    the verb map written without its enclosing object — reached `.get()` and
    raised AttributeError out of dispatch, past the guard that only asked
    whether parsing failed.
    """
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "jira", [{"list": ["jira", "ls"]}])
    result = runner.invoke(app, ["issue", "view", "1"])
    assert result.exit_code == 0
    assert "missing or invalid" in result.output
    assert captured_argv == []


def test_missing_placeholder_errors(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)
    result = runner.invoke(app, ["issue", "close", "71"])  # no --comment
    assert result.exit_code == 1
    assert "requires --comment" in result.output
    assert captured_argv == []


def test_nonzero_subprocess_propagates_exit_code(agent_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)

    def fail_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 3, stdout="", stderr="boom")

    stub_commands(monkeypatch, fail_run)
    result = runner.invoke(app, ["issue", "view", "1"])
    assert result.exit_code == 3


def test_successful_dispatch_logs_event(agent_dir: Path, captured_argv: list) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)
    runner.invoke(app, ["issue", "view", "1"])
    events = (agent_dir / "events.jsonl").read_text()
    assert '"event": "issue"' in events
    assert '"verb": "view"' in events


# --- edit ---

_EDIT_ARGV = ["gh", "issue", "edit", "{id}", "--{field}", "{value}"]
_EDIT_VERBS = {"verbs": {**_GITHUB_VERBS["verbs"], "edit": _EDIT_ARGV}}


def test_edit_with_only_a_title_makes_one_call_with_the_title_flag(
    agent_dir: Path, captured_argv: list
) -> None:
    """A title-only edit must not touch the body. A template carrying both
    fields would need the current body passed back in, and an empty one would
    blank it, which is why the verb writes one field per call."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    result = runner.invoke(app, ["issue", "edit", "445", "--title", "New title"])
    assert result.exit_code == 0
    assert captured_argv == [["gh", "issue", "edit", "445", "--title", "New title"]]


def test_edit_with_only_a_body_makes_one_call_with_the_body_flag(
    agent_dir: Path, captured_argv: list
) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    result = runner.invoke(app, ["issue", "edit", "445", "--body", "New body"])
    assert result.exit_code == 0
    assert captured_argv == [["gh", "issue", "edit", "445", "--body", "New body"]]


def test_edit_with_both_fields_writes_the_title_first(
    agent_dir: Path, captured_argv: list
) -> None:
    """The order is fixed so the failure lines can say which half landed. With
    the body first, `✗ title write failed, body was not sent` would be false."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    result = runner.invoke(
        app, ["issue", "edit", "445", "--body", "B", "--title", "T"]
    )
    assert result.exit_code == 0
    assert captured_argv == [
        ["gh", "issue", "edit", "445", "--title", "T"],
        ["gh", "issue", "edit", "445", "--body", "B"],
    ]


def test_edit_passes_a_body_with_shell_characters_as_one_unchanged_token(
    agent_dir: Path, captured_argv: list
) -> None:
    """An issue body is markdown, so it carries backticks, quotes, and code
    blocks as a matter of course. Splitting or quoting it anywhere would
    change the issue's text."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    body = 'Line one\n\n```sh\necho "$(whoami)"\n```\nIt\'s `done`.'
    result = runner.invoke(app, ["issue", "edit", "445", "--body", body])
    assert result.exit_code == 0
    assert captured_argv == [["gh", "issue", "edit", "445", "--body", body]]


def test_edit_sends_an_empty_title_instead_of_calling_it_missing(
    agent_dir: Path, captured_argv: list
) -> None:
    """An empty value is still a value the caller passed. A truthiness check
    would read `--title ""` as no field and exit 2, so the tracker would never
    get to refuse it."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    result = runner.invoke(app, ["issue", "edit", "445", "--title", ""])
    assert result.exit_code == 0
    assert "needs --title" not in result.output
    assert captured_argv == [["gh", "issue", "edit", "445", "--title", ""]]


def _fail_on(monkeypatch: pytest.MonkeyPatch, flag: str, code: int = 4) -> list:
    """A backend whose call carrying `flag` fails with `code`, and every other
    call succeeds. Returns the argv of each call made."""
    calls: list = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if flag in argv:
            return subprocess.CompletedProcess(argv, code, stdout="", stderr="HTTP 422")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    stub_commands(monkeypatch, fake_run)
    return calls


def _edit_records(agent_dir: Path) -> int:
    log = agent_dir / "events.jsonl"
    if not log.exists():
        return 0
    return sum(
        1 for e in map(json.loads, log.read_text().splitlines())
        if e.get("event") == "notify-action" and e.get("action") == "issue-edit"
    )


def test_edit_whose_body_write_fails_says_the_title_changed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the line, an agent reading only the backend's error would retry
    both fields, or assume neither landed and leave a title it already
    changed. Only the title's write is recorded, because only it succeeded."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    calls = _fail_on(monkeypatch, "--body")
    result = runner.invoke(app, ["issue", "edit", "445", "--title", "T", "--body", "B"])
    assert result.exit_code == 4
    assert len(calls) == 2
    assert result.output.index("HTTP 422") < result.output.index(
        "✗ title changed, body write failed"
    )
    assert _edit_records(agent_dir) == 1


def test_edit_whose_title_write_fails_never_sends_the_body(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line says the title write failed rather than that nothing changed,
    because a write that times out can still land and wfctl sees only the
    exit code."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    calls = _fail_on(monkeypatch, "--title")
    result = runner.invoke(app, ["issue", "edit", "445", "--title", "T", "--body", "B"])
    assert result.exit_code == 4
    assert calls == [["gh", "issue", "edit", "445", "--title", "T"]]
    assert result.output.index("HTTP 422") < result.output.index(
        "✗ title write failed, body was not sent"
    )
    assert _edit_records(agent_dir) == 0


def test_edit_of_one_field_that_fails_prints_only_the_backends_error(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one field there is nothing else to account for, so a summary line
    would only repeat the backend's error."""
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    _fail_on(monkeypatch, "--body")
    result = runner.invoke(app, ["issue", "edit", "445", "--body", "B"])
    assert result.exit_code == 4
    assert "HTTP 422" in result.output
    assert "✗" not in result.output


def test_edit_with_no_field_is_a_usage_error_that_sends_nothing(
    agent_dir: Path, captured_argv: list
) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    result = runner.invoke(app, ["issue", "edit", "445"])
    assert result.exit_code == 2
    assert "✗ 'edit' needs --title, --body, or both" in result.output
    assert captured_argv == []


def test_edit_with_no_id_does_not_take_the_branchs_issue(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person typing `edit` means a specific issue. Defaulting to the branch's
    would rewrite the body of the issue the session is working on whenever the
    id was left off by mistake."""
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "445-slug")
    _configure_tracker(repo_of(agent_dir), "hub", _EDIT_VERBS)
    result = runner.invoke(app, ["issue", "edit", "--body", "B"])
    assert result.exit_code == 2
    assert "✗ 'edit' requires an issue id" in result.output
    assert captured_argv == []


@pytest.mark.parametrize(
    ("config", "notice"),
    [
        (_GITHUB_VERBS, "does not support 'edit'"),
        (None, "No tracker configured"),
        ("not json", "config missing or invalid"),
    ],
)
def test_edit_that_cannot_run_prints_its_notice_once(
    agent_dir: Path, captured_argv: list, config: object, notice: str
) -> None:
    """The check runs once, before any write. Checking per field would print
    the same notice twice for a two-field edit."""
    repo_root = repo_of(agent_dir)
    if config is None:
        pass
    elif isinstance(config, str):
        _configure_tracker(repo_root, "hub", {})
        (repo_root / ".agents" / "trackers" / "hub.json").write_text(config)
    else:
        _configure_tracker(repo_root, "hub", config)
    result = runner.invoke(app, ["issue", "edit", "445", "--title", "T", "--body", "B"])
    assert result.exit_code == 0
    assert result.output.count(notice) == 1
    assert captured_argv == []


def test_edit_whose_template_has_no_field_placeholder_sends_nothing(
    agent_dir: Path, captured_argv: list
) -> None:
    """Only `tracker-check` reads the required placeholders, and nothing makes
    a project run it. A template that names one flag would send the title and
    then the body to that flag, overwriting the title, and record both writes
    as successful."""
    template = ["jira", "edit", "{id}", "--summary", "{value}"]
    _configure_tracker(
        repo_of(agent_dir), "jira", {"verbs": {**_GITHUB_VERBS["verbs"], "edit": template}}
    )
    result = runner.invoke(app, ["issue", "edit", "445", "--title", "T", "--body", "B"])
    output = " ".join(result.output.split())  # rich wraps at the terminal width
    assert result.exit_code == 0
    assert output.count("verbs 'edit': placeholder(s) ['field'] missing") == 1
    assert "wfctl tracker-check jira" in output
    assert captured_argv == []
    assert _edit_records(agent_dir) == 0


def test_edit_whose_template_is_not_a_list_sends_nothing(
    agent_dir: Path, captured_argv: list
) -> None:
    """`_run_write` indexes the template token by token, so a string there
    would be sent one character per argument."""
    _configure_tracker(
        repo_of(agent_dir), "hub",
        {"verbs": {**_GITHUB_VERBS["verbs"], "edit": "gh issue edit {id}"}},
    )
    result = runner.invoke(app, ["issue", "edit", "445", "--body", "B"])
    assert result.exit_code == 0
    assert "must be a non-empty list of strings" in " ".join(result.output.split())
    assert captured_argv == []


@pytest.mark.parametrize("template", [[], "gh issue comment {id}"])
def test_a_write_verb_with_a_malformed_template_sends_nothing(
    agent_dir: Path, captured_argv: list, template: object
) -> None:
    """The template check runs for every write verb, not only `edit`. An empty
    list reached `subprocess.run([])` and raised IndexError, and a string was
    sent one character per argument."""
    _configure_tracker(
        repo_of(agent_dir), "hub",
        {"verbs": {**_GITHUB_VERBS["verbs"], "comment": template}},
    )
    result = runner.invoke(app, ["issue", "comment", "71", "--body", "B"])
    assert result.exit_code == 0
    assert "must be a non-empty list of strings" in " ".join(result.output.split())
    assert captured_argv == []


@pytest.mark.parametrize(
    ("verb", "template", "problem"),
    [
        ("reopen", ["gh", "issue", "reopen", "{id}"], "verbs 'reopen': unknown verb"),
        (
            "comment",
            ["gh", "issue", "comment", "{id}", "--body", "{title}"],
            "verbs 'comment': placeholder(s) ['title'] not allowed",
        ),
    ],
)
def test_a_write_verb_tracker_check_refuses_is_skipped_not_run(
    agent_dir: Path, captured_argv: list, verb: str, template: list, problem: str
) -> None:
    """The write path gives every verb `tracker-check`'s rules, not only the
    shape check. Both of these templates ran before #445, and the release note
    says they now stop, so a check narrowed back to shape alone fails here."""
    _configure_tracker(
        repo_of(agent_dir), "hub",
        {"verbs": {**_GITHUB_VERBS["verbs"], verb: template}},
    )
    result = runner.invoke(app, ["issue", verb, "71", "--body", "B"])
    assert result.exit_code == 0
    assert problem in " ".join(result.output.split())
    assert captured_argv == []


def test_a_write_verb_using_me_with_no_identity_is_skipped_not_failed(
    agent_dir: Path, captured_argv: list
) -> None:
    """`tracker-check` refuses `{me}` with no `identity`, but that rule lives in
    `validate_config` rather than in the per-verb check, so the write path let
    the template through and failed it later with exit 1. The spec gives every
    template `tracker-check` refuses the invalid-config warning and exit 0."""
    _configure_tracker(
        repo_of(agent_dir), "hub",
        {"verbs": {**_GITHUB_VERBS["verbs"],
                   "comment": ["gh", "issue", "comment", "{id}", "--body", "{body}",
                               "--assignee", "{me}"]}},
    )
    result = runner.invoke(app, ["issue", "comment", "71", "--body", "B"])
    output = " ".join(result.output.split())
    assert result.exit_code == 0
    assert "config invalid" in output
    assert "uses {me} but no 'identity' is set" in output
    assert captured_argv == []


def test_edit_with_a_null_verbs_map_prints_a_notice_instead_of_crashing(
    agent_dir: Path, captured_argv: list
) -> None:
    """`config.get("verbs", {})` hands back None when the key is present and
    null, and the membership test then raised TypeError. The reading verbs
    already guarded this shape."""
    _configure_tracker(repo_of(agent_dir), "hub", {"verbs": None})
    result = runner.invoke(app, ["issue", "edit", "445", "--body", "B"])
    assert result.exit_code == 0
    assert "does not support 'edit'" in result.output
    assert captured_argv == []


# --- change (changes section) + {me} identity ---

_CHANGES_CFG = {
    "identity": "@me",
    "verbs": {"list": ["gh", "issue", "list"]},
    "changes": {
        "list": ["gh", "pr", "list", "--state", "open", "--author", "{me}"],
        "view": ["gh", "pr", "view", "{id}"],
    },
}


def test_change_list_dispatches_changes_section(agent_dir: Path, captured_argv: list) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _CHANGES_CFG)
    result = runner.invoke(app, ["change", "list"])
    assert result.exit_code == 0
    assert captured_argv == [["gh", "pr", "list", "--state", "open", "--author", "@me"]]


def test_change_view_substitutes_id(agent_dir: Path, captured_argv: list) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _CHANGES_CFG)
    runner.invoke(app, ["change", "view", "128"])
    assert captured_argv == [["gh", "pr", "view", "128"]]


def test_issue_and_change_read_different_sections(agent_dir: Path, captured_argv: list) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _CHANGES_CFG)
    runner.invoke(app, ["issue", "list"])
    runner.invoke(app, ["change", "list"])
    assert captured_argv == [
        ["gh", "issue", "list"],
        ["gh", "pr", "list", "--state", "open", "--author", "@me"],
    ]


def test_me_placeholder_filled_from_identity(agent_dir: Path, captured_argv: list) -> None:
    cfg = {"identity": "@me", "verbs": {"list": ["gh", "issue", "list", "--assignee", "{me}"]}}
    _configure_tracker(repo_of(agent_dir), "hub", cfg)
    runner.invoke(app, ["issue", "list"])
    assert captured_argv == [["gh", "issue", "list", "--assignee", "@me"]]


def test_me_without_identity_is_skipped_with_the_invalid_config_warning(
    agent_dir: Path, captured_argv: list
) -> None:
    """`list` runs through the same path as the writes, so it gets the same
    warning and exit 0 as any other template `tracker-check` refuses."""
    cfg = {"verbs": {"list": ["gh", "issue", "list", "--assignee", "{me}"]}}  # no identity
    _configure_tracker(repo_of(agent_dir), "hub", cfg)
    result = runner.invoke(app, ["issue", "list"])
    assert result.exit_code == 0
    assert "identity" in result.output
    assert captured_argv == []


def test_change_unsupported_verb_skips_gracefully(agent_dir: Path, captured_argv: list) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", {"verbs": {"list": ["gh", "issue", "list"]}})
    result = runner.invoke(app, ["change", "list"])  # no 'changes' section
    assert result.exit_code == 0
    assert "does not support 'list'" in result.output
    assert captured_argv == []


def test_change_logs_change_event(agent_dir: Path, captured_argv: list) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _CHANGES_CFG)
    runner.invoke(app, ["change", "list"])
    events = (agent_dir / "events.jsonl").read_text()
    assert '"event": "change"' in events
    assert '"verb": "list"' in events


# --- tracker-check ---

def test_tracker_check_ok(agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)
    result = runner.invoke(app, ["tracker-check", "hub"])
    assert result.exit_code == 0
    assert "OK:" in result.output


def test_tracker_check_missing_file(agent_dir: Path) -> None:
    result = runner.invoke(app, ["tracker-check", "nope"])
    assert result.exit_code == 1
    assert "not found" in result.output


def test_tracker_check_reports_bad_placeholder_and_verb(agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "jp", {
        "verbs": {
            "view": ["jp", "read", "{issue_id}"],  # {issue_id} is not a valid placeholder — it's {id}
            "frobnicate": ["jp", "frob"],           # unknown verb
        },
    })
    result = runner.invoke(app, ["tracker-check", "jp"])
    assert result.exit_code == 1
    assert "issue_id" in result.output
    assert "frobnicate" in result.output


def test_tracker_check_accepts_an_edit_with_its_three_placeholders() -> None:
    assert _tracker.validate_config({"verbs": {"edit": _EDIT_ARGV}}) == []


def test_tracker_check_reports_an_edit_using_a_placeholder_it_does_not_take() -> None:
    errs = _tracker.validate_config(
        {"verbs": {"edit": ["jira", "edit", "{id}", "--{field}", "{title}"]}}
    )
    assert any("'edit'" in e and "title" in e and "not allowed" in e for e in errs), errs


@pytest.mark.parametrize("left_out", ["id", "field", "value"])
def test_tracker_check_reports_an_edit_that_leaves_out_a_placeholder(
    left_out: str,
) -> None:
    """Every other verb is checked only for placeholders it may not use. For
    `edit` that isn't enough: `["jira","edit","{id}","--summary","{value}"]`
    passes that check, and a two-field edit then writes the body over the
    title while wfctl records both writes as successful."""
    argv = [tok for tok in _EDIT_ARGV if f"{{{left_out}}}" not in tok]
    errs = _tracker.validate_config({"verbs": {"edit": argv}})
    assert any("'edit'" in e and left_out in e for e in errs), errs


def test_tracker_check_reports_bad_key_pattern(agent_dir: Path) -> None:
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "jp", {"key_pattern": "[unclosed", "verbs": {"list": ["jp", "ls"]}})
    result = runner.invoke(app, ["tracker-check", "jp"])
    assert result.exit_code == 1
    assert "key_pattern" in result.output


def test_tracker_check_reports_a_non_object_document(agent_dir: Path) -> None:
    """The command that diagnoses a bad config must survive the worst one.

    Every message about a broken tracker sends the reader here, so a document
    shape that crashes this command leaves them with a traceback and no next
    step. A top-level list did exactly that.
    """
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "jp", [{"list": ["jp", "ls"]}])
    result = runner.invoke(app, ["tracker-check", "jp"])
    assert result.exit_code == 1
    assert "object" in result.output


def test_tracker_check_accepts_identity_me_and_changes(agent_dir: Path) -> None:
    """A config using {me} (with identity) + a changes section validates OK."""
    _configure_tracker(repo_of(agent_dir), "hub", _CHANGES_CFG)
    result = runner.invoke(app, ["tracker-check", "hub"])
    assert result.exit_code == 0
    assert "OK" in result.output


def test_tracker_check_me_without_identity_is_invalid(agent_dir: Path) -> None:
    cfg = {"verbs": {"list": ["gh", "issue", "list", "--assignee", "{me}"]}}  # {me}, no identity
    _configure_tracker(repo_of(agent_dir), "hub", cfg)
    result = runner.invoke(app, ["tracker-check", "hub"])
    assert result.exit_code == 1
    assert "identity" in result.output


def test_tracker_check_rejects_bad_changes_verb(agent_dir: Path) -> None:
    cfg = {"verbs": {"list": ["gh", "issue", "list"]}, "changes": {"merge": ["gh", "pr", "merge"]}}
    _configure_tracker(repo_of(agent_dir), "hub", cfg)
    result = runner.invoke(app, ["tracker-check", "hub"])
    assert result.exit_code == 1
    assert "changes" in result.output and "merge" in result.output


# --- install-skills --tracker ---

def _add_runtime(bundle: Path) -> None:
    """Add the speckit runtime, which the shared `bundle` fixture leaves out of
    the fake bundle so its own warning branch stays reachable."""
    # Speckit runtime — installed as a repo-level managed mirror alongside skills.
    scripts = bundle / "specify" / "scripts" / "bash"
    scripts.mkdir(parents=True)
    (scripts / "setup-plan.sh").write_text("#!/usr/bin/env bash\necho plan\n")
    templates = bundle / "specify" / "templates"
    templates.mkdir(parents=True)
    (templates / "plan-template.md").write_text("# plan\n")


def test_install_copies_specify_runtime(bundle: Path, agent_dir: Path) -> None:
    """install-skills provisions the .specify/ runtime (scripts + templates)."""
    repo_root = repo_of(agent_dir)
    _add_runtime(bundle)
    result = runner.invoke(app, ["install-skills"])
    assert result.exit_code == 0
    assert (repo_root / ".specify" / "scripts" / "bash" / "setup-plan.sh").exists()
    assert (repo_root / ".specify" / "templates" / "plan-template.md").exists()


def test_install_tracker_github_records_the_choice_and_copies_nothing(
    bundle: Path, agent_dir: Path
) -> None:
    """The GitHub backend runs from wfctl's package, so install only records it.

    A copy under `.agents/trackers/` is what went stale in #266: a bare install
    never refreshed one already there, so a fixed verb stayed unreachable.
    """
    repo_root = repo_of(agent_dir)
    _add_runtime(bundle)
    result = runner.invoke(
        app, ["install-skills", "--tracker", "github"]
    )
    assert result.exit_code == 0
    assert not (repo_root / ".agents" / "trackers").exists()
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert manifest["tracker"] == "github"


def test_first_install_offers_the_built_in_github_backend(
    bundle: Path, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prompt used to name `.agents/trackers/github.json`, a file install no
    longer writes, which would send a user looking for a config that isn't there."""
    from wfctl import cli

    monkeypatch.setattr(cli, "_interactive", lambda: True)
    _add_runtime(bundle)
    # "y" takes the backend, "1" answers the spec-location question after it,
    # and "n" answers the security-findings question.
    result = runner.invoke(app, ["install-skills"], input="y\n1\nn\n")
    assert result.exit_code == 0, result.output
    # Joined, because rich wraps the line at the terminal width.
    output = " ".join(result.output.split())
    assert "wfctl has a GitHub backend built in (via the `gh` CLI)." in output
    assert ".agents/trackers/github.json" not in output


def test_shipped_github_config_is_valid_and_its_argv_paths_exist() -> None:
    """The config wfctl ships validates, and every file it names is shipped too.

    Two things drift apart on their own: a verb added to `github.json` without
    `ALLOWED` learning it, and an argv naming a helper that never entered the
    bundle. Both read as fine in a diff.
    """
    backend = _tracker.builtin_backend_dir()
    assert (backend / "github.json").is_file(), backend
    config = json.loads((backend / "github.json").read_text())
    assert _tracker.validate_config(config) == []
    # Pinned so a later edit to the template can't drop `{field}`, which
    # would send the body to the title flag.
    assert config["verbs"]["edit"] == _EDIT_ARGV
    scripts = [
        token for section in ("verbs", "changes")
        for argv in config.get(section, {}).values() for token in argv
        if token.endswith(".sh")
    ]
    # Every script is named through `{backend_dir}`, since a repository-relative
    # path names a copy the repository no longer holds.
    assert scripts and all(t.startswith("{backend_dir}/") for t in scripts), scripts
    for token in scripts:
        assert (backend / Path(token).name).is_file(), token


def test_the_github_content_verb_reads_only_the_title_and_body() -> None:
    """A test plan records the hash of what `content` prints for its issue, and
    each later step stops when the hash differs. The plan for #877 went stale
    with its body untouched, because the hash covered all of `gh issue view`,
    including links, labels, and the comment count. Asking `gh` for the title
    and body alone, as raw text from `--jq`, keeps every other field and any
    change to `gh`'s JSON formatting out of the hash."""
    trackers = _tracker.builtin_backend_dir()
    config = json.loads((trackers / "github.json").read_text())
    argv = config["verbs"]["content"]
    assert argv[:4] == ["gh", "issue", "view", "{id}"]
    assert argv[argv.index("--json") + 1] == "title,body"
    assert "--jq" in argv
    assert _tracker.ALLOWED["content"] == {"id"}


def test_board_script_refuses_an_issue_key_that_is_not_a_number(tmp_path: Path) -> None:
    """A key that is not a key stops at the door, before any call is made.

    Not an injection test — nothing below the guard reaches a shell, and the
    canary here would not fire even if the guard were deleted. What it pins is
    that the script answers a bad key itself, with an exit code the hooks treat
    as nothing-to-do, rather than passing it to `gh` and surfacing an API error
    from a worktree create.
    """
    script = _tracker.builtin_backend_dir() / "github-board.sh"
    canary = tmp_path / "pwned"
    result = subprocess.run(
        ["bash", str(script), f"$(touch {canary})", "In Progress"],
        capture_output=True, text=True,
    )
    assert result.returncode == 2
    assert "is not an issue number" in result.stderr
    assert not canary.exists()


def test_scaffold_skill_documents_every_verb_the_contract_allows() -> None:
    """The skill is where a backend author learns what to implement.

    A verb added to `ALLOWED` and not to the skill is a verb no hand-authored
    backend will ever declare — which is how `start`/`stop` reached the contract
    while the scaffold step still asked about six. Checked against `ALLOWED`
    rather than against a count, because a count beside a list is a second copy
    of the list and the copy is what goes stale.
    """
    skill = (
        Path(_tracker.__file__).parents[1]
        / "agents" / "skills" / "scaffold-tracker" / "SKILL.md"
    ).read_text()
    missing = [verb for verb in _tracker.ALLOWED if f"`{verb}`" not in skill]
    assert missing == [], f"scaffold-tracker documents no {missing}"


def test_scaffold_skill_gives_edit_its_placeholders_and_the_script_route() -> None:
    """The verb-name check above passes as soon as `edit` appears anywhere, so
    it would not catch a row that left out `{field}`. A backend author who
    copies that row writes `--title {value}`, and a two-field edit then puts
    the body over the title. A Jira author also needs to be told that a
    differently named flag goes through a script (FR-011)."""
    skill = (
        Path(_tracker.__file__).parents[1]
        / "agents" / "skills" / "scaffold-tracker" / "SKILL.md"
    ).read_text()
    row = next(line for line in skill.splitlines() if line.startswith("| `edit`"))
    for placeholder in sorted(_tracker.ALLOWED["edit"]):
        assert f"`{{{placeholder}}}`" in row, placeholder
    assert "--summary" in skill
    assert ".agents/trackers/jira-issue-edit.sh" in skill


def test_stop_is_silent_while_another_worktree_holds_the_same_issue(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One worktree stopping is not the issue stopping.

    Two handles may carry one issue key — `175-fix-a` and `175-fix-b` both
    resolve to 175 — and removing either fires `pre_remove`. The backend is
    handed a key and nothing about the tree it came from, so it cannot tell that
    work is still live somewhere; wfctl can, and owes it a fact about the issue
    rather than about the caller.
    """
    repo_root = repo_of(agent_dir)
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "175-fix-a")
    monkeypatch.setattr(
        "wfctl.cli.worktree_branches", lambda _: ["main", "175-fix-a", "175-fix-b"]
    )
    _configure_tracker(repo_root, "hub", _BOARD_VERBS)
    result = runner.invoke(app, ["issue", "stop"])
    assert result.exit_code == 0
    assert "still checked out in another worktree" in result.output
    assert captured_argv == []


def test_stop_fires_when_it_is_the_last_worktree_on_the_issue(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard must not make `stop` unreachable — that is the ordinary case."""
    repo_root = repo_of(agent_dir)
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "175-fix-a")
    monkeypatch.setattr(
        "wfctl.cli.worktree_branches", lambda _: ["main", "175-fix-a", "42-other"]
    )
    _configure_tracker(repo_root, "hub", _BOARD_VERBS)
    assert runner.invoke(app, ["issue", "stop"]).exit_code == 0
    assert captured_argv == [["gh", "board", "stop", "175"]]


def test_an_explicit_id_is_not_second_guessed(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`wfctl issue stop 175` is a person asserting it; the guard is for hooks.

    Applying it to the typed form would make the explicit command the one that
    silently does nothing.
    """
    repo_root = repo_of(agent_dir)
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "175-fix-a")
    monkeypatch.setattr(
        "wfctl.cli.worktree_branches", lambda _: ["175-fix-a", "175-fix-b"]
    )
    _configure_tracker(repo_root, "hub", _BOARD_VERBS)
    assert runner.invoke(app, ["issue", "stop", "175"]).exit_code == 0
    assert captured_argv == [["gh", "board", "stop", "175"]]


_BOARD_VERBS = {
    "verbs": {
        "start": ["gh", "board", "start", "{id}"],
        "stop": ["gh", "board", "stop", "{id}"],
        "view": ["gh", "issue", "view", "{id}"],
    }
}


def test_start_takes_the_issue_key_off_the_branch(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks call `wfctl issue start` bare, so the key has to come from here.

    Deriving it in the hook instead means a regex in a committed `.workmux.yaml`,
    and the key shape belongs to the tracker — a hardcoded `[0-9]+` is right for
    GitHub and wrong for every repo whose keys are not numbers.
    """
    repo_root = repo_of(agent_dir)
    # `captured_argv` patches subprocess.run for the whole module, so a real
    # `git checkout` here would be swallowed by the same fake.
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "71-slug")
    _configure_tracker(repo_root, "hub", _BOARD_VERBS)
    result = runner.invoke(app, ["issue", "start"])
    assert result.exit_code == 0
    assert captured_argv == [["gh", "board", "start", "71"]]


def test_start_on_a_branch_with_no_issue_key_reports_and_does_nothing(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worktree made outside the naming rule has no issue to report about.

    Dispatching anyway sends the literal "unknown" to the backend, which reaches
    the board as an API error from a `workmux add` — a red line during worktree
    creation, for a worktree that was never going to be on the board.
    """
    repo_root = repo_of(agent_dir)
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "spike-no-key")
    _configure_tracker(repo_root, "hub", _BOARD_VERBS)
    result = runner.invoke(app, ["issue", "start"])
    assert result.exit_code == 0
    assert "No issue key in branch" in result.output
    assert captured_argv == []


def test_view_does_not_default_its_id_to_the_branch(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only `start`/`stop` default. A verb a person types means what they typed.

    `close` sharing the default would close the branch's issue on a bare
    `wfctl issue close`, which is the reason the set is a list and not "any verb
    taking {id}".
    """
    repo_root = repo_of(agent_dir)
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "71-slug")
    _configure_tracker(repo_root, "hub", _BOARD_VERBS)
    result = runner.invoke(app, ["issue", "view"])
    assert result.exit_code == 1
    assert "requires --id" in result.output
    assert captured_argv == []


def _stub_gh(tmp_path: Path, state: str, current: str) -> Path:
    """A `gh` that answers the query with one row and records the mutation.

    The row is emitted with the same unit separator the script splits on, so an
    empty `current` reaches the parse as an empty field rather than a missing
    one — which is the shape a tab folded away.
    """
    calls = tmp_path / "calls"
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'case "$*" in\n'
        '  *"repo view"*) echo "owner repo" ;;\n'
        '  *mutation*) : ;;\n'
        f'  *) printf "{state}\\x1f{current}\\x1fPVTI_item\\x1fPVT_proj'
        '\\x1fPVTSSF_field\\x1fopt123\\n" ;;\n'
        'esac\n'
    )
    fake_gh.chmod(0o755)
    return calls


def _run_board_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                      *args: str) -> list[str]:
    """Run the shipped script against the stub; return the mutation calls."""
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    script = _tracker.builtin_backend_dir() / "github-board.sh"
    result = subprocess.run(
        ["bash", str(script), *args], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    calls = tmp_path / "calls"
    return [ln for ln in calls.read_text().splitlines() if "mutation" in ln]


@pytest.mark.parametrize("state,current,guard,writes", [
    ("OPEN", "Todo", (), True),
    ("OPEN", "", (), True),
    ("OPEN", "Code Review", (), True),
    ("CLOSED", "Done", (), False),
    ("CLOSED", "In Progress", ("--only-from", "In Progress"), False),
    ("OPEN", "In Progress", ("--only-from", "In Progress"), True),
    ("OPEN", "Code Review", ("--only-from", "In Progress"), False),
    ("OPEN", "", ("--only-from", "In Progress"), False),
])
def test_board_script_write_preconditions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    state: str, current: str, guard: tuple, writes: bool
) -> None:
    """One table for every precondition on the write, rather than one per verb.

    The rows without a guard are `start`, the rows with one are `stop`. Reviewers
    found the same structural weakness three times from different angles — the
    script fetches an issue's state and its current column, and each verb was
    consulting whichever half its own flag named. `stop` ignoring the column let
    it drag a card out of `Code Review`; `start` ignoring the state let a
    worktree for a closed issue move its card out of `Done`, which `stop` then
    declined to undo because the issue was closed.

    Both are gone because the closed rule stopped being a caller's flag. Keeping
    the whole table in one place is what makes the next one visible as a missing
    row rather than as a fourth report.
    """
    _stub_gh(tmp_path, state, current)
    mutation = _run_board_script(
        tmp_path, monkeypatch, "175", "In Progress" if not guard else "Todo", *guard
    )
    assert bool(mutation) is writes


def test_board_script_survives_an_item_whose_status_is_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An item on the board with no `Status` value must still be movable.

    That row comes back with an empty second field, and it is the population the
    script exists to move: 21 items on this project were in exactly that state
    before the board was reconciled by hand. Parsed on a tab — IFS whitespace,
    which bash folds a run of into one separator — the empty field vanishes and
    every id shifts one place left, so the mutation is sent an option id where a
    project id belongs. GitHub answers `Could not resolve to a node with the
    global id`, the hook swallows it, and the item silently does not move.

    The stub stands in for `gh` so the row can be forced; what is pinned is that
    each id arrives in the argument named for it.
    """
    calls = tmp_path / "calls"
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'case "$*" in\n'
        '  *"repo view"*) echo "owner repo" ;;\n'
        '  *mutation*) : ;;\n'
        # state, an unset column, then the four ids.
        '  *) printf "OPEN\\x1f\\x1fPVTI_item\\x1fPVT_proj\\x1fPVTSSF_field\\x1fopt123\\n" ;;\n'
        'esac\n'
    )
    fake_gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    script = _tracker.builtin_backend_dir() / "github-board.sh"
    result = subprocess.run(
        ["bash", str(script), "175", "In Progress"], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr

    mutation = [ln for ln in calls.read_text().splitlines() if "mutation" in ln]
    assert len(mutation) == 1, calls.read_text()
    assert "project=PVT_proj" in mutation[0]
    assert "item=PVTI_item" in mutation[0]
    assert "field=PVTSSF_field" in mutation[0]
    assert "option=opt123" in mutation[0]


@pytest.mark.parametrize("config", [
    Path(__file__).resolve().parent.parent / ".workmux.yaml",
    Path(_tracker.__file__).parents[1] / "agents" / "configs" / "workmux" / ".workmux.yaml",
])
def test_board_hooks_cannot_gate_a_worktree(config: Path) -> None:
    """Every `issue start`/`stop` hook swallows its own failure.

    The rule is written in both files as prose, and prose is what a later edit
    reformats away. `workmux add` is how every worktree in this repo is created,
    including for work answering to no issue and on a machine with no network,
    and `pre_remove` failing is documented to abort a removal outright — so a
    hook that can exit non-zero is one that strands a worktree.

    Both copies, because the template is seeded once into other repos and never
    revisited: a rule that holds here and not there reaches every repo seeded
    afterwards and none of the ones seeded before.
    """
    # Comment lines are skipped, and the rationale above each hook names the
    # command it explains — so a scan that keeps them counts prose as a hook.
    hooks = [
        line for line in config.read_text().splitlines()
        if not line.lstrip().startswith("#")
        and ("wfctl issue start" in line or "wfctl issue stop" in line)
    ]
    assert len(hooks) == 2, f"expected a start and a stop hook, got {hooks}"
    for line in hooks:
        assert line.rstrip().endswith("|| true"), line


def test_install_custom_tracker_warns_when_config_absent(
    bundle: Path, agent_dir: Path
) -> None:
    repo_root = repo_of(agent_dir)
    _add_runtime(bundle)
    result = runner.invoke(
        app, ["install-skills", "--tracker", "jira"]
    )
    assert result.exit_code == 0
    assert "no .agents/trackers/jira.json found" in result.output
    manifest = json.loads((repo_root / ".wf-skills-manifest.json").read_text())
    assert manifest["tracker"] == "jira"


def test_branch_issue_parser_default_is_numeric(agent_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no tracker, _resolve_context extracts a numeric key; slug is optional."""
    from wfctl.cli import _resolve_context
    for branch, want in [("251-slug", "251"), ("251", "251"), ("251_slug", "251"),
                         ("PROJ-123-slug", "unknown"), ("no-issue", "unknown")]:
        monkeypatch.setenv("WFCTL_BRANCH", branch)
        assert _resolve_context()[3] == want


def test_branch_issue_parser_uses_configured_key_pattern(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tracker's key_pattern lets _resolve_context read non-numeric keys."""
    from wfctl.cli import _resolve_context
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "jira", {"key_pattern": r"[A-Z]+-\d+", "verbs": {}})
    for branch, want in [("PROJ-123-slug", "PROJ-123"), ("ENG-42-x", "ENG-42"),
                         ("251-slug", "unknown")]:
        monkeypatch.setenv("WFCTL_BRANCH", branch)
        assert _resolve_context()[3] == want



_CALL = "===CALL==="
_URL = "https://github.com/owner/repo/issues/1"


def _stub_gh_for_create(
    tmp_path: Path, *, boards: dict[str, int] | None = None,
    create_rc: int = 0, repo_rc: int = 0, list_rc: int = 0, add_rc: int = 0,
) -> Path:
    """A `gh` that records argv one token per line and answers the three calls.

    Tokens are recorded one per line rather than as `"$*"` because what these
    tests are about is which argument a value arrived in — whether `--project`
    reached `gh` as its own argument, whether the board number went to
    `item-add`'s positional — and a joined string cannot tell any of that apart
    from a title that happens to contain the same word.

    `boards` is the owner's projects as title -> number; the stub answers the
    lookup by matching `$WFCTL_BOARD` against it, which is the selection the
    script is responsible for. It does not run the jq program — that is gh's,
    executed by gh's own embedded gojq, and reproducing it here would have
    bought fidelity this cannot have while adding `jq` as the one binary the
    suite needs that `uv run` does not install.

    The `*_rc` knobs fail one call each, which is the axis every test below
    varies.
    """
    if boards is None:
        boards = {"repo": 7}
    # One `case` arm per board title, which is what the script's jq program
    # selects on. `printf` with no match prints nothing, which is what
    # `first(...)` over an empty result does.
    lookup = "".join(
        f'    {shlex.quote(title)}) echo "{number}" ;;\n'
        for title, number in boards.items()
    )
    calls = tmp_path / "calls"
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "{_CALL}" >> "{calls}"\n'
        f'printf "%s\\n" "$@" >> "{calls}"\n'
        'case "$1 $2" in\n'
        f'  "issue create") echo "{_URL}"; exit {create_rc} ;;\n'
        f'  "repo view") echo "owner repo"; exit {repo_rc} ;;\n'
        '  "project list")\n'
        '    case "${WFCTL_BOARD-}" in\n'
        f'{lookup}'
        '    esac\n'
        f'    exit {list_rc} ;;\n'
        f'  "project item-add") exit {add_rc} ;;\n'
        '  *) exit 9 ;;\n'
        'esac\n'
    )
    fake_gh.chmod(0o755)
    return calls


def _run_create_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str
) -> subprocess.CompletedProcess:
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    script = _tracker.builtin_backend_dir() / "github-issue-create.sh"
    return subprocess.run(
        ["bash", str(script), *args], capture_output=True, text=True
    )


def _recorded(calls: Path) -> list[list[str]]:
    blocks = calls.read_text().split(f"{_CALL}\n")
    return [b.splitlines() for b in blocks if b.strip()]


@pytest.mark.parametrize("kwargs,args,rc,attempted,note", [
    ({}, ("a title", "a body"), 0, True, "✓"),
    ({}, ("a title", "a body", "repo"), 0, True, "✓"),
    ({"boards": {}}, ("a title", "a body"), 0, False, "no project titled 'repo'"),
    ({"repo_rc": 1}, ("a title", "a body"), 1, False, "could not read this repository"),
    ({"list_rc": 1}, ("a title", "a body"), 1, False, "could not read owner's projects"),
    ({"add_rc": 1}, ("a title", "a body"), 1, True, "could not add"),
])
def test_create_script_files_the_issue_before_anything_about_a_board_can_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    kwargs: dict, args: tuple, rc: int, attempted: bool, note: str,
) -> None:
    """One table for every way the board half can end, and one invariant across it.

    The invariant is the issue: filed in every row, and its URL on stdout before
    any board call is made. `gh issue create --project` cannot hold that — it
    adds the item after the create mutation, so a board that resolves and then
    refuses leaves the issue filed with its URL never printed and the command
    exiting non-zero. An agent reading that as "nothing happened" refiles, and
    the repository gains a duplicate plus an orphan off the board: #232 caused by
    the fix for #232.

    The rows that end non-zero are the second half of the same point. A board
    that was *named* and could not be confirmed is a step observably unfinished,
    which is the asymmetry #232 measured; only a board that demonstrably does not
    exist is an ordinary outcome, because that is what every repository without
    one looks like.
    """
    calls = _stub_gh_for_create(tmp_path, **kwargs)
    result = _run_create_script(tmp_path, monkeypatch, *args)

    assert result.returncode == rc, result.stderr
    recorded = _recorded(calls)
    assert [c[:2] for c in recorded][0] == ["issue", "create"]
    assert result.stdout.splitlines()[0] == _URL
    assert any(c[:2] == ["project", "item-add"] for c in recorded) is attempted
    assert note in (result.stdout + result.stderr)


def test_create_script_defaults_the_board_to_the_repository_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shipped config names no board, so the default cannot be a literal.

    A literal would name *this* project inside every repository that installs the
    backend, and the lookup is owner-scoped — so a sibling repository under the
    same owner would silently file its issues onto this board rather than none.
    The stub's repo is `repo` and its board is titled `repo`; nothing in the argv
    says so.
    """
    calls = _stub_gh_for_create(tmp_path)
    result = _run_create_script(tmp_path, monkeypatch, "a title", "a body")
    assert result.returncode == 0, result.stderr
    add = [c for c in _recorded(calls) if c[:2] == ["project", "item-add"]][0]
    assert add[2] == "7"
    assert add[add.index("--url") + 1] == _URL


def test_create_script_treats_a_lookup_that_prints_nothing_as_no_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty answer must not reach `item-add` as a project number.

    `first(...)` over no match prints nothing, and so would a `--format json`
    shape that moved under us. Guarded on the value being numeric rather than
    non-empty, because the failure of the looser guard is a call to `item-add`
    with an empty positional — an API error where the honest answer was "this
    repository has no board".
    """
    calls = _stub_gh_for_create(tmp_path, boards={})
    result = _run_create_script(tmp_path, monkeypatch, "a title", "a body")
    assert result.returncode == 0, result.stderr
    assert not [c for c in _recorded(calls) if c[:2] == ["project", "item-add"]]


def test_create_script_files_nothing_further_when_the_filing_itself_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No issue means no board call — the one failure that is not a board failure."""
    calls = _stub_gh_for_create(tmp_path, create_rc=1)
    result = _run_create_script(tmp_path, monkeypatch, "a title", "a body")
    assert result.returncode == 1
    assert [c[:2] for c in _recorded(calls)] == [["issue", "create"]]


def test_create_script_passes_a_title_to_gh_inert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An issue title is free text an agent wrote, and it reaches `gh` as argv.

    The board script guards a key it can validate; a title has no shape to
    check, so the only thing standing between `$(...)` in a title and a shell is
    that nothing here builds a command string. This is the canary for that —
    delete the quoting and it fires.
    """
    calls = _stub_gh_for_create(tmp_path)
    canary = tmp_path / "pwned"
    title = f"$(touch {canary}) `touch {canary}`"
    result = _run_create_script(tmp_path, monkeypatch, title, "a body")
    assert result.returncode == 0, result.stderr
    assert not canary.exists()
    created = [c for c in _recorded(calls) if c[:2] == ["issue", "create"]][0]
    assert created[created.index("--title") + 1] == title


def test_every_shipped_tracker_script_is_named_by_a_verb() -> None:
    """The config is the only thing that makes a shipped script reachable.

    `test_shipped_github_config_is_valid_and_its_argv_paths_exist` checks the
    other direction — that a path named by a verb exists — and passes just as
    well when `create` is reverted to a bare `gh issue create`, which un-fixes
    #232 while leaving the whole suite green. Checked against the scripts in
    the backend's folder so that shipping a script no verb invokes is the same
    failure as invoking a script nothing ships. Both sections count, since
    `branch` invokes its script from `changes`.
    """
    backend = _tracker.builtin_backend_dir()
    assert (backend / "github.json").is_file(), backend
    config = json.loads((backend / "github.json").read_text())
    named = {
        tok for section in ("verbs", "changes")
        for argv in config.get(section, {}).values() for tok in argv
    }
    shipped = sorted(p.name for p in backend.glob("*.sh"))
    assert shipped, backend
    missing = [f for f in shipped if f"{{backend_dir}}/{f}" not in named]
    assert missing == []


# --- fields (read_fields) ---

_FIELDS_CONFIG = {
    "verbs": {
        "list": ["gh", "issue", "list"],
        "fields": ["gh", "issue", "view", "{id}", "--json", "labels"],
    },
    "changes": {
        "list": ["gh", "pr", "list"],
        "fields": ["gh", "pr", "view", "{id}", "--json", "labels"],
    },
}


def _stub_run(monkeypatch: pytest.MonkeyPatch, *, stdout: str = "", code: int = 0,
              raises: BaseException | None = None) -> None:
    """Answer the one subprocess call `read_fields` makes."""
    def fake_run(argv, **kwargs):
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="boom")

    stub_commands(monkeypatch, fake_run)


def test_fields_is_a_verb_both_sections_accept(agent_dir: Path) -> None:
    """A backend cannot declare `fields` unless the contract allows it there.

    Both tables gain it, not one: a check that reads a change's attributes has
    nothing to compare them against unless the issue side answers too.
    """
    assert _tracker.validate_config(_FIELDS_CONFIG) == []


def test_check_is_never_a_backend_verb(agent_dir: Path) -> None:
    """`wfctl change check` is wfctl's verb, and stays wfctl's.

    Nothing new enforces this — `ALLOWED_CHANGES` already rejects what it does
    not name. Pinned because the command reads as a dispatched verb from the
    outside, so a later reader could reasonably add it to the table.
    """
    errs = _tracker.validate_config(
        {"verbs": {"list": ["gh"]}, "changes": {"check": ["gh", "pr", "view"]}}
    )
    assert any("check" in e for e in errs)


def test_read_fields_parses_the_payload(agent_dir: Path, monkeypatch) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _FIELDS_CONFIG)
    _stub_run(monkeypatch, stdout='{"labels":["P1"],"milestone":null}')
    payload, detail = _tracker.read_fields(repo_of(agent_dir), "changes", "301")
    assert payload == {"labels": ["P1"], "milestone": None}
    assert detail is None


def test_read_fields_separates_nobody_asked_from_no_answer(agent_dir: Path, monkeypatch) -> None:
    """The distinction a caller must not collapse.

    A backend that declines `fields` is a repo that opted out and is fine; a
    backend whose call failed decides the run. Collapsing them reports a silence
    as a pass, which is the failure the whole feature exists to prevent.
    """
    _configure_tracker(repo_of(agent_dir), "jira", {"verbs": {"list": ["j", "ls"]}})
    payload, detail = _tracker.read_fields(repo_of(agent_dir), "verbs", "7")
    assert (payload, detail) == (None, None)

    _configure_tracker(repo_of(agent_dir), "hub", _FIELDS_CONFIG)
    _stub_run(monkeypatch, code=1)
    payload, detail = _tracker.read_fields(repo_of(agent_dir), "verbs", "7")
    assert payload is None and detail == "boom"


def test_read_fields_reports_a_timeout_as_a_detail(agent_dir: Path, monkeypatch) -> None:
    """Bounded because a skill invokes this with nobody watching."""
    _configure_tracker(repo_of(agent_dir), "hub", _FIELDS_CONFIG)
    _stub_run(monkeypatch, raises=subprocess.TimeoutExpired(["gh"], 15))
    payload, detail = _tracker.read_fields(repo_of(agent_dir), "changes", "301")
    assert payload is None and detail is not None


def test_read_fields_rejects_output_that_is_not_a_json_object(
    agent_dir: Path, monkeypatch
) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _FIELDS_CONFIG)
    for stdout in ("not json at all", "[1, 2]"):
        _stub_run(monkeypatch, stdout=stdout)
        payload, detail = _tracker.read_fields(repo_of(agent_dir), "changes", "301")
        assert payload is None and detail is not None


def test_read_fields_names_the_key_whose_value_was_not_flattened(
    agent_dir: Path, monkeypatch
) -> None:
    """The misconfiguration that would otherwise surface as a comparison bug.

    `gh --json` returns a label as an object. A config that forgot to flatten it
    hands wfctl something it cannot compare without knowing that `name` is the
    part that matters — so the reader is sent to the config, by key name, rather
    than to a traceback out of a comparison that names nothing.
    """
    _configure_tracker(repo_of(agent_dir), "hub", _FIELDS_CONFIG)
    _stub_run(monkeypatch, stdout='{"labels":[{"name":"P1","color":"red"}]}')
    payload, detail = _tracker.read_fields(repo_of(agent_dir), "changes", "301")
    assert payload is None
    assert detail is not None and "labels" in detail


# --- state (read_state) ---

_STATE_CONFIG = {
    "verbs": {
        "list": ["gh", "issue", "list"],
        "state": ["bash", ".agents/trackers/github-issue-state.sh", "{id}"],
    },
}


def test_state_is_a_verb_that_takes_only_an_id(agent_dir: Path) -> None:
    """`wfctl start` asks it with an issue key and nothing else to substitute."""
    assert _tracker.validate_config(_STATE_CONFIG) == []
    errs = _tracker.validate_config(
        {"verbs": {"state": ["gh", "issue", "view", "{id}", "--body", "{body}"]}}
    )
    assert any("state" in e and "body" in e for e in errs)


@pytest.mark.parametrize("word", ["open", "closed", "missing"])
def test_read_state_returns_each_word_of_the_contract(
    agent_dir: Path, monkeypatch, word: str
) -> None:
    _configure_tracker(repo_of(agent_dir), "hub", _STATE_CONFIG)
    _stub_run(monkeypatch, stdout=f"{word}\n")
    assert _tracker.read_state(repo_of(agent_dir), "497") == (word, None)


def test_read_state_separates_a_declined_verb_from_no_answer(
    agent_dir: Path, monkeypatch
) -> None:
    """A backend without `state` gets the key check only; a failed call warns.

    Collapsing the two would either warn on every run in a repository whose
    tracker cannot answer, or read a dead connection as a tracker that opted out.
    """
    _configure_tracker(repo_of(agent_dir), "jira", {"verbs": {"list": ["j", "ls"]}})
    assert _tracker.read_state(repo_of(agent_dir), "7") == (None, None)

    _configure_tracker(repo_of(agent_dir), "hub", _STATE_CONFIG)
    _stub_run(monkeypatch, code=1)
    assert _tracker.read_state(repo_of(agent_dir), "7") == (None, "boom")


def test_read_state_reports_a_timeout_as_no_answer(agent_dir: Path, monkeypatch) -> None:
    """A tracker that never answers must not hold `wfctl start` open."""
    _configure_tracker(repo_of(agent_dir), "hub", _STATE_CONFIG)
    _stub_run(monkeypatch, raises=subprocess.TimeoutExpired(["gh"], 15))
    state, detail = _tracker.read_state(repo_of(agent_dir), "497")
    assert state is None and detail is not None


@pytest.mark.parametrize("stdout", ["OPEN", "", "open\nclosed", '{"state":"open"}'])
def test_read_state_reads_output_outside_the_contract_as_no_answer(
    agent_dir: Path, monkeypatch, stdout: str
) -> None:
    """A backend bug warns rather than refusing a session on an open issue.

    `OPEN` is what `gh issue view --json state` prints, and is the likeliest
    thing a hand-written config returns by mistake.
    """
    _configure_tracker(repo_of(agent_dir), "hub", _STATE_CONFIG)
    _stub_run(monkeypatch, stdout=stdout)
    state, detail = _tracker.read_state(repo_of(agent_dir), "497")
    assert state is None
    assert detail is not None and "state" in detail


# --- github-issue-state.sh ---


def _run_state_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stdout: str = "",
    stderr: str = "", rc: int = 0, repo_stdout: str = "true\n", repo_rc: int = 0,
) -> subprocess.CompletedProcess:
    """Run the shipped script against a `gh` that answers once, as told.

    The stub does not run the jq program; that is gh's, and the mapping it does
    (a `pull_request` key reads as missing) is pinned by research against the
    live API. What is under test is the script's own half: passing an answer
    through, and telling a missing issue from a failed request by stderr alone.

    On a 404/410 the script asks a second question, of the repository rather
    than the issue, so the stub branches on which one it was asked.
    `repo_stdout`/`repo_rc` answer that second call; their defaults ("the
    repository is visible and has issues on") are what every test before that
    check existed already assumed, so a test that never touches them is
    unaffected by it.
    """
    calls = tmp_path / "calls"
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" >> "{calls}"\n'
        'if [[ "$*" == *"issues/497"* ]]; then\n'
        f"  printf %s {shlex.quote(stdout)}\n"
        f"  printf %s {shlex.quote(stderr)} >&2\n"
        f"  exit {rc}\n"
        "else\n"
        f"  printf %s {shlex.quote(repo_stdout)}\n"
        f"  exit {repo_rc}\n"
        "fi\n"
    )
    fake_gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    script = _tracker.builtin_backend_dir() / "github-issue-state.sh"
    return subprocess.run(["bash", str(script), "497"], capture_output=True, text=True)


@pytest.mark.parametrize("word", ["open", "closed", "missing"])
def test_state_script_passes_the_answer_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    result = _run_state_script(tmp_path, monkeypatch, stdout=f"{word}\n")
    assert (result.returncode, result.stdout) == (0, f"{word}\n")
    assert "repos/{owner}/{repo}/issues/497" in (tmp_path / "calls").read_text()


@pytest.mark.parametrize("status", ["404", "410"])
def test_state_script_reads_not_found_as_missing_and_drops_the_error_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """`gh api` prints the JSON error body on stdout as well as the status on stderr.

    Measured against #99999: stdout carried `{"message":"Not Found",…}` and
    stderr `gh: Not Found (HTTP 404)`. Passing stdout through would hand
    `read_state` a JSON object instead of a word. 410 is a deleted issue.
    """
    body = '{"message":"Not Found","status":"%s"}' % status
    result = _run_state_script(
        tmp_path, monkeypatch, stdout=body, stderr=f"gh: Not Found (HTTP {status})\n", rc=1,
    )
    assert (result.returncode, result.stdout) == (0, "missing\n")


@pytest.mark.parametrize("status", ["404", "410"])
def test_state_script_does_not_report_missing_when_the_repository_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """GitHub answers 404 for the wrong `gh auth` account or a fine-grained token
    never granted this repo, and the issues endpoint cannot be told apart from
    an issue that genuinely does not exist by its status code alone. Read as
    `missing` outright, either would refuse every worktree on this repository,
    open issues included — the mistake the script's own header says it must
    never make. So a 404/410 is confirmed against the repository itself first;
    a repository the token cannot even read fails that confirmation too."""
    body = '{"message":"Not Found","status":"%s"}' % status
    result = _run_state_script(
        tmp_path, monkeypatch, stdout=body, stderr=f"gh: Not Found (HTTP {status})\n", rc=1,
        repo_rc=1,
    )
    assert result.returncode == 1
    assert result.stdout == ""


def test_state_script_does_not_report_missing_when_issues_are_turned_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository with issues disabled answers 410 on every issue number,
    which would otherwise read as every one of them having been deleted."""
    body = '{"message":"Not Found","status":"410"}'
    result = _run_state_script(
        tmp_path, monkeypatch, stdout=body, stderr="gh: Not Found (HTTP 410)\n", rc=1,
        repo_stdout="false\n",
    )
    assert result.returncode == 1
    assert result.stdout == ""


def test_state_script_reports_a_failed_request_as_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dead connection exits 1 from `gh` exactly as a missing issue does.

    Only the error text separates them, which is why this verb is a script. A
    false `missing` would refuse a session on an issue that is open; a non-zero
    exit only warns.
    """
    result = _run_state_script(
        tmp_path, monkeypatch,
        stderr="Post \"https://api.github.com/graphql\": dial tcp: connection refused\n", rc=1,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "connection refused" in result.stderr


def test_parent_and_branch_are_contract_verbs_with_their_placeholders(agent_dir: Path) -> None:
    """The session report reads an issue's parent and a branch's open change.

    Both are optional verbs, so a backend that declares them must validate, and
    one with neither must still pass `tracker-check`. A placeholder outside each
    verb's set is still a finding, which is what keeps `{branch}` out of `parent`.
    """
    ok = {
        "verbs": {"view": ["true", "{id}"], "parent": ["true", "{id}"]},
        "changes": {"branch": ["true", "{branch}"]},
    }
    assert _tracker.validate_config(ok) == []
    assert _tracker.validate_config({"verbs": {"view": ["true", "{id}"]}}) == []
    bad = {"verbs": {"parent": ["true", "{branch}"]}, "changes": {"branch": ["true", "{id}"]}}
    errs = _tracker.validate_config(bad)
    assert any("'parent'" in e and "branch" in e for e in errs), errs
    assert any("'branch'" in e and "id" in e for e in errs), errs


def test_read_text_substitutes_every_param_into_the_argv(
    agent_dir: Path, captured_argv: list
) -> None:
    """`branch` takes a branch name, not an id, so the reader takes a params map
    rather than the single `item_id` the older reading verbs were built around."""
    root = repo_of(agent_dir)
    _configure_tracker(root, "fake", {
        "verbs": {"view": ["true"]},
        "changes": {"branch": ["echo", "--head", "{branch}"]},
    })
    _tracker.read_text(root, "changes", "branch", {"branch": "432-x"})
    assert captured_argv == [["echo", "--head", "432-x"]]


def test_scaffold_skill_documents_every_change_verb_the_contract_allows() -> None:
    """The `changes` section has its own verb set, and a verb added there and
    not to the skill is one no hand-authored backend will declare — `branch`
    arrived that way, with nothing checking the second map."""
    skill = (
        Path(_tracker.__file__).parents[1]
        / "agents" / "skills" / "scaffold-tracker" / "SKILL.md"
    ).read_text()
    missing = [verb for verb in _tracker.ALLOWED_CHANGES if f"`{verb}`" not in skill]
    assert missing == [], f"scaffold-tracker documents no change verb {missing}"


# --- search (#1057) ---

_SEARCH = ["fake-search", "{query}", "--limit", "{limit}"]


def _search_backend(
    monkeypatch: pytest.MonkeyPatch, stdout: str = "", code: int = 0,
    raises: Exception | None = None,
) -> list:
    """Stand in for the backend a `search` template runs, and record each argv.

    A fake `subprocess.run` rather than a script, so a timeout is raised rather
    than waited for: the real one is 15 seconds.
    """
    calls: list = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="boom\n")

    stub_commands(monkeypatch, fake_run)
    return calls


def _search_config(**extra: object) -> dict:
    return {"verbs": {**_GITHUB_VERBS["verbs"], "search": _SEARCH}, **extra}


def test_tracker_check_accepts_a_search_with_its_query_and_limit() -> None:
    assert _tracker.validate_config(_search_config()) == []
    with_me = {"verbs": {"search": [*_SEARCH, "--author", "{me}"]}, "identity": "@me"}
    assert _tracker.validate_config(with_me) == []


def test_tracker_check_refuses_a_search_using_another_verbs_placeholder() -> None:
    """`{id}` belongs to `view`. A search template using it can only be a
    copy-paste slip, and the search would then run with no words at all."""
    errs = _tracker.validate_config({"verbs": {"search": ["fake-search", "{id}", "{query}"]}})
    assert any("'search'" in e and "'id'" in e for e in errs), errs


def test_tracker_check_refuses_a_search_without_its_query() -> None:
    """A template without `{query}` returns issues unrelated to the words, and
    the agent would read them as matches (research R3)."""
    errs = _tracker.validate_config({"verbs": {"search": ["fake-search", "--limit", "{limit}"]}})
    assert any("'search'" in e and "query" in e and "missing" in e for e in errs), errs


def test_search_hands_the_backend_the_words_and_a_limit_of_ten(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    calls = _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search", "budget cents"])
    assert result.exit_code == 0, result.output
    assert calls == [["fake-search", "budget cents", "--limit", "10"]]


def test_search_hands_the_backend_the_limit_it_was_given(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    calls = _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search", "budget cents", "--limit", "25"])
    assert result.exit_code == 0, result.output
    assert calls == [["fake-search", "budget cents", "--limit", "25"]]


def test_search_sends_words_on_several_lines_as_one_line(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The GitHub script reads only the first line of its words, and a `search:`
    line holding a newline is no longer the last line the skill reads."""
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    calls = _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search", "budget\n  cents", "--limit", "25"])
    assert result.exit_code == 0, result.output
    assert calls == [["fake-search", "budget cents", "--limit", "25"]]
    assert result.output.splitlines()[-1] == 'search: none for "budget cents"'


@pytest.mark.parametrize("limit", ["0", "-1", "ten", "²"])
def test_search_refuses_a_limit_that_is_not_a_positive_whole_number(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, limit: str,
) -> None:
    """FR-002: refused before anything runs, so a typo never reaches the
    tracker as a search for zero results that then reads as `none`. `²` passes
    `str.isdigit` and fails `int`, so it once ended in a traceback."""
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    calls = _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search", "budget cents", "--limit", limit])
    assert result.exit_code == 2, result.output
    assert "✗ --limit must be a whole number of 1 or more" in result.output
    assert calls == []


def test_search_returns_every_line_the_backend_printed_as_matches(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    _search_backend(monkeypatch, stdout="#127 closed Budget cents\n\n#131 open Rounding\n")
    result = _tracker.search(repo_of(agent_dir), "budget cents", 10)
    assert result.code == "matches"
    assert result.lines == ("#127 closed Budget cents", "#131 open Rounding")


@pytest.mark.parametrize("stdout", ["", "\n  \n"])
def test_search_reports_none_only_when_the_backend_printed_nothing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, stdout: str,
) -> None:
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    _search_backend(monkeypatch, stdout=stdout)
    result = _tracker.search(repo_of(agent_dir), "budget cents", 10)
    assert result.code == "none"
    assert result.lines == ()


def test_search_whose_matches_fill_the_limit_is_incomplete(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full page says more matches may exist, so it must not read as the
    whole answer (failure family P3)."""
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    _search_backend(monkeypatch, stdout="".join(f"#{n} open t{n}\n" for n in range(1, 4)))
    result = _tracker.search(repo_of(agent_dir), "budget cents", 3)
    assert result.code == "incomplete"
    assert len(result.lines) == 3


def test_search_keeps_only_the_limit_when_the_backend_ignores_it(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A template may leave `{limit}` out, and its backend then prints as many
    as it likes. wfctl keeps the first `limit` lines (research R3, rule 5)."""
    _configure_tracker(repo_of(agent_dir), "fake", {"verbs": {"search": ["fake-search", "{query}"]}})
    _search_backend(monkeypatch, stdout="".join(f"#{n} open t{n}\n" for n in range(1, 6)))
    result = _tracker.search(repo_of(agent_dir), "budget cents", 2)
    assert result.code == "incomplete"
    assert result.lines == ("#1 open t1", "#2 open t2")


def test_search_whose_backend_exits_3_is_incomplete_with_what_it_printed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    _search_backend(monkeypatch, stdout="#127 closed Budget cents\n", code=3)
    result = _tracker.search(repo_of(agent_dir), "budget cents", 10)
    assert result.code == "incomplete"
    assert result.lines == ("#127 closed Budget cents",)


_UNRUN = [
    ("no-tracker", None, {}),
    ("unsupported", _GITHUB_VERBS, {}),
    ("bad-config", {"verbs": {"search": 3}}, {}),
    ("bad-config", {"verbs": {"search": ["fake-search", "--limit", "{limit}"]}}, {}),
    ("failed", _search_config(), {"code": 1}),
    ("timeout", _search_config(), {"raises": subprocess.TimeoutExpired(["fake-search"], 15)}),
    # A backend command that isn't installed raises before it runs.
    ("failed", _search_config(), {"raises": FileNotFoundError("fake-search")}),
]


@pytest.mark.parametrize(("code", "config", "backend"), _UNRUN)
def test_a_search_that_could_not_run_never_reads_as_no_match(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
    code: str, config: dict | None, backend: dict,
) -> None:
    """Failure family P2: silence reads as success. A search that didn't run
    reported as "found nothing" is the false proof of no duplicate that the
    record `backend-tracker-searches-issues` exists to rule out."""
    if config is not None:
        _configure_tracker(repo_of(agent_dir), "fake", config)
    _search_backend(monkeypatch, **backend)
    assert _tracker.search(repo_of(agent_dir), "budget cents", 10).code == code
    result = runner.invoke(app, ["issue", "search", "budget cents"])
    assert "no match" not in result.output
    assert "search: none" not in result.output
    assert result.output.strip().splitlines()[-1].startswith(f"search: {code}")


_LAST_LINES = [
    ({"stdout": "#1 open a\n#2 open b\n"}, 'search: matches (2) for "budget cents"', 0),
    ({"stdout": ""}, 'search: none for "budget cents"', 0),
    ({"stdout": "#1 open a\n", "code": 3}, 'search: incomplete (1 shown) for "budget cents"', 0),
    ({"code": 1}, "search: failed — boom", 1),
    ({"raises": subprocess.TimeoutExpired(["x"], 15)},
     "search: timeout — the backend gave no answer in 15 seconds", 1),
]


@pytest.mark.parametrize(("backend", "last", "exit_code"), _LAST_LINES)
def test_the_search_command_ends_on_one_line_naming_its_outcome(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
    backend: dict, last: str, exit_code: int,
) -> None:
    """An agent reads the last line, so the outcome sits in one fixed place
    whatever the backend printed, and the exit status separates "searched"
    from "couldn't search" (contracts/cli.md)."""
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    _search_backend(monkeypatch, **backend)
    result = runner.invoke(app, ["issue", "search", "budget cents"])
    assert result.exit_code == exit_code, result.output
    assert result.output.strip().splitlines()[-1] == last


def test_a_search_with_no_tracker_ends_on_its_own_line(agent_dir: Path) -> None:
    result = runner.invoke(app, ["issue", "search", "budget cents"])
    assert result.exit_code == 1
    assert result.output.strip().splitlines()[-1] == (
        "search: no-tracker — this repository has no tracker configured"
    )


def test_an_unsupported_search_on_a_tracker_wfctl_doesnt_ship_names_scaffold_tracker(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`install-skills --tracker jira` has no jira config to install, so it
    would leave the verb missing. A hand-authored backend gets its search
    verb from `/scaffold-tracker`."""
    _configure_tracker(repo_of(agent_dir), "jira", _GITHUB_VERBS)
    calls = _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search", "budget cents"])
    assert result.exit_code == 1
    assert result.output.strip().splitlines()[-1] == (
        "search: unsupported — tracker 'jira' has no search verb; "
        "add one with /scaffold-tracker"
    )
    assert calls == []


def test_a_bad_search_config_names_tracker_check(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_tracker(repo_of(agent_dir), "jira", {"verbs": {"search": 3}})
    _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search", "budget cents"])
    assert result.exit_code == 1
    last = result.output.strip().splitlines()[-1]
    assert last.startswith("search: bad-config — ")
    assert last.endswith("; run wfctl tracker-check jira")


def test_a_search_with_no_words_is_a_usage_error_that_runs_nothing(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_tracker(repo_of(agent_dir), "fake", _search_config())
    calls = _search_backend(monkeypatch)
    result = runner.invoke(app, ["issue", "search"])
    assert result.exit_code == 2
    assert "✗ 'search' needs the words to search for" in result.output
    assert calls == []


def test_a_parent_backend_that_exits_3_still_reads_as_failed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exit 3 means partial results for `search` only. The session report's
    tracker lines keep reading any non-zero exit as `failed`, so splitting
    `run_verb` for search changes nothing for them (research R3)."""
    _configure_tracker(repo_of(agent_dir), "fake", {"verbs": {"parent": ["fake-parent", "{id}"]}})
    _search_backend(monkeypatch, stdout="#900 Epic\n", code=3)
    assert _tracker.read_text(repo_of(agent_dir), "verbs", "parent", {"id": "1"}) == (None, "failed")


def test_the_shipped_github_search_names_a_script_that_ships_beside_it() -> None:
    """The verb and the script it names have to ship together. A config naming
    a script the package leaves out passes `tracker-check` and fails every
    search on a missing file."""
    backend = _tracker.builtin_backend_dir()
    config = json.loads((backend / "github.json").read_text())
    assert config["verbs"].get("search") == [
        "bash", "{backend_dir}/github-issue-search.sh", "{query}", "{limit}",
    ]
    assert (backend / "github-issue-search.sh").is_file()


def test_scaffold_skills_search_example_names_a_script_wfctl_can_run() -> None:
    """Code run 005, c1, c2 and c3. The Jira example's argv started with a
    bare script name, which `subprocess.run` looks up on PATH only, so a
    backend copied from it failed every search."""
    skill = (
        Path(_tracker.__file__).parents[1]
        / "agents" / "skills" / "scaffold-tracker" / "SKILL.md"
    ).read_text()
    assert '["jira-issue-search.sh"' not in skill
    assert '["bash", "{backend_dir}/jira-issue-search.sh", "{query}", "{limit}"]' in skill


def test_scaffold_skill_gives_search_its_placeholders_and_the_exit_3_rule() -> None:
    """A backend author copies the table row. A row without `{limit}` gives a
    backend that can't say a page was cut off, and one without the exit 3 rule
    gives one whose partial results read as complete."""
    skill = (
        Path(_tracker.__file__).parents[1]
        / "agents" / "skills" / "scaffold-tracker" / "SKILL.md"
    ).read_text()
    row = next((line for line in skill.splitlines() if line.startswith("| `search`")), "")
    assert "`{query}`" in row
    assert "`{limit}`" in row
    assert "exit 3" in row.lower()

# --- the built-in GitHub backend (#266) ---

_BUILTIN_STUB = {
    "key_pattern": r"\d{1,6}",
    "verbs": {
        "view": ["gh", "issue", "view", "{id}"],
        "start": ["bash", "{backend_dir}/github-board.sh", "{id}", "In Progress"],
    },
}


def test_a_github_repo_with_no_trackers_folder_runs_the_built_in_backend(
    agent_dir: Path, captured_argv: list, monkeypatch: pytest.MonkeyPatch,
    stub_github_backend,
) -> None:
    """Before #266, a repository on `github` ran whatever `.agents/trackers/`
    held, so deleting the folder, or never refreshing it, left every verb
    skipped or stale. The backend now comes from wfctl's package, and the key
    pattern comes from the same place, so dispatch and branch parsing agree."""
    repo_root = repo_of(agent_dir)
    folder = stub_github_backend(_BUILTIN_STUB)
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "github"}))
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "71-slug")

    result = runner.invoke(app, ["issue", "start"])

    assert result.exit_code == 0, result.output
    assert captured_argv == [["bash", f"{folder}/github-board.sh", "71", "In Progress"]]
    assert _tracker.load_key_pattern(repo_root) == r"\d{1,6}"


def test_a_repos_own_github_json_is_never_read(
    agent_dir: Path, captured_argv: list, stub_github_backend,
) -> None:
    """A copy left in the repository must not stand in for the built-in backend,
    or an old copy goes on running after the upgrade that was meant to fix it."""
    repo_root = repo_of(agent_dir)
    stub_github_backend(_BUILTIN_STUB)
    _configure_tracker(repo_root, "github", {"verbs": {"view": ["false"]}})

    result = runner.invoke(app, ["issue", "view", "5"])

    assert result.exit_code == 0, result.output
    assert captured_argv == [["gh", "issue", "view", "5"]]


def test_backend_dir_names_a_custom_backends_own_folder(
    agent_dir: Path, captured_argv: list,
) -> None:
    """A custom backend keeps scripts beside its config. `{backend_dir}` names
    that folder as an absolute path, so the verb still runs from the repository
    root, where `gh` and its kin find the repository."""
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", {"verbs": {"view": ["bash", "{backend_dir}/x.sh", "{id}"]}})

    result = runner.invoke(app, ["issue", "view", "5"])

    assert result.exit_code == 0, result.output
    assert captured_argv == [["bash", str(repo_root / ".agents" / "trackers" / "x.sh"), "5"]]


def test_a_caller_cannot_replace_backend_dir(agent_dir: Path, captured_argv: list) -> None:
    """A caller's `{me}` wins over the config's identity, which is harmless.
    A caller's `backend_dir` winning would run a script from anywhere, so the
    backend's own folder is filled last."""
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", {"verbs": {"view": ["bash", "{backend_dir}/x.sh", "{id}"]}})

    code = _tracker.dispatch(
        agent_dir, repo_root, "view", {"id": "5", "backend_dir": "/tmp/evil"},
        wrote=lambda _verb: None,
    )

    assert code == 0
    assert captured_argv == [["bash", str(repo_root / ".agents" / "trackers" / "x.sh"), "5"]]


def test_a_title_spelling_the_placeholder_reaches_the_command_unchanged(
    agent_dir: Path, captured_argv: list,
) -> None:
    """Placeholders are filled in the config's template only. A value that
    spells one, such as an issue titled `{backend_dir}`, is text."""
    repo_root = repo_of(agent_dir)
    _configure_tracker(repo_root, "hub", _GITHUB_VERBS)

    result = runner.invoke(app, ["issue", "create", "--title", "{backend_dir}", "--body", "b"])

    assert result.exit_code == 0, result.output
    assert captured_argv == [["gh", "issue", "create", "--title", "{backend_dir}", "--body", "b"]]


def test_validate_config_accepts_backend_dir_in_any_verb() -> None:
    """`view` takes only `{id}`, and `{backend_dir}` is still valid there, since
    any verb may run a script kept beside its config."""
    config = {"verbs": {"view": ["bash", "{backend_dir}/x.sh", "{id}"]}}
    assert _tracker.validate_config(config) == []


def test_tracker_check_github_validates_the_built_in_copy(agent_dir: Path) -> None:
    """With no `.agents/trackers/`, `tracker-check github` used to report the
    config missing, although every verb runs. It now checks the config that
    runs, and names where it is."""
    repo_root = repo_of(agent_dir)
    assert not (repo_root / ".agents" / "trackers").exists()

    result = runner.invoke(app, ["tracker-check", "github"])

    assert result.exit_code == 0, result.output
    assert "tracker/backends/github/github.json" in result.output.replace("\n", "")


def test_a_board_warning_reaches_the_output_of_wfctl_issue_start(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, stub_github_backend,
) -> None:
    """The board script warns on stdout because `wfctl issue` passes a verb's
    stdout through and shows its stderr only when the verb fails. A warning on
    stderr from a verb that exits 0 would reach nobody."""
    repo_root = repo_of(agent_dir)
    folder = stub_github_backend(_BUILTIN_STUB)
    warning = "⚠ github board: no column \"In Progress\" on project 'wfctl' — 71 left in Backlog."
    (folder / "github-board.sh").write_text(
        f"#!/usr/bin/env bash\ncat <<'EOF'\n{warning}\nEOF\n"
    )
    (repo_root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "github"}))
    monkeypatch.setattr("wfctl.cli.resolve_branch", lambda _: "71-slug")

    result = runner.invoke(app, ["issue", "start"])

    assert result.exit_code == 0, result.output
    assert warning in result.output
