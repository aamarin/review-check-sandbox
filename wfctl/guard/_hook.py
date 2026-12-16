"""The cross-worktree guard, reachable without importing `wfctl.cli`.

`hook worktree-guard` is a `PreToolUse` hook on `Bash`, so it runs before every
shell command an agent issues, and what it costs is charged to every one of them
— including the overwhelming majority that name no path and could never trespass.

Measured on `main` at 1146f44, the guard was 81.7 ms per call and `wfctl
--version` on its own was 68.5 of it: `typer` (47.5 ms) and `rich.console`
(26.7 ms) imported at `cli` module scope, neither used on this path. The guard
reads stdin, runs three regexes and writes to `sys.stderr` — `cli.py` already
explains that it bypasses `rich` deliberately, so the 26.7 ms bought a `Console`
it then refused to use.

So this module holds the decision's whole runtime and imports `json`,
`subprocess`, `sys` and `wfctl.guard._guard` — the last of which costs only `re`.
`wfctl/_entry.py` is what reaches it without loading the CLI. A command already
headed for a refusal also imports `wfctl.core._paths`, to find the spec and state
roots, and one of those that runs git imports `wfctl._spec_store`, to ask
whether the spec root takes commits. A git command the user may approve in the
spec root imports `wfctl._review_gate` too, for the permission modes where
Claude Code asks. That path is rare enough to leave out of the measurement
above.

What none of this reaches is 27.1 ms of interpreter startup, which is the floor
for a hook spawned per Bash call and is not worth another pass.
"""

from __future__ import annotations

import json
import sys

# Deletes the shell's quotes and backslashes, for the accept terms below.
_QUOTING = str.maketrans("", "", "\"'\\")


def worktree_roots(cwd: str) -> tuple[str, list[str]]:
    """The worktree `cwd` is in, and every worktree root git knows about.

    ('', []) when git cannot answer — no repo, no git on PATH. The guard then
    has nothing to compare against and allows the command, which is the right
    failure direction for something that runs before every Bash call.
    """
    import subprocess

    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", "-C", cwd, *args], capture_output=True, text=True, check=True
            )
        except (OSError, subprocess.CalledProcessError):
            return None
        return out.stdout

    here = git("rev-parse", "--show-toplevel")
    listing = git("worktree", "list", "--porcelain")
    if here is None or listing is None:
        return "", []
    roots = [
        line.split(" ", 1)[1]
        for line in listing.splitlines()
        if line.startswith("worktree ")
    ]
    return here.strip(), roots


def shared_roots(here: str) -> list[str | None]:
    """The spec root and the state root a session in `here` writes under.

    The same `_paths` calls `feature-paths` and `state-dir` make, so the guard
    exempts the directories an agent was told to write to. They read this
    process's environment, though, and a `WFCTL_SPEC_DIR` set only inside the
    agent's shell does not reach it, so the two can still disagree. When they
    do, the store is refused like any peer, which is the safe direction.

    None in place of a root that cannot be resolved. A malformed manifest makes
    `spec_root` raise on purpose, which is right for a command but wrong for a
    hook that runs before every Bash call, and a manifest of the wrong shape
    raises `AttributeError` or `TypeError` rather than a JSON error, hence the
    broad catch. When git cannot name the project, `project_name` falls back to
    the directory's own name, so the state root may be one nothing writes to,
    and exempting an unused directory allows no write that matters.
    """
    from pathlib import Path

    from wfctl.core import spec_root, state_root

    found: list[str | None] = []
    for find in (spec_root, state_root):
        try:
            found.append(str(find(Path(here))))
        except Exception:
            found.append(None)
    return found


