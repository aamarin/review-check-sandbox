"""The definition of done: read it, run it, record what happened.

Separate from `_pipeline` because this module spawns subprocesses and writes
state, while `_pipeline` is pure inference over files. Folded together, step
inference could not be exercised without a subprocess — and `_infer_steps` is the
most heavily tested function in the package.

The record this module writes is what `_pipeline` reads to decide whether
`implement` is done. Nothing here accepts a verdict from its caller: the whole
point of #69 is that the agent doing the work does not get to certify it.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from rich.console import Console
from rich.markup import escape

from wfctl.core import append_event, spec_root, write_atomic

# highlight=False: this output is read beside a test runner's own, and rich
# colourising argv tokens makes the two hard to tell apart.
console = Console(highlight=False)

CONFIG_PATH = "wfctl.json"
RECORD_NAME = "verify.json"
# A light run keeps its own file, so a light run at the same commit as a full
# pass can't erase the pass the PR needs (`design/935-verify-kinds-in-separate-records`).
LIGHT_RECORD_NAME = "verify-light.json"

# Every key a record must carry to be usable. A record missing any of them is
# treated as absent rather than partially trusted — see `load_record`.
_RECORD_FIELDS = ("command", "exit", "failed", "sha", "dirty", "inconclusive", "at")


def load_config(repo_root: Path) -> tuple[list[list[str]], list[str]]:
    """Return (definition of done, problems). Both empty means none configured.

    Problems are returned rather than raised so `doctor` can report them without
    catching, and so a caller that only wants to know "is anything configured"
    does not have to guard. A non-empty problem list always comes with an empty
    command list: a config that is half-valid is not a definition of done.

    A string entry is rejected, never split on whitespace. Splitting is exactly
    how `"pytest && rm -rf /"` becomes two commands, and the repository can ask
    for a shell explicitly — `["sh", "-c", "..."]` — where a reviewer sees it.
    """
    data, errs = _read_config(repo_root)
    if data is None:
        return [], errs
    verify = data.get("verify")
    if verify is None:
        return [], []
    commands, errs = _parse_commands("verify", verify)
    return ([], errs) if errs else (commands, [])


def load_light_config(repo_root: Path) -> tuple[list[list[str]] | None, list[str]]:
    """Return (light list, problems) from `verify_light`.

    `None` means the key is missing, so the repository hasn't chosen and the
    notice prints. `[]` means it chose to run the full list every round. A
    malformed list is `None` with its problems, so every reader falls back to the
    full list rather than running part of a light list.

    `load_config` never reads this key, so a typo in the optional light list
    can't cost a repository the full check it already had.
    """
    data, _ = _read_config(repo_root)
    if data is None or "verify_light" not in data:
        return None, []
    commands, errs = _parse_commands("verify_light", data["verify_light"])
    return (None, errs) if errs else (commands, [])


def _read_config(repo_root: Path) -> tuple[dict | None, list[str]]:
    """The parsed `wfctl.json` object, or None with the reason it can't be read.

    A missing file is `(None, [])`, since no file means no configuration.
    """
    path = repo_root / CONFIG_PATH
    if not path.exists():
        return None, []
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        return None, [f"{CONFIG_PATH}: not valid JSON ({e})"]
    if not isinstance(data, dict):
        return None, [f"{CONFIG_PATH}: top level must be an object"]
    return data, []


def _parse_commands(key: str, value: object) -> tuple[list[list[str]], list[str]]:
    """Check one command list's shape, naming `key` in every problem.

    `verify` and `verify_light` share it, so the two lists can't drift apart in
    what they accept.
    """
    if not isinstance(value, list):
        return [], [f"{CONFIG_PATH}: '{key}' must be a list of commands"]
    commands: list[list[str]] = []
    errs: list[str] = []
    for i, entry in enumerate(value, 1):
        if isinstance(entry, str):
            errs.append(
                f"{CONFIG_PATH}: '{key}' entry {i} must be a non-empty list of "
                "strings, got a string — write it as argv, e.g. [\"pytest\", \"-q\"]"
            )
        elif (
            not isinstance(entry, list)
            or not entry
            or not all(isinstance(t, str) for t in entry)
        ):
            errs.append(
                f"{CONFIG_PATH}: '{key}' entry {i} must be a non-empty list of strings"
            )
        else:
            commands.append(entry)
    return commands, errs


def record_path(agent_dir: Path) -> Path:
    return agent_dir / RECORD_NAME


def light_record_path(agent_dir: Path) -> Path:
    return agent_dir / LIGHT_RECORD_NAME


def load_light_record(agent_dir: Path) -> dict | None:
    """The last light run's record, or None, by the rules `load_record` gives."""
    return _load_record_at(light_record_path(agent_dir))


