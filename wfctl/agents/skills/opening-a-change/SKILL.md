---
name: opening-a-change
description: 'Write the description before opening a change, from the template the repository already ships. Use when about to open a PR, create a pull request, raise a change, push a merge request or a patchset. Use before reaching for `gh pr create`, `glab mr create`, or `git push` for review. Layers the description step over finishing-a-development-branch, which still owns the integration decision.'
---

# Opening a change

A repository that ships a change-description template wrote it for two authors
and only reaches one. A human opening a pull request in a web UI gets the
template prefilled; `gh pr create --body-file` writes whatever it is handed and
never looks. The template is not optional guidance that an agent may substitute
its own summary for — it is the project's stated answer to *what a reviewer
needs*, and it is on disk.

**Announce at start:** "I'm using the opening-a-change skill to write the
description from this project's template."

## Order

`finishing-a-development-branch` owns the integration decision and everything up
to the push. This skill owns the body. Run that skill first, unmodified —
`.agents/skills/finishing-a-development-branch/SKILL.md`. It verifies the tests,
detects the environment and determines the base branch, and its Option 2 ends at

```bash
git push -u origin <feature-branch>
```

Pick up there. Two notes on running it from here:

- A reader who said "open a PR" has already answered its Step 4 menu. Do not ask
  the four options again — take Option 2 and run the rest.
- Its Step 1 still applies in full. A description written against a failing suite
  describes something that does not work yet.

Then this skill runs in this order: the review panel (Step 1), the pre-open
checks with `/pre-open`, and only then the body (Steps 2 - 5). The pre-open
checks read the branch after the review groups commit their fixes, and what
they find can change the body.

## Step 1: Run the review panel

A repository has one or more review groups, and every change runs all of them
before its PR opens. List them in the order they run:

```bash
wfctl review groups
```

```text
security  reviewing-security  s1 s2 s3 claude
code      code-review         c1 c2 c3 claude
```

Run each group, in that order, with
`.agents/skills/fanning-out-code-review/SKILL.md`, over every commit wfctl
lists for the group's run, before you open the template. Security and code
always come first, and a group the repository adds runs after them.

Run every group on every change, with no condition that skips one, including
the change that looks too small to need it. Skipping a group because this
particular diff seemed trivial is a decision made silently, on each run, by the
only party with an interest in the answer. That is what this step
removes, with no exception for a small diff.

It is a step here rather than a phrase in that skill's description because a
description is matched against what a reader said, and in an unattended run
nobody says anything. A panel is most worth running when a change is about to
be opened, and that is when nobody is there to type "review this". The
discovery mechanism that works for a human can't fire here.

**Commit each group's fixes before the next group starts.** The security group
commits its fixes. The code group reviews the result, so a security fix that
breaks something reaches a reviewer before it reaches `main`. wfctl records
commits, not the working tree. If a group's fixes are still uncommitted, the
next group reviews a tree that its run record doesn't describe.

**wfctl refuses the PR until every group has reviewed the newest commit.** The
worktree guard refuses `gh pr create` and `gh pr merge` while any group has
commits it hasn't reviewed, and lists those commits under each group. Each group
runs once per round, in order. A fix the code group commits is a new commit the
security group hasn't reviewed, and so are the security group's own fixes. The
security group reviews both in its next run. Security doesn't run again before
code starts. Each run is short, since a group's run covers only the commits
since its last complete run.

**A group the trunk marks `"when": "first"` runs once, before the rounds.**
`wfctl review groups` lists it ahead of security and code. Run it once, commit
fixes for what it finds, and then start the rounds of security and code, which
review those fixes. It isn't part of the loop that repeats each round, since
after its one review later commits don't need it. `wfctl review start` refuses
the other groups until it has reviewed. If it can't run, such as when its CLI
isn't installed or its hourly limit is used up, tell the user and ask them to
sign off on that group alone. If they say to, run `wfctl review sign-off
--group <name> --head <sha>`. Don't ask for an ordinary sign-off instead,
since that one also skips security and code.

**wfctl stops a group after the repository's round cap.** `wfctl review start`
counts each group's runs in the issue's open delivery, or since the latest
sign-off if that's later, and refuses one past `review.rounds`, which is 4 by
default. A delivery is a piece of work on an issue that the user authorized. When
`review start` refuses, stop and do what the refusal says: read the commits it
lists, tell the user what it asks for, and then ask which of these they want:

1. **More review of this work.** `wfctl review authorize rounds <count> --delivery
   <number> --reason "<why>"` adds rounds for every group to the open delivery.
2. **A new delivery.** `wfctl review authorize delivery <number> --reason
   "<why>"` starts every group again at round 1. It fits when this branch is work
   of its own, such as the issue's second PR.
3. **Accept the commits unreviewed.** `wfctl review sign-off --head <sha>`, with
   the branch's head commit, covers every commit no group reviewed.

Before anyone signs off, check whether older reviews are missing from that
refusal. It can leave out another branch's reviews if wfctl was upgraded partway
through an issue with more than one branch, or if it says "at most" and "record
which branch". In either case, read each group's latest reports on every branch
for the issue, including merged and deleted ones. wfctl keeps them under each
branch's folder, beside the one `wfctl state-dir` prints. Tell the user which
commits those reports cover and which findings are unresolved, so they can
decide with the full picture. Do this wherever a step below asks the user to
sign off, too.

