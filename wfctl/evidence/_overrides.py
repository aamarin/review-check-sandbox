"""The local review overrides, and the one function that applies them.

`wfctl config review` shows the review panel and `wfctl review start` runs it.
Both take it from `apply_overrides`, so they can't name different reviewers
(`design/1154-override-applied-once.md`).

The file sits in the git common dir, so every worktree of a clone reads the
same one and no commit carries it.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from wfctl._review_config import CLAUDE, MAX_COUNT, Group, Reviewer
from wfctl.core import write_atomic

# The models each agent can be asked to run. An agent with an empty list takes
# its model from the trunk's `review.commands`. The list is closed so a typo is
# refused here rather than failing a review.
REVIEWER_MODELS: dict[str, tuple[str, ...]] = {
    CLAUDE: ("sonnet", "opus", "haiku", "fable"),
    "codex": (),
    "bob": (),
    "copilot": (),
}

CLONE = "clone"
BRANCH = "branch"
COMMITTED = "wfctl.json"

_VERSION = 1


class OverrideError(Exception):
    """The override file can't be read. Falling back to the committed panel
    would run reviewers the user replaced, so every caller stops instead."""


@dataclass(frozen=True)
class Panel:
    """The groups as they will run.

    `sources` gives, per (group, agent), where the count and the model came
    from: `branch`, `clone`, `wfctl.json`, or None for a model nobody set.
    `lines` holds each group's warning lines, one per override in effect.
    `sizes` gives each group's reviewer count as the overrides ask for it,
    since `groups` stops adding reviewers once a group passes the limit.
    `models` gives the model an override asks each agent to run, which an
    agent whose count is 0 keeps though no reviewer is left to carry it.
    """

    groups: list[Group]
    sources: dict[tuple[str, str], dict[str, str | None]] = field(default_factory=dict)
    lines: dict[str, list[str]] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    models: dict[tuple[str, str], str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def override_path(repo_root: Path) -> Path:
    found = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=repo_root, capture_output=True, text=True,
    )
    if found.returncode != 0:
        raise OverrideError(f"can't find the git directory: {found.stderr.strip()}")
    return Path(found.stdout.strip()) / "wfctl" / "config.json"


def load_overrides(repo_root: Path) -> dict:
    """`{"clone": {…}, "branches": {…}}`, both empty when there is no file."""
    path = override_path(repo_root)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"clone": {}, "branches": {}}
    except (OSError, UnicodeDecodeError) as e:
        raise OverrideError(f"{path}: can't be read ({e})") from e
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise OverrideError(f"{path}: not valid JSON ({e})") from e
    problem = _shape_problem(data)
    if problem:
        raise OverrideError(f"{path}: {problem}")
    review = data["review"]
    return {"clone": review.get("clone", {}), "branches": review.get("branches", {})}


def _shape_problem(data: object) -> str | None:
    if not isinstance(data, dict) or set(data) != {"version", "review"}:
        return "expected the keys 'version' and 'review'"
    # `type` rather than `==`, since `true` and `1.0` both equal 1.
    if type(data["version"]) is not int or data["version"] != _VERSION:
        return f"unknown version {data['version']!r}"
    review = data["review"]
    if not isinstance(review, dict) or not set(review) <= {"clone", "branches"}:
        return "review holds only 'clone' and 'branches'"
    branches = review.get("branches", {})
    if not isinstance(branches, dict):
        return "review.branches must be an object"
    for scope in (review.get("clone", {}), *branches.values()):
        if not isinstance(scope, dict) or not all(isinstance(g, dict) for g in scope.values()):
            return "a scope maps each group to its agents"
        for agents in scope.values():
            for agent, override in agents.items():
                problem = _override_problem(agent, override)
                if problem:
                    return problem
    return None


def _override_problem(agent: str, override: object) -> str | None:
    if not isinstance(override, dict) or not set(override) <= {"count", "model"}:
        return f"the override for {agent!r} holds only 'count' and 'model'"
    if "count" in override:
        count = override["count"]
        # `bool` is a subclass of `int`, so `true` would otherwise pass as 1.
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return f"the count for {agent!r} must be a whole number of 0 or more"
    if "model" in override and override["model"] not in REVIEWER_MODELS.get(agent, ()):
        return f"{agent!r} takes no model {override['model']!r}"
    return None


def save_overrides(repo_root: Path, data: dict) -> None:
    """Write `data`, dropping empty groups and scopes, and delete the file when
    nothing is left."""
    path = override_path(repo_root)
    clone = _pruned(data.get("clone", {}))
    branches = {
        name: kept
        for name, scope in data.get("branches", {}).items()
        if (kept := _pruned(scope))
    }
    if not clone and not branches:
        path.unlink(missing_ok=True)
        return
    review: dict[str, object] = {}
    if clone:
        review["clone"] = clone
    if branches:
        review["branches"] = branches
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps({"version": _VERSION, "review": review}, indent=2) + "\n")


def _pruned(scope: dict) -> dict:
    groups = {
        name: {agent: dict(o) for agent, o in agents.items() if o}
        for name, agents in scope.items()
    }
    return {name: agents for name, agents in groups.items() if agents}


@contextmanager
def locking_overrides(repo_root: Path) -> Iterator[None]:
    """Hold the file's lock across a read and the write that follows it, so two
    worktrees writing at once don't lose one of the two changes.

    The lock is a file of its own beside `config.json`, and it stays after the
    last override is removed. Deleting it would let a writer that opened the
    old file and one that created a new file each hold a lock of their own."""
    # Imported here because `fcntl` is POSIX only.
    import fcntl

    path = override_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_name("config.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def apply_overrides(groups: Sequence[Group], data: dict, branch: str | None) -> Panel:
    """`groups` with the clone's overrides and then `branch`'s applied.

    `branch` is None on a detached HEAD, which has no branch scope.
    """
    clone = data.get("clone", {})
    local = data.get("branches", {}).get(branch, {}) if branch else {}
    panel = Panel([])
    for group in groups:
        scopes = [(BRANCH, local.get(group.name, {})), (CLONE, clone.get(group.name, {}))]
        panel.groups.append(_apply_group(group, scopes, panel))
    names = {g.name for g in groups}
    for scope, overrides in ((CLONE, clone), (BRANCH, local)):
        for name in overrides:
            if name not in names:
                panel.problems.append(
                    f"the override file names review group '{name}', which no list has. "
                    f"Remove it with `{_removal(name, scope)}`"
                )
    return panel


def _removal(group: str, scope: str) -> str:
    return f"wfctl config review {group} --unset" + (" -b" if scope == BRANCH else "")


def _lookup(
    scopes: list[tuple[str, dict]], agent: str, key: str,
) -> tuple[object, str | None]:
    """The first scope that sets `key` for `agent`, narrowest first."""
    for scope, agents in scopes:
        if key in agents.get(agent, {}):
            return agents[agent][key], scope
    return None, None


def _apply_group(group: Group, scopes: list[tuple[str, dict]], panel: Panel) -> Group:
    committed: dict[str, list[Reviewer]] = {}
    for reviewer in group.reviewers:
        committed.setdefault(reviewer.model, []).append(reviewer)
    overridden = [agent for _, agents in reversed(scopes) for agent in agents]
    order = list(dict.fromkeys([*committed, *overridden]))

    roster: list[tuple[str, str | None, str]] = []
    size = 0
    lines: list[str] = []
    for agent in order:
        had = len(committed.get(agent, ()))
        count, count_scope = _lookup(scopes, agent, "count")
        model, model_scope = _lookup(scopes, agent, "model")
        total = had if count is None else cast(int, count)
        panel.sources[(group.name, agent)] = {
            "count": count_scope or COMMITTED,
            "model": model_scope,
        }
        if model_scope:
            panel.models[(group.name, agent)] = str(model)
        if count_scope is None and not had:
            # Only a model, for an agent the group doesn't list. Skipping it
            # would run a panel the user didn't ask for.
            panel.problems.append(
                f"review group '{group.name}' has no {agent} reviewers to run "
                f"{model} on. Remove the override with "
                f"`{_removal(group.name, str(model_scope))}`"
            )
            continue
        if count_scope:
            lines.append(_count_line(group.name, agent, had, total, count_scope))
        if not total:
            continue
        size += total
        if model_scope:
            lines.append(
                f"{group.name}: {agent} reviewers use {model} ({model_scope} override). "
                f"Remove it with `{_removal(group.name, model_scope)}`"
            )
        # The roster stops growing past the limit, since a mistyped count such
        # as 10**12 would otherwise exhaust memory before the limit is read.
        if size <= MAX_COUNT:
            command = committed[agent][0].command if had else None
            roster += [(agent, command, str(model or ""))] * total

    if lines:
        panel.lines[group.name] = lines
    panel.sizes[group.name] = size
    if not any(agents for _, agents in scopes):
        return group
    if not 1 <= size <= MAX_COUNT:
        scope = next(scope for scope, agents in scopes if agents)
        panel.problems.append(
            f"overrides leave review group '{group.name}' with {size} reviewers; "
            f"a group has 1 to {MAX_COUNT}. Remove them with `{_removal(group.name, scope)}`"
        )
    return replace(group, reviewers=tuple(
        Reviewer(f"{group.name[0]}{i}", agent, command, model)
        for i, (agent, command, model) in enumerate(roster, start=1)
    ))


def _count_line(group: str, agent: str, had: int, total: int, scope: str) -> str:
    """The line for a count an override sets. It's said even when it matches
    the committed count, since a branch override that restores it still hides
    a smaller clone override, and the run record has to show which won."""
    plural = "reviewer" if total == 1 else "reviewers"
    if not total:
        what = f"{agent} reviewers dropped"
    elif not had:
        what = f"{total} {agent} {plural} added"
    elif total == had:
        what = f"{total} {agent} {plural}, as committed"
    else:
        what = f"{total} {agent} {plural} instead of {had}"
    return f"{group}: {what} ({scope} override). Remove it with `{_removal(group, scope)}`"


class Refused(Exception):
    """A write wfctl won't make, carrying the message that names the fix."""


