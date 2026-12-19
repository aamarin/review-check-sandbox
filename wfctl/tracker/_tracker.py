"""Issue-tracker dispatch — run the active backend's command for a verb.

The active backend is named by the ``tracker`` key in ``.wf-skills-manifest.json``
and defined by a map of verb -> argv template. ``github`` is read from this
package's ``backends/github/``, and any other name from the repository's
``.agents/trackers/<name>.json``.
The supported-verb set IS the map's keys, so a backend cannot misdeclare its
capabilities. Substitution builds argv *tokens* (never a shell string), so a
``{comment}`` containing ``$(...)`` or quotes is inert.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.markup import escape

from wfctl.core import append_event, load_manifest

# highlight=False: don't let rich wrap quoted tokens (issue ids, verb names) in
# ANSI — this output is parsed by agents, so keep it plain.
console = Console(highlight=False)

_PLACEHOLDER = re.compile(r"\{(\w+)\}")

# The verb contract: verb -> the placeholders its argv may use. The key set here
# IS the set of valid verbs; a config using anything else is rejected. Kept in
# sync with the scaffold-tracker skill's table. `{me}` (from `identity`) is
# allowed in any verb, so it isn't listed per-verb.
ALLOWED = {
    "list": set(), "view": {"id"}, "close": {"id", "comment"},
    "comment": {"id", "body"}, "create": {"title", "body"},
    "label": {"id", "action", "label"},
    # `edit` writes one field per call, with `field` set to `title` or `body`,
    # because every placeholder is required and a caller changing only the body
    # has no title to pass. The design record
    # `issue-edit-one-field-per-call.md` says why this beat optional
    # placeholders and a verb per field.
    "edit": {"id", "field", "value"},
    # `labels` reads what `label` writes, and is separate because reading is the
    # half a backend can decline. A tracker with no way to list an issue's labels
    # leaves it out, rather than a reader guessing from whatever `view` printed.
    "labels": {"id"},
    # `label-events` prints when one label was added and removed, one
    # `labeled` or `unlabeled` line with its time, separated by a tab. `labels`
    # can't say when a label was added, and `wfctl measure` counts only the
    # time it was on.
    "label-events": {"id", "label"},
    # `fields` reads an issue's or a change's attributes as data, where `view`
    # returns whatever the backend's client prints for a human. Separate from
    # `view` for the reason `labels` is separate from `label`: reading is the
    # half a backend can decline, and a caller that fell back to parsing `view`
    # would read every other backend as having nothing set — silently, which is
    # the mistake a label read parsing `view` once made.
    "fields": {"id"},
    # `content` prints an issue's title and body and nothing else, so a test
    # plan can hash it and see when the issue's text changed. `view` prints
    # whatever the client shows a person, and on GitHub that includes links,
    # labels, and the comment count, which change while the text stays the
    # same and made #877's own plan read as stale.
    "content": {"id"},
    # `state` reads whether an issue is open, in wfctl's words rather than the
    # tracker's: `open`, `closed` or `missing`. The backend owns which word
    # applies and wfctl owns what each does to a session
    # (`backend-tracker-maps-issue-state`). A separate verb rather than a key
    # read out of `fields`, because that contract says wfctl never reads a
    # backend's keys by name; a backend that cannot say leaves it out, and
    # `wfctl start` then checks the branch's key alone.
    "state": {"id"},
    # `start`/`stop` say when work on an issue began and stopped; what a backend
    # does with that is its own business. A tracker with a board moves a column,
    # one without it declines the verb and the caller carries on — which is why
    # the pair is named for the event rather than for the column, and why
    # neither takes a status to write.
    "start": {"id"}, "stop": {"id"},
    # `parent` names the issue's parent, such as an epic, for the session report.
    # The backend prints it as one line in its own words and wfctl never parses
    # it (`tracker-reads-report-failure`), so a tracker with no parents leaves
    # the verb out and the report prints `unsupported`.
    "parent": {"id"},
    # `search` finds issues whose text matches `{query}`, open and closed, so an
    # agent can check for a duplicate before it files. `{limit}` is optional, and
    # wfctl reads a full page as incomplete either way
    # (`backend-tracker-searches-issues`).
    "search": {"query", "limit"},
    # `attach` uploads a drawing and rewrites the body's reference to it. It
    # sends the whole body from `{body_file}`, because a tracker such as GitHub
    # rewrites only a reference in the body it was handed, and wfctl reads the
    # body back through `content` to see whether the drawing shows
    # (`backend-tracker-attaches-drawings`).
    "attach": {"id", "file", "alt", "body_file"},
}
# The `changes` section (PRs / patchsets) supports a smaller verb set. `branch`
# takes a branch name rather than a change id, because a session knows its
# branch and not the number of the change opened from it.
ALLOWED_CHANGES = {
    "list": set(), "view": {"id"}, "fields": {"id"}, "branch": {"branch"},
    # The two verbs an attach needs, with the same contract as for issues.
    "attach": {"id", "file", "alt", "body_file"}, "content": {"id"},
}

# Placeholders any verb may use. `{me}` is the config's `identity`, and
# `{backend_dir}` is the folder the config was read from, so a verb can name a
# script kept beside its config and still run from the repository root.
_ANYWHERE = frozenset({"me", "backend_dir"})

# Placeholders a verb's template must use, keyed by section and verb. `edit` is
# called once per field, so a template without `{field}`, such as
# `["jira", "edit", "{id}", "--summary", "{value}"]`, writes the body over the
# title on a two-field edit and reports both writes as successful. A `search`
# without `{query}` returns issues unrelated to the words. For every other
# verb, leaving a placeholder out loses that value and nothing else.
_REQUIRED = {
    ("verbs", "edit"): {"id", "field", "value"},
    ("verbs", "search"): {"query"},
    # A template without `{label}` can't say which label's history it prints.
    ("verbs", "label-events"): {"id", "label"},
    # Each value goes somewhere the upload needs it, so a template that leaves
    # one out uploads nothing, or uploads to the wrong item.
    ("verbs", "attach"): {"id", "file", "alt", "body_file"},
    ("changes", "attach"): {"id", "file", "alt", "body_file"},
}

# What `read_text` reports beside its answer. `ok` carries the answer; each of
# the others is a different reason there is none, and the session report prints
# the code in the answer's place so no tracker line is ever left out.
READ_CODES = ("ok", "none", "unsupported", "no-tracker", "bad-config", "failed", "timeout")


# The write verbs whose success is recorded as an action, under the name the
# skills file a block against: `issue-<verb>`. The name is the writer's to get
# right, not the reader's to normalise (`384-an-action-is-named-by-the-verb-that-
# takes-it`) — `standing_blocks` matches on it as written, so a successful retry
# lifts the hold its own refusal put there, and `_restart` prints the same name
# the handoff uses.
#
# `close` is here because a block is filed against it (`end-session`), and a
# close that succeeded and recorded nothing left that hold standing with only a
# hand-typed release to lift it. Recording is not gating: nothing in wfctl
# refuses any of these.
#
# `edit` is here for the same reason as `close`: a host can refuse it, and the
# block a session files then is lifted only by a recorded `issue-edit`. Each
# field's write is recorded on its own, since the two calls can split.
#
# `start` and `stop` are not. They run from worktree hooks rather than from a
# session's turn, nothing files a block against a board move, and recording them
# would put one into every restarted session's handoff.
_RECORDED_VERBS = {"comment", "create", "label", "close", "edit"}


def _check_section(label: str, verbs: dict, allowed: dict, errs: list[str]) -> bool:
    """Validate one verb map; append problems to errs. Returns whether it uses {me}."""
    uses_me = False
    for verb, argv in verbs.items():
        if verb not in allowed:
            errs.append(f"{label} '{verb}': unknown verb (allowed: {sorted(allowed)})")
            continue
        if not isinstance(argv, list) or not argv or not all(isinstance(t, str) for t in argv):
            errs.append(f"{label} '{verb}': must be a non-empty list of strings")
            continue
        used = {m for tok in argv for m in _PLACEHOLDER.findall(tok)}
        uses_me |= "me" in used
        bad = used - allowed[verb] - _ANYWHERE
        if bad:
            errs.append(
                f"{label} '{verb}': placeholder(s) {sorted(bad)} not allowed "
                f"(allowed: {sorted(allowed[verb] | _ANYWHERE)})"
            )
        missing = _REQUIRED.get((label, verb), set()) - used
        if missing:
            errs.append(
                f"{label} '{verb}': placeholder(s) {sorted(missing)} missing "
                f"(required: {sorted(_REQUIRED[(label, verb)])})"
            )
    return uses_me


def validate_config(config: object) -> list[str]:
    """Return a list of problems with a tracker config; empty list means valid.

    A malformed config doesn't crash ``wfctl issue`` — the loader treats it as
    "no config" and every verb silently no-ops. This surfaces the problems
    instead. Checks what the /scaffold-tracker skill documents: a top-level
    JSON object, a non-empty ``verbs`` map, an optional ``changes`` map, known
    verb names, argv as non-empty string lists, only allowed placeholders
    (``{me}`` allowed everywhere), a compilable ``key_pattern``, and that
    ``{me}`` is only used when ``identity`` is set.
    """
    if not isinstance(config, dict):
        # Every "fix it with tracker-check" message leads here, so the one
        # document shape that reaches this function without being a mapping has
        # to come back as a finding rather than an AttributeError.
        return ["config must be a JSON object"]

    errs: list[str] = []
    kp = config.get("key_pattern")
    if kp is not None:
        if not isinstance(kp, str):
            errs.append("key_pattern must be a string")
        else:
            try:
                re.compile(kp)
            except re.error as e:
                errs.append(f"key_pattern is not a valid regex: {e}")

    identity = config.get("identity")
    if identity is not None and not isinstance(identity, str):
        errs.append("identity must be a string")

    uses_me = False
    verbs = config.get("verbs")
    if not isinstance(verbs, dict) or not verbs:
        errs.append("missing non-empty 'verbs' object")
    else:
        uses_me |= _check_section("verbs", verbs, ALLOWED, errs)

    changes = config.get("changes")
    if changes is not None:
        if not isinstance(changes, dict) or not changes:
            errs.append("'changes' must be a non-empty object if present")
        else:
            uses_me |= _check_section("changes", changes, ALLOWED_CHANGES, errs)

    if uses_me and identity is None:
        errs.append("a command uses {me} but no 'identity' is set")

    return errs


class _MissingParam(Exception):
    def __init__(self, key: str) -> None:
        self.key = key


def builtin_backend_dir() -> Path:
    """The folder holding the GitHub backend wfctl ships, inside this package.

    `importlib.resources.files` rather than `__file__`, because it's how the
    install bundle finds its own package data, so the repository keeps one way
    to do that. The wheel is never zipped, so the result is a real folder whose
    scripts a subprocess can run. Under `uv run` it's the working tree, which is
    what lets a branch test its own change to a backend script.

    A module-level function rather than a constant, so a test can patch the one
    name every reader goes through (`stub_github_backend` in the test suite).
    """
    from importlib.resources import files

    return Path(str(files("wfctl.tracker") / "backends" / "github"))


def backend_dir(repo_root: Path, name: str) -> Path:
    """The folder a backend's config is read from, and `{backend_dir}`'s value.

    `github` is always wfctl's own copy, whatever the repository holds, since a
    copy in the repository goes stale with every release
    (`docs/architecture/github-backend-is-built-in.md`). Every other name is the
    repository's, under `.agents/trackers/`.
    """
    if name == "github":
        return builtin_backend_dir()
    return repo_root / ".agents" / "trackers"


def config_path(repo_root: Path, name: str) -> Path:
    """Where the named backend's config is read from."""
    return backend_dir(repo_root, name) / f"{name}.json"


