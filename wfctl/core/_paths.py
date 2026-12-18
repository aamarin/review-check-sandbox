"""Path resolution for wfctl state, branch, spec dir, and repo root."""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import NamedTuple

from ._manifest import load_manifest


STATE_DIR_OVERRIDE = "WFCTL_STATE_DIR"
_BRANCH_OVERRIDE = "WFCTL_BRANCH"
SPEC_DIR_OVERRIDE = "WFCTL_SPEC_DIR"
_ARCH_DIR_OVERRIDE = "WFCTL_ARCH_DIR"
_REPO_ROOT_OVERRIDE = "WFCTL_REPO_ROOT"

# Default issue-key shape: a plain leading number (GitHub / stock spec-kit).
# Trackers with non-numeric keys override this via "key_pattern" in their config.
DEFAULT_KEY_PATTERN = r"\d+"

# Prefix, not a whole line: a heading that deviates from the template
# ("Issue Grouping Map (revised)") would otherwise read as claiming no issues at
# all, so every sub-issue the map names loses its only route to the epic — a
# typo turning a decomposed feature back into an unresolved one.
_GROUPING_HEADING = re.compile(r"^#+[ \t]*Issue Grouping Map", re.M)


def extract_issue_key(branch: str, pattern: str) -> str:
    """Pull the issue key off the front of a branch name; 'unknown' if none.

    The key is `pattern` anchored at the start, with an *optional* slug: it may
    stand alone (`342`) or be followed by a `-`/`_` separator (`342-foo`,
    `PROJ-123_bar`). A bad pattern degrades to no match, never raises.
    """
    try:
        m = re.match(rf"^({pattern})(?:[-_]|$)", branch)
    except re.error:
        return "unknown"
    return m.group(1) if m else "unknown"


def get_repo_root() -> Path:
    """Return git repo root; raises SystemExit(1) if not in a git repo."""
    override = os.environ.get(_REPO_ROOT_OVERRIDE)
    if override:
        return Path(override)
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, check=True,
        )
        return Path(result.stdout.strip())
    except subprocess.CalledProcessError:
        raise SystemExit("wfctl: not a git repository")


def resolve_branch(repo_root: Path, timeout: float | None = None) -> str:
    """Return branch name: WFCTL_BRANCH → git → short SHA → 'detached'.

    A `timeout` that expires raises rather than reading as 'detached'. The
    review check passes one, and a fallback name there would have it judge
    records that belong to no branch anyone has checked out.
    """
    override = os.environ.get(_BRANCH_OVERRIDE)
    if override:
        return override
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, check=True,
            cwd=repo_root, timeout=timeout,
        )
        branch = result.stdout.strip()
        if branch:
            return branch
        # Detached HEAD — return short SHA
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, check=True,
            cwd=repo_root, timeout=timeout,
        )
        return r.stdout.strip() or "detached"
    except subprocess.CalledProcessError:
        return "detached"


def is_detached(repo_root: Path) -> bool:
    """HEAD names no branch, and nobody named one through `WFCTL_BRANCH`.

    The question `resolve_branch` answers around rather than reports: it hands
    back the short hash in place of a branch name, and an all-digit hash then
    parses as an issue key. A caller that needs to know the branch is real asks
    here instead of reading that name.
    """
    if os.environ.get(_BRANCH_OVERRIDE):
        return False
    r = subprocess.run(
        ["git", "symbolic-ref", "-q", "HEAD"], cwd=repo_root, capture_output=True,
    )
    return r.returncode != 0


def is_bare_layout(repo_root: Path, timeout: float | None = None) -> bool:
    """Is this checkout a worktree of a bare repository, where none is the main one?"""
    r = subprocess.run(
        ["git", "config", "--bool", "core.bare"], cwd=repo_root, capture_output=True, text=True,
        timeout=timeout,
    )
    return r.stdout.strip() == "true"


def _bare_head(repo_root: Path, timeout: float | None = None) -> str | None:
    """The branch a bare repository's own HEAD names, or None outside a bare layout."""
    if not is_bare_layout(repo_root, timeout=timeout):
        return None
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=repo_root, capture_output=True, text=True, timeout=timeout,
    )
    if common.returncode != 0:
        return None
    git_dir = common.stdout.strip()
    head = subprocess.run(
        ["git", f"--git-dir={git_dir}", "symbolic-ref", "--short", "HEAD"],
        capture_output=True, text=True, timeout=timeout,
    )
    branch = head.stdout.strip() if head.returncode == 0 else ""
    if not branch:
        return None
    # `HEAD` names whatever branch existed when the bare repository was made
    # (`git init --bare` defaults to `master`) and is never moved when the
    # default branch changes afterwards, so the name it holds can be one
    # nothing points at any more. Returning it unchecked regressed trunk
    # detection below the name guess it replaced: a `main` worktree, with no
    # `master` left, was refused as naming no issue.
    exists = subprocess.run(
        ["git", f"--git-dir={git_dir}", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True, timeout=timeout,
    )
    return branch if exists.returncode == 0 else None


# Spelled out rather than imported from `_verify`, which sits a band above this
# module and loads rich at import. `hook session-restart` imports this module on
# a path that must load neither, and `test_restart_hook_cli` is what says so.
_CONFIG_PATH = "wfctl.json"
TRUNK_KEY = "trunk"


def declared_trunk(repo_root: Path) -> tuple[str | None, list[str]]:
    """Return (the branch `wfctl.json` names as trunk, problems). Both empty
    means the repository declares none.

    A declaration that is present but unusable comes back as a problem and no
    name, never as "none declared". `trunk_branch` reads the difference: the
    first falls through to discovery, and the second must not, because a
    declaration wfctl drops without saying so is indistinguishable to its author
    from one wfctl never read.

    A file that will not parse, or whose top level is not an object, is "none
    declared" rather than a problem here.
    `doctor` and `check config` both report it already, and this reader runs
    inside `start` and `status`, where a third copy of the same finding is not
    what anyone asked for.
    """
    path = repo_root / _CONFIG_PATH
    if not path.exists():
        return None, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, []
    if not isinstance(data, dict):
        return None, []
    # Presence, not value: `"trunk": null` is a declaration that names nothing,
    # and `.get` would read it as the key being absent and let discovery answer.
    if TRUNK_KEY not in data:
        return None, []
    declared = data[TRUNK_KEY]
    if not isinstance(declared, str) or not declared.strip():
        return None, [f"'{TRUNK_KEY}' must be a branch name, such as \"main\""]
    return declared, []


def resolve_declared(repo_root: Path, name: str, timeout: float | None = None) -> str | None:
    """The revision a declared branch name stands for: `origin/<name>` when the
    remote has it, else the local branch, else None.

    The declaration names a plain branch, and the remote-tracking form wins
    because it is what discovery already hands back from `origin/HEAD`. Used
    verbatim, `"trunk": "main"` would diff against a local `main` that can sit
    behind `origin/main`, so declaring the trunk discovery already found would
    change which commits `touched_on_this_branch` compares, and records already
    on trunk would read as this branch's. A bare clone keeps no remote-tracking
    refs by default, so there the local branch is the answer.

    `show-ref --verify` rather than `rev-parse --verify`: the latter parses a
    revision expression, so `"main~1"` would resolve to an ancestor commit and
    pass for a branch name. `show-ref` accepts only a ref that exists by that
    exact name.

    `HEAD` is refused by name. A clone carries `refs/remotes/origin/HEAD`, a
    symbolic ref to the remote's default branch, so `show-ref` finds it and
    `"trunk": "HEAD"` would pass as a branch while naming whatever discovery
    guessed, which is the answer a declaration exists to overrule.
    """
    if name == "HEAD":
        return None
    for ref, answer in (
        (f"refs/remotes/origin/{name}", f"origin/{name}"),
        (f"refs/heads/{name}", name),
    ):
        if subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", ref],
            cwd=repo_root, capture_output=True, timeout=timeout,
        ).returncode == 0:
            return answer
    return None