@dataclass(frozen=True)
class Request:
    """One write, as the command line gave it."""

    group: str | None = None
    agent: str | None = None
    model: str | None = None
    count: int | None = None
    rounds: int | None = None
    local: bool = False
    branch_scope: bool = False
    unset: bool = False


@dataclass(frozen=True)
class Change:
    """The override data a write leaves, and the lines that report it."""

    data: dict
    lines: list[str]


def change_overrides(
    data: dict,
    groups: Sequence[Group],
    request: Request,
    *,
    branch: str | None,
    commands: Collection[str],
    shared: Sequence[Group],
) -> Change:
    """`data` with `request` made to it, or `Refused`.

    `groups` is the declared panel with no override applied, and `commands`
    names the agents the trunk has a command for, since a branch's own command
    is never run. `shared` is the trunk's groups, the only ones a clone write
    can name, since every worktree of the clone reads it. A clone write is
    checked against both copies of its group, since a worktree on another
    branch runs the trunk's.
    """
    if request.local and request.branch_scope:
        raise Refused("-l and -b are two different scopes; give one")
    if request.rounds is not None:
        raise Refused(
            "a local override can't change the round cap; it's review.rounds in "
            "the trunk's wfctl.json"
        )
    if request.unset and (request.model is not None or request.count is not None):
        raise Refused("--unset takes no --model or --count")
    if request.branch_scope and branch is None:
        raise Refused("this worktree is on a detached HEAD, so there's no branch to write for")

    new = copy.deepcopy(data)
    if request.branch_scope:
        scope = new["branches"].setdefault(branch, {})
    else:
        scope = new["clone"]

    names = ", ".join(g.name for g in groups)
    if request.unset:
        lines = _unset(scope, groups, request, branch)
        named = [g for g in groups if request.group in (None, g.name)]
        _check_sizes(new, named, _scopes(branch, request.branch_scope))
        if not request.branch_scope:
            on_trunk = [g for g in shared if request.group in (None, g.name)]
            _check_sizes(new, on_trunk, (None,), "the trunk's ")
        return Change(new, lines)
    if request.group is None:
        raise Refused(f"name a review group: wfctl config review <group> …  ({names})")
    group = next((g for g in groups if g.name == request.group), None)
    if group is None:
        raise Refused(f"no review group named '{request.group}' ({names})")
    if request.model is None and request.count is None:
        raise Refused("nothing to change: give --model or --count")
    if request.count is not None and request.count < 0:
        raise Refused("--count must be 0 or more")

    trunk_group = next((g for g in shared if g.name == group.name), None)
    if not request.branch_scope and trunk_group is None:
        raise Refused(
            f"'{group.name}' is only in this branch's wfctl.json, so a clone override "
            "would stop reviews on every branch that doesn't have it; "
            "add -b to write it for this branch"
        )
    # The copies of the group the write reaches: this branch's, and for a
    # clone write the trunk's too.
    reached = [group] if request.branch_scope or trunk_group is None else [group, trunk_group]
    # The agents the group runs now, so one an override dropped isn't counted.
    # A clone write reads them with no branch override, which other worktrees
    # don't see.
    on = branch if request.branch_scope else None
    present = list(dict.fromkeys(
        r.model
        for g in reached
        for r in apply_overrides([g], data, on).groups[0].reviewers or g.reviewers
    ))
    agent = _agent_for(request, group.name, present, commands)
    entry = scope.setdefault(group.name, {}).setdefault(agent, {})

    committed = all(any(r.model == agent for r in g.reviewers) for g in reached)
    inherited = new["clone"].get(group.name, {}).get(agent, {}) if request.branch_scope else {}
    if request.count is None and not committed and "count" not in {**inherited, **entry}:
        raise Refused(f"'{group.name}' has no {agent} reviewers; say how many with -c")
    if request.count != 0 and agent != CLAUDE and agent not in commands:
        raise Refused(f"{agent} has no command in review.commands on the trunk")
    if request.model is not None:
        entry["model"] = request.model
    if request.count is not None:
        entry["count"] = request.count

    _check_sizes(new, [group], _scopes(branch, request.branch_scope))
    if not request.branch_scope and trunk_group is not None:
        _check_sizes(new, [trunk_group], (None,), "the trunk's ")
    return Change(new, _write_lines(new, request, group.name, agent, branch))


