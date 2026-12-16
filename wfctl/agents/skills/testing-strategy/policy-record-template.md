# Policy record template

The `testing-strategy` skill copies one of the two skeletons below into a new
record under the arch root, and the notes-page lines into
`<arch-root>/domain/testing-strategy.md`. Each `<placeholder>` is replaced with
what the repository or the maintainer said. A section with nothing to say
reads `None.`, and is never deleted, since a missing section reads as one
nobody wrote.

Both skeletons set `status: proposed`. Only the maintainer moves a record to
`accepted`, with `wfctl arch accept <slug> --yes`.
They also declare `diagram:
data-flow` and carry a drawing under `## Boundary`, because `wfctl arch accept`
refuses a record without either. The drawing shows who classifies a change,
who validates that classification, and who authorizes an exception, since
that's the flow a testing policy decides.

## Repo-wide policy

The repository's one policy that applies to every change. Its file is
`<arch-root>/testing-policy.md`, and a revision of it is
`<arch-root>/testing-policy-<change>.md`, with a `<change>` that doesn't start
with a context name. It has no `governs` field, which is what makes it apply to
every change. A revision adds `supersedes: <slug of the accepted policy it
replaces>` and keeps the other keys.

````markdown
---
status: proposed
diagram: data-flow
---

# <The rule every change in this repository is tested against, as one sentence>

## Decision

<What every change must carry to count as tested, in two or three sentences,
and the exemptions this policy permits. Planning and review read this section
first.>

## Boundary

```
change ──▶ agent classifies it ──▶ <independent reviewer> validates the classification
                │                              │
                │ claims an exemption          │ rejects it
                ▼                              ▼
         <exemption name>               every rule in ## Rules applies
                │
                └──▶ every existing check still runs

exception to a rule ──▶ maintainer authorizes it, in an accepted record
```

<One sentence saying which edge is the one the agent can't cross on its own.>

## Rules

- <One rule every change must carry, such as the test command that must pass,
  with the file the repository states it in.>

## Exemptions

- <The exemption, the kind of change it covers, who classifies a change as
  exempt, and who validates that classification.> Or `None.`

## Open decisions

- <the question, stated as the rule it would set>. Decides: <role, such as the maintainer>. Default: <the stricter reading, which holds until they decide>.

## Context

<What the repository already says about testing, and where: the README,
`AGENTS.md`, CI, the test setup, and accepted records. Cite each file.>

## Direct baseline

<The testing rules as they stand without this record, such as prose in
`AGENTS.md`, and what that leaves unrecorded.>

## Owns truth

The maintainer decides what the policy requires, which exemptions it permits,
and which inherited rules an area policy relaxes. wfctl decides which accepted
policies apply to a branch, using each record's `governs` field.

## Considered

- <An alternative rule or exemption the maintainer weighed.> We didn't choose
  it because <reason>.

## Consequences

<What a change in this repository now carries, and what it no longer has to.>

## Log

- <YYYY-MM-DD>  proposed    — drafted by /testing-strategy
````

## Area policy

A policy for one area of the code, which builds on whichever repo-wide policy
is accepted. Its file is `<arch-root>/testing-policy-<area>.md`, and a revision
of it is `<arch-root>/testing-policy-<area>-<change>.md` with the same
`governs`. If a record already has that name, such as a rejected draft, a new
area policy also takes a `-<change>` name, with no `supersedes` field. It carries no field naming the repo-wide policy. It lists only what
it adds and what it relaxes, and repeats nothing the repo-wide policy already
says.

````markdown
---
status: proposed
diagram: data-flow
governs: <area>
---

# <What changes in <area> carry beyond the repo-wide policy, as one sentence>

## Decision

<What a change in <area> carries beyond the repo-wide policy, and any rule it
loosens, in two or three sentences.>

## Boundary

```
change in <area> ──▶ repo-wide policy's rules ──▶ plus ## Adds ──▶ minus ## Relaxes
                                                                       │
                                     maintainer authorizes each relaxation by
                                     accepting this record
```

<One sentence saying what the area's extra rules protect.>

## Adds

- <A rule the repo-wide policy doesn't have, and why <area> needs it.>

## Relaxes

- <An inherited rule this area loosens, quoted, and the reason.> Or `None.`

## Open decisions

- <the question, stated as the rule it would set>. Decides: <role>. Default: <the stricter reading>.

## Context

<The evidence that made <area> need its own policy: the reason the skill
offered the interview, and the files it found it in.>

## Direct baseline

<The repo-wide policy alone, applied to <area>, and what it misses there.>

## Owns truth

The maintainer decides what <area> adds and relaxes. wfctl prints this policy
only on branches that change <area>, through its `governs` field.

## Considered

- <An alternative the maintainer weighed for <area>.> We didn't choose it
  because <reason>.

## Consequences

<What a change in <area> now carries.>

## Log

- <YYYY-MM-DD>  proposed    — drafted by /testing-strategy
````

## Notes page lines

One line for each area, under `## Areas` on the notes page. `<reason>` is the
reason from the question bank in plain words, or `asked by the maintainer`.
`<slug>` is the area's policy record, or its latest revision. If the domain
page names no contexts, the section opens with the first line, followed by one
line for each area the maintainer named.

````text
No contexts on the domain page; areas are the names the maintainer gave
<area>: interview not yet offered
<area>: interview not yet offered; <reason> found, unattended run
<area>: interview offered <date> (<reason>), no answer yet
<area>: interview offered <date> (<reason>), declined; the repo-wide policy applies
<area>: interview offered <date> (<reason>), answered <date>; see <slug>
````
