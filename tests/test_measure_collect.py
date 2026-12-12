"""Automatic collection: the label history it reads, and the commands that run it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures.measure import builders as b
from tests.test_review import commit, git, report, review_repo
from wfctl.cli import app
from wfctl.tracker import _tracker

runner = CliRunner()
BRANCH = "637-x"
T = "2026-12-10T{:02d}:00:00Z"
SKIPPED = "⚠ measurement skipped: couldn't read #637's label history"
COMMANDS = ("review check", "end", "pre-open")

_FAKE_GH = r"""#!/usr/bin/env bash
expr=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--jq" ]]; then expr="$2"; shift; fi
  shift
done
[[ "${FAKE_EXIT:-0}" != 0 ]] && exit "$FAKE_EXIT"
printf '%s' "$FAKE_STDOUT" | jq -r "$expr"
"""

_needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq to stand in for gh's --jq")


def _label_events(tmp_path: Path, timeline: list[dict], *, exit: int = 0) -> subprocess.CompletedProcess:
    gh = tmp_path / "gh"
    gh.write_text(_FAKE_GH)
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "FAKE_EXIT": str(exit), "FAKE_STDOUT": json.dumps(timeline)}
    script = _tracker.builtin_backend_dir() / "github-label-events.sh"
    return subprocess.run(["bash", str(script), "1143", "measure"],
                          capture_output=True, text=True, env=env)


def _event(event: str, at: str, label: str = "measure") -> dict:
    return {"event": event, "created_at": at, "label": {"name": label}}


@_needs_jq
def test_label_events_prints_each_change_to_the_named_label_with_its_time(tmp_path: Path) -> None:
    """An interval starts when the label was added, so another label's changes
    and the timeline's other events must not change it."""
    result = _label_events(tmp_path, [
        _event("labeled", "2026-12-10T01:31:55Z"),
        _event("labeled", "2026-12-10T02:00:00Z", label="bug"),
        {"event": "commented", "created_at": "2026-12-10T03:00:00Z"},
        _event("unlabeled", "2026-12-11T09:00:00Z"),
    ])
    assert result.returncode == 0
    assert result.stdout == "labeled\t2026-12-10T01:31:55Z\nunlabeled\t2026-12-11T09:00:00Z\n"


@_needs_jq
def test_label_events_fails_when_the_timeline_cannot_be_read(tmp_path: Path) -> None:
    """Exit 0 with no output means the label was never added, so a failed query
    has to exit non-zero."""
    result = _label_events(tmp_path, [], exit=1)
    assert result.returncode != 0
    assert result.stdout == ""


def test_the_github_backend_declares_label_events() -> None:
    config = json.loads((_tracker.builtin_backend_dir() / "github.json").read_text())
    assert config["verbs"]["label-events"] == [
        "bash", "{backend_dir}/github-label-events.sh", "{id}", "{label}"]
    assert _tracker.validate_config(config) == []


def test_a_label_events_template_without_the_label_is_a_finding() -> None:
    """Without `{label}`, the backend can't tell which label to report, and
    measurement would start at whichever label was added first."""
    errs = _tracker.validate_config({"verbs": {"label-events": ["true", "{id}"]}})
    assert any("['label'] missing" in e for e in errs)


# --- the commands that collect -------------------------------------------------


class Branch:
    def __init__(self, repo: Path, folder: Path, logs: Path, history: Path) -> None:
        self.repo, self.folder, self.logs, self.history = repo, folder, logs, history

    def label(self, *changes: tuple[str, int]) -> None:
        self.history.write_text("".join(f"{event}\t{T.format(hour)}\n" for event, hour in changes))

    def call(self, message_id: str, hour: int, *, output: int = 4) -> None:
        b.write_session(self.logs, message_id,
                        [b.call(T.format(hour), message_id, branch=BRANCH, tokens=(1, 2, 3, output))])

    def backend(self, verbs: dict) -> None:
        folder = self.repo / ".agents" / "trackers"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "fake.json").write_text(json.dumps({"verbs": verbs}))
        (self.repo / ".wf-skills-manifest.json").write_text(json.dumps({"tracker": "fake"}))

    def calls(self) -> set[str]:
        path = self.folder / "measurement-records.jsonl"
        if not path.exists():
            return set()
        rows = [json.loads(line) for line in path.read_text().splitlines()[1:]]
        return {row["id"] for row in rows if row["kind"] == "call"}

    def run(self, command: str) -> tuple[int, str]:
        if command == "review check":
            return self._review_check()
        if command == "end":
            runner.invoke(app, ["start"])
        result = runner.invoke(app, command.split())
        return result.exit_code, result.output

    def _review_check(self) -> tuple[int, str]:
        commit(self.repo, f"change-{len(git(self.repo, 'log', '--oneline').splitlines())}")
        started = runner.invoke(app, ["review", "start", "security"])
        assert started.exit_code == 0, started.output
        lines = started.output.splitlines()
        reports = Path(next(x for x in lines if x.startswith("reports: ")).removeprefix("reports: "))
        head = git(self.repo, "rev-parse", "HEAD")
        for reviewer in ("s1", "s2", "s3"):
            (reports / f"{reviewer}.md").write_text(report(head))
        result = runner.invoke(app, ["review", "check", "security"])
        return result.exit_code, result.output