def declared_trunk_problems(repo_root: Path) -> list[str]:
    """Everything wrong with the repository's trunk declaration, for `check config`."""
    name, problems = declared_trunk(repo_root)
    if name is not None and resolve_declared(repo_root, name) is None:
        problems.append(
            f"'{TRUNK_KEY}' names '{name}', which is neither a "
            "local branch nor a branch on origin"
        )
    return problems


SECURITY_FINDINGS_KEY = "file_security_findings"


def security_findings_problems(repo_root: Path) -> list[str]:
    """What's wrong with the working tree's setting, for `check config`."""
    return boolean_setting_problems(repo_root, SECURITY_FINDINGS_KEY)


def boolean_setting_problems(repo_root: Path, key: str) -> list[str]:
    """What's wrong with `key` in the working tree's `wfctl.json`, when it has
    to be `true` or `false`.

    `"yes"` and `1` read as on to a person and as neither to wfctl, so they
    come back as a problem rather than as off, which would make a maintainer
    who meant on find out from a refusal. A missing key is off and no problem.
    An unreadable file is left to the readers that already report it, the same
    way `declared_trunk` leaves it."""
    path = repo_root / _CONFIG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict) or key not in data or isinstance(data[key], bool):
        return []
    return [f"{key} must be true or false"]


DESIGN_RECORD_CHECKS_KEY = "design_record_checks"


def design_record_checks(repo_root: Path) -> tuple[bool, list[str]]:
    """Return (whether the two brainstorm checks run, problems with the setting).

    The checks hold a branch when git can't say whether it wrote a record, and
    a repository whose arch root is outside the tree is one where git never
    can. `"off"` settles that for every branch. A design exception settles it
    for one, since it lives in the spec folder and git isn't asked.

    Anything but `"off"` reads as on, a typo included, so a mistake never turns
    a check off. The typo comes back as a problem for `check config`. A file
    that won't parse is "on" with no problem, as in `declared_trunk`: `doctor`
    and `check config` report that already.
    """
    path = repo_root / _CONFIG_PATH
    if not path.exists():
        return True, []
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return True, []
    if not isinstance(data, dict) or DESIGN_RECORD_CHECKS_KEY not in data:
        return True, []
    value = data[DESIGN_RECORD_CHECKS_KEY]
    if value == "off":
        return False, []
    if value == "on":
        return True, []
    return True, [f"'{DESIGN_RECORD_CHECKS_KEY}' is {value!r}; use \"on\" or \"off\""]


def design_record_checks_problems(repo_root: Path) -> list[str]:
    """Everything wrong with the setting, for `check config`.

    An arch root outside the tree with the checks on is a problem rather than a
    choice, because git can't see that folder and every branch would be held at
    brainstorm. A repository that keeps its arch root there declares it in the
    manifest or `WFCTL_ARCH_DIR` and may have no `wfctl.json` at all, which is
    why `check config` asks this before it looks for one.
    """
    on, problems = design_record_checks(repo_root)
    if on and not is_in_tree(arch_root(repo_root), repo_root):
        problems.append(
            "the architecture folder is outside the project, so git can't check "
            "it, and every branch will be held at brainstorm; set "
            f"\"{DESIGN_RECORD_CHECKS_KEY}\": \"off\""
        )
    return problems


def trunk_branch(repo_root: Path, timeout: float | None = None) -> str | None:
    """The repo's trunk: the branch `wfctl.json` declares, else origin/HEAD when
    the remote publishes it, then a bare repository's own HEAD, else the first
    local main/master/dev that exists. None when nothing looks like one.

    The declaration comes first because a repository that declares its trunk is
    correcting discovery, and one read only where discovery failed would correct
    nothing. A declaration that names no branch, or is not a name at all, answers
    None rather than falling through: discovery is the answer the author wrote
    the declaration to overrule, and `check config` is where they learn it is
    broken.

    The bare HEAD is there because a bare clone records no origin/HEAD, so a
    bare layout otherwise always falls through to the name guess, and a repo
    whose trunk is `dev` but which also carries `main` is read as trunk `main`.
    It is read only when `core.bare` says the layout is bare: in a normal layout
    the shared HEAD is whatever the main checkout has checked out, which can be a
    feature branch. `core.bare` rather than `rev-parse --is-bare-repository`,
    which answers false from inside a bare layout's worktree. Both discovered
    sources are as stale as the clone, and a changed default reaches them only
    through a fresh clone; the declaration is the one source that moves when
    the repository says so.
    """
    name, problems = declared_trunk(repo_root)
    if problems:
        return None
    if name is not None:
        return resolve_declared(repo_root, name, timeout=timeout)
    head = subprocess.run(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo_root, capture_output=True, text=True, timeout=timeout,
    )
    if head.returncode == 0 and head.stdout.strip():
        return head.stdout.strip()
    bare = _bare_head(repo_root, timeout=timeout)
    if bare is not None:
        return bare
    for name in ("main", "master", "dev"):
        if subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", name],
            cwd=repo_root, capture_output=True, timeout=timeout,
        ).returncode == 0:
            return name
    return None


def _manifest_root(base: Path, key: str) -> Path | None:
    """The root `key` declares in the manifest at `base`, or None.

    A relative value anchors to `base` — the directory of the manifest that
    declared it — never the cwd, so one relative value means one shared location
    from every worktree. An empty value counts as not declared.

    Raises when the manifest exists but cannot be parsed. A malformed manifest is
    a broken repo, not a missing setting: defaulting silently would put specs
    back inside the worktree with no signal, which is the failure this exists to
    remove.
    """
    value = load_manifest(base).get(key)
    if not value:
        return None
    declared = Path(value).expanduser()
    return declared if declared.is_absolute() else (base / declared).resolve()


def worktree_branches(repo_root: Path) -> list[str]:
    """Branch names checked out across every worktree of this repo.

    Parsed as whole records rather than by scanning for `branch` lines, because
    a record says more than which branch it holds. A worktree whose directory
    was deleted outside `git worktree remove` keeps its entry and its branch,
    with `prunable` alongside — reading the branch alone reports a checkout that
    is not there, and a caller asking "is anyone else on this issue" then gets a
    yes that never becomes a no.

    Detached worktrees contribute nothing — `--porcelain` prints `detached`
    instead of a `branch` line — and a repo git cannot answer for returns an
    empty list. Both degrade the same way, to "nobody else", which is the answer
    that lets a caller act; the callers here are hooks that must not become
    gates. `prunable` degrades that way too, which is why it is dropped rather
    than counted.
    """
    result = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo_root, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    branches = []
    for record in result.stdout.split("\n\n"):
        fields = {}
        for line in record.splitlines():
            if line:
                key, _, value = line.partition(" ")
                fields[key] = value
        if "prunable" in fields:
            continue
        ref = fields.get("branch")
        if ref:
            branches.append(ref.removeprefix("refs/heads/"))
    return branches


def main_checkout(repo_root: Path) -> Path | None:
    """The project's main checkout as seen from `repo_root`, or None.

    None when `repo_root` *is* the main checkout (nothing to fall back to) and
    when the layout has no identifiable one.

    ponytail: identifies a main checkout only when the git common dir is named
    exactly `.git` — the standard non-bare layout. In a bare or separate-gitdir
    layout the common dir is `<name>.git` and its parent is a container
    directory that may hold an unrelated project's manifest; reading that would
    silently apply another repo's spec root, which is worse than not resolving.
    Those layouts get no fallback. If they ever need one, the upgrade path is
    `git rev-parse --is-bare-repository` plus an explicit setting, not loosening
    this check.
    """
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=repo_root, capture_output=True, text=True,
    )
    if common.returncode != 0 or not common.stdout.strip():
        return None
    # Relative ('.git') from the main checkout, absolute from a worktree.
    git_dir = (repo_root / common.stdout.strip()).resolve()
    if git_dir.name != ".git":
        return None
    parent = git_dir.parent
    return None if parent == repo_root.resolve() else parent


