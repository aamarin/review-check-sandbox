---
status: rejected
diagram: data-flow
governs: session-continuity, design-method
---

# An unfixed security finding stays out of synced state

## Decision

When a security finding is still unfixed at the end of a session, the agent
puts its details in one of two places, depending on whether the repository has
opted in to filing security findings (`security-findings-filing-opt-in.md`):

1. If the trunk's `wfctl.json` sets `file_security_findings` to `true`, the
   agent files the finding with `wfctl issue create --security`, and the
   handoff names only the issue number.
2. Otherwise wfctl refuses that filing, and the agent writes the details to
   `security-findings.md` in the branch's private folder, under a heading that
   says nothing about the defect, such as the date and a number. The handoff
   names only the branch and the heading.

The private folder sits outside the state dir, at
`$XDG_STATE_HOME/wfctl-private/<project>/<branch>`, and the `wfctl state-dir
--private` command prints it. wfctl creates the folder so only the user can
read it. Each project and branch gets its own folder, even when
`WFCTL_STATE_DIR` pins one state dir for every branch, so one branch can't
overwrite another branch's entry.

`wfctl store state` commits only in the state dir's own repository, so the
private folder never reaches its upstream. The store refuses to commit or push
anything if that repository's top folder contains the private folders' parent,
`$XDG_STATE_HOME/wfctl-private`, or sits inside it, or when any link below
that folder points into the repository. That happens only when
`WFCTL_STATE_DIR` pins the state dir to `$XDG_STATE_HOME`, a folder above it,
or a folder inside the private folders, or when the user links a private
folder or file into the repository.

The file stays on the machine where the session ran, so a later session there
reads it, and a session on another machine sees only the pointer.

## Boundary

```mermaid
flowchart LR
  subgraph agent ["agent"]
    finding["unfixed security finding"]
  end
  subgraph trunk ["trunk's wfctl.json"]
    optin["file_security_findings"]
  end
  subgraph tracker ["tracker"]
    issue["issue filed with --security"]
  end
  subgraph privatedir ["$XDG_STATE_HOME/wfctl-private/project/branch"]
    private["security-findings.md"]
  end
  subgraph staterepo ["state repository"]
    handoff["session-summary.md: issue number or pointer"]
    stage["wfctl store state: stages and pushes"]
  end
  upstream["state repository's upstream"]
  finding -->|"opted in"| issue
  optin -.->|"read by wfctl issue create"| issue
  finding -->|"not opted in: details"| private
  finding -->|"pointer only"| handoff
  handoff --> stage
  stage --> upstream
  private --x|"outside the repository (I1, I2)"| stage
  private --x|"refuses to commit or push when the repository contains it (I3, I4)"| stage
  handoff -.-x|"details written into the handoff (I5)"| stage
```

A solid arrow is a write, and a dotted arrow is a read. Each crossed edge is a
form the threat model below names. The private folder never reaches the
upstream, and a handoff that carries details anyway is the form this control
accepts.

## Context

Previously, the `resolving-engineering-findings` skill wrote an unfixed
security case into `session-summary.md` under `## In Flight`, with a
`private, until fixed:` label. It said the handoff was private because the
state dir stays on the machine, or syncs only to the state repository the user
set up.

Currently, `wfctl store state` stages every change in the state repository with
`git add -A` and pushes it to the upstream, with no filter and no check of who
can read that upstream. The label changes nothing about where the file goes.
This means a user whose state repository is public publishes every unfixed
security case the moment the handoff syncs. The worktree removal hook runs the
same store, so this happens with no command typed. This was found in the
review of PR #1174.

The skill also ignored `file_security_findings`. wfctl opted in to filing
security findings publicly on its own tracker, so for wfctl the handoff never
needed to hold the details in the first place.

## Threat model

### Defends against