@pytest.fixture
def branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Branch:
    repo = review_repo(tmp_path, monkeypatch)
    commit(repo, "change")
    specs = tmp_path / "specs"
    (specs / BRANCH).mkdir(parents=True)
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(specs))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(repo)
    (repo / ".git" / "info" / "exclude").write_text(".agents/\n.wf-skills-manifest.json\n")
    logs = b.log_folder(tmp_path / "home" / ".claude" / "projects", repo.resolve())
    logs.mkdir(parents=True)
    found = Branch(repo, specs / BRANCH, logs, tmp_path / "history.tsv")
    found.backend({"label-events": ["sh", "-c", 'cat "$0"', str(found.history), "{id}", "{label}"]})
    found.label(("labeled", 1))
    found.call("m1", 2)
    return found


@pytest.mark.parametrize("command", COMMANDS)
def test_each_command_collects_for_a_labelled_issue_and_says_nothing(command: str, branch: Branch) -> None:
    """C20."""
    _, out = branch.run(command)

    assert branch.calls() == {"m1"}
    assert "measure" not in out


@pytest.mark.parametrize("command", COMMANDS)
def test_nothing_is_collected_for_an_issue_that_never_had_the_label(command: str, branch: Branch) -> None:
    """C19. Measurement is opt-in."""
    branch.label()

    _, out = branch.run(command)

    assert list(branch.folder.glob("measurement*")) == []
    assert "measure" not in out


def test_removing_the_label_stops_collection_and_keeps_what_was_collected(branch: Branch) -> None:
    """C49."""
    branch.run("end")
    before = (branch.folder / "measurement-records.jsonl").read_bytes()
    branch.label(("labeled", 1), ("unlabeled", 3))
    branch.call("m2", 4, output=100)

    for command in COMMANDS:
        branch.run(command)
    assert (branch.folder / "measurement-records.jsonl").read_bytes() == before

    result = runner.invoke(app, ["measure"])
    assert result.exit_code == 0, result.output
    summary = json.loads((branch.folder / "measurement.json").read_text())
    assert (branch.folder / "measurement.md").is_file()
    assert [(i["source"], i["start"], i["end"]) for i in summary["intervals"]] == [
        ("label", T.format(1), T.format(3))]
    assert summary["values"]["tokens.output"]["value"] == 4


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("failure", ["tracker", "no-verb"])
def test_an_unreadable_label_history_skips_the_collection_with_one_warning(
    command: str, failure: str, branch: Branch,
) -> None:
    """C22 and C36. The command's own result has to stay the same."""
    branch.label()
    expected, _ = branch.run(command)
    if failure == "tracker":
        branch.history.unlink()
    else:
        branch.backend({"list": ["true"]})

    code, out = branch.run(command)

    assert code == expected
    assert out.count(SKIPPED) == 1, out
    assert list(branch.folder.glob("measurement*")) == []


@pytest.mark.parametrize("command", COMMANDS)
def test_a_collection_that_cannot_write_warns_once(command: str, branch: Branch) -> None:
    """C22."""
    branch.label()
    expected, _ = branch.run(command)
    branch.label(("labeled", 1))
    (branch.folder / "measurement-records.jsonl").mkdir()

    code, out = branch.run(command)

    assert code == expected
    assert out.count("⚠ measurement skipped") == 1, out


def test_a_collection_commits_and_pushes_nothing_and_calls_no_model(
    branch: Branch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C21. It runs unattended, from the hook that restarts a session too."""
    from wfctl import evidence

    ran: list[list[str]] = []
    popen = subprocess.Popen

    def record(args, *rest, **options):
        ran.append([str(a) for a in args])
        return popen(args, *rest, **options)

    monkeypatch.setattr(subprocess, "Popen", record)

    assert evidence.collect_if_enrolled(branch.repo, BRANCH) is None

    assert branch.calls() == {"m1"}
    assert not [a for a in ran if a[0] in ("claude", "codex")]
    assert not [a for a in ran if a[0] == "git" and {"commit", "push"} & set(a)]


@pytest.mark.parametrize("stored", [True, False], ids=["stored-label", "nothing-stored"])
@pytest.mark.parametrize("failure", ["tracker", "no-verb"])
def test_a_run_by_hand_measures_without_the_label_history(
    failure: str, stored: bool, branch: Branch,
) -> None:
    """C50."""
    if stored:
        assert runner.invoke(app, ["measure"]).exit_code == 0
    if failure == "tracker":
        branch.history.unlink()
    else:
        branch.backend({"list": ["true"]})

    result = runner.invoke(app, ["measure"])

    assert result.exit_code == 0, result.output
    assert result.output.count(
        "⚠ couldn't read #637's label history; using the intervals already stored") == 1
    summary = json.loads((branch.folder / "measurement.json").read_text())
    assert [i["source"] for i in summary["intervals"]] == ["label" if stored else "recovery"]
