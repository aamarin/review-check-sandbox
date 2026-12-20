from __future__ import annotations

import json
import os
import subprocess
import types
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from wfctl._evidence import _REQUIRED_PLAN_SECTIONS, _REQUIRED_SPEC_SECTIONS
from wfctl.core import resolve_agent_dir, resolve_branch
from wfctl.core._paths import spec_scan
from wfctl._plan_review import REPORT_NAME, identity
from wfctl.core import private_root
from wfctl.evidence import ReviewFolders

if TYPE_CHECKING:
    from wfctl._pipeline import PipelineReport

# Set before any wfctl import: `wfctl.cli` builds its `Console()` at module
# scope, and rich resolves the color system there — a fixture would run too
# late. Without this, rich emits ANSI whenever the terminal supports color, so
# `[green]✓[/green] Installed` arrives as `\x1b[32m✓\x1b[0m Installed` and
# assertions like `line.startswith("✓ Installed")` fail locally while passing in
# CI, which has no terminal. Tests must not depend on where they run.
#
# NO_COLOR is presence-only per https://no-color.org — rich tests
# `environ.get("NO_COLOR", "") != ""`, so *any* non-empty value disables color
# and only unsetting the variable re-enables it. Deliberately not "TRUE"/"FALSE":
# a boolean-looking value invites someone to write NO_COLOR=FALSE expecting color
# back, and get no color. The "1" is arbitrary and ignored; this comment is the
# documentation.
os.environ["NO_COLOR"] = "1"

# NO_COLOR is not sufficient on its own: it suppresses *color*, and bold and dim
# are not color. Rich keeps emitting `\x1b[1m` and `\x1b[2m` whenever it believes
# it is writing to a terminal, and FORCE_COLOR is what settles that belief before
# any tty check runs (`Console.is_terminal`). Claude Code exports FORCE_COLOR=3,
# so on that machine 30 tests failed on a clean tree — every one of them
# asserting on a line styled bold or dim, while the green `✓` lines NO_COLOR
# already handled kept passing. Popping it is what makes the two agree.
os.environ.pop("FORCE_COLOR", None)


@contextmanager
def as_another_program() -> Iterator[None]:
    """Run git as another program on the machine would, from a step that runs in
    the middle of a store. The store keeps its own process offline, and a git
    call a test makes there would inherit that."""
    with pytest.MonkeyPatch.context() as patched:
        patched.delenv("GIT_ALLOW_PROTOCOL", raising=False)
        yield


def init_git(path: Path) -> Path:
    """An initialized git repo at `path`, with a committer identity and no commits.

    The identity is not cosmetic: `git commit` fails outright when neither the
    repo nor the environment supplies one, and CI has no global config.

    The branch is pinned to `main` for the same reason. CI sets
    `init.defaultBranch master` and a developer's machine usually says `main`,
    so a test whose output names the trunk passes on one and fails on the other.
    """
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        subprocess.run(["git", "-C", str(path), "config", key, val],
                       check=True, capture_output=True)
    return path


def git_repo(path: Path) -> Path:
    """`init_git` plus one commit.

    The commit is the whole difference: `git worktree add` needs a ref to branch
    from, and the root-resolution tests exercise the main-checkout fallback from
    a worktree. Shared rather than copied because `test_spec_root` and
    `test_arch_root` cover two resolvers built on one walk, so a fixture drifting
    between them would hide the divergence they exist to catch.
    """
    init_git(path)
    (path / "README.md").write_text("x\n")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)
    return path


# The ID a fixture gives its branch, and a `mode.json` turned on for that branch.
# An approval counts only when the two match (#1212).
BRANCH_ID = "a" * 32
MODE_ON = json.dumps({"auto_approve": True, "branch_id": BRANCH_ID})


def give_id(repo: Path, branch: str) -> None:
    """Save `BRANCH_ID` for `branch`, as its first approval would.

    Makes the branch when the repository has none by that name, since a fixture
    can name one only through `WFCTL_BRANCH`, and an ID needs a branch with a
    history.
    """
    from wfctl.core import _branch_id

    if not _branch_id._history(repo, branch):
        subprocess.run(["git", "-C", str(repo), "branch", branch], check=True)
    entry = _branch_id._history(repo, branch)[0][1]
    subprocess.run(
        ["git", "-C", str(repo), "config", f"branch.{branch}.wfctl-id", f"{BRANCH_ID} {entry}"],
        check=True,
    )


def use_state_folder(
    monkeypatch: pytest.MonkeyPatch, folder: Path, repo: Path, branch: str,
) -> Path:
    """Point `WFCTL_STATE_DIR` at `folder`, and return the state dir `branch`
    gets inside it.

    It asks `resolve_agent_dir` rather than building the path, so a test that
    isn't about the layout doesn't depend on it. `test_paths.py` tests the
    layout."""
    monkeypatch.setenv("WFCTL_STATE_DIR", str(folder))
    return resolve_agent_dir(repo, branch)