Run the one they choose, with the numbers from the refusal and their reason.
Claude Code asks them to approve it before it runs. The first two mark no commit
as reviewed, so start the group's next round afterwards. Don't offer a sign-off
as the way to get more review, since it lets the commits merge without one.
In a sign-off, the sha is how the prompt shows them which commit they're
signing off on. When the first group is the one at the cap, the refusal names
`wfctl review sign-off --group <name> --head <sha>` instead, so ask for that
one. A sign-off gives each
group `review.rounds` more rounds, and the first of them reviews the commits
the sign-off covered. A sign-off of the first group alone, with `--group`,
gives no group more rounds. The agent shouldn't run any of these commands
unless the user asks. In a host that can't ask first, the guard refuses them,
so the user runs the command in their own terminal.

**Under auto-approve, the round cap ends the review instead of the run.** When
`review start` refuses at the cap and its second line says auto-approve is on,
don't ask the user. If that line names `wfctl review start <group>`, another
group still has rounds left: run that group's next round and file nothing yet.
In every round before the cap, don't defer a blocker, a security finding, or a
material finding: fix it on this branch. If the fix doesn't belong on this
branch, stop and ask the user, who decides whether to fix it first in a
separate worktree. Once the line names `wfctl review agent-sign-off`, do these
steps instead:

1. Read each group's last round. If any report has a blocker, or the security
   group reported any finding, stop and ask the user to sign off with `wfctl
   review sign-off --head <sha>`, without filing anything. Do the same if a
   group reported a blocker or a security finding you didn't fix in any round
   since the user's last sign-off, since each round reviews only the commits
   since the round before, and a deferred finding doesn't show up in the last
   one. An issue on a public tracker can describe an exploit before its fix
   ships, so a security finding is never filed on this path. Stop the same way
   for a material finding that wasn't fixed or couldn't be checked in any
   round since the user's last sign-off, since an issue doesn't resolve it.
   Stop the same way when `test-plan.md` or `testing-review.md` holds a
   question only a person answers, whatever its priority. That's each open
   question Step 4 asks the body to name and no `answered:` line closes: an
   open `Escalations` entry, an `escalated:` row or a `not written:` row under
   `Implementation`, a walkthrough or review that wasn't run, an item under
   `Open clarifications`, or an open testing review finding whose `Decides`
   field names who decides, such as an `exemption claimed` outside the policy.
   An `answered:` line closes a question only when it names the person the
   `Decides` of the question it closes names, or the maintainer, as the test
   plan contract says, so a line naming anyone else leaves the question open.
   An exemption outside the policy closes only once the plan cites the
   maintainer's accepted record, as the testing policy requires. A record
   doesn't close it while the last `accepted` line in its `Log` is the
   agent's, which reads `by the agent under auto-approve, with no person
   asked`, since no person has accepted it yet. A review finding that the
   change departs from the testing policy stops it too. Filing an issue for
   one of these doesn't answer it, and the agent's sign-off would let the
   change merge with the question still open. For an open question, ask the
   person who decides it for their answer, since a sign-off doesn't answer it.
2. File an issue for each other nonmaterial finding you didn't fix, outside
   the security group, through the `writing-an-issue` skill as
   agent-initiated. A finding you rejected isn't filed. The skill drafts the
   body from the repository's issue template or the shared format. Link each
   issue in its finding's row of the disposition table. This path never passes
   `--security`. If `writing-an-issue` judges a finding from any group to be a
   security finding, it hands the finding back unfiled. Stop and ask the user,
   and don't sign off.
3. Run `wfctl review agent-sign-off --head <sha>` with the branch's head
   commit.
4. Name the sign-off's commit and the issues you filed in the PR body, in the
   section Step 4's routing rule names.
   `wfctl check-body` reports a body with no line naming the sign-off and its
   commit together. It can't tell which issues you filed, so listing them is
   yours to check.

The command refuses when a group still has rounds left, when a group's last
run didn't complete, or when a group's last completed run reports a blocker
or any security finding. It also refuses when wfctl can't show that this branch
ran every one of those rounds. Another branch for the issue may have run some, or
reviews and sign-offs from an older wfctl may not record who did. And it refuses
when this branch ran reviews under an earlier name that the user hasn't signed
off on. Each refusal says what to do next. A blocker or a security finding stops the run
even after you fix it, and so does a second agent sign-off. The guard leaves the
agent's command alone, so it runs in auto mode too.

**None of the panel's output goes in the description.** That covers every
finding, whether you applied it, accepted it, or rejected it, and it covers the
disposition table, the roster, and any line saying the panel ran. It holds for
the first body and for every push after it.

The disposition table from the panel skill's Step 5 goes to the person you are
working for, in the conversation. Report one table covering every group, one
row per finding, naming each reviewer by its id and model, such as `s3 codex`.
They can overrule a disposition, and they do that in the conversation. A
finding you applied is a commit on this branch, which the diff already shows. A
finding you did not apply was a decision made with that person, and it is
theirs to carry further.

On MarinVentures/pfms#680 a description that carried the panel gained a row
with every review round until it held 15, 12 of them findings already applied,
and the maintainer asked that the body not mention the panel at all. So the
description is for the change, and the panel is not part of the change.

Leave an unfixed security case out of the description, unless the maintainer
says where to put it, as `resolving-engineering-findings` step 6 says.

Any other finding you did not apply can still be something a reviewer of the
change needs to know, and then it is written about the code rather than as a
finding. A rejected one becomes an open question ("Should `resolve` fall back
to the main checkout when the manifest is missing?"). A deferred one becomes a
follow-up you are deliberately leaving, with whether it was filed. Both go
where the template keeps open questions and follow-ups, and neither names the
panel or a reviewer.

**The guard checks that the panel ran, and it reads wfctl's records, not
yours.** Before wfctl kept review records, the only trace of a panel was one
report per reviewer, which the coordinating agent filed in a folder outside the
tree. A check that those files existed would have been worthless, since the
same agent wrote them about its own work. Their presence showed only that a
folder was filled, not that a panel ran. Now wfctl decides which commits each
run covers, which reviewers it expects, and whether each report counts, and the
guard reads that record (`review-covers-unreviewed-commits`).

The question that decided whether the rule became a check is
`a-rule-is-expressed-as-a-check`'s. **Keep it a quotation.** A summary of it
drifts into a criterion the record does not have, such as "visible in *any*
artifact" or "an artifact a reader can reach". A drifted summary of this
particular test inverts its verdict rather than blurring it. The record also
doesn't ship with this skill, so its words have to be quoted here, or nobody
reading this skill can see them:

> is a violation of it visible in an artifact the work already produces?

> *Already produces* is the load-bearing half. It excludes a check that needs an
> artifact invented so that it can be checked, and it includes the reply, the PR
> body, the diff and the tree — which is where every violation above was
> observed.

A report the agent wrote about its own work, in a folder outside the tree,
answered no, so the rule stayed prose. A run record that wfctl writes, with
the reports wfctl judges against it, answers yes, so the rule is now the
guard's check.

Findings you apply change the branch. **Commit them**, re-run the verification,
and push again before Step 5 — `git push` moves commits and not a working tree,
so an uncommitted fix leaves the PR opening from the commit that still has the
defect. A recorded verdict binds to the tree it ran against, which your fix has
moved, so the verification is re-run after the commit rather than before it.

Once every group has reviewed HEAD, run `/pre-open` before you open the
template. It runs `wfctl pre-open`, which runs the checks that need the final
branch and lists every problem together. Fix each problem under `to fix`,
commit, and run it again. A problem under `needs a person` stops an attended
run for the user. Under auto-approve, it goes in the body (Step 4).

## Step 2: Find the template

It is a file in the repository:

```bash
find . -maxdepth 3 -name .git -prune -o -type f \
     \( -ipath '*pull_request_template*' \
        -o -ipath '*merge_request_template*' \) -print