def _load_backend(repo_root: Path, name: str) -> tuple[dict, Path] | None:
    """The named backend's config and the folder it came from, or None.

    Every reader goes through here, so dispatch, `load_key_pattern` and
    `tracker-check` can't disagree about which config a name means.
    """
    path = config_path(repo_root, name)
    if not path.exists():
        return None
    try:
        config = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    # A parse that succeeded says the file is JSON, not that it is a config.
    # A verb map written without its enclosing object parses fine and arrives
    # as a list, which every caller then calls `.get` on. Deciding it here is
    # what makes the return type true for every caller rather than once per
    # caller.
    if not isinstance(config, dict):
        return None
    # Absolute, because `{backend_dir}` names a script the verb runs from the
    # repository root, and a relative folder would resolve against that root.
    return config, path.parent.absolute()


def load_key_pattern(repo_root: Path) -> str:
    """Return the active tracker's issue-key regex, or the default.

    Degrades to DEFAULT_KEY_PATTERN when no tracker is configured, its config is
    missing/invalid, the field is absent, isn't a string, or won't compile — key
    resolution must never fail because a tracker step couldn't run.
    """
    from wfctl.core import DEFAULT_KEY_PATTERN

    name = load_manifest(repo_root).get("tracker")
    if not name:
        return DEFAULT_KEY_PATTERN
    loaded = _load_backend(repo_root, name)
    pattern = (loaded[0] if loaded else {}).get("key_pattern")
    # A config is JSON, so this is whatever the author typed. `re.compile`
    # answers a non-string with TypeError, not re.error, so the type is checked
    # here rather than caught below — the same shape `validate_config` reports.
    if not isinstance(pattern, str) or not pattern:
        return DEFAULT_KEY_PATTERN
    try:
        re.compile(pattern)
    except re.error:
        return DEFAULT_KEY_PATTERN
    return pattern