def stub_commands(
    monkeypatch: pytest.MonkeyPatch, fake: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    """Answer every `subprocess.run` with `fake`, except git's.

    wfctl asks git for the project's name to find the state folder, so a fake
    that answered that call too would move the state or record an extra call."""
    real_run = subprocess.run

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return real_run(argv, **kwargs) if argv[0] == "git" else fake(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


def repo_of(agent_dir: Path) -> Path:
    """The repository the `agent_dir` fixture built, which holds its state
    folder: `<repo>/.wfctl-state/<project>/<branch>`."""
    return agent_dir.parents[2]


def reviewed_branch(path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`path` as a repository whose feature branch has nothing left to review.

    A finished story reads complete only once `review` reads done, and that
    reading asks git which commits the branch added past the trunk. A folder
    with no repository has no HEAD, so the row reads an error there. This gives
    it one commit on the default branch, which is also the trunk, and names a
    feature branch with `WFCTL_BRANCH`, as `storyctl_dir` does, so the branch
    under review isn't the trunk itself and has no commits of its own.
    """
    git_repo(path)
    monkeypatch.setenv("WFCTL_BRANCH", "1-feature")
    return path


def finished_branch(path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`path` as a `reviewed_branch` whose pre-open result is recorded too, so
    a story with every task closed reads complete.

    The result is recorded twice. These tests hand `path` to `build_report` as
    the state dir, while a walk built without one resolves the branch's state
    dir from the environment. `WFCTL_STATE_DIR` is set so that walk doesn't
    read the developer's XDG state dir.
    """
    reviewed_branch(path, monkeypatch)
    state = use_state_folder(monkeypatch, path, path, "1-feature")
    pre_opened(path, path)
    pre_opened(path, state)
    return path


def pre_opened(repo_root: Path, agent_dir: Path) -> None:
    """Record a pre-open result at `repo_root`'s HEAD that found nothing.

    A finished story reads complete only once `pre-open` reads done, after
    `review`. This writes the result directly rather than running `wfctl
    pre-open`, since most fixtures have no trunk for the checks to diff
    against. Call it after the last commit, since a result at an older HEAD
    reads stale. The same goes for the spec files the checks read, so write
    those first.

    Fixtures leave scaffolding such as `.agents/` and `specs/` untracked, which
    a real repository gitignores, and a dirty tree reads stale. So this tells
    git to ignore the files untracked at that moment first.
    """
    from wfctl import _verify
    from wfctl._contract import _ignore_untracked
    from wfctl.core import resolve_branch
    from wfctl.evidence import CHECKS, write_result
    from wfctl.evidence import spec_identity

    _ignore_untracked(repo_root, agent_dir)
    sha, dirty = _verify.code_identity(repo_root)
    agent_dir.mkdir(parents=True, exist_ok=True)
    write_result(agent_dir, {
        "sha": sha, "dirty": dirty, "at": "2026-11-30T00:00:00Z",
        "checks": [name for name, _ in CHECKS], "problems": [],
        "specs": spec_identity(repo_root, resolve_branch(repo_root)),
    })


def folders_of(state: Path) -> ReviewFolders:
    """Review folders for `state`, for a test that has no checkout to ask.

    The private folder takes its last two names from the state dir, as the real
    one does, so for a state dir wfctl resolved itself this is the folder the
    code under test reads. With a state dir the test pinned it isn't, and a test
    that also runs the CLI uses `review_folders`."""
    return ReviewFolders(state, private_root() / state.parent.name / state.name)


def init_release_repo(path: Path, version: str) -> Path:
    """A repository on `main` at `version`, with a bare `origin` it has pushed to.

    Both release tests need the same starting point: the check diffs from
    `origin/main`, and the release script pushes a branch to `origin`. The
    `[tool.towncrier]` table is copied out of this repository's own
    `pyproject.toml` rather than written out again, because a second copy of the
    category list is the drift that keeping one list was meant to prevent.

    `-b main` is explicit since CI sets `init.defaultBranch master`, and a test
    that leaned on the default would pass here and fail there.
    """
    origin = path.parent / f"{path.name}-origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)],
                   check=True, capture_output=True)
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    for key, val in (("user.email", "test@test.com"), ("user.name", "Test")):
        subprocess.run(["git", "-C", str(path), "config", key, val],
                       check=True, capture_output=True)

    real = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    towncrier = real[real.index("[tool.towncrier]"):real.index("[tool.ruff.lint]")]
    (path / "pyproject.toml").write_text(
        f'[project]\nname = "wfctl"\nversion = "{version}"\n\n{towncrier}'
    )

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)

    git("add", "pyproject.toml")
    git("commit", "-m", "init")
    git("remote", "add", "origin", str(origin))
    git("push", "-u", "origin", "main")
    return path


@pytest.fixture(autouse=True)
def _tool_version_is_not_under_test(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stub `doctor`'s tool-version check for every test in the suite.

    Left live, it resolves the newest published tag over the network and compares
    it against this environment's installed metadata, then contributes to
    `doctor`'s exit code. Any test asserting that exit code therefore reports
    whether the machine running it happens to be current — three did, and all
    three went red the moment v0.14.0 was tagged, on a change that touched none of
    them.

    A build behind the newest tag is a normal state: a contributor who installed
    last week, CI on a checkout predating the tag, anyone mid-release. None of
    that is a test failure. Autouse rather than per-test so a future test cannot
    reintroduce the dependency by forgetting.

    Also removes the suite's only unavoidable network call, so it runs offline.
    The check's own behaviour is still tested, by the two cases marked
    `real_version_check` — they stub `ls-remote` and the installed version
    themselves, which is the only honest way to assert on a comparison between
    the two.
    """
    if "real_version_check" in request.keywords:
        return
    monkeypatch.setattr("wfctl.cli._check_wfctl_version", lambda: False)


@pytest.fixture(autouse=True)
def _spec_store_reaches_only_the_tests_own_remote(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make any store refuse a remote that is not a local path under the test's
    `tmp_path`.

    Both stores push. A test that forgets to set `WFCTL_SPEC_DIR` resolves the
    spec root the way a session would, through the main checkout's manifest,
    and in this repository that is the developer's real spec store with
    `origin/specs-trunk` behind it. A test that forgets `WFCTL_STATE_DIR`
    reaches the developer's real state repository the same way. Its fixture
    commits would land there, and nothing in the test's own result would show
    it. The state store calls `check_remote` through `wfctl._spec_store`, so
    this one patch covers both.

    The refusal is `pytest.fail`, which raises a `BaseException`, so a store
    that turns every `Exception` from git into a `git_failed` result cannot
    swallow it and carry on to the push.

    `tmp_path` is asked for only when a store calls in, so the many tests that
    never store do not each create a directory for this. Tests that exercise
    `check_remote` itself carry `real_remote`, the same way `real_version_check`
    steps aside from the version stub above.
    """
    if "real_remote" in request.keywords:
        return

    def refuse_unless_local(url: str) -> None:
        tmp = os.path.realpath(request.getfixturevalue("tmp_path"))
        path = url.removeprefix("file://")
        if os.path.isabs(path) and os.path.realpath(path).startswith(tmp + os.sep):
            return
        pytest.fail(
            f"a store in this test tried to reach {url}, which is not under "
            f"the test's tmp_path ({tmp}). Point WFCTL_SPEC_DIR or WFCTL_STATE_DIR "
            "at a fixture store, or mark the test real_remote."
        )

    monkeypatch.setattr("wfctl._spec_store.check_remote", refuse_unless_local)


@pytest.fixture(autouse=True)
def _no_real_state_repo(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make the state store fail a test whose state repository is not under
    the test's `tmp_path`, before it stages anything there.

    The remote guard above covers a fetch or push, and the state store commits
    before either. A test that runs the removal hook without pinning
    `WFCTL_STATE_DIR` finds the developer's real state repository through
    `$XDG_STATE_HOME/wfctl`, and `git add -A` would commit the fixture's files
    there. The guard only sees a repository the store would commit in, so a
    state dir that isn't a repository, or sits inside one wfctl doesn't own,
    never reaches it.

    Like the remote guard, the refusal is `pytest.fail`, so the removal hook's
    `except Exception` can't turn it into a warning. Tests that exercise
    `check_repo` itself carry `real_state_repo`.
    """
    if "real_state_repo" in request.keywords:
        return

    def refuse_unless_under_tmp(top: str) -> None:
        tmp = os.path.realpath(request.getfixturevalue("tmp_path"))
        if os.path.realpath(top).startswith(tmp + os.sep):
            return
        pytest.fail(
            f"the state store in this test tried to commit in {top}, which is not "
            f"under the test's tmp_path ({tmp}). Point WFCTL_STATE_DIR at a fixture "
            "repository, or mark the test real_state_repo."
        )

    monkeypatch.setattr("wfctl.session._state_store.check_repo", refuse_unless_under_tmp)


@pytest.fixture(autouse=True)
def _no_real_private_folder(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point `XDG_STATE_HOME` at a folder of this test's own, outside its
    `tmp_path`.

    Review reports go to `$XDG_STATE_HOME/wfctl-private`, and pinning
    `WFCTL_STATE_DIR` doesn't move that folder. Without this, a test that pins
    the state dir and runs a review would write its reports beside the
    developer's real ones. It also keeps a test that pins nothing away from the
    real state repository, before `check_repo` has to refuse.

    Outside `tmp_path`, because many fixtures make `tmp_path` a git repository,
    and wfctl refuses a private folder inside one that tracks it. Only the name
    is set. Nothing is created until a test writes there.
    """
    home = tmp_path_factory.getbasetemp() / "state-homes" / uuid.uuid4().hex
    monkeypatch.setenv("XDG_STATE_HOME", str(home))


@pytest.fixture(autouse=True)
def _no_host_session_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strip every agent host's session variable the developer's shell exported.

    wfctl reads the variable of the agent `WFCTL_AGENT` names (#629), and this
    suite is usually run from inside an agent conversation with both set. Left
    live, every test expecting an unwired caller would see that conversation's id
    instead, and pass in CI while failing at the developer's prompt. Matched by
    shape rather than by wfctl's table so an entry added there is covered without
    anyone remembering this fixture. Tests that want one set it themselves.

    `CLAUDECODE` goes too. The person-only commands skip their terminal check
    when it's set, so a test expecting the refusal would pass in CI and fail
    when the suite runs inside Claude Code.

    `CLAUDE_PROJECT_DIR` goes for the same reason. The guard reads the `ask`
    rules from it before the payload's `cwd`, so a live one would point every
    guard test at the developer's checkout instead of the test's repository.
    """
    for name in list(os.environ):
        if name.endswith(("_SESSION_ID", "_SESSION")) and not name.startswith("WFCTL_"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    # The markers that make `prompted_host()` false under Codex.
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    # Bob Shell's marker, which points `_refuse_unprotected` at
    # `.bob/settings.json` when the suite runs inside Bob Shell.
    monkeypatch.delenv("BOBSHELL_CLI", raising=False)


# A release, shaped like the payload `uv tool install` wrote on a real machine.
RELEASE_ORIGIN = '{"url":"https://github.com/aamarin/wfctl.git","vcs_info":{"vcs":"git","commit_id":"4ca1604f3172d5f1ecd0221a2ca6d8d6fb231e22"}}'


@pytest.fixture(autouse=True)
def _install_origin_is_a_release(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every test runs as if wfctl were a released install.

    The suite itself runs from an editable install, locally and in CI alike, so
    left live every printed remedy would start with `uv run` and name whichever
    checkout ran the tests. A test asserting a remedy would then pass or fail
    depending on where it was run.

    Tests that exercise the install record itself carry `real_install_origin`
    and stub `importlib.metadata` instead, or set this to another shape.
    """
    if "real_install_origin" in request.keywords:
        return
    from wfctl import install
    from wfctl.install import _provenance

    # The package, since that is where every caller looks the name up.
    monkeypatch.setattr(install, "read", lambda: _provenance.parse(RELEASE_ORIGIN))


@pytest.fixture(autouse=True)
def bundle(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Point the vendored-tree lookup at a fake bundle for every test.

    Autouse because the alternative is opt-in, and a test that forgets reads the
    real `wfctl/agents/` — passing for the wrong reason, and coupling assertions
    about installed content to whatever wf-skills happened to ship. Returns the
    root so a test needing particular content can add to it.

    Built under `tmp_path_factory` rather than the test's own `tmp_path`: many
    tests use `tmp_path` as the destination repo root, and a bundle unpacked
    there would show up inside the repo under test.
    """
    root = tmp_path_factory.mktemp("bundle")
    skill = root / "agents" / "skills" / "test-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# test-skill\n")
    commands = root / "agents" / "commands"
    commands.mkdir(parents=True)
    (commands / "test-cmd.md").write_text("# test-cmd\n")
    monkeypatch.setattr("wfctl.install.BUNDLE_ROOT", root)
    return root


@pytest.fixture
def stub_github_backend(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Path]:
    """Stand a stub config in for the GitHub backend wfctl ships.

    A repository on `github` reads the backend from the `tracker` package, so a
    stub written to `.agents/trackers/github.json` is ignored and the real
    scripts call `gh`. This points `builtin_backend_dir` at a folder holding the
    stub instead. Call the returned function with the config to write; it
    returns the folder, which is also what `{backend_dir}` fills to.

    The module function is the one patch. `wfctl.tracker` doesn't re-export
    it, so no caller can reach a cached copy through the package.

    No environment variable does this instead: one would let any shell redirect
    the GitHub backend's scripts outside a test.
    """
    folder = tmp_path_factory.mktemp("github-backend")
    monkeypatch.setattr("wfctl.tracker._tracker.builtin_backend_dir", lambda: folder)

    def write(config: object | None = None) -> Path:
        stub = {"key_pattern": r"\d+", "verbs": {"list": ["true"]}} if config is None else config
        (folder / "github.json").write_text(json.dumps(stub))
        return folder

    return write


@pytest.fixture
def agent_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated state dir backed by a real git repo — wfctl resolves the branch
    and repo root by shelling out to git."""
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.email", "test@test.com"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.name", "Test"],
        check=True, capture_output=True,
    )
    (tmp_path / "README.md").write_text("test\n")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "README.md"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-m", "init"],
        check=True, capture_output=True,
    )
    monkeypatch.setenv("WFCTL_BRANCH", "342-state-workflow")
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(tmp_path))
    return use_state_folder(
        monkeypatch, tmp_path / ".wfctl-state", tmp_path, "342-state-workflow",
    )


@pytest.fixture
def settings_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer yes to install's settings question, as a user at a terminal would.

    For a test whose subject is what a change to an existing settings file
    does, not whether install may make it. Since #859 install changes such a
    file only after a yes at a terminal, and `CliRunner` has none, so without
    this every such test would assert on a file install left alone.

    Scoped to the settings save rather than `_interactive`: patching that to
    true would also raise install's tracker and spec-root questions, which
    these tests aren't about.
    """
    import typer

    from wfctl import cli

    real = cli._save_settings

    def at_a_terminal(repo_root: Path, copies: dict, *, ask: bool) -> dict[str, str]:
        return real(repo_root, copies, ask=True)

    monkeypatch.setattr(cli, "_save_settings", at_a_terminal)
    monkeypatch.setattr(typer, "confirm", lambda *a, **k: True)


@pytest.fixture
def ask_rules_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report the repo's settings as carrying every protection.

    For a test about what `arch accept` or `review sign-off` does once Claude
    Code has asked the user. Since #859 each refuses under Claude Code when the
    settings lack the guard hook or an ask rule, and these tests' repos have no
    settings file. `test_prompted_needs_ask_rule.py` tests the real check.
    """
    monkeypatch.setattr("wfctl.cli._protection_gaps", lambda root, agent="claude": [])


# The sections `specify` requires, as the template writes them — suffix and all,
# because that is the form that reaches a real spec and the form the stem match
# has to tolerate. Built from the constant rather than typed out, so a change to
# the required list moves the fixtures with it instead of failing 39 tests that
# are about something else.
SPEC_SECTIONS = "".join(
    f"## {name} _(mandatory)_\n\nPlaceholder.\n\n" for name in _REQUIRED_SPEC_SECTIONS
)

# The same for `plan`. No suffix: `plan-template.md` marks nothing mandatory,
# which is why the two constants are spelled differently here as well as in the
# drift test.
PLAN_SECTIONS = "".join(
    f"## {name}\n\nPlaceholder.\n\n" for name in _REQUIRED_PLAN_SECTIONS
)

# A proposed level-2 record `wfctl arch accept` would take, for a test whose
# subject is that a record answers the boundary question. The design gate judges
# a proposed record's drawing since #498, so a record with none holds brainstorm,
# and a test about something else would fail on the drawing instead.
ACCEPTABLE_RECORD = (
    "---\nstatus: proposed\ndiagram: component\n---\n\n# x\n\n"
    "## Boundary\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n"
    "## Log\n\n- 2026-09-26  proposed  — x\n"
)


def write_record(
    root: Path,
    slug: str,
    status: str = "proposed",
    *,
    diagram: str = "",
    boundary: str = "",
    log: bool = True,
    governs: str = "",
) -> Path:
    """A level-2 record at `root/<slug>.md`, for a test whose subject is its drawing.

    Each argument is one of the things `accept` asks of a record, so a test
    varies exactly the one it is about. `log` defaults on because the missing
    `## Log` is the one blocker that is not about the drawing.
    """
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{slug}.md"
    front = f"---\nstatus: {status}\n"
    if diagram:
        front += f"diagram: {diagram}\n"
    if governs:
        front += f"governs: {governs}\n"
    front += "---\n\n"
    tail = "## Log\n\n- 2026-09-26  proposed  — x\n" if log else ""
    path.write_text(f"{front}# {slug}\n\n{boundary}{tail}")
    return path


def write_design_record(
    root: Path, slug: str = "a-structural-choice", *, governs: str = ""
) -> Path:
    """A level-3 record at `root/design/<slug>.md`, which answers brainstorm's
    software design pass.

    For a test that builds a branch past brainstorm to reach something else.
    Without one, the branch is held on that pass however it answered the
    architecture question (#648).
    """
    path = root / "design" / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f"---\ngoverns: {governs}\n---\n\n" if governs else ""
    path.write_text(f"{front}# {slug}\n")
    return path


def structured(body: str) -> str:
    """`body` plus the sections `specify` requires, for a test about something else.

    A test asserting on markers, fenced blocks or the Clarifications section is
    not asserting on structure, and since #309 it needs the structure anyway or
    the step it is about never reports `done`. Wrapping keeps the test's own text
    the thing the reader sees — the sections are appended, not interleaved.
    """
    return body + "\n" + SPEC_SECTIONS


def _default_body(filename: str) -> str:
    """What an artifact holds when a test names it but not its text.

    `_file_exists` treats an empty file as absent, so this used to be the single
    character `x` — enough to be present and nothing more. Since #309 `specify`
    and `plan` read their artifact's sections, so `x` is no longer a spec or a
    plan: a fixture writing it produces a document the pipeline correctly refuses,
    and 39 tests about unrelated steps fail on it.

    So the default is the smallest document that satisfies the step reading it —
    for `spec.md` that is `CLEAN_SPEC`, which clears `clarify` as well, because a
    spec.md that held `specify` open used to be the fixture's problem and is now
    the pipeline's answer.
    Tests that want the shapeless case pass `content=` and say so — that case is
    the subject of `test_pipeline_sections.py`, and it should be written down
    where it is being asserted rather than inherited from a fixture default.
    """
    if filename == "spec.md":
        return CLEAN_SPEC
    if filename == "plan.md":
        return CLEAN_PLAN
    return "x"


# A plan that satisfies `plan`: every required section, and none of the template's
# `ACTION REQUIRED` placeholder text. Named beside `CLEAN_SPEC` because the two
# are the same idea one step apart, and a test staging upstream artifacts needs
# both since #309.
CLEAN_PLAN = "# Plan\n\n" + PLAN_SECTIONS

# A spec that satisfies both `specify` and `clarify`: every required section, no
# markers, and the `## Clarifications` section clarify writes on every run
# including a clean scan.
CLEAN_SPEC = (
    "# Spec\n\nClean.\n\n"
    + SPEC_SECTIONS
    + "## Clarifications\n\n### Session 2026-08-25\n\n"
    "- No critical ambiguities detected.\n"
)


def write_plan_review(feature: Path, blockers: int = 0) -> Path:
    """A plan review of the `plan.md` in `feature` as it is now, with
    `blockers` findings of priority BLOCKER open. Returns the report's path.

    Since #501 a complete plan with no report stops the pipeline at `plan` and
    names `/plan-review`. A test about something else that stages a plan and
    expects the walk to move past it needs a clean review beside the plan,
    and this is that review with the default count. Call it after the plan is
    written, because the report records the plan's identity at the moment it
    is called, and an edit afterwards makes the review stale.

    Only the two lines wfctl reads are shaped for it, the `plan.md` row under
    `## Reviewed inputs` and the count under `## Summary`. A test about the
    report format itself builds its own report.
    """
    report = feature / REPORT_NAME
    report.write_text(
        "# Plan review\n\n"
        f"## Summary\n\nBLOCKER: {blockers}\nMAJOR: 0\nMINOR: 0\n\n"
        "## Reviewed inputs\n\n"
        "| Input | Identity | Role |\n"
        "| --- | --- | --- |\n"
        f"| plan.md | {identity(feature / 'plan.md')} | technical strategy |\n\n"
        "## Findings\n\nnone\n"
    )
    write_scan(feature, "plan-review")
    return report


def write_scan(feature: Path, step: str) -> Path:
    """The scan file a review step writes into the spec folder, in the one shape
    the step reader checks: a `Verdict` line and a coverage row with a status.

    Since #598 clarify, plan review, and analyze each hold until their scan is
    there. A test about something else that stages one of those steps done needs
    the scan beside the artifact, the same way it needs a plan review beside a
    plan, so the helpers that stage those steps write one. A test about the scan
    file itself builds its own.
    """
    scan = spec_scan(feature, step)
    scan.parent.mkdir(parents=True, exist_ok=True)
    scan.write_text(
        f"# {step} scan\n\n## Session 2026-11-11\n\n- Verdict: satisfied\n\n"
        "### Coverage\n\n| Category | Status |\n| --- | --- |\n| Everything | Clear |\n"
    )
    return scan


# Which review step's scan an artifact brings with it in `spec_tree`.
_SCANNED_BY = {
    "spec.md": "clarify",
    "checklists/analysis-report.md": "analyze",
    REPORT_NAME: "plan-review",
}

_STEP_ARTIFACTS: dict[str, object] = {
    "brainstorm": lambda root, spec: spec / "design.md",
    "specify":    lambda root, spec: spec / "spec.md",
    # no "clarify" — its artifact is a section inside specify's spec.md, so writing
    # it through this helper would clobber the spec instead of appending to it
    "plan":       lambda root, spec: spec / "plan.md",
    "tasks":      lambda root, spec: spec / "tasks.md",
    "analyze":    lambda root, spec: spec / "checklists" / "analysis-report.md",
    "decompose":  lambda root, spec: spec / "delivery.md",
    "implement":  lambda root, spec: spec / "tasks.md",
}


@pytest.fixture
def storyctl_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """Isolated fixture: git repo + specs layout + env overrides."""
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.email", "test@test.com"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.name", "Test"],
        check=True, capture_output=True,
    )
    (tmp_path / "README.md").write_text("test\n")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "README.md"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-m", "init"],
        check=True, capture_output=True,
    )

    # Both of these live inside the repo in this fixture, and neither does in a
    # real one: the state dir is XDG and `specs/` is gitignored by
    # `install-skills`. Left tracked, the fixture's own bookkeeping reads as
    # uncommitted work — which is invisible until something consults the working
    # tree. #69's verification record does, so every record arrived stale and the
    # step it gates could never report complete.
    (tmp_path / ".gitignore").write_text(".agent-runs/\nspecs/\n")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", ".gitignore"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-m", "ignore wfctl state and specs"],
        check=True, capture_output=True,
    )

    agent_dir = use_state_folder(
        monkeypatch, tmp_path / ".agent-runs", tmp_path, "418-storyctl",
    )
    give_id(tmp_path, "418-storyctl")
    spec_dir = tmp_path / "specs" / "418-storyctl"
    spec_dir.mkdir(parents=True)

    monkeypatch.setenv("WFCTL_BRANCH", "418-storyctl")
    monkeypatch.setenv("WFCTL_SPEC_DIR", str(tmp_path / "specs"))
    monkeypatch.setenv("WFCTL_REPO_ROOT", str(tmp_path))

    def make_spec_artifact(step: str, content: str | None = None) -> Path:
        artifact: Path = _STEP_ARTIFACTS[step](tmp_path, spec_dir)  # type: ignore[operator]
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(content if content is not None else _default_body(artifact.name))
        # A review step's artifact comes with the scan the step writes beside it
        # (see `write_scan`). A spec counts as clarified once it carries the section.
        if step == "analyze":
            write_scan(spec_dir, "analyze")
        elif step == "specify" and "## Clarifications" in artifact.read_text():
            write_scan(spec_dir, "clarify")
        return artifact

    def stage_upstream_of(step: str, tasks: str = "- [x] T001 done\n") -> None:
        """Create every artifact a step needs to be *reachable*.

        `_infer_steps` cascades: the first `○` marks everything after it `○` too,
        so a test that stages only the artifact it cares about asserts against a
        step the inference never reached. The failure is silent — the assertion
        sees a plausible symbol for the wrong reason.

        `specify` gets a spec carrying a `## Clarifications` section, because
        `clarify` reads `▶` without one and cascades just the same.

        A staged `tasks.md` gets a clean plan review beside the plan, for the
        same reason. Without one, `plan-review` holds `plan` with "no review
        recorded", and the cascade stops there.
        """
        order = ("brainstorm", "specify", "plan", "analyze", "decompose", "tasks")
        for name in order[: order.index(step) + 1]:
            if name == "specify":
                make_spec_artifact("specify", content=CLEAN_SPEC)
            elif name == "tasks":
                make_spec_artifact("tasks", content=tasks)
                write_plan_review(spec_dir)
            else:
                make_spec_artifact(name)

    return types.SimpleNamespace(
        agent_dir=agent_dir,
        spec_dir=spec_dir,
        repo_root=tmp_path,
        make_spec_artifact=make_spec_artifact,
        stage_upstream_of=stage_upstream_of,
        pre_opened=lambda: pre_opened(tmp_path, agent_dir),
    )