def load_record(agent_dir: Path) -> dict | None:
    """The last completed run's record, or None.

    None for absent, unreadable, unparseable, or missing any field. There is no
    migration path and none is needed — re-running regenerates it — so a record
    this function cannot fully interpret is treated as no record at all. The
    alternative is trusting a verdict whose provenance we cannot read.
    """
    return _load_record_at(record_path(agent_dir))


def _load_record_at(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict) or any(f not in data for f in _RECORD_FIELDS):
        return None
    return data


def write_record(agent_dir: Path, record: dict) -> None:
    """Write atomically: `status` runs constantly while a run takes minutes."""
    write_atomic(record_path(agent_dir), json.dumps(record, indent=2))


def write_light_record(agent_dir: Path, record: dict) -> None:
    write_atomic(light_record_path(agent_dir), json.dumps(record, indent=2))


# What `wfctl measure` writes into a spec folder.
_MEASUREMENT_FILES = ("measurement-records.jsonl", "measurement.json", "measurement.md")


def _measurement_excludes(repo_root: Path) -> list[str]:
    """Pathspecs leaving measurements out of the dirty check, when the specs are
    kept in the repo.

    `pre-open` and `review check` collect after they read the tree, so counting
    these files would make each result stale as soon as it was written.
    """
    specs = spec_root(repo_root).resolve()
    if not specs.is_relative_to(repo_root.resolve()):
        return []
    inside = specs.relative_to(repo_root.resolve())
    # Joined as a path, so specs kept at the repo root give no leading `./`.
    return [f":(exclude,top,glob){(inside / '**' / name).as_posix()}" for name in _MEASUREMENT_FILES]


def code_identity(repo_root: Path) -> tuple[str, bool]:
    """Return (commit sha, whether the tree has uncommitted changes).

    The sha alone identifies the last commit, not the code on disk — an agent
    that edits without committing leaves HEAD untouched. `--porcelain` counts
    untracked files too, deliberately: a new source file is untracked until it is
    added, and excluding it would let unverified code reach a passing verdict.

    A repository with no commits yields an empty sha, which never matches a later
    read. That is honest: there is nothing to verify against yet.

    If `git status` fails, the tree reads as dirty. It prints nothing when it
    fails, so its output alone would read as a clean tree.
    """
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True
    )
    sha = head.stdout.strip() if head.returncode == 0 else ""
    porcelain = subprocess.run(
        # The flag overrides `status.showUntrackedFiles`, which can hide new files.
        ["git", "status", "--porcelain", "--untracked-files=normal", "--", ":/",
         *_measurement_excludes(repo_root)],
        cwd=repo_root, capture_output=True, text=True
    )
    return sha, porcelain.returncode != 0 or bool(porcelain.stdout.strip())


class CommandResult(NamedTuple):
    """What one verify command did: how it ended and how long it took."""

    argv: list[str]
    exit: int
    seconds: float