def configured_key_pattern(repo_root: Path) -> str | None:
    """The active tracker's issue-key regex, or None when the repo has no tracker.

    `load_key_pattern` answers a neighbouring question and must not be used for
    this one: it degrades to the GitHub-shaped default so that resolving a key
    never fails. A caller deciding whether keys are *expected to appear* needs
    the case that hides behind — a repo that declined a tracker creates no
    issues, so a check that waits for keys there waits forever.
    """
    if not load_manifest(repo_root).get("tracker"):
        return None
    return load_key_pattern(repo_root)


def _substitute(token: str, params: dict) -> str:
    """Replace every {name} in one argv token from params; missing -> _MissingParam."""
    def repl(m: re.Match) -> str:
        key = m.group(1)
        val = params.get(key)
        if val is None:
            raise _MissingParam(key)
        return str(val)

    return _PLACEHOLDER.sub(repl, token)


def dispatch(
    agent_dir: Path,
    repo_root: Path,
    verb: str,
    params: dict,
    section: str = "verbs",
    event: str = "issue",
    *,
    wrote: Callable[[str], None],
) -> int:
    """Run the configured backend's command for verb; return an exit code.

    ``wrote`` is called with the verb after each write that succeeded, for the
    verbs in ``_RECORDED_VERBS``. The caller records it as an outward action,
    because the event log belongs to evidence, and a shared package such as
    this one may import no context. It's required rather than defaulted, so a
    new caller can't leave a write out of the log by forgetting it.

    ``section`` selects the verb map in the config: ``"verbs"`` for issues,
    ``"changes"`` for PRs/patchsets. ``event`` is the name logged for the run.
    A ``{me}`` placeholder in any argv is filled from the config's top-level
    ``identity`` field (e.g. ``@me``, a username, an email), so a backend can
    scope a list to the current user (``--author {me}``, ``owner:{me}``).

    Degrades gracefully (returns 0) when no backend is configured, its config
    is missing/invalid, or the verb is unsupported — a session must not fail
    because a tracker step could not run.
    """
    resolved = _resolve_verb(repo_root, verb, section)
    if resolved is None:
        return 0
    name, config, folder = resolved
    return _run_write(
        agent_dir, repo_root, name, config, folder, verb, params, section, event, wrote,
    )[0]