```

Four details, each of which has already produced a wrong answer once:

- **`find`, not a list of paths with globs in it.** Under `zsh` a glob matching
  nothing aborts the whole command line, so the lookup reports *no template* in
  a repository that has one.
- **`-ipath`, not `-iname`.** GitHub's multi-template layout puts the files in
  `.github/PULL_REQUEST_TEMPLATE/`, named `bug.md` and `feature.md` — basenames
  that match nothing. GitLab's `merge_request_templates/` is the same shape.
  Matching the path finds them; matching the name finds the directory instead.
- **`-type f`.** Without it the multi-template *directory* is itself a hit, and
  the next step tries to read a directory as a template.
- **`-name .git -prune`.** `-not -path` filters the output but still walks the
  object store, which is slow and can surface a blob that happens to match.

Case-insensitive throughout: the same file ships as
`pull_request_template.md` and `PULL_REQUEST_TEMPLATE.md` in about equal numbers.

`.github/` wins over `docs/` and the repository root, which win over a match
anywhere else.

Then read it. **All of it, before writing a line of the body.** The sections it
asks for, the order it asks for them in, and the instructions inside its comment
blocks are the specification for what you are about to write.

This skill does not carry a section list of its own, and must never grow one. A
second copy of the project's sections would be a copy to keep in sync, and the
copies that fall behind do not announce themselves — they contradict the file
that is actually installed.

If several templates match, ask which one this change is; a repository with a
`PULL_REQUEST_TEMPLATE/` directory has deliberately made that a choice.

## Step 3: If there is no template

State the shape you are using rather than refusing or improvising:

```
No change-description template in this repo. Using the default shape:
Summary (with Before / After under it) · Capabilities delivered ·
Limitations and decisions · Validation · Engineering details · Related work.
```

Then fill those seven as Step 4 says, leaving out Before / After, Capabilities
delivered, Limitations and decisions, and Engineering details when they have
nothing to say, the way the shipped template's omit lines describe. The panel's
findings went to the person in the conversation, with or without a template.
The one thing from Step 1 that can land here is a finding already rewritten
about the code, as an open question under Limitations and decisions or a
follow-up under Related work.

`wfctl install-config github` seeds a real template — say so once, and do not
block on it.

## Step 4: Fill every section

- **Every section the template has, in its order, except the ones it lets you
  leave out.** A section whose comment has a line starting `Omit this section
  when` is one the template lets a change leave out: leave it out when the
  condition holds, and answer it when it doesn't. Every other section gets an
  answer, and one you have nothing for gets "None" or "N/A", never silent
  deletion, which reads as an answer. A template with no such line, such as
  one seeded by an older wfctl, has every section answered.
- **Lead with the outcome.** The template's summary section says what problem
  the change solves, what it delivers, and why it matters. If the change set
  out to meet a success criterion and missed it, name each unmet success
  criterion in one line there too, such as "Duplicate detection found 8 of 15,
  short of the 13 of 15 target", so the shortfall is the first thing the
  reader meets. An acceptance criterion the change deferred to another issue
  counts as unmet, so name it there with the issue. The section for
  limitations and decisions gives the detail. A change that set no target,
  such as an evaluation answering a question, says what it found instead.
- **Route every disclosure a reviewer decides on to one section.** That means
  each unmet success criterion, each material risk, each decision made under
  auto-approve, such as the agent sign-off and each record the agent accepted,
  each problem `wfctl pre-open` lists as needing a person, and each open
  question. Put them under the template's section for limitations and
  decisions, such as Limitations and decisions. In an older template without
  one, use Additional Context, and in a template with neither, use its last
  section. The summary still names each unmet success criterion in one line.
- **Report the evidence the change produced, and nothing collected to fill a
  section.** The methods the change applied, such as its tests, its test plan,
  or a formal verification it ran, decide what evidence exists. The body
  summarizes that evidence; never collect a metric, run a benchmark, or do
  research only to fill a section. Each kind of evidence below belongs in the
  body only in its row's case:

  | Information | Include when |
  | --- | --- |
  | Research effort, time, or token cost | The evaluation measures engineering effectiveness or resource consumption, or an existing obligation requires it. |
  | Expected vs. actual metrics | The change has measurable success criteria. |
  | Formal verification | A design or verification method the change applied produced results: report the properties checked, the bounds, the results, and the limits. |
  | Mutation testing | The testing strategy or the approved test plan calls for it. |
  | Performance benchmarks | Performance is an objective or a material risk. |
  | Architecture visuals | A drawing helps explain a decision, or an existing policy requires one. |
  | Deployment actions | A reader has to do something to deploy or migrate. |

- **Keep every disclosure `check-body` requires outside HTML comments and
  `<details>` blocks.** `check-body` counts a disclosure only in the text a
  reader sees without expanding anything, so a reason or a slug inside a
  collapsed block reads as missing. Collapse only supporting detail, such as
  method notes, long tables, or command output, and never a limitation, a
  risk, or a decision nobody approved.
- **A `## Review Panel` section is an older template, and it gets "N/A".**
  `install-config` writes a template once and never touches it again, so a
  repository seeded before this skill changed still carries that section, and
  its comment block still asks for the disposition table and refuses "N/A".
  Step 1 overrules that comment. Deleting the section would read as an answer,
  and filling it would put the panel in the description; "N/A" does neither.
  The template is the project's file to change, not yours. The same goes for a
  checklist item or a comment block that asks for findings under Limitations
  and decisions, or under Additional Context in an older template: leave the
  item unticked and write nothing from the panel.
