"""A drawing reaches an issue or a PR body, and wfctl says whether it shows (#1090).

The backend uploads the file and rewrites the body's reference, and wfctl
decides whether the drawing shows. It checks the file and the reference before
any upload, and reads the body back after it
(`backend-tracker-attaches-drawings`). Every test here runs the command against
a fake backend that logs each call, since `shown` means something only next to
the calls that produced it.

The fake keeps the item's body in a file, the way a tracker keeps it, so the
read-back sees what the fake's `attach` did to it.
"""
from __future__ import annotations

import json
import shlex
import stat
import sys
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wfctl import tracker
from wfctl.cli import app
from wfctl.tracker import _attach, _tracker

URL = "https://example.test/issues/7"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>\n'
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
GIF = b"GIF89a" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
LIMIT = 10 * 1024 * 1024

# One script plays every verb. Its first argument is the folder it keeps its
# state in: `cfg.json` says how each verb behaves, `log` gets one JSON line per
# call, and `body` holds the item's body as the tracker would.
FAKE = r'''
import json, os, sys, time
from pathlib import Path

state = Path(sys.argv[1])
verb, args = sys.argv[2], sys.argv[3:]
cfg_file = state / "cfg.json"
cfg = json.loads(cfg_file.read_text()) if cfg_file.exists() else {}
mine = cfg.get(verb, {})
entry = [verb, *args]
if verb in ("attach", "pr-attach"):
    body_file = Path(args[1])
    entry.append({"mode": os.stat(body_file).st_mode & 0o777, "path": str(body_file),
                  "body": body_file.read_text()})
with open(state / "log", "a") as log:
    log.write(json.dumps(entry) + "\n")
if mine.get("sleep"):
    time.sleep(mine["sleep"])
body = state / "body"
if verb == "create":
    body.write_text(args[1])
    print(mine.get("out", "https://example.test/issues/7"))
elif verb == "edit":
    if args[1] == "body":
        body.write_text(args[2])
elif verb in ("attach", "pr-attach"):
    text = Path(args[1]).read_text()
    target, _, alt = args[2].partition("#")
    how = mine.get("how", "upload")
    if how in ("upload", "drop-alt"):
        text = text.replace(target, "https://uploads.test/" + os.path.basename(target))
    if how == "drop-alt":
        text = text.replace("![" + alt + "]", "![]")
    if how != "ignore":
        body.write_text(text)
elif verb in ("content", "pr-content"):
    if "out" in mine:
        print(mine["out"])
    else:
        print("A title")
        print()
        print(body.read_text() if body.exists() else "")
if mine.get("stderr"):
    print(mine["stderr"], file=sys.stderr)
sys.exit(mine.get("exit", 0))
'''


@pytest.fixture
def fake(storyctl_dir: types.SimpleNamespace, tmp_path: Path,
         monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """A repository whose tracker is the fake above, run from a work folder.

    `configure` rewrites which verbs the config maps, so a test can take one
    away. By default it maps every verb in both sections.
    """
    monkeypatch.setenv("NO_COLOR", "1")
    state = tmp_path / "fake-state"
    state.mkdir()
    script = tmp_path / "fake.py"
    script.write_text(FAKE)
    root = storyctl_dir.repo_root
    (root / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "fake"}))
    trackers = root / ".agents" / "trackers"
    trackers.mkdir(parents=True, exist_ok=True)

    def run(verb: str, *args: str) -> list[str]:
        return [sys.executable, str(script), str(state), verb, *args]

    full_verbs = {
        "create": run("create", "{title}", "{body}"),
        "edit": run("edit", "{id}", "{field}", "{value}"),
        "attach": run("attach", "{id}", "{body_file}", "{file}#{alt}"),
        "content": run("content", "{id}"),
    }
    full_changes = {
        "attach": run("pr-attach", "{id}", "{body_file}", "{file}#{alt}"),
        "content": run("pr-content", "{id}"),
    }

    def configure(verbs: dict | None = None, changes: dict | None = None,
                  raw: str | None = None) -> None:
        if raw is not None:
            (trackers / "fake.json").write_text(raw)
            return
        config: dict = {"verbs": full_verbs if verbs is None else verbs}
        if changes is None:
            config["changes"] = full_changes
        elif changes:
            config["changes"] = changes
        (trackers / "fake.json").write_text(json.dumps(config))

    def behave(**verbs: dict) -> None:
        (state / "cfg.json").write_text(json.dumps(verbs))

    def calls() -> list[list]:
        log = state / "log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    configure()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return types.SimpleNamespace(
        root=root, agent_dir=storyctl_dir.agent_dir, state=state, work=work,
        configure=configure, behave=behave, calls=calls,
        full_verbs=full_verbs, full_changes=full_changes,
    )


def _drawing(folder: Path, name: str = "drawing.svg", data: bytes = SVG) -> Path:
    path = folder / name
    path.write_bytes(data)
    return path


def _body(folder: Path, text: str, name: str = "body.md") -> Path:
    path = folder / name
    path.write_text(text)
    return path


def _wfctl(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, list(args))
    return result.exit_code, result.output


def _last(output: str) -> str:
    return output.rstrip("\n").splitlines()[-1]


def _retry(output: str) -> list[str]:
    lines = [line for line in output.splitlines() if line.startswith("retry: ")]
    assert len(lines) == 1, output
    return shlex.split(lines[0].removeprefix("retry: "))


def _verbs(fake: types.SimpleNamespace) -> list[str]:
    return [call[0] for call in fake.calls()]


def _actions(agent_dir: Path) -> list[str]:
    log = agent_dir / "events.jsonl"
    if not log.exists():
        return []
    return [
        e["action"] for e in map(json.loads, log.read_text().splitlines())
        if e.get("event") == "notify-action"
    ]


def _create(body_file: Path, drawing: Path | str, alt: str = "Flow") -> tuple[int, str]:
    return _wfctl("issue", "create", "--title", "T", "--body-file", str(body_file),
                  "--attach", str(drawing), "--alt", alt)