def payload_of(
    report: "PipelineReport", issue: str, branch: str, spec_dir: Path | None
) -> dict:
    """The exact dict `status_cmd` serialises, from a `PipelineReport` built
    with no CLI in the call — the half of FR-013a/FR-013b's union a fixture
    state can reach on its own.

    A hand transcription of the dict literal at `wfctl/cli.py:504`, kept in
    sync by `test_status_contract.py`'s live subprocess run rather than by
    this file: a key added to that literal and forgotten here is a path no
    fixture emits, and only the live half of the union catches it
    (423-the-promised-shape-is-a-shipped-data-file.md § Decision).
    """
    from wfctl._pipeline import STATUS_PAYLOAD_VERSION, warnings_payload

    return {
        "version": STATUS_PAYLOAD_VERSION,
        "issue": issue,
        "branch": branch,
        "spec_dir": str(spec_dir) if spec_dir is not None else None,
        "session_started": report.session_started,
        "session_open": report.session_open,
        "session_holder": report.session_holder,
        "current": report.current,
        "next_command": report.next_command,
        "auto": report.auto,
        "auto_approve": report.auto_approve,
        "steps": report.steps,
        "warnings": warnings_payload(report.warnings),
        "facts": [f._asdict() for f in report.facts],
        "stall": (
            None if report.stall is None
            else {
                "step": report.stall.step,
                "passes": report.stall.passes,
                "unchanged": list(report.stall.unchanged),
            }
        ),
        "attention": (
            None if report.attention is None
            else {
                "kind": report.attention.kind,
                "step": report.attention.step,
                "detail": report.attention.detail,
            }
        ),
        "no_spec": None if report.no_spec is None else report.no_spec._asdict(),
        "uncounted_approvals": [u._asdict() for u in report.uncounted_approvals],
    }


