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
from ._git_errors import gh_failure


class Visibility(NamedTuple):
    """What GitHub said about the repository at a push address. `reason` says
    why it isn't confirmed private."""

    private: bool
    reason: str = ""


Lookup = Callable[[str], Visibility]


def refusal(
    repo_root: Path, push: tuple[str, ...], called: str, lookup: Lookup, timeout: float,
) -> str | None:
    """Why this project's reports can't go to the `push` addresses, or None.

    GitHub comes last, so a project that doesn't allow sync never makes a call.
    `called` is what to print for the address, which can hold a password.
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
    return f"GitHub didn't confirm that the repository at {called} is private: {answer.reason}"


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
            timeout=NETWORK_TIMEOUT, start_new_session=True,
        )
    except subprocess.TimeoutExpired:
        return Visibility(False, f"gh timed out after {NETWORK_TIMEOUT}s")
    except FileNotFoundError:
        return Visibility(False, "gh isn't installed")
    except OSError as e:
        return Visibility(False, f"gh didn't run ({e})")
    if asked.returncode:
        return Visibility(False, gh_failure(asked.stderr.strip()))
    word = asked.stdout.strip()
    if word == "private":
        return Visibility(True)
    if word in {"public", "internal"}:
        return Visibility(False, f"the repository is {word}")
    return Visibility(False, "gh gave no answer wfctl knows")
