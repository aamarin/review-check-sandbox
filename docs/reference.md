# wfctl reference

The full manual. [`README.md`](../README.md) covers installation and the
quickstart; this is everything else — every command, every environment
variable, and the mechanics behind `install-skills`, the issue tracker
abstraction, and architecture records.

- [The pipeline](#the-pipeline)
- [Declaring your own passes (`steps`)](#declaring-your-own-passes-steps)
- [Review groups (`review`)](#review-groups-review)
- [What lands in your repo](#what-lands-in-your-repo)
- [Commands](#commands)
- [Example session](#example-session)
- [Installing skills](#installing-skills)
- [Seeding project config (`install-config`)](#seeding-project-config-install-config)
- [The cross-worktree guard (`hook worktree-guard`)](#the-cross-worktree-guard-hook-worktree-guard)
- [The merge install mode](#the-merge-install-mode)
- [Issue trackers](#issue-trackers)
- [Outward actions (`report-action`, `report-block`)](#outward-actions-report-action-report-block)
- [Code changes (`wfctl change`)](#code-changes-wfctl-change)
- [Where your specs live (`spec-root`)](#where-your-specs-live-spec-root)
- [Review commits kept at removal](#review-commits-kept-at-removal)
- [The architectural contract (`arch-root`, `arch context`)](#the-architectural-contract-arch-root-arch-context)
- [The record lifecycle (`arch none`, `arch accept`, `arch check`)](#the-record-lifecycle-arch-none-arch-accept-arch-check)
- [`resume` vs `next`](#resume-vs-next)
- [Environment variables](#environment-variables)

## The pipeline

wfctl is driven by your coding agent, not typed by hand. You install a set of
skills and slash commands into the repo once, then the agent runs the
spec-driven pipeline while wfctl tracks position and enforces order.

Each step reads and writes real files under `specs/<branch>/` (`spec.md`,
`plan.md`, `tasks.md`), so `wfctl status` infers where you are from artifacts on
disk — a step can't be faked or skipped. `wfctl resume` (or
`/speckit.orchestrate`) re-infers the current step and tells the agent the next
command to run.

The pipeline, in order (not every step is required for every change — `wfctl
status` shows which are done):

| Step | Slash command | Produces |
|------|---------------|----------|
| brainstorm | `/speckit.brainstorm` | `specs/<branch>/design.md` |
| specify | `/speckit.specify` | `specs/<branch>/spec.md` |
| clarify | `/speckit.clarify` | a `## Clarifications` section in `spec.md` — written on every run, including one that finds nothing to ask, since that section is what marks the step done |
| plan | `/speckit.plan`, then `/plan-review` | `plan.md`, and a review of it in `plan-review.md` that has to match the current `plan.md` before `tasks` runs |
| tasks | `/speckit.tasks` | `tasks.md` |
| analyze | `/speckit.analyze` | cross-artifact consistency check |
| decompose | `/speckit.decompose` | PR / issue breakdown |
| implement | `/speckit.implement` | the code |
| review | `/fanning-out-code-review` | a completed run from each review group covering the newest commit, or a person's sign-off ([details](#review-groups-review)) |
| pre-open | `/pre-open` | a pre-open result that `wfctl pre-open` records, covering the newest commit on a clean tree with nothing left to fix, with no later edit to the agreed scope or test plan. Under auto-approve, a problem that needs a person goes in the PR body instead |

`brainstorm` is where the `design-levels` skill runs, and it is the step most
worth not skipping. It descends four levels — behavior, architecture, data and
ownership, implementation — presenting one per approval instead of a finished
design in one pass, and each has a gate that has to be answered out loud. Level
2 lands in `design.md`'s required **Boundaries and Ownership** section, and
`/speckit.plan`'s Constitution Check verifies it was stated. When a lower level
invalidates a boundary drawn above it, the rule is to go back up, not to work
around it in the spec.

Stopping at each level is right for work you want to be in the room for and
costly for the rest. `wfctl auto-approve on` moves the approval for one
feature to the PR: the gates are still answered and the records still written —
more of them, not fewer — and a reviewer reads them at review time instead.
`wfctl auto-approve off` moves it back, and you can run either at any point in a
session. `wfctl status` says which mode a feature is in and names the records
the run wrote. `wfctl auto-approve` with no argument says which session turned
the mode on, as "this session", "another session", or "an unknown session".

To start a worktree in the mode, create it with `WFCTL_AUTO_APPROVE=1 workmux
add <handle>`. The `.workmux.yaml` wfctl seeds runs `wfctl auto-approve on` from
`post_create` when the variable is exactly `1`. If your `.workmux.yaml` was
seeded earlier, `wfctl auto-approve` prints the line to add.

The agent turns the mode on only when you ask it to. In Claude Code, `wfctl
install-skills --agent claude` also adds four `permissions.ask` rules, so Claude
Code asks you before the agent's `wfctl auto-approve on` runs.

Under Claude Code, `wfctl start`, `wfctl auto-approve on`, and the three
commands that need your approval refuse to run when the repo's
`.claude/settings.json` lacks the worktree guard hook or one of these ask rules.
Each prints the install command to run in your own terminal. If your repo
commits its settings file, a new worktree starts with that file, and the
unattended install in `post_create` leaves it unchanged. As a result, in such a
repo `WFCTL_AUTO_APPROVE=1 workmux add` still creates the worktree, but with
auto-approve off, since `wfctl auto-approve on` refuses there. Run the install
in the new worktree, then run `wfctl auto-approve on` there. The install doesn't
turn the mode on for you.

They also refuse when `.claude/settings.json` sets `disableAllHooks`, because
Claude Code then runs no hooks, including the worktree guard. Install doesn't
change that setting, so you need to remove it yourself. The same goes for a
settings file that isn't valid JSON, since install leaves a file it can't read
unchanged. In both cases the refusal says to fix the file yourself instead of
printing an install command. An empty file is fine, since install fills it in.

Under Bob Shell, the same commands refuse when the repo's `.bob/settings.json`
lacks the worktree guard hook, and print `install-skills --agent bob` to run in
your own terminal. Bob Shell can't ask you first, so its settings file carries no
ask rules. If one agent was started from the other, wfctl can't tell which one
is running the command, so it checks both settings files.

Under Codex, none of these checks run, since Codex reads neither settings file.
This also means that a Claude Code or Bob Shell session started from inside
Codex isn't checked.

## Declaring your own passes (`steps`)

A repository can add its own checks to the pipeline, such as a UI design review
after `brainstorm` or the plan walkthrough after `plan`. wfctl calls each one a
pass. It shows the pass in `wfctl status` under the step it belongs to, sends the
agent to its command when it is next, and moves on once the pass's evidence
exists.

Passes are declared in `wfctl.json`, keyed by the step they belong to. This is
the declaration for the plan walkthrough:

```json
{
  "steps": {
    "plan": [
      { "name": "plan-walkthrough",
        "command": "/plan-walkthrough",
        "evidence": "plan-walkthrough.md",
        "needs_person": true }
    ]
  }
}
```

| Field | Required | What it says |
|---|---|---|
| `name` | yes | the pass's name, unique under its step |
| `command` | one of `command` or `manual` | the slash command the agent runs for this pass; it has to be installed |
| `manual` | one of `command` or `manual` | `true` when a person does this pass by hand, which stops an autonomous run until they do |
| `evidence` | yes | a file in the feature directory; the pass is done once it exists |
| `before`, `after` | no | the name of another pass under the same step, to order this one against it |
| `needs_person` | no | `true` when only a person can do this pass, as below |

Without `before` or `after`, wfctl's own passes for a step run first and yours
follow in the order you wrote them.

**A pass that needs a person.** Some passes only mean something with a person
answering, and the plan walkthrough is the first. An autonomous agent answering
its own questions would produce invalid evidence. Mark such a pass with
`"needs_person": true`. While auto-approve is on and the evidence is missing,
wfctl shows the pass as skipped, with the reason "needs a person; auto-approve is
on", and the run moves on. wfctl saves no file to mark the skip. It works the
skip out again every time it shows status, so once you turn auto-approve off with
`wfctl auto-approve off`, the pass shows as up next again and there is
nothing to clean up. Evidence that already exists still counts in either mode.

**Checking a declaration.** Run `wfctl check config` after editing `wfctl.json`.
Every rule above is a finding there rather than a silent drop, including an
uninstalled command, a pass with both `command` and `manual`, `needs_person` set
to anything but `true` or `false`, and `needs_person` on a manual pass, which
already stops an autonomous run. `wfctl doctor` does not check `wfctl.json`.

A pass that does not apply to one change is `wfctl step none <step>.<name>
--reason "…"`. It writes the reason to `exceptions/` in the branch's spec folder,
and that file wins over everything else until a person deletes it. The spec
folder isn't part of the PR, so you copy the reason into the PR body, and `wfctl
check-body` reports any reason the body is missing.

## Running a light list between review rounds (`verify_light`)

A repository can declare a light list beside `verify`, a faster subset of its
definition of done, such as the tests for the files the branch changed:

```json
{
  "verify": [["pytest", "-q"], ["ruff", "check", "."]],
  "verify_light": [["python", "scripts/changed_tests.py"], ["ruff", "check", "."]]
}
```

`wfctl verify --light` runs it and keeps its own record beside the full one. A
light pass at HEAD finishes `implement`, so the agent runs the light list after
each review fix. Once every review group has reviewed HEAD, the `full-verify`
pass under `review` asks for one full run with `wfctl verify`. If the tracker
reports an open PR for the branch, a light pass at HEAD is enough, since CI runs
the full suite on every push. `wfctl check-body` reads the full record the same
way.

The key has three settings:

1. Left out, every `wfctl verify` and `wfctl check config` prints a notice
   naming the other two, and `--light` refuses with the same notice.
2. An empty list keeps a full run every round, for a repository whose CI skips
   tests the local run covers. `--light` then runs the full list.
3. A list of commands turns on the light runs. A malformed list is a `wfctl
   check config` finding, and until it's fixed, wfctl reads the repository as
   having no light list.

## Declaring your trunk (`trunk`)

wfctl needs to know your trunk branch for two things:

1. `wfctl start` lets a worktree on trunk run without an open issue.
2. The design checks compare your branch against trunk to see which
   architecture records it adds or changes.

Without a declaration, wfctl works the trunk out. It reads `origin/HEAD` first,
then the bare repository's own `HEAD` in a bare-repository layout, and then
takes the first of `main`, `master`, and `dev` that exists. That guess is wrong
for a repository whose trunk is `dev` and which also carries `main`, and both
`HEAD`s keep the default branch the clone was made with even after it changes.

Name the branch in `wfctl.json` to settle it:

```json
{ "trunk": "dev" }
```

The value is a plain branch name. wfctl reads it as `origin/dev` when origin
has that branch, and as the local `dev` otherwise, so declaring the branch
discovery already found changes nothing it compares against. A declared trunk
is read before anything wfctl would discover.

wfctl reads the declaration from the `wfctl.json` in the checkout you are
working in, the same as `verify` and `steps`. So a branch cut before the
declaration landed on trunk still uses discovery until it picks the declaration
up, and a change to `trunk` shows in the branch's diff like any other policy
change.

Run `wfctl check config` after adding it. A value that names no local branch
and no branch on origin is a finding there, and wfctl does not fall back to
guessing while it stands; it treats the repository as having no trunk until the
declaration is fixed. When the declaration is valid, `check config` prints the
branch and the form wfctl reads it as.

## Turning off the design record checks (`design_record_checks`)

Brainstorm has two checks that ask git about your branch. The architecture
check asks whether the branch added or changed a record under the architecture
folder, or declared that it needs none. The software design check asks the same
about `design/` inside that folder, or whether the branch claimed it makes no
structural choice.

Sometimes git can't answer. When that happens, both checks hold the branch at
brainstorm, and `wfctl status` prints `git can't see whether this branch wrote
a record` with the way out under `next:`. Git can't answer in three cases:

1. wfctl finds no base branch to compare against. Name it with `trunk`, as
   described above.
2. The git command fails. That's a broken checkout, and you fix it outside
   wfctl.
3. The architecture folder is outside the project, so git never sees it.

For the third case, turn both checks off in `wfctl.json`:

```json
{ "design_record_checks": "off" }
```

Both checks then read as skipped without asking git, and `wfctl status --all`
shows each one as turned off by this setting. The value is `"on"` or `"off"`,
and a missing key means on. Any other value leaves both checks on and is a
`wfctl check config` finding, so a typo never turns a check off.

`wfctl check config` also reports an architecture folder outside the project
while the checks are on, even in a repository with no `wfctl.json`, since every
branch there would be held at brainstorm.

A design exception answers one branch instead. `wfctl arch none` and `wfctl
step none brainstorm.software-design` write to the branch's spec folder, which
git doesn't need to see, so each one answers its check on that branch. The
setting answers both checks for every branch.

## Review groups (`review`)

The `review` step comes after implement. It's done when every review group has
reviewed the branch's newest commit, or a person has signed off on it. A first
group, described below, needs one review or one sign-off anywhere on the
branch instead. The worktree guard and `wfctl status` read the review state
wfctl keeps for the branch on your machine. `wfctl check reviews` reads the
git notes in the clone it runs in. All three count unreviewed commits with the
same function. They can still disagree, for example when wfctl wrote no note
for a completed run, or the note didn't reach `origin`. `wfctl store reviews`
resends a note that didn't arrive.

```mermaid
flowchart LR
    R["completed run<br/>or sign-off"] --> S["review state<br/>on your machine"]
    R -->|"usually"| N["git note in<br/>your clone"]
    S --> G["worktree guard<br/>(gh pr create, gh pr merge)"]
    S --> W["wfctl status"]
    N --> L["wfctl check reviews<br/>on your machine"]
    N -->|"wfctl sends it, or<br/>wfctl store reviews resends it"| O["origin"]
    O -->|"git fetch in the CI job"| C["wfctl check reviews<br/>in CI"]
```

A run is complete when it expects at least one reviewer and `wfctl review
check` counts a report from every one of them. An incomplete run writes no
review state and no note. A completed run or a sign-off writes the review state, and usually a
note. When it writes no note, it prints why and what to run next. For example,
a completed run writes no note when the note would mark a commit as reviewed
that no run of the group listed. The guard then allows the PR, and CI fails it.

On your machine, `wfctl check reviews` sees every note in your clone, including
one whose push failed. In CI, it sees the notes on `origin` only if the job
fetches them first, since a plain `actions/checkout` doesn't. Without that
fetch, every commit reads as unreviewed. Add this step before the check:

```bash
git fetch origin +refs/notes/wfctl-review:refs/notes/wfctl-review
```

The fetch fails while `origin` has no notes yet, so wfctl's own
`.github/workflows/review.yml` checks for the ref with `git ls-remote` first.

By default, each change gets two groups, `security` and `code`, with three
Claude reviewers each. The `security` group runs the `reviewing-security`
skill, and every other group runs `code-review`. A repository changes that
under the `review` key in `wfctl.json`:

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
`groups` lists the groups. Each group names its reviewers as a model and a
count, up to 20 in a group, and can name its own skill with `skill`.
Unless the trunk marks a first group, `security` and `code` run first, in that
order, so the code group reviews the security group's fixes. Every other group
follows in list order.
`wfctl check config` reports every problem in the key.

One group can carry `"when": "first"`, such as a CodeRabbit group with an
hourly limit. It runs ahead of `security` and `code`, once per branch, and the
other groups review its fixes. `review start` refuses the other groups until it
has reviewed. Only the trunk's `wfctl.json` can mark a group first, and
`security` and `code` can't be first. If the first group can't run, a person
signs off on it alone with `wfctl review sign-off --group <name>`, and every
other group still reviews every commit.

A run has four steps, and `/fanning-out-code-review` drives them:

1. `wfctl review start <group>` starts the group's next run. It prints the
   reviewers, how many commits the run covers, and two paths. The `run:` line
   names `run.json` in the state dir, which lists the commits: every commit
   since the group's last review, or since the branch left the trunk. The
   `reports:` line names the folder the reports go in, described under
   [Where review reports are kept](#where-review-reports-are-kept). A run
   after the group's first also writes `brief.md` there, a history of the
   group's earlier runs that every reviewer reads, and prints an `earlier`
   line naming it.
2. The agent dispatches one reviewer per ID, each with a fresh context. Each
   reviewer writes a report.
3. `wfctl review check <group>` completes the run when it expects at least one
   reviewer and counts a report from every one of them. wfctl then usually adds
   a git note to the run's head commit under `refs/notes/wfctl-review` and
   pushes it to `origin`. If that push fails, `wfctl store reviews` resends it.
4. `wfctl review findings <group> --file <table.json>` records what the agent
   decided about each finding, with its evidence, in `findings.json` beside the
   reports. `wfctl measure` reads it, and a run without it shows as unavailable.

The plan review and the testing review each overwrite one report per round, so
`wfctl review findings --report plan-review --file <table.json>` records a
round before the next one replaces it. `--report testing-review` does the same
for `testing-review.md`. wfctl reads the report in the spec folder and writes
one entry for each finding to `findings/<review>/<round>.json` there:

1. The table holds only the findings the agent decided, such as
   `[{"id": "PR-002", "disposition": "deferred", "evidence": {"kind": "issue",
   "ref": "#1234"}}]`. `[]` is valid. Every other finding is recorded with no
   disposition, which means nobody decided it.
2. Recording the same report again updates its round and keeps the decisions the
   new table leaves out. A changed report starts the next round. A finding that
   comes back links to its entry in the earlier round and starts undecided.
3. A finding fixed by editing a planning file has no commit, so its evidence is
   `{"kind": "doc", "ref": "plan.md <identity>"}`, with the identity from
   `cat plan.md | git hash-object --stdin` after the edit. `test-plan.md` is
   identified by its planned part. wfctl refuses an identity that isn't the
   file's current one, or that the same review's report lists as the one it
   read. For `test-plan.md`, and for `plan.md` in a plan review, it also
   refuses the fix when that report has no row for the file, since nothing
   shows what changed. A plan review report from before it listed
   `test-plan.md (planned part)` has no such row. Cite the commit that fixed
   it, or leave the finding undecided. A file the review listed as `absent`
   needs no earlier identity. A changed file doesn't show that the finding is
   resolved, and the next review decides that.
4. wfctl refuses a report that holds a finding it can't read, and names the
   line. It also refuses a report that names a finding ID, such as `TR-004`,
   when no heading in the report gives that ID, since that can be a finding
   written the wrong way. Text in a code block and a plan finding's `Repeats`
   link aren't checked. A plan review report also needs a `BLOCKER`, `MAJOR`, and `MINOR` count
   that matches the open findings it lists.

`wfctl measure` counts each round's findings raised, repeated, fixed, and
undecided, and shows a round nobody recorded as unavailable. The `plan findings
decided` line of `wfctl status` names each open MAJOR finding in the current
plan review that has no disposition. It reports only, and holds no step.

wfctl reads `trunk` from `wfctl.json` on the default branch, not the branch
under review, since the agent can edit the branch. It then reads
`review.commands` and `review.rounds` from `wfctl.json` on that trunk. A
branch that changes a command runs it only after the change merges, and
`review start` warns when the branch sets something different. wfctl trusts
the default branch only when `origin/HEAD` is set and `origin` fetches every
branch. Without both, it uses the `trunk` in the working tree's `wfctl.json`,
which the branch controls. With no `trunk` there, it uses a bare layout's own
HEAD, or else the first of `main`, `master`, and `dev` that exists. When
`origin/HEAD` is set but `origin` fetches only some branches, `review start`,
the worktree guard, and `wfctl check reviews` without `--base` all refuse
until you set `trunk`. Once `implement` is done, `wfctl status` shows the
same error on its review row.
When a model's command isn't on `PATH`, or the trunk's `review.commands` sets
no command for it, `review start` leaves its reviewers out of the run and
prints a `⚠` line naming them.

`review.rounds` caps how many runs each group gets in a delivery, and the
default is 4. A delivery is a piece of work on an issue that you authorized. An
issue's first delivery opens with its first review round, and every branch that
names the issue shares its rounds. Merging, restarting, rebasing, or renaming a
branch doesn't reset them.

At the cap, `review start` refuses, and `wfctl status` shows the same message. It
tells the agent to lead with why the run stopped, what's unreviewed, the decision
you need, and its recommendation, and then to explain what the commits change and
what could go wrong if you accept them unreviewed. wfctl adds two things it reads
itself:

1. Each finding still open since your last sign-off, including one a later round
   didn't repeat. A finding that was fixed or rejected isn't listed. A run with no
   recorded decisions is named, with the folder its reports are in.
2. The cost of another round, from each group's last measured round in
   `measurement.json`, or that it's unknown.

The message then names the three things you can do:

1. **Review this work further.** `wfctl review authorize rounds <count>
   --delivery <number> --reason "<why>"` adds rounds for every group to the open
   delivery. A sign-off or the next delivery ends them.
2. **Start the issue's next delivery.** `wfctl review authorize delivery <number>
   --reason "<why>"` closes the open delivery and starts every group again at
   round 1. Use it when the next change is work of its own, such as a second PR
   for the issue.
3. **Accept the commits unreviewed.** `wfctl review sign-off --head <sha>` covers
   the commits no group reviewed. It also resets every group's rounds, except a
   sign-off of the first group alone, which resets none.

   Check the older reviews by hand first if wfctl was upgraded partway through an
   issue with more than one branch, or if the message says "at most" and "record
   which branch". The message can leave out another branch's older reviews
   (#1242). Read each group's latest reports on every branch for the issue,
   including merged and deleted ones, and confirm that each finding is resolved
   or that you accept it. By default, the reports are in
   `~/.local/state/wfctl-private/<project>/<branch>/reviews/`. Reports written
   before wfctl moved them there are still in
   `~/.local/state/wfctl/<project>/<branch>/reviews/`, so check both.

For example, security has used its 4 rounds in delivery 1, and you want its last
fix reviewed:

```bash
wfctl review authorize rounds 1 --delivery 1 --reason "Review the parser fix"
```

The next run prints `delivery 1 · round 5 of 5`. The first two commands mark no
commit as reviewed, so a PR still waits for its reviews or a sign-off. You give
the delivery's number so that a command meant for one delivery can't change
another.

wfctl saves each authorization in the branch's event log and in a local review
note, then sends the note to `origin`. The `review` check on GitHub counts no
rounds. If wfctl can't save the log or the local note, it authorizes nothing,
and you can run the command again. If only the send fails, the authorization
stands, and `wfctl store reviews` sends the note. `wfctl measure` lists each
one with its reason. Both commands refuse on a branch that names no issue, and
while `WFCTL_STATE_DIR` is set. In that folder, wfctl counts an issue's rounds
without deliveries, so a sign-off is the only way to get more.

wfctl keeps an issue's deliveries in `deliveries.json` in the issue's state
folder. If that file goes missing or can't be read, `review start` refuses rather
than count from 0, and names the file to restore. It finds a missing file from
the issue's rounds or from an authorization in any branch's event log. It also
refuses if one of those logs can't be read, or holds a damaged authorization that
could be for this issue, and names the log. If a branch is renamed after a
review ran, its rounds go with it, and only you can sign off on it the next time.

Under auto-approve, the cap still stops for you. While another group that owes
commits has rounds left, the agent runs that group first, unless a capped
group's last completed run reports a blocker, or its rounds ran on another
branch, under an earlier name, or on an older wfctl that didn't record the
branch. No other group's round can clear those, so
the run stops right away. It also stops when a capped group has a report that's
missing, unreadable, or doesn't count, or a security run with any finding, or
when the first group is out of rounds and hasn't reviewed the branch. If the
first group is the only group out of rounds, you're asked to sign off on that
group alone. When the run stops, `wfctl status` reports that the review step
needs you, and the agent asks which of the choices you want. A
branch with no delivery gets only the sign-off, and so does one whose
`review.rounds` is 0. The agent's message names a
blocker or a security finding it didn't fix, a material finding that wasn't
fixed or couldn't be checked, and each nonmaterial finding it didn't fix. The agent files the nonmaterial ones as
issues only after you sign off. Auto-approve stays on whichever you choose.

wfctl 0.33.0 and older didn't record which branch ran a round, and 0.24.1 and
older didn't count rounds for the issue. After you upgrade, the agent stops
for you at the cap instead of running another group first when the rounds at
the cap include one of those, when your last sign-off came from one of those
versions, or when another branch for the issue was reviewed with one. Your
next sign-off or a new delivery clears all three.

An older wfctl let the agent sign off itself at the cap. If it left a
`reviews/agent-sign-off.json` file or a `signed off by auto-approve` review
note, wfctl ignores both, so the commits they named need your sign-off or a
review.

While any group has commits it hasn't reviewed, the worktree guard refuses `gh
pr create` and `gh pr merge` and lists those commits under each group. It also
refuses `wfctl review sign-off` and `wfctl review authorize` from an agent
wherever Claude Code wouldn't ask you first. It refuses any hand-written
`git notes` write or push of a notes ref too, because a note the agent writes
would pass a PR nobody reviewed. `wfctl check reviews --base <branch>` lists
the unreviewed commits from the git notes and exits 1 while any remain, so a CI
job can fail the PR on it. wfctl's own `review` CI job does that.

#### PRs that were already open

A PR merges only once its branch is up to date with `main`. The ruleset
requires it (`strict_required_status_checks_policy`), so after anything merges
into `main`, every open PR has to be updated before it can merge. The update
starts a new `review` run, which uses the wfctl and workflow on `main` at that
moment, so a change to the review rules reaches every open PR.

The `review` job checks out `main` by name, so every run, re-runs included,
uses the wfctl on `main` when the job starts. As a fail-safe, the check also
fails a PR whose branch holds a newer `main` commit than the rules it ran with:

```
✗ can't check reviews: this PR contains main 1a2b3c4, but the review rules come from main 9f8e7d6, which doesn't include it. …
```

To update a PR before it merges:

1. Merge `main` into the PR's branch (using the PR's **Update branch** button
   with **Update with merge commit**, or `gh pr update-branch <n>`). Locally,
   `git merge origin/main` and a plain `git push` do the same.
2. Wait for the new `review` run. On a pass, its log names the rules it used,
   such as `Judged by the review rules at main 9f8e7d6.`
3. Merge the PR once every required check passes.

Update an open PR by merge, not rebase. A rebase gives every commit a new ID, so
each review group has to review the whole branch again. A clean merge needs no
new review round, since every review and sign-off on the branch still covers the
commits below the merge.

If the merge resolves a conflict, the merge commit changes code nobody reviewed.
`wfctl check reviews` lists that merge commit for every group, so each group
reviews it before the PR can merge.

If the PR was updated on GitHub, an agent's worktree is now behind its branch.
Before the agent's next push, it pulls the update with a merge (using `git pull
--no-rebase origin <branch>`). A force push would drop the merge from the
branch, and the PR would be out of date again.

#### Stacked PRs

A stacked PR is one whose base is another PR's branch instead of `main`. Its
`review` check fails until its base is `main`, even when every commit is
reviewed:

```
✗ This PR targets 1232-parent, so its review check fails until it targets main.
  Once 1232-parent merges, change this PR's base to main, which runs the check again. GitHub changes it for you only when 1232-parent's branch is deleted after the merge. A re-run of this check fails the same way, since it keeps the old base.
  So far, every commit on this PR has been reviewed.
```

GitHub stores the base with each run, and a re-run keeps it. If a stacked PR's
check could pass, a person could retarget the PR to `main` by hand and re-run
the old check, and the PR would merge on a pass judged against its parent. The
failure only blocks the merge into `main`. You can still develop, test, and
review a stack:

1. Every other CI check runs as usual, and the `review` job's import check runs
   after the failed review step.
2. The failure lists the commits no review covers, the same as on a PR to
   `main`, so the stack's reviews can be finished while the parent is open.
3. `wfctl check reviews --base <parent>` without the CI options checks the
   branch against its parent and passes once every commit is reviewed.

Once the parent merges, change the PR's base to `main` (using **Edit** next to
the PR's title, or `gh pr edit <n> --base main`). GitHub makes that change for
you only when the parent's branch is deleted after the merge, and this
repository doesn't delete merged branches. The base change fires the `edited`
event, which starts a new run under `main`'s current rules. Before the PR can merge, the branch still
has to be up to date with `main`, which is the update described above.

To get the same gate in your own repository, turn on
`strict_required_status_checks_policy` in the ruleset that requires `review`.
Then pass `--rules-commit` and `--default-branch` to `wfctl check reviews` in CI,
as wfctl's `.github/workflows/review.yml` does, and check out the default branch
by name for the code that runs. With both options, the check fails a stacked PR
until it targets the default branch. If CI passes neither option, the check
behaves as before.

Each machine also needs the new wfctl, or its worktree guard still counts the
agent's note.

### Where review reports are kept

A review report can describe a security problem before it's fixed, so wfctl
keeps reports on your machine. Each branch has a private folder at
`$XDG_STATE_HOME/wfctl-private/<project>/<branch>/`, outside the state dir, and
only you can read it. The state dir keeps each run's `run.json` and
`delivery.json`, the sign-offs, and the last reviewed commits, which hold only
commits, counts, and the issue's number.

`WFCTL_STATE_DIR` doesn't move the private folder. If a repository could commit
a file there, such as a dotfiles repository that already tracks it, the command
refuses, exits 1, and writes nothing. It also refuses if a link inside
`wfctl-private` leads out of it, since other users could read the reports there.
To keep them on another disk, make `wfctl-private` itself the link. Link it to an empty
folder, since wfctl refuses one with a `.gitignore` it didn't write. Reports from
before this change stay in the state dir, and wfctl still reads them there.
The exception is a `WFCTL_STATE_DIR` folder, where wfctl no longer reads the old
reports at the top.

wfctl doesn't write a report through a link at the file's name. A reviewer writes its
own report with its own tools, though, so don't make a link at that name. If it leads
into the state dir, the next `wfctl store state` can push the report.

`wfctl review hold --title "<one line>"` saves a security finding that the
project doesn't let wfctl file. It reads the details from standard input, saves
them under `held-findings/` in the private folder, and prints the path.

### Review reports and the state store (`sync_security_findings`)

If you've made the state dir a Git repository, `wfctl store state` leaves
review reports and held findings out of it. They stay on your machine, and the
rest of the state still syncs.

wfctl doesn't send review reports yet, whatever `sync_security_findings` is set
to. The store's push runs under your own git and ssh settings, so wfctl can't
guarantee that a report reaches only a repository it confirmed is private. If
the trunk's `wfctl.json` sets `"sync_security_findings": true`, the store prints
`⚠ review reports stayed on this machine: <reason>`, how many stayed, and the
path of one, and exits 1. A worktree removal prints the same lines and goes
ahead. To stop the warning, remove the setting or set it to `false`.

There's one known gap. If you run the store from the trunk's own checkout, or
with a detached HEAD, it prints a line that tells you to sync from a branch, and
it doesn't exit 1 for the reports. Ignore that advice, since no branch can send
them yet. The reports still stay on your machine.

Each checkout that writes a report leaves a file named by its own ID in a
`.written-by` folder beside it. Nothing reads those files yet. They record which
checkout wrote each report, for when reports can sync.

The store never prints a remote's address or git's own error, since either can
hold a password. It names the remote, such as `origin`. If `origin` pushes to
several addresses, it gives the address's position instead, such as `push
address 2 of 3 for origin`, in the order `git remote get-url --push --all
origin` prints them. It also says what failed and what to check next. If it
can't tell the cause, it says so and names a git command that shows the error
and sends nothing. Run it in your own terminal, so a password in the error
doesn't end up in an agent's log.

Git gives the address to the programs you've set up for it, such as a login
helper, ssh, or a hook. During a store they can still write it to your terminal,
as they can whenever you run git yourself.

Only the store's own fetch and push use the network, and wfctl gives git only an
address it has checked. Your git settings or the remote's server can still make
git contact another address, and wfctl can't rule that out. No review report
goes with it. Keeping the other calls off the network has three effects:

1. A hook that runs while the store commits or rebases can't fetch or push with
   git. A `pre-push` hook still can.
2. The store doesn't push a submodule's commits.
3. The store refuses a state repository that's a partial clone, one made with
   `git clone --filter`, since git downloads its missing files on its own. The
   line it prints says how to convert the repository.

Two problems have a workaround for now:

1. If you press Ctrl-C while the store is rebasing, the rebase stays unfinished,
   and every later store says so and stops. Run `git rebase --abort` in the state
   repository, then run `wfctl store state` again. Your commit is kept.
2. If your project is a partial clone, the command the store names for
   downloading the trunk's `wfctl.json` doesn't always download it. Run `git show
   refs/remotes/origin/main:wfctl.json` in the project instead, with your trunk's
   name in place of `main`.

The store goes by a file's path alone to tell whether it can hold a report.
Any file under a folder called `reviews` or `held-findings` stays, at any depth
and in upper or lower case, unless it's one of the files that hold only commits
and counts. That includes a report an older wfctl saved while
`WFCTL_STATE_DIR` pointed inside the state repository. It also keeps two kinds
of ordinary files out of the state repository:

1. Files saved from a removed worktree that were in a folder with one of those
   names, such as `src/reviews/index.ts`.
2. The handoff and other state of a project called `reviews`, or of a branch
   such as `reviews/x` or `a/reviews/b`.

The files stay where they are. The store says why and lists each folder with
files it left out, so you know they aren't backed up. It needs Git 2.31 or
later.

If the state repository's unpushed commits already hold a file that has to stay,
such as a report an older wfctl committed, the store pushes nothing, whatever
the setting says. It names the project and a path, and exits 1. wfctl doesn't
rewrite your commits, so removing the files from them is up to you. If you push
the commits without wfctl, the reports go with them. Turning the setting off doesn't take back reports already pushed.

If you take old reports out of the remote while a store is running, the store
refuses that push and tells you to run it again. The next run finds the reports
in your local history and stops, as above.

### Overriding the panel on one machine (`wfctl config review`)

To try another model or a smaller panel without committing anything, override
a group for your clone. Every worktree of the clone uses the override, and
another clone doesn't:

```bash
wfctl config review code -m sonnet   # run the code group's reviewers on Sonnet
wfctl config review code -c 1 -b     # one reviewer, on this branch only
wfctl config review --show-origin    # each value, and where it comes from
```

A branch override wins over a clone override, and a clone override wins over
`wfctl.json`. `-m` takes a Claude model. Another agent's model is part of its
command in `review.commands`, so `-a codex` takes a count only. The round cap
can't be overridden.

`wfctl review start` prints a `⚠` line for each override it uses, with the
command that removes it, and stores the line in the run record. The worktree
guard and CI still require the same groups.

An agent can run a write, and Claude Code asks you to approve it first, in the
default, accept-edits, or plan permission mode. Codex, Bob Shell, and other
modes are refused, so run the write in your own terminal there.

To get the committed panel back, remove the overrides:

```bash
wfctl config review --unset      # every override for this clone
wfctl config review --unset -b   # every override for this branch
```

`wfctl config review --show-origin` then shows `wfctl.json` for every count,
and `model not set` for every model.

### Adding a testing review group

The testing review checks the tests a change adds against its test plan, once
the code is written. It reports what a passing suite can hide, such as a
critical case with no test, an assertion too weak to fail, or a case left out
with no reason. To turn it on, add a group that runs the `testing-review`
skill to the `wfctl.json` on your trunk:

```json
{
  "review": {
    "groups": [
      { "group": "testing", "skill": "testing-review",
        "reviewers": [ { "name": "claude", "count": 3 } ] }
    ]
  }
}
```

wfctl needs no other change. The group runs after `security` and `code`, so it
reviews the tests after both groups commit their fixes. Its reviewers get the
ids `t1` to `t3`, and it has the same round cap and sign-offs as every other
group. If your repository already has a group whose name starts with `t`, give
the testing group a different name, since no two groups can share a first
letter.

The group is opt-in. A repository that doesn't add it keeps `security` and
`code` only, and wfctl's own `wfctl.json` doesn't list it yet. The pilot in
#881 decides whether wfctl turns it on for itself and with how many reviewers.

## Challenging the tests with a fault (`faults`, `wfctl fault`)

A fault is a small, deliberate bug in the source, such as `<` changed to `<=`
or a mode argument dropped. Running one shows whether the tests catch the kind
of bug the plan worried about. wfctl runs each fault in a copy of `HEAD` under
the state directory, never in your worktree, and reads the outcome from the
test runner's JUnit report. Nothing in the pipeline reads the results, and no
threshold applies. A reviewer reads them.

The copy keeps your files clear of the patch. It isn't a sandbox, since the
test command runs as you with your environment:

1. A test that writes to an absolute path can still change your worktree or
   your home folder.
2. A test sees your credentials and tokens, so it can reach the network, an
   external service, or a shared database the same way your normal test runs
   do. A fault can change what such a test sends.
3. `TMPDIR`, `TMP`, and `TEMP` point at a new folder in the system temp
   folder, named `wfctl-<random>`, emptied before each run and removed with
   the copy. It sits there rather than in the state dir because a Unix
   socket path is capped at 107 bytes on Linux and 104 on macOS, and a test
   that opens one under `TMPDIR`, such as one using `multiprocessing`, would
   fail. If a run is killed, the next run removes the folder, even when it
   starts with another `TMPDIR`. If a test made the killed run's folder
   readable by others, the next run leaves it and prints its path instead,
   since it can't tell that folder from one wfctl didn't make. A test that writes a fixed name under `/tmp`
   without reading them still reaches the system folder.

If your tests write test data to a shared service, point them at a throwaway
one before running faults, or wrap the command in a sandbox, such as
`bwrap` or a container, in `faults.command`.

Faults are chosen after the code exists, from the risks the plan named, not
generated in bulk. A tool such as mutmut can suggest one, and wfctl runs it the
same way as one you wrote by hand.

### The `faults` key

The key in `wfctl.json` names the test command and the paths that count as
tests. This repository's:

```json
"faults": {
  "command": ["uv", "run", "--frozen", "--extra", "dev", "pytest", "-q", "-p", "no:cacheprovider",
              "--junitxml={report}"],
  "tests": ["tests/*", "*conftest.py", "pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg", "uv.lock"],
  "timeout": 1500
}
```

1. `command` is the argv to run, never a shell string. Exactly one token holds
   `{report}`, which wfctl replaces with the path the report goes to. The
   command runs in the copy, so it has to build or find the copy's code from
   there. `uv run` does. A bare `pytest` from an activated virtualenv with an
   editable install imports your worktree's code instead, and every fault
   then reads `survived`.
2. `tests` lists glob patterns over repository paths, written as git prints
   them, with no leading `./` or `/` and no trailing `/`. A `*` matches across
   `/`, so `tests/*` covers every depth. wfctl refuses `**/`, since it needs a
   folder there and `tests/**/*.py` would miss `tests/test_x.py`. A fault that
   changes a matching path is
   `invalid`, since a fault must leave the tests unchanged. List your test
   configuration files here too, such as `pyproject.toml` or
   `jest.config.js`, because changing them changes how the tests run.
3. `timeout` is the limit in seconds for each run, from 1 to 86400, and
   defaults to 600. A batch with no `--tests` runs the whole suite as its
   baseline, so set it above your suite's run time.

wfctl reads the key from `wfctl.json` on the trunk, not your branch, the same
way it reads `review.commands`, so every fault in a batch runs the same
command. If your branch's key differs, `fault run` prints a `⚠` line naming
both and runs the trunk's. `wfctl check config` reports a malformed key.

This records which command ran, and it doesn't stop the agent from shaping the
run. The command still runs the branch's test configuration, each `--tests`
value is passed to it as written, and the records are files the agent can
write. Before relying on an outcome, rerun the fault from its kept patch, as
"Reading the results" below shows.

### Running a fault

Commit your work first. A fault run tests `HEAD`, and it refuses a worktree
with uncommitted changes to tracked files. It also refuses when `GIT_DIR`,
`GIT_WORK_TREE`, or a similar variable is set, as it is inside a git hook,
because the copy's git commands would then act on your worktree instead. And
it refuses when the `faults` folder in wfctl's state folder is a link, since
every file a fault run writes or deletes is in that folder.

Write the fault as a patch without editing the worktree. Copy the source file
somewhere else, break the copy, and diff the two with the repository paths as
labels:

```bash
cp wfctl/core/_io.py /tmp/_io.py      # then edit /tmp/_io.py
diff -u --label a/wfctl/core/_io.py --label b/wfctl/core/_io.py \
  wfctl/core/_io.py /tmp/_io.py > /tmp/F-mode.patch
wfctl fault run /tmp/F-mode.patch --tests tests/test_io.py
```

Editing the worktree and reverting it is what this command exists to avoid,
since an interruption between the two leaves the fault behind.

`fault run` takes one or more patches. It runs the selected tests once without
any fault, as the baseline, and then each patch in turn, resetting the copy
between them. Each `--tests` value is appended to the command as one argument.
The reset keeps the files `.gitignore` matches, such as `.venv` or
`node_modules`, so the baseline's environment isn't rebuilt for each fault. It
deletes every ignored file a fault's run added or changed after the baseline,
so the next fault rebuilds it instead of loading the last fault's build. If
your build tool reuses its output whenever that output exists, rather than when
the source is newer, every fault still runs against the baseline's own build
and can come out `survived`. Running the fault in its own batch doesn't help,
since that batch's baseline builds the output first. Make the test command
delete or force a rebuild of that output on every run.

To find what a fault's run changed, each reset lists every ignored file and
checks its size and mtime. In a repository with a large `node_modules` or
`target/`, that adds a full walk of those folders to each fault, which the
time limit doesn't count.

Each fault gets one of four outcomes:

1. `killed` means a test that passed in the baseline failed with the fault.
2. `survived` means every test that passed in the baseline still passed. The
   run exited 0, or its report holds a test failure, which explains a nonzero
   exit. A testing reviewer decides whether that is a gap in the
   tests, a fault that changes no behavior, or a question for the maintainer.
3. `invalid` means the fault says nothing about the tests: it changed a test
   path, didn't apply, or broke the build so no test result came back.
4. `inconclusive` means wfctl couldn't tell. For example, the run passed its
   time limit, the report couldn't be read, wfctl was stopped before the fault
   finished, or every test passed but the run exited nonzero, as it does when a
   coverage threshold or a session teardown fails.

A failing baseline makes every fault in the batch `inconclusive`, because a
fault can't be judged against tests that already fail. A baseline whose tests
all pass but whose run exits nonzero counts as failing too. Its output is kept
as `baseline.log` under `faults/` in the state directory, so you can see which
tests failed. `fault run` exits 0 whatever the outcomes are. It exits 1 when it
refuses to start, or when git fails in the copy, which records every fault
still waiting as `inconclusive` with git's message.

### Running a probe

A probe is a patch that changes only paths `faults.tests` matches and changes
no source. Use one to try a new test before adding it to the worktree. Select
only the tests the probe adds, because a probe runs no baseline:

```bash
wfctl fault probe /tmp/P-readonly.patch \
  --tests tests/test_io.py::test_write_atomic_on_a_read_only_directory
```

A probe's outcome counts only its own tests, the ones whose name appears as a
whole word in a line the patch adds and in no file `faults.tests` matches in
the commit before the patch. A mention in the docs or a release note doesn't
count. For example, a probe adding `def test_read_only(tmp_path):` owns
`test_read_only` and `test_read_only[1-2]`. A test the probe didn't add may
have failed before the patch, or be an existing test the patch edited or an
added comment mentions, so it says nothing about the probe. If the report
gives the same name under more than one class or file, wfctl can't
tell which test the patch adds, so none of them counts, and the probe tells
you to give its test a name of its own. If your runner
reports a name the patch doesn't contain, such as Jest's default of the
`describe` title joined to the test's, set its JUnit reporter to report the
test's own title.

A probe is `passed`, `failed`, `invalid`, or `inconclusive`:

1. `failed` means one of its own tests failed. It is a candidate finding until
   a committed test reproduces it.
2. `passed` means its own tests passed, no other test failed, and the run
   exited 0.
3. `invalid` means one of its own tests reported an error and none failed, or
   the patch adds no line, such as one that only deletes a test.
4. `inconclusive` means none of its own tests ran, only tests it didn't add
   failed or reported errors, or the run exited nonzero with every test
   passing. An edit to an existing test reads as `inconclusive`, never
   `passed`, since that test's name is already in a test file. So does a new
   test named like one already in a test file, and the probe tells you to
   give it a name of its own.

### Reading the results

`wfctl fault list` prints every fault and probe recorded on the branch. A
record from an earlier commit names that commit and `HEAD`, so you don't read
it as a result about `HEAD`. Each record is a JSON file under `faults/` in the
state directory (`wfctl state-dir` prints it), beside the patch's bytes, the
JUnit report, and the run's output. Each fault's record names the baseline's
JUnit report too, kept in the same folder, so you can check which tests the
fault was judged against. A record also names the trunk commit its `faults`
key came from, the wfctl version, and the platform. The repository's lock file
at the recorded commit gives the dependency versions. A fault reruns from the
kept patch, with the `--tests` values its record lists:

```bash
wfctl fault run "$(wfctl state-dir)/faults/F1.patch" --tests tests/test_io.py
```

A rerun tests your current `HEAD` and reads the trunk's `faults` key again.
Compare `HEAD` with the record's `commit` first. If they differ, rerun from a
checkout of the recorded commit, or treat the rerun as a result about `HEAD`.

### Replaying a mutmut mutant

`mutmut show` prints a diff whose paths and line numbers `git apply` rejects.
Instead, run mutmut in a scratch copy of the repository, apply the mutant you
want there, and diff it:

```bash
mutmut apply wfctl.core._io.x_write_atomic__mutmut_7
git diff -- wfctl/core/_io.py > /tmp/F-m7.patch
git checkout -- wfctl/core/_io.py
```

Then run `/tmp/F-m7.patch` with `wfctl fault run` in your worktree.

### Interruptions

Only one fault run or probe runs at a time on a branch, and a second waits up
to 2 seconds before it refuses. If wfctl is stopped by Ctrl-C, SIGTERM, or
SIGHUP, it stops the test command and its children, records every fault it
reserved as `inconclusive`, and exits 130 or 143. If it is killed outright, the
next run stops the leftover test command, records the faults, and deletes the
leftover copy before it starts.

There's one exception. If the leftover command has exited but its children are
still running, wfctl can't confirm it started them. It prints a `⚠` line, leaves
them running, and keeps the copy they may be using. A later run deletes the
copy once they've all exited.

## What lands in your repo

After `install-skills` (and optionally `install-config`):

| Path | What | Committed? |
|------|------|------------|
| `.agents/skills/`, `.agents/commands/` | installed skills + `/speckit.*` command wrappers, agent-agnostic | no (gitignored) |
| `.claude/`, `.bob/`, `.github/skills/` | one assistant's native paths, only if `--agent` asked for them | no (gitignored) |
| `.specify/` | speckit runtime (scripts + templates the skills call) | no (gitignored) |
| `.wf-skills-manifest.json` | install record: wfctl version + content hash + backups | no (gitignored) |
| `specs/<branch>/` | your `spec.md` / `plan.md` / `tasks.md` | your call — see below |
| `.workmux.yaml` | worktree config, from `install-config workmux` | **yes** |
| `.github/pull_request_template.md` | PR template, from `install-config github` | **yes** |

The gitignored paths are install artifacts — regenerate them any time with
`install-skills`. Only your specs and `.workmux.yaml` are project source.

`install-skills` never touches `specs/` either way, so committing it is a
project decision: commit it and the plan is reviewable in the PR, or gitignore
it and only the implementation ships.

## Commands

| Command | Description |
|---------|-------------|
| `start` | Initialize agent session context (idempotent); `--no-auto-approve` does what `auto-approve off` does, and `--auto-approve` is refused in favor of `auto-approve on` |
| `auto-approve` | `on` moves this feature's design approval to the PR, `off` moves it back, and no argument prints the mode and which session last changed it |
| `status` | Show pipeline progress inferred from spec artifacts |
| `resume` | Re-infer step from filesystem, write `next-step.md`, print current state |
| `next` | Write next actionable step to `next-step.md` (automation shortcut) |
| `verify` | Run this repository's definition of done and record the outcome, with each command's duration. `--light` runs the `verify_light` list instead (see below) |
| `timings` | Print how long features keep a worktree open, and how long each verify command takes, across every branch, with full and light runs in separate blocks. `--since 90d` or `--since all` changes the default 30 days. It reads the event logs and git's worktree folder, and stores nothing |
| `end` | End the current session and write summary scaffold |
| `archive unsaved` | Stop a removal that would lose uncommitted edits or unmerged commits, and save the untracked files and the files and folders `save_on_remove` lists to `unsaved/` in the state dir |
| `store specs` | Commit this branch's spec dir in its spec store, merge the remote's changes, and push. A spec dir inside the worktree is copied to the main checkout's spec dir instead; `--overwrite` replaces files that differ |
| `check specs` | List every spec dir in the spec store that is not stored; exits 1 when one has no worktree left |
| `check security-findings` | Say whether the trunk's `wfctl.json` allows security details in pushed plan files. Exits 0 only when it does, and 1 with the reason otherwise |
| `check reviews` | List each commit on this branch a review group hasn't reviewed, from the review notes, and exit 1 while there is one. The groups are the trunk's committed `wfctl.json` plus any the head's adds. `--base <branch>` names the branch the PR merges into, as the `review` job on GitHub passes it |
| `store reviews` | Send the review notes to `origin`, joining them with `origin`'s when the push is rejected, then rerun the PR's failed `review` check. wfctl sends them itself when a review completes; this is for a send that failed |
| `store state` | Commit everything that changed in the state dir except review reports, rebase onto its upstream, and push. It never sends review reports, even with [`sync_security_findings`](#review-reports-and-the-state-store-sync_security_findings) on. It runs only if you've made the state dir a Git repository whose top folder is the state dir or `$XDG_STATE_HOME/wfctl`, and leaves a state dir inside another repository alone. If `WFCTL_STATE_DIR` is set, the top folder has to be that folder. It pushes only to a branch, so an upstream that names any other ref counts as no upstream. The worktree removal hook runs the same step, so this is for a push that failed there |
| `log` | Print color-coded event timeline for the current session |
| `state-dir` | Print the active XDG state directory path (`--branch` for another's). |
| `feature-paths` | Print the active feature's `spec.md`/`plan.md`/`tasks.md` paths (used by the installed speckit scripts) |
| `corrections <rule>` | Count this branch's earlier corrections of one rule from its fix commits' trailers, before the next fix. Exits 1 with no count when the clone is shallow, has no trunk, or shares no commit with it, and 3 while commits with no trailer wait on the agent's judgment, which `--counted` gives. After a rebase it asks for that judgment again. `--name` adds an earlier name of the rule |
| `corrections --plan <PR-ID>` | Count the earlier fixes of a plan review finding's rule, from the rounds `wfctl review findings` saved, before the next fix. The count starts again after a reassessment whose `- Round:` line `plan.md` carries. Exits 1 when part of the history is missing or was changed after wfctl saved it, names each problem, and gives the count as "at least" a number. Don't read that as zero |
| `spec-root` | Show, set, or clear the directory this repo's spec dirs live under |
| `arch-root` | Show the directory this repo's architecture records live under |
| `arch context` | Print the in-force architectural contract — accepted records only (`--index` for the shorter form a session start loads) |
| `arch none` | Declare that a change draws no new architectural boundary |
| `arch accept` | Promote one or more `proposed` records to `accepted`, once you agree to them |
| `arch check` | Check that a written record is committed and will reach a reviewer |
| `arch approve-imports` | Approve what a branch adds to the import check, as a person at a terminal; the guard refuses it from an agent |
| `review start` | Start the next run of a review group, listing its reviewers and where their reports go. `--reason` says why the run started (`first`, `correction`, `changed-input`, `asked`, or `other`), and `--from-fixes N` says how many of the previous run's findings earlier fixes caused. Both are saved with the run |
| `measure` | Measure what a branch's delivery cost and how each review ran, and write the results to its spec folder (see [Measuring a delivery](#measuring-a-delivery-measure)) |
| `scope save` | Save the issue's title and body as the text this branch agreed to deliver (see [The agreed scope](#the-agreed-scope-scope)) |
| `scope check` | Compare the issue with the agreed scope, print each line that changed, and list each acceptance criterion no test plan obligation covers or that waits on the maintainer |
| `scope record` | Record what was decided about a change to the issue: `editorial`, `amended`, or `declined` |
| `review check` | Check the latest run's reports, and complete the run once every expected reviewer has reported |
| `review groups` | List the review groups in the order they run, with each one's skill and reviewers |
| `review sign-off` | Sign off on the commits no review covered, as a person at a terminal; the guard refuses it from an agent. `--group <name>` signs off on the first review group alone |
| `review authorize delivery` | Open the issue's next delivery, so every review group starts again at round 1. A person approves it, at a terminal or at Claude Code's prompt |
| `review authorize rounds` | Add review rounds for every group to the issue's open delivery, with the same approval |
| `fault run` | Run one or more patches as faults against unchanged tests in a copy of `HEAD`, and record whether the tests caught each one (see above) |
| `fault probe` | Run one patch that adds tests, with no baseline, and record what its tests did |
| `fault list` | List the branch's fault and probe records, marking any from an older commit |
| `issue` | Run the active issue tracker for a verb (`list`/`view`/`close`/`comment`/`create`/`label`/`edit`/`start`/`stop`) |
| `report-action` | Record an outward action wfctl didn't perform itself (a `git push`); lifts a matching hold |
| `report-block` | Record that your agent's own host refused an outward action before wfctl ran; holds the step |
| `ask` | Record a question the agent needs you to answer. Under auto-approve, the run holds until you reply |
| `change` | List/view/check code changes — GitHub PRs, Gerrit patchsets — via the tracker's `changes` backend |
| `install-skills` | Copy the skills, commands and speckit `.specify/` runtime wfctl ships into the current project |
| `uninstall-skills` | Remove what `install-skills` installed for `--agent`, restoring anything it overwrote |
| `install-config` | Seed a standardized repo config wfctl ships into the project (`workmux`, `github`) |
| `tracker-check` | Validate a tracker config: the built-in `github` one, or a `.agents/trackers/<name>.json` |
| `hook` | Run a hook from an agent's `settings.json` or workmux's `.workmux.yaml` (`worktree-guard`, `user-prompt`, `session-restart`, `worktree-remove`); not for interactive use. `worktree-remove` is what `pre_remove` calls: it runs the checks, `store specs` and `archive unsaved`, and stops the removal when work would be lost. It then [keeps the review commits](#review-commits-kept-at-removal) the branch dropped. It runs `store state` last, and a failed push or reports that stayed on the machine there warn without stopping the removal |
| `check-body` | Check a PR description's drawings, the sections `change_sections` lists, and whether the definition of done has passed |
| `doctor` | Check the installed skills against the ones this wfctl ships |

`wfctl --version` prints the installed package version and exits. Run `wfctl
<command> --help` for every option.

## Example session

```
$ wfctl start
✓ Session started — step: analyze, next: /speckit.analyze

$ wfctl status
#436  436-manual-transaction-entry
────────────────────────────────────
brainstorm   ●
specify      ●
clarify      ●
plan         ●
tasks        ●
analyze      ○  ← current
decompose    ○
implement    ○

$ wfctl resume
↺ Resumed — step: analyze, next: /speckit.analyze (auto: true)

$ wfctl log
2026-07-15 09:12  start       branch=436-manual-transaction-entry  step=analyze
2026-07-15 11:03  resume      step=analyze  command=/speckit.analyze  auto=True

$ wfctl end
✓ Session ended. Summary written to ~/.local/state/wfctl/.../session-summary.md
```

Install skills into a project:

```
$ wfctl install-skills
✓ Installed from wfctl 0.16.0
  base  33 skills · 27 commands · 8 runtime

Installed to .agents/ — skills and commands in their canonical, agent-agnostic
form. If your agent needs its own native paths:
  claude   wfctl install-skills --agent claude
  bob      wfctl install-skills --agent bob
  copilot  wfctl install-skills --agent copilot

$ wfctl install-skills --agent claude
✓ Installed from wfctl 0.16.0
  base    33 skills · 27 commands · 8 runtime
  claude  10 skills · 20 commands
```

## Measuring a delivery (`measure`)

`wfctl measure` reports what a branch's delivery cost and how each review ran:
tokens, agent time, agent effort, time spent waiting on a person, and each
review run's reason, findings, and cost. Agent time runs from each prompt to
the agent's last call before the next one. Agent effort adds the time each
subagent spent working, so it's larger than agent time when subagents run
side by side or inside a coordinator's turn. It's a lower bound, since the
records start a subagent's time at its first reply, and the wait before
that reply isn't counted. It reads the agent's session logs, the branch's
event log and review runs, and git, and makes no model call. It writes three
files to the branch's spec folder:

1. `measurement-records.jsonl` keeps every record it has read. Agent logs get
   deleted, so a later run adds to this file and drops nothing it read. The
   review passes and the open range of a branch that was never labelled are
   worked out from the other records, so each run rebuilds them.
2. `measurement.json` is the summary, computed from the records file alone.
3. `measurement.md` is the report, in three parts: why each review ran, what it
   found, and what it cost.

None of the three holds a message, a command line, a path, or a credential,
since they're stored with the specs. The one typed text they keep is the
`--reason` you gave `wfctl review authorize`, so don't put anything private in it. A figure no source records, such as
active effort, reads `unavailable` with its reason instead of 0.

You can run it on any branch, and it reads the agent's logs from
`~/.claude/projects`, or from `projects` under `CLAUDE_CONFIG_DIR` when that is
set. A branch name git wouldn't accept, such as `../x`, is refused. If the
branch's issue has never had the `measure` label, it measures the whole branch
up to now. Once the label has been added, it measures the time the label was
on, plus any range an earlier `--recover` run added. To have wfctl measure on its own,
add the `measure` label to the branch's issue.
While the label is on, `wfctl review check` (when a run completes), `wfctl
end`, and `wfctl pre-open` each collect, and print nothing unless collection
fails. A failure prints one `⚠` line and doesn't change the command's exit
code. Removing the label stops these collections, and what was already
collected stays.

Each branch has its own event log and review runs, and all of them count. If
you set `WFCTL_STATE_DIR` with an older wfctl, every branch wrote to one log at
the top of that folder. Measure still reads that log, but counts only the events
that name the branch. An older wfctl may have already measured events or review
runs that belong to another branch. If the measurement holds one, `wfctl
measure` ends with this line. `measurement.md` starts with the same line, and
`uncertain` is `true` in `measurement.json`:

```
Uncertain: it holds events or review runs that may belong to another branch.
```

If the branch was never labelled, `--recover START END` adds a range you name,
as two ISO 8601 times in UTC. On a branch you haven't measured before, that run
measures only the range. A later run with no option measures the whole branch
again, and so does a `--recover` run after one:

```
wfctl measure --recover 2026-12-10T01:00:00Z 2026-12-10T05:00:00Z
```

The report marks that interval `recovery`, so a reader can tell it from a
labelled one. A later run without the option measures the whole branch again,
and counts each model call once.

## The agreed scope (`scope`)

An issue can change while a branch is being built. `wfctl scope` keeps the text
the branch agreed to deliver, so a new requirement doesn't join the work
without anyone deciding it should. wfctl finds the change and records the
decision. It never decides whether an edit changed a requirement.

```bash
wfctl scope check
wfctl scope save --issue-text <id>
```

`scope save` writes the issue's title and body to `agreed-scope.md` in the
branch's spec folder. `/test-planning` runs it, so you rarely need to. A scope
that's already saved stays as it is. `scope check` prints the id of the issue's
text. Run it before you read the issue, and `scope save` refuses if someone
edited the issue in the meantime.

The file holds the issue word for word, and `wfctl store specs` pushes it with the
rest of the spec. If more people can read your spec store than your issues, check
the issue for private details before you save it. `scope record` also copies the
issue, into `judged-scope.md`, so check each edit before you record it.

To remove a credential that was saved:

1. Take it out of the issue.
2. Delete `judged-scope.md`. The check works without it.
3. Only if `agreed-scope.md` also holds the credential, record the edit as
   `amended`, since `editorial` keeps the old copy.
4. Replace the credential, because the spec store's history still has it.

`scope check` compares the live issue with that file and writes nothing. If the
issue changed, it prints the lines added and removed, and the id of the new
text:

```text
✗ scope: issue #42 changed since 2026-12-15
    + - [ ] Export the report as CSV.
  issue text: 7c1e0f5b2a94d8836e1f4c07b95a2d6e8f03b1c4
  settle it: resolving-engineering-findings, references/agreed-scope.md
```

| Exit | Meaning |
| --- | --- |
| 0 | The issue matches, or someone already settled the change |
| 1 | The issue changed, and nobody has settled it |
| 2 | Nothing is saved, there's nothing to compare, or wfctl can't tell |

Record each decision with the id the check printed:

```bash
wfctl scope record editorial --issue-text <id> --reason "fixed a typo in the goal"
wfctl scope record amended --issue-text <id> --reason "the export is needed now" --by <name> --where "<place>"
wfctl scope record declined --issue-text <id> --reason "the export gets its own issue" --by <name> --where "<place>"
```

1. `editorial` is an edit that changes no requirement. The agent records it
   without asking.
2. `amended` takes the whole issue text into the branch's scope. The maintainer
   decides it, even under auto-approve.
3. `declined` leaves the scope as it was. The maintainer decides this one too.

If the issue changed again after you read it, `scope record` refuses the old id,
so run the check again. `--by` and `--where` say who decided and where they said
it. wfctl can't verify either one, so `wfctl check-body` asks the PR body for
the reason behind each decision, where a reviewer can disagree.

Once a scope is saved, `wfctl resume` and `wfctl status --session` also report a
change nobody has settled. `wfctl pre-open` lists that change before the PR
opens, and it lists a branch that never saved a scope.

## Installing skills

The skills ship inside wfctl, so an install copies from the wheel and needs no
network. Upgrade wfctl, rerun to update.

Installation is layered. The **base layer** always installs: skills and command
wrappers in their canonical, agent-agnostic form under `.agents/`, plus the
speckit `.specify/` runtime. `--agent` adds one assistant's native paths on top
— it never replaces the base.

| `--agent` | Adds on top of `.agents/` |
|-----------|---------------------------|
| *(omitted)* / `none` | nothing — the base layer only |
| `claude` | command wrappers → `.claude/commands/`, plus `.claude/skills/` for the skills `install-skills` names as natively discoverable. A wrapper whose skill is mirrored is skipped here — both would claim one `/name` — so this layer installs fewer commands than the base one |
| `bob` | skills → `.bob/skills/`. No command wrappers: Bob Shell reads no command directory itself. When it starts, it copies the base layer's `.agents/commands/` wrappers into its skills folder and skips any name that already has a skill |
| `copilot` | skills → `.github/skills/` (Copilot CLI reads these directly — no transform, the files are already `SKILL.md`) |
| `codex` | one rules file → `.codex/rules/wfctl.rules`, which makes Codex ask you before the agent turns auto-approve on. Codex reads its skills from `.agents/` and `AGENTS.md`, and loads `.codex/rules/` only in a project you've trusted and only when Codex starts, so the install says to trust the project and restart Codex |

Every layer owns a unique root, so two assistants can coexist in one repo
without their bookkeeping colliding.

> **Breaking change in 0.12.0.** `--agent` used to default to `claude`, so every
> repo got `.claude/` shims whether or not Claude was in use. Bare
> `install-skills` now writes `.agents/` only; pass `--agent claude` for the old
> behavior. `uninstall-skills --agent` follows it, defaulting to `base` rather
> than `claude`. Existing repos upgrade silently — no prompt, no backups — and
> nothing needs to be run by hand.

**Installing from somewhere else:** `--from <path>` takes the skills from a
bundle root you name rather than from the wheel that is running — a branch, a
checked-out PR, or another worktree. Either a checkout (it finds the `wfctl/`
inside) or the bundle root itself works:

```
$ wfctl install-skills --from ../116-pr
✓ Installed from ../116-pr

$ wfctl doctor
✓ base: skills current (from /home/u/wt/116-pr/wfctl)
```

**Those two lines name the same source and do not match, on purpose.** The
install echoes the path you typed, because it is read beside the command you
just ran. Everything afterwards prints the recorded one, which is resolved —
absolute, so it means the same thing from any directory, and carrying the
`wfctl/` that `--from ../116-pr` found *inside* the checkout. Expect both
differences when matching `doctor` against what you typed.

The path is recorded, so `doctor` afterwards measures that layer against *that*
tree instead of against the wheel — without it, editing a skill and reinstalling
reported drift on every run. `--from` is one-shot: a later bare install replaces
the source with the wheel and says so before it copies.

**Overwrite safety:** if `install-skills` would overwrite a file it didn't
install itself — e.g. hand-authored speckit commands already in the
project — it lists them and asks for confirmation first. Pass `--yes`/`-y`
to skip the prompt (for scripts/CI). Whatever gets overwritten is backed up,
and:

```
$ wfctl uninstall-skills --agent claude
✓ Removed 30 item(s), restored 1 pre-existing file(s) for layer 'claude'
```

removes that layer and restores anything it overwrote to its original content.
Files installed fresh (nothing to restore) are just deleted. **Only the named
layer is touched** — uninstalling `claude` leaves `.agents/` intact, because the
base layer owns it. `--agent` defaults to `base`, mirroring `install-skills`, so
a bare install and a bare uninstall round-trip. State lives in
`.wf-skills-manifest.json` and `.wf-skills-backup/` at the repo root — both are
cleaned up once nothing references them. The exception is a path backed up while
an earlier backup of it is still on disk. The earlier copy is kept, and the new
one is stored beside it under the next free number, such as
`software-design-decisions.2`. Uninstall restores the new copy. No record names
the earlier one, so it stays in `.wf-skills-backup/` until someone removes it.

`wfctl doctor` is the single "am I current?" check — it reports the wfctl tool
and the installed skills (the hash on record vs the bundle this wfctl ships).
Colour-coded: **green ✓** current, **cyan ⬆** upgrade available, **yellow ⚠**
warning, **red ✗** error, **dim ℹ** named but not a finding — a path wfctl
cannot show is its own, or a layer it will not install for you, so neither
reaches the exit code.

```
$ wfctl doctor
⬆ wfctl 0.14.0 → 0.15.0 available
    upgrade: uv tool install --upgrade git+https://github.com/aamarin/wfctl.git
⬆ claude: skills stale — installed by wfctl 0.14.0, running 0.15.0
    update: wfctl install-skills
```

The tool half asks **two** questions, because the version string alone cannot
answer the one that matters. A newer release tag gets the upgrade line above.
Separately, if your build is behind the tip of the branch it was installed from
— the ordinary case, since the install above tracks the default branch — you get:

```
✓ wfctl 0.15.0 — latest release
⬆ build behind main — d8688f6 → 271bb2c
    bundled skills are from this build too
    reinstall: uv tool install --force git+https://github.com/aamarin/wfctl.git
```

Without that second question a build could sit several merges behind and still
report `✓ latest`, since the version in `pyproject.toml` only changes at release
time. It matters more since skills became part of the package: stale build,
stale skills, and the skills check cannot see it because a bundle always matches
itself.

The build's commit comes from the install metadata Python already records, so
this costs no extra network call and nothing needs stamping at build time.
Installs that cannot drift are left alone — a pinned tag, an editable checkout,
or an install from a package index. Every printed command names the repository
you installed from, so a fork is never told to reinstall from upstream.

`install-skills` records the wfctl version, a hash of the whole bundle, and the
source it installed from, which is what makes staleness detectable without a
network call. Seven verdicts per layer. Against the running wheel: current;
stale across versions, as above; **stale at the same version** — `⬆ claude:
bundled skills changed since install`, which is what an editable checkout with
edited skills looks like; and, for a record written before hashing existed, `⚠
claude: installed before content hashing`, which warns without failing since the
layer may well be current. Against a source named with `--from` (above): current,
`✓ base: skills current (from /home/u/wt/116-pr/wfctl)`; changed, `⬆ base:
source changed since install`, whose printed remedy carries the same `--from` so
the repair does not silently swap the source out; and unreadable, `⚠ base:
installed from … — source is gone, can't check`, which warns rather than fails
because a checkout moved or deleted is not a defect in this repo. Each names the
recorded path, resolved — never the one typed at install. Only the tool check needs the
network, and it degrades to a single `⚠` line naming whichever comparison could
not run — `⚠ wfctl 0.15.0 — couldn't check releases or branch (offline?)` —
without weakening the skills verdict. A check that could not run always says so;
silence would be indistinguishable from a pass.

Exits non-zero when an upgrade is available or a layer is stale — so `wfctl
doctor` doubles as a freshness gate in scripts, and the `start-session` skill
runs it so you see freshness every session.

If your PR template is one an older wfctl release shipped and you haven't edited
it, `doctor` adds a `ℹ` note saying a newer one exists, with the command that
replaces it. An edited template is yours, so `doctor` says nothing about it.

## Seeding project config (`install-config`)

`install-config` drops a standardized config file into your repo, from the same
bundle `install-skills` reads. Unlike `install-skills` — a managed mirror it
keeps in sync — this is **seed-once**: the file becomes yours, committed and
owned. No manifest, no drift-check, no uninstall.

```
$ wfctl install-config workmux
✓ Seeded workmux config (1 file(s)) from wfctl 0.15.0
```

`workmux` seeds a repo-agnostic [`.workmux.yaml`](../wfctl/agents/configs/workmux/.workmux.yaml)
starter (worktrees under `wt/`, session mode, agent + term windows, and a
`post_create` that installs wfctl and tells the tracker work began;
project-specific port/env hooks ship commented). It carries no branch-name
guard, since workmux has no hook that runs before creation; `wfctl start`
refuses a session in a worktree whose branch names no open issue instead.
For `workmux` it also idempotently gitignores the directory that
config's `worktree_dir` names — carried across a re-seed rather than reset, and
reported rather than guessed at when the key names somewhere git cannot ignore —
and sets the config's `agent:` to the resolved agent — `--agent` if given, else the
sole agent `install-skills` recorded. If the repo installed no agent layer, or
several, the key is left commented out rather than guessed: `.workmux.yaml` is
committed, so naming one would push a per-developer preference into everyone's
checkout. workmux then resolves `<agent>` from `~/.config/workmux/config.yaml`.

It refuses to overwrite an existing file unless you pass `--force` (the file is
git-tracked, so git is your undo):

```
$ wfctl install-config workmux
✗ Would overwrite existing file(s): .workmux.yaml. Pass --force to overwrite (git is your undo).
```

The seeded `post_create` hook reinstalls skills into each new worktree, and names
no agent for the same reason the `agent:` key does not — it reads
**`WFCTL_AGENT`** from your environment instead. Set it once, in your shell
profile:

```bash
export WFCTL_AGENT=claude
```

Unset is a legitimate state: the worktree gets the agent-agnostic `.agents/`
layer only, which every agent reads. It is also the state a worktree comes up in
when you never set the variable, so `wfctl doctor` names it — dim, not a finding,
and the exit code stays 0.

(**workmux** runs each branch as an isolated git worktree + tmux session, so
agents work in parallel without stepping on each other. The seeded config makes
new worktrees come up ready.)

**`WFCTL_AGENT` also tells wfctl which *conversation* is running.** `wfctl
start` records a session id, and every later gate compares the caller's id
against it, so a second conversation on the same branch is told the truth
instead of reading a session as open forever. wfctl can't derive the id itself,
so it reads the variable the agent's host exports. The variable is looked up
from `WFCTL_AGENT` in a table in wfctl's code
(["Session identity from the named agent"](architecture/session-identity-from-named-agent.md)).
Today the table covers `claude`. With `WFCTL_AGENT=claude` set, there is nothing
else to configure.

**`WFCTL_SESSION_ID`** overrides that lookup. Use it for an agent the table
doesn't cover yet, mapping whatever that host exports:

```bash
# ~/.zshrc
export WFCTL_SESSION_ID="$YOUR_HOST_SESSION_VARIABLE"
```

`wfctl start --session-id` overrides both, but only `start` takes the flag.
`resume`, `end` and the orchestrate gate read the id from the environment. So if
the flag differs from the id the environment gives, `start` refuses it and
records nothing, since those commands would then refuse your own conversation.
In a terminal where the environment gives no id, `start` records the flag as
typed.

With no id from any of the three, every gate answers exactly as it did before
this existed. If your host's own variable turns out to rotate more often than a
conversation actually does, you will see it as repeated takeovers inside one
sitting. The fix is overriding `WFCTL_SESSION_ID` and reporting the host, not a
change to how wfctl compares ids.

`github` seeds [`.github/pull_request_template.md`](../wfctl/agents/configs/github/.github/pull_request_template.md):
a summary that reads on its own, then issue links, implementation rationale and
what was actually verified. A config source keeps its own directory structure, so
this one lands inside the `.github/` your repo already has — the workflows beside
it are untouched, and only a template already at that path is a conflict.

## The cross-worktree guard (`hook worktree-guard`)

A worktree exists so one branch's work has one isolated home, with its own
environment, skills and agent. An agent reaching into a sibling worktree puts
changes somewhere its own checks never run — and `Bash` is where it gets
through, because a path inside a command string is just a string, so the
working-directory scoping on `Edit` and `Write` does not apply to it.

`wfctl hook worktree-guard` is a `PreToolUse` hook that refuses those calls.
Three verbs, three answers:

| | | |
|---|---|---|
| create | `workmux add`, `git worktree list` | allowed |
| read | `cat`, `head`, `grep`, `ls`, `diff`, `git -C <other> log\|show\|diff\|status` | allowed |
| mutate | `sed -i`, `tee`, `rm`, an editor — or *running* anything there: `uv run`, `pytest`, `make` | refused |

Reading a sibling is ordinary review work and cannot cause the failure, so it
stays allowed. Executing is not reading: `uv run pytest` over there writes a
`.venv`, builds the package, and reports on a branch this session is not on.

A path is judged where it lands as well as how it's written. For example,
`<this worktree>/../<sibling>/src` counts as a write to the sibling, and
`<this worktree>/..` counts as a write to the directory that holds every
worktree.

The same hook also makes the review and record refusals. It refuses opening
or merging a PR while a review group has commits it hasn't reviewed, which
[Review groups](#review-groups-review) describes. It also refuses while the
branch changes a level-2 record whose status is anything other than
`accepted`, `rejected`, `superseded`, or `retired`, such as `proposed`, which
[the record lifecycle](#the-record-lifecycle-arch-none-arch-accept-arch-check)
describes. And it refuses when any level-2 record the branch changes
contradicts a design exception in the branch's own spec folder, such as an
`arch none` answer saying no boundary moved. A sub-issue that falls back to
its epic's spec folder skips this check, since the epic's answer still holds
for its other sub-issues.

### The spec root and the state root

Every feature worktree writes its spec, plan, and reviews under the spec root,
because `wfctl feature-paths` tells it to. When the spec root is a worktree of
its own, such as a `specs-trunk` checkout beside the project, the guard would
refuse those writes like writes to any other worktree. That's why the guard
allows writes anywhere under the spec root that `feature-paths` resolves,
other features' folders included.

The state root is the directory holding each branch's state dir, the one
`wfctl state-dir` prints. It's `$XDG_STATE_HOME/wfctl/<project>`, or
`$WFCTL_STATE_DIR/<project>` when that's set. It normally sits outside every worktree and
needs no exception. When `XDG_STATE_HOME` points inside a checkout, the guard
allows writes to it for the same reason. The exception covers the whole
project, because a worktree handoff writes into the child branch's state dir
before that branch exists.

A spec root or state root gets no exception when it's the main checkout,
contains another worktree, or is a relative path. The first two would open
other worktrees to writes, and where a relative path lands depends on the
directory a command runs from.

The exception covers writing files, not running commands. A command gets it
only when every part of it is one of these:

1. A write with `mkdir`, `touch`, `cp`, `mv`, `rm`, or `tee`, or with `echo`,
   `cat`, or `printf` and a redirect, where every path lands in either root,
   this worktree, or no worktree.
2. A read the guard already allows, such as `cat`, `grep`, or `git -C <path>
   log`.
3. A commit into the spec root, as described below.

Any other command is judged as if neither root had an exception. For example,
`bash <spec root>/x.sh` is refused, and so is `uv run pytest > <spec
root>/out.txt`, because neither `bash` nor `uv` is on the list.

A `cd` into a spec root that a worktree owns is refused. If the guard allowed
it, the session would be standing in the spec root, and the guard would then
treat the spec root as the session's own worktree. A spec root outside every
worktree has no owner, so a `cd` there is allowed.

A feature session can commit its specs onto the spec root's own branch, but
never onto the main checkout's branch or another feature's. Git picks the
branch from files inside the spec root, so the command text doesn't show where
a commit lands. That's why the guard asks git before it allows a commit.

A commit is allowed when the spec root is a repository of its own, or a
worktree on a branch no other worktree has checked out, such as `specs-trunk`.
When the spec root is a plain `<main>/specs` folder, a commit there would land
on the main checkout's branch. As a result, the guard refuses it, and the
refusal explains why.

The commit has to be written as `git -C <path> add <file>` or `git -C <path>
commit -m '…'`, with nothing beside it but reads. A write in the same command
could change where git commits after the guard has asked, so run the writes
first, as a command of their own. Every other git write, such as `reset`, gets
no exception. A push or a rebase there runs only after the user approves it, as
described below.

The `-C` path can be the spec root itself, or a feature's own folder inside
it, such as `<spec root>/129`, which is the path `feature-paths` prints. For a
folder, the guard asks git for the folder's top level and allows the commit
only when that's the spec root. As a result, a folder that is a repository of
its own is still refused.

A feature session can also sync the spec root with `origin`, but only after
the user approves each command at Claude Code's prompt. The guard returns an
`ask` instead of a refusal when the command is one plain `git -C <path>`
command with nothing beside it, in one of these forms:

1. `push`, optionally with `origin`. A force push asks only as
   `--force-with-lease --force-if-includes` together, since a lease alone
   checks against a ref that any `git fetch` moves.
2. `pull`, optionally with `origin`, `--rebase`, or `--ff-only`.
3. `fetch`, optionally with `origin` or `--prune`.
4. `rebase` on its own, which uses the branch's configured upstream, or onto
   the spec root's own branch on `origin`, such as `origin/specs-trunk`, or
   `rebase --continue`, `--abort`, or `--skip`. A rebase onto any other branch
   would bring its history into the store, where a force push would then
   publish it.

Every feature shares the spec root's branch, so the guard refuses every other
git command there, such as `reset --hard`, `stash`, or `worktree remove`, and
the refusal lists the four forms. The folder has to pass the same test as a
commit, so a push from a plain `<main>/specs` folder is still refused.

The guard asks only in Claude Code's default, accept-edits, or plan mode. In
auto mode, Claude Code ran a command matching an `ask` rule with no prompt, so
the guard refuses there, and in Bob Shell, which can't ask. The refusal says
which mode would ask, or to run the command in your own terminal. ["The worktree
guard asks before git commands in the spec
root"](architecture/guard-asks-in-spec-root.md) lists every form the guard asks
for and every form it keeps refusing.

The guard doesn't check commits into a spec repository that sits outside every
worktree. No worktree owns that path, so the command never reaches the commit
check. If that repository's `.git` file is rewritten to point at the main
checkout's repository, a commit there lands on the main checkout's branch.
Checking the commit alone wouldn't prevent this, because rewriting the `.git`
file is itself a plain write to a directory no worktree owns, and the guard
never refuses that either.

A command the guard can't read with certainty gets no exception. That covers
four cases:

1. A relative path that climbs with `..`, since where it lands depends on the
   directory the command runs from.
2. A `$`, a backtick, or a backslash outside single quotes, or a glob, a brace,
   a parenthesis, a `~`, or a `#` outside any quotes, since the shell rewrites
   or skips those before the path reaches the filesystem.
3. A here-document with an unquoted delimiter. Quote it, as in `<<'EOF'`.
4. A path naming a `.git`, in any letter case, since a `.git` inside the spec
   root decides where every later git command there commits.

Paths are judged after symlinks are resolved, so a path that climbs out of
either root with `..` or through an existing symlink is judged as if the root
had no exception. A symlink created earlier in the same command isn't seen,
because it doesn't exist yet when the guard checks.

`wfctl install-skills --agent claude` wires it up. The guard's half of what
lands in `.claude/settings.json` — the merge mode below lists the rest:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "wfctl hook worktree-guard" }]
      }
    ]
  },
  "permissions": { "deny": ["Bash(cd:*)"] }
}
```

A refusal exits 2, which blocks the call *and* hands the reason to the agent, so
it hands off instead of retrying the same thing a different way:

```
Refused: /…/wt/105-mypy-cold-venv/wfctl/ is in another worktree (/…/wt/105-mypy-cold-venv),
and `uv` is not a read command.
This session is in /…/wt/129-cross-worktree-guard. Reading across worktrees is fine — cat,
grep, diff, `git -C <path> log`. Mutating or running there is not: it puts work on a branch
this session's own checks never run on.
Hand off instead: workmux send 105-mypy-cold-venv "…" — or ask the user, if that worktree
has no session.
```

It is a heuristic and says so. It reads the command as text, so a relative path
(`../105-mypy-cold-venv/…`), a path built in a variable, or a script that `cd`s
elsewhere all pass unseen — resolving those means parsing shell. `cd` itself is
not an allowlisted verb, so the `Bash(cd:*)` denial above closes most of the
remainder — which is why the install seeds both, not just the hook. Nothing
fires unless a path in the command belongs to a worktree that already exists,
so `git worktree add` to a fresh path outside every one of them is invisible
too. Worktrees outside `wt/` are *not* a gap: the roots come from
`git worktree list`. See `wfctl/guard/_guard.py` for the full list of what it
cannot catch.

Not seeded by `install-config`, which is seed-once and would refuse a
`settings.json` the project already owns — its `--force` would take the project's
own permissions with it. The merge mode described below is what installs these,
one entry at a time, leaving every other byte of the file alone.

**The deny rule is yours to remove.** `cd` is an ordinary command, and blocking it
wholesale catches the case the guard cannot see by also catching harmless ones. If
you take it out, the next `install-skills` stops rather than putting it back,
because a bare string in a permissions list cannot say whether you or wfctl wrote
it. `doctor` says so too and leaves your exit code alone — though only for a rule
wfctl added: one you wrote yourself is recorded as yours, and wfctl does not
report on entries it has disclaimed. The refusal names both
ways forward: restore the rule, or `--force` to take wfctl's version. Nothing
records a standing "we don't want this" yet; #313 is where that goes.

## The merge install mode

`install-skills --agent claude` adds four entries to `.claude/settings.json` and
edits nothing else in it. Three are hooks:

| Event | Command | What it does |
|---|---|---|
| `UserPromptSubmit` | `wfctl hook user-prompt` | prints the `digest.md` of each skill the manifest records as installed, so a skill loaded at session start is re-anchored on later turns instead of decaying as the context fills |
| `Stop` | `wfctl hook session-restart` | once the context window reaches `WFCTL_RESTART_THRESHOLD` tokens, types `/end-session restart` into the pane, then `/clear` and `/start-session` after that turn has recorded its stop — so a full session hands off before it is cleared. Doesn't start the restart in a conversation that has no wfctl session open on the branch, since `wfctl end` would refuse it there. It says to run `/start-session` instead, which lets the restart go ahead. If another conversation takes the branch over after the hook typed `/end-session restart`, the notice says to run `/start-session` before `/end-session restart`. Holds the restart entirely while this session still has subagents out, so a fan-out's findings reach the handoff rather than the clear. Says so in the pane when it holds, when it finds no workmux pane, or when a `/clear` does not take — once per hold, and again whenever the set of outstanding subagents grows, so a second fan-out carries its own copy |
| `PreToolUse`, matched on `Bash` | `wfctl hook worktree-guard` | refuses a shell command that would mutate or run something in a sibling worktree |

The fourth is not a hook: `Bash(cd:*)` in `permissions.deny`, the guard's blunt
companion described above.

That one entry is the only thing wfctl installs anywhere that cannot say whose it
is. Every managed hook's command starts `wfctl hook `, so a person reading their
own JSON can see which rows are not theirs and `uninstall-skills` finds them by
that prefix. A deny rule is matched by exact text, so decorating it changes what
it denies. Ownership for it lives in `.wf-skills-manifest.json` instead — wfctl
records, at the install that first writes it, whether it added the rule or found
it already there, and removes it on the way out only if that record says it was
wfctl's and the text still matches. A missing record reads as "not wfctl's",
which costs a leftover entry rather than one of yours.

The `PreToolUse` entry is also the first whose group carries a `matcher`, so an
install over a hand-wired guard corrects the scope as well as the command. A
group is what a matcher applies to, so how that happens depends on who else is in
it: wfctl's hook alone in a group has the group's matcher corrected and keeps its
position, while one sharing a group with your own hook moves out into a group of
its own — correcting it in place would re-scope yours, and uninstall would not
put that back, because it owns entries rather than matchers.

The `Stop` entry warns and never blocks. The finding rides
`hookSpecificOutput.additionalContext`, which lands in the next turn's context
and so reaches the agent that wrote the reply — in time to shape the next one,
which is the only moment anything can act on it. It rode `systemMessage` as well
until #298: that key had reached nobody when this was written, and once the
harness wired it up the reader got the same report twice per firing. It
carries `|| true` because a non-zero exit on that event tells the agent to keep
going rather than stopping, so an older `wfctl` on `PATH` would loop at the end
of every turn instead of printing once. The same rules over a PR description are
`wfctl check-body <file>`, which is a command rather than a hook because a
description is a file on disk before `gh pr create` reads it. It reads one more
thing while it has the branch in front of it: whether a `wfctl verify` record
covers this tree. That one is there because opening a change is the one road
every change takes, and `verify`
was otherwise reached only by the spec pipeline — so a bug fix that skipped the
pipeline was certified by nothing (#236). Hand it a path *outside* the
repository: a description written into the worktree is an untracked file, and
the tree it describes stops being clean by its existing.

Your own permissions, hooks and settings are left alone, and `uninstall-skills`
removes just wfctl's own entries.

If the settings file already exists, `install-skills` asks before it changes it.
It lists every change, one line each with the reason under it, and asks once per
file. The default is no. `--yes` doesn't answer this question, since an agent
passes `--yes` itself. With no terminal attached, such as from `post_create` or
an agent's shell, install leaves the file as it is and prints the command to run
in your own terminal:

```
⚠ .claude/settings.json left unchanged: 3 changes need your yes.
  Run in your terminal: wfctl install-skills --agent claude
```

If the file doesn't exist yet, install creates it without asking and prints the
same list, so a new worktree still gets the guard.

`doctor` lists each change the next install would ask about, such as a hook that
went missing or fell behind, or a rule wfctl no longer ships. These are warnings
that leave the exit code alone, because only you can apply them. A missing
`Bash(cd:*)` with a receipt is a warning too, because removing it is a decision a
repo is entitled to make and a red build is no way to argue with one. The write
is where that decision is met instead: `install-skills` refuses rather than
re-asserting a rule the repo has changed, and `--force` is how you tell it to.

The first install that adds an entry reflows the file (key order, array layout
and indent width are lost to the JSON round-trip; the trailing newline, the file
mode and any non-ASCII survive). Later installs leave it closed.

The file is deliberately not gitignored — committing it is what shares the hook
with everyone who clones. That is also why the hook reads the manifest rather
than the skills directory: a directory nobody installed can ride along in a
clone, and it must not be able to put text into your context.

## Issue trackers

`wfctl issue <verb>` runs your project's issue tracker through a small backend,
so skills can reconcile work against real issues without knowing which tracker
you use:

```
wfctl issue list
wfctl issue view 71
wfctl issue close 71 --comment "Done in abc123"
wfctl issue start                      # the branch's issue; work has begun
```

Verbs: `list`, `view`, `search`, `close`, `comment`, `create`, `label`, `edit`,
`labels`, `label-events`, `start`, `stop`.

**wfctl refuses a tracker write only when it carries `--security`.** `comment`,
`create`, `label`, `edit` and `close` run when you run them; whether they *may*
run is your coding agent's permission layer to decide, and it decides before
wfctl starts. The exception is a security finding: `create`, `comment`, and
`edit` with `--security` exit 1 without calling the tracker unless the trunk's
`wfctl.json` sets `"file_security_findings": true`. What wfctl does
is record each one that succeeded, as `issue-comment`, `issue-create`,
`issue-label`, `issue-edit` or `issue-close` — see [Outward actions](#outward-actions-report-action-report-block).

To turn the setting on or off, run `wfctl install-skills --security-findings
on` or `off`, which writes the key into this repository's `wfctl.json` and
changes no other line. If you run `install-skills` at a terminal without the
flag, and without `--yes`, it asks "File security findings in this
repository's tracker?" once, defaulting to no, and writes either answer so it
doesn't ask again. Say yes only if the tracker is private. The answer is
written only once the install goes ahead, so answering no at `Proceed?` leaves
`wfctl.json` unchanged. The setting takes effect once the change merges to the
trunk, since wfctl reads the trunk's copy, not the branch's.

`edit <id>` takes `--title`, `--body`, or both, and calls the backend once per
field, title first. Each call that succeeds is recorded as its own `issue-edit`.
If the body write fails after the title landed, wfctl prints `✗ title changed,
body write failed`. If the title write fails, the body isn't sent, and wfctl
prints `✗ title write failed, body was not sent`. The id is never taken from the
branch. If the backend's `edit` template leaves out `{id}`, `{field}`, or
`{value}`, wfctl prints the invalid-config warning and sends nothing, since a
template without `{field}` would write the body over the title.

`search "<words>"` lists open and closed issues in this repository that match
the words, one per line, and `--limit` sets how many it asks for (10 by
default). Its last line says what happened: `matches`, `none`, or
`incomplete` when the list may be cut off. When the search couldn't run, the
last line names why (`no-tracker`, `unsupported`, `bad-config`, `failed`, or
`timeout`) and the command exits 1, so a search that didn't run never reads as
`none`.

`labels` lists one issue's labels, one per line. A backend that cannot produce
the list leaves the verb out.

`label-events` prints each time one label was added to or removed from an
issue, oldest first: `labeled` or `unlabeled`, a tab, and the time, such as
`2026-12-10T01:31:55Z`. `wfctl measure`
uses it to find when the `measure` label was on. A backend that doesn't record
label history leaves the verb out, and wfctl then measures a branch only when
you run `wfctl measure` yourself.

`start` and `stop` report an event rather than a value — worktree creation and
removal call them, and a backend with a board moves a column while one without
declines the verb. Both default to the issue key on the current branch. The
backend is
chosen at install time (`install-skills --tracker <name>`), and each backend is a
map of verb → command.

**GitHub is built into wfctl.** wfctl runs its config and scripts from its own
package, so a fix to a GitHub verb reaches your repository when you upgrade
wfctl, with no install step. A repo's first interactive `install-skills` offers
to use it, and declining (or any non-interactive run — piped, CI, `--yes`)
leaves the repo without a tracker until you pass `--tracker`. Declining is
remembered, so the question is asked once and not on every upgrade. Once a repo
has a tracker, later installs leave the choice alone. `--tracker none` clears the
choice entirely, which also re-opens the question on the next interactive
install.

Any other backend is defined by `.agents/trackers/<name>.json`, which you write
with `/scaffold-tracker`. It's your file, so no install copies, refreshes, or
deletes it. A verb can name a script beside the config as
`{backend_dir}/<script>`, and wfctl fills in that folder's path. Don't name a
custom backend `github`, since that name always runs the built-in one.

Older releases copied the GitHub backend into `.agents/trackers/`. The first
install after upgrading removes the copies it recorded. If you edited one, it's
moved to `.wf-skills-backup/` first, and `uninstall-skills` restores it. A
`.agents/trackers/github.json` that wfctl didn't record is left alone, and
`doctor` reports that it isn't used.

If the project board has no column with the name a verb sets, such as
"In Progress", `wfctl issue start` and `stop` print a `⚠` line naming the board
and the column the issue stays in, and the worktree still comes up. GitHub's
board write also needs a token carrying the `project` scope, which
`gh auth login` does not grant by default: `gh auth refresh -s project`.
For anything else — a private
Jira/Linear CLI — author a config with the `scaffold-tracker` skill and validate
it with `wfctl tracker-check <name>`. Non-numeric issue keys (e.g. `PROJ-123`)
are supported via the config's `key_pattern`, which also drives how wfctl maps a
branch to its `specs/` folder.

## Outward actions (`report-action`, `report-block`)

wfctl does not decide whether an action that reaches outside the repo may run —
a push, a comment, a new or closed issue. **Your coding agent's permission layer
does.** It can refuse a `Bash` call before wfctl's process ever starts, and that
refusal leaves no exit code, no stderr, nothing for wfctl to see.

What wfctl keeps is the record, because the agent's host keeps none that outlives
the conversation. `wfctl issue` records its own writes. The two verbs below are
for the two facts it cannot observe.

`wfctl report-action <action>` records an action this run took that no wfctl verb
performs — `git push` is the standing example:

```bash
wfctl report-action push
```

`wfctl report-block <action> --reason "..."` records that your agent's host
refused an action. Filing a block holds the current pipeline step open, so the
next `wfctl status` reads it as still in progress rather than silently done:

```bash
wfctl report-block issue-comment --reason "org policy blocks bot comments on this repo"
```

**Taking the action lifts its own hold.** For each action, the most recent record
decides. A retry that succeeds through `wfctl issue comment` records
`issue-comment` and lifts the block above with nothing else typed; a person who
took the action outside wfctl runs `wfctl report-action issue-comment`, which says
which hold it lifted. Name tracker writes `issue-<verb>` so the two sides match.

There's no spelling of `report-block` that records success, and none of
`report-action` that records a refusal.

Merging, force-pushing, closing an issue and deleting a branch or worktree are
never taken by wfctl on its own, and no setting changes that.

## Code changes (`wfctl change`)

`wfctl change` runs through a parallel `changes` section of the tracker config,
so PRs/patchsets go through one abstraction regardless of forge:

```
wfctl change list          # your open PRs / patchsets
wfctl change view 128      # one change
wfctl change check 128     # which required fields the change is still missing
```

```json
"changes": {
  "list": ["gh", "pr", "list", "--state", "open", "--author", "{me}"],
  "view": ["gh", "pr", "view", "{id}"]
}
```

`check` is wfctl's own verb rather than one the backend implements — it composes
the backend's own `fields` read with a comparison wfctl owns. What's required is
a `change_check` list beside `verify` in `wfctl.json`:

```json
{ "verify": [ "…" ], "change_check": ["assignees"] }
```

Leave the key out to inherit from the issue alone. Field names are the
*backend's* spelling, exactly as its `fields` verb reports them (`assignees`,
not `assignee`) — a name the backend never reports is a finding rather than
silence, so a typo shows up on the first run instead of never. Both verbs
degrade gracefully (exit 0) when no backend is configured or the active one
doesn't implement it.

`change_sections` sits beside `change_check` and lists the headings every PR
body has to answer. `wfctl check-body` reports a listed section that is missing,
empty, N/A or None, or a bare yes or no with no reason, however it is marked up:

```json
{ "change_check": ["assignees"], "change_sections": ["Needs a spec?"] }
```

wfctl names no section itself, so a repo that leaves the key out sees no change.
List only a section whose yes or no needs a reason, since every PR answering a
question such as "Breaking changes?" with "No." would fail. `wfctl check config`
validates the key, and checks that every PR template in the repo carries each
listed heading.

`check-body` reads only what a reader of the PR sees. A section or a required
disclosure inside an HTML comment or a collapsed `<details>` block doesn't
count, so write it outside both.

**Scoping lists to you (`{me}`)** — set a top-level `"identity"` (e.g. `"@me"`, a
username, or an email) and use `{me}` in any command. wfctl substitutes it, so
`list` returns *your* items. Each backend keys on what it needs — GitHub
`--author @me`, Gerrit `owner:self` — configured once per adapter.

## Where your specs live (`spec-root`)

**The first interactive `wfctl install-skills` in a project asks this**, beside
the tracker question, and records that you answered so it is never asked again.
Keeping specs in the repo records no `spec_root` — the default is the absence of
that setting, so artifacts resolve exactly as they do in a project that predates
the question. Non-interactive installs, and `--yes`, never ask; nor does a
project that already ran `wfctl spec-root`.

Two setups. The first needs no configuration at all.

| You want | Do this | Survives `git worktree remove`? |
|---|---|---|
| Specs alongside the code | nothing — this is the default | only if you commit them |
| Specs in a durable location | `wfctl spec-root <dir>` | yes |

**If you commit your specs, you probably want the default.** The problem
`spec-root` solves is worktree teardown destroying *gitignored* specs; committed
specs survive by being in git. Moving them out would take them out of version
control for no gain.

`spec-root` takes any directory. Where you point it is your project's call — a
sibling directory, a specs repo cloned into the main checkout (which keeps them
in version control, on their own remote), or anywhere else durable. wfctl only
resolves the path; it never creates or clones anything.

By default a feature's artifacts live in `<repo>/specs/<branch>/`. In a worktree
that is a problem: `specs/` is conventionally gitignored, so removing the
worktree destroys the spec, plan, and tasks with it.

Point the project somewhere durable instead — once, from anywhere in it:

```bash
wfctl spec-root ~/Development/myproject-specs
wfctl spec-root            # show the current root and where it came from
wfctl spec-root --unset    # back to <repo>/specs
```

The value is stored as `spec_root` in `.wf-skills-manifest.json`. Because that
file is gitignored and regenerated in every fresh worktree, `spec-root` writes
the **main checkout's** manifest and tells you which file it wrote; worktrees
then inherit the setting with no per-worktree setup.

Resolution order:

1. `WFCTL_SPEC_DIR` — a per-invocation override, not configuration. It is
   process-global, so exporting it from a shell profile redirects *every* repo.
2. `spec_root` in this repo's manifest.
3. `spec_root` in the main checkout's manifest — how worktrees inherit it.
4. `<repo>/specs` — the default.

Paths are stored exactly as typed. `~` is expanded when read, so the manifest
stays portable across machines; a relative path anchors to the directory of the
manifest that declared it, never your shell's working directory.

**Recording a root does not move anything.** Existing `<repo>/specs/*` stop being
found, since the recorded root is the only one consulted — no fallback, so one
feature's artifacts can never split across two locations. Move them yourself;
`wfctl doctor` reports the leftovers until you do.

A repo in a bare-clone or separate-gitdir layout has no main checkout to inherit
from, and nothing outside the repository is read in that case.

## Review commits kept at removal

When you remove a worktree, wfctl saves the commits its reviews read, so you can
still check them out later. Without this, Git deletes a commit about two weeks
after the last branch drops it, such as when a fix is squashed.

The removal hook writes two files:

1. **The bundle**, `kept-review-heads/heads.bundle`. It's a Git bundle with every
   commit a review read that `main` on the remote doesn't have. It goes in the
   branch's private folder, `$XDG_STATE_HOME/wfctl-private/<project>/<branch>/`
   (`~/.local/state` if `XDG_STATE_HOME` isn't set). `WFCTL_STATE_DIR` doesn't
   move it.
2. **The list**, `kept-review-heads.json`. It goes in the branch's state dir. It
   gives each commit's state: `kept`, `missing` if Git had already deleted it,
   `not-kept` with a reason, or `on-main`. It syncs with the rest of the state
   dir.

**Treat a bundle as private.** It can hold discarded code, a credential someone
removed, or a security fix that isn't released. wfctl never syncs it, and only
your account can read it. Don't share it or copy it into a repository. wfctl
doesn't delete old bundles.

If the same branch name is removed again, the new bundle also keeps the earlier
commits. If wfctl can't keep a commit, it prints the reason and the removal goes
ahead.

In a `WFCTL_STATE_DIR` folder, wfctl doesn't keep the commits from old reviews
at the top of the folder, since they don't say which branch ran them. If you still
need one, create a branch on it before Git deletes it.

To restore the commits, run this in any clone of the project. Replace `<bundle>`
with the path from the `✓ kept` line, which already ends in `heads.bundle`. Keep
the quotes, since the path can contain a space:

```bash
git fetch '<bundle>' 'refs/kept-review-heads/*:refs/kept-review-heads/*'
git switch --detach <sha>
```

The bundle leaves out what `main` already has, so the clone needs the commits
listed under `needs` in `kept-review-heads.json`. If one is missing, Git exits 1
and names it:

```
error: Repository lacks these prerequisite commits:
error: 406ccb22…
```

In that case, run `git fetch origin` and try again. wfctl names a project after
its main checkout's folder, so two unrelated projects in folders with the same
name share one private folder. If the commit isn't in this project, restore from
a clone of the other one.

The fetch creates refs under `refs/kept-review-heads/` in your clone. A push that
names them publishes the commits, and so does `git push --mirror`, which sends
every ref. Delete them when you're done:

```bash
git for-each-ref --format='delete %(refname)' refs/kept-review-heads/ | git update-ref --stdin
```

## The architectural contract (`arch-root`, `arch context`)

An architecture record is one decision, written down: what was decided, what was
rejected, and — the field this exists for — **who owns the truth** it settles.
Records live in `docs/architecture/`, one file per decision, named by a slug
rather than a number so two worktrees never collide.

```bash
wfctl arch-root              # where this repo's records live
wfctl arch context           # the in-force set, for an agent to load
wfctl arch context --index   # the same set as an index, for a session start
```

`arch context` is the one an agent reads. It prints only records whose
frontmatter says `status: accepted`, so a superseded decision cannot be mistaken
for a live one:

```
# Architectural contract — 5 accepted decisions

layer-model
  Source is committed package data under `wfctl/agents/` and
  `wfctl/specify/`. Every dotted directory at the repo root is generated,
  gitignored, and never edited by hand.
```

Anything other than `accepted` — `proposed`, `superseded`, an unrecognized
value, or no status at all — is left out. The default is deliberately the
conservative one: presenting an unreviewed decision as binding is the failure
the status field exists to prevent.

A branch can narrow that set to the parts of the project it changes. The
domain page under `domain/` names the project's contexts. A context is an area
of the code that owns its own rules. A branch lists the contexts it changes in
the `Contexts` line of its `design.md`. A record lists the contexts it applies
to in its `governs` field. When the branch lists them, `arch context` prints
only the records that govern one of those contexts, plus every record with no
`governs` field, since a record without one binds every change. It also prints
a record whose `governs` field names a context the domain page doesn't list,
since a typo or a renamed context would otherwise hide it. When it leaves
records out, the output ends with how many, and `wfctl arch context --all`
prints all of them. When wfctl can't tell which records apply, such as on a
branch with no `design.md`, it prints them all
(`branch-contexts-select-records.md`).

`wfctl arch context --index` prints the same records in a shorter form, and it's
what `/start-session` runs. Each record that binds every change prints its
decision in full, as above. A record binds every change when it has no `governs`
field, or when its field names something off the domain page. Every other record
prints one entry, with its slug, its contexts, and its title:

```
agent-accepts-own-records (architecture-records, evidence-and-derivation)
  The agent accepts its own records under auto-approve
```

Before work in one of those contexts, run `wfctl arch context` and read the
decision of each entry naming it. Each pipeline step that writes or checks
against the records runs it when it starts. Both forms print the same records, so
`--index` leaves none out, and it combines with `--all`. Under `--all`, the
index lead line names `wfctl arch context --all` instead. In a repo whose
domain page has no name list, every record binds every change, so `--index`
prints the same output as the default form
(`session-start-loads-record-index.md`).

Resolution is the same four steps as `spec-root`: `WFCTL_ARCH_DIR`, then
`arch_root` in this repo's manifest, then the main checkout's manifest, then
`<repo>/docs/architecture`. `arch-root` is read-only — the root is declared in
`.wf-skills-manifest.json`, and the default needs no command to reach it.

Unlike specs, records are **committed**. They are the project's own
documentation rather than session state, so there is nothing to rescue before a
worktree is torn down.

## The record lifecycle (`arch none`, `arch accept`, `arch check`)

A record's `status:` frontmatter moves through a lifecycle, and three commands
drive it alongside `arch context`.

```bash
wfctl arch none --reason "..."                          # this change draws no new boundary
wfctl arch accept <slug>... --yes                        # promote proposed → accepted
wfctl arch check <path-to-record>                        # will a reviewer actually see it?
```

**`arch none --reason "<why>"`** records that a change draws no new
architectural boundary. It writes the reason to `exceptions/` in the branch's
spec folder, where the brainstorm gate reads it, and prints a line telling you
to copy the reason into the PR body's "Moves a boundary?" section. The spec
folder isn't part of the PR, so the body is where a reviewer reads it, and
`wfctl check-body` reports a body that's missing it. A file under
`<arch-root>/declarations/`, written by wfctl 0.23.0 or older, no longer
counts. wfctl checks only that the reason isn't empty and isn't a placeholder.
Whether a change draws no boundary has no objective test, so this is a claim a
reviewer can disagree with, not a proof.

**`wfctl arch accept <slug>... --yes`** is how a person moves `proposed` records
into `arch context`'s output. It takes any number of records, so one approval
covers all of them. Nothing wfctl can compute is evidence that a person agreed
to a decision. A merge, a passing check, or a shipped command only shows that
the decision was implemented.

How you confirm depends on where the command runs, and the `Log` line says
which one it was:

| Where it runs | `--yes` | Text in the `Log` |
| --- | --- | --- |
| Your own terminal | required | `confirmed with --yes at a terminal` |
| Claude Code, which asks you first | optional | `approved at the permission prompt` |
| Anywhere else | refused either way | none |

Earlier versions took `--agreed "<citation>"` instead. That option is gone, and
`Log` lines that carry a citation stay as they are.

wfctl checks every record you name before it writes any. If one fails, it
prints every problem, accepts none of them, and exits 1. If they all pass, the
last line counts them, such as `2 of 2 accepted`. If that line is missing, the
run didn't finish.

wfctl accepts only the version of a record that it checked. If a file can't be
written, or a record or its drawing changes during the run, wfctl stops there.
The records before it stay accepted, and the output says why it stopped and
how to finish:

```
✗ record-b changed after wfctl checked it, so it wasn't accepted.
1 of 3 accepted
  Accepted:    record-a
  Outstanding: record-b, record-c
  To accept the rest: wfctl arch accept record-b record-c --yes
```

If you name a record and the one that supersedes it, the result is the same as
accepting them one at a time in that order. An accepted record that was
amended, or whose drawing changed, has to come before the one that supersedes
it, since it can't be accepted once it's superseded.

`--dry-run` and `wfctl arch check-accept` take several names too. They print
what the accept would do to each one and write nothing.

The worktree guard refuses to open or
merge a PR from a branch that changes a level-2 record, one directly under the
arch root rather than under `design/`, while that record's status is anything
other than `accepted`, `rejected`, `superseded`, or `retired`. The guard reads
only the status, not who set it, so it relies on the agent leaving
`wfctl arch accept` to a person.

Run it with no names to list what could be accepted:

```
$ wfctl arch accept
✗ Name the record to accept.

  Proposed, and promotable:
    layer-model
    session-identity-comes-from-the-caller

  wfctl arch accept <slug>... --yes
```

If the record names an older record in its `supersedes` field, the accept also
marks that older record superseded. It changes the older record's `status` from
`accepted` to `superseded`, appends `- <date>  superseded  — by <slug>` to its
`## Log`, and edits nothing else. wfctl checks the older record before writing
either file, so a refusal leaves both records unchanged:

- If no record has that name, or the record names itself, the accept refuses
  and writes nothing.
- If wfctl can't read the older record's status, or the older record is
  `accepted` but has no `## Log` section, the accept refuses and writes
  nothing. Correct the status or add the section, then run the accept again.
- If the revision's own file name carries a line break, such as U+2028, the
  accept refuses and writes nothing, since the older record's `Log` line names
  the revision and a `Log` line is one line. Rename the file, then run the
  accept again.
- If the older record is `proposed`, `rejected`, `retired`, or already
  `superseded`, the accept goes ahead, leaves it alone, and prints one line
  naming its status.

If the revision is accepted and the write to the older record then fails, for
example because the file can't be written, wfctl prints the error and exits 1.
It also prints the `Log` line to add to the older record. Until you add that
line and set the older record's status to `superseded` by hand, both records
are accepted.

A dry run and `wfctl arch check-accept` both name the record the accept would
mark. The listing above leaves out a proposed record whose older record would
make the accept refuse. Re-accepting an amended record marks the older record
the same way, and redrawing an accepted record changes no other record.

`arch accept` also refuses a record with no drawing under `## Boundary`. The
record's `diagram` field names the kind of drawing it carries: `data-flow`,
`component`, `state`, or `sequence`. A record that needs more than one kind
declares a list, such as `diagram: [data-flow, sequence]`, and puts each drawing
under its own `### <kind>` heading in `## Boundary`. If a declared kind has no
drawing, `arch accept` names the kind and the fix:

```
✗ review-record-in-git-notes declares a sequence diagram but doesn't draw one.
  Fix: under '## Boundary', add a '### sequence' heading with an SVG in
  drawings/ with class="failing-step" on the step that fails, or a mermaid
  sequenceDiagram with an alt block or a -x message.
```

It also refuses a kind listed twice and a heading for a kind the list doesn't
declare. A record that declares one kind can put its drawing directly under
`## Boundary`.

### SVG drawings

A drawing can be an SVG file instead of a fenced block. The SVG is saved in the
`drawings/` folder under the arch root, named `<slug>-<kind>.svg`, and the
record links it with an inline markdown image under `## Boundary`, or under
`### <kind>` when it declares several kinds:

```markdown
![wfctl reads a record's SVG, but a file in drawings/ never counts as a record](drawings/record-drawing-can-be-svg-data-flow.svg)
```

wfctl counts the link as the drawing and reads two things from the file:

1. The labels, from its `<text>` elements. `wfctl doctor` warns about a label on
   a proposed record that appears nowhere else in the record, as it does for
   mermaid, and about one that runs past the drawing's edge, estimated from its
   length in characters.
2. The failing step. A `sequence` record needs an element with
   `class="failing-step"`, and `arch accept` refuses one without it.

The refused edge carries `class="refused-edge"` so the SVG's style can color it
red. No check reads that class. `drawings/` holds no records, so an SVG there
never counts as a record changed on the branch. The single folder and the name
are temporary until #761 decides how architecture documents are grouped. The
skills teach the full drawing style in `design-levels/references/drawing-style.md`.

`arch accept` refuses a link to a file that doesn't exist, or to one outside
`drawings/`, and names the path:

```
✗ example cannot be accepted yet.
    drawing links drawings/example-data-flow.svg, which doesn't exist: create it, or correct the link.
```

When it accepts a record with an SVG, the `accepted` Log line ends with the
drawing's fingerprint, the first 12 hex digits of its SHA-256, once per SVG:

```
- 2026-11-15  accepted    — confirmed with --yes at a terminal · drawing drawings/example-data-flow.svg sha256:3f2a9c01b7de
```

If the SVG changes after that, `wfctl doctor` warns that the drawing changed
since it was accepted. An accepted record's SVG may change only in layout, such
as moving a box or shortening a label. After looking at the new drawing, run
`wfctl arch accept` on the record again. It appends a `redrawn` Log line with
the new fingerprint and leaves the status unchanged. A branch whose only change
to an accepted record is that line doesn't count as changing the record. A
change to what the drawing shows needs a new record that supersedes it.

The worktree guard refuses a command from an agent that holds the three words
of `wfctl arch accept` anywhere, except for the plain command in a Claude Code
mode that asks the user first. The command refuses to write without an
interactive terminal or a host that asks, since accepting a record is the
user's sign-off on its drawing. A commit message, a `grep` search, or a
`towncrier create` note can still name the command when it's the only command
on one line, a commit or a search takes only short options such as `-m` or
`-rn`, nothing outside quotes is a separator, redirection, or glob, and
double-quoted text holds no `$`, backtick, or backslash. A dry run passes when it is the whole
command line, wfctl is the program it runs, and it holds no heredoc or
substitution. The guard looks for a substitution before it reads quotes, so a
backtick or `$(` anywhere in the command, even inside a quoted citation such as
``--agreed 'see `ADR-12`'``, gets the dry run refused. It's refused when an
assignment or `xargs` comes before wfctl, or when a redirection could take
`--dry-run` as its file, as in `x< --dry-run`, or sits between `--agreed` and
`--dry-run`, where the shell removes it and wfctl reads the flag as the
citation. It's also refused when a word before `--dry-run` holds a `#`, quoted
or not, as in `--agreed 'fix #12'`, since a shell that reads the words again,
such as `eval`, starts a comment there and drops the flag. The accept no longer
takes `--agreed`, and the guard still reads it, so an older command is refused
the same way. A redirection
holding `&`, such as `2>&1` or `&>`, gets the dry run refused wherever it
sits, since the guard reads that `&` as ending the command. Run the dry run
without it.

**`wfctl arch check <path>`** answers the one question a written record can't
ask about itself: will a reviewer opening this branch actually read it? It
refuses when the record is uncommitted, edited since its last commit, or lives
outside the current working tree — each of those looks like a pass (the file is
on disk, the command exits 0) and isn't, because the reviewer would see nothing.

## `resume` vs `next`

`resume` is the primary automation entry point: it re-infers the pipeline step
from the filesystem, updates `current.json`, writes `next-step.md`, and logs a
resume event. Use it when returning to a session or when a skill needs to
advance the pipeline.

`next` is a lighter variant that writes `next-step.md` without requiring a prior
`wfctl start`. Useful for one-shot step queries.

## Environment variables

| Variable                | Description                                                  |
|-------------------------|--------------------------------------------------------------|
| `WFCTL_STATE_DIR`       | The folder that holds wfctl's state, instead of `$XDG_STATE_HOME/wfctl`. Each branch gets its own folder in it ([details](#keeping-state-in-your-own-folder)) |
| `WFCTL_BRANCH`          | Override branch detection                                    |
| `WFCTL_SPEC_DIR`        | Override spec directory root for one invocation (default: unset — falls through to the repo's `spec_root`, then `<repo>/specs`; see [`spec-root`](#where-your-specs-live-spec-root)) |
| `WFCTL_ARCH_DIR`        | Override architecture record root for one invocation (default: unset — falls through to the repo's `arch_root`, then `<repo>/docs/architecture`) |
| `WFCTL_REPO_ROOT`       | Override git repo root detection                             |
| `WFCTL_AGENT`           | The agent whose native paths a new worktree should get. The seeded `.workmux.yaml` `post_create` hook passes it to `install-skills`; `doctor` reads it to know whether an absent agent layer was a choice, and every command reads it to find the agent's session variable when `WFCTL_SESSION_ID` is unset. Unset installs the `.agents/` layer alone |
| `WFCTL_SESSION_ID`      | Opaque identity for the calling conversation, presented to `wfctl start`'s `--session-id`. Recorded verbatim and compared, never parsed; a caller presenting a different identity than the branch's recorded holder takes it over. Overrides the session variable of the agent `WFCTL_AGENT` names; with neither, every gate behaves as it did before session ids existed. See the `WFCTL_AGENT` paragraphs under [Seeding project config](#seeding-project-config-install-config) above |
| `WFCTL_RESTART_THRESHOLD` | Tokens in the context window at which `hook session-restart` restarts a pane (default `200000`; `0` turns it off). Read from the environment the pane was launched from, because it follows the model's window rather than the repo |
| `XDG_STATE_HOME`        | Base for XDG state path (default: `~/.local/state`)          |

### Keeping state in your own folder

wfctl keeps each branch's state in `$XDG_STATE_HOME/wfctl/<project>/<branch>`.
If you set `WFCTL_STATE_DIR`, it uses `$WFCTL_STATE_DIR/<project>/<branch>`
instead. Branches and projects can share the folder without reading each other's
approvals, reviews, verify results, or handoffs. `wfctl state-dir` prints the
current branch's folder.

An older wfctl put every branch's state at the top of the folder you named. This
wfctl doesn't change those files, and `wfctl start` and `wfctl doctor` tell you
when they're there. Old approvals and verify results don't count for any branch.
Old review rounds do count, for every branch that uses the folder, because
wfctl can't tell which branch ran them. If any of them count toward the round cap,
the agent can't sign off, so you run `wfctl review sign-off`.

### When an approval stops counting

wfctl counts auto-approve and the extra review rounds from a sign-off only while
git's history shows that the branch is still the one you approved. Ordinary
commits, amends, rebases, and adding the worktree again keep the approval. It ends
in these cases:

1. The branch is deleted and made again.
2. The branch is renamed, even if you rename it back afterwards.
3. Another branch is renamed or copied over it, such as with `git branch -M`.
4. Git no longer has the history from when you approved. By default, git deletes
   that after 90 days, or after 30 days if the approved commit was amended or
   rebased away.

Give the approval again if you still want it. The review rounds already used stay
used, and a sign-off still covers the commits it names.

If you copy a whole repository folder, such as with `cp -r`, the copy keeps its
approvals when both folders have the same name, since git's settings and history are
copied too. If the copy shouldn't have them, use `git clone` instead.

### Two repositories with the same folder and branch names

wfctl names a project's state folder after the repository's folder, so
`~/work/app` and `~/play/app` on `11-aaa` use one folder. This is what carries
over between them:

| What | Carries over? |
| --- | --- |
| Auto-approve, and a sign-off's extra rounds | No. Each repository's git settings hold their own ID for the branch |
| A sign-off's commits | Only for a repository that has the same commits |
| Review runs, reports, and used rounds | Yes. Both read and add to one history |
| A verify result | Only when both are at the commit it names |
| The handoff and the event log | Yes. Each sees what the other wrote |

To keep them apart, give one folder a different name, or set `WFCTL_STATE_DIR` to
a different folder for one of them. Two folders inside one shared state folder
don't help when the repository folders have the same name. A branch that's deleted
and made again also gets the old handoff and review history (#1279).

If git has no history for a branch, `wfctl auto-approve on` refuses, and a
sign-off opens no extra rounds. This happens in a bare-repository layout when you
run `git worktree add -b` from the bare repository's folder, since git keeps no
history for a branch made there. You can do either of these:

1. Make a commit on the branch, then run `wfctl auto-approve on`.
2. Run `git config core.logAllRefUpdates true` in the repository before you create
   the worktree. It doesn't help a branch that already exists, which still needs a
   commit.

A worktree made with `workmux add`, or from inside another worktree, doesn't need
this.

wfctl can't detect a command that moves a branch to another branch's commits
without renaming it, such as `git reset --hard`, `git branch -f`, or `git
update-ref`, or an edit to the files in `.git`. Git records these as ordinary work
or not at all, so the approval stays on. The worktree guard doesn't block them
either. It reads the commands an agent runs as text, and it isn't a complete
security boundary. The moved commits still need a review before the PR opens, and
a person still merges it.

### After you upgrade

Auto-approve and your sign-offs now count only for the branch you gave them to.
[When an approval stops counting](#when-an-approval-stops-counting) says what ends
one.
A new branch that reuses the name of a deleted one doesn't inherit them. An older
wfctl didn't save which branch an approval was for, so redo these on each open
branch:

1. Run `wfctl auto-approve on` again if you want auto-approve. It reads as off
   until you do.
2. Run `wfctl review sign-off` again if you need more review rounds. In the
   default setup, an old sign-off still covers its commits, but it no longer
   opens extra rounds.

If you set `WFCTL_STATE_DIR`, old sign-offs and verify results don't count at all,
so also do these:

1. Run `wfctl review sign-off` again for the commits you had signed off.
2. Run `wfctl verify` again.

`wfctl status` names an approval in the branch's folder that doesn't count, and
why.