def run_verification(repo_root: Path, commands: list[list[str]]) -> list[CommandResult]:
    """Run every command in order and return one result for each.

    Output is inherited, not captured: a suite that runs for minutes behind
    `capture_output=True` prints nothing until it finishes, which is
    indistinguishable from a hang. The verdict comes from the exit code either
    way, so capturing buys nothing the record needs. This is the one place the
    tracker dispatch's buffered pattern is deliberately not reused.

    Every command runs even after one fails (FR-013), so a single run reports
    every problem rather than making the user re-run to find the next one.

    A command that cannot be executed at all is a failure, not a configuration
    problem (FR-023). Reporting complete because the checker is absent is the
    defect this feature exists to remove. It records the shell's own codes, 127
    for a missing executable and 126 for one that can't run.

    Never `shell=True`. Tokens arrive from a tracked file and are passed as argv,
    so `$(...)`, backticks and `;` are inert.
    """
    results: list[CommandResult] = []
    for argv in commands:
        console.print(f"[dim]→[/dim] {escape(shlex.join(argv))}")
        started = time.monotonic()
        try:
            code = subprocess.run(argv, cwd=repo_root).returncode
        except (FileNotFoundError, NotADirectoryError):
            console.print(f"[red]✗ {escape(argv[0])}: no such executable[/red]")
            code = 127
        except OSError as exc:
            # PermissionError, a bare OSError such as ENOEXEC for a file with the
            # execute bit and no format the system can run, and resource errors
            # such as EMFILE. Each names its own cause.
            console.print(f"[red]✗ {escape(argv[0])}: {escape(exc.strerror or str(exc))}[/red]")
            code = 126
        results.append(CommandResult(argv, code, time.monotonic() - started))
    return results