def dispatch_output(
    agent_dir: Path,
    repo_root: Path,
    verb: str,
    params: dict,
    *,
    wrote: Callable[[str], None],
) -> tuple[int, str]:
    """`dispatch` for an issue verb, also returning what the backend printed.

    `create --attach` needs the reference `create` prints as its first line,
    since that's the item the drawing is attached to. The output is still
    printed as `dispatch` prints it. A verb that didn't run returns 0 and no
    output, as `dispatch` does.
    """
    resolved = _resolve_verb(repo_root, verb, "verbs")
    if resolved is None:
        return 0, ""
    name, config, folder = resolved
    return _run_write(
        agent_dir, repo_root, name, config, folder, verb, params, "verbs", "issue", wrote,
    )


def _resolve_verb(
    repo_root: Path, verb: str, section: str,
) -> tuple[str, dict, Path] | None:
    """The active tracker's name, config and folder when it declares verb, else None.

    None means one of the four notices below was printed and the caller exits
    0. Kept apart from running the write so `edit`, which writes up to two
    fields, checks once and prints at most one notice however many fields it
    was given.
    """
    name = load_manifest(repo_root).get("tracker")
    if not name:
        console.print(
            f"ℹ No tracker configured — skipping '{verb}'. "
            "Author one with the /scaffold-tracker skill."
        )
        return None

    loaded = _load_backend(repo_root, name)
    if loaded is None:
        # The built-in config ships inside wfctl, so a broken one is a broken
        # install, and scaffold-tracker says not to author a `github` config.
        remedy = (
            "Reinstall or upgrade wfctl"
            if name == "github"
            else "Fix it with the /scaffold-tracker skill"
        )
        console.print(
            f"[yellow]⚠[/yellow] Tracker '{name}' config missing or invalid "
            f"({escape(_shown_path(repo_root, name))}) — skipping '{verb}'. "
            f"{remedy} (or `wfctl tracker-check {name}` to see what's wrong)."
        )
        return None
    config, folder = loaded

    # `.get(section)` and the isinstance test, not `.get(section, {})`, for the
    # reason `run_verb` gives: a config carrying `"verbs": null` would raise
    # out of the membership test.
    verbs = config.get(section)
    if not isinstance(verbs, dict) or verb not in verbs:
        console.print(f"ℹ Tracker '{name}' does not support '{verb}' — skipped")
        return None

    # Only `tracker-check` runs `validate_config`, so a template nobody checked
    # reaches this point. An `edit` template without `{field}` writes both
    # fields to one flag, and the body overwrites the title with both calls
    # recorded as successful. An empty template reaches `subprocess.run([])`
    # and raises. So the verb's template gets the same check `tracker-check`
    # gives it, before any call is sent, and with the same wording.
    allowed = ALLOWED if section == "verbs" else ALLOWED_CHANGES
    problems: list[str] = []
    uses_me = _check_section(section, {verb: verbs[verb]}, allowed, problems)
    # `validate_config` checks this rule outside `_check_section`, since it
    # needs the config's top-level `identity` rather than one verb's template.
    if uses_me and config.get("identity") is None:
        problems.append("a command uses {me} but no 'identity' is set")
    if problems:
        console.print(
            f"[yellow]⚠[/yellow] Tracker '{name}' config invalid "
            f"({escape(_shown_path(repo_root, name))}): {escape(problems[0])} — skipping "
            f"'{verb}'. Run `wfctl tracker-check {name}` to see what's wrong."
        )
        return None
    return name, config, folder


