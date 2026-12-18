"""May a session open in this worktree, given the issue its branch names?

`wfctl start` asks before it writes anything
(`session-start-worktree-requires-open-issue`). The question is split in two
(`docs/architecture/design/497-issue-check-is-a-pure-verdict.md`): `gather`
does all the IO and returns what git, the manifests and the tracker said, and
`decide` turns those facts into a verdict without touching anything. The order
the questions are settled in lives in `decide` alone, so a new outcome is a row
there and a test beside it.
"""
from __future__ import annotations

import dataclasses
import enum
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from wfctl import core, tracker


class Outcome(enum.Enum):
    MAIN_CHECKOUT = "main_checkout"
    TRUNK = "trunk"
    NO_INSTALL = "no_install"
    NO_TRACKER = "no_tracker"
    DETACHED = "detached"
    NO_KEY = "no_key"
    CLOSED = "closed"
    MISSING = "missing"
    OPEN = "open"
    KEY_ONLY = "key_only"
    NO_ANSWER = "no_answer"


@dataclass(frozen=True)
class Facts:
    """What `gather` found. Nothing here is inferred from another field.

    The tracker's three fields default to "not asked": `gather` fills them only
    when the local facts leave the verdict open, so an exempt checkout pays for
    no network call.
    """

    linked: bool
    on_trunk: bool
    installed_here: bool
    # None where there is no main checkout to look in, which is a bare layout.
    installed_in_main: bool | None
    bare: bool
    agent: str | None
    base_source: str | None
    # How to start the wfctl running now: `wfctl`, or `uv run …` for a working copy.
    runner: str
    tracker_configured: bool
    detached: bool
    branch: str
    key: str | None
    state: str | None = None
    state_declined: bool = False
    state_detail: str | None = None


Action = Literal["proceed", "warn", "refuse"]


@dataclass(frozen=True)
class Verdict:
    outcome: Outcome
    action: Action
    lines: tuple[str, ...] = ()


def _refuse(outcome: Outcome, *lines: str) -> Verdict:
    return Verdict(outcome, "refuse", lines)


def _install_command(facts: Facts) -> str:
    """What `post_create` would have run here.

    Two questions, answered separately. Which wfctl runs is `runner`, since a
    bare `wfctl` beside a working copy is the release, and following it
    installs the release's skills over the checkout being tested. Which bundle
    it installs is `--from`, carried only when the main checkout recorded a
    source. `--agent` only from `WFCTL_AGENT` (`no-hardcoded-agent`).
    """
    command = f"{facts.runner} install-skills"
    if facts.agent:
        command += f' --agent "{facts.agent}"'
    if facts.base_source:
        command += f" --from {shlex.quote(facts.base_source)}"
    return command


def _local_verdict(facts: Facts) -> Verdict | None:
    """The rows the checkout alone can settle, or None when the tracker must be asked.

    Separate from `decide` so that `gather` can ask it whether a tracker call is
    needed at all, without a second copy of the order to drift from this one.
    """
    if not facts.linked:
        return Verdict(Outcome.MAIN_CHECKOUT, "proceed")
    # What the main-checkout row protects is working on trunk, and a bare layout
    # has no main checkout: its `main` is a linked worktree like any other.
    if facts.on_trunk:
        return Verdict(Outcome.TRUNK, "proceed")
    # Before the tracker row: a worktree with no install has no tracker config of
    # its own, and would otherwise pass as a repository that never chose one. A
    # main checkout with an install is how a worktree `post_create` never ran in
    # is told from a repository that never installed wfctl; a bare layout has no
    # main checkout to ask, so there the absence is enough.
    if not facts.installed_here and (facts.installed_in_main or facts.bare):
        return _refuse(
            Outcome.NO_INSTALL,
            "✗ this worktree has no wfctl install — it was not made by `workmux add`, so it",
            "  has no skills and no tracker config to check its issue against.",
            f"    {_install_command(facts)}",
            "  then run `wfctl start` again.",
        )
    if not facts.tracker_configured:
        return Verdict(Outcome.NO_TRACKER, "proceed")
    # Before the key: wfctl substitutes the short hash for a missing branch name,
    # and an all-digit hash parses as an issue key.
    if facts.detached:
        return _refuse(
            Outcome.DETACHED,
            "✗ this worktree is on a detached HEAD — it names no branch, so no issue.",
            "  Switch to the branch this worktree works on:",
            "    git switch <key>-<slug>",
            "  then run `wfctl start` again.",
        )
    if facts.key is None:
        return _refuse(
            Outcome.NO_KEY,
            f"✗ '{facts.branch}' names no issue — every worktree works against one.",
            "  Open an issue, then rename the branch to start with its key:",
            f"    git branch -m <key>-{facts.branch}",
        )
    return None