def _scopes(branch: str | None, branch_scope: bool) -> tuple[str | None, ...]:
    """The branches whose overrides a size check applies: this branch's alone
    for a branch write, and for a clone write none as well, since a branch
    count would hide a total that breaks every other worktree."""
    return (branch,) if branch_scope else (branch, None)


def _check_sizes(
    data: dict, groups: Sequence[Group], ons: Sequence[str | None], whose: str = "",
) -> None:
    """Refuse when `data` leaves a group outside 1 to 20 reviewers with the
    overrides of each branch in `ons` applied, None meaning no branch's.

    `whose` names the copy of the group for the refusal, since a trunk copy
    can break the limit while this branch's copy of the group still has
    reviewers.
    """
    for group in groups:
        for on in ons:
            total = apply_overrides([group], _only(data, group.name), on).sizes[group.name]
            if not 1 <= total <= MAX_COUNT:
                raise Refused(
                    f"that leaves {whose}'{group.name}' with {total} reviewers; "
                    f"a group has 1 to {MAX_COUNT}"
                )


def _only(data: dict, group: str) -> dict:
    """`data` holding `group`'s overrides alone, so another group's stale entry
    can't refuse this write."""
    def keep(scope: dict) -> dict:
        return {group: scope[group]} if group in scope else {}

    return {
        "clone": keep(data["clone"]),
        "branches": {name: keep(s) for name, s in data["branches"].items()},
    }