- **A comment naming `conversation-response-shape` as the owner of the
  form-selection table is an older template too.** That skill no longer ships
  with wfctl, and the seed-once rule above means the pointer was never updated.
  The table is in `choosing-a-drawing.md`, which "Choosing a drawing" below
  links, so read it there, and leave the template's wording for the project to
  change.
- **Answer the comment blocks; then delete them.** They are instructions to the
  author, not part of the description. Placeholders in brackets are replaced,
  not left.
- **Tick only what you actually did.** An unticked box is information a reviewer
  can act on. A checklist ticked wholesale is worth less than an empty one,
  because it now has to be verified line by line.
- **Evidence comes from the branch, not from your session.** `git log`, the
  diff, the issue and the test output — the reader has none of your context, and
  the parts of it that mattered are the ones already written down.
- **Render literal output where the template asks for a before/after.** The CLI
  line as it printed, the record as it is shaped, the error as it read. A
  sentence describing a string is longer than the string and less certain.
- **Pick the drawing's form from the table, then read the template for its
  notation.** `choosing-a-drawing.md`, linked from "Choosing a drawing" below,
  is the single home for which form the material calls for. Whether that form ships as ASCII or as mermaid is the
  template's question, and its answer is conditional rather than a default:
  mermaid where the reader is at a desk and a layout engine should do the work,
  ASCII where the drawing has to survive a phone or a terminal, and ASCII where
  placement carries grouping, alignment, or counts positioned to be compared.

  **Position that carries meaning is a reason to stay in ASCII, not something
  to re-draw.** A layout engine assigns position itself, so the distinction is
  not preserved and not recoverable. Where the distinction never rode on
  position — a glyph, an arrowhead, a line style — a class carries it across:

  ```
  classDef terminal stroke-dasharray: 4 3
  class R2,R3 terminal
  ```

  A chain is the case that goes wrong quietly. Where one does render as
  mermaid, it is `flowchart LR` with the chain as edges and **no `subgraph`** —
  grouping the levels reads as the obvious translation of the nesting, and an
  edge leaving a grouped box drags its members out of the group.
- **Give every agreed criterion as met or open.** Read `agreed-scope.md` in the
  `FEATURE_DIR` that `wfctl feature-paths` prints, or the issue when nothing is
  saved. Name each acceptance criterion in it. For one that's met, name the
  evidence, such as a test or a walkthrough, in the template's section for
  validation. For one that's open, say what's missing in the section for
  limitations and decisions. A clean review or a passing suite isn't evidence
  for a criterion it didn't look at. End with why the delivery is enough and
  what would justify more work.