def _shown_path(repo_root: Path, name: str) -> str:
    """A config's path as a notice prints it: repository-relative when it's the
    repository's, absolute when it's wfctl's own."""
    path = config_path(repo_root, name)
    try:
        return str(path.relative_to(repo_root))
    except ValueError:
        return str(path)


def _fill_params(config: dict, folder: Path, params: dict) -> dict:
    """The values a verb's template is filled from.

    `{me}` goes first, so a caller's value wins, since a wrong `{me}` changes
    only whose issues a list shows. `{backend_dir}` goes last, so no caller
    value replaces it, since a wrong one runs a different script
    (`docs/architecture/design/266-backend-dir-placeholder.md`).
    """
    identity = config.get("identity")
    if identity is not None:
        params = {"me": identity, **params}
    return {**params, "backend_dir": str(folder)}


def _run_write(
    agent_dir: Path,
    repo_root: Path,
    name: str,
    config: dict,
    folder: Path,
    verb: str,
    params: dict,
    section: str,
    event: str,
    wrote: Callable[[str], None],
) -> tuple[int, str]:
    """Run one call of a verb `_resolve_verb` found, and report it to `wrote`
    if it succeeded. Returns the exit code and what the backend printed.

    The one place that decides a write succeeded, so `dispatch` and `edit`
    can't disagree about which calls get recorded.
    """
    # {me} comes from the config's identity, not a CLI flag — inject it so a
    # backend can filter a list to the current user.
    params = _fill_params(config, folder, params)

    try:
        argv = [_substitute(tok, params) for tok in config[section][verb]]
    except _MissingParam as e:
        # `{me}` can't land here: `_resolve_verb` refuses it with no identity.
        console.print(f"[red]✗ '{verb}' requires --{e.key}[/red]")
        return 1, ""

    try:
        result = subprocess.run(argv, capture_output=True, text=True, cwd=repo_root)
    except OSError as e:
        console.print(f"✗ Could not run {argv[0]!r}: {e}", style="red", markup=False)
        return 1, ""
    if result.stdout:
        print(result.stdout, end="")  # passthrough; no rich markup/reflow
    if result.returncode != 0:
        console.print((result.stderr or "").rstrip(), style="red", markup=False)
        return result.returncode, result.stdout or ""

    append_event(agent_dir, event, verb=verb, tracker=name)
    if section == "verbs" and verb in _RECORDED_VERBS:
        # Reported here, once per call, because this is the one place that
        # knows the write succeeded. An edit makes one call per field, and a
        # caller holding only the edit's exit code couldn't tell that the title
        # landed when the body failed.
        wrote(verb)
    return 0, result.stdout or ""