def _agent_for(
    request: Request, group: str, present: list[str], commands: Collection[str],
) -> str:
    """The agent a write is for: `--agent`, else the one that runs the model,
    else the group's only agent."""
    agent = request.agent
    if agent is not None and agent not in REVIEWER_MODELS and agent not in commands:
        known = ", ".join(dict.fromkeys([*REVIEWER_MODELS, *commands]))
        raise Refused(f"no agent named '{agent}' ({known})")
    if request.model is not None:
        choices = ", ".join(REVIEWER_MODELS[CLAUDE])
        if agent is None:
            agent = next((a for a, ms in REVIEWER_MODELS.items() if request.model in ms), None)
        elif not REVIEWER_MODELS.get(agent):
            raise Refused(
                f"{agent} takes no --model; its model is set in review.commands on the trunk"
            )
        if agent is None or request.model not in REVIEWER_MODELS[agent]:
            raise Refused(
                f"no model named '{request.model}'; claude takes {choices}, and other "
                "agents take theirs from review.commands on the trunk"
            )
        if request.count is not None and request.agent is None and len(present) > 1:
            # The model names an agent, but FR-006 asks for -a on every count
            # change to a mixed group, so the count can't land on the wrong one.
            raise Refused(
                f"'{group}' has more than one agent ({', '.join(present)}); name one with -a"
            )
        return agent
    if agent is not None:
        return agent
    if len(present) > 1:
        raise Refused(
            f"'{group}' has more than one agent ({', '.join(present)}); name one with -a"
        )
    return present[0]