def _build_contract_fixtures() -> tuple[dict[str, "PipelineReport"], dict[str, dict]]:
    """The five named states FR-013a asks for, each a `PipelineReport` built
    through `build_report` against its own throwaway repo, paired with the
    exact payload `payload_of` would build from it.

    The repos themselves come from `wfctl._contract.fixture_states` rather
    than from logic duplicated in this file: `wfctl contract regenerate`
    needs the identical five states at runtime, in an installed tree with no
    `tests/` package to import from, so FR-014a's "the same union" is only
    true when both callers build it from one function — which has to live in
    `wfctl/`, the only package both sides can reach.

    Both dicts, rather than the reports alone: `payload_of` needs the
    `branch` and `spec_dir` each state carries, which live on the
    `FixtureRepo` and nowhere else once this function returns.

    Built once, at import time, rather than re-built per test: every consumer
    reads the same five reports, and none of them mutates one — a handful of
    `git init` calls is cheap next to the live `wfctl status --json` subprocess
    `test_status_contract.py` runs beside them.
    """
    from wfctl._contract import fixture_states
    from wfctl._pipeline import build_report

    reports: dict[str, object] = {}
    payloads: dict[str, dict] = {}
    for name, env in fixture_states().items():
        report = build_report(env.spec_dir, env.repo_root, env.agent_dir)
        reports[name] = report
        payloads[name] = payload_of(report, "423", env.branch, env.spec_dir)

    return reports, payloads