- **List each scope decision.** `scope-changes.md` in the same folder has a row
  for each change to the issue that somebody settled. Put each `editorial`,
  `amended`, and `declined` reason in the section for limitations and
  decisions, word for word, and say who decided the last two and where. Do the
  same for an `agreed` row that the maintainer decided. The body is the only
  place they'd see an amendment nobody made. `check-body` reports any reason
  the body is missing.
- **Copy the branch's design exceptions into the body.** `wfctl arch none` and
  `wfctl step none` write each exception to `exceptions/` in the spec folder,
  which a reviewer can't see. Run `wfctl feature-paths`, read every file under
  `exceptions/` in the `FEATURE_DIR` it prints, and put each reason in the body,
  word for word. Where the template has a section that asks for them, they go
  there. If a section of the template has a `Contexts` line, copy the `Contexts`
  line from `design.md` into it, and list each per-context "no" under it with
  its reason. The skill names the line and not the section, since a repo's
  template names its own sections. Otherwise, put them where the template's
  comments ask for the change's reasoning. `check-body` reports any reason the body is missing.
- **Copy each plan sign-off's reason into the body, beside the exceptions.**
  `wfctl step sign-off plan.plan-review` accepts a plan edit without a review,
  and it can clear an open BLOCKER. Its section sits in the spec folder's scan
  file, which a reviewer can't see, so the body is where a person reads why.
  The command prints each reason when it runs, and `check-body` names any
  reason the body is missing, word for word.
- **Name each open question the test plan and its testing review leave in
  the body.** The implementing agent records its open questions in
  `test-plan.md`, and the testing reviewer records its open findings in
  `testing-review.md`. A reviewer can't see either file. Run `wfctl
  feature-paths` and read both in the `FEATURE_DIR` it prints. Name each of
  these and say what it asks:
  1. A `Case evidence` row that says `escalated:`, such as a late case the
     testing policy can't take.
  2. A `Case evidence` row that says `not written:`, or a walkthrough or
     review that wasn't run.
  3. A `Gaps` row that says `escalated:`.
  4. A row in either table that says `escalated as <E id>`, with the plan's
     `Escalations` entry it points to.
  5. An `Escalations` entry nobody has answered, even when no row points to it,
     such as one written at planning time, and each item under `Open
     clarifications` that isn't itself an `answered:` line. A question with an
     `answered:` line under `Open clarifications` from the person the `Decides`
     of the question it closes names, or the maintainer, is answered, and the
     body copies each `answered:` line whole, with the person and where they
     said it, since nothing checks who wrote the line and the reviewer reads
     only the body.
  6. Each finding still open in `testing-review.md`, with its ID and who
     decides it, where its `Decides` field names one.
  7. Each obligation the plan marks `escalated`, with its `Escalations` entry,
     since the person its `Decides` names decides it.
  8. Each obligation the plan marks `withdrawn`, with its reason, since the
     maintainer decides whether the reason holds.
  9. Each obligation the plan marks `accepted risk`, with the person and
     where they accepted it, since an agent wrote the disposition and the
     maintainer confirms the person accepted the risk.
  10. Each obligation the plan marks `exemption claimed`, with the policy
      rule it claims, since the maintainer confirms the claim at the PR, as
      the testing policy says.

  Item 2 says what wasn't verified, and item 10 is a testing exemption
  claim, so both go under the template's section for validation, such as
  Validation, or Test Details in an older template. Every other item waits on
  a person's decision, so it goes under the section for limitations and
  decisions with the other open questions, following the routing rule above.
  Name each item once, in one section. Without a validation section, item 2
  and item 10 go under Limitations and decisions too, or Additional Context in
  an older template, and under the template's last section when it has none
  of these. These come from the plan, not from the review panel, so they
  belong in the description.
- **Copy each problem that needs a person into the body.** `wfctl pre-open`
  lists them under `needs a person`, such as a record nobody has accepted.
  Under auto-approve the run doesn't stop for them, so the body is where the
  user meets them. Name each problem by its subject, the first word of its
  line, such as the record's slug. Put them in the section the template offers
  for decisions left to the reviewer, such as Limitations and decisions, or
  under Additional Context in an older template that has none, and under the
  template's last section when it has neither. `check-body` reports a subject
  the body doesn't mention.
- **Name each record the agent accepted.** Under auto-approve, the agent
  accepts the records its branch adds with `wfctl arch agent-accept`, and
  nobody approves them during the session. The record's `Log` line says so in
  the diff, and the body is where the reviewer reads it first. Name each slug
  in the section the routing rule above names, for example "The agent
  accepted `decision-x` under auto-approve." `check-body` reports any it
  leaves out.
- **Name the issue in the form the tracker parses** — GitHub `Closes #123`,
  Jira `Fixes PROJ-45` — not the key written into a sentence. This is the one
  attribute Step 6 cannot set: it lives in the body or nowhere, and it is what
  links the change to its issue in the tracker's own panel. Where the template
  has a section for it, that section's rules govern the details and this bullet
  stops here.

## Choosing a drawing

When to draw and which form to pick are in
[`choosing-a-drawing.md`](../design-levels/references/choosing-a-drawing.md),
which `writing-an-issue` links too. Read it before filling Before / After. This
section keeps the one rule that applies only to a PR body.