def is_main_checkout(repo_root: Path) -> bool:
    """Is `repo_root` the project's own checkout, and not a linked worktree?

    `main_checkout` answers None for both the main checkout and a layout with no
    main checkout at all, so it can't tell them apart. A removal needs the
    difference: run in the main checkout there is nothing to copy out, and in a
    bare layout the spec files have to be saved with the rest.

    In a linked worktree `.git` is a file, and the common dir is somewhere else.
    In the main checkout the common dir is its own `.git`.
    """
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=repo_root, capture_output=True, text=True,
    )
    if common.returncode != 0 or not common.stdout.strip():
        return False
    return (repo_root / common.stdout.strip()).resolve() == (repo_root / ".git").resolve()


def _root_declaration(repo_root: Path, key: str) -> tuple[Path, Path] | None:
    """`(root, declaring dir)` for the nearest manifest declaring `key`.

    The one walk both the resolver and its reporting command use, so what
    resolves and what gets reported as its source cannot drift apart — the
    report exists to answer "where did this come from", and a second copy of the
    rule is how that answer goes quietly wrong.

    Deliberately not a loop over `(repo_root, main_checkout(repo_root))`: that
    tuple evaluates `main_checkout` eagerly, spawning a `git rev-parse` even when
    this repo's own manifest answers. `feature-paths` runs on every speckit
    script invocation, so the saved subprocess is worth the extra branch.
    """
    declared = _manifest_root(repo_root, key)
    if declared is not None:
        return declared, repo_root
    main = main_checkout(repo_root)
    if main is not None:
        declared = _manifest_root(main, key)
        if declared is not None:
            return declared, main
    return None


def spec_root_declaration(repo_root: Path) -> tuple[Path, Path] | None:
    """`(root, declaring dir)` for the nearest manifest declaring `spec_root`."""
    return _root_declaration(repo_root, "spec_root")


def arch_root_declaration(repo_root: Path) -> tuple[Path, Path] | None:
    """`(root, declaring dir)` for the nearest manifest declaring `arch_root`."""
    return _root_declaration(repo_root, "arch_root")


def spec_root(repo_root: Path) -> Path:
    """The directory this repo's spec dirs live under.

    WFCTL_SPEC_DIR → `spec_root` in this repo's manifest → `spec_root` in the
    main checkout's manifest → `repo_root/specs`. The env var stays a
    per-invocation escape hatch: it is process-global, so exporting it from a
    shell profile would redirect every repo wfctl touches. The manifest is
    already per-repo, which is why the persistent setting lives there.

    The main checkout is consulted because the manifest is gitignored and
    `install-skills` regenerates it in every fresh worktree — so a
    worktree-local setting cannot exist at the moment the pipeline first runs
    there. Without that fallback the setting is unreachable exactly when it
    matters, and specs land in the worktree and die with it.

    The single decision point for both call sites — `resolve_spec_dir` (which
    locates existing spec dirs) and `feature_paths_cmd` (which names the one to
    create). They disagreed before: reads honored the override, creates were
    hardcoded, so specs could be read from outside the repo but never written
    there.

    ponytail: never checks that the root exists, and never creates it. A
    not-yet-existing directory is exactly the case that broke the create path —
    `resolve_spec_dir` returns None for it, and the hardcoded fallback took over.
    Adding a check back would rebuild the bug; `setup-plan.sh` already mkdir -p's
    the feature dir when it writes there.
    """
    override = os.environ.get(SPEC_DIR_OVERRIDE)
    if override:
        return Path(override)
    found = spec_root_declaration(repo_root)
    return found[0] if found is not None else repo_root / "specs"


def arch_root(repo_root: Path) -> Path:
    """The directory this repo's architecture records live under.

    WFCTL_ARCH_DIR → `arch_root` in this repo's manifest → `arch_root` in the
    main checkout's manifest → `repo_root/docs/architecture`. Same order and
    same reasoning as `spec_root`, including its rule that resolution neither
    checks the root exists nor creates it — a repo has no records until it
    writes its first one, and the existence check is what broke the spec-root
    create path.

    The default differs from `spec_root`'s in kind, not just in name: specs are
    working artifacts a repo may well want outside the tree, while a record is
    the constraint the code is written under. In-tree keeps the two in one
    commit and puts them in front of anyone who clones. Out-of-tree is honoured,
    but `wfctl arch-root` names what it costs.
    """
    override = os.environ.get(_ARCH_DIR_OVERRIDE)
    if override:
        # Anchored to the repo, never the cwd — the same rule `_manifest_root`
        # applies to a declared relative value. Left raw, one setting would name
        # a different directory per shell, and `arch-root` would report a root
        # inside the tree or outside it depending on where it was run.
        declared = Path(override).expanduser()
        return declared if declared.is_absolute() else repo_root / declared
    found = arch_root_declaration(repo_root)
    return found[0] if found is not None else repo_root / "docs" / "architecture"


# The folder holding what a review step's scan covered, rather than what a run
# decided (#307). Clarify, plan review, and analyze write theirs under the spec
# folder (`scans-live-in-spec-folder`, #598), and `spec_scan` names that path.
# The arch-root subtree of the same name still holds the scans of evaluations
# and spikes, which run no pipeline step, so it stays on `non_record_subtrees`:
# the readers of the arch root still have to agree that it is not a record.
SCANS_DIR = "scans"


def spec_scan(spec_dir: Path, step: str) -> Path:
    """The scan file a pipeline step writes, beside the files it reviewed.

    One function rather than the path spelled at each caller, because the step
    readers and `step sign-off` must agree on it: a sign-off written to one
    name and read from another would leave the pass held on a scan that exists.
    The issue key is left out of the name since the spec folder already carries it.
    """
    return spec_dir / SCANS_DIR / f"{step}.md"


# The arch-root subtree holding an implementation note — prose saying why one
# mechanism was picked over a cheaper one, written during level 4 (#370). It
# decides nothing either, so it reaches the readers below for `scans/`' reason
# and has to be dropped for it.
IMPLEMENTATION_DIR = "implementation"

# The arch-root subtree where wfctl 0.23.0 and older wrote `arch none`'s
# declaration. Design exceptions now live in the spec folder
# (`design-exceptions-live-with-specs`), but an older wfctl still writes here,
# and the file stays on disk in a repo that ran one. It decides nothing a
# record decides, so it is excluded like `scans/`: counted, a stale declaration
# would answer the design gate for a branch that never answered it (FR-007).
DECLARATIONS_DIR = "declarations"

# The arch-root subtree where wfctl 0.21.0 to 0.23.0 wrote `step none`'s claim,
# one folder per branch. Pass exceptions now live in the spec folder too, but
# an older wfctl on PATH still writes here, so it is excluded for the reason
# `declarations/` is.
STEP_CLAIMS_DIR = "step-claims"

# The arch-root subtree holding a domain model — the language, contexts and
# invariants `model-the-domain` found (#464). It describes what a record
# decided and decides nothing itself, and it is written at level 2, the one
# level whose gate asks whether the boundary was put: counted, a modeling round
# that wrote a document and drew nothing would read as having answered.
DOMAIN_DIR = "domain"

# The arch-root subtree holding the architecture views — drawings of the system
# as it is, which the agent redraws whenever the code moves (#739). A view
# decides nothing, so a branch that only redraws one has answered no boundary
# question, and counted, it would ask for an accepted record nobody needed.
VIEWS_DIR = "views"

# The arch-root subtree holding the SVG files records link as their drawings
# (`record-drawing-can-be-svg`). A drawing decides nothing apart from its
# record, so counted, a branch could answer the boundary question with only a
# picture. One flat folder for every record is temporary: #761 decides how
# drawings are grouped and moves each one beside the document that links it.
DRAWINGS_DIR = "drawings"