def _unset(
    scope: dict, groups: Sequence[Group], request: Request, branch: str | None,
) -> list[str]:
    """Remove what `request` names from `scope`, and say what went."""
    where = f"the override for branch {branch}" if request.branch_scope else "the clone override"
    if request.group is None:
        if request.agent is not None:
            raise Refused("name a review group to use -a with --unset")
        if not scope:
            return ["nothing to remove"]
        scope.clear()
        return [f"✓ removed every group from {where}"]
    # A group only the override file names is accepted, since removing it is
    # how a stale entry is cleared.
    if request.group not in scope:
        if request.group not in {g.name for g in groups}:
            raise Refused(f"no review group named '{request.group}'")
        return ["nothing to remove"]
    if request.agent is None:
        del scope[request.group]
        return [f"✓ removed {request.group} from {where}"]
    if scope[request.group].pop(request.agent, None) is None:
        return ["nothing to remove"]
    return [f"✓ removed {request.group}'s {request.agent} from {where}"]


def _write_lines(
    data: dict, request: Request, group: str, agent: str, branch: str | None,
) -> list[str]:
    where = f"on branch {branch}" if request.branch_scope else "in every worktree of this clone"
    lines = []
    if request.count is not None:
        plural = "reviewer" if request.count == 1 else "reviewers"
        lines.append(f"✓ {group}: {request.count or 'no'} {agent} {plural} {where}")
    if request.model is not None:
        lines.append(f"✓ {group}: {agent} reviewers use {request.model} {where}")
    if not request.branch_scope and branch:
        hiding = data["branches"].get(branch, {}).get(group, {}).get(agent, {})
        for key, value in (("count", request.count), ("model", request.model)):
            if value is not None and key in hiding:
                lines.append(f"  this branch keeps {hiding[key]} (branch override)")
    scope = BRANCH if request.branch_scope else CLONE
    held = (data["branches"].get(branch, {}) if request.branch_scope else data["clone"])[group]
    undo = _removal(group, scope)
    if len(held) > 1:
        undo += f" -a {agent}"
    written = {k for k, v in (("count", request.count), ("model", request.model)) if v is not None}
    others = sorted(set(held[agent]) - written)
    # On a line of its own, so the undo line can be copied whole and run.
    lines.append(f"  undo: {undo}")
    if others:
        lines.append(f"  that also removes its {' and '.join(others)}")
    return lines