**A change that only rewords or reorders text takes no drawing.** A reworded
paragraph has no set, location, count, or branch for the reader to hold, and the
diff already is the before and after. The only thing left to draw is a
paraphrase of the new text, which repeats what the summary already says.
So leave Before / After out when the template's omit line allows it, or write
`N/A` in an older template that has none. At most, write one high-level line
naming the new order when a document was reorganized. A text edit that changes a rule the text
states, such as a skill's branching instruction, is not this case; the rule has
a before and after, and it is drawn like any other. The test is what the change
does and not how much of it there is, so a one-line code change that flips a
branch still earns a drawing.

## Step 5: Open it

Write the body to a file and pass the file. `--body` on a shell line mangles
newlines, backticks and anything a diagram needs.

Write the description to `/tmp/pr-body-<branch>.md`, with this branch's name
written out, such as `/tmp/pr-body-622-security-review-panel.md`. Then run two
separate commands, and read the first one's output before running the second:

```bash
wfctl check-body /tmp/pr-body-622-security-review-panel.md
```

```bash
gh pr create --title "<subject>" --body-file /tmp/pr-body-622-security-review-panel.md
```

**Run `gh pr create` on its own, exactly in this shape.** The worktree guard
checks the branch before any part of the command runs. It refuses
`gh pr create` chained after another command, such as a commit, a push, or a
`cd`, since that command could change the branch after the guard checked it.
For the same reason, it refuses a command substitution such as
`$(git branch --show-current)` anywhere in the command. It also refuses an
environment prefix such as `NO_COLOR=1`, since the guard's own `git` and `gh`
calls don't see that variable. That's why each command writes the path out in
full rather than building it from the branch name.

**Outside the repository, and the path is not decoration.** A description written
into the worktree is an untracked file, so the tree it describes stops being clean
the moment it exists — and the verification finding below then reports `tree has
uncommitted changes` about the description itself, on a branch that verified clean
a second earlier.

**The branch is in the filename for the same kind of reason.** Two worktrees
cannot be on one branch, so this collides with nobody; a fixed `/tmp/pr-body.md`
is one file every concurrent session writes, and the damage lands in the gap
between the two commands above — yours is checked, theirs overwrites it, and `gh`
uploads a description nothing validated and nobody wrote for this change. Write
the path out in each command rather than carrying it in a shell variable. A
shell doesn't outlive the command it ran, and an empty variable points `gh` at
the current directory.

A scratch directory your harness already gives you is better than either, since
it is unique per session without deriving anything. Use it where you have one,
and write its path out the same way.

### When the guard refuses

The guard prints a `✗` line with the reason, and each kind of refusal has one
response:

- **Commits no review covered.** The guard lists them under each group. Go back
  to Step 1 and run the groups it names, then open the PR again. If
  `review start` refuses a group at the round cap, ask the user which of its
  three choices they want, or under auto-approve sign off yourself, as Step 1
  says.
- **The review check failed.** Something stopped the check from reaching an
  answer, such as a `gh` call that timed out or a record it couldn't read. Stop
  and tell the person, naming the error the refusal printed. Don't retry the
  command in another spelling. The refusal notes that a person can run the
  command in their own terminal, where the hook doesn't run, and that is the
  person's call.
- **Run this from the checkout on the trunk branch.** The command acts on
  another branch's pull request, and a worktree opens and merges only its own.
  Leave that pull request to the checkout on the trunk branch.
- **A record contradicts the branch's "no boundary moved".** The branch
  changes a level-2 record, and its own spec folder still says no boundary
  moved. The record is the answer now. Run the `rm` command the refusal prints,
  change the body's boundary answer to yes and name the record, then open the
  PR again.
- **An accepted record edited without its `Log`.** The branch changes an
  accepted record that's on the trunk, in one of three ways, and you fix each
  one yourself:
  1. It `edits <path>, an accepted record, with no amended line`. Append the
     `amended` line the refusal prints, saying what changed and why. If the
     decision itself changed, undo the edit and write a new record that
     supersedes it instead, as `architecture-decisions` describes. Then run
     `wfctl arch check-accept <slug>`, and fix what it lists, such as an older
     record's missing drawing, before you ask the user to accept it.
  2. It `changes or deletes a Log line` the record had on the trunk. Restore
     the trunk's `Log` lines and append new lines after them.
  3. It `edits <path> and also marks it` superseded, retired, or rejected.
     Undo the edits outside the `status` field and the `Log`, since a record
     that ends keeps the text it had.
- **A record nobody has accepted.** The branch changes a level-2 record that is
  still `proposed`, or amends an accepted one, listed as
  `(amended, not accepted since)`. Under auto-approve, first run `wfctl arch
  agent-accept <slug>` on each record this branch adds, and name each one it
  accepts in the body. `agent-accept` refuses a record that was on the trunk
  before the branch, so it never accepts an amendment to one. Then run `wfctl
  arch check-accept <slug>...` with every record you'll ask about, and fix what
  it lists. Stop and ask the
  person to accept each amended record, and to accept or reject each record
  still `proposed`, including every one the command refused. If they say to
  accept them, run `wfctl arch accept <slug>...` once, naming every record they
  agreed to and no other. Claude Code asks them to approve each command, so one
  command means one prompt. Don't run the person's accept on your own reading,
  since that ruling is theirs.
- **Any other refusal**, such as a chained command or an environment prefix,
  names the shape it refused. Run the command in the shape this step shows.