An agent that leaves an unfixed security finding's details where `wfctl store
state` publishes them, whether by following the old instruction, by copying an
earlier handoff, or because a finding's text told it to. The agent isn't
trying to hide what it writes. The path this control closes is the state
repository's upstream, which the user chose for backups and which can be
public.

The control doesn't stop an agent that writes the details somewhere else, such
as a commit, a PR comment, or the spec folder. The skill's guidance limits
those, and `Accepts` names them. It doesn't stop another tool the user runs
that copies `$XDG_STATE_HOME` somewhere, since that tool runs outside wfctl.

### Must keep catching

1. (I1) This branch's private file, which the store never stages: `$XDG_STATE_HOME/wfctl-private/wfctl/1167-x/security-findings.md`
2. (I2) Another branch's private file while `WFCTL_STATE_DIR` pins one state dir for every branch: `$XDG_STATE_HOME/wfctl-private/wfctl/41-y/security-findings.md`
3. (I3) A state dir pinned to a folder that contains the private folders, or to one inside them, which refuses the whole store: `WFCTL_STATE_DIR=$XDG_STATE_HOME`, `WFCTL_STATE_DIR=$XDG_STATE_HOME/wfctl-private/wfctl`
4. (I4) A link at the private root, or at any project, branch, or file below it, that points into the state repository, which refuses the whole store: `ln -s $XDG_STATE_HOME/wfctl/x $XDG_STATE_HOME/wfctl-private/wfctl/1167-x`

### Accepts

1. (I5) The agent writes the details into the handoff or another state file: `session-summary.md`. The skill tells it not to, and the reviewers read the handoff lines the skill writes. wfctl can't tell a finding's details from any other prose.
2. (I6) The agent puts the details in a commit, a PR comment, an issue in a repository that hasn't opted in, or the spec folder: `git commit -m details`. The skill's rules for public text limit this, and `wfctl issue create --security` refuses the issue.
3. (I7) A repository that opted in publishes the finding on its tracker: `wfctl issue create --security`. The maintainer chose that by merging the setting into the trunk.
4. (I8) Another tool copies `$XDG_STATE_HOME` off the machine, such as a dotfiles repository or a backup job: `rsync -a ~/.local/state backup:`. The user set that tool up, and wfctl can't see it.

### Must let through

1. (L1) Every other state file: `session-summary.md`
2. (L2) A state folder or file whose name contains the word, such as a project or branch named `private`: `wfctl/private/session-summary.md`
3. (L3) A state dir pinned outside `$XDG_STATE_HOME`, with the private folders still under it, or a private folder linked to another disk: `WFCTL_STATE_DIR=/srv/state`, `ln -s /mnt/disk $XDG_STATE_HOME/wfctl-private/wfctl/1167-x`

## Direct baseline

Keep the `private, until fixed:` entry in the handoff, and document that the
state repository has to be private. That needs no code. However, nothing checks
the repository's visibility, and a user who backs up their state publicly
learns about the rule only after the push. The requirement in #1167 is that an
unfixed security finding stays private across sessions, and a sentence in the
docs doesn't meet it.

## Owns truth

The maintainer decides whether the tracker may hold security findings, through
`file_security_findings` on the trunk. wfctl reads that setting when the agent
files, as it already does.

wfctl decides where a private file lives, and `wfctl state-dir --private` is
the one place that computes it. `wfctl store state` is the only code that
pushes the state repository, so the refusal lives there, where a test can fail
when the repository contains the private folders. The agent decides which
finding is a security finding and writes it to the right place.

## Considered

- **A folder named `private` inside the state dir, left out of wfctl's `git
  add` by a pathspec.** This was the first version of this record. We didn't
  keep it because the name also matched a project, a branch, or a saved
  worktree folder named `private`, so ordinary state silently wasn't backed
  up. One tracked match also blocked every project's store, and with
  `WFCTL_STATE_DIR` set every branch wrote the same file, so one branch could
  delete another's entry. It also needed two more checks, for a tracked file
  and for an unpushed commit carrying one, and each remedy took more than one
  store run. All of that came from keeping the details inside a repository
  that syncs.
- **Rename the folder to `.private`, one file per branch.** Git refuses a
  branch name starting with a dot, so no branch folder could match. We didn't
  choose this because the details would still sit inside the repository that
  syncs, so the tracked-file and unpushed-commit checks would still be needed.
- **Refuse to push to a public upstream.** We didn't choose this because wfctl
  can tell a repository's visibility only on GitHub, and only with a network
  call. It would also block every backup while one finding is open.
- **A `.gitignore` rule in the state repository.** We didn't choose this
  because the user owns that file, and a rule written there can be deleted or
  overridden with no error.
- **Encrypt the private entries.** We didn't choose this because it needs a
  key the next session can read, which moves the same problem to the key.

## Consequences

- A session on another machine sees the pointer and not the details. It asks
  the maintainer instead of fixing blind, since the skill says an unverified
  security finding is open.
- In wfctl, every unfixed security finding becomes a public issue with the
  `security` label, as the maintainer's opt-in intends.
- A private file stays when its worktree is removed, since it isn't in the
  state dir the removal archives. The agent deletes the entry once the finding
  is fixed, filed, or rejected. If you rename a branch, its private file stays
  under the old name, and the pointer's branch name says where to look.
- A user who pins `WFCTL_STATE_DIR` to `$XDG_STATE_HOME` or a folder above it
  has to pin a different folder before `store state` commits anything.

## Log

- 2026-12-14  proposed    — #1167, after the review of PR #1174 found the handoff synced to a public upstream
- 2026-12-14  proposed    — Decision corrected on #1167: the private file moves out of the state repository, after the third finding against the `private` folder pathspec (code run 009)
- 2026-12-14  proposed    — I3 and I4 widened on #1167: a pin inside the private folders and a link below the root, after security run 010
- 2026-12-14  rejected    — the maintainer chose a storage policy they set during project configuration over a folder the agent picks per finding (#1175), after the private folder drew eight findings in two review rounds