def committable(
    here: str, shared: list[str | None], targets: list[str] | None = None,
) -> list[str]:
    """The shared roots, and folders in them, where a commit lands on a branch of
    the store's own.

    Whether a root qualifies is `_spec_store.owns_branch`, the same rule the
    store applies before it commits on its own, so the guard never refuses a
    hand commit in a folder where the store commits, or the other way round. A
    spec root one level inside a store worktree passes that rule and is still
    not a store, since it reads exactly like `<main>/specs` or a folder in a
    peer: the root has to be the top of its checkout, and that is checked here
    for the folders a commit names.

    A commit is often run from a feature's own folder, `<root>/129`, since that
    is the path `feature-paths` prints. Each of `targets` below a qualifying
    root is returned as well when git names that root as its top level. One
    that is a repository of its own names itself, and is left out.

    `_spec_store` is imported here rather than at the top because most guard
    calls never reach this function, and a module imported at the top is paid
    for on every Bash call.

    This reads the hook's environment, so a `GIT_DIR` exported only in the
    agent's shell is not seen, the same limit `shared_roots` states.
    """
    import os

    from wfctl import _spec_store

    found = [
        r for r in shared if r and os.path.isdir(r) and _spec_store.owns_branch(r, here)
    ]
    qualified = {os.path.realpath(r) for r in found}
    folders: list[str] = []
    for target in dict.fromkeys(os.path.realpath(t) for t in targets or []):
        if not any(target.startswith(r + "/") for r in qualified):
            continue
        if _spec_store.top_level(target) in qualified:
            folders.append(target)
    return found + folders


def _lands_in_store(here: str, spec_root: str | None, target: str) -> bool:
    """Whether git commits in `target` on a branch of the store's own, by the
    same rule `committable` applies to a commit there."""
    import os

    found = committable(here, [spec_root], [target])
    return target in {os.path.realpath(f) for f in found}


def _spec_root_refusal(payload: dict, folder: str, words: list[str]) -> str | None:
    """None when the user may approve `git -C <folder> <words>` at the prompt,
    or the refusal the agent reads instead.

    The words have to be on the list for the store's branch, and the host has
    to ask. A rebase upstream also has to read as the remote-tracking branch,
    since git looks up `origin/<branch>` as a tag or a local branch first, and
    a tag of that name made by mistake would put a rebase onto `main` behind
    a command that reads as the routine one. This doesn't stop an agent that
    moves the remote-tracking branch itself, which the record accepts beside
    the shared config.
    """
    from wfctl import _spec_store

    from . import _guard

    branch = _spec_store.local_branch(folder)
    if not _guard.prompt_words(words, branch):
        return _guard.store_git_message(folder, None, branch)
    if words[0] == "rebase" and words[1:2] == [f"origin/{branch}"]:
        resolved = _spec_store.full_ref_name(folder, words[1])
        if resolved != f"refs/remotes/{words[1]}":
            return _guard.store_upstream_message(folder, words[1], resolved)
    unasked = _host_wont_ask(payload)
    return _guard.store_git_message(folder, unasked, branch) if unasked else None


def _host_wont_ask(payload: dict) -> str | None:
    """None when Claude Code will show its prompt for an `ask`, or the line
    the refusal adds to say why it won't and what the user can do instead.

    The modes are the review check's, so the guard asks only where Claude Code
    is known to stop at an `ask`. In auto mode a matching `ask` rule let a
    command run with no prompt (#833), and Bob Shell names another tool and
    can't ask at all, so its line names no mode.

    If the import fails, the guard refuses the command. An exception leaving
    the hook exits 1, which the host reads as a failed hook, and the command
    would run.
    """
    terminal = "or run it in your own terminal."
    try:
        from wfctl._review_gate import PROMPTING_MODES
    except Exception as e:
        return (
            "  The guard couldn't tell whether Claude Code will ask you "
            f"({str(e) or type(e).__name__}). Run it in your own terminal."
        )
    if payload.get("tool_name") != "Bash":
        return "  This host can't ask you first. Run it in your own terminal."
    mode = payload.get("permission_mode")
    if not isinstance(mode, str) or not mode:
        return (
            "  Claude Code didn't say which permission mode it's in, so the guard "
            f"can't tell it will ask you. Switch to the default mode, {terminal}"
        )
    if mode not in PROMPTING_MODES:
        return (
            f"  Claude Code is in {mode} mode, where it doesn't reliably ask you "
            f"first. Switch to the default, accept-edits, or plan mode, {terminal}"
        )
    return None


