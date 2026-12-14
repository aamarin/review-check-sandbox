---
status: accepted
diagram: data-flow
governs: install-and-drift, evidence-and-derivation
---

# Each skill install appends an event to the branch's log

## Decision

After `wfctl install-skills` saves the manifest, it appends one `install` event per layer it installed to the branch's event log, holding the layer, the wfctl version, the bundle's content hash, the kind of source, and the time. The manifest keeps only the latest install, as it does today. `wfctl measure` reads the events, so it can name the bundle each part of the work ran on, including the one before a reinstall.

## Boundary

```mermaid
flowchart LR
  subgraph Install["install-skills"]
    I1["copies the bundle"]
    I2["saves .wf-skills-manifest.json"]
    I3["appends install events"]
  end
  subgraph Log["state directory"]
    L1["events.jsonl"]
  end
  subgraph Measure["wfctl measure"]
    M1["lists each install in the interval"]
    M2["dates each review run's bundle"]
  end
  I1 --> I2 --> I3 --> L1
  L1 -.->|"read later"| M1 --> M2
  I1 --x|"a failed install"| I3
  I3 --x|"the source path"| L1
  L1 -. "install seen only in a transcript" .-> M3["hash reads as unknown"]
```

A solid arrow is a write, and a dotted arrow is a file read later. A crossed edge is something that never reaches the next side: a failed install writes no event, and the event names the kind of source, never its path.

## Context

`install-skills` writes the installed version, the content hash, and the install time to `.wf-skills-manifest.json`, and each install overwrites it. On #1114's baseline, a reinstall made only to measure the branch replaced the manifest, so the bundle the delivery ran on was lost. A branch that edits `wfctl/agents/` reinstalls to test its own skills, so the bundle changes partway through exactly the branches a measurement compares.

`wfctl measure` already reads the event log, and finds installs in Claude Code transcripts, where the output names the version and not the hash.

## Direct baseline

A history file beside the manifest, `.wf-skills-history.jsonl`, that each install appends to and nothing overwrites. It needs no state directory and no branch.

## Owns truth

wfctl records which bundle was installed and when, since it's the only side that knows the hash at install time. The agent can't reconstruct it later, because the install output doesn't print the hash.

## Considered

- The direct baseline, a history file beside the manifest. We didn't choose this because the file is in the worktree and is gitignored, so it's deleted with the worktree. A measurement made after the branch merges, which is when #1038 compares branches, would find nothing. The event log is kept in the state directory after the worktree is removed.
- Keeping earlier entries inside the manifest. We didn't choose this because `doctor` and every install read the manifest, and it would grow with every reinstall for a value only measurement reads. It's also deleted with the worktree.
- Printing the hash in the install output and reading it from transcripts. We didn't choose this because transcripts are local and get deleted, and a run outside Claude Code leaves none.

## Consequences

An install with no branch, such as on a detached HEAD, writes no event and prints a warning saying the install isn't on the measurement timeline.

The event holds the source's kind, such as a working copy or a release, and the source's commit when there is one, never its path, since a path names the user's home folder and the state directory can be pushed. The content hash already identifies the bundle, so a snapshot like the #1167 trial is recognized by its hash.

An install made before this change appears only through the transcript, so its hash reads as unknown, and every later install has its hash.

## Log

- 2026-12-14  proposed    — #1125: where install history goes is the maintainer's decision, written for them to choose
- 2026-12-14  accepted    — approved at the permission prompt