def decide(facts: Facts) -> Verdict:
    """The first row whose condition holds decides. Pure."""
    local = _local_verdict(facts)
    if local is not None:
        return local
    if facts.state_declined:
        return Verdict(Outcome.KEY_ONLY, "proceed")
    # No network, an expired token, a rate limit, a timeout. A session that
    # cannot start offline is the worse failure, and the `post_create` hooks
    # already take that stance with `|| true`.
    if facts.state is None:
        reason = (facts.state_detail or "no reason given").splitlines()[0]
        return Verdict(Outcome.NO_ANSWER, "warn", (
            f"⚠ could not ask the tracker whether #{facts.key} is open ({reason})"
            " — starting anyway",
        ))
    if facts.state == "closed":
        return _refuse(
            Outcome.CLOSED,
            f"✗ #{facts.key} is closed — this worktree works against an issue that is not open.",
            "  Reopen it, or open a new issue and rename the branch to start with its key.",
        )
    # A pull request number arrives here too: the backend reports it as missing.
    if facts.state == "missing":
        return _refuse(
            Outcome.MISSING,
            f"✗ #{facts.key} is not an issue in this tracker.",
            "  Open one, then rename the branch to start with its key.",
        )
    return Verdict(Outcome.OPEN, "proceed")


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """`cwd=repo_root` on every call: the suite runs inside a linked worktree and
    points `WFCTL_REPO_ROOT` elsewhere, so a call without it reads the wrong repo."""
    return subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True)


def _is_linked(repo_root: Path) -> bool:
    """Is `repo_root` a linked worktree rather than the checkout holding the repo?

    Asked of git rather than of `main_checkout()`, which returns None for the
    main checkout and for a bare layout's worktrees alike. A git call that fails
    reads as not linked: `start` has already found a repository by this point,
    and a git error is no evidence about the issue.
    """
    r = _git(repo_root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    # splitlines(), not split(): git prints one path per line, and a path
    # containing a space split on any whitespace, which read every such
    # worktree as the main checkout and turned the whole check off.
    lines = r.stdout.splitlines()
    if r.returncode != 0 or len(lines) != 2:
        return False
    git_dir, common_dir = (Path(p).resolve() for p in lines)
    return git_dir != common_dir


def _on_trunk(repo_root: Path, branch: str) -> bool:
    """`trunk_branch` answers `origin/main` when the remote publishes its HEAD,
    and a local branch is never named that."""
    trunk = core.trunk_branch(repo_root)
    if trunk is None:
        return False
    return branch == trunk.removeprefix("origin/")


def _installed(root: Path) -> bool:
    """Is a layer actually on disk here, not only recorded?

    The manifest alone is not proof: `.wf-skills-manifest.json` is gitignored
    by convention, but a repo can commit one anyway (AGENTS.md), and a raw
    `git worktree add` then copies that tracked file into a worktree whose
    gitignored `.agents/` was never installed. Reading the manifest alone
    would read that worktree as installed and skip the NO_INSTALL refusal
    Story 3 exists to give it. `core.BASE_SKILL_ROOT` is the always-
    installed base layer's destination, gitignored the same way `.agents/`
    itself is, so its presence is evidence installation actually ran.
    """
    return (root / core.MANIFEST_PATH).exists() and (
        root / core.BASE_SKILL_ROOT
    ).is_dir()


def _base_source(root: Path) -> str | None:
    """The source the main checkout's base layer was installed from, if recorded.

    Read for the remedy's `--from` and nothing else, so a manifest that will not
    parse costs the flag rather than a traceback out of `start`.
    """
    try:
        base = core.load_manifest(root).get("base")
    except ValueError:
        return None
    source = base.get("source") if isinstance(base, dict) else None
    return source if isinstance(source, str) else None


def names_no_issue(repo_root: Path, branch: str) -> bool:
    """Does this worktree's branch lack the issue key `start` would refuse it for?

    Review rounds are counted under the branch's issue key, and a branch with no
    key falls back to a folder of its own, which starts empty. This is the same
    test `start` applies, without the tracker call, so a rename to a keyless
    name can't reset the count (`review-round-issue-key`).
    """
    pattern = tracker.configured_key_pattern(repo_root)
    if pattern is None or not _is_linked(repo_root) or _on_trunk(repo_root, branch):
        return False
    # Before the key test, as `_local_verdict` does: a detached HEAD has no
    # branch, and `resolve_branch` hands back the short hash, which parses as a
    # key when every character is a digit.
    if core.is_detached(repo_root):
        return True
    return core.extract_issue_key(branch, pattern) == "unknown"


def gather(repo_root: Path, branch: str, runner: str) -> Facts:
    """Everything `decide` reads, asked of git, the manifests and the tracker.

    `runner` is how a printed remedy starts the wfctl running now. The caller
    passes it in because the install and drift context works it out, and the
    Context Map draws no arrow from that context to this one.
    """
    pattern = tracker.configured_key_pattern(repo_root)
    key = core.extract_issue_key(branch, pattern) if pattern is not None else "unknown"
    main = core.main_checkout(repo_root)
    facts = Facts(
        linked=_is_linked(repo_root),
        on_trunk=_on_trunk(repo_root, branch),
        installed_here=_installed(repo_root),
        installed_in_main=_installed(main) if main is not None else None,
        bare=core.is_bare_layout(repo_root),
        agent=os.environ.get("WFCTL_AGENT") or None,
        base_source=_base_source(main) if main is not None else None,
        runner=runner,
        tracker_configured=pattern is not None,
        detached=core.is_detached(repo_root),
        branch=branch,
        key=None if key == "unknown" else key,
    )
    if _local_verdict(facts) is not None:
        return facts
    assert facts.key is not None, "_local_verdict refuses a branch with no key"
    state, detail = tracker.read_state(repo_root, facts.key)
    return dataclasses.replace(
        facts, state=state, state_declined=state is None and detail is None,
        state_detail=detail,
    )