# The arch-root subtree holding level-3 design records. Unlike the subtrees
# above it *is* a record tier, so it is absent from `non_record_subtrees` and every
# caller that wants it dropped says so itself. It has a name here anyway,
# because the placement check reads it as a tier rather than dropping it, and a
# literal at one call site and a constant at the other is how `scans/` came to
# be spelled out four times.
DESIGN_DIR = "design"


def non_record_subtrees(arch: Path) -> list[Path]:
    """The corners of the arch root holding documents that decided nothing.

    One list rather than a constant per directory, because the readers below do
    not care which corner a path fell in — only that it is not a record. A fifth
    non-record subtree is then an entry here and no edit at any call site, which
    is the failure this replaces: `scans/` was named at each of them, and the
    second such subtree had to find all four.
    """
    return [
        arch / SCANS_DIR,
        arch / IMPLEMENTATION_DIR,
        arch / DECLARATIONS_DIR,
        arch / STEP_CLAIMS_DIR,
        arch / DOMAIN_DIR,
        arch / VIEWS_DIR,
        arch / DRAWINGS_DIR,
    ]


def touched_on_this_branch(
    repo_root: Path, path: Path, exclude: Sequence[Path] | None = None
) -> bool | None:
    """Does the change under review add or modify anything under `path`?

    None when git cannot answer — no trunk to compare against, or a `path`
    outside the repository. Three states rather than two on purpose: the callers
    include a gate, and a gate that reads "cannot tell" as "no" refuses work it
    has no evidence against.

    Uncommitted first, because the common case is a record written moments ago
    and not yet committed. Then `trunk...HEAD`, so a record committed earlier on
    the same branch still counts — otherwise the gate would reopen every time
    the author commits.

    `exclude` drops subtrees from the question. Asking about a directory is
    recursive in git and cannot be made otherwise, so a caller that means "this
    root, but not those corners of it" has no way to say so through the pathspec
    it would write by hand. A sequence rather than one path because the arch root
    holds several such corners and will hold more; `non_record_subtrees` names
    the set.
    """
    def names(*args: str) -> str | None:
        """Paths git reports for `args`, or None when the command failed."""
        r = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None

    if not is_in_tree(path, repo_root):
        return None

    spec = [str(path)]
    for dropped in exclude or ():
        # `:(exclude)` is magic-pathspec syntax and takes a repo-relative path —
        # given an absolute one git reads the whole thing as a literal name and
        # matches nothing, which fails open and is the direction that hurts.
        spec.append(f":(exclude){dropped.resolve().relative_to(repo_root.resolve())}")

    dirty = names("status", "--porcelain", "--", *spec)
    if dirty is None:
        return None
    if dirty:
        return True

    trunk = trunk_branch(repo_root)
    if trunk is None:
        return None
    committed = names("diff", "--name-only", f"{trunk}...HEAD", "--", *spec)
    return None if committed is None else bool(committed)


def records_on_this_branch(
    repo_root: Path,
    arch: Path,
    exclude: Sequence[Path] | None = None,
    *,
    added_only: bool = False,
    skip: Callable[[str, str], bool] | None = None,
) -> list[str]:
    """The record slugs this branch adds or modifies, uncommitted work included.

    `skip` leaves out a changed record when `record_change` returns its diff and
    text and `skip` returns true for them. `_paths` can't import `wfctl.arch`,
    which reads the record's format, so a caller passes `arch.redraw_only` to
    leave out a record changed only by a redraw (FR-026). A record
    `record_change` can't diff, such as a new or deleted one, always stays.

    `added_only` narrows the listing to records the branch base does not have.
    A reader judging a record by rules newer than the record needs that line:
    an edit to a record written before the rules existed would otherwise be
    held to them.

    "The base does not have it" is asked of the base's tree, never of git's
    change codes. Those codes turn on whether git paired two paths as a rename
    or a copy, which is a similarity guess that moves with staging and with each
    machine's `diff.renames` and `status.renames`. Read that way, the same record
    was judged before a commit and released after it, and a new record that git
    paired with a deleted one was never judged at all. A rename is new by this
    test, since the base has no file at its path, so renaming an older record
    holds the branch on its drawing; that is the direction that fails closed.

    A sibling of `touched_on_this_branch` rather than a widening of it, because
    the two answer different questions and only one of them gates. That one
    returns three states so a gate with no evidence does not refuse; this one is
    a listing, where "cannot tell" and "nothing" are the same empty line and no
    caller can act differently on them. Widening the gate's return to carry names
    would make every caller of a refusal handle a list.

    Slugs rather than paths: a record's identity *is* its slug
    (`architecture-decisions`), and a reader scanning a PR for what a run decided
    is matching names, not directories.

    `exclude` drops subtrees, for its sibling's reason and one of its own. A git
    pathspec naming a directory is recursive and cannot be made otherwise, and the
    arch root holds documents that decided nothing: `scans/` is what a review step
    covered, not what a run chose, and `implementation/` is why a mechanism was
    picked once a boundary was already settled. Listed as a record either answers
    the caller's question wrongly in the one mode that has no reader to notice
    (#307).
    """
    if not is_in_tree(arch, repo_root):
        return []

    found = _changed_paths(repo_root, arch, exclude)
    trunk = trunk_branch(repo_root)
    names = _git_names(repo_root)

    if added_only:
        # The merge base is what `trunk...HEAD` diffs against. With no trunk,
        # HEAD is the only base there is: a record committed before this read is
        # indistinguishable from one on trunk. This filter cannot close that gap,
        # so the design gate names it on its own row instead (#508). A base git
        # cannot read lists nothing, so every touched record counts as added,
        # which again fails closed.
        base = names("merge-base", trunk, "HEAD") if trunk is not None else ["HEAD"]
        rel = str(arch.resolve().relative_to(repo_root.resolve()))
        tree = ["ls-tree", "-r", "--name-only", "--full-name"]
        on_base = set(names(*tree, base[0], "--", rel)) if base else set()
        found = [p for p in found if p not in on_base]

    if skip is not None:
        point = _branch_point(repo_root)
        found = [p for p in found if not _skipped(repo_root, p, skip, point)]

    slugs = {Path(p).stem for p in found if p.endswith(".md")}
    return sorted(slugs)


def on_trunk_at_base(repo_root: Path, path: Path, trunk: str) -> bool | None:
    """Whether `trunk`'s tree had `path` where this branch left it, or None
    when git can't say.

    `wfctl arch agent-accept` refuses a record the trunk had, and refuses when
    this answers None, so every way git can fail to answer is None and never
    False (`agent-accepts-own-records`). That is the difference from
    `records_on_this_branch(added_only=True)`, which reads a failed base as
    "the base has nothing" because for a listing that direction is safe. Here
    it would let the agent accept a trunk record.

    `trunk` is passed in rather than found here, because the caller has to read
    it from the default branch's `wfctl.json`, which the agent can't edit, and
    `core` can't import the review module that does that.

    Asked of the base's tree by file name, in any folder, never of git's
    rename guess, for `records_on_this_branch`'s reason. A branch can move the
    whole records folder and keep every slug, so a lookup by path would read
    each trunk record as new. A file of the same name anywhere in the base's
    tree counts, and a new record that happens to share a name with an
    unrelated file waits for the user, which is the safe side. A trunk record
    renamed on this branch still reads as new, which the record lists under
    what it accepts.
    """
    try:
        path.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return None
    base = trunk_merge_base(repo_root, trunk)
    if base is None:
        return None
    paths = _tree_paths(repo_root, base)
    if paths is None:
        return None
    return bool(_named(paths, path.name))


