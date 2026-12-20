# AGENTS.md

Context for an agent working on wfctl itself. Things that are expensive to learn
by reading the code — not a summary of `README.md`, and not a restatement of
`wfctl --help`.

## What this is

A CLI that tracks where a feature sits in a spec-driven pipeline
(brainstorm → specify → clarify → plan → tasks → analyze → decompose →
implement → review → pre-open) and tells the agent what to run next. It also ships the skills and
slash commands that drive that pipeline, and installs them into a project.

Python 3.11+, with `typer`, `rich`, and `markdown-it-py` as the only runtime
dependencies. `rich` already installs `markdown-it-py`, and `check-body` uses
it to read a PR body the way GitHub does. Packaged with setuptools; the skills
tree is package data, not a separate download.

It ships three shell scripts as well, because the speckit skills run them. The
plan step runs `setup-plan.sh`, which creates `plan.md` from its template. The
tasks, clarify, analyze, implement, and checklist steps run
`check-prerequisites.sh`, which checks that the files the step needs are in the
feature's spec directory. Both source `common.sh`. The skills call them by the
fixed path `.specify/scripts/bash/`, so `install-skills` copies them into every
project beside the skills.

They come from Spec Kit, and most of what they did there is gone. They no
longer work out the spec directory themselves; they ask `wfctl feature-paths`.
The skills still call them by path because those skills are Spec Kit-derived,
and an in-place edit there is reverted by the next upstream pull
(`vendor-upstream-skills`).

## Setup

There is no setup step. `uv run` resolves the environment from `uv.lock` on
first use:

```bash
uv run pytest -q          # 5838 tests, ~17min
uv run ruff check wfctl/ tests/
uv run mypy               # wfctl/ and .github/scripts, from [tool.mypy]
```

Without uv: `pip install -e ".[dev]"`.

Use `uv run` rather than a bare `pytest`. Not because a bare run fails today — it
does not — but because the dev deps are pinned on purpose, `ruff` to a minor. An
unpinned linter "turns someone else's release into a red build on an untouched
branch" (`pyproject.toml`). `uv run` is what applies the pin.

## Definition of done

All three commands above green, and the branch committing its release note (see
Releasing). That is the whole bar for a code change. CI runs the three commands
on 3.11 and 3.13, and runs the release note check as its own `release-note` job.

This repo also declares a `verify_light` list, which runs ruff, mypy, the two
checks, and only the tests whose names match the files the branch changed
(`.github/scripts/changed_tests.py`). `wfctl verify --light` runs it after each
review fix, and the pipeline asks for one full `wfctl verify` before the PR.
A light pass is not the bar above. It skips any test whose name doesn't match
a changed file, and the full run is what catches those.

Then `uv run wfctl doctor` — it reports drift between what wfctl installed in this
repo and what it now ships. Exit 1 means a finding that still stands.

`uv run`, and it is not optional. `doctor` compares the installed tree against
the bundle carried by the wfctl you invoked, and this repo has two of them: a
bare `wfctl` is whatever `uv tool install` put on PATH, `uv run wfctl` is the
working tree. Their bundles are never byte-identical, so they never both report
clean — **whichever one installed last is the one that reports green, and the
other reports drift.** Neither verdict is more true than the other; they are
answers to different questions.

So pick one and use it for `install-skills` and `doctor` both. `uv run` is that
one, because it is the only one that answers the question this repo cares about:
does the installed tree match the source I am editing. A worktree whose tree was
installed by the bare wheel will fail the step above until it is re-installed
with `uv run` once.

A change to anything under `wfctl/agents/` is not verified by the test suite
alone: run `uv run wfctl install-skills` and exercise the thing you changed. The
suite checks that skills ship and cross-reference correctly, not that they read
well.

A change to this repo's own `wfctl.json` — its `steps` key included — is
verified by `uv run wfctl check config`, not by `doctor`. `doctor`'s remit is
drift between what wfctl installed and what it now ships; a repository's own
configuration is neither, so a bad declaration there is invisible to it and
would otherwise ship silent.

`uv run` again, for the sharper half of the same reason. A bare `wfctl` installs
*its own* copy of the skill you just edited — the command succeeds, the tree
looks installed, and your change is nowhere in it. Only `.agents/` is overwritten,
never `wfctl/agents/`, so nothing you wrote is lost; what you lose is the ability
to exercise it, which is the entire point of the step.

## Session state

wfctl is the tool for this, so use it on itself. `/start-session` loads the
session context and runs the freshness check; `wfctl status` shows pipeline
position inferred from artifacts on disk; `wfctl resume` re-infers and writes the
next command. Session state lives in the XDG state dir — `wfctl state-dir` prints
it — not in the repo.