# Module scope, not a fixture: `test_status_contract.py` needs the union of
# every state's paths, computed once and shared, the same reasoning
# `_build_contract_fixtures` gives for building the reports once.
CONTRACT_FIXTURES: dict[str, "PipelineReport"]
CONTRACT_FIXTURE_PAYLOADS: dict[str, dict]
CONTRACT_FIXTURES, CONTRACT_FIXTURE_PAYLOADS = _build_contract_fixtures()


@pytest.fixture
def spec_tree(tmp_path: Path) -> Callable[..., Path]:
    """Build a feature dir holding exactly the named artifacts; return its path.

    `storyctl_dir` is the fixture for a command: it builds a repo, sets the env
    overrides, and stages every upstream artifact a step needs to be reachable.
    That staging is the wrong tool for a test about which state a step is *in* —
    it writes files the test never named, so the combination under assertion is
    not the combination on disk.

    Here the argument list is the whole input. `spec_tree("design.md")` is a
    feature that has brainstormed and nothing else, and there is no second place
    to look for what else got written. Suitable only for the pure inference
    functions, which take a directory and never resolve one.

    Content defaults to whatever `_default_body` gives the artifact: for most, a
    non-empty placeholder, because `_file_exists` treats an empty file as absent;
    for `spec.md` and `plan.md`, the smallest document their step accepts, because
    since #309 those two are read for their sections and a placeholder is not one.
    Pass `content=` for the artifacts whose text the test is actually about —
    `spec.md` (markers, the Clarifications section, missing sections), `plan.md`
    (missing sections) and `tasks.md` (checkbox tallies). An explicit `""` is
    honoured as the caller's choice, not treated as an omission.

    A review step's artifact brings its scan file, for the reason the default
    spec clears `clarify`: since #598 clarify, analyze, and plan review each hold
    until their scan is beside the artifact, and the scan is part of what the
    step writes. A clarified `spec.md` brings `scans/clarify.md`,
    `checklists/analysis-report.md` brings `scans/analyze.md`, and
    `plan-review.md` brings `scans/plan-review.md`. Pass `scans=False` for the
    case where the step skipped its scan.
    """
    def build(
        *names: str, content: dict[str, str] | None = None, scans: bool = True
    ) -> Path:
        feature = tmp_path / "specs" / "74-feature"
        feature.mkdir(parents=True, exist_ok=True)
        text = content or {}
        for name in (*names, *text):
            artifact = feature / name
            artifact.parent.mkdir(parents=True, exist_ok=True)
            body = text.get(name)
            artifact.write_text(_default_body(artifact.name) if body is None else body)
            step = _SCANNED_BY.get(name)
            if scans and step is not None and (
                step != "clarify" or "## Clarifications" in artifact.read_text()
            ):
                write_scan(feature, step)
        return feature

    return build