# --- the tracker config --------------------------------------------------


def test_the_config_takes_attach_in_both_sections_and_content_for_changes() -> None:
    """A config mapping the new verbs is valid, and `tracker-check` reports one
    that gets them wrong before the first upload fails on it."""
    argv = ["t", "{id}", "{body_file}", "{file}#{alt}"]
    good = {"verbs": {"attach": argv, "content": ["t", "{id}"]},
            "changes": {"attach": argv, "content": ["t", "{id}"]}}
    assert tracker.validate_config(good) == []

    not_a_list = {"verbs": {"attach": "t {id}"}}
    assert any("'attach'" in e and "list of strings" in e
               for e in tracker.validate_config(not_a_list))

    stray = {"verbs": {"attach": [*argv, "{title}"]}}
    assert any("'attach'" in e and "not allowed" in e for e in tracker.validate_config(stray))

    no_alt = {"changes": {"attach": ["t", "{id}", "{body_file}", "{file}"]},
              "verbs": {"list": ["t"]}}
    assert any("'attach'" in e and "missing" in e for e in tracker.validate_config(no_alt))


def test_the_github_backend_maps_attach_for_issues_and_prs_and_reads_a_pr_back() -> None:
    """`gh issue edit` and `gh pr edit` upload the file and rewrite the
    reference. `gh pr view` prints the PR's title, a blank line, and its body,
    which is the shape the read-back splits on."""
    config = json.loads((_tracker.builtin_backend_dir() / "github.json").read_text())
    tail = ["--body-file", "{body_file}", "--attach", "{file}#{alt}"]
    assert config["verbs"].get("attach") == ["gh", "issue", "edit", "{id}", *tail]
    assert config["changes"].get("attach") == ["gh", "pr", "edit", "{id}", *tail]
    assert config["changes"].get("content") == [
        "gh", "pr", "view", "{id}", "--json", "title,body",
        "--jq", '.title + "\\n\\n" + .body',
    ]
    assert tracker.validate_config(config) == []


# --- before anything is filed ---------------------------------------------


def test_a_backend_without_attach_refuses_before_create_runs(fake: types.SimpleNamespace) -> None:
    """If wfctl filed the issue first and then found the backend can't attach,
    the issue would carry a broken image and there'd be nothing to retry."""
    verbs = {k: v for k, v in fake.full_verbs.items() if k != "attach"}
    fake.configure(verbs=verbs)
    body = _body(fake.work, "See ![Flow](drawing.svg)")
    _drawing(fake.work)
    code, out = _create(body, "drawing.svg")
    assert code != 0
    assert _last(out).startswith("attach: unsupported — fake has no 'attach' verb in 'verbs'")
    assert fake.calls() == []


@pytest.mark.parametrize("command", ["create", "issue-attach", "change-attach"])
def test_a_backend_that_cannot_read_the_body_back_is_unsupported(
    fake: types.SimpleNamespace, command: str,
) -> None:
    """The maintainer's answer to E1. Without `content`, wfctl can't tell
    whether the drawing shows, so nothing is filed or uploaded."""
    verbs = {k: v for k, v in fake.full_verbs.items() if k != "content"}
    changes = {"attach": fake.full_changes["attach"]}
    fake.configure(verbs=verbs, changes=changes)
    body = _body(fake.work, "See ![Flow](drawing.svg)")
    _drawing(fake.work)
    if command == "create":
        code, out = _create(body, "drawing.svg")
    else:
        group = "issue" if command == "issue-attach" else "change"
        code, out = _wfctl(group, "attach", "7", "drawing.svg", "--alt", "Flow",
                           "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: unsupported")
    assert "'content'" in _last(out)
    assert fake.calls() == []


def test_no_tracker_and_an_unreadable_config_say_so(fake: types.SimpleNamespace) -> None:
    body = _body(fake.work, "See ![Flow](drawing.svg)")
    _drawing(fake.work)

    fake.configure(raw="{not json")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: bad-config"), out

    fake.configure(verbs={**fake.full_verbs, "attach": "not a list"})
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: bad-config"), out
    assert "Traceback" not in out

    (fake.root / ".wf-skills-manifest.json").write_text("{}")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: no-tracker"), out
    assert fake.calls() == []


INVALID = {
    "missing file": ("gone.svg", "Flow", "See ![Flow](gone.svg)"),
    "not a drawing": ("notes.txt", "Flow", "See ![Flow](notes.txt)"),
    "too big": ("big.svg", "Flow", "See ![Flow](big.svg)"),
    "empty alt": ("drawing.svg", "  ", "See ![Flow](drawing.svg)"),
    "no reference": ("drawing.svg", "Flow", "No drawing referenced here."),
}


def _attach_command(command: str, body: Path, drawing: str, alt: str) -> tuple[int, str]:
    if command == "create":
        return _create(body, drawing, alt)
    if command == "edit":
        return _wfctl("issue", "edit", "7", "--body-file", str(body),
                      "--attach", drawing, "--alt", alt)
    group = "issue" if command == "issue-attach" else "change"
    return _wfctl(group, "attach", "7", drawing, "--alt", alt, "--body-file", str(body))


@pytest.mark.parametrize("command", ["create", "edit", "issue-attach", "change-attach"])
@pytest.mark.parametrize("case", sorted(INVALID))
def test_every_attaching_command_refuses_the_same_bad_drawing_before_any_call(
    fake: types.SimpleNamespace, command: str, case: str,
) -> None:
    """One check runs in front of all four commands, so a file one of them
    refuses can't get through another (failure family P4)."""
    name, alt, text = INVALID[case]
    _drawing(fake.work)
    (fake.work / "notes.txt").write_text("plain text\n")
    _drawing(fake.work, "big.svg", SVG + b" " * LIMIT)
    body = _body(fake.work, text)
    code, out = _attach_command(command, body, name, alt)
    assert code != 0
    assert _last(out).startswith("attach: invalid — "), out
    assert fake.calls() == []


