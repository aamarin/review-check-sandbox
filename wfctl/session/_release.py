"""Whether review reports may leave the machine (`review-report-sync-opt-in`).

A report that reached a public repository can't be taken back, so every answer
but a clear yes keeps the reports local.
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from wfctl import _review
from wfctl._spec_store import NETWORK_TIMEOUT


# The addresses wfctl can read with certainty. Nothing after the username can
# hold an `@`, since the part before it could then be a password. `login` can
# hold anything that can't end it, because it's never printed.
_WEB = re.compile(
    r"(?P<scheme>(?:https?|ssh|git|file)://)(?:(?P<login>[^@/?#]*)@)?"
    r"(?P<rest>(?:[\w.-]+|\[[0-9a-f:.]+\])?(?::[0-9]+)?(?:/[^@?#\s]*)?)(?P<query>[?#][^@]*)?",
    re.IGNORECASE | re.ASCII,
)
_SSH = re.compile(r"(?:(?P<login>[^@/:?#]*)@)?(?P<rest>[\w.-]+:[^@%?#\s]*)", re.ASCII)
# A remote's name, or a folder. Only a full path can hold an `@`, since a token
# typed without its `https://` starts with the token.
_LOCAL = re.compile(r"/.*|[^@%:?#\s]+", re.DOTALL)
# Why a call failed, by what git, curl, or ssh says. The first match counts.
_WHY = (
    (("[rejected]", "[remote rejected]"), "the remote rejected the push"),
    (("Could not resolve",), "the host wasn't found"),
    (("Failed to connect", "Couldn't connect", "Connection refused", "timed out"),
     "the connection failed"),
    (("Authentication failed", "could not read Username", "could not read Password",
      "Permission denied", "returned error: 403"), "the login was refused"),
    (("not found", "does not appear to be a git repository"), "there's no repository there"),
)


def _parts(address: str) -> tuple[str, str] | None:
    """What of `address` can be printed, and the username, password, and query
    that can't. None when wfctl can't tell them apart."""
    if _LOCAL.fullmatch(address):
        return address, ""
    web = _WEB.fullmatch(address)
    if web:
        return web["scheme"] + web["rest"], (web["login"] or "") + (web["query"] or "")
    ssh = _SSH.fullmatch(address)
    return (ssh["rest"], ssh["login"] or "") if ssh else None


def shown_address(address: str) -> str:
    """`address` as the store prints it. One wfctl can't read isn't printed at
    all, since taking out what looks like the password left part of some."""
    parts = _parts(address)
    return parts[0] if parts else "an address wfctl can't show"


def has_login(address: str) -> bool:
    """Whether an error about `address` can hold something to hide. `git` is the
    username every host uses for ssh."""
    parts = _parts(address)
    return parts is None or parts[1] not in ("", "git")


def hidden_reason(said: str, address: str) -> str:
    """Why a call to `address` failed, in wfctl's words. Git can decode or split
    a password before it prints one, so no search of `said` is sure to find it."""
    why = next((why for marks, why in _WHY if any(m in said for m in marks)), "git failed")
    return (f"{why} for {shown_address(address)}, and git's error isn't shown because it can "
            "repeat the username or password")


class Visibility(NamedTuple):
    """What GitHub said about the repository at a push address. `reason` says
    why it isn't confirmed private."""

    private: bool
    reason: str = ""


Lookup = Callable[[str], Visibility]


def refusal(
    repo_root: Path, push: tuple[str, ...], lookup: Lookup, timeout: float,
) -> str | None:
    """Why this project's reports can't go to the `push` addresses, or None.

    GitHub comes last, so a project that doesn't allow sync never makes a call.
    `timeout` is for reading the setting."""
    setting = _review.trunk_allows(repo_root, _review.SYNC_FINDINGS, timeout)
    if not setting.allowed:
        return setting.reason
    if len(push) != 1:
        return (f"the state repository pushes to {len(push)} addresses, and wfctl sends reports "
                "to only one")
    answer = lookup(push[0])
    if answer.private:
        return None
    return f"GitHub didn't confirm that {shown_address(push[0])} is private: {answer.reason}"


# The three forms of a github.com address. Anything else isn't confirmed, such
# as an SSH alias, which can lead to any host.
#
# A `?` or `#` before the `@` ends the host, so git would contact the server
# named in front of it, and some parsers treat `\` the same way. `re.ASCII` is
# needed because `re.IGNORECASE` also matches `i` to the dotless and dotted i,
# which belong to other domains.
_GITHUB = re.compile(
    r"(?:https://(?:[^/?#\\@\s]*@)?github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"(?P<owner>[a-z0-9_-]+)/(?P<name>[a-z0-9._-]+?)(?:\.git)?/?",
    re.IGNORECASE | re.ASCII,
)


def github_visibility(address: str) -> Visibility:
    """Whether GitHub confirms that the repository at `address` is private.

    `--hostname` keeps `GH_HOST` from sending the question to another server,
    which could answer for a repository of the same name."""
    found = _GITHUB.fullmatch(address)
    if found is None or found["name"] in {".", ".."}:
        return Visibility(False, "it isn't a github.com address")
    try:
        asked = subprocess.run(
            ["gh", "api", "--hostname", "github.com", f"repos/{found['owner']}/{found['name']}",
             "--jq", ".visibility"],
            capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
            timeout=NETWORK_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return Visibility(False, f"gh timed out after {NETWORK_TIMEOUT}s")
    except FileNotFoundError:
        return Visibility(False, "gh isn't installed")
    except OSError as e:
        return Visibility(False, f"gh didn't run ({e})")
    if asked.returncode:
        said = asked.stderr.strip().splitlines()
        return Visibility(False, said[-1] if said else f"gh exited {asked.returncode}")
    word = asked.stdout.strip()
    if word == "private":
        return Visibility(True)
    if word in {"public", "internal"}:
        return Visibility(False, f"the repository is {word}")
    return Visibility(False, "gh gave no answer wfctl knows")