@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    """Minimal initialized git repo for tests needing real repo root resolution.

    No commit — `git_repo` is the variant for tests that need one.
    """
    return init_git(tmp_path)


@pytest.fixture
def declaring_repo(tmp_path: Path) -> types.SimpleNamespace:
    """A repo that can carry a `wfctl.json` `steps` block, for `_declared` and
    `wfctl check config`.

    Separate from `storyctl_dir`: the declared-pass tests exercise `_declared`
    and the check command directly against a repo root, and need neither the
    state dir nor the env overrides that fixture sets up for command-level
    pipeline tests.
    """
    root = git_repo(tmp_path)

    def write_config(steps: dict) -> None:
        (root / "wfctl.json").write_text(json.dumps({"steps": steps}, indent=2))

    def install_command(name: str) -> None:
        """Seed `.agents/commands/<name>.md`, so a declared command resolves
        installed. Absence is the other reachable state — a test wanting it
        simply does not call this.
        """
        commands = root / ".agents" / "commands"
        commands.mkdir(parents=True, exist_ok=True)
        (commands / f"{name.lstrip('/')}.md").write_text(f"# {name}\n")

    return types.SimpleNamespace(
        root=root, write_config=write_config, install_command=install_command
    )


def write_domain_page(
    arch: Path, contexts: str, *, outside: str = "", stem: str = "wfctl", state: str = "accepted"
) -> Path:
    """An accepted domain page carrying a name list, which is what turns the
    per-context check on (#649). Without one a repo keeps the general check."""
    domain = arch / "domain"
    domain.mkdir(parents=True, exist_ok=True)
    lines = [f"# {stem}", "", f"State: {state}", f"Contexts: {contexts}"]
    if outside:
        lines.append(f"Outside parties: {outside}")
    path = domain / f"{stem}.md"
    path.write_text("\n".join(lines) + "\n\n## Body\n\ntext\n")
    return path


