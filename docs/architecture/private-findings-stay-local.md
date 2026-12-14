---
status: proposed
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
   `private/security-findings.md` in the state dir, under a heading that says
   nothing about the defect, such as the date and a number. The handoff names
   only that file and the heading.

`wfctl store state` never stages a file in a folder named `private`, anywhere
under the state repository. It also refuses in two cases:

1. If the index already tracks such a file, it commits and pushes nothing, and
   prints the `git rm --cached` that stops tracking it.
2. If any commit it's about to push adds or changes such a file, it pushes
   nothing, and prints the `git reset --soft` that folds the unpushed commits
   into one. Untracking a file leaves it in the commit that added it, so this
   check reads the commits being sent, not the index.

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
  subgraph statedir ["state dir"]
    handoff["session-summary.md: issue number or pointer"]
    private["private/security-findings.md"]
  end
  subgraph store ["wfctl store state"]
    stage["stages and pushes"]
  end
  upstream["state repository's upstream"]
  finding -->|"opted in"| issue
  optin -.->|"read by wfctl issue create"| issue
  finding -->|"not opted in: details"| private
  finding -->|"pointer only"| handoff
  handoff --> stage
  stage --> upstream
  private --x|"never stages a file in a folder named private (I1, I2)"| stage
  private --x|"refuses to commit or push anything (I3)"| stage
  private --x|"pushes nothing (I7)"| stage
  handoff -.-x|"details written into the handoff (I4)"| stage
```

A solid arrow is a write, and a dotted arrow is a read. Each crossed edge is a
form the threat model below names. The `private` folder never reaches the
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
those, and `Accepts` names them. It doesn't stop a user who pushes the state
repository with git directly, since that push runs outside wfctl.

### Must keep catching

1. (I1) A new private file in the state dir: `private/security-findings.md`
2. (I2) A private file in another branch's state dir under the same top folder: `wfctl/1167-x/private/security-findings.md`
3. (I3) A private file an earlier commit already tracks, which refuses the whole store: `git ls-files -- private/security-findings.md`
4. (I7) A private file in an unpushed commit that the index no longer tracks, such as after the `git rm --cached` that I3 prints: `git log origin/main..main -- private/security-findings.md`

### Accepts

1. (I4) The agent writes the details into the handoff or another file outside `private`: `session-summary.md`. The skill tells it not to, and the reviewers read the handoff lines the skill writes. wfctl can't tell a finding's details from any other prose.
2. (I5) The agent puts the details in a commit, a PR comment, an issue in a repository that hasn't opted in, or the spec folder: `git commit -m details`. The skill's rules for public text limit this, and `wfctl issue create --security` refuses the issue.
3. (I6) A repository that opted in publishes the finding on its tracker: `wfctl issue create --security`. The maintainer chose that by merging the setting into the trunk.
4. (I8) An older wfctl stages everything on its next store, such as a bare `wfctl` on `PATH` that a hook runs while the skills came from a newer install: `git add -A`. The check is in the code, so a release older than this change doesn't have it.

### Must let through

1. (L1) Every other state file: `session-summary.md`
2. (L2) A file whose name only contains the word: `private-notes.md`
3. (L3) A commit that deletes a private file an older store already pushed: `git rm --cached -r private`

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

wfctl decides which state files leave the machine. `wfctl store state` is the
only code that pushes the state repository, so the exclusion lives there, where
a test can fail when it lets a private file through. The agent decides which
finding is a security finding and writes it to the right place.

## Considered

- **Refuse to push to a public upstream.** We didn't choose this because wfctl
  can tell a repository's visibility only on GitHub, and only with a network
  call. It would also block every backup while one finding is open.
- **A `.gitignore` rule in the state repository.** We didn't choose this
  because the user owns that file, and a rule written there can be deleted or
  overridden with no error. A pathspec in wfctl's own `git add` can't.
- **Encrypt the private entries.** We didn't choose this because it needs a
  key the next session can read, which moves the same problem to the key.

## Consequences

- A session on another machine sees the pointer and not the details. It asks
  the maintainer instead of fixing blind, since the skill says an unverified
  security finding is open.
- In wfctl, every unfixed security finding becomes a public issue with the
  `security` label, as the maintainer's opt-in intends.
- A user who committed a private file before this change has to run the `git
  rm --cached` that `store state` prints, and then the `git reset --soft` it
  prints if the commit isn't pushed yet, before the next store succeeds. A
  file an older store already pushed stays in the upstream's history, and only
  the user can rewrite that.

## Log

- 2026-12-14  proposed    — #1167, after the review of PR #1174 found the handoff synced to a public upstream
