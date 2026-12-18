---
name: 'speckit-orchestrate'
description: 'Read pipeline state after a speckit step completes, then auto-advance or surface the next command based on the step auto flag.'
allowed-tools: Read Write Bash(wfctl status*) Bash(wfctl ask*) Bash(wfctl resume*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl scope check*) Bash(wfctl scope save*) Bash(wfctl scope record*) Bash(gh pr list*)
---

## Steps

0. **Session gate** — before anything else, including the spec lookup below.

   Run `wfctl status --json` and read `session_open`. If it is `false`, read
   `session_holder` to decide which of the two refusals to display:

   | `session_holder` | Display | Then |
   | --- | --- | --- |
   | `"none"` | "No wfctl session for this branch. Run `/start-session` first." | Stop |
   | `"other"` | "No wfctl session for this conversation — this branch has no session open for it right now. Run `/start-session`." | Stop |

   **Two strings, because the two states have different remedies.** The first
   says nothing has ever run here. The second says something is running here and
   it is not you — the branch is fine, and a reader sent to look at it is sent
   to the wrong place. `/start-session` clears both; only the second is a
   takeover.

   `session_open` and not `session_started`. The old field answers "has a session
   ever run on this branch", is true from the first `start` event and is never
   rescinded — so gating on it caught a branch's *first* session and let every
   later conversation walk through (#200). It is still in the payload and still
   correct for the question it answers; do not read it for this one.

   Stop the same way if the command exits non-zero or the payload carries no
   `session_open` at all, displaying what it printed. A gate that proceeds on a
   missing answer is not a gate, and the missing answer is the likelier failure:
   outside a git repo `status` exits 1 before it prints a payload, and a wfctl
   predating #200 emits `session_started` and neither of the new keys.

   Stop means stop: no checks, no analysis, no recommendation offered first. A
   run that reaches a conclusion here leaves it in scrollback and nowhere else.
   `wfctl start` is what opens the event log every later view reads, so without
   it `/end-session` has no run to summarize and the next session on this branch
   reads an empty state dir and reports "first session on this branch" — true of
   the state dir, false of the branch (#117).

   **What this catches is every session, and still not every run.** The gate
   now sees a conversation that skipped `/start-session` on a branch that has
   already had one, which `session_started` could not (#200). What it does not
   fix is *when* it fires: every pipeline step invokes this one as its **last**
   instruction, so a step meets the gate after its work is done rather than before it, so a
   refusal there names a session that should never have started and cannot undo
   what it already wrote (#201).

   **A caller that presents no identity is not refused.** `session_holder` reads
   `"unknown"` and `session_open` mirrors `session_started`, so a repository
   nobody wired up sees exactly the gate it saw before this existed. That is
   deliberate. The identity comes from `WFCTL_SESSION_ID`, or from the session
   variable of the agent `WFCTL_AGENT` names, and a host with neither presents
   nothing, so treating its absence as a refusal would regress every unwired
   repo at once.

   Name `/start-session`, not `wfctl start`. Both clear this check; only the
   first also refreshes the skills mirror, loads the architecture contract and
   reads the handoff. And do not run either one yourself to clear your own
   gate: opening a session is `/start-session`'s job, and doing it from inside
   a read hides from the user that the step was skipped.

1. **Sub-issue scoping** — after `wfctl` has resolved the spec dir, not instead
   of it.

   `resolve_spec_dir` does the `delivery.md` key scan itself since #120: exact
   branch dir, then key glob, then the feature whose Issue Grouping Map names
   this branch's issue key. That is the whole list — ancestry was a fourth leg
   until #263 and is not one now (`a-branch-is-claimed-not-inherited`), because
   where a worktree was cut from is the same fact whether the base was chosen or
   mistyped. This step no longer hand-rolls that search.

   **The failure mode to watch is a false positive, not a false negative.** This
   step used to warn that resolution "can report 'no spec dir found' and default
   to `brainstorm`" — loud, obviously wrong, harmless. What actually bit was the
   opposite: the ancestor leg returned a *different* feature's dir, and `wfctl
   status` reported that feature's `46/46 done — open PR` on work that had not
   begun. Quiet, plausible, and it says ship it.

   Which means: **`(no spec dir found)` is now an answer, not a gap to close by
   guessing.** Read `spec_dir` off the payload the gate above already fetched —
   `null` there is the resolver saying no feature claims this branch. Do not go
   looking for one, and do not re-run `status` for it.

   It has one remedy, and it is a command rather than a search: a sub-issue of
   an epic is claimed by that epic's Issue Grouping Map, which
   `/speckit.decompose` writes. Until the epic has decomposed, nothing claims
   the branch and `null` is the correct answer — say that, rather than treating
   it as a lookup that failed.

   A resolved dir whose key is not this branch's is now one thing only: an epic
   whose grouping map names this issue. That is a claim somebody wrote, so its
   task counts are the epic's and the scope below is yours to apply.
   **Compare the two issue keys, never a key against a directory name.** Take
   the leading key off `spec_dir`'s basename and the leading key off the branch,
   and compare those:

   ```
   branch 120-spec-dir-ancestor-is-foreign
   spec_dir  .../wfctl-specs/120-spec-dir-ancestor-is-foreign

     "120-spec-dir-ancestor-is-foreign" vs "120"   → differ   ✗ wrong: every
                                                                own feature
                                                                reads claimed
     "120" vs "120"                                → same     ✓ owned
   ```

   Same key means the branch owns the feature — stop here, the steps below are
   not for it. Different keys mean an epic claimed it, and then:
   - Its `delivery.md` row for this issue key carries the `Tasks` range. That is
     this sub-issue's scope; spec/plan/tasks/decompose are done at the epic
     level.
   - For a GitHub-backed repo, `gh pr list --head {current-branch}` is a cheap
     non-blocking nicety — an open/merged PR means the sub-issue is past
     `implement`; report that instead ("PR #N open, awaiting review" / "PR #N
     merged — story complete"). Skip this check for other trackers; the six
     standard verbs don't include a by-branch change lookup.
   - No PR found (or non-GitHub tracker) → next command is `/speckit.implement`
     scoped to that task range, not `/speckit.brainstorm`.

2. Run `wfctl status` and display the output so the user can see the updated pipeline position.

3. Run `wfctl resume`. It re-infers the step and records the advance — neither
   of which the read below does.

   **If it exits non-zero, display its output and stop.** A read that follows a
   command which failed is a read of a state nobody established.

   **If it prints a `scope:` line, settle that before step 4.** The issue
   changed since the branch agreed to it, or wfctl couldn't tell. Do what
   `.agents/skills/resolving-engineering-findings/references/agreed-scope.md`
   says for that state, and confirm it with `wfctl scope check`. Then go on to
   step 4, unless that page says to wait. Don't run `wfctl resume` again, since
   wfctl counts each run that changes nothing toward a stall.

   You are not compensating for a gate here. A step whose evidence does not
   satisfy it reports that in the payload step 4 reads — the reason lands on the
   step, and `next_command` names what unblocks it rather than what the gate
   would refuse. `resume` and `status` are two renderings of one inference, so
   there is no answer step 3 has that step 4 lacks.

4. Run `wfctl status --json` and read `next_command`, `auto`, `stall`,
   `attention`, and `warnings` off the payload, and the current step's `reason`
   and `remedy` with them.
   Not `$(wfctl state-dir)/next-step.md`: that file is written once per
   `resume`/`next` and holds whatever was true then, observed 2.5 hours stale
   during #114. `--json` re-derives from the artifacts on disk at the moment
   you ask. Nor step 0's payload: `resume` ran between the two reads, which is
   the whole reason this one is taken again.

5. Branch on the result:

   **On every branch, when you need something from the user, write the question
   to a file in your scratch folder with your file tool, and run
   `wfctl ask --from <file>`.** Never type the question into a shell command, such as
   `echo`, since the shell runs any command in backticks inside it. Keep it to
   one sentence, and put any options in your message. Then end your message with the same question, ending in
   a question mark. The command holds the run until the user replies. If you
   skip it, wfctl only has your last message to go by. It misses a request with
   no question mark, such as "Let me know which one you want", and under
   auto-approve it then sends you on without an answer. Don't ask whether to run
   the next command, since the question stops the run until the user replies.

   Before you write the question, read
   `.agents/skills/start-session/references/asking-the-user.md` and follow it.
   When `attention` or a stall stops the run, show the line wfctl gives first, and
   then ask for the decision that way. A detail that starts with `waiting for a
   reply` is already an open question, so don't write it again.

   **Every branch below displays `warnings` first, and none of them changes
   because of it.** Each entry is a problem a check found after its step had
   passed (`check-rework-loop`). Display it as `⚠ {step}: {reason}`, or
   `⚠ {step}.{pass}: {reason}` when `pass` is not null, with its `remedy` under
   it where there is one. Then take exactly the branch you would have taken
   with an empty list. A warning never holds the run, so under `auto: true`
   the `EXECUTE_COMMAND` line is still emitted. Displaying it is the point:
   this is the one place an unattended run shows a problem found after a gate,
   and `wfctl status` is not a view the loop reads.

   **Story complete** (`next_command` is `null`):
   - Display: "Story complete — open PR or run `/end-session`."
   - Stop.

   `pre-open` is the last step, so `null` comes only once every review group
   has reviewed HEAD or a person has signed off, and then the pre-open checks
   have run on HEAD with nothing left to fix. A finished `implement` is not a
   finished story. While a group still has unreviewed commits, `review` is
   current and `next_command` names `/fanning-out-code-review`. After that,
   `pre-open` is current and `next_command` names `/pre-open`. The branches
   below run both like any other step.

   **`stall` is not `null`** — after the story-complete check above, and before
   `auto`:
   - Display: "Stopped — `{stall.step}` was attempted {stall.passes} times and
     changed nothing." Then `unchanged` as a list where it is non-empty, and one
     line saying this needs a person because re-entering the step has not moved
     the work.
   - Where the current step also carries a `reason`, display it and its `remedy`
     below that. The two answer different halves — the reason is what re-entering
     had to supply, and the stall is that re-entering has already been tried — and
     a stop that prints only the second sends the reader looking for a cause the
     payload was holding.
   - Stop. Do not emit `EXECUTE_COMMAND`.

   **After story complete, and before `auto`.** Both orderings are load-bearing.
   A finished story stops moving its artifacts by definition, so a run that ends
   and is then resumed reports a stall on the pseudo-step `complete` — announcing
   a stopped run on finished work inverts the one distinction this payload exists
   to draw. And a stalled run has `auto: true` with a `next_command` naming the
   step that just failed to make progress, so reading `auto` first sends the loop
   straight back into it, which is the defect (#332).

   You are not deciding this. wfctl counts the attempts, from the event log
   `wfctl resume` writes one line into per pass; the payload carries the verdict
   and this step renders it (`wfctl-counts-the-passes`). Do not keep your own
   tally of which command you emitted last, and do not treat the absence of
   `stall` as a reason to start one — a conversation cleared or compacted
   mid-run loses a tally like that at exactly the moment the bound is for.

   **A stall is not a blocked step**, and the two are told apart by which field
   carries the answer. A `reason` names something re-entering the step can fix
   once someone supplies it; a stall says re-entering has already been tried and
   changed nothing. Both stop the loop, and only one of them is worth trying
   again after a person looks.

   **`attention` is not `null`**, after the stall branch and before `auto`:
   - Display: "Stopped: `{attention.kind}` at `{attention.step}`: `{attention.detail}`"
   - Stop. Do not emit `EXECUTE_COMMAND`.
   - If the detail starts with `waiting for a reply`, the user hasn't answered
     a question you or an earlier session asked. Display the question once
     instead of the "Stopped" line, and stop. Only the user's reply closes it,
     so don't answer it yourself.

   `attention` names a hold that only a person can clear, such as a review
   past its round cap or a record the agent can't accept. Some of these leave
   `auto` set to `true`, so reading `auto` first would send the agent straight
   into a step it can't finish. The stall branch comes first because a stall
   explains why the run stopped moving, and `attention` reports the same stall
   with less detail.

   **`auto` is `true`**:
   - Strip the leading `/` from `next_command` (e.g. `/speckit.plan` → `speckit.plan`)
   - Output on its own line: `EXECUTE_COMMAND: {command-without-slash}`
   - Then invoke that command's skill in the same turn, before you end it.
     Printing the line and ending the turn leaves the run idle until someone
     asks whether it paused (#1009). Under auto-approve, the auto-continue Stop
     hook sends you back if you stop here, but starting the command yourself
     saves the round trip.

   **`auto` is `false`**:
   - Display: "Next: run `{next_command}` when ready."
   - Where the current step carries a `reason`, display it, and its `remedy`
     below it where there is one. `next_command` names the step to re-enter; the
     reason is what re-entering has to answer, and the remedy is how to answer
     it, which re-entering alone does not say. A step that reports blocked and is announced as merely
     "next" sends the loop back in to do the work again rather than to give the
     answer that was missing.
   - Stop.