def branch_design(contexts: str | None, title: str = "A change") -> str:
    """A `design.md` whose header lists `contexts`, or has no such line."""
    line = f"Contexts: {contexts}\n" if contexts is not None else ""
    return f"# {title}\n\n{line}\n## Body\n\ntext\n"


@pytest.fixture
def prompted_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> types.SimpleNamespace:
    """A repository where Claude Code would ask before each person-only command.

    Its settings file holds every rule `PROMPTED` builds, auto-approve is off,
    and `run` sends a payload naming Claude Code's `Bash` tool through the
    guard. Each test then breaks the one condition it is about:
    `auto_approve(True)`, `drop_rule(text)`, or `run(command, tool=…)`.
    """
    from wfctl.evidence import PROMPTED
    from wfctl.guard import _hook

    repo = git_repo(tmp_path / "repo")
    state = use_state_folder(monkeypatch, tmp_path / "state", repo, resolve_branch(repo))
    give_id(repo, resolve_branch(repo))
    settings = repo / ".claude" / "settings.json"
    settings.parent.mkdir()
    rules = [f"Bash({e.text}:*)" for e in PROMPTED]

    def write_rules() -> None:
        settings.write_text(json.dumps({"permissions": {"ask": rules}}))

    def drop_rule(text: str) -> None:
        rules.remove(f"Bash({text}:*)")
        write_rules()

    def auto_approve(on: bool) -> None:
        (state / "mode.json").write_text(MODE_ON if on else '{"auto_approve": false}')

    def run(
        command: str, tool: str | None = "Bash", mode: str | None = "default",
    ) -> tuple[int, str]:
        payload: dict[str, object] = {"tool_input": {"command": command}, "cwd": str(repo)}
        if tool is not None:
            payload["tool_name"] = tool
        if mode is not None:
            payload["permission_mode"] = mode
        code = _hook.worktree_guard(json.dumps(payload).encode())
        return code, capsys.readouterr().err

    write_rules()
    return types.SimpleNamespace(
        root=repo, settings=settings, run=run, drop_rule=drop_rule, auto_approve=auto_approve,
    )


