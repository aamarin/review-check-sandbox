"""Automatic collection: the label history it reads, and the commands that run it."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures.measure import builders as b
from tests.test_review import commit, git, report, review_repo
from wfctl.cli import app
from wfctl.evidence._measure import _collect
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


def _rows(branch: Branch) -> list[dict]:
    path = branch.folder / "measurement-records.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()[1:]]


def _rewrite(branch: Branch, change) -> None:
    path = branch.folder / "measurement-records.jsonl"
    header, *rows = path.read_text().splitlines()
    path.write_text("".join(line + "\n" for line in [header, *change([json.loads(r) for r in rows])]))


def test_a_label_added_after_a_run_by_hand_limits_what_is_measured(branch: Branch) -> None:
    """The whole branch is measured only while it has never been labelled, as
    the `measure` contract says, so a run by hand before the label doesn't keep
    it measured for good."""
    branch.label()
    assert runner.invoke(app, ["measure"]).exit_code == 0
    branch.label(("labeled", 3))
    branch.call("m2", 4)

    assert runner.invoke(app, ["measure"]).exit_code == 0

    summary = json.loads((branch.folder / "measurement.json").read_text())
    assert [i["source"] for i in summary["intervals"]] == ["label"]
    assert summary["values"]["tokens.output"]["value"] == 4


def test_the_pr_keeps_the_time_it_was_first_seen(branch: Branch, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run after the label comes off would otherwise move the PR outside the
    interval, and `pr_opened` would read unavailable."""
    from wfctl.evidence._measure import _sources
    monkeypatch.setattr(_sources, "read_text", lambda *args: ("#41 title", 0))
    assert runner.invoke(app, ["measure"]).exit_code == 0
    _rewrite(branch, lambda rows: [json.dumps({**r, "ts": T.format(2)} if r["id"] == "pr/41" else r,
                                              sort_keys=True) for r in rows])

    assert runner.invoke(app, ["measure"]).exit_code == 0

    assert [r["ts"] for r in _rows(branch) if r["id"] == "pr/41"] == [T.format(2)]


def test_stored_passes_are_rebuilt_on_each_collection(branch: Branch) -> None:
    """A pass is derived from records that are kept, so a pass an older rule
    inferred is dropped rather than published for good."""
    assert runner.invoke(app, ["measure"]).exit_code == 0
    _rewrite(branch, lambda rows: [json.dumps(r, sort_keys=True) for r in rows] + [json.dumps(
        {"kind": "review-pass", "id": "plan/stale", "ts": T.format(1), "source": "agent", "type": "plan",
         "session": None, "writer": None, "recorded": True, "attribution": "inferred", "verdict": None,
         "reason": None, "from_fixes": None, "inputs": None, "severities": None,
         "method": {"wfctl": None, "bundle": None, "trunk_config": None}})])

    assert runner.invoke(app, ["measure"]).exit_code == 0

    assert [r["id"] for r in _rows(branch) if r["kind"] == "review-pass"] == []


def test_a_label_change_whose_time_isnt_a_time_is_skipped(branch: Branch) -> None:
    """The time is stored and later parsed, so one bad line from a backend
    would otherwise fail every later run, even after the backend is fixed."""
    branch.history.write_text(f"labeled\tyesterday\nlabeled\t{T.format(1)}\n")

    result = runner.invoke(app, ["measure"])

    assert result.exit_code == 0, result.output
    assert [r["start"] for r in _rows(branch) if r["kind"] == "enrollment"] == [T.format(1)]


