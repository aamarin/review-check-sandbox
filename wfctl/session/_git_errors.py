"""Why a git or gh call failed, in wfctl's words.

Git, ssh, gh, and a hook can each print a remote's address or part of it, with a
password in it, and what the store prints ends up in agent logs. Three fixes
looked for the password in that text, and each missed a form
(`review-report-single-destination`). So the text is only ever compared with the
causes below, and what's printed comes from this file.
"""
from __future__ import annotations

import re

# Printed when no cause below matches, or more than one does. A wrong cause sends
# the user to fix the wrong thing.
UNKNOWN = "wfctl can't tell why"


def _causes(*rows: tuple[str, str]) -> tuple[tuple[re.Pattern[str], str], ...]:
    return tuple((re.compile(pattern, re.MULTILINE), told) for pattern, told in rows)


# Each pattern matches a whole line or its fixed start or end, since an address in
# the middle of one can hold any words.
_HTTP = r"^fatal: unable to access '.*': "
REMOTE = _causes(
    (rf"{_HTTP}Could not resolve host|^ssh: Could not resolve hostname ",
     "the remote's host wasn't found, so check the network and the remote's address"),
    (rf"{_HTTP}(?:Failed to connect|Couldn't connect|Connection timed out)"
     r"|^ssh: connect to host \S+ port \d+: ",
     "the connection to the remote failed, so check the network and the remote's address"),
    (rf"{_HTTP}(?:SSL certificate problem|server certificate verification failed)",
     "the remote's certificate couldn't be verified, so check the remote's address before you "
     "trust it"),
    (r"^Host key verification failed\.$",
     "the remote's host key couldn't be verified, so check that it's the right host before you "
     "trust the key"),
    (r"^fatal: Authentication failed for '|: Permission denied \([a-z,-]+\)\.$",
     "the remote refused the login, so check the login git uses for it"),
    (r"^fatal: could not read (?:Username|Password) for '",
     "git has no saved login for the remote, so save one with a credential helper"),
    (rf"{_HTTP}The requested URL returned error: 403$",
     "the remote refused access, so check that your login can write to it"),
    (r"^fatal: '.*' does not appear to be a git repository$|^fatal: repository '.*' not found$"
     r"|^ERROR: Repository not found\.$",
     "git found no repository there, so check the remote's address and what your login can see"),
    (r"^\s*! \[rejected\].* \((?:fetch first|non-fast-forward)\)$",
     "the remote has commits this machine doesn't have, so run `wfctl store state` again"),
    (r"^\s*! \[remote rejected\] ",
     "the remote refused the push, so check its hooks and branch rules"),
)
LOCAL = _causes(
    (r"^\*\*\* Please tell me who you are\.$",
     "git has no name and email to commit with, so set `user.name` and `user.email`"),
    (r"^error: gpg failed to sign the data",
     "git couldn't sign the commit, so check your signing key"),
    (r"^error: cannot rebase: You have unstaged changes\.$",
     "a file changed while the store ran, so run `wfctl store state` again"),
    (r"^(?:fatal|error): .*: No space left on device$",
     "the disk is full, so free some space"),
    (r"^fatal: detected dubious ownership in repository at '",
     "another user owns the state dir's repository, so fix its owner or add it to git's "
     "`safe.directory`"),
    (r"^error: insufficient permission for adding an object to repository database ",
     "git can't write to the state repository, so check the permissions of `.git/objects`"),
    (r"^fatal: Unable to create '.*': Permission denied$",
     "git can't write to the state repository, so check the permissions of its `.git` folder"),
    (r"^fatal: transport '.*' not allowed$",
     "git, or a hook it ran, tried to use the network, and wfctl allows that only for its own "
     "fetch and push, so check the state repository's hooks and submodules"),
    (r"^error: No such remote '",
     "the remote in the branch's upstream isn't set up, so set the upstream again"),
)


def _cause(said: str, causes: tuple[tuple[re.Pattern[str], str], ...]) -> str:
    # A server can send any text, and git marks each line of it.
    lines = "\n".join(x for x in said.splitlines() if not x.startswith("remote:"))
    found = [told for pattern, told in causes if pattern.search(lines)]
    return found[0] if len(found) == 1 else UNKNOWN


def remote_failure(said: str) -> str:
    """Why a call that reaches a remote failed."""
    return _cause(said, REMOTE)


def local_failure(said: str) -> str:
    """Why a call that stays on this machine failed."""
    return _cause(said, LOCAL)


def gh_failure(said: str) -> str:
    """Why `gh` didn't answer. It can name a proxy, whose address can hold a
    password."""
    if re.search(r"\(HTTP 404\)$", said, re.MULTILINE):
        return "GitHub shows your login no such repository"
    if re.search(r"\(HTTP 401\)$|gh auth login$", said, re.MULTILINE):
        return "gh isn't logged in, so run `gh auth login`"
    if re.search(r"^error connecting to ", said, re.MULTILINE):
        return "gh couldn't reach GitHub, so check the network"
    return "gh failed for a reason wfctl doesn't know, so check it with `gh auth status`"