@pytest.fixture
def shared_worktrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> types.SimpleNamespace:
    """Two real worktrees, `11-aaa` and `22-bbb`, on one commit, sharing one
    `WFCTL_STATE_DIR`.

    The shared commit matters. A sign-off or a verify on one branch that reached
    the other through the folder would cover it there, so a test on two separate
    commits would pass with the folders still mixed.

    `use(branch)` moves into that branch's worktree, and `run(branch, *args)`
    runs a command there. Each worktree presents its own session ID, as two
    agents in two panes do.
    """
    from typer.testing import CliRunner

    from tests.test_review import commit, git, review_repo
    from wfctl.cli import app

    repo = review_repo(tmp_path, monkeypatch)
    folder = tmp_path / "shared"
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("WFCTL_STATE_DIR", str(folder))
    git(repo, "checkout", "-q", "main")
    paths = {"11-aaa": tmp_path / "wt-11", "22-bbb": tmp_path / "wt-22"}
    git(repo, "worktree", "add", "-q", "-b", "11-aaa", str(paths["11-aaa"]), "main")
    head = commit(paths["11-aaa"], "shared")
    git(repo, "worktree", "add", "-q", "-b", "22-bbb", str(paths["22-bbb"]), "11-aaa")

    def use(branch: str) -> Path:
        monkeypatch.chdir(paths[branch])
        monkeypatch.setenv("WFCTL_SESSION_ID", f"session-{branch}")
        return paths[branch]

    def run(branch: str, *args: str, input: str | None = None) -> object:
        use(branch)
        return CliRunner().invoke(app, list(args), input=input)

    return types.SimpleNamespace(
        repo=repo, folder=folder, head=head, paths=paths, use=use, run=run,
    )