`check-body` reads the drawings against `choosing-a-drawing.md`, the shared
home for which drawing to use, which "Choosing a drawing" above links. It knows one thing and says so: a fenced
block with columns aligned by hand *and* a cell that outgrew its header is
tabular content, and tabular content goes in a table. That combination is the
one the reader rejected on #208 — the fix was replacing the fence with a
markdown table, and the accepted drawings in the same body are hand-aligned too,
which is why alignment alone is not the finding.

**Its other finding is not about the file.** A `verification:` line says the
repository declares a definition of done and no record of it passing covers this
tree — never run, failed, left inconclusive, or taken against a commit the branch
has since moved off:

```
verification: unverified — run `wfctl verify`
verification: failed — 1 of 3 at a1b2c3d: pytest -q
verification: stale — verified at a1b2c3d, HEAD is e4f5a6b
verification: light pass at a1b2c3d; the PR needs a full pass — run `wfctl verify`
```

The check reads the record of the full `verify` list. A repository can also
declare a light list, a subset such as the tests for the changed files, which
runs after each review fix. A light pass at HEAD isn't enough to open a PR,
and the last line above says so. Once the PR is open, CI runs the full suite
on every push, so a light pass at HEAD is enough and the line goes away.

Run `wfctl verify`, then read the body check again. It is not a gate and there is
no flag to silence it: a change that should ship unverified ships unverified, and
the line is the record that it did. A repository that declares no definition of
done never prints it.

**A third finding names a design exception whose reason the body is missing.**
The spec folder and the body carry two copies of the same answer, and they
disagree. Usually the body is missing the copy and Step 4's exceptions bullet
fixes it. When the copies say different things, work out which one is wrong
from the code, the plan, and the domain model:

- In an attended session, recommend which copy to fix and why, and let the
  person decide.
- In an unattended run, fix the wrong copy and carry on. The design question
  was answered once already, so this is a clerical fix.

**A fourth finding reads the pre-open step.** A `pre-open:` line says the
checks haven't run on this tree, a problem is left to fix, a problem that needs
a person is missing from the body, or a check couldn't finish:

```
pre-open: not run on e4f5a6b — run `wfctl pre-open`
pre-open: stale — checked at a1b2c3d, HEAD is e4f5a6b — run `wfctl pre-open`
pre-open: 1 to fix: owns-a-thing — do what `wfctl pre-open` printed for each, then run it again
pre-open: the body doesn't mention pre-open-is-pipeline-step, which needs a person
pre-open: the pre-open checks couldn't finish: git diff failed: bad revision
```

For the first three, run `/pre-open` and then read the body check again. If a
subject is missing, add it to the body, as Step 4 says. If a check couldn't
finish, stop and tell the user what it printed, since running the checks again
rarely helps.