def _now() -> str:
    """UTC, second precision — the same format `append_event` writes."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def perform(agent_dir: Path, repo_root: Path, branch: str, *, light: bool = False) -> int:
    """Run the definition of done, record the outcome, return an exit code.

    `light` picks the `verify_light` list. A missing light list refuses and
    writes nothing, and an empty one runs the full list as a full run, since
    the kind a record carries comes from the list wfctl ran, never from the
    flag the agent passed.
    """
    if light:
        light_commands, light_errs = load_light_config(repo_root)
        if light_errs:
            for e in light_errs:
                console.print(f"[red]✗ {escape(e)}[/red]")
            return 1
        if light_commands is None:
            for line in NOTICE:
                console.print(escape(line), soft_wrap=True)
            return 1
        if light_commands:
            # `light_list` counts a light record only with a valid, non-empty
            # full list behind it, so a run without one would print a pass the
            # pipeline never reads.
            full, full_errs = load_config(repo_root)
            if full_errs or not full:
                problems = full_errs or light_notice(repo_root)[1]
                for e in problems:
                    console.print(f"[red]✗ {escape(e)}[/red]")
                return 1
            return _run_and_record(agent_dir, repo_root, branch, light_commands, kind="light")
        console.print(
            "ℹ wfctl.json sets verify_light to [], so this repository runs "
            "the full list every round.",
            soft_wrap=True,
        )

    commands, errs = load_config(repo_root)
    if errs:
        for e in errs:
            console.print(f"[red]✗ {escape(e)}[/red]")
        return 1
    if not commands:
        console.print(
            "ℹ No definition of done configured — nothing to verify.\n"
            "  Add a `verify` list to wfctl.json."
        )
        return 0

    code = _run_and_record(agent_dir, repo_root, branch, commands, kind="full")
    if not light:
        notice, problems = light_notice(repo_root)
        for problem in problems:
            console.print(f"[red]✗ {escape(problem)}[/red]")
        for line in notice:
            console.print(escape(line), soft_wrap=True)
    return code


# Two lines, because the second names both choices and the first is what a
# repository reads in a scrolled log to know why every round ran the full list.
NOTICE = (
    "ℹ wfctl.json declares no verify_light, so every review round runs the full list.",
    '  Declare a light list to run between rounds, or set "verify_light": [] to keep full runs.',
)


def light_notice(repo_root: Path) -> tuple[list[str], list[str]]:
    """Return (notice lines, light-list problems) for `verify` and `check config`.

    The notice prints only when `verify` is a valid non-empty list and
    `verify_light` is missing, since otherwise its first line isn't true. A
    malformed `verify_light` gives its problems instead. A `verify_light`
    declared with no `verify` list is a problem too, since no step reads a light
    pass without a full list behind it.
    """
    commands, errs = load_config(repo_root)
    light, light_errs = load_light_config(repo_root)
    if light_errs:
        return [], light_errs
    if light and not commands and not errs:
        return [], [
            f"{CONFIG_PATH}: 'verify_light' is declared but there's no 'verify' "
            "list, so nothing reads a light pass"
        ]
    if light is None and commands and not errs:
        return list(NOTICE), []
    return [], []


def _run_and_record(
    agent_dir: Path, repo_root: Path, branch: str, commands: list[list[str]],
    *, kind: str,
) -> int:
    """Run one list, write its record and event, and print the verdict.

    `kind` is `"full"` or `"light"`. It picks the record file, goes into the
    event for `wfctl timings`, and marks a light verdict as `(light)`.

    Identity is captured before *and* after the run. A suite takes minutes and an
    agent edits while it runs; one capture cannot tell a clean run from a run
    whose tree moved underneath it, and a verdict against a moving tree describes
    neither state (FR-016).

    Identity is `(sha, dirty)` and `dirty` is a boolean, so a change made while
    the tree is *already* dirty leaves the pair unchanged and reads as
    conclusive. That is sound rather than a hole: a record taken on a dirty tree
    never reports complete, so the undetectable case is also the harmless one.
    The case that matters — a clean tree that stops being clean — flips the flag.

    Nothing is written until every command has finished (FR-017), so a record's
    existence is itself proof the run completed. An interrupt leaves the previous
    record untouched — `run_verification` raises straight through this function
    and the write below is never reached.
    """
    run_started = time.monotonic()
    sha_before, dirty_before = code_identity(repo_root)
    results = run_verification(repo_root, commands)
    sha_after, dirty_after = code_identity(repo_root)
    total_seconds = time.monotonic() - run_started
    failed = [r.argv for r in results if r.exit != 0]
    exit_code = 1 if failed else 0
    inconclusive = (sha_before, dirty_before) != (sha_after, dirty_after)

    record = {
        "command": commands,
        "exit": exit_code,
        "failed": failed,
        "sha": sha_before,
        "dirty": dirty_before,
        "inconclusive": inconclusive,
        "at": _now(),
    }
    (write_light_record if kind == "light" else write_record)(agent_dir, record)
    # `branch` is what splits a shared `WFCTL_STATE_DIR` log back into branches
    # for `wfctl timings`, as it does for every other event that carries one.
    append_event(
        agent_dir, "verify", branch=branch, kind=kind, exit=exit_code, sha=sha_before,
        failed=[shlex.join(c) for c in failed], inconclusive=inconclusive,
        # `wfctl measure` reads the event, not the record, to tell whether the
        # run was on committed code. `inconclusive` doesn't say, since a tree
        # that was dirty before and after the run is conclusive.
        dirty=dirty_before,
        seconds=round(total_seconds, 1),
        # `wfctl timings` groups runs by this text, so it's `shlex.join`: with a
        # plain join, `["a b"]` and `["a", "b"]` would count as one command.
        commands=[
            {
                "command": shlex.join(r.argv),
                "exit": r.exit,
                "seconds": round(r.seconds, 1),
            }
            for r in results
        ],
    )

    short = sha_before[:7] or "no commit"
    total = len(commands)
    label = " (light)" if kind == "light" else ""
    if inconclusive:
        console.print("[red]✗ inconclusive — the tree changed while verifying; re-run[/red]")
        return 1
    if failed:
        console.print(f"[red]✗ failed{label} — {len(failed)} of {total} at {short}[/red]")
        for argv in failed:
            console.print(f"    {escape(shlex.join(argv))}")
        return 1

    console.print(f"[green]✓[/green] verified{label} — {total} of {total} passed at {short}")
    if dirty_before:
        console.print(
            "[yellow]⚠[/yellow] working tree has uncommitted changes — "
            "commit to reach ● implement"
        )
    return 0