def edit(
    agent_dir: Path,
    repo_root: Path,
    issue_id: str,
    title: str | None,
    body: str | None,
    *,
    wrote: Callable[[str], None],
) -> int:
    """Change an issue's title, its body, or both, with one `edit` call per field.

    The title goes first, and the first failed call stops the edit, so the body
    is never sent after a failed title. When both fields were given, the line
    after the backend's error says which call failed and what wasn't sent. It
    doesn't say what the issue now holds, because a call that timed out can
    still have landed and wfctl sees only the exit code. `_run_write` reports
    each call that succeeded to `wrote`, which `dispatch` describes.

    The caller has already checked that `issue_id` is set and that at least
    one field is not None. An empty string is a value and is sent as given.
    """
    resolved = _resolve_verb(repo_root, "edit", "verbs")
    if resolved is None:
        return 0
    name, config, folder = resolved

    fields = [(f, v) for f, v in (("title", title), ("body", body)) if v is not None]
    for field, value in fields:
        code, _out = _run_write(
            agent_dir, repo_root, name, config, folder, "edit",
            {"id": issue_id, "field": field, "value": value},
            section="verbs", event="issue", wrote=wrote,
        )
        if code == 0:
            continue
        if len(fields) == 2:
            line = (
                "✗ title write failed, body was not sent" if field == "title"
                else "✗ title changed, body write failed"
            )
            console.print(line, style="red", markup=False)
        return code
    return 0


# How long a reading verb may take. Bounded because its callers run unattended:
# `fields` is invoked by a skill nobody watches, and unbounded it hangs forever.
# A timeout gets the verdict an unreachable tracker gets.
READ_TIMEOUT = 15


def resolve_read(
    repo_root: Path, section: str, verb: str, params: dict,
) -> tuple[str | None, list[str] | None, str, str | None]:
    """Find the argv for one reading verb, or the code that stops it.

    Returns `(tracker, argv, code, detail)`. With an argv, `code` is `ok` and
    the caller runs it. Without one, `code` is `no-tracker`, `bad-config`, or
    `unsupported`. Split out of `run_verb` because `search` needs stdout on
    exit 3, which `run_verb` discards, and a second copy of this resolution
    would drift from the one the session report uses (research R3). Never
    raises.
    """
    name = load_manifest(repo_root).get("tracker")
    if not name:
        return None, None, "no-tracker", None
    loaded = _load_backend(repo_root, name)
    if loaded is None:
        return name, None, "bad-config", None
    config, folder = loaded
    # `.get(section, {})` returns the value when the key is present, so a config
    # carrying `"verbs": null` hands back None and the membership test below
    # raises. Nothing validates a hand-edited config at load, so the crash lands
    # on whichever command reads first. `validate_config` already guards the
    # shape this way; this reader had not.
    verbs = config.get(section)
    if not isinstance(verbs, dict) or verb not in verbs:
        return name, None, "unsupported", None

    # A config that parsed is a config that is JSON, not one that is well-formed.
    # `"labels": 3` reached the comprehension below and raised TypeError out of a
    # function whose caller documents that it never raises — a traceback on a
    # branch whose only fault was a typo in a file nothing validates at load.
    template = verbs[verb]
    # `not template` too: `subprocess.run([])` raises IndexError.
    if (not isinstance(template, list) or not template
            or not all(isinstance(t, str) for t in template)):
        return name, None, "bad-config", f"'{verb}' must be a non-empty list of strings"
    # A missing placeholder is otherwise silent here, since substitution only
    # fails on one the template uses. A `search` without `{query}` would return
    # issues unrelated to the words, and the agent would read them as matches.
    used = {m for tok in template for m in _PLACEHOLDER.findall(tok)}
    missing = _REQUIRED.get((section, verb), set()) - used
    if missing:
        return name, None, "bad-config", (
            f"'{verb}' leaves out the {', '.join('{' + m + '}' for m in sorted(missing))} "
            "placeholder"
        )

    params = _fill_params(config, folder, params)
    try:
        argv = [_substitute(tok, params) for tok in template]
    except _MissingParam as e:
        return name, None, "bad-config", f"'{verb}' requires --{e.key}"
    return name, argv, "ok", None