@pytest.mark.parametrize(("name", "data"), [
    ("empty.svg", b""),
    ("text.svg", b"just some words, no markup\n"),
    ("fake.png", SVG),
])
def test_a_file_that_only_looks_like_a_drawing_is_refused(
    fake: types.SimpleNamespace, name: str, data: bytes,
) -> None:
    """The suffix says what the file claims to be, and its first bytes show
    what it is (failure family P3)."""
    _drawing(fake.work, name, data)
    body = _body(fake.work, f"See ![Flow]({name})")
    code, out = _wfctl("issue", "attach", "7", name, "--alt", "Flow", "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: invalid — ")
    assert fake.calls() == []


PASSES = {
    "exactly 10 MB": ("big.svg", SVG + b" " * (LIMIT - len(SVG)), "Flow", "![Flow](big.svg)"),
    "png": ("d.png", PNG, "Flow", "![Flow](d.png)"),
    "gif": ("d.gif", GIF, "Flow", "![Flow](d.gif)"),
    "jpeg": ("d.JPEG", JPEG, "Flow", "![Flow](d.JPEG)"),
    "svg after a comment": ("c.svg", b"<?xml version='1.0'?>\n<!-- made by hand -->\n" + SVG,
                            "Flow", "![Flow](c.svg)"),
    "svg after a doctype": ("d.svg", b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
                            b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n' + SVG,
                            "Flow", "![Flow](d.svg)"),
}

FAILS = {
    "one byte over": ("big.svg", SVG + b" " * (LIMIT - len(SVG) + 1), "Flow", "![Flow](big.svg)"),
    "alt with a newline": ("d.svg", SVG, "Fl\now", "![Flow](d.svg)"),
    "alt with a bracket": ("d.svg", SVG, "Fl]ow", "![Flow](d.svg)"),
    "alt with a hash": ("d.svg", SVG, "Flow #2", "![Flow](d.svg)"),
    "path with a hash": ("d#1.svg", SVG, "Flow", "![Flow](d#1.svg)"),
    "two references": ("d.svg", SVG, "Flow", "![Flow](d.svg) and ![Again](./d.svg)"),
    "only a link": ("d.svg", SVG, "Flow", "[Flow](d.svg)"),
}


@pytest.mark.parametrize("case", sorted(PASSES))
def test_the_drawing_check_lets_these_through(fake: types.SimpleNamespace, case: str) -> None:
    name, data, alt, text = PASSES[case]
    _drawing(fake.work, name, data)
    body = _body(fake.work, text)
    code, out = _wfctl("issue", "attach", "7", name, "--alt", alt, "--body-file", str(body))
    assert (code, _last(out)) == (0, "attach: shown 7"), out


@pytest.mark.parametrize("case", sorted(FAILS))
def test_the_drawing_check_refuses_these(fake: types.SimpleNamespace, case: str) -> None:
    name, data, alt, text = FAILS[case]
    _drawing(fake.work, name, data)
    body = _body(fake.work, text)
    code, out = _wfctl("issue", "attach", "7", name, "--alt", alt, "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: invalid — "), out
    assert fake.calls() == []


def test_a_relative_reference_resolves_against_the_body_files_folder(
    fake: types.SimpleNamespace, tmp_path: Path,
) -> None:
    """The body names the drawing as its author saw it from the body's folder,
    whichever folder the command runs from."""
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    drawing = _drawing(drafts)
    body = _body(drafts, "See ![Flow](./drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", str(drawing), "--alt", "Flow",
                       "--body-file", str(body))
    assert (code, _last(out)) == (0, "attach: shown 7"), out


# --- after the write ------------------------------------------------------


def test_a_shown_drawing_exits_zero(fake: types.SimpleNamespace) -> None:
    _drawing(fake.work)
    body = _body(fake.work, "Intro\n\n![Flow](drawing.svg)\n")
    code, out = _create(body, "drawing.svg")
    assert (code, _last(out)) == (0, f"attach: shown {URL}"), out
    assert "retry:" not in out
    assert "![Flow](https://uploads.test/drawing.svg)" in (fake.state / "body").read_text()


def test_create_hands_its_first_line_to_attach_and_content(fake: types.SimpleNamespace) -> None:
    """research R4. The GitHub script prints the URL first and may print a
    board notice after it, so only the first non-blank line names the issue."""
    fake.behave(create={"out": f"\n{URL}\nadded to board 'wfctl'"})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code == 0, out
    ids = {call[0]: call[1] for call in fake.calls() if call[0] != "create"}
    assert ids == {"attach": URL, "content": URL}


def test_a_failed_attach_after_create_names_the_issue_and_the_retry(
    fake: types.SimpleNamespace,
) -> None:
    fake.behave(attach={"exit": 1, "stderr": "upload refused\nmore detail"})
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code != 0
    assert _last(out) == f"attach: failed {URL} — upload refused"
    assert _retry(out) == ["wfctl", "issue", "attach", URL, str(drawing), "--alt", "Flow",
                           "--body-file", str(body)]


def test_a_create_that_fails_after_printing_an_id_attaches_nothing(
    fake: types.SimpleNamespace,
) -> None:
    """research R9. The GitHub script files the issue and then can fail on the
    board, so a non-zero exit after a first line may still mean an issue."""
    fake.behave(create={"exit": 1, "stderr": "could not add to board"})
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code != 0
    assert _verbs(fake) == ["create"]
    assert _last(out).startswith(f"attach: failed {URL} — ")
    assert "may have been filed" in _last(out)
    assert _retry(out)[3:5] == [URL, str(drawing)]


