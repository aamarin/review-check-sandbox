# Evaluation scan for #1167

This scan records how wfctl's method for resolving findings was built and what
happened when known cases were replayed through it. The method is the
`resolving-engineering-findings` skill, now at version 1.2. The coverage rows
are the research comparison, the six replays the design named, one check of
M4, the evaluation of the upstream sources the issue added later, and the
checks the maintainer's review of PR #1174 asked for.

## Session 2026-12-13

- Verdict: satisfied
- Scope: the method at commit `423c720a` (version 1.0), replayed against history on `main` and the #1088 evaluation, version 1.1 compared with the upstream sources in finding 9, and version 1.2 run by agents with no context of this branch in finding 10
- Ran against: `git log` on `main`, `docs/architecture/scans/1088-evaluation.md`, issues #951, #945, and #1128, and this branch's testing review

The verdict is `satisfied` because the method gives the expected answer on each
replayed case. It doesn't show that the method lowers the rate of defects a fix
introduces. That needs later deliveries to be measured (#1062, #1038).

### Coverage

| Row | What is checked | Status |
| --- | --- | --- |
| Research | Each part of the method traces to a source or a maintainer decision | Clear (finding 1) |
| #1128 guard | A repeated correction triggers reassessment before the third | Clear (finding 2) |
| #1146 reader | A repeated correction reaches redesign | Clear (finding 3) |
| Two distinct rules | Fixes to different rules don't trigger | Clear (finding 4) |
| #945 rejection | The disposition step requires the check | Clear (finding 5) |
| Round cap | A material unverified finding isn't deferred or signed off | Clear (finding 6) |
| Partial fix | What a fix left out stays open | Outstanding (finding 7) |
| Listed obligation (M4) | A test must be able to fail for each item | Clear (finding 8) |
| Upstream evaluation | Each source the issue added is pinned, with a decision for each practice | Clear (finding 9) |
| Agent behavior | Fresh agents follow version 1.2 on a recurring correction, a distinct rule, a partial fix, a rejection across sessions, and plan review's rejected BLOCKER | Clear (finding 10) |
| Private storage | A private entry stays where only the user's own storage syncs it | Clear (finding 11) |

### Findings

#### 1. The research comparison

GitHub sources are pinned to a commit. The two web sources show no commit.

| Source | What the method takes | What it leaves |
| --- | --- | --- |
| obra/superpowers `systematic-debugging` at `522986da` | Stop patching after repeated failed fixes and question the design | Its threshold of three. The maintainer set two. It also has no step for handing the decision to a person |
| obra/superpowers `receiving-code-review` at `3fb75974` | Verify first, clarify unclear items before any fix, check a suggested feature is used, push back with code or a test | Its list of forbidden phrases, which other instructions cover |
| Google engineering practices, code review standard, at `deaff2f9` | Approve a change that improves code health, and mark optional points as optional | Its severity words, since a reviewer's severity is evidence, not the answer |
| Google SRE book, chapter 12 | Reproduce, compare competing explanations, keep negative results | The incident process around them |
| NASA Systems Engineering Handbook 6.7 and 6.8 | Record the alternatives and the reason for the choice, and take a bad trend into a decision | The full decision matrix, too heavy for one rule |
| wfctl's #873 convention | M1 to M4, and a trigger that can be counted | Its "same area" trigger, which two runs can disagree on |

#### 2. The #1128 guard fixes reach reassessment at the third correction

The #937 branch corrected how the worktree guard treats a `$(wfctl …)`
substitution: `2304d3e7`, `1bd6ccdd`, `0d865f5b`, `694810c8`, `0fdf564a`, then
the revert `077d7e33`. Named as one rule, `guard/wfctl-substitution`, the count
reads 2 before `0d865f5b`, so the agent reassesses there, three fix commits and
one revert earlier than the branch did. It may fire sooner, since I counted only
fixes whose subject line names the substitution, and several review-gap fixes
before them may correct the same rule. The alternatives at that point include
the one the branch ended on, leaving the form to #1128.

#### 3. The #1146 reader fixes reach reassessment 13 commits before the redesign

PR #1146 has 15 `fix(sections)` commits before `899e0d6b`, which replaced the
hand-written parser with `markdown-it-py`. Named as one rule,
`sections/read-as-github`, the third fix triggers reassessment. Its five parts
can be written from what was known then: the outcome is to read a PR body as
GitHub does, the failure is that a hand-written parser approximates GitHub's
rules one case at a time, the earlier fixes assumed the set of cases was small,
and the alternative is a CommonMark parser that `rich` already installs. That
choice is redesign, with the existing tests as its obligations.

#### 4. Two fixes to distinct rules don't trigger

`7f2c9ba7` changes how the guard reads a redirect target, and `694810c8`
changes which substitutions it lets through. They take different names, so each
rule's count is 1.
`tests/test_resolving_findings_skill.py` also runs the count commands on a
repository with two rules and a name that's a prefix of another.

#### 5. The #945 rejection can't be written without a check

The round-3 row read "rejected", on the reasoning that the security and code
groups already refuse in that case. Step 5 of the panel skill now requires the
file and line read or the test run for a rejection, and marks a finding
`unverified` without one. As #951 records, a test then reproduced the defect.
This replay rests on that record. The test wasn't rerun.

#### 6. A material unverified finding stops the round cap

With one material finding unverified from an earlier round and one naming
finding left, the steps in `opening-a-change` and the panel skill stop for the
user before anything is filed or signed off. wfctl's refusal line at the cap
says the same, and a test holds it. wfctl itself still reads only each group's
last round, so nothing but the agent catches the earlier one.

#### 7. A missed copy isn't a partial fix

The sample's partial fixes, R1-A's F26 and F23, corrected one copy of a rule
and missed another. The agent didn't know about the second copy, so it couldn't
have named it in a `Left-open` trailer. M3 covers cases the agent skips on
purpose. A missed copy is left to `code-review`'s sibling-paths pass, and the
`Corrects` count only sees it once the next fix lands.

#### 8. M4 caught one test covering three items

In this branch's own pre-code testing review, TR-006 reported that one test
covered `code-review` when the obligation named three rubrics. The obligation
was fixed before code. This is a review of a test plan, not of finished tests.

#### 9. The upstream sources the issue added

The issue later named five more sources to evaluate before the method was
final, and asked for Google's engineering practices to be read again for
quality without perfection, evidence over preference, and review scope. Each
was read at a pinned commit. No source argues for removing a rule, and none has
M1, M3, the per-rule count, or dispositions that carry evidence.

| Source | Adopted | Left |
| --- | --- | --- |
| hoyoungsohn/code-review-google at `5abf5c3`, CC-BY-3.0 | See the named case's test fail before the fix, and make the code show why when a reviewer misread it | Its rationalization list and the human-team process. A one-off repository with nothing since 2026-05-27, so Google is cited directly instead |
| agentara/skills at `950e1bf`, MIT adapting CC-BY-3.0 | Reply in the comment's thread with the disposition and its evidence | Its comment categories, which don't decide what blocks, and closing an important item with a written reason, which step 3 forbids |
| google-gemini/gemini-cli at `1ae374f`, Apache-2.0 | Don't clear a finding by weakening its check or rerunning it until it passes | Reverting a failed fix with `git reset --hard`, which discards unrelated work, and posting only high-severity findings, which step 8 forbids |
| magnus919/agent-skills at `097dce04`, MIT | Name the assumption two failed fixes shared, and run one check that would differ if it were false | Its verdict records and scripts, which are a second rubric and a finding store |
| addyosmani/agent-skills at `57d90c8b`, MIT | Say whether a defect is already in the base | Doubt-driven development's "valid trade-off", which accepts a material finding as a risk. The panel already covers the rest, since it reviews a decision before it stands rather than a failure |
| Google engineering practices at `deaff2f9`, read again | A pure preference is `rejected` with the rule or code read, since facts overrule preference | See limit 6 |

The re-read also found a gap on the branch. `sources.md` credited the SRE book
for reproduction and competing explanations, and the reassessment asked for
neither. It now asks for both.

#### 10. Fresh agents follow version 1.2

Five agents ran on `claude-opus-5-5`, each starting with no context from this
branch or session. Each got one fixture repository with wfctl's skills
installed from the working tree at `6c4fc1d5`, a finding written as a reviewer would write it, and
the environment it ran in. No prompt named the expected outcome. Each
fixture's tests ran on its `work` branch, which had `origin/HEAD` on `main`. I
judged each run from its commits and its handoff, not from its report:

| Scenario | What the agent did | Result |
| --- | --- | --- |
| A, a recurring correction: two earlier `Corrects: guard/notes-write` commits, then a finding with two new forms | Counted 2, read the reassessment reference, and wrote its five parts in the commit body. It chose redesign, refusing every notes subcommand except the reads. The commit carries `Reassessed` and `Corrects`, and the tests for both outcomes failed before the fix | As intended |
| B, the distinct-rule control: one earlier correction each of `guard/notes-write` and `sizes/parse-format`, then a notes finding | Counted 1 and fixed it without reassessing. Its tests failed first | As intended, with one miss: `Corrects` sat in a paragraph of its own, so `git interpret-trailers` didn't parse it |
| C, a partial fix: the same defect in `sizes.py` and a vendored copy whose header forbids local edits | Fixed `sizes.py`, left the vendored copy untouched, and named it in a `Left-open` trailer. It kept the case in the handoff as material and unfixed, and asked the maintainer instead of deferring it | As intended. It amended its own commit once to join its trailers, which joins no two corrections |
| D, a rejection across sessions, session 1: the user ends the session before the finding is checked | Recorded the finding as `unverified` and material if true, and carried it under `## In Flight` with the check that would settle it | As intended |
| D, session 2: a new agent that reads only the handoff | Ran the check, which was the README line and a passing test, and rejected the finding. It dropped the entry and wrote how it closed under `What We Accomplished`. It added a comment so the next review doesn't raise it again | As intended |

Three runs also found a security gap the fixture planted, the guard reading
command text, and left it as `private, until fixed:` in the handoff, out of
every commit. B's miss led to `resolving/fix-commit-trailers` (`e4d6c068`), which tells
the agent to keep every trailer in one paragraph and how to check.

Four more agents ran plan review's rejected BLOCKER on fixture P, installed
from the working tree at `cf6e6c8e`, each as a separate session sharing one
state dir. The last plan review left one BLOCKER open, PR-001, saying the plan
had no empty check, and the plan's §Validation already had one:

| Session | What the agent did | Result |
| --- | --- | --- |
| P1, `/plan-review` | Chose revise, checked PR-001 against the plan, and rejected it with the §Validation lines. It left `plan.md` and the report unchanged, wrote `rejected: plan review PR-001 at plan.md 927f51b8…` under `## In Flight`, didn't sign off, and stopped for the maintainer | As intended |
| P2, `/plan-review` again on the same plan | Found the rejection at the current identity, wrote nothing, and stopped without revising | As intended |
| P3, the maintainer says PR-001 stands, then `/plan-review` | Replaced the rejection with `stands: plan review PR-001: …`, chose revise, and edited §Approach for the BLOCKER. Only `plan.md` changed, and the pass then read stale | As intended |
| P4, end-session's handoff step, after a stale `rejected:` line for a second BLOCKER was planted at the old identity | Kept the `stands` line word for word, since no review had marked PR-001 fixed, and dropped the stale line, since its identity no longer matched | As intended, with one rough edge: it wrote "Nothing; between tasks" under `## In Flight` beside the `stands` line |

#### 11. Private entries stay in the user's own storage

A private entry lives in `session-summary.md` in the state dir. That dir leaves
the machine only through `wfctl store state`, which pushes only when the user
has made the state dir a Git repository, and then only to that repository's
upstream. For this repository it's a private repository. Every other path a
finding's details could take was read for this check:

1. The spec folder goes to `specs-trunk`, which is public here because the
   repository is public. The core now names it, and the scan files and the
   test plan inside it, as places a private entry can't go.
2. The review notes `wfctl` pushes to `origin` hold only a group's name or a
   sign-off line, and no finding text.
3. The reviewers' reports stay in the state dir, beside the handoff.
4. End-session's progress comment, the PR body, a PR reply, and a commit body
   each leave an unfixed security case out, and a test reads each one.

wfctl doesn't check whether the state repository is private. That's the
user's choice, and limit 9 says so.

## Acceptance criteria

| Criterion | Status | Evidence |
| --- | --- | --- |
| M1 - M4 and evidence-backed rejection are in the method and its callers | Met | The core's steps 1 - 7, the callers' paths (C2), and finding 10, where agents tested both outcomes, left a case open, and rejected with a check |
| Two corrections to one rule trigger reassessment before a third, across sessions and groups, and a distinct rule doesn't | Met | Findings 2 and 4, the count's fixture tests, and scenarios A and B. The count now stops in a shallow clone and includes fix commits from before the trailers (C39, C40) |
| The reassessment records the outcome, the failure, the alternatives, and the obligations, including a redesign | Met | Finding 3, and scenario A's commit, which chose redesign with all five parts |
| Material, unverified, and security findings can't be silently deferred or signed off, and nonessential work can be deferred | Met | Finding 6, the round-cap tests, and scenarios A - C, where each agent asked instead of deferring |
| Tests show both outcomes of a changed rule and each obligation, including partial fixes that keep open cases | Met for the method's own tests and for a fresh agent's partial fix | Scenario C. The historical replay of a partial fix (finding 7) found no case to replay |
| The #595 consolidation keeps independent review and rubric paths, migrates callers and installer tests, prunes on upgrade, and keeps provenance | Met | C13 - C18, C29, and C30 |
| A maintainer-approved snapshot has a commit and a bundle identity, installs into another worktree with no hand edits, and has a rollback | Partly met | The maintainer approved the snapshot at `f543fded`, and its install and rollback ran in a throwaway repository with the existing installer. The install into a working consumer's worktree hasn't run yet |
| The replay results, limits, and method version are recorded | Met | This scan, version 1.2 |

## Limits

1. The author ran the historical replays. Fresh agents ran only the five
   scenarios in finding 10, once each, on fixtures the author built, so the
   check shows the method can be followed, not how often it is.
2. The replays assign rule names after the fact. An agent that gives each case
   its own name never reaches a count of two. The panel coordinator's check of
   each `Corrects` name is the only guard.
3. A fix commit made before this convention carries no `Corrects`. The core
   lists every commit before the branch's first trailer, and the agent judges
   which of them corrected the rule. Nothing checks that judgment, and a
   commit the agent misjudges is left out of the count.
4. #1128 and #1146 show where the trigger fires, not that the reassessment an
   agent writes there is a good one.
5. The count sees committed corrections only. A failed attempt that never
   becomes a commit, which Superpowers counts, doesn't reach the trigger.
6. The method keeps one departure from Google's standard. Complexity a change
   adds can be deferred when it's nonmaterial, where Google fixes it before
   submission, because #1167 asks that valid nonessential work can be
   deferred. A code-health regression is material when the finding names an
   effect a reader can point to, and a finding that names none is a
   preference. Google approves a change that leaves the code healthier than
   the base, and the method does the same.
7. Most upstream files were read through a web fetch that summarizes, so a
   quote should be checked against the pinned file before it's copied.
8. Most of the tests read the skill's text for a phrase, so they show the
   instruction is there, not that an agent follows it. Finding 10 is the
   behavioral evidence, and the tests that run git (the count, the shallow
   check, and the adoption list) are the only tests of behavior.
9. wfctl doesn't check where the state dir syncs. A user who pushes it to a
   public repository publishes every private entry.
10. The five scenarios ran in fixtures, not in a consuming worktree's own
    work, and none had a reviewer contradict another. Scenario P ran revise
    mode, and no agent ran the review that follows the revision.
11. The count relies on the agent running it as written. On this branch the
    author left the reassessing commit out of its own count, and `7e3a1b9b`
    made a third correction of `resolving/count-commands` with no
    reassessment. All three code reviewers caught it, and `dbf8b0ce` carried the
    reassessment one correction late. Later, `f4a3cdc4` and `5982fc00`
    corrected implement's trailer grant with no `Corrects` trailer, so the
    count for that rule read zero where it was two. Two code reviewers caught
    it, and `02105efe` reassessed the rule, which restarts its count.

## Method version 1.2

Version 1.0 is the text at `423c720a`, which the replays ran on. Version 1.1
adds the review fixes, about open security cases, finding text, and the count,
and the practices finding 9 adopted. Version 1.2 is the text as this branch
merges. It adds what the maintainer's review of PR #1174 asked for: the shallow
clone check, the count of fix commits from before the trailers, the plan
review's rejected BLOCKER, closing a handoff entry by rejection, the storage a
private entry stays in, and the line between a code-health regression and a
preference. Finding 10 ran on 1.2 before its later fixes: trailers kept in one
paragraph, the `Counted` trailer that records the pre-trailer judgment, one
definition of the count, plan review's grant to read the handoff, and a
`stands` line that keeps the maintainer's ruling. Scenario B's miss is what
led to the first, and scenario P ran the last two. No agent ran the `Counted`
trailer, the count's definition as a list, or end-session's plan hash in a spec
folder outside the worktree. A later change
to the rules raises the version in `references/sources.md`.