def run_verb(
    repo_root: Path, section: str, verb: str, params: dict,
) -> tuple[str, str | None, str | None]:
    """Run one reading verb and say what happened: `(code, stdout, detail)`.

    The one place a reading verb other than `search` runs, so `_read_verb` and
    `read_text` can't disagree about which failure is which. `code` is one of
    `READ_CODES`, with `ok` meaning the verb exited 0, whatever it printed;
    `read_text` is what turns empty output into `none`. Never raises.
    """
    _name, argv, code, detail = resolve_read(repo_root, section, verb, params)
    if argv is None:
        return code, None, detail
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=repo_root, timeout=READ_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        return "timeout", None, str(e)
    except OSError as e:
        return "failed", None, str(e)
    if result.returncode != 0:
        return "failed", None, (result.stderr or result.stdout or "").strip()
    return "ok", result.stdout, None


@dataclass(frozen=True)
class SearchResult:
    """How one search ended (data-model.md, Search outcome).

    `code` is one of `SEARCH_CODES`. `lines` holds the match lines as the
    backend printed them, blank ones dropped and at most the limit kept, and is
    empty for every code but `matches` and `incomplete`. `detail` says what went
    wrong, and `tracker` names the active tracker so a remedy can name it.
    """

    code: str
    lines: tuple[str, ...] = ()
    detail: str | None = None
    tracker: str | None = None


# The eight ways a search ends. The first three mean it ran, and the other five
# mean it didn't, which is the distinction `backend-tracker-searches-issues`
# exists for: none of the five may ever read as `none`.
SEARCH_CODES = (
    "matches", "none", "incomplete",
    "no-tracker", "unsupported", "bad-config", "failed", "timeout",
)


def search(repo_root: Path, query: str, limit: int) -> SearchResult:
    """Run the active tracker's `search` verb for query, at most limit matches.

    The backend finds matches and wfctl reports the outcome; whether a match is
    a duplicate is the caller's judgment (`backend-tracker-searches-issues`).
    The rules run in research R3's order. Exit 3 is the backend saying its
    results are partial, and only this verb gives it that meaning. A full page
    is `incomplete` too, because more matches may exist past it, and a backend
    whose template leaves out `{limit}` can't say so itself. Never raises.
    """
    name, argv, code, detail = resolve_read(
        repo_root, "verbs", "search", {"query": query, "limit": str(limit)},
    )
    if argv is None:
        return SearchResult(code, detail=detail, tracker=name)
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=repo_root, timeout=READ_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        return SearchResult("timeout", detail=str(e), tracker=name)
    except OSError as e:
        return SearchResult("failed", detail=str(e), tracker=name)
    lines = tuple(line for line in (result.stdout or "").splitlines() if line.strip())
    if result.returncode == 3:
        return SearchResult("incomplete", lines[:limit], tracker=name)
    if result.returncode != 0:
        return SearchResult("failed", detail=(result.stderr or "").strip(), tracker=name)
    if not lines:
        return SearchResult("none", tracker=name)
    if len(lines) >= limit:
        return SearchResult("incomplete", lines[:limit], tracker=name)
    return SearchResult("matches", lines, tracker=name)


def change_state(text: str | None, code: str) -> str | None:
    """The branch's PR as `open`, `merged`, `closed`, or `none`, from the
    `changes.branch` answer, or None when the lookup gave no answer.

    `merged` and `closed` are wfctl's words, which a backend prints first on
    the line for a change that is no longer open. Any other line is an open
    change, since that is all the verb printed before either word existed, and
    a custom backend that never learned them keeps meaning the same thing.
    """
    if code == "none":
        return "none"
    if code != "ok" or text is None:
        return None
    first = text.split(maxsplit=1)[0] if text.strip() else ""
    return first if first in ("merged", "closed") else "open"