@pytest.mark.parametrize("target", ["./drawing.svg", "drawing.svg", "ABSOLUTE"])
def test_a_body_that_still_points_at_the_local_file_is_not_shown(
    fake: types.SimpleNamespace, target: str,
) -> None:
    """The backend exited 0, and the body still names the file on disk, which
    renders as a broken image. The check catches each way of writing the path
    (failure family P1)."""
    drawing = _drawing(fake.work)
    if target == "ABSOLUTE":
        target = str(drawing)
    fake.behave(attach={"how": "ignore"}, content={"out": f"T\n\n![Flow]({target})"})
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: not-shown 7 — "), out
    assert _retry(out)[3] == "7"


def test_a_body_that_lost_the_alt_text_is_not_shown(fake: types.SimpleNamespace) -> None:
    fake.behave(attach={"how": "drop-alt"})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: not-shown 7 — "), out


def test_a_url_that_merely_ends_in_the_file_name_is_shown(fake: types.SimpleNamespace) -> None:
    fake.behave(content={"out": "T\n\n![Flow](https://uploads.test/a/drawing.svg)"})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert (code, _last(out)) == (0, "attach: shown 7"), out


@pytest.mark.parametrize(("behaviour", "code"), [
    ({"attach": {"sleep": 3}}, "timeout"),
    ({"content": {"exit": 1, "stderr": "no such issue"}}, "failed"),
    ({"content": {"sleep": 3}}, "timeout"),
])
def test_after_create_a_slow_or_failed_upload_or_read_back_names_the_issue(
    fake: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
    behaviour: dict, code: str,
) -> None:
    monkeypatch.setattr(_attach, "_ATTACH_TIMEOUT", 1)
    monkeypatch.setattr(_tracker, "READ_TIMEOUT", 1)
    fake.behave(**behaviour)
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    exit_code, out = _create(body, "drawing.svg")
    assert exit_code != 0
    assert _last(out).startswith(f"attach: {code} {URL}"), out
    assert _retry(out)[3] == URL


def test_the_retry_line_survives_quotes_and_spaces(fake: types.SimpleNamespace) -> None:
    fake.behave(attach={"exit": 1})
    drawing = _drawing(fake.work, "my drawing.svg")
    alt = "Bob's \"flow\" chart"
    body = _body(fake.work, f"![{alt}](<my drawing.svg>)")
    code, out = _create(body, "my drawing.svg", alt)
    assert code != 0, out
    retry = _retry(out)
    assert retry[4:7] == [str(drawing), "--alt", alt]


def test_the_retry_line_carries_absolute_paths_and_only_a_given_body_file(
    fake: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake.behave(attach={"exit": 1})
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    drawing = _drawing(drafts)
    body = _body(drafts, "![Flow](drawing.svg)")
    monkeypatch.chdir(tmp_path)
    code, out = _wfctl("issue", "attach", "7", "drafts/drawing.svg", "--alt", "Flow",
                       "--body-file", "drafts/body.md")
    assert code != 0, out
    assert _retry(out) == ["wfctl", "issue", "attach", "7", str(drawing), "--alt", "Flow",
                           "--body-file", str(body)]

    (fake.state / "body").write_text("![Flow](drafts/drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drafts/drawing.svg", "--alt", "Flow")
    assert code != 0, out
    assert _retry(out) == ["wfctl", "issue", "attach", "7", str(drawing), "--alt", "Flow"]


@pytest.mark.parametrize("outcome", ["shown", "failed", "timeout"])
def test_the_temporary_body_is_private_and_removed(
    fake: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    """A draft body can hold a finding nobody has filed yet, and other users
    can read the system temp folder (research R11)."""
    monkeypatch.setattr(_attach, "_ATTACH_TIMEOUT", 1)
    fake.behave(attach={"shown": {}, "failed": {"exit": 1}, "timeout": {"sleep": 3}}[outcome])
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert _last(out).startswith(f"attach: {outcome}"), out
    sent = next(call[-1] for call in fake.calls() if call[0] == "attach")
    assert sent["mode"] == stat.S_IRUSR | stat.S_IWUSR
    assert not Path(sent["path"]).exists()


def test_a_security_finding_with_a_drawing_is_held_before_any_call(
    fake: types.SimpleNamespace,
) -> None:
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, _out = _wfctl("issue", "create", "--security", "--title", "T", "--body-file",
                        str(body), "--attach", "drawing.svg", "--alt", "Flow")
    assert code == 1
    assert fake.calls() == []


# --- existing issues and PRs ----------------------------------------------


def test_edit_with_a_drawing_writes_the_body_then_attaches_to_the_same_issue(
    fake: types.SimpleNamespace,
) -> None:
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "edit", "12", "--body-file", str(body),
                       "--attach", "drawing.svg", "--alt", "Flow")
    assert (code, _last(out)) == (0, "attach: shown 12"), out
    assert [(c[0], c[1]) for c in fake.calls()] == [
        ("edit", "12"), ("attach", "12"), ("content", "12"),
    ]


def test_a_failed_attach_after_edit_names_the_issue_and_the_retry(
    fake: types.SimpleNamespace,
) -> None:
    """PR-028. The lines match the ones after `create`, so the agent reads one
    shape whichever command wrote the body."""
    fake.behave(attach={"exit": 1, "stderr": "upload refused"})
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "edit", "12", "--body-file", str(body),
                       "--attach", "drawing.svg", "--alt", "Flow")
    assert code != 0
    assert _last(out) == "attach: failed 12 — upload refused"
    assert _retry(out) == ["wfctl", "issue", "attach", "12", str(drawing), "--alt", "Flow",
                           "--body-file", str(body)]


def test_attach_on_an_existing_issue_writes_nothing_before_the_upload(
    fake: types.SimpleNamespace,
) -> None:
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "31", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert (code, _last(out)) == (0, "attach: shown 31"), out
    assert [(c[0], c[1]) for c in fake.calls()] == [("attach", "31"), ("content", "31")]


