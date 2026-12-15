"""Every review report is found through `ReviewFolders` (#1175).

Reports live in a private folder, and `run.json` stays in the state dir. A
reader that builds a report's path itself looks in only one of the two, and
reports "no report" for a review that finished. A writer that does it puts the
report back in the state repository, which syncs.
"""
from __future__ import annotations

import ast
import itertools
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

import wfctl
from tests.test_review import SECURITY, commit, git, review_repo
from wfctl import _review, evidence
from wfctl.cli import app
from wfctl.core import private_dir
from wfctl.evidence import is_sensitive, review_folders
from wfctl.evidence._measure import _sources

pytestmark = pytest.mark.usefixtures("ask_rules_installed")

PACKAGE = Path(wfctl.__file__).parent
OWNER = PACKAGE / "evidence" / "_folders.py"

# A name only a file or folder under `reviews/` has.
_REVIEW_NAMES = {"reviews", "run.json", "findings.json", "brief.md", "last-reviewed.json", "start.lock"}
# The modules that handle runs. Elsewhere `f"{slug}.md"` names a record or a
# skill, so only here does it name a report.
_HANDLES_RUNS = ("_review.py", "_review_gate.py", "evidence/")
# The plan and testing reviews' reports, which are in the spec folder.
_READS_SPEC_REPORTS = "evidence/_rounds.py"


def _text(node: ast.expr) -> str:
    """A string or f-string's text, with `{}` for each value it fills in."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return ""


def _builds_review_path(node: ast.AST, handles_runs: bool) -> bool:
    """Whether `node` joins or globs a path that belongs under `reviews/`."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts = [node.right]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
        "glob", "rglob", "joinpath", "with_name",
    ):
        parts = list(node.args)
    else:
        return False
    for part in parts:
        # The brief's file name has a constant of its own.
        name = part.id if isinstance(part, ast.Name) else part.attr if isinstance(part, ast.Attribute) else ""
        text = _text(part)
        if name == "BRIEF_FILE" or _REVIEW_NAMES & set(text.split("/")):
            return True
        if handles_runs and text.startswith("{}") and text.endswith(".md"):
            return True
    return False


def _found_in(source: str, handles_runs: bool) -> list[int]:
    return [
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.expr) and _builds_review_path(node, handles_runs)
    ]


@pytest.mark.parametrize("line", [
    'agent_dir / "reviews" / group',
    'agent_dir.glob("reviews/*/runs/*/run.json")',
    'run.path / f"{slot}.md"',
    'run.path / f"{slot}.before-format.md"',
    'folder / "findings.json"',
    "path / BRIEF_FILE",
])
def test_the_scan_sees_each_way_a_report_path_was_built(line: str) -> None:
    """The scan below passes on a module it can't read as well as on a clean
    one, so each form the code used before #1175 has to be seen here first."""
    assert _found_in(line, handles_runs=True)


def test_only_the_folders_module_builds_a_path_under_reviews() -> None:
    """Eleven places built a report's path before #1175. One that's missed when
    the reports move gives a wrong answer with no error."""
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == OWNER:
            continue
        name = path.relative_to(PACKAGE).as_posix()
        handles_runs = name.startswith(_HANDLES_RUNS) and name != _READS_SPEC_REPORTS
        found += [f"{name}:{n}" for n in _found_in(path.read_text(encoding="utf-8"), handles_runs)]
    assert found == []


# --- where each file is written and found ------------------------------------------


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = review_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.chdir(repo)
    commit(repo, "change")
    return repo


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "state"


def private(repo: Path) -> Path:
    return private_dir(repo, "637-x")


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def ok(*args: str) -> str:
    result = run(*args)
    assert result.exit_code == 0, result.output
    return result.output


def run_folder(base: Path, number: int = 1, group: str = "security") -> Path:
    return base / "reviews" / group / "runs" / f"{number:03d}"


def write_reports(repo: Path, folder: Path, s1: str = "No findings.") -> None:
    """Every security reviewer's report in `folder`, with `s1`'s text given."""
    head = git(repo, "rev-parse", "HEAD")
    folder.mkdir(parents=True, exist_ok=True)
    for rid in ("s1", "s2", "s3"):
        body = s1 if rid == "s1" else "No findings."
        verdict = "Approve" if body == "No findings." else "Request changes"
        (folder / f"{rid}.md").write_text(f"Reviewed: {head[:7]}\n\n{body}\n\nVerdict: {verdict}\n")