def names_in_tree(repo_root: Path, commit: str) -> set[str] | None:
    """The file names in `commit`'s tree, in any folder, or None when git
    can't say. One listing for many records, where `on_trunk_at_base` would
    list the tree once for each."""
    paths = _tree_paths(repo_root, commit)
    if paths is None:
        return None
    return {os.fsdecode(p.rsplit(b"/", 1)[-1]) for p in paths}


def base_copy_of(repo_root: Path, commit: str, path: Path) -> Path | None:
    """Where `commit`'s tree holds the file `path` names, or None.

    The same path when the tree has it, and otherwise a file of the same name
    in another folder, for `on_trunk_at_base`'s reason: a branch that moved
    the records folder still has the trunk's copy, under another path. Of
    several, the one whose folder holds the most of the record's neighbors by
    name, since that folder is where the records were. An unrelated file of
    the same name, such as an archived copy, sits among other files.
    """
    try:
        rel = os.fsencode(path.resolve().relative_to(repo_root.resolve()).as_posix())
    except ValueError:
        return None
    paths = _tree_paths(repo_root, commit) or []
    found = _named(paths, path.name)
    if not found:
        return None
    if rel in found:
        return repo_root / os.fsdecode(rel)
    neighbors = {os.fsencode(p.name) for p in path.parent.glob("*.md")}
    folders: dict[bytes, int] = {}
    for p in paths:
        folder, _, name = p.rpartition(b"/")
        if name in neighbors:
            folders[folder] = folders.get(folder, 0) + 1
    best = max(found, key=lambda p: folders.get(p.rpartition(b"/")[0], 0))
    return repo_root / os.fsdecode(best)


def _tree_paths(repo_root: Path, commit: str) -> list[bytes] | None:
    """Every file path in `commit`'s tree, as git stores it, or None.

    Bytes, and compared as bytes, because git stores a path's bytes and
    `Path` encodes a name with the filesystem's encoding. Decoding git's side
    with any one encoding can disagree with the other under some locale, and
    a trunk record whose name then didn't match would read as new. `-z`,
    because without it git quotes a path holding a non-ASCII or special
    character. A failure is read from the exit code, not from an empty
    listing.
    """
    listed = subprocess.run(
        ["git", "--no-replace-objects", "ls-tree", "-r", "-z", "--full-name",
         "--name-only", commit],
        cwd=repo_root, capture_output=True, env=_trusted_env(),
    )
    if listed.returncode != 0:
        return None
    return [p for p in listed.stdout.split(b"\0") if p]


def _named(paths: list[bytes], name: str) -> list[bytes]:
    want = os.fsencode(name)
    return [p for p in paths if p.rsplit(b"/", 1)[-1] == want]


def trunk_merge_base(repo_root: Path, trunk: str) -> str | None:
    """The commit where HEAD left `trunk`, or None when git can't say.

    One function for the agent's accept and the `check-body` finding that
    lists what it accepted, so the two measure from the same commit. The trunk
    is read by full ref name through `_trunk_commit`, for its reason.
    """
    tip = _trunk_commit(repo_root, trunk)
    if tip is None:
        return None
    base = _git_trusted(repo_root, "merge-base", tip, "HEAD")
    if base.returncode != 0 or not base.stdout.strip():
        return None
    return base.stdout.strip()