def read_text(
    repo_root: Path, section: str, verb: str, params: dict,
) -> tuple[str | None, str]:
    """One reading verb's output as the backend printed it, and its reason code.

    Returns `(text, "ok")` when the verb printed something, and `(None, code)`
    otherwise, with `code` one of the other six in `READ_CODES`. Output that is
    only whitespace is `none`, since a line of blanks is no answer. The text
    loses only its trailing newlines, because the session report prints it as
    written. Never raises.
    """
    code, out, _detail = run_verb(repo_root, section, verb, params)
    if code != "ok":
        return None, code
    if out is None or not out.strip():
        return None, "none"
    return out.rstrip("\n"), "ok"


def _read_verb(
    repo_root: Path, section: str, verb: str, item_id: str
) -> tuple[str | None, str | None]:
    """One reading verb's stdout, or why there is none. Never raises.

    The half `dispatch` cannot do. That one prints stdout and hands back an exit
    code, which is right for a verb whose output a person reads and useless for
    one whose output a caller parses — so a reading verb comes through here
    instead of gaining a capture flag on the writer's path.

    Returns `(stdout, detail)`, and the two None cases are not the same fact.
    `(None, None)` is nobody answered: no tracker, an unreadable config, or a
    backend that declines the verb — the ordinary state of a repo that opted
    out. `(None, detail)` is the answer did not arrive, which decides the run
    that asked. A caller that collapses them reports a silence as a pass.
    """
    code, out, detail = run_verb(repo_root, section, verb, {"id": item_id})
    if code == "ok":
        return out, None
    if code in ("no-tracker", "unsupported") or (code == "bad-config" and detail is None):
        return None, None
    return None, detail

def _is_flat(value: object) -> bool:
    """Can this value be compared without knowing what field it belongs to?

    Scalars and arrays of scalars can. An object cannot: telling two of them
    apart means knowing which key inside identifies it — `name` for a GitHub
    label, `login` for an assignee — which is one tracker's vocabulary inside
    wfctl, and the whole reason the verb is contracted to flatten.
    """
    if isinstance(value, (str, int, float, bool)) or value is None:
        return True
    if isinstance(value, list):
        return all(
            isinstance(v, (str, int, float, bool)) or v is None for v in value
        )
    return False


def read_fields(
    repo_root: Path, section: str, item_id: str
) -> tuple[dict | None, str | None]:
    """One issue's or change's attributes as data, through its `fields` verb.

    `section` is `"verbs"` for an issue and `"changes"` for a change; the key
    names in the payload are the backend's own, and nothing here enumerates
    them.

    Same three-state return as `_read_verb`, and the third state carries one
    case that reader has no equivalent for: a payload wfctl cannot compare.
    That is a hand-edited config rather than a tracker being unreachable, so it
    comes back as a `detail` naming the key — a traceback out of the comparison
    would send the reader to the wrong file.
    """
    out, detail = _read_verb(repo_root, section, "fields", item_id)
    if out is None:
        return None, detail
    try:
        payload = json.loads(out)
    except json.JSONDecodeError as e:
        return None, f"'fields' did not return JSON: {e}"
    if not isinstance(payload, dict):
        return None, "'fields' must return a JSON object"
    for key, value in payload.items():
        if not _is_flat(value):
            return None, (
                f"'fields' returned a nested value for '{key}' — the verb must "
                "flatten to scalars or arrays of scalars"
            )
    return payload, None


# The whole of the `state` verb's vocabulary. Anything else a backend prints is
# not an answer, so an uppercase `OPEN` from a config that forgot to map it warns
# rather than refusing a session on an issue that is open.
_ISSUE_STATES = ("open", "closed", "missing")


def read_state(repo_root: Path, item_id: str) -> tuple[str | None, str | None]:
    """One issue's state as one of `_ISSUE_STATES`, through its `state` verb.

    Same three-state return as `_read_verb`: `(None, None)` is a backend that
    declines the verb, `(None, detail)` is no answer, and otherwise the word.
    Output outside the contract is no answer with a detail naming it, for the
    reason `read_fields` gives for a payload it cannot compare: the fault is in
    a config, and the reader should be sent there.
    """
    out, detail = _read_verb(repo_root, "verbs", "state", item_id)
    if out is None:
        return None, detail
    word = out.strip()
    if word not in _ISSUE_STATES:
        return None, f"'state' printed {word!r}, not one of {', '.join(_ISSUE_STATES)}"
    return word, None