_FILE_WRITE_REFUSAL = (
    "✗ a shell command can't write the review override file.\n"
    "  Change it with `wfctl config review`, which the user approves."
)
_UNPLAIN_WRITE_REFUSAL = (
    "✗ a change to the review settings has to run alone.\n"
    "  Run it plainly, as wfctl config review …, with no wrapper, second command, "
    "or shell characters."
)
_UNASKED_WRITE = "✗ wfctl config review changes who reviews, so the user has to approve it."


def _override_guard(command: str, payload: dict) -> int | None:
    """The exit code for a command that writes the review override, or None for
    any other command. Refuses when it can't tell, for the reason the review
    check does."""
    try:
        from wfctl import _review_gate

        kind = _review_gate.override_write(command)
        if kind is None:
            return None
        if kind == "file":
            refused = _FILE_WRITE_REFUSAL
        elif not _review_gate.lone_plain_write(command):
            refused = _UNPLAIN_WRITE_REFUSAL
        else:
            unasked = _host_wont_ask(payload)
            refused = f"{_UNASKED_WRITE}\n{unasked}" if unasked else ""
    except Exception as e:
        refused = (
            "✗ the guard couldn't read this command for a review settings change: "
            f"{str(e) or type(e).__name__}"
        )
    if refused:
        print(refused, file=sys.stderr)
        return 2
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": "This changes which reviewers check your work.",
    }}))
    return 0