def _trunk_commit(repo_root: Path, trunk: str) -> str | None:
    """The commit `trunk` names, read as a remote-tracking or local branch only.

    A short name like `origin/main` resolves to a tag or a local branch of that
    name before the remote-tracking ref, so a local `git branch origin/main
    <old commit>` would move the merge base back. Asking for each full ref name
    in turn leaves no lookup to shadow. None when neither exists.
    """
    for ref in (f"refs/remotes/{trunk}", f"refs/heads/{trunk}"):
        found = _git_trusted(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
    return None


def blob_text(repo_root: Path, commit: str, path: Path) -> str | None:
    """The text of `path` as `commit` stores it, or None when it has none.

    Read with replace refs and grafts off, as the trunk check reads, so the
    `check-body` finding compares against the same history the agent's accept
    measured. None also for a path outside the repository.
    """
    try:
        rel = path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return None
    shown = subprocess.run(
        ["git", "--no-replace-objects", "show", f"{commit}:{rel}"],
        cwd=repo_root, capture_output=True, env=_trusted_env(),
    )
    # UTF-8, as records are written, rather than the locale's encoding, so a
    # non-UTF-8 locale can't crash the reader on a non-ASCII record.
    return shown.stdout.decode("utf-8", errors="replace") if shown.returncode == 0 else None


# A path no graft file can exist at, for `_git_trusted`.
_NO_GRAFTS = os.path.join(os.devnull, "grafts")


def _git_trusted(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run git with replace refs and grafts turned off.

    The trunk check decides which records stay the user's, and a `git
    replace` of a trunk commit, or a line in `.git/info/grafts`, would make
    git report an older tree and a trunk record read as new.
    `--no-replace-objects` turns off the first and doesn't reach the second,
    so `GIT_GRAFT_FILE` points at a file that can't exist. The review code's
    `_git` does the same for the same reason.

    Its callers read commit IDs, so the decoding never meets a file name.
    UTF-8 with surrogates keeps a stray byte from raising. `_tree_paths`
    reads names, and reads them as bytes.
    """
    return subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo_root, capture_output=True, encoding="utf-8", errors="surrogateescape",
        env=_trusted_env(),
    )


# Variables that point git at a repository other than the working directory.
# An inherited one would make the trunk check read that repository instead.
_GIT_LOCATION_VARS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
)


def inherited_git_location() -> str | None:
    """The first variable in the environment that points git at a repository
    other than the working directory, or None."""
    return next((k for k in _GIT_LOCATION_VARS if k in os.environ), None)


def without_git_location(env: Mapping[str, str]) -> dict[str, str]:
    """`env` without the variables that point git at a repository other than
    the folder it runs in. With `GIT_DIR` set and `GIT_WORK_TREE` unset,
    `rev-parse --show-toplevel` still names the folder, so a check on the top
    folder passes while every later call reads and writes the other one."""
    return {k: v for k, v in env.items() if k not in _GIT_LOCATION_VARS}


@contextmanager
def offline_git() -> Iterator[dict[str, str]]:
    """Keep every git call inside the block off the network, and give the
    environment as it was outside.

    In a partial clone, any call that reads an object can download it, from the
    address in the config, and ask for a login on the way. The setting goes in
    this process's environment, so each call inherits it, including one added
    later or made by another module. An option passed to each call was missed on
    a call nobody expected to read an object (#1175).

    An empty `GIT_ALLOW_PROTOCOL` refuses every transport, and git reads it
    before any `protocol.*` setting. The messages are in English, since the
    refusal is recognized by its words. Not for use while another thread starts
    programs, since they share the environment.
    """
    before = dict(os.environ)
    ours = {"GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    os.environ.update(ours)
    try:
        yield before
    finally:
        for key in ours:
            if key in before:
                os.environ[key] = before[key]
            else:
                os.environ.pop(key, None)


def _trusted_env() -> dict[str, str]:
    """The environment for `_git_trusted`, `_tree_paths`, and `blob_text`:
    grafts off, and no inherited variable pointing git at another repository."""
    env = without_git_location(os.environ)
    env["GIT_GRAFT_FILE"] = _NO_GRAFTS
    return env


def _git_names(repo_root: Path) -> Callable[..., list[str]]:
    def names(*args: str) -> list[str]:
        r = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True)
        if r.returncode != 0:
            return []
        # `status --porcelain` prefixes each line with a two-column code; `diff
        # --name-only` does not. Splitting on whitespace from the right leaves
        # the path in both, and a record path never contains one.
        return [line.split()[-1] for line in r.stdout.splitlines() if line.strip()]

    return names


def _changed_paths(
    repo_root: Path, arch: Path, exclude: Sequence[Path] | None = None
) -> list[str]:
    """The repo-relative paths under `arch` this branch changes, uncommitted work
    included, each once. Empty when git can't be asked.

    Each once, because a `skip` reader diffs every path it's given, and a
    path both committed and edited would otherwise be diffed twice."""
    names = _git_names(repo_root)
    spec = [str(arch)]
    for dropped in exclude or ():
        # `:(exclude)` is magic-pathspec syntax and takes a repo-relative path —
        # the same constraint `touched_on_this_branch` documents, and the same
        # direction of failure: an absolute path is read as a literal name,
        # matches nothing, and the subtree comes back in the listing.
        spec.append(f":(exclude){dropped.resolve().relative_to(repo_root.resolve())}")
    # `-uall`, unlike `touched_on_this_branch`'s bare `--porcelain`. Git collapses
    # an untracked *directory* to one entry, so the first record written into a
    # repo that has none reports `docs/architecture/` and no filename — which a
    # caller asking "did anything change" can still read as yes, and a caller
    # asking "which records" reads as none.
    found = names("status", "--porcelain", "-uall", "--", *spec)
    trunk = trunk_branch(repo_root)
    if trunk is not None:
        found += names("diff", "--name-only", f"{trunk}...HEAD", "--", *spec)
    return list(dict.fromkeys(found))


def _skipped(
    repo_root: Path, relative: str, skip: Callable[[str, str], bool], base: str | None,
) -> bool:
    if base is None or not relative.endswith(".md"):
        return False
    change = record_change(repo_root, repo_root / relative, base)
    return change is not None and skip(*change)


def _branch_point(repo_root: Path) -> str | None:
    """The merge base of the trunk and `HEAD`, or None when there's no trunk or
    git fails. Asked once per reader rather than once per record."""
    trunk = trunk_branch(repo_root)
    if trunk is None:
        return None
    r = subprocess.run(
        ["git", "merge-base", trunk, "HEAD"], cwd=repo_root, capture_output=True, text=True,
    )
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def record_change(
    repo_root: Path, path: Path, base: str | None = None,
) -> tuple[str, str] | None:
    """One record's `git diff -U0` from the branch point, and its current text.

    The diff runs from the merge base of the trunk and `HEAD` to the working
    tree, so an uncommitted edit beside a committed redraw shows in it (PR-025).
    `base` is that merge base when the caller already has it. None when there's
    no trunk, when git fails, when the merge base has no file at `path`, or when
    the working tree has none. As a result, a new, untracked, or deleted record
    is never read as a redraw.
    """
    def git(*args: str) -> str | None:
        r = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    if base is None:
        base = _branch_point(repo_root)
    if base is None or not path.is_file():
        return None
    try:
        relative = path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return None
    if git("cat-file", "-e", f"{base}:{relative}") is None:
        return None
    # Without the user's color, external diff tool, or textconv filter, any of
    # which rewrites the hunks `redraw_only` trusts.
    diff = git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "-U0", base, "--", relative)
    if diff is None:
        return None
    try:
        # newline="", so a CRLF record's text keeps the line endings the diff shows.
        with path.open(newline="") as f:
            text = f.read()
    except (OSError, ValueError):
        return None
    return diff, text


def decided_on_this_branch(
    repo_root: Path,
    arch: Path,
    exclude: Sequence[Path] | None,
    skip: Callable[[str, str], bool],
) -> bool | None:
    """Does the branch change anything under `arch` that `skip` doesn't drop?

    A three-state sibling of `touched_on_this_branch`, for the readers that ask
    whether the boundary question was answered. Its None and False come back
    unchanged. When it says True, this lists the changed paths and returns
    False only when every one is a record `skip` drops, so a branch whose only
    change is a redraw hasn't answered the question (FR-026, PR-020).
    """
    touched = touched_on_this_branch(repo_root, arch, exclude)
    if not touched:
        return touched
    found = _changed_paths(repo_root, arch, exclude)
    point = _branch_point(repo_root)
    return not found or not all(_skipped(repo_root, p, skip, point) for p in found)


def uncommitted_records(repo_root: Path, arch: Path) -> list[str] | None:
    """The record files under `arch` that differ from HEAD, or None when git fails.

    Modified, staged, deleted, untracked, and ignored all count, because none of
    them has landed. A worktree branched from the last commit loads the committed
    copy of every record, so an edit left in this checkout is a decision those
    worktrees never see (#180). `--ignored` is what reaches the last case, since
    `load_records` reads an ignored record from disk and `git status` alone never
    lists it.

    Only direct children of `arch`, which is what `load_records` reads. Every
    subdirectory holds something other than a top-level record, whether a scan, a
    level-3 design note, or a claim, and leaving one uncommitted mid-session is
    normal work. `non_record_subtrees` alone would let `design/` through, since
    that list keeps level-3 records for a different caller.

    `-uall` for `records_on_this_branch`'s reason. Without it git reports the
    first record in a new directory as the directory, which names no file.
    """
    r = subprocess.run(
        ["git", "status", "--porcelain", "-z", "-uall", "--ignored", "--", str(arch)],
        cwd=repo_root, capture_output=True, text=True,
    )
    if r.returncode != 0:
        return None
    # `-z` because git quotes a path holding a space or a non-ASCII character in
    # line mode, and a quoted name ends in `.md"` and silently fails the suffix
    # test. Each entry is a two-letter code, a space, and a path relative to the
    # repository root. A rename or copy carries its old path as the next field,
    # with no code. A rename keeps both names, because a record renamed into
    # `design/` or away from `.md` leaves only the old name passing the filter
    # below. A copy's source is untouched, so it is skipped.
    fields = iter(r.stdout.split("\0"))
    paths = []
    for field in fields:
        if not field:
            continue
        paths.append(repo_root / field[3:])
        if field[0] in "RC" or field[1] in "RC":
            old = next(fields, "")
            if old and "R" in field[:2]:
                paths.append(repo_root / old)
    resolved = arch.resolve()
    return sorted(p.name for p in paths if p.suffix == ".md" and p.parent.resolve() == resolved)


def is_in_tree(root: Path, repo_root: Path) -> bool:
    """Would a file under `root` be committed with the code in `repo_root`?

    Its own function rather than a line inside the command so it can be checked
    with plain paths, per `plan.md`'s structure decision — inlined, the only way
    to exercise it is a CLI runner over a real git repo.
    """
    return root.resolve().is_relative_to(repo_root.resolve())


def arch_location(root: Path, repo_root: Path) -> str:
    """How a path under the arch root is named in output.

    Repo-relative in-tree, absolute outside, and never with a trailing
    separator — it renders files as well as directories, so a caller that means
    a directory writes the slash itself.

    A record set lives beside the code by default, and printing the absolute
    path for it is noise that differs per machine. Out-of-tree has no relative
    form worth showing, so it stays absolute.

    Unescaped, and here rather than in `cli`, because the remedy it names is
    payload now: `status --json` would otherwise carry rich's `\\[wip]` to a
    consumer that has no rich. Escaping is the console's, applied where the
    string is printed — `cli._arch_location` is that wrapper, and every console
    caller still reaches the escaped form through it.
    """
    if not is_in_tree(root, repo_root):
        return str(root)
    rel = root.resolve().relative_to(repo_root.resolve())
    # `Path(".")` when the root *is* the repo root: "./" reads as a stray typo
    # next to a slug, so the absolute path is the clearer name for that case.
    return str(root) if rel == Path(".") else str(rel)


def delivery_issue_keys(spec_dir: Path, pattern: str) -> set[str] | None:
    """The issue keys `spec_dir`'s delivery.md claims in its Issue Grouping Map.

    None means the feature makes no claim at all — no delivery.md, or one with
    no grouping map. An empty *set* means the opposite: a map is there and no
    row in it could be read.

    No caller separates the two today. `resolve_spec_dir`'s only consumer asks
    whether a key is claimed, and neither answer claims anything, so both mean
    "not yours" — which is the whole answer now that inheriting an ancestor is
    gone (`a-branch-is-claimed-not-inherited`). The distinction is kept rather
    than collapsed because it is the difference between a question nobody asked
    and one that went unanswered, and a later caller that acts on a claim's
    absence needs to know which it has.

    Rows are read from the first run of table lines under the heading, and only
    the leading key of the first cell. The wider scan `speckit-orchestrate` did
    by hand — every cell of every row — also matches a `Tasks` range or a
    `PR #12` column and invents a claim on a foreign feature. Stopping at the
    first blank line keeps a sibling table that shares the heading (a real one
    tallies acceptance criteria `1`, `3`, `4`, `5`) from being read as issues.

    The cell prefix is generous because the real files are: `**#575** — …`,
    `[#45](https://…)` and `aamarin/wfctl#24` all appear in the two spec roots
    this was measured against, and the first is the shape in #120's own repro.
    Generous here is safe in a way it is not inside the row — an unread row is a
    silent claim dropped, and a dropped claim costs the sub-issue it named its
    only route to its epic.

    `pattern` must compile; unlike `extract_issue_key` this does not degrade a
    bad one. `tracker.load_key_pattern` is the only supported source and it
    guarantees a compilable value.
    """
    try:
        text = (spec_dir / "delivery.md").read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError):
        # The file is there and cannot be read — not UTF-8 (UnicodeDecodeError is
        # a ValueError), unreadable permissions, a directory wearing the name.
        # That is the unanswered question, not the absent one, so it takes the
        # empty set. Caught rather than raised because the claimant scan reads
        # every delivery.md under the spec root: one unreadable file would
        # otherwise take `status`, `resume` and `feature-paths` down over a
        # feature nobody asked about.
        return set()
    heading = _GROUPING_HEADING.search(text)
    if heading is None:
        return None

    keys = set()
    seen_row = False
    for line in text[heading.end():].splitlines():
        if not line.lstrip().startswith("|"):
            if seen_row:
                break
            continue
        seen_row = True
        cell = line.split("|")[1].strip()
        m = re.match(rf"^[*_ ]*\[?(?:[\w.-]+/[\w.-]+)?#?({pattern})\b", cell)
        if m is None:
            # Second tier, for cells that label the row before naming it —
            # `Child #304`, `Issue A (#461)`. Anywhere in the cell, but only
            # behind a literal `#`: without it `Wave 0 — Setup` claims issue 0.
            # Trackers whose keys carry no `#` get the leading position only,
            # which is the one their template mandates anyway.
            m = re.search(rf"#({pattern})\b", cell)
        if m:
            keys.add(m.group(1))
    return keys