def test_logs_are_read_from_claude_config_dir_when_it_is_set(
    branch: Branch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code writes its projects folder under `CLAUDE_CONFIG_DIR` when it is set."""
    moved = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved))
    logs = b.log_folder(moved / "projects", branch.repo.resolve())
    logs.mkdir(parents=True)
    b.write_session(logs, "m9", [b.call(T.format(2), "m9", branch=BRANCH)])

    assert runner.invoke(app, ["measure"]).exit_code == 0

    assert branch.calls() == {"m9"}


def test_a_branch_name_git_would_refuse_is_refused(branch: Branch, tmp_path: Path) -> None:
    """The name becomes a folder under the spec root, so `../` would write outside it."""
    result = runner.invoke(app, ["measure", "../outside"])

    assert result.exit_code != 0
    assert not (tmp_path / "outside").exists()
    assert not (tmp_path / "specs" / ".." / "outside").exists()


def test_a_merged_branch_counts_only_its_own_commits(branch: Branch) -> None:
    """After a merge the branch is an ancestor of the trunk, so excluding the
    trunk would exclude everything, and following first parents alone walks
    the trunk's history."""
    from wfctl.evidence._measure import _sources
    own = {git(branch.repo, "rev-parse", "HEAD")}
    git(branch.repo, "checkout", "-q", "main")
    commit(branch.repo, "on-main")
    git(branch.repo, "merge", "-q", "--no-ff", "-m", "merge", BRANCH)

    found = _sources.commit_records(branch.repo, BRANCH, "main")

    assert {r["sha"] for r in found} == own


def test_a_commit_time_is_kept_in_utc(branch: Branch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run times are UTC, and the two are compared, so a commit six hours west
    of UTC would otherwise sort as six hours earlier."""
    from wfctl.evidence._measure import _sources
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-12-10T01:00:00-06:00")
    west = commit(branch.repo, "west")

    found = _sources.commit_records(branch.repo, BRANCH, "main")

    assert [r["ts"] for r in found if r["sha"] == west] == ["2026-12-10T07:00:00Z"]


def test_a_branch_name_git_would_expand_is_refused(branch: Branch) -> None:
    """`check-ref-format --branch` expands `@{-1}` to the branch checked out
    before, so the folder written would belong to another branch."""
    result = runner.invoke(app, ["measure", "@{-1}"])

    assert result.exit_code != 0
    assert "isn't a branch name" in result.output


@pytest.mark.parametrize("name", ["HEAD", "@"])
def test_a_name_git_reads_as_another_ref_is_refused(branch: Branch, name: str) -> None:
    """Each passes the ref format check, and git reads each as the current
    commit, so the folder written would hold another branch's measurement."""
    result = runner.invoke(app, ["measure", name])

    assert result.exit_code != 0
    assert "isn't a branch name" in result.output


def test_a_tag_of_the_same_name_is_not_measured_as_the_branch(branch: Branch) -> None:
    """Git reads a bare name as a tag before a branch, so a tag sharing the
    branch's name would have given the measurement the tag's commits."""
    from wfctl.evidence._measure import _sources
    subprocess.run(["git", "-C", str(branch.repo), "tag", BRANCH, "main"], check=True, capture_output=True)
    own = commit(branch.repo, "own")

    found = _sources.commit_records(branch.repo, BRANCH, "main")

    assert own in {r["sha"] for r in found}


def test_a_tag_named_like_the_branchs_full_ref_is_not_measured_once_the_branch_is_deleted(
        branch: Branch) -> None:
    """`rev-parse` reads `refs/heads/<branch>` as `refs/tags/refs/heads/<branch>`
    when the branch is gone, so a tag of that name was measured in place of
    `origin/<branch>`."""
    from wfctl.evidence._measure import _sources
    own = commit(branch.repo, "own")
    for args in (["update-ref", f"refs/remotes/origin/{BRANCH}", "HEAD"], ["checkout", "-q", "main"],
                 ["branch", "-q", "-D", BRANCH], ["tag", f"refs/heads/{BRANCH}", "main"]):
        subprocess.run(["git", "-C", str(branch.repo), *args], check=True, capture_output=True)

    found = _sources.commit_records(branch.repo, BRANCH, "main")

    assert own in {r["sha"] for r in found}


def test_the_head_is_origins_once_the_local_branch_is_deleted(branch: Branch) -> None:
    """A branch is measured after its worktree is removed, and the local branch
    usually goes with it, so the head comes from `origin/<branch>`."""
    from wfctl.evidence._measure import _sources
    own = commit(branch.repo, "own")
    for args in (["update-ref", f"refs/remotes/origin/{BRANCH}", "HEAD"], ["checkout", "-q", "main"],
                 ["branch", "-q", "-D", BRANCH]):
        subprocess.run(["git", "-C", str(branch.repo), *args], check=True, capture_output=True)

    found = _sources.extraction_record(branch.repo, None, branch=BRANCH, cutoff="2026-12-10T01:00:00Z",
                                       extractor="wfctl", trunk_ref=None)

    assert found["head"] == own


def test_a_commit_id_is_not_measured_as_a_branch(branch: Branch) -> None:
    """A short commit ID passes the ref format check, and git reads it as that commit."""
    from wfctl.evidence._measure import _sources
    sha = commit(branch.repo, "own")

    assert _sources.commit_records(branch.repo, sha[:8], "main") == []


def test_a_name_starting_with_a_dash_is_refused(branch: Branch) -> None:
    """`check-ref-format refs/heads/-x` passes, and `git branch` refuses the name.
    The command line reads `-x` as an option, so the check is called directly."""
    from wfctl.evidence._measure import _collect

    with pytest.raises(ValueError, match="isn't a branch name"):
        _collect.collect(branch.repo, "-x")


def test_the_head_is_the_branchs_not_a_tags_of_the_same_name(branch: Branch) -> None:
    """The head was looked up by the bare name too, which git reads as a tag first."""
    from wfctl.evidence._measure import _sources
    subprocess.run(["git", "-C", str(branch.repo), "tag", BRANCH, "main"], check=True, capture_output=True)
    own = commit(branch.repo, "own")

    found = _sources.extraction_record(branch.repo, None, branch=BRANCH, cutoff="2026-12-10T01:00:00Z",
                                       extractor="wfctl", trunk_ref=None)

    assert found["head"] == own


def test_a_plan_review_section_stays_after_its_scan_is_gone(branch: Branch) -> None:
    """Passes are rebuilt on every collection, so a section that was never kept
    as a record lost its verdict and counts when the scan file went away.

    Two sections, because #1038 compares plan review rounds per branch before
    and after #1039, and a count that kept only the last section would read
    every branch as one round."""
    scan = branch.folder / "scans" / "plan-review.md"
    scan.parent.mkdir(parents=True)
    scan.write_text(
        "## Review 2026-12-10T01:00Z\n\n- Verdict: unsatisfied\n- Open: BLOCKER 1 · MAJOR 3\n\n"
        "## Review 2026-12-10T02:00Z\n\n- Verdict: satisfied\n- Open: BLOCKER 0 · MAJOR 2\n"
    )
    _collect.collect(branch.repo, BRANCH)
    before = [r for r in _collect.collect(branch.repo, BRANCH).summary["reviews"] if r["type"] == "plan"]
    scan.unlink()

    after = [r for r in _collect.collect(branch.repo, BRANCH).summary["reviews"] if r["type"] == "plan"]

    assert [(r["ended"], r["findings"]) for r in after] == [
        ("unsatisfied", {"blocker": 1, "major": 3}),
        ("satisfied", {"blocker": 0, "major": 2}),
    ]
    assert after == before


def test_a_scan_path_that_is_a_pipe_does_not_stall_a_collection(branch: Branch) -> None:
    """Opening a pipe with no writer waits forever, and no error is raised."""
    scan = branch.folder / "scans" / "plan-review.md"
    scan.parent.mkdir(parents=True)
    os.mkfifo(scan)

    def stalled(*_: object) -> None:
        raise AssertionError("the collection waited on the pipe")

    previous = signal.signal(signal.SIGALRM, stalled)
    signal.alarm(20)
    try:
        _collect.collect(branch.repo, BRANCH)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_a_scan_that_cant_be_read_does_not_end_a_collection(branch: Branch) -> None:
    scan = branch.folder / "scans" / "plan-review.md"
    scan.parent.mkdir(parents=True)
    scan.write_text("## Review 2026-12-10T01:00Z\n\n- Verdict: satisfied\n")
    scan.chmod(0)
    try:
        _collect.collect(branch.repo, BRANCH)
    finally:
        scan.chmod(0o644)


def test_an_unknown_trunk_counts_no_commits(branch: Branch) -> None:
    """With no trunk to exclude, the whole history was stored as this branch's
    work, and the records file never drops a record."""
    from wfctl.evidence._measure import _sources

    assert _sources.commit_records(branch.repo, BRANCH, None) == []


@pytest.mark.parametrize("committed", [True, False])
def test_measuring_specs_kept_in_the_repo_leaves_the_tree_clean(
        committed: bool, branch: Branch, monkeypatch: pytest.MonkeyPatch) -> None:
    """pre-open collects after it records its result, so files the collection
    wrote made the result stale, and every rerun wrote them again."""
    from wfctl import _verify
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(branch.repo / "specs"))
    if committed:
        (branch.repo / "specs" / BRANCH).mkdir(parents=True)
        (branch.repo / "specs" / BRANCH / "spec.md").write_text("spec\n")
        git(branch.repo, "add", "specs")
        git(branch.repo, "commit", "-qm", "spec")

    result = runner.invoke(app, ["measure"])

    assert result.exit_code == 0, result.output
    assert (branch.repo / "specs" / BRANCH / "measurement.json").is_file()
    assert _verify.code_identity(branch.repo)[1] is False


def test_a_measurement_file_name_outside_the_spec_folder_still_dirties_the_tree(
        branch: Branch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only wfctl's own output is ignored. A project's `measurement.json`
    elsewhere is its code."""
    from wfctl import _verify
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(branch.repo / "specs"))
    (branch.repo / "measurement.json").write_text("{}\n")

    assert _verify.code_identity(branch.repo)[1] is True


STATUS_LINE = "implement 27/27 done  light pass needed at 2cdae44 — run `wfctl verify --light`"
# A log from before #1180, with the IDs the collector gave it then. A new kept
# field in the ID would give every stored event a second record on the next
# collection, and count each verify run and sign-off twice.
OLD_LOG = [{"ts": "2026-12-10T01:01:00Z", "event": "verify", "kind": "full", "exit": 0, "sha": "f00",
            "seconds": 42},
           {"ts": "2026-12-10T01:02:00Z", "event": "end", "step": STATUS_LINE}]
OLD_IDS = ["2026-12-10T01:01:00Z/verify/8b7b8a76", "2026-12-10T01:02:00Z/end/c8a253f9"]


def test_a_verify_event_keeps_its_seconds_and_drops_one_that_is_not_a_number() -> None:
    """C14. The duration was dropped, since the allowlist named `duration`,
    which no event writes."""
    from wfctl.evidence._measure import _sources
    found = _sources.event_records([
        {"ts": "2026-12-10T01:01:00Z", "event": "verify", "exit": 0, "seconds": 42},
        {"ts": "2026-12-10T01:02:00Z", "event": "verify", "exit": 0, "seconds": "42"},
        {"ts": "2026-12-10T01:03:00Z", "event": "verify", "exit": 0, "seconds": float("nan")},
        {"ts": "2026-12-10T01:04:00Z", "event": "verify", "exit": 0, "seconds": -1},
        {"ts": "2026-12-10T01:05:00Z", "event": "verify", "exit": float("nan"), "seconds": 10**400}])

    assert [r.get("seconds") for r in found] == [42, None, None, None, 10**400]
    assert "exit" not in found[-1]


@pytest.mark.parametrize(("step", "kept"), [
    (STATUS_LINE, "implement"),
    ("pre-open 0/3 checks — run `wfctl pre-open`", "pre-open"),
    ("— run `wfctl status`", None),
], ids=["status line", "hyphenated step", "no step name"])
def test_an_end_event_keeps_only_the_step_name(step: str, kept: str | None) -> None:
    """C15. The `end` event's step is the status line, and that can hold a
    command, which the records must never hold."""
    from wfctl.evidence._measure import _sources
    (found,) = _sources.event_records([{"ts": "2026-12-10T01:02:00Z", "event": "end", "step": step}])

    assert found.get("step") == kept


def test_a_commit_says_whether_git_parses_a_corrects_trailer(branch: Branch) -> None:
    """C16. A fix commit names the rule it corrects in a trailer, and a body
    that only quotes one isn't a fix commit."""
    from wfctl.evidence._measure import _sources
    (branch.repo / "fix.txt").write_text("fix\n")
    git(branch.repo, "add", "fix.txt")
    git(branch.repo, "commit", "-q", "-m", "fix: a thing", "-m", "Corrects: some-rule")
    fixed = git(branch.repo, "rev-parse", "HEAD")
    (branch.repo / "quote.txt").write_text("quote\n")
    git(branch.repo, "add", "quote.txt")
    git(branch.repo, "commit", "-q", "-m", "docs: quote",
        "-m", "The line Corrects: some-rule is quoted here.\n\nMore text after it.")
    quoted = git(branch.repo, "rev-parse", "HEAD")

    found = {r["sha"]: r.get("corrects") for r in _sources.commit_records(branch.repo, BRANCH, "main")}

    assert (found[fixed], found[quoted]) == (True, False)


def test_a_corrects_trailer_folded_onto_two_lines_is_one_commit(branch: Branch) -> None:
    """C16. git prints a folded trailer's continuation on a line of its own,
    which the line parser read as another commit and ended the collection on."""
    from wfctl.evidence._measure import _sources
    (branch.repo / "fold.txt").write_text("fold\n")
    git(branch.repo, "add", "fold.txt")
    git(branch.repo, "commit", "-q", "-m", "fix: folded", "-m", "Corrects: some-rule\n continued here")
    folded = git(branch.repo, "rev-parse", "HEAD")

    found = {r["sha"]: r.get("corrects") for r in _sources.commit_records(branch.repo, BRANCH, "main")}

    assert found[folded] is True
    assert all(len(sha) == 40 for sha in found)


def test_an_event_keeps_the_id_the_collector_gave_it_before_this_change(tmp_path: Path) -> None:
    """C24. The ID hashes the fields kept before #1180, so a verify event's
    new `seconds` and the trimmed `end` step leave it where it was."""
    from wfctl.evidence._measure import _records as rec
    from wfctl.evidence._measure import _sources
    found = _sources.event_records(OLD_LOG)
    path = tmp_path / "measurement-records.jsonl"
    rec.write_records(path, rec.merge(rec.Records(), found))
    again = rec.merge(rec.read_records(path), _sources.event_records(OLD_LOG))

    assert [r["id"] for r in found] == OLD_IDS
    assert sorted(id_ for kind, id_ in again.by_id if kind == "event") == OLD_IDS


def test_a_step_event_keeps_its_task_counts() -> None:
    """Rule 8 reads the two counts. Anything that isn't a count is dropped, and
    both stay out of the ID so a stored event matches its re-read."""
    from wfctl.evidence._measure import _sources
    base = {"ts": "2026-12-10T01:01:00Z", "event": "resume", "step": "implement"}
    (kept,) = _sources.event_records([{**base, "tasks_total": 5, "tasks_incomplete": 2}])
    (bad,) = _sources.event_records([{**base, "tasks_total": "5", "tasks_incomplete": True}])
    (old,) = _sources.event_records([base])

    assert (kept["tasks_total"], kept["tasks_incomplete"]) == (5, 2)
    assert "tasks_total" not in bad and "tasks_incomplete" not in bad
    assert kept["id"] == old["id"]


@pytest.mark.parametrize("odd", [" ", "\x0c", "\x1e", "\r"])
def test_a_line_break_character_in_a_trailer_does_not_stop_collection(branch: Branch, odd: str) -> None:
    """`splitlines` breaks on each of these, leaving a line with no commit in it."""
    from wfctl.evidence._measure import _sources
    own = commit(branch.repo, f"fix\n\nCorrects: a{odd}b c")

    found = _sources.commit_records(branch.repo, BRANCH, "main")

    assert [r["corrects"] for r in found if r["sha"] == own] == [True]