This is the only check on the road every change takes, which is why it is here.
`wfctl verify` was called from one place — `speckit-implement` step 9c — and that
runs only when the pipeline runs, so the bug fixes and copy edits `design-levels`
sends around the pipeline were certified by nothing but the agent that wrote them
(#236).

It exits 1 when it finds something and gates nothing; the point is that the file
exists before `gh` reads it, so the check is available at all. Outside a wfctl
repo, or with no `wfctl` on `PATH`, skip it — the rule is in the skill either way.

The body only. The sidebar is Step 6 and is deliberately not a flag on this
command: a flag dropped from an invocation cannot be observed as missing, and
this step reports done the moment the PR exists. A step can be observed as
unfinished. That is the whole reason the two are separate.

## Step 6: Fill the sidebar

`gh` sets no attribute on its own. A body can be perfect and the change still be
absent from every board, filter and milestone the issue it closes already sits
on — the description is what a reviewer reads, the attributes are how anyone
finds it to read.

**Read them off the issue rather than inferring them from the diff.** Someone
already made this triage decision; re-deriving it from what the change touches
puts `documentation` on a bug fix, because the fix edited prose.

```bash
gh issue view <issue> --json assignees,labels,milestone,projectItems
gh pr edit <pr> --add-label <name> --milestone <title> \
  --add-assignee <login> --add-project <title>
```

Copy the set across whole. A label the change earns in its own right is added to
that set, never swapped in for it.

**An empty field on the issue is not an answer to copy.** An unassigned issue is
not a decision that the PR has no owner, so that case is `--add-assignee @me`.
An issue bare in every field is the same shape — triaged by nobody rather than
triaged to nothing — and copying it faithfully produces exactly the unfindable
change this step exists to prevent. Treat it as the no-issue case below: decide
the triage rather than inherit it.

**A change that closes nothing still has a source.** Read the set off the issue
it is filed under — the one in `Related` naming the work this belongs to. Falling
back to an empty sidebar because no issue carries a closing keyword is the same
omission this step exists to catch, arriving through a gap in the instruction
rather than through a dropped flag. Where the change answers to no issue at all,
triage is a decision you are making rather than one you are copying: make it, and
say in the description that you did.

`--add-project` takes the project's title and works on a Projects v2 board, but
it only *adds* the item. The board's "item added" workflow then writes the
default status, which is the backlog column — so a PR opened for review lands
behind the issue it closes, which is already in progress. Set it deliberately:

```bash
gh project item-list <project> --owner <owner> --format json --limit 200 \
  --jq '.items[] | select((.content.number//0)==<pr>) | .id'
gh project item-edit --id <item> --project-id <pid> \
  --field-id <status field> --single-select-option-id <option>
```

**Never reshape the Status field to make room for a column.**
`updateProjectV2Field` takes the option list whole rather than appending to it,
and rewriting it regenerates every option id — which silently clears the status
of every item on the board, not only the ones you meant to touch. Add the column
in the project UI. If it has already happened, the values are recoverable: each
item's content carries a `ProjectV2ItemStatusChangedEvent` timeline, and the last
one per item is the status it held.

**Reviewers are the one field with nothing to copy from.** An issue has no
reviewers; a change does, and `gh pr create` requests none. Who a repository
wants reading its changes it has already recorded somewhere — a `CODEOWNERS`
entry, a review bot the org installed, a line in the contributing guide — and
those arrive on their own. Request whoever that leaves out, and nobody the
project has stopped using: a reader dropped for cost is not restored because the
flag still accepts the name.

```bash
gh pr edit <pr> --add-reviewer <login>     # "@copilot" for Copilot
```

`--add-reviewer` takes a user or team login, and a review bot installed as a
GitHub App is neither — it subscribes itself and cannot be requested by name. On
a repository whose readers are all of that kind, an empty reviewer field is the
finished state, and the way to know which kind you have is to look at a PR you
did not touch.

Then read it back — with the check where it is available, and by eye where it
is not:

```bash
wfctl change check <pr>
```

It reports every field the issue carries that the change does not, plus any your
repository named in `change_check` in `wfctl.json`, and stays silent about
everything else. `⚠` is a finding, `✓` a field it verified. Exit 1 means this
step is unfinished.

This exists because the paragraph above it was skipped across several worktrees
(#302). A run that copied the sidebar and a run that did not produced the same
observable state, so nothing disagreed. Now something does.

**`ℹ No \`fields\` verb for changes` is not a pass, and it is the answer you
should expect first.** It means the tracker's backend declares no `fields` verb
for changes, so the check read nothing and exited 0 — and *no ordinary command
tells you*. The GitHub backend is built into wfctl and declares it, so on GitHub
the line means the wfctl you ran is older than the verb, and upgrading wfctl
fixes it. A custom backend's `.agents/trackers/<name>.json` is the repository's
file, and nothing refreshes it: `doctor` does not look inside it, and
`tracker-check` prints the `verbs` section only, never `changes`, which is the
half this reads first. Add the verb to that file and run
`wfctl tracker-check <name>`.

Until then, and in any repo whose backend declines the verb, do the read-back
by hand. This is the instruction the check replaces, not one it
retired:

```bash
gh pr view <pr> --json labels,assignees,milestone,projectItems     # copied
```

The copied set is done when it matches the issue's.

Neither form reaches the two below, which are not copied from anywhere:

```bash
gh pr view <pr> --json closingIssuesReferences,reviewRequests,latestReviews
```

**Reviewers: every login you requested appears in one of the two lists.**
`reviewRequests` is the *pending* list and clears the moment a reviewer submits,
so a name missing from it is either done or was never asked; `latestReviews`
tells them apart. Neither list being empty is the check — a bot that reviews
every PR fills `latestReviews` whether your own request landed or not, so the
comparison is against the names you chose, not against zero.

**The linked issue: `closingIssuesReferences` answers only for a GitHub
tracker.** It holds GitHub issue links, so a repository tracking work in Jira or
Gerrit reports it empty for a body that named its issue correctly, and reading
that as unfinished fails the change for doing the right thing. Where the tracker
is something else, the keyword is verified by reading the body — the tracker's
own link, if it draws one, is not this field.

An empty sidebar here is this step unfinished, not a PR that happens to have no
attributes.

## Red flags

- "The description no longer mentions the panel, so Step 1 is optional." The
  step is not reached through the body and never was; what the body stopped
  carrying is the panel's output, not the requirement to run the panel over
  every change.
- Any mention of the review panel in the description, on the first body or on a
  push after it. That includes a status line such as `Review panel: s1 ✓ s2 ✓
  s3 ✓`, a roster, a findings table, and a single finding of any disposition.
  The table goes to the person in the conversation, and a question a reviewer
  needs is asked about the code.
- Skipping a group, or starting the code group before the security group's
  fixes are committed. The guard will refuse the PR either way, and the group
  that ran early reviewed a tree that has since changed.
- Retrying a refused `gh pr create` in another spelling. The `✗` line names why
  the guard refused it, and a spelling that gets past the check opens a PR that
  the review record marks as unreviewed.
- Running the panel after the PR is open, because the diff is easier to point at
  there. The findings then arrive against a change reviewers have already been
  asked to read, and every fix lands as a commit pushed after they started.
- Composing a summary first and checking the template afterwards. By then the
  body exists and the template becomes something to reconcile against rather
  than the thing being filled.
- "The template is boilerplate for this change." The sections a change makes
  look like boilerplate — usually Before / After and the test details — are the
  ones a reviewer cannot reconstruct themselves. A change that only rewords
  text is the one exception for Before / After, and "Choosing a drawing" says so.
- Reporting a green suite as the test evidence. A negative case checked by hand
  — the new check failing when the fix is reverted — is the half that gets
  skipped, and the only half that proves the check works.
- Editing the template because a section did not fit. The template is the
  project's file; a change to it is its own change, argued on its own.
- "The PR is open, so the step is done." The body is what a reviewer reads; the
  attributes are how anyone finds it to read. PR #179 was opened by an agent that
  had read this skill in the same turn and landed with none of the issue's four,
  because the sidebar was an argument on someone else's command rather than a
  step of its own.