def resolve_spec_dir(branch: str, repo_root: Path) -> Path | None:
    """Return spec dir: {spec root}/{branch-prefix}-* → None if not found.

    When `branch` has no match of its own, one fallback: the feature whose
    delivery.md names this branch's issue key. A decomposed epic records which
    sub-issue owns which task range, and the key is the only thing that survives
    the sub-issue being named nothing like its parent.

    Nothing else claims a branch. Git ancestry used to, for worktrees cut from a
    parent epic's planning branch, and `a-branch-is-claimed-not-inherited`
    retired it: a base records where a worktree came from, which is the same
    fact whether the epic was chosen or mistyped, so it cannot answer which
    feature owns the branch. Unresolved is the loud failure; a foreign feature's
    finished pipeline is the quiet one (#120, #263).

    A branch with no parseable issue key resolves only by its own name, since no
    map can name a key it does not have. `wfctl start` refuses a session in a
    linked worktree whose branch carries none, in a repo with a tracker, but the
    branch still exists and still resolves; the main checkout and a repo with no
    tracker are never asked for one.

    Searches one root only, the one `spec_root` resolves. No second look under
    `repo_root/specs` when a root is configured: falling back would let one
    feature's artifacts split across two locations — spec.md found in the old
    root while plan.md is written to the new one. `wfctl doctor` reports the
    leftovers instead.
    """
    root = spec_root(repo_root)

    # Local so loading `core` doesn't load `tracker`; #901 picks the direction.
    from wfctl import tracker

    pattern = tracker.load_key_pattern(repo_root)

    def match(candidate: str) -> Path | None:
        exact = root / candidate
        if exact.is_dir():
            return exact
        key = extract_issue_key(candidate, pattern)
        if key != "unknown":
            # is_dir(), like the exact-name branch above: a spec dir is a
            # directory. Unfiltered, a stray `42-notes.md` beside `42-feature/`
            # sorts first and is handed back as the feature dir, which makes
            # FEATURE_SPEC a path *inside* a file — `42-notes.md/spec.md`.
            matches = sorted(p for p in root.glob(f"{key}[-_]*") if p.is_dir())
            if matches:
                return matches[0]
        return None

    found = match(branch)
    if found is not None:
        return found

    key = extract_issue_key(branch, pattern)
    if key != "unknown":
        # Every claimant, not the first: two features claiming one key is a real
        # shape (a parent epic and the sub-feature that later grew its own dir),
        # and picking the lexicographically first is a silent arbitrary answer
        # about who owns a branch — the shape of answer #120 is about. Two
        # claimants with no dir of their own exist in a spec root this was
        # measured against; they resolve to nothing until a human breaks the tie.
        claimants = [
            d.parent for d in sorted(root.glob("*/delivery.md"))
            if key in (delivery_issue_keys(d.parent, pattern) or set())
        ]
        if len(claimants) == 1:
            return claimants[0]

    return None


def feature_dir(branch: str, repo_root: Path) -> Path:
    """The spec folder for `branch`, named even before it exists.

    The folder `resolve_spec_dir` finds, or the one a new spec is created in.
    One helper rather than the expression at each caller, because
    `feature-paths` names the folder brainstorm creates and `arch none` and
    `step none` can write into it first: computed two ways, an exception written
    before brainstorm would land in a folder brainstorm then ignores.

    The whole branch name rather than `Path(branch).name`, so a branch with a
    `/` in it gets the same folder `resolve_spec_dir` finds. Through `spec_root`
    rather than a fixed `specs/`, so the configured root is honoured on create
    as well as on read.
    """
    found = resolve_spec_dir(branch, repo_root)
    return found if found is not None else spec_root(repo_root) / branch


def is_own_spec_dir(spec_dir: Path, branch: str, repo_root: Path) -> bool:
    """Is `spec_dir` the branch's own, rather than an epic's it falls back to?

    An epic's sub-issues share the epic's spec folder and its design exceptions.
    The epic's "no new boundary" stays true for the other sub-issues when one of
    them adds a record, so `check-body` and the worktree guard both ask this
    before treating the answer as the branch's own. One function, so the two
    can't disagree about which folder is whose.

    Issue keys, not names: `resolve_spec_dir` also finds a folder by the
    branch's key, and that folder is the branch's own. Only the `delivery.md`
    fallback hands back a folder carrying another key (PR-020).
    """
    root = spec_root(repo_root)
    if spec_dir == root / branch:
        return True
    # Local so loading `core` doesn't load `tracker`; #901 picks the direction.
    from wfctl import tracker

    pattern = tracker.load_key_pattern(repo_root)
    key = extract_issue_key(branch, pattern)
    return (
        key != "unknown"
        and spec_dir.parent == root
        and extract_issue_key(spec_dir.name, pattern) == key
    )


class ClaimConflict(NamedTuple):
    """One issue key that more than one feature under the spec root claims.

    Two lists rather than one, because the two kinds of claim are not
    interchangeable: a directory carrying the key in its own name beats any
    number of grouping map rows naming it, so which list a claimant is in is
    what decides the answer. Collapsed into one list, a report could name the
    claimants and not which of them resolution returns.
    """
    key: str
    own: list[Path]
    mapped: list[Path]