def test_attach_without_a_body_file_sends_the_current_body_without_its_title(
    fake: types.SimpleNamespace,
) -> None:
    """research R8. `content` prints the title first, and an attach that sent
    all of its output would write the title into the body."""
    _drawing(fake.work)
    (fake.state / "body").write_text("Some words.\n\n![Flow](drawing.svg)\n")
    code, out = _wfctl("issue", "attach", "31", "drawing.svg", "--alt", "Flow")
    assert (code, _last(out)) == (0, "attach: shown 31"), out
    assert [c[0] for c in fake.calls()] == ["content", "attach", "content"]
    sent = next(call[-1] for call in fake.calls() if call[0] == "attach")["body"]
    assert "A title" not in sent
    assert sent.startswith("Some words.")


def test_content_with_no_blank_line_uploads_nothing(fake: types.SimpleNamespace) -> None:
    fake.behave(content={"out": "Only a title"})
    _drawing(fake.work)
    code, out = _wfctl("issue", "attach", "31", "drawing.svg", "--alt", "Flow")
    assert code != 0
    assert _last(out) == "attach: failed 31 — content printed no body"
    assert "attach" not in _verbs(fake)


def test_change_attach_runs_the_pr_verbs(fake: types.SimpleNamespace) -> None:
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("change", "attach", "88", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert (code, _last(out)) == (0, "attach: shown 88"), out
    assert _verbs(fake) == ["pr-attach", "pr-content"]


def test_change_attach_is_unsupported_where_only_issues_map_it(
    fake: types.SimpleNamespace,
) -> None:
    fake.configure(changes={})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("change", "attach", "88", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: unsupported — fake has no 'attach' verb in 'changes'")
    assert fake.calls() == []


def test_the_retry_after_a_failed_change_attach_names_change_attach(
    fake: types.SimpleNamespace,
) -> None:
    fake.behave(**{"pr-attach": {"exit": 1}})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("change", "attach", "88", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _retry(out)[:4] == ["wfctl", "change", "attach", "88"]


# --- what gets recorded ---------------------------------------------------


def test_a_shown_drawing_is_recorded_as_an_attach_and_any_other_upload_as_unconfirmed(
    fake: types.SimpleNamespace,
) -> None:
    """Security review, run 002 (s3). An upload that fails or doesn't show can
    still have rewritten the body, and every write wfctl makes is logged. Only
    a shown drawing is logged as the attach, since that entry counts as the
    attach done and can lift a hold on the step."""
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    _create(body, "drawing.svg")
    _wfctl("change", "attach", "88", "drawing.svg", "--alt", "Flow", "--body-file", str(body))
    assert _actions(fake.agent_dir) == ["issue-create", "issue-attach", "change-attach"]

    fake.behave(attach={"exit": 1})
    _create(body, "drawing.svg")
    assert _actions(fake.agent_dir)[3:] == ["issue-create", "issue-attach-unconfirmed"]

    fake.behave(**{"pr-attach": {"how": "keep"}})
    _wfctl("change", "attach", "88", "drawing.svg", "--alt", "Flow", "--body-file", str(body))
    assert _actions(fake.agent_dir)[5:] == ["change-attach-unconfirmed"]


def test_an_upload_that_never_started_records_nothing(fake: types.SimpleNamespace) -> None:
    """Nothing reached the tracker, so there is no write to log."""
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    attach = list(fake.full_verbs["attach"])
    attach[0] = "/no/such/program"
    fake.configure(verbs={**fake.full_verbs, "attach": attach})
    _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow", "--body-file", str(body))
    assert _actions(fake.agent_dir) == []


# --- usage ----------------------------------------------------------------


def test_create_and_edit_read_the_body_from_a_file(fake: types.SimpleNamespace) -> None:
    body = _body(fake.work, "A body with `backticks` and $(no expansion)")
    assert _wfctl("issue", "create", "--title", "T", "--body-file", str(body))[0] == 0
    assert _wfctl("issue", "edit", "4", "--body-file", str(body))[0] == 0
    assert [c[2] if c[0] == "create" else c[3] for c in fake.calls()] == [
        body.read_text(), body.read_text(),
    ]


@pytest.mark.parametrize("args", [
    ["issue", "create", "--title", "T", "--body", "b", "--attach", "drawing.svg"],
    ["issue", "create", "--title", "T", "--body", "b", "--alt", "Flow"],
    ["issue", "create", "--title", "T", "--body", "b", "--body-file", "body.md"],
    ["issue", "edit", "4", "--title", "T", "--attach", "drawing.svg", "--alt", "Flow"],
    ["issue", "attach", "4", "drawing.svg"],
    ["issue", "attach", "4", "--alt", "Flow"],
    ["issue", "comment", "4", "--body", "b", "--attach", "drawing.svg", "--alt", "Flow"],
])
def test_a_usage_error_exits_2_and_calls_nothing(
    fake: types.SimpleNamespace, args: list[str],
) -> None:
    _drawing(fake.work)
    _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl(*args)
    assert code == 2, out
    assert fake.calls() == []


@pytest.mark.parametrize("outcome", [
    "invalid", "unsupported", "no-tracker", "bad-config", "failed", "timeout", "not-shown",
])
def test_every_outcome_but_shown_exits_non_zero(
    fake: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    """An agent that reads only the exit status must never treat a drawing
    nobody can see as done (FR-009)."""
    monkeypatch.setattr(_attach, "_ATTACH_TIMEOUT", 1)
    _drawing(fake.work)
    text = "![Flow](drawing.svg)" if outcome != "invalid" else "no reference"
    body = _body(fake.work, text)
    if outcome == "unsupported":
        fake.configure(verbs={k: v for k, v in fake.full_verbs.items() if k != "attach"})
    elif outcome == "no-tracker":
        (fake.root / ".wf-skills-manifest.json").write_text("{}")
    elif outcome == "bad-config":
        fake.configure(raw="[]")
    elif outcome == "failed":
        fake.behave(attach={"exit": 1})
    elif outcome == "timeout":
        fake.behave(attach={"sleep": 3})
    elif outcome == "not-shown":
        fake.behave(attach={"how": "ignore"})
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert _last(out).startswith(f"attach: {outcome}"), out
    assert code == 1


# --- supplemental cases from the gap analysis -----------------------------


def test_a_failed_edit_uploads_nothing_and_names_the_retry(fake: types.SimpleNamespace) -> None:
    """If `edit` fails, the body may not hold the reference yet, so the retry
    runs the edit again with the upload."""
    fake.behave(edit={"exit": 1, "stderr": "edit refused"})
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "edit", "12", "--body-file", str(body),
                       "--attach", "drawing.svg", "--alt", "Flow")
    assert code != 0
    assert _verbs(fake) == ["edit"]
    assert _last(out) == "attach: failed 12 — 'edit' exited 1"
    retry = _retry(out)
    assert retry[2:4] == ["edit", "12"] and str(drawing) in retry, retry


def test_a_create_that_fails_silently_reports_nothing_to_retry(
    fake: types.SimpleNamespace,
) -> None:
    """With no first line there's no issue to name, so the command exits with
    `create`'s own status, as a plain `create` does."""
    fake.behave(create={"out": "", "exit": 3})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code == 3
    assert "retry:" not in out
    assert _verbs(fake) == ["create"]


def test_a_create_that_prints_no_reference_has_nothing_to_attach_to(
    fake: types.SimpleNamespace,
) -> None:
    fake.behave(create={"out": ""})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code != 0
    assert _last(out).startswith("attach: failed — 'create' printed no issue reference")
    assert _verbs(fake) == ["create"]


@pytest.mark.parametrize("args", [
    ["issue", "create", "--title", "T", "--body-file", "missing.md"],
    ["issue", "comment", "4", "--body-file", "body.md"],
    ["issue", "attach", "4", "drawing.svg", "--alt", "Flow", "--body", "b"],
    ["issue", "view", "4", "drawing.svg"],
])
def test_more_usage_errors_exit_2_and_call_nothing(
    fake: types.SimpleNamespace, args: list[str],
) -> None:
    _drawing(fake.work)
    _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl(*args)
    assert code == 2, out
    assert fake.calls() == []


def test_without_a_body_file_a_missing_content_verb_stops_before_the_read(
    fake: types.SimpleNamespace,
) -> None:
    fake.configure(verbs={k: v for k, v in fake.full_verbs.items() if k != "content"})
    _drawing(fake.work)
    code, out = _wfctl("issue", "attach", "31", "drawing.svg", "--alt", "Flow")
    assert code != 0
    assert _last(out).startswith("attach: unsupported")
    assert fake.calls() == []


def test_without_a_body_file_a_body_missing_the_reference_uploads_nothing(
    fake: types.SimpleNamespace,
) -> None:
    _drawing(fake.work)
    (fake.state / "body").write_text("No drawing here.\n")
    code, out = _wfctl("issue", "attach", "31", "drawing.svg", "--alt", "Flow")
    assert code != 0
    assert _last(out).startswith("attach: invalid — ")
    assert _verbs(fake) == ["content"]


def test_a_backend_that_cannot_start_is_a_failed_attach(fake: types.SimpleNamespace) -> None:
    fake.configure(verbs={**fake.full_verbs, "attach": ["/nonexistent/uploader", "{id}",
                                                         "{body_file}", "{file}#{alt}"]})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: failed 7 — ")


def test_a_body_that_still_holds_the_absolute_path_as_text_is_not_shown(
    fake: types.SimpleNamespace,
) -> None:
    """A tracker that turned the image into a plain link still points readers
    at a file on the agent's disk."""
    drawing = _drawing(fake.work)
    fake.behave(attach={"how": "ignore"},
                content={"out": f"T\n\n![Flow](https://u.test/x.svg) see [file]({drawing})"})
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert code != 0
    assert _last(out).startswith("attach: not-shown 7 — "), out


def test_the_body_sent_names_no_folder_of_the_users(fake: types.SimpleNamespace) -> None:
    """Security review, run 001 (s1, s2). `gh` can update the body even when
    the upload fails, and the body then shows the path it was sent with. A
    path to the user's own folder would publish their username and folder
    layout, so the upload goes from a private temporary copy."""
    fake.behave(attach={"exit": 1})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow", "--body-file", str(body))
    call = next(call for call in fake.calls() if call[0] == "attach")
    uploaded = call[3].partition("#")[0]
    assert str(fake.work) not in call[-1]["body"]
    assert not uploaded.startswith(str(fake.work))
    assert Path(uploaded).name == "drawing.svg"
    assert not Path(uploaded).exists()


def test_the_retry_without_a_body_file_works_after_the_tracker_kept_the_body_sent(
    fake: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review, run 001 (c1, c2, c3). A tracker can write the body and then
    fail the upload, which leaves the body naming wfctl's private copy, a file
    that no longer exists. A retry with no body file reads that body back, so
    it has to recognise the reference by the drawing's name, and it has to do
    that from any folder, since the retry line is meant to run from anywhere."""
    _drawing(fake.work)
    fake.behave(attach={"how": "keep", "exit": 1})
    code, out = _wfctl("issue", "create", "--title", "T", "--body",
                       "See ![Flow](drawing.svg)", "--attach", "drawing.svg", "--alt", "Flow")
    assert code == 1, out
    retry = _retry(out)
    fake.behave()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    code, out = _wfctl(*retry[1:])
    assert _last(out).startswith("attach: shown"), out
    assert code == 0


def test_create_and_edit_send_a_body_that_names_only_the_drawings_file_name(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 001 (c3). `create` and `edit` write the body before the
    upload, and the tracker keeps every version of it. A reference written as
    an absolute path would publish the user's folders even when the upload
    then succeeds, so the body those two send names the file alone."""
    drawing = _drawing(fake.work)
    body = _body(fake.work, f"See ![Flow]({drawing})")
    fake.behave(attach={"how": "ignore"})
    _create(body, drawing)
    _wfctl("issue", "edit", "7", "--body-file", str(body), "--attach", str(drawing),
           "--alt", "Flow")
    sent = [call for call in fake.calls() if call[0] in ("create", "edit")]
    assert len(sent) == 2, fake.calls()
    for call in sent:
        assert str(fake.work) not in call[-1], call
        assert "![Flow](drawing.svg)" in call[-1], call


@pytest.mark.parametrize("alt", ["Flow [draft", "Flow \\"])
def test_alt_text_that_would_break_the_image_is_refused(
    fake: types.SimpleNamespace, alt: str,
) -> None:
    """Code review, run 001 (c1, c2, c3). An unbalanced `[` turns the image
    into a link, and a trailing backslash escapes the `]` that closes the alt
    text. Either way the drawing doesn't render, yet the read-back still found
    the alt text and said `shown`."""
    drawing = _drawing(fake.work)
    body = _body(fake.work, f"![{alt}](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", str(drawing), "--alt", alt,
                       "--body-file", str(body))
    assert _last(out).startswith("attach: invalid"), out
    assert code == 1
    assert fake.calls() == []


def test_a_private_copy_that_cant_be_made_ends_in_failed_not_a_traceback(
    fake: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review, run 001 (c2). The copy goes in the system's temporary
    folder, and a missing or full one raised out of the command with no
    `attach:` line for the agent to read."""
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    monkeypatch.setattr("wfctl.tracker._attach._PRIVATE_ROOT", str(tmp_path / "missing"))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "missing"))
    code, out = _wfctl("issue", "attach", "7", str(drawing), "--alt", "Flow",
                       "--body-file", str(body))
    assert out.strip(), "the command printed nothing, so it raised"
    assert _last(out).startswith("attach: failed 7"), out
    assert code == 1


def test_alt_without_an_attach_names_the_verb_change_has(fake: types.SimpleNamespace) -> None:
    """Code review, run 001 (c1, c3). `wfctl change` has no `--attach`, so
    telling its user that `--attach` and `--alt` go together names an option
    they can't pass."""
    code, out = _wfctl("change", "content", "5", "--alt", "Flow")
    assert code == 2
    assert "attach" in out and "--attach and --alt go together" not in out, out


def test_a_temporary_folder_holding_a_hash_uploads_nothing(
    fake: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review, run 001 (c2). The tracker splits `{file}#{alt}` at the
    first `#`, and the copy's path starts with the system's temporary folder,
    which no earlier check sees."""
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    odd = tmp_path / "tmp#1"
    odd.mkdir()
    monkeypatch.setattr("wfctl.tracker._attach._PRIVATE_ROOT", str(odd))
    code, out = _wfctl("issue", "attach", "7", str(drawing), "--alt", "Flow",
                       "--body-file", str(body))
    assert _last(out).startswith("attach: failed 7"), out
    assert code == 1
    assert "attach" not in _verbs(fake)
    assert list(odd.iterdir()) == []


def test_attach_with_a_body_file_takes_security_and_is_held_like_edit(
    fake: types.SimpleNamespace,
) -> None:
    """Security review, run 002 (s3). `issue attach --body-file` replaces the
    issue's body, the same write `edit --body` makes, so a security finding
    sent through it meets the same trunk check. Refusing the flag outright
    left an agent that marked its finding one way to send it: drop the mark."""
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body), "--security")
    assert code == 1, out
    assert "not attached" in out, out
    assert fake.calls() == []


def test_a_drawing_with_a_space_in_its_name_left_in_the_body_is_not_shown(
    fake: types.SimpleNamespace,
) -> None:
    """Security review, run 002 (s1). The copy wfctl uploads has its spaces
    turned into hyphens, so a body that still names the copy has a file name
    the drawing doesn't, and the read-back reported `shown` for a reference
    that never uploaded."""
    _drawing(fake.work, "my drawing.svg")
    body = _body(fake.work, "![Flow](<my drawing.svg>)")
    fake.behave(attach={"how": "keep"})
    code, out = _wfctl("issue", "attach", "7", "my drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert _last(out).startswith("attach: not-shown 7"), out
    assert code == 1


def test_the_retry_after_a_security_finding_keeps_security(
    fake: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review, run 003 (s1). The skill tells the agent to run the
    `retry:` line, and a retry without `--security` would send the finding
    again with no trunk check. `attach` takes `--security` now, so the retry
    carries it."""
    from wfctl import _review

    monkeypatch.setattr(
        _review, "trunk_security_findings",
        lambda *_a, **_k: _review.TrunkAnswer("on"),
    )
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    fake.behave(attach={"exit": 1})
    code, out = _wfctl("issue", "create", "--security", "--title", "T", "--body-file",
                       str(body), "--attach", "drawing.svg", "--alt", "Flow")
    assert code == 1, out
    assert "--security" in _retry(out), out


def test_the_private_copy_names_no_folder_from_tmpdir(
    fake: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review, run 003 (s2). A tracker can publish the body with the
    copy's path in it, and TMPDIR can sit in the user's home or name their
    session. The copy goes under /tmp, which names neither."""
    home_tmp = tmp_path / "home" / "someone" / "tmp"
    home_tmp.mkdir(parents=True)
    monkeypatch.setattr("tempfile.tempdir", str(home_tmp))
    drawing = _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    _wfctl("issue", "attach", "7", str(drawing), "--alt", "Flow", "--body-file", str(body))
    call = next(call for call in fake.calls() if call[0] == "attach")
    assert call[3].startswith("/tmp/wfctl-attach-"), call


def test_the_retry_without_a_body_file_finds_a_drawing_whose_name_has_a_space(
    fake: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Code review, run 002 (c1, c2). The copy wfctl uploads has a name made
    safe for a Markdown target, and a body the tracker kept after a failed
    upload names that copy. The retry has to match it by the same safe name,
    or a drawing called `my drawing.svg` can never be retried."""
    _drawing(fake.work, "my drawing.svg")
    fake.behave(attach={"how": "keep", "exit": 1})
    code, out = _wfctl("issue", "create", "--title", "T", "--body",
                       "See ![Flow](<my drawing.svg>)", "--attach", "my drawing.svg",
                       "--alt", "Flow")
    assert code == 1, out
    retry = _retry(out)
    fake.behave()
    monkeypatch.chdir(tmp_path)
    code, out = _wfctl(*retry[1:])
    assert _last(out).startswith("attach: shown"), out


def test_a_drawing_whose_name_has_parentheses_left_in_the_body_is_not_shown(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 002 (c3). A bare Markdown target ends at the first
    `)`, so a body naming `flow(1).svg` without `<>` read back as a reference
    to `flow(1`, which matched nothing, and the drawing was reported shown."""
    _drawing(fake.work, "flow(1).svg")
    body = _body(fake.work, "![Flow](<flow(1).svg>)")
    fake.behave(attach={"how": "keep"})
    code, out = _wfctl("issue", "attach", "7", "flow(1).svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert _last(out).startswith("attach: not-shown 7"), out
    assert code == 1


def test_the_retry_after_a_failed_edit_runs_the_edit_again(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 002 (c1, c2, c3). When the edit itself fails, the
    tracker never got the body that references the drawing, so a retry that
    only uploads reads the old body and ends `invalid`. The retry runs the
    edit again with the body file, and it succeeds from there."""
    _drawing(fake.work)
    body = _body(fake.work, "Intro\n\nSee ![Flow](drawing.svg)\n")
    fake.behave(edit={"exit": 1})
    code, out = _wfctl("issue", "edit", "12", "--body-file", str(body),
                       "--attach", "drawing.svg", "--alt", "Flow")
    assert code == 1, out
    retry = _retry(out)
    assert retry[:4] == ["wfctl", "issue", "edit", "12"], retry
    fake.behave()
    code, out = _wfctl(*retry[1:])
    assert _last(out) == "attach: shown 12", out


def test_edit_with_an_inline_body_and_a_drawing_needs_a_body_file(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 003 (c2). A failed edit prints a retry that runs the
    edit again with its body, and an inline body with a line break splits that
    retry across lines no agent can run as one. A body file keeps the retry on
    one line, so `edit --attach` takes the body only that way."""
    _drawing(fake.work)
    code, out = _wfctl("issue", "edit", "12", "--body", "Intro\n\n![Flow](drawing.svg)",
                       "--attach", "drawing.svg", "--alt", "Flow")
    assert code == 2, out
    assert "--body-file" in out, out
    assert fake.calls() == []


def test_a_body_with_another_drawing_of_the_same_name_is_refused(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 003 (c3, c1). The read-back and a retry with no body
    file find the drawing by its name, so a second local image with the same
    name, here in another folder, would read as the drawing left behind, and
    a retry would upload into the wrong one."""
    (fake.work / "before").mkdir()
    (fake.work / "after").mkdir()
    _drawing(fake.work / "before", "flow.svg")
    _drawing(fake.work / "after", "flow.svg")
    body = _body(fake.work, "![Before](before/flow.svg) ![After](after/flow.svg)")
    code, out = _wfctl("issue", "attach", "7", "before/flow.svg", "--alt", "Before",
                       "--body-file", str(body))
    assert _last(out).startswith("attach: invalid"), out
    assert code == 1
    assert fake.calls() == []


def test_an_svg_whose_doctype_declares_entities_is_accepted(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 003 (c1, c2). Illustrator writes a DOCTYPE with its own
    entity list, whose `>` characters ended the DOCTYPE early, so a valid SVG
    was refused as not starting with <svg>."""
    svg = (b'<?xml version="1.0"?>\n<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
           b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd" [\n'
           b'  <!ENTITY ns_svg "http://www.w3.org/2000/svg">\n]>\n' + SVG)
    _drawing(fake.work, data=svg)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert _last(out) == "attach: shown 7", out


def test_a_create_that_prints_no_reference_says_the_issue_may_exist(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 003 (c1). `create` exited 0, so the issue was most
    likely filed even though it printed nothing wfctl can name. Saying only
    that nothing could be attached led the agent to file it again."""
    fake.behave(create={"out": ""})
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code == 1
    assert "may have been filed" in _last(out), out


def test_a_body_read_back_with_bytes_that_arent_utf8_doesnt_crash(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 004 (c1, c3). Reads decode as UTF-8, and a strict
    decode raised on a stray byte after the upload had run, so the agent got
    a traceback with no `attach:` line and nothing was logged."""
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    fake.configure(verbs={**fake.full_verbs, "content": [
        sys.executable, "-c",
        "import sys; sys.stdout.buffer.write(b'T\\n\\nbad \\xff ![Flow](https://u.test/x.svg)\\n')",
    ]})
    code, out = _wfctl("issue", "attach", "7", "drawing.svg", "--alt", "Flow",
                       "--body-file", str(body))
    assert out.strip(), "the command printed nothing, so it raised"
    assert _last(out) == "attach: shown 7", out


def test_create_with_a_drawing_refuses_up_front_when_create_isnt_mapped(
    fake: types.SimpleNamespace,
) -> None:
    """Code review, run 004 (c2). Without a `create` verb nothing runs, yet the
    command said the issue may have been filed."""
    verbs = dict(fake.full_verbs)
    del verbs["create"]
    fake.configure(verbs=verbs)
    _drawing(fake.work)
    body = _body(fake.work, "![Flow](drawing.svg)")
    code, out = _create(body, "drawing.svg")
    assert code == 1, out
    assert "may have been filed" not in out, out
    assert _last(out).startswith("attach: unsupported"), out
    assert fake.calls() == []