def table(tmp_path: Path, *entries: dict) -> str:
    path = tmp_path / "table.json"
    path.write_text(json.dumps(list(entries)))
    return str(path)


def finding(**extra: object) -> dict:
    return {"slot": "s1", "n": 1, "disposition": "rejected",
            "evidence": {"kind": "code"}, **extra}


def names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()} if folder.is_dir() else set()


def test_start_prints_both_places_and_keeps_only_the_record_in_the_state_dir(
    repo: Path, state: Path,
) -> None:
    """The panel skill tells each reviewer where to write from these two lines,
    so a wrong one puts the report back in the folder that syncs (C1)."""
    lines = ok("review", "start", "security").splitlines()

    assert lines[1:3] == [
        f"run: {run_folder(state)}/run.json",
        f"reports: {run_folder(private(repo))}/",
    ]
    assert run_folder(private(repo)).is_dir()
    assert names(run_folder(state)) == {"run.json"}


def test_every_file_built_from_a_report_is_private(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """A brief, a finding record, and the copy kept before a format fix all
    quote a report, so any one of them left behind would publish it (C2)."""
    ok("review", "start", "security")
    write_reports(repo, run_folder(private(repo)), s1="### Finding 1\n\nA token is logged.")
    ok("review", "check", "security")
    assert run("review", "findings", "security", "--file", table(tmp_path)).exit_code == 1
    assert "s1.before-format.md" in names(run_folder(private(repo)))
    kept = run_folder(private(repo)) / "s1.md"
    kept.write_text(kept.read_text().replace("### Finding 1\n", "### Finding 1\nSeverity: High\n"))
    ok("review", "findings", "security", "--file", table(tmp_path, finding()))
    commit(repo, "fix")
    ok("review", "start", "security")

    assert "findings.json" in names(run_folder(private(repo)))
    assert "brief.md" in names(run_folder(private(repo), 2))
    assert names(run_folder(state)) | names(run_folder(state, 2)) == {"run.json"}


@pytest.mark.parametrize("where", ["private", "state"])
def test_each_command_finds_a_report_in_either_place(
    tmp_path: Path, repo: Path, state: Path, where: str,
) -> None:
    """A run from before the reports moved keeps them in the state dir. A
    command that looks in one place says "no report" for a review that
    finished, and the panel runs again (C5, C6)."""
    base = private(repo) if where == "private" else state
    evidence.grant_auto_approve(state, True)
    ok("review", "start", "security")
    write_reports(repo, run_folder(base), s1="Severity: High\n\nA token is logged.")
    if where == "state":
        shutil.rmtree(private(repo), ignore_errors=True)

    relayed = tmp_path / "relayed.md"
    relayed.write_text("Reviewed: x\n")
    again = run("relay", "s1", "--reason", "blocked", "--from", str(relayed))
    assert "s1 already has a report in run 001" in again.output
    assert "complete: security" in ok("review", "check", "security")
    ok("review", "findings", "security", "--file", table(tmp_path, finding()))

    folders = review_folders(repo, "637-x", state)
    found = _review.last_run_blocker(folders, SECURITY)
    assert found is not None and found.counted
    measured = [r for r in _sources.run_records(folders) if r["kind"] == "review-report"]
    assert len(measured) == 3
    assert [r["availability"] for r in _sources.finding_records(folders) if r["kind"] == "finding-table"] == [
        "measured"
    ]

    for n in (2, 3, 4):
        commit(repo, f"round-{n}")
        out = ok("review", "start", "security")
        if n == 2:
            assert "findings unrecorded" not in out
        write_reports(repo, run_folder(base, n), s1="Severity: High\n\nA token is logged.")
        ok("review", "check", "security")
    head = commit(repo, "last")
    capped = run("review", "start", "security")
    assert "Ask the user to sign off" in capped.output
    for n in range(4):
        commit(repo, f"code-{n}")
        ok("review", "start", "code")
        code_reports(repo, run_folder(base, n + 1, "code"))
        ok("review", "check", "code")
    head = commit(repo, "tip")
    refused = run("review", "agent-sign-off", "--head", head[:7])
    assert "security run 004: s1 reports a blocker: Severity: High" in refused.output


def code_reports(repo: Path, folder: Path) -> None:
    head = git(repo, "rev-parse", "HEAD")
    folder.mkdir(parents=True, exist_ok=True)
    for rid in ("c1", "c2", "c3"):
        (folder / f"{rid}.md").write_text(f"Reviewed: {head[:7]}\n\nNo findings.\n\nVerdict: Approve\n")


def test_the_private_copy_wins_when_both_places_have_one(repo: Path, state: Path) -> None:
    """wfctl writes every new version to the private folder, so the state dir's
    copy is the older one (C6)."""
    ok("review", "start", "security")
    write_reports(repo, run_folder(private(repo)))
    write_reports(repo, run_folder(state), s1="Severity: High\n\nAn older version.")

    ok("review", "check", "security")

    assert _review.last_run_blocker(review_folders(repo, "637-x", state), SECURITY) is None


def test_a_command_that_only_reads_creates_no_private_folder(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worktree guard reads the last run on every `gh pr create`, including
    in a repository that never ran a review (C34)."""
    run("review", "check", "security")
    run("status")
    _review.pending_at_head(repo, "637-x")
    _review.pending_at_head(repo, "637-x", for_status=True)

    assert not private(repo).parent.parent.exists()


def test_a_new_run_never_takes_a_number_that_has_reports(
    repo: Path, state: Path,
) -> None:
    """The state dir can be deleted while the private folder stays. A run that
    reused 001 would find the old reports there and complete with no reviewer
    having run (C43)."""
    ok("review", "start", "security")
    write_reports(repo, run_folder(private(repo)))
    shutil.rmtree(state)

    out = ok("review", "start", "security")

    assert out.startswith("security run 002 ")
    assert run("review", "check", "security").exit_code == 1


def test_a_new_run_follows_one_only_the_state_dir_holds(repo: Path, state: Path) -> None:
    """Every run from before the reports moved is in this state (C43)."""
    ok("review", "start", "security")
    shutil.rmtree(private(repo), ignore_errors=True)

    assert ok("review", "start", "security").startswith("security run 002 ")


def test_a_second_branch_in_a_pinned_state_dir_starts_its_own_run(repo: Path, state: Path) -> None:
    """One pinned folder serves every branch, while each branch has its own
    private folder. Another branch's run has no report there, so it reads as
    incomplete, and this branch takes the next number (C43)."""
    ok("review", "start", "security")
    write_reports(repo, run_folder(private(repo)))
    git(repo, "checkout", "-q", "-b", "638-y")

    assert run("review", "check", "security").exit_code == 1
    assert ok("review", "start", "security").startswith("security run 002 ")
    assert run_folder(private_dir(repo, "638-y"), 2).is_dir()


def test_an_older_record_is_rewritten_in_the_private_folder_only(
    tmp_path: Path, repo: Path, state: Path,
) -> None:
    """Marking a finding as security takes its details out of the earlier
    record. Editing the copy in the state dir would leave a tracked file
    changed, and git refuses to rebase over one (C45)."""
    ok("review", "start", "code")
    head = git(repo, "rev-parse", "HEAD")
    folder = run_folder(state, group="code")
    for rid in ("c1", "c2", "c3"):
        body, verdict = ("WARNING a", "Request changes") if rid == "c1" else ("No findings.", "Approve")
        (folder / f"{rid}.md").write_text(f"Reviewed: {head[:7]}\n\n{body}\n\nVerdict: {verdict}\n")
    ok("review", "check", "code")
    first = finding(slot="c1", summary="the token is in the log", evidence={"kind": "code", "ref": "a.py:1"})
    ok("review", "findings", "code", "--file", table(tmp_path, first))
    written = run_folder(private(repo), group="code") / "findings.json"
    older = folder / "findings.json"
    if written.exists():
        older.write_bytes(written.read_bytes())
        written.unlink()
    before = older.read_bytes()
    commit(repo, "fix")
    ok("review", "start", "code")
    second = run_folder(private(repo), 2, "code")
    second.mkdir(parents=True, exist_ok=True)
    head = git(repo, "rev-parse", "HEAD")
    for rid in ("c1", "c2", "c3"):
        body, verdict = ("WARNING a", "Request changes") if rid == "c1" else ("No findings.", "Approve")
        (second / f"{rid}.md").write_text(f"Reviewed: {head[:7]}\n\n{body}\n\nVerdict: {verdict}\n")
    ok("review", "check", "code")

    ok("review", "findings", "code", "--file", table(
        tmp_path, {"slot": "c1", "n": 1, "disposition": "rejected", "evidence": {"kind": "code"},
                   "same_as": "code/001/c1/1", "vulnerability": "confirmed"}))

    assert older.read_bytes() == before
    assert "the token is in the log" not in written.read_text()
    read = review_folders(repo, "637-x", state).find("code", 1, "findings.json")
    assert read == written


# --- which paths can hold a report --------------------------------------------------

_NAMES = ("a", "reviews", "held-findings", "unsaved", "unsaved.staging", "runs")
_BRANCHES = ["/".join(parts) for n in (1, 2, 3) for parts in itertools.product(_NAMES, repeat=n)]
# Every place an older wfctl or a reviewer leaves a file that can hold a finding.
_LEFT = (
    "reviews/r1.md", "reviews/security/runs/001/s1.md", "reviews/security/runs/001/findings.json",
    "reviews/security/runs/s1-scratch/probe.py", "reviews/security/runs/s1-scratch/run.json",
    "reviews/security/scratch-s1/x", "reviews/security/runs/001/scratch/src/reviews/x.ts",
    "held-findings/001-3fa9c2.md", "held-findings/notes.txt",
)


class _Disk:
    """Stands in for the state repository, with a file at each path in `files`.
    Real folders would take minutes over this many paths."""

    def __init__(self, files: tuple[str, ...], at: str = "") -> None:
        self._files, self._at = files, at

    def joinpath(self, *parts: str) -> _Disk:
        return _Disk(self._files, "/".join(p for p in (self._at, *parts) if p))

    __truediv__ = joinpath

    def is_file(self) -> bool:
        return self._at in self._files

    exists = is_file

    def glob(self, pattern: str) -> list[Path]:
        return []


def _logs_around(path: str) -> Iterator[tuple[str, ...]]:
    """No `events.jsonl`, one at each level above `path`, and each two."""
    parts = path.split("/")
    spots = ["/".join([*parts[:i], "events.jsonl"]) for i in range(2, len(parts))]
    for n in range(3):
        yield from itertools.combinations(spots, n)


def test_no_file_beside_a_report_makes_it_safe_to_send() -> None:
    """The store once looked for `events.jsonl` to tell where a branch's name
    ends, so a file on disk decided whether a report could leave. Only the path
    may decide (C76)."""
    found = {
        path for branch in _BRANCHES for left in _LEFT for path in [f"work/{branch}/{left}"]
        if not all(is_sensitive(path, _Disk(logs)) for logs in _logs_around(path))  # type: ignore[arg-type]
    }
    assert not found, f"{len(found)} of {len(_BRANCHES) * len(_LEFT)}, such as {min(found)}"


@pytest.mark.parametrize("path", ["work/a/Reviews/r1.md", "work/a/HELD-FINDINGS/001.md"])
def test_the_folders_letter_case_doesnt_matter(tmp_path: Path, path: str) -> None:
    """A Mac's disk gives back the case a folder was first created with (C76)."""
    assert is_sensitive(path, tmp_path)


@pytest.mark.parametrize("name", [
    "sign-off.json", "first-sign-off.json", "agent-sign-off.json", "security/last-reviewed.json",
    "security/start.lock", "security/runs/001/run.json",
])
def test_commits_and_counts_arent_reports(tmp_path: Path, name: str) -> None:
    """The control: a rule that kept everything would pass the cases above, and
    the next machine would lose its round counts (C76)."""
    assert not is_sensitive(f"work/a/reviews/{name}", tmp_path)