def worktree_guard(stdin_text: str | bytes) -> int:
    """The guard's exit code for one payload: 2 to refuse, 0 to allow.

    Two checks run here, each in its own `try`. The review check refuses a
    pull request command while a review group has unreviewed commits
    (`_review_gate`), and refuses when it can't reach an answer. The worktree
    check refuses a command that reaches into another worktree, and allows
    when it can't decide. They share a process so every Bash call pays one
    interpreter start, not two (`622-review-check-in-worktree-guard.md`).

    Returning rather than raising so a caller can test the decision without a
    process. `cli.py` turns a 2 into the `typer.Exit` the hook contract wants.

    Bytes, from both callers, because the decode has to happen under the `except`
    below. Reading stdin as text in the caller moves the decode outside it, and
    an undecodable payload then leaves as a traceback and exit 1 instead of the
    silent 0 this function promises. `str` stays accepted for the tests.

    Every field is read defensively, because this runs before *every* Bash call
    and a traceback from it reaches the agent as a hook error on work that had
    nothing wrong with it. A payload this code cannot read describes no command,
    and no command crosses no boundary. Types too, not just presence:
    `{"tool_input": "…"}` raises on `.get` and a list `command` raises inside
    `re.findall`, both of which the first version of this block still allowed.
    """
    try:
        payload = json.loads(stdin_text or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 0
    if not isinstance(payload, dict):
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0

    # The review check comes first because `gh pr create` holds no "/", and the
    # fast path below would allow it. The substring test keeps a command that
    # can't match from importing `_review_gate` at all. An exception escaping
    # the check refuses rather than allows, since it was only reached by a
    # command that might open or merge a pull request.
    # Lowered once for the notes terms, since git reads config keys in any
    # case and `remote.origin.MIRROR` is the same setting as `mirror`.
    lowered = command.lower()
    # Quotes and backslashes removed for the accept terms, since `acc\ept` and
    # `ar""ch` are `accept` and `arch` to the shell. `arch` alone counts, as a
    # variable can stand in for `accept`, and so does `wfctl` beside any
    # expansion or brace, which can build both words when the shell runs.
    # `arch` stays a term of its own though `archive` trips it, because
    # `wf?tl arch $A` names no `wfctl` and no `accept`.
    # A backslash before a newline joins the two lines, so `ar\<newline>ch`
    # is `arch` to the shell, and the pair goes before the backslashes do.
    unquoted = command.replace("\\\n", "").translate(_QUOTING)
    if (
        "gh" in lowered or "merge" in command or "sign" in command
        or "approve" in command or "accept" in unquoted or "arch" in unquoted
        or "authorize" in unquoted
        or ("wfctl" in unquoted.lower() and any(c in command for c in "$`{"))
        # `$'\x77fctl'` spells any word in escapes the guard decodes.
        or "$'" in command
        or "notes" in lowered or "mirror" in lowered or ".push" in lowered
        or ("push" in lowered and "*" in command)
    ):
        try:
            from wfctl import _review_gate

            refused = _review_gate.refusal(command, payload.get("cwd"), payload)
        except Exception as e:
            # Whether `_review_gate` failed to import or a check couldn't reach
            # an answer, the exception's message is the reason.
            reason = str(e) or type(e).__name__
            # A plain line if even `_guard` won't import, since an exception
            # leaving this block would exit 1, which the host reads as a
            # failed hook rather than a refusal, and the command would run.
            try:
                from ._guard import review_check_failed

                refused = review_check_failed(reason)
            except Exception:
                refused = f"✗ the review check failed: {reason}"
        if refused:
            print(refused, file=sys.stderr)
            return 2

    # A write to the review override, which the user approves or runs
    # themselves. It's above the "/" exit because a plain write names no path.
    named = unquoted.lower()
    # "git" rather than ".git", so a path built from `git rev-parse
    # --git-common-dir` is read too.
    if (
        "config" in named and ("review" in named or "wfctl" in named)
        or "git" in named and "wfctl" in named
    ):
        code = _override_guard(command, payload)
        if code is not None:
            return code

    # The two `git` subprocesses below are ~10 ms, and a command with no "/" in
    # it can reach no worktree but this one: `_guard._ABS_PATH` only ever matches
    # a string containing one, so `refusal()` was always going to return None.
    # Cheaper than the regex it guards, and it sits here rather than lower down
    # because below this line the subprocesses have already been paid for.
    if "/" not in command:
        return 0

    # The payload's `cwd` is the session's, which is the one the guard is about.
    # This process's own cwd is the agent's project directory and can differ.
    here, roots = worktree_roots(payload.get("cwd") or ".")
    if not here:
        return 0

    from . import _guard

    message = _guard.refusal(command, here, roots)
    # The spec and state roots are resolved only once a command is already
    # headed for a refusal. Each can cost another git subprocess, for the main
    # checkout's manifest and for the project name, and nearly every command
    # that names a path names one in this worktree and was never going to need
    # either.
    # Whether a root takes commits costs up to five more, and one per feature
    # folder a commit names, so it is asked only of a command that runs git at
    # all.
    # Only the spec root is asked: nothing commits handoffs, and a state root
    # under a dotfiles repository would otherwise take commits nobody meant it
    # to.
    if not message:
        return 0
    shared = shared_roots(here)
    commits = (
        committable(here, shared[:1], _guard.commit_targets(command))
        if "git" in command else []
    )
    message = _guard.refusal(command, here, roots, shared=shared, committable=commits)
    if not message:
        return 0
    # A lone git command in the spec root goes to the user instead, when it's
    # on the list and the host will ask. The same git question as a commit
    # decides whether the folder is a store, since with a plain `<main>/specs`
    # a push or a rebase would act on the main checkout's branch. Either way a
    # store gets its own refusal, because the generic one says to hand off to
    # a session the store doesn't have.
    spec_root = shared[0] if shared else None
    found = _guard.store_git(command, here, roots, spec_root)
    if found and _lands_in_store(here, spec_root, found[0]):
        message = _spec_root_refusal(payload, *found)
        if message is None:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "permissionDecisionReason": (
                    f"The worktree guard lets only `git add` and `git commit` run "
                    f"in the spec root {found[0]} without asking. Approve to run "
                    f"this git command there."
                ),
            }}))
            return 0
    elif not found:
        # The same git command chained, piped, or written with an option before
        # its verb is refused as it was, and gets the refusal that says how to
        # write it so the guard can ask.
        chained = _guard.store_git_chain(command, here, roots, spec_root)
        if chained and _lands_in_store(here, spec_root, chained):
            message = _guard.store_git_chain_message(chained)
    # Straight to stderr, not through rich: exit 2 hands stderr to the model
    # verbatim, and rich would wrap it to this process's terminal width — which,
    # running under a hook, is whatever the agent inherited.
    print(message, file=sys.stderr)
    return 2