In a `claude`-layer worktree, your pane can be auto-restarted mid-session when
the context window fills (`wfctl hook session-restart`, a managed Stop hook —
default 200000 tokens, `WFCTL_RESTART_THRESHOLD=0` turns it off per-shell).
Nobody is at the prompt when it fires, so keep `session-summary.md`'s **Next
Session TODO** current — it may be the only thing the next session reads.

It will not fire while subagents you launched are still out: their results have
nowhere to land once the pane is cleared, so the restart waits for the last one
rather than handing off without them. A pane that has stopped restarting and
says so is usually that, and the line names the two commands that take it back.

A second managed Stop hook, `wfctl hook auto-continue`, sends an unattended
agent that ends its turn between steps back to the next command. It acts only
under auto-approve, and with auto-approve off it lets every stop through without
running `wfctl status`. Under auto-approve it still lets the stop through when:

1. The story is complete.
2. `wfctl status --json` reports `attention`, a hold only a person can clear. A
   question the agent asked is one of these holds until you reply.
3. You started the turn with an ordinary message rather than a pipeline command.
4. Subagents are still running.
5. The context is past the restart threshold, so only the restart hook acts.
6. It sent the agent back 3 times and the pipeline didn't move.
7. Another conversation holds the branch, since the orchestrate skill refuses
   to run there.

For items 2, 6, and 7, and when the hook itself fails, it prints a line saying why
it let the stop through. It prints an unanswered question only once, at the first
stop that can show it. An agent that needs something from you writes the question
to a file and runs `wfctl ask --from <file>`, which holds the run whatever its
message says. As a backup, the hook also finds a question by its question mark,
outside fenced or inline code and links.
`/start-session`, `/end-session`, and a subagent's report don't count as your
reply. The checks run in the order the docstring of
`wfctl/session/_auto_continue.py` gives.

`specs/` is gitignored, and this repo records a `spec_root` *outside* the working
tree. `<repo>/specs` is the default, not the truth: resolution is
`WFCTL_SPEC_DIR`, then this repo's manifest, then the main checkout's manifest,
then `<repo>/specs`. Ask `wfctl feature-paths` rather than assuming a path.

Specs reach durable storage on `specs-trunk`, an **orphan branch** — one directory
per feature branch, `specs(<issue>):` commits. Never purge it. Because it shares
no ancestor with `main`, every merge-based check reports its entire history as
unmerged, which is indistinguishable from an abandoned branch: `git cherry
origin/main origin/specs-trunk` counts all of it. `git merge-base origin/main
origin/<branch>` printing nothing is the tell that a branch is an orphan rather
than a stale one, and worth running before a branch sweep deletes anything.

## Worktrees

Create one with `workmux add <issue>-<slug> --base main`, never bare `git
worktree add`. The bare form skips `post_create`, which is what runs `wfctl
install-skills` — the skills tree is gitignored, so the worktree comes up with
none of it — and it registers no tmux session, which `workmux list` reports as
`MUX -`. Neither failure announces itself; the first sign is a session that has
no `/start-session` to run.