def claim_conflicts(repo_root: Path) -> list[ClaimConflict]:
    """Every issue key claimed by more than one feature under the spec root.

    A directory claims the key its own name carries; a delivery.md claims every
    key its Issue Grouping Map names. Both are on disk and neither needs a
    branch to be read, which is why the disagreement is reportable at all —
    `resolve_spec_dir` is asked about one branch and never sees the claims that
    do not bear on it, so the resolver cannot be the thing that notices.

    A feature claiming its own key twice — a directory named `100-epic` whose
    map also lists `#100` — is one claimant, not two. The map row is redundant
    there, not a disagreement, and reporting it would fire on the ordinary case.

    Reads artifacts only, and answers nothing `resolve_spec_dir` answers: a
    conflict here does not change which directory a branch resolves to
    (`a-branch-is-claimed-not-inherited`).
    """
    root = spec_root(repo_root)
    if not root.is_dir():
        return []

    # Local so loading `core` doesn't load `tracker`; #901 picks the direction.
    from wfctl import tracker

    pattern = tracker.load_key_pattern(repo_root)

    try:
        features = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        # A configured root is an arbitrary path off this machine — an external
        # directory whose permissions have nothing to do with the repo, unlike
        # the in-repo `specs/` the migration check reads. `is_dir()` passes on
        # one this user cannot list, and the raise lands in `doctor` before it
        # has reported the layer checks that come after. Silent rather than a
        # warning because a root that cannot be read stops `status` and
        # `feature-paths` outright: by the time this would say so, it has been
        # said louder.
        return []

    own: dict[str, list[Path]] = {}
    mapped: dict[str, list[Path]] = {}
    for d in features:
        key = extract_issue_key(d.name, pattern)
        if key != "unknown":
            own.setdefault(key, []).append(d)
        for claimed in delivery_issue_keys(d, pattern) or ():
            if claimed != key:
                mapped.setdefault(claimed, []).append(d)

    # Numeric keys sort as numbers, everything else after them alphabetically.
    # A plain string sort files issue 100 ahead of issue 9, and the reader is
    # scanning this list for a key they already have in mind.
    def order(k: str) -> tuple[int, int, str]:
        return (0, int(k), "") if k.isdigit() else (1, 0, k)

    conflicts = [
        ClaimConflict(k, own.get(k, []), mapped.get(k, []))
        for k in sorted(own.keys() | mapped.keys(), key=order)
    ]
    return [c for c in conflicts if len(c.own) + len(c.mapped) > 1]


def project_name(repo_root: Path, timeout: float | None = None) -> str:
    """The project's name — the main checkout's directory, not the worktree's.

    The `<project>/` level separates one project's state from another's, but a
    linked worktree's own directory is named after the branch, so keying on it
    fabricates a project per branch (`440-editable-table-row/440-editable-table-row/`)
    and splits a project's state across every worktree it has ever had.
    `--git-common-dir` points at the main checkout's .git from anywhere in the
    repo, including from a worktree.
    """
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=repo_root, capture_output=True, text=True, timeout=timeout,
    )
    if common.returncode != 0 or not common.stdout.strip():
        return repo_root.name
    # Relative ('.git') from the main checkout, absolute from a worktree.
    git_dir = (repo_root / common.stdout.strip()).resolve()
    return git_dir.parent.name or repo_root.name


# Where a worktree removal saves the worktree's untracked files, inside the
# branch's state dir, and the folder it fills first so a failed copy never
# leaves a partial save under the real name. A later removal renames the earlier
# save to `unsaved-<stamp>`. The archive writes these folders and `wfctl
# timings` skips them, so both take the names from here rather than spelling
# them out, which is how the stamped form was once missed.
SAVED_WORK_DIR = "unsaved"
SAVED_WORK_STAGING_DIR = "unsaved.staging"
_MOVED_SAVE_STAMP = "%Y%m%dT%H%M%S%fZ"
_MOVED_SAVE = re.compile(rf"{SAVED_WORK_DIR}-\d{{8}}T\d{{12}}Z")


def moved_save_name(now: datetime.datetime) -> str:
    """The name an earlier save is renamed to. Microseconds keep a same-second rerun apart."""
    return f"{SAVED_WORK_DIR}-{now.strftime(_MOVED_SAVE_STAMP)}"


def is_moved_save(name: str) -> bool:
    """Whether a folder name is one `moved_save_name` writes.

    It matches the stamp's exact shape rather than the `unsaved-` prefix, so a
    branch named `a/unsaved-fix` isn't taken for a save.
    """
    return _MOVED_SAVE.fullmatch(name) is not None


def project_state_dir(repo_root: Path, timeout: float | None = None) -> Path:
    """The parent of every branch's state dir: `<folder>/<project>`.

    The folder is `WFCTL_STATE_DIR`, or `$XDG_STATE_HOME/wfctl` when that's
    unset or empty. This is the only lookup that reads the variable to place
    new state, and the others build on it. The variable once named one folder
    for every branch, and each lookup had its own case for it, so one branch
    read another's approvals and reviews (`state-folder-per-branch`).
    """
    override = os.environ.get(STATE_DIR_OVERRIDE)
    if override:
        base = Path(override)
    else:
        xdg_base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
        base = xdg_base / "wfctl"
    return base / project_name(repo_root, timeout=timeout)


def unattributed_state_dir() -> Path | None:
    """The top of the folder `WFCTL_STATE_DIR` names, or None when it's unset.

    An older wfctl wrote every branch's state there, and most of those files
    name no branch. So a reader counts the review rounds in it and the events
    that name a branch, and trusts no approval from it. wfctl never writes
    there, and this never creates the folder.
    """
    override = os.environ.get(STATE_DIR_OVERRIDE)
    return Path(override) if override else None


def state_root(repo_root: Path) -> Path:
    """The directory holding every state dir a session here may write to.

    The project's directory, which holds every branch's, since a worktree
    handoff writes into a child branch's state dir from the parent's worktree.
    """
    return project_state_dir(repo_root)


def resolve_agent_dir(
    repo_root: Path, branch: str, create: bool = True, timeout: float | None = None,
) -> Path:
    """Return the branch's state dir, `<project_state_dir>/<branch>`.

    Creates the dir unless `create` is False. Project directories sit directly
    under wfctl's own XDG namespace — no `repos/` or `stories/` level, since
    everything wfctl stores is a project, and everything under a project is a
    branch.

    `create=False` is for a reader that runs whether or not wfctl was ever used
    on the branch — the session-restart hook fires on every reply end in every
    repo with the claude layer, and creating a directory there would leave one
    behind for each branch anyone replied on.
    """
    d = project_state_dir(repo_root, timeout=timeout) / branch
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


# git refuses a ref whose name starts with a dot, so no branch folder can take
# this name.
_ISSUE_STATE_FOLDER = ".issues"


def resolve_round_dir(
    repo_root: Path, branch: str, create: bool = True, timeout: float | None = None,
) -> Path:
    """The folder holding the review round tally for `branch`.

    The tally is keyed by the issue the branch names, not by the branch, because
    a rename moves the branch's state folder and leaves its round count behind
    (#666). `git branch -m` is an ordinary command that leaves no trace, so the
    cap would otherwise reset for anyone who ran it. Two branches on one issue
    share the folder, since a second branch with another slug would be another
    way past the cap (`review-round-issue-key`).

    Only the tally lives here. The run records, the last reviewed commit and
    the person's approval stay in `resolve_agent_dir`, since they say which
    commits one branch had reviewed, and CI reads that from notes reachable
    from the branch.

    A branch that names no issue, such as `main`, keeps its own state folder.
    """
    # Local so loading `core` doesn't load `tracker`; #901 picks the direction.
    from wfctl import tracker

    key = extract_issue_key(branch, tracker.load_key_pattern(repo_root))
    if key == "unknown":
        return resolve_agent_dir(repo_root, branch, create=create, timeout=timeout)
    d = project_state_dir(repo_root, timeout=timeout) / _ISSUE_STATE_FOLDER / key
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d
