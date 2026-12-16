"""What the store says about a failed git or gh call, without repeating it (#1175).

Git, ssh, and gh can each print part of a remote's address, and the store's
output ends up in agent logs. The store recognizes the causes below and says so
in its own words. Any other failure reads as one it can't explain.
"""
from __future__ import annotations

import pytest

from wfctl.session import _git_errors
from wfctl.session._git_errors import UNKNOWN, gh_failure, local_failure, remote_failure

REMOTE = [
    ("fatal: unable to access 'https://h/r/': Could not resolve host: h", "host wasn't found"),
    ("ssh: Could not resolve hostname h: Name or service not known\n"
     "fatal: Could not read from remote repository.", "host wasn't found"),
    ("fatal: unable to access 'https://h/r/': Failed to connect to h port 443 after 2 ms: "
     "Couldn't connect to server", "connection to the remote failed"),
    ("ssh: connect to host h port 22: Connection refused\n"
     "fatal: Could not read from remote repository.", "connection to the remote failed"),
    ("fatal: unable to access 'https://h/r/': SSL certificate problem: certificate has expired",
     "certificate couldn't be verified"),
    ("fatal: unable to access 'https://h/r/': server certificate verification failed. CAfile: none",
     "certificate couldn't be verified"),
    ("Host key verification failed.\nfatal: Could not read from remote repository.",
     "host key couldn't be verified"),
    ("git@h: Permission denied (publickey).\nfatal: Could not read from remote repository.",
     "refused the login"),
    ("remote: Invalid username or token.\nfatal: Authentication failed for 'https://h/r/'",
     "refused the login"),
    ("fatal: could not read Username for 'https://h': terminal prompts disabled",
     "git has no saved login"),
    ("fatal: unable to access 'https://h/r/': The requested URL returned error: 403",
     "refused access"),
    ("fatal: '/srv/r.git' does not appear to be a git repository\n"
     "fatal: Could not read from remote repository.", "found no repository there"),
    ("remote: Repository not found.\nfatal: repository 'https://h/r/' not found",
     "found no repository there"),
    ("To /srv/r.git\n ! [rejected]        a1 -> main (fetch first)\n"
     "error: failed to push some refs to '/srv/r.git'", "commits this machine doesn't have"),
    ("To /srv/r.git\n ! [remote rejected] a1 -> main (pre-receive hook declined)\n"
     "error: failed to push some refs to '/srv/r.git'", "the remote refused the push"),
]

LOCAL = [
    ("Author identity unknown\n\n*** Please tell me who you are.\n\nfatal: unable to auto-detect "
     "email address (got 'a@b.(none)')", "name and email"),
    ("error: gpg failed to sign the data\nfatal: failed to write commit object", "sign the commit"),
    ("error: cannot rebase: You have unstaged changes.\nerror: Please commit or stash them.",
     "a file changed"),
    ("fatal: write error: No space left on device", "disk is full"),
    ("fatal: detected dubious ownership in repository at '/s'", "another user owns"),
    ("error: No such remote 'x'", "isn't set up"),
    ("error: insufficient permission for adding an object to repository database .git/objects\n"
     "error: a: failed to insert into database\nfatal: adding files failed", "can't write to"),
    ("fatal: Unable to create '/s/.git/index.lock': Permission denied", "can't write to"),
    ("fatal: transport 'https' not allowed\n"
     "fatal: could not fetch 1a2b from promisor remote", "tried to use the network"),
]


@pytest.mark.parametrize(("said", "cause"), REMOTE)
def test_a_cause_git_names_is_passed_on_with_a_next_step(said: str, cause: str) -> None:
    """The user has to find out what to fix without git's own words (C89)."""
    told = remote_failure(said)

    assert cause in told and ", so " in told


@pytest.mark.parametrize(("said", "cause"), LOCAL)
def test_a_local_cause_is_passed_on_with_a_next_step(said: str, cause: str) -> None:
    """C89, for a call that reaches no remote."""
    told = local_failure(said)

    assert cause in told and ", so " in told


@pytest.mark.parametrize("said", [
    "",
    "fatal: something new in a later git",
    # Only a server said this, and it can say anything.
    "remote: fatal: Authentication failed for 'https://h/r/'",
    # `failed to push` alone is what a pre-push hook leaves.
    "error: failed to push some refs to '/srv/r.git'",
    # The words are in the address, not in what git said about it.
    "fatal: something about 'https://h/Authentication failed for/r.git'",
    "fatal: something about '/srv/Could not resolve host/r.git'",
    # Two causes, and nothing says which one stopped the call.
    "git@h: Permission denied (publickey).\nfatal: '/srv/r.git' does not appear to be a git repository",
    " ! [rejected]        v1 -> v1 (would clobber existing tag)",
])
def test_an_unclear_failure_is_called_unclear(said: str) -> None:
    """A wrong cause costs the user more than none (C89)."""
    assert remote_failure(said) == UNKNOWN


@pytest.mark.parametrize("said", [said for said, _ in REMOTE + LOCAL])
def test_nothing_git_said_is_repeated(said: str) -> None:
    """What the store prints comes from a fixed list, so no address can be in it,
    whatever form it has (C89)."""
    fixed = {UNKNOWN, *(told for _, told in (*_git_errors.REMOTE, *_git_errors.LOCAL))}

    assert {remote_failure(said), local_failure(said)} <= fixed


@pytest.mark.parametrize(("said", "told"), [
    ("gh: Not Found (HTTP 404)", "no such repository"),
    ("gh: Bad credentials (HTTP 401)", "gh auth login"),
    ("To get started with GitHub CLI, please run:  gh auth login", "gh auth login"),
    ("error connecting to api.github.com\ncheck your internet connection", "couldn't reach GitHub"),
    ("something new about qzkvwjx2", "gh failed for a reason wfctl doesn't know"),
])
def test_what_gh_said_isnt_repeated(said: str, told: str) -> None:
    """gh names the proxy it failed to reach, which can hold a password (C89)."""
    assert told in gh_failure(said)
    assert "qzkvwjx2" not in gh_failure(said)
