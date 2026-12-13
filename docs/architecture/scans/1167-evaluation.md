# Evaluation scan for #1167

This scan records how wfctl's method for resolving findings was built and what
happened when known cases were replayed through it. The method is the
`resolving-engineering-findings` skill, now at version 1.1. The coverage rows
are the research comparison, the six replays the design named, one check of
M4, and the evaluation of the upstream sources the issue added later.

## Session 2026-12-13

- Verdict: satisfied
- Scope: the method at commit `423c720a` (version 1.0), replayed against history on `main` and the #1088 evaluation, and version 1.1 compared with the upstream sources in finding 9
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

## Limits

1. The author ran the replays, not an agent that hadn't seen the answers.
2. The replays assign rule names after the fact. An agent that gives each case
   its own name never reaches a count of two. The panel coordinator's check of
   each `Corrects` name is the only guard.
3. Fix commits made before this convention carry no `Corrects`, so a branch in
   flight starts its count at the next fix.
4. #1128 and #1146 show where the trigger fires, not that the reassessment an
   agent writes there is a good one.
5. The count sees committed corrections only. A failed attempt that never
   becomes a commit, which Superpowers counts, doesn't reach the trigger.
6. The method keeps two departures from Google's standard. Complexity a change
   adds can be deferred when it's nonmaterial, where Google fixes it before
   submission, and the five materiality items leave out a general "code
   health" item. We kept both because #1167 asks that valid nonessential work
   can be deferred, and a code-health item can't be counted, so it would
   reopen rounds without end. The maintainer can revisit either.
7. Most upstream files were read through a web fetch that summarizes, so a
   quote should be checked against the pinned file before it's copied.

## Method version 1.1

Version 1.0 is the text at `423c720a`, which the replays ran on. Version 1.1 is
the text as this branch merges. It adds the review fixes, about open security
cases, finding text, and the count, and the practices finding 9 adopted. No
replay covers what 1.1 added. A later change to the rules raises the version
in `references/sources.md`.