The handle has to start with the issue number, because wfctl derives both the
spec dir and the state dir from it. `wfctl start` is what enforces that, not
workmux: in a linked worktree it refuses a session when the branch names no
issue, when the issue is closed or missing, or when the worktree has no wfctl
install, and it prints the command that fixes each. workmux has no hook that
runs before creation, so the `pre_create` block this repo once carried never
ran (#497).

That is not the only way a worktree comes up short of skills, and the other way
is quieter. `post_create` passes `--agent` only when `WFCTL_AGENT` is set
(`no-hardcoded-agent` — a committed hook may not name one), so with it unset the
worktree gets `.agents/` and no `.claude/`, and the hook still exits 0. Set
`WFCTL_AGENT=claude` in your shell profile once; `wfctl doctor` says which layers
a worktree actually has, and is what `/start-session` runs.

## Architectural constraints

Not here. `wfctl arch context` prints the in-force set; the records live in
`docs/architecture/`.

`docs/architecture/views/current-state.md` draws the modules and the bands they
fall into. It describes rather than constrains, and says in its own opening
paragraph why it sits below the records rather than among them.

A scan file records what a review covered and what it found. Clarify, plan
review, and analyze each write one into the feature's spec folder, as
`scans/clarify.md`, `scans/plan-review.md`, and `scans/analyze.md`, beside the
spec, plan, and tasks they reviewed. They aren't committed to this repository,
since the PR doesn't carry the files they review, and `wfctl store specs` saves
them with the rest of the spec. wfctl reads each one instead: the step stays
current in `wfctl status` until its scan has a `- Verdict:` line and a coverage
row with a status, so a run that skipped its scan is sent back to it
(`scans-live-in-spec-folder`, #598). A plan sign-off's section goes in the same
file, and its reason goes in the PR body, where `check-body` asks for it.

An evaluation is the exception. A spike, an experiment, or a tool evaluation
runs no pipeline step, and its result is the deliverable, so its scan is still
committed at `docs/architecture/scans/<issue>-evaluation.md` and checked with
`wfctl arch check`. Ask `wfctl arch-root` for the parent rather than writing
`docs/architecture` in, since a repo can declare it elsewhere. The clarify,
analyze, and plan review scans committed there before #598 were moved to their
spec folders on `specs-trunk` in #759.

The instruction lives in the command wrappers under `wfctl/agents/commands/`
and in `writing-a-scan-file`, rather than in `speckit-clarify/SKILL.md` or
`speckit-analyze/SKILL.md`, which are spec-kit-derived: an in-place edit there
is reverted by the next upstream pull with no conflict to notice.

A scan file is not a record, and neither is an implementation note; three readers
of the arch root have to agree about that. `wfctl arch context` does so for free
— `load_records` globs one level, which is what already keeps `design/`,
`declarations/` and `views/` out of the projection. The other two ask git about
the whole root, and a git pathspec naming a directory is recursive, so both are
handed the exclusions by name: `records_on_this_branch`, which prints `record:`
lines saying what an unattended run decided, and `_observe`, whose `boundary`
says whether the boundary question was answered. A fourth reader added later has
to make the same exclusion, and `core.non_record_subtrees` is where it finds
out — a list rather than a constant per directory, because `scans/` was named at
each call site and `implementation/` then had to find all of them (#370).
`declarations/` and `step-claims/` are on the list too. wfctl 0.23.0 and older
wrote `arch none`'s and `step none`'s answers there, and a file left behind
shouldn't answer the design gate (#635).

## Imports and the Context Map

`.github/scripts/check_imports.py` checks every import between wfctl modules
against the Context Map on `docs/architecture/domain/wfctl.md`, as
`contexts-are-packages` requires. A module may import another context only when
the map draws an arrow from that context to its own, and only through that
context's package, never a module inside it. `core` and `tracker` are shared,
so anyone may import them, and they may import no context. `cli.py` and
`_entry.py` are wiring, so they may import any context's package.

Most modules haven't moved into their package yet, so
`.github/scripts/check_imports.baseline` places each one in its context and
lists the imports that break the map today. The check fails on a baseline
line that matches nothing, so each move under #671 deletes the lines it
resolves.

`wfctl verify` and the `lint` job run the branch's copy, and the `review` job
runs `main`'s. A failure names the file and line, the two contexts, and what to
do. Usually that means moving the code into the importing context, or importing
the name from the package instead of the module.

Some changes widen what the check lets through, so they wait for a person:

1. A new baseline line.
2. A new arrow on the map.
3. A new shared package.
4. A new context-to-package pair.
5. Any change to `check_imports.py` or `review.yml`, the two files CI takes from
   `main` to run the check.

The `review` job fails until the user runs `wfctl arch approve-imports`, which
lists the additions and writes an approval note. In Claude Code, the agent can
run it once the user says to, and Claude Code asks the user to approve the
command first. The worktree guard refuses every other form. The command always runs the installed
`wfctl`, never `uv run wfctl` in a worktree, since the branch's own copy is
code an agent may have edited. The command ships once this branch merges, so reinstall from `main`
with `uv tool install --force` until a release carries it.

When `main`'s copy of the script blocks a branch, there are two ways out:

1. Land the script fix in its own PR first. That PR changes the script, so it
   waits for `approve-imports` too. Once it merges, the branch that needed the
   fix passes.
2. When the approval check itself is broken, recover as for a broken `review`
   key. The maintainer removes `review` from the ruleset's required checks,
   merges the fix, and applies the ruleset again.

## Testing conventions

Tests assert on console output, so anything touching output pins `NO_COLOR` —
rich colorizes based on the terminal otherwise and assertions become
machine-dependent. `conftest.py` explains the presence-only semantics.

Test names are sentences and docstrings say *why the test exists*, usually
naming the failure it caught. A test that only restates its assertion in prose
is not carrying its weight.

Register a marker in `pyproject.toml` rather than reaching around a fixture; see
`real_version_check` for the pattern.

The gap analysis in `test-planning/references/implementing-the-plan.md` reads
coverage of the lines a branch changes. In wfctl that is branch coverage over
the tests the change touches, compared against the diff:

```bash
uv run pytest -q --cov=wfctl --cov-branch --cov-report=term-missing tests/<changed tests>
git diff -U0 "$(git merge-base origin/main HEAD)" -- wfctl/
```

If `git diff` stops with `fatal: bad revision ''`, `git merge-base` found no
common commit. Either this clone has no `origin/main`, or it's shallow and its
history doesn't reach the commit the branch started from. Fetch `main` into
its tracking ref and run the diff again:

```bash
git fetch origin +refs/heads/main:refs/remotes/origin/main
```

A plain `git fetch origin main` isn't enough in a single-branch clone, since
it writes only `FETCH_HEAD`. If `git rev-parse --is-shallow-repository` prints
`true`, add `--unshallow` to the fetch.

CI reports the whole package's figure with no threshold (`testing-policy.md`),
so nothing here compares against a number.

## Code style

The ruff rule set is deliberately narrow — `E4`, `E7`, `E9`, `F`. `I`, `UP`,
`PL` and `RUF` are each defensible and each their own reviewable diff (#14). Do
not enable them as a drive-by.

mypy runs with `disallow_untyped_defs` but **not** `strict`. What strict adds
here is two shapes: `type-arg`, on annotations that say `dict` where they mean
`dict[str, str]`, and `no-any-return`, where a function declares a return type
and hands back whatever `json.loads` produced. Neither is tracked as an issue,
and no number is written down here on purpose — `uv run mypy --strict wfctl/`
is the count, and it drifts with every file added. Annotate new functions.

Comments inform the next reader of the file; they do not narrate the change to a
reviewer. If a comment only makes sense beside the diff, it belongs in the commit
message. Existing comments are dense with rationale — match that, and explain
*why this shape*, not what the line does.

## Declaring what a change must carry

`wfctl.json` holds a `change_check` list beside `verify` — field names
`wfctl change check <pr>` requires on every open change, whatever its issue
happens to carry:

```json
{ "verify": [ … ], "change_check": ["assignees"] }
```

Leave the key out to inherit from the issue alone, which is the right answer in a
repo whose triage you do not control. The names are the *backend's* spelling, as
its `fields` verb emits them — `assignees`, not `assignee` — and a name the
backend never reports is a finding rather than silence, so a typo shows up on the
first run instead of never.

It lives in `wfctl.json` and not the tracker config because `.agents/` is
gitignored and rewritten by `install-skills`: a policy written there works for one
session and then vanishes with no error.

`change_sections` sits beside `change_check` and lists the headings every PR
body has to answer. `wfctl check-body` reports a listed section that is missing,
empty, N/A or None, or only a yes or no with no reason:

```json
{ "change_check": ["assignees"], "change_sections": ["Needs a spec?"] }
```

wfctl names no section itself, so a repo that leaves the key out sees no change.
It lives in `wfctl.json` for the same reason `change_check` does. `wfctl check
config` validates it, including that every PR template in the repo carries each
listed heading, since a template without one produces a PR that can never pass.

**The GitHub tracker backend runs from the package, not from
`.agents/trackers/`.** Its config and scripts are in
`wfctl/tracker/backends/github/`, and a change there reaches every worktree on
the next `uv run`, with no install. The folder is outside the bundle's content
hash, so an edit there doesn't make `doctor` report the skills as stale. A
custom backend's `.agents/trackers/<name>.json` is the project's file, and no
install refreshes it. A `github.json` in that folder is never read, and
`doctor` says so (#266).

## Declaring a stage of your own

`wfctl.json` holds a `steps` key beside `verify` and `change_check` — a
repository's own passes, keyed by the built-in step they belong to:

```json
{
  "steps": {
    "brainstorm": [
      { "name": "ui-design",
        "command": "/pfms-ui-design-workflow",
        "evidence": "ui-design-contract.md" }
    ]
  }
}
```

It lives here for the same reason `change_check` does: `.agents/` is
gitignored and rewritten by `install-skills`, so a policy written there works
for one session and vanishes with no error. `evidence` is sugar — it builds a
reader that reports the pass done once that path exists under the feature
directory — and it is the whole of what this file can express; a pass whose
output is not a file at a fixed path needs a different mechanism, not a grep
taught to `wfctl.json`.

Every rule a declaration must satisfy is a `wfctl check config` finding
instead of a silent drop — an unknown step name, a pass with both `command`
and `manual`, an uninstalled command, an unsatisfiable `before`/`after` order.
Run it after editing `wfctl.json`, the same way `tracker-check` earns its own
run after a tracker config. `doctor` says nothing about a declared pass: its
remit is state wfctl installed that has since drifted, and a repository's own
configuration is neither.

A pass declared inapplicable to one change is `wfctl step none <step>.<name>
--reason "…"`. It writes one file per pass to `exceptions/` in the branch's
spec folder, beside the file `wfctl arch none` writes there. It's a second verb
rather than an option on `arch none`, because a branch makes as many pass
exceptions as it has passes and only one boundary answer. The spec folder isn't
part of the PR, so the reviewer reads each reason in the PR body, and `wfctl
check-body` reports any reason the body is missing.

## Declaring reviewers

`wfctl.json` holds a `review` key beside `steps` and `change_check`. It sets
which models review each change and which custom review groups the repository
adds:

```json
{
  "review": {
    "commands": { "codex": "codex exec --sandbox read-only" },
    "groups": [
      { "group": "security",
        "reviewers": [ { "name": "claude", "count": 2 }, { "name": "codex", "count": 2 } ] },
      { "group": "money-rules", "skill": "money-rules-review",
        "reviewers": [ { "name": "claude", "count": 2 } ] }
    ]
  }
}
```

`commands` maps each model other than Claude to the command that starts it.
Claude runs inside the current agent, so it needs none. wfctl reads `commands`
from the trunk's `wfctl.json`, not the branch's, since the review runs the
command and the agent can edit the branch. A branch that adds or changes a
command runs it only after the change merges, and `review start` warns when the
branch sets a different one. `groups` lists the
review groups, and each group names its reviewers as a model and a count. wfctl
expects exactly that many reports and keeps the run incomplete until they
arrive. A group's counts must add up to 20 or fewer.

By default, `security` and `code` each have three Claude reviewers, so a
repository that leaves the key out still gets both groups. A custom group has
no default and must list its own reviewers. A built-in group gets the default
only when its `reviewers` key is missing, so listing `security` to change its
skill keeps its reviewers. An empty `reviewers` list is a finding, not a way to
skip a group.

Unless the trunk marks a first group, described below, `security` and `code`
run first, in that order, whether or not the list names them. The code group
reviews the security group's fixes. Every other group follows in list order and
reviews the result of both. By default, the `security` group runs the
`reviewing-security` skill and every other group runs `code-review`. Any group
can name its own skill with `skill`. A repository can add a testing group that
runs the `testing-review` skill to check the tests against the test plan, and
`docs/reference.md` shows the block to add under "Adding a testing review
group".

One group can carry `"when": "first"`, such as a CodeRabbit group with an
hourly limit. It runs ahead of `security` and `code`, and it reviews once per
branch. The agent runs it, commits fixes for what it finds, and then runs the
other groups, which review those fixes. After its one review, later commits
don't need it, while every other group still reviews every commit.
`wfctl review start` refuses the other groups until it has reviewed. wfctl
reads `when` from the trunk's `wfctl.json` only, so a branch can't mark a group
first and skip it. `security` and `code` can't be first, and `check config`
reports a second first group.

If the first group can't run, the agent asks the user to sign off on it alone
(using `wfctl review sign-off --group <name> --head <sha>`). That sign-off
covers only the first group, so `security` and `code` still review every
commit. The command refuses any other group.

A reviewer's ID is its group's first letter and its position in the group's
list. The file above gives `s1` to `s4`, with `s3` and `s4` on Codex,
then `c1` to `c3`, then `m1` and `m2`. That's why no two groups may share a
first letter. A group can't be named `reviews` or `held-findings`, since the
state store takes a folder with either name for review findings.

`review.rounds` caps how many times each group runs in one delivery, and the
default is 4. A delivery is a piece of work on an issue that the user
authorized. Every branch that names the issue shares the open delivery's rounds,
and a renamed branch keeps the ones it used
(`delivery-rounds-limit-agent-sign-off`). `wfctl review start` refuses a run past the
cap until the user does one of three things:

1. Adds rounds to the open delivery (using `wfctl review authorize rounds <count>
   --delivery <number> --reason "<why>"`).
2. Opens the issue's next delivery (using `wfctl review authorize delivery
   <number> --reason "<why>"`), which gives every group the cap's number of
   rounds again.
3. Signs off, which accepts the commits unreviewed and also gives every group
   the cap's number of rounds again. A sign-off of the first group alone gives no
   group more rounds.

The first two mark no commit as reviewed. A cap of 0 means no review runs, so every change needs
a sign-off. wfctl reads the value from the trunk's `wfctl.json`, not the
branch's, since the agent can edit the branch. Raising the cap is a change
merged to the trunk, and `review start` warns when a branch sets a different
value.

Under auto-approve, the cap still stops the run for the user. While a group
that owes commits has rounds left and every capped group's last round is
clean, the agent runs that group's next round first. Once no round can change
what the user sees, the agent asks the user to pick one of the choices above,
or only the sign-off on a branch with no delivery (using `wfctl ask`). The
agent's message names a blocker or a security finding it didn't fix, a
material finding that wasn't fixed or couldn't be checked, and each
nonmaterial finding it didn't fix. The agent files issues for the
nonmaterial ones only after the user signs off, since more rounds may fix
them first. Only the user's sign-off covers commits. An older wfctl let the
agent sign off itself, and wfctl now ignores the `reviews/agent-sign-off.json`
file and the `signed off by auto-approve` review note it left
(`maintainer-signs-unreviewed-commits`).

For the same reason, reviews read `trunk` from `wfctl.json` on the default
branch, the one `origin/HEAD` names, and not from the branch. If your trunk
isn't your default branch, such as `develop`, declare it in the default
branch's `wfctl.json`. Until you do, reviews measure against the default
branch, and `review start` warns on every branch that declares something else.

`wfctl check config` reports every problem in the key, such as a model with no
command or a count below 1. `wfctl review start` refuses to start a run until
you fix them. `check config` doesn't check whether a command is installed,
since that depends on the machine running the review, not the repository.
Instead, `review start` looks the command up on `PATH`. If it's missing, or
the trunk sets no command for the model, `review start` leaves that model's
reviewers out of the run and prints a `⚠` line naming them.

The `review` key lives in `wfctl.json` for the same reason `steps` does.
`.agents/` is gitignored and rewritten by `install-skills`, so a reviewer list
written there works for one session and then vanishes with no error.

## Releasing

**Every change commits a release note, and a release is cut from those notes.**
The note is a file under `changes/` named for the issue and a category, such as
`changes/571.change.md`. `wfctl verify` and the `release-note` CI job both fail a
branch that adds none for its own issue. Create one with:

```bash
uv run towncrier create 571.change.md --content "What a user of wfctl will notice."
```

Pick the category by what an existing user notices once the change ships.
`change` is for something they rely on that behaves differently, `addition` for
something new, `fix` for something broken that now works, and `none` for a change
they would not notice. A branch with no issue in its name uses
`changes/+<what-changed>.<category>.md`. The categories are the
`[[tool.towncrier.type]]` tables in `pyproject.toml`, and that table is the one
list the check and the release script both read.

**Bumping `version` in `pyproject.toml` on `main` ships a release,** and only a
release pull request does it. From an up-to-date `main`, run:

```bash
uv run python .github/scripts/release.py
```

The script proposes a version from the notes, lists any merged pull request that
came with no note, and opens the draft in your editor. It then commits the
version bump, the relocked `uv.lock`, and the removal of the notes as one commit
on `release/v<version>`, pushes that branch, and opens a pull request. It never
pushes `main` and never merges.

A release pull request gets no review panel, so its `review` check fails
until the maintainer signs off on the release commit. The script prints the
sign-off and never runs it, since a sign-off run from the script would skip
the maintainer entirely:

```bash
wfctl review sign-off --branch release/v<version> --head <sha>
```

The agent runs it next, and Claude Code asks the maintainer to approve it
before it runs. `--branch` signs off from the `main` checkout, so `main` stays
checked out. `--head` names the release commit, so the prompt shows which
commit the maintainer is approving. On a host with no prompt, the maintainer runs it in their own
terminal.

Merge that pull request as a merge commit once its checks pass. CI tags the
merge and publishes the release commit's body as the GitHub release. To change
the release text after the pull request is open, amend the commit on
`release/v<version>` with `git commit --amend --cleanup=verbatim` and force-push
that branch. Without `--cleanup=verbatim`, git's default cleanup deletes every
line starting with `#`, which removes each heading from the release text.
Editing the pull request's
description changes nothing, because the tag job reads the commit.

A release pull request that falls behind `main` is updated by merge like any
other. Amend the release commit before you update the branch. After the update,
the branch ends in a merge commit, so `git commit --amend` would change the
merge and leave the release text as it was.

`doctor` and `uv tool install` both resolve releases by tag, so an untagged bump
would report a stale build as current, which is why the tag job exists (#55). It
checks the release commit's subject, version, and body before it tags anything,
so a failure leaves neither a tag nor a release.

**`main` is protected by a ruleset committed as `.github/rulesets/main.json`.**
It has no bypass, so a push straight to `main` is refused for everyone, and it
requires `test (3.11)`, `test (3.13)`, `wheel`, `lint`, `release-note`, and
`review` to pass and merge commits to be the only merge method. It also
requires a PR's branch to be up to date with `main` before it merges
(`strict_required_status_checks_policy`), so each PR's `review` run uses
`main`'s current rules. `docs/reference.md` gives the update steps. The `review`
entry carries `"integration_id": 15368`, the GitHub Actions app, so a commit
status someone posts by hand under that name doesn't satisfy it. A job named
`review` that a PR adds to its own copy of a workflow reports under the same
app, so the pin doesn't stop that one. The release script finds merged
pull requests that came with no note through their merge commits, so a squash or
rebase merge would hide them. The ruleset is applied by hand, not by CI. Apply it
once, then read it back, because nothing checks that what GitHub holds still
matches the file:

```bash
gh api -X POST repos/{owner}/{repo}/rulesets --input .github/rulesets/main.json
gh api -X PATCH repos/{owner}/{repo} -F allow_squash_merge=false -F allow_rebase_merge=false
gh api repos/{owner}/{repo}/rules/branches/main
gh api repos/{owner}/{repo}/rules/branches/main --jq '.[] | select(.type == "required_status_checks") | .parameters.strict_required_status_checks_policy'
gh api repos/{owner}/{repo}/rulesets --jq '.[] | select(.name == "main") | .id'
gh api repos/{owner}/{repo}/rulesets/<id> --jq '.bypass_actors'
gh api repos/{owner}/{repo} --jq '{merge: .allow_merge_commit, squash: .allow_squash_merge, rebase: .allow_rebase_merge}'
```

The first two apply it. The last five read it back: the rules in force with their
six checks and the `review` entry's `integration_id`, `true` for the up-to-date
setting, an empty bypass list, and merge commits as the only method. A later
edit to the file is applied with `-X PUT repos/{owner}/{repo}/rulesets/<id>`.
Renaming a CI job that the ruleset requires means editing the file and applying it
again, since a required check that never reports blocks every merge.

**A broken `review` key in `main`'s `wfctl.json` fails every PR,** including
the one that fixes it, because CI requires the groups `main` lists and can't
read them. The guard refuses `gh pr create` on every branch for the same
reason. We kept it a failure rather than falling back to the default groups,
since a silent fallback would drop a custom group's requirement. To recover,
the maintainer opens the fixing PR from their own terminal, removes `review`
from the ruleset's required checks with `-X PUT`, merges the fix, and applies
the ruleset again.

## Safety

**wfctl gates one outward action, opening or merging a PR, and your agent's
permission layer gates the rest.** `wfctl issue comment`, `create`, `label`,
`edit` and `close` run when you run them, and a refusal you meet comes from the host — Claude Code's auto-mode classifier or its
equivalent — before wfctl's process starts. Do not route around one with `gh` or
another client: that is the one gate there is. Report it instead, with
`wfctl report-block <action> --reason "…"`, which holds the step until the action
is taken (`wfctl-records-outward-actions-and-never-gates-them`, #384 removed the
grant that used to stand in front of these).

There is one exception. wfctl refuses `issue create`, `comment`, and `edit`
when they carry `--security`, unless the trunk's `wfctl.json` sets
`"file_security_findings": true` (`security-findings-filing-opt-in`). That
refusal comes from wfctl, not the host, so don't report it with `wfctl
report-block`. Save the finding with `wfctl review hold`, which keeps it on this
machine, and tell the user the path it prints. `"sync_security_findings"` is a
separate setting that records that a project wants its review reports to sync.
It sends nothing yet, so reports always stay on the machine
(`review-reports-stay-local`).

**The review and record checks are the refusals wfctl makes.** The worktree
guard is a hook wfctl installs. While a review group has commits it hasn't
reviewed, the guard refuses `gh pr create` and `gh pr merge` and lists those
commits under each group. The `review` job on GitHub fails the PR for the same commits, and
it reads which groups reviewed what from git notes that wfctl adds when a run
completes or a person signs off. wfctl sends those notes to `origin` itself.
When a send fails, it says so, and `wfctl store reviews` resends them.

The guard also refuses any `git notes` write, any push that names a notes
ref, carries `--mirror`, or uses a wildcard refspec outside branches and tags
such as `refs/*:refs/*`, an `update-ref` or `fetch` into `refs/notes/`, and
reading or setting a remote's `push` or `mirror`, because CI trusts every note it finds,
and a note an agent writes by hand would pass a PR nobody reviewed. Reading
notes with `git notes show` or `git log --notes` stays allowed, and so does a
plain `git fetch`. That refusal comes from wfctl, not the host, so don't report it with
`wfctl report-block`. Instead, run the review groups it names, as
`opening-a-change` Step 1 says, and open the PR again.

Once the reviews are done, the guard checks the level-2 records the branch
changes. It refuses when the branch's own spec folder still says no boundary
moved, and prints the `rm` that deletes that answer, since the record replaces
it. It also refuses while any of those records is still `proposed`, or while
the branch has amended an accepted record and the user hasn't accepted it
since. Under auto-approve, the agent accepts a record its own branch adds with
`wfctl arch agent-accept <slug>`, unless that command refuses it. It refuses
every amended record that was on the trunk. Any other proposed or amended
record waits on a person: ask them to accept it, or reject a proposed one, and
run `wfctl arch accept` only when they say to accept it.

The guard compares each accepted record the branch changes with its copy at the
commit where the branch left the trunk, and refuses three more changes the
agent fixes itself (#255):

1. An edit to the record's text with no `amended` line in its `Log`.
2. A changed or deleted `Log` line the record had on the trunk.
3. An edit to the text beside a change of status to `superseded`, `retired`, or
   `rejected`.

`opening-a-change` says what to do for each.

If the check refuses with an error instead, it couldn't reach an answer, for
example because a `gh` call timed out. Stop and tell the person. Running the
same command in their own terminal, where the hook doesn't run, is their call.
So is a sign-off.

**Four commands wait on a person's yes: `wfctl arch accept`, `wfctl review
sign-off`, `wfctl review authorize`, and `wfctl arch approve-imports`.** In Claude Code, the agent runs
one only when the user asks, and Claude Code shows the user the command and
waits for their approval before it runs (`prompt-approves-person-commands`).
`install-skills --agent claude` writes the `ask` rules that make it ask, and
`doctor` reports one that's missing. The worktree guard lets through only the
plain spelling those rules match, such as `wfctl arch accept <slug>`, and
refuses every wrapped or chained form, since Claude Code wouldn't ask about
it. That includes `uv run wfctl`, because the user approves the command by
its text, and the branch's copy may have been edited to do something else. To
try a change to one of the four, reinstall the tool from the branch first.
It also refuses all four in Bob Shell, which can't ask, and in any Claude
Code permission mode other than default, accept-edits, or plan. In auto mode,
Claude Code ran the accept with no prompt even though its `ask` rule was
loaded, so there the user runs the command in their own terminal. wfctl's
auto-approve doesn't turn off Claude Code's prompt, so under auto-approve the
command still waits there for the user. Elsewhere, each command still needs a person at a terminal. To check
a record without accepting it, run `wfctl arch check-accept <slug>`, which
never asks.

Under auto-approve, the agent accepts the records its own branch adds with
`wfctl arch agent-accept <slug>`, which no `ask` rule names and the guard
leaves alone (`agent-accepts-own-records`). The command makes its own checks.
It refuses unless auto-approve is on with a grant behind it, the record wasn't
on the trunk before the branch, no person accepted an earlier version of it,
the record has no `## Threat model`, isn't a testing policy, and supersedes
no other record, and every check `wfctl arch accept` runs passes. Its `Log`
line says the agent accepted the record with no person asked, and
`check-body` reports a PR body that doesn't name it.

What wfctl keeps is the record. `wfctl issue` logs each write that succeeded as
`issue-<verb>`, and `wfctl report-action push` logs a push, which is the only
trace of one a restarted session can read.

`close` is the irreversible row, and it stays the human's: an agent closes an
issue when a person has said to, never on its own reading of the work.

`install-skills` writes into a project and can overwrite hand-authored files; it
lists them and asks first. `--yes` skips that prompt — originally for CI, and now
also for `/start-session`, which refreshes a stale mirror unattended. What it
skips is the listing, not the backup: the overwritten originals are copied under
`.wf-skills-backup/` and the run prints where, so the prompt is a chance to stop
rather than the only thing standing between a hand-authored file and loss. Hooks seeded
into a repo execute shell commands on worktree create and remove — read them
before running an unfamiliar one.

`.wf-skills-manifest.json` is gitignored by convention, and a repo can commit one
anyway. Since #146 it names the *source* a layer was installed from, and `doctor`
turns that into `update: wfctl install-skills --from <path>` — a line
`/start-session` runs with `--yes` before reporting anything. In an unfamiliar
repo, read a committed manifest before the first `doctor`, for the same reason as
the hooks: what it can install is agent instructions and `.specify/scripts/`,
which speckit commands execute.

The same applies to `review.commands` in a committed `wfctl.json`. `wfctl
review start` prints each command beside its reviewers, and the review skill
runs it. In an unfamiliar repo, read the key before running a review there.

The same goes for `faults.command`. `wfctl fault run` and `wfctl fault probe`
run it from the trunk's `wfctl.json`, so read it before running a fault in a
repo you don't own.

## Conventions

Conventional-ish subjects (`fix(scope):`, `feat:`, `docs:`, `chore:`, `test:`),
written as a statement of what changed and why, not a label. Bodies explain the
reasoning that is not visible in the diff — why this shape, what was rejected.

Not every change needs the spec pipeline. A change skips it only when it alters
no behavior and adds no persistent state, makes no architecturally significant
decision that is expensive to reverse, and moves no ownership. Step 1 of
`.agents/skills/design-passes` lays out the three spec questions, and `wfctl spec none`
records a "no" before any code. Every change runs the design passes, either
through the pipeline or through `.agents/skills/design-passes`.

Every change commits a release note under `changes/`, whatever its size. See
Releasing for the file name and the categories.
