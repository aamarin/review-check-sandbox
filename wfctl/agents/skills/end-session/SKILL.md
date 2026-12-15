---
name: end-session
description: Use when finishing a development session - writes a session-summary handoff artifact, reconciles the issue tracker, and surfaces uncommitted work before the context is lost.
compatibility: 'Requires wfctl to be installed'
---

# End Session

You are ending the current development session. Produce a handoff good enough
that a fresh session (after `/clear`) can resume from the artifacts alone.

**Run every step below — do not stop at `wfctl end`.** Step 3 only writes an
*empty scaffold*; the session isn't ended until the summary is filled with real
data (step 4). Steps 1–5 and 8 are mandatory; steps 6–7 must be *offered* to the
user, who decides whether to commit and update the tracker. A scaffold left
unfilled is a failed handoff.

## When the input is `restart`

`wfctl hook session-restart` types `/end-session restart` into a pane whose
context window is full, and types `/clear` and `/start-session` once this turn
has recorded its stop. Nobody is at the prompt, and the context is about to be
discarded — so this turn is the handoff, and the only one. Three steps change:

**Unless the user typed the command, in which case whether the hook clears
after it depends on the notice they saw.** A pane held for outstanding subagents says to run
`/end-session restart` and then `/clear`, and it says both because the hook sends
neither: it records the hold, not a planned end, so the branch that would send the
clear is never reached. Write the handoff exactly as below — it is still the last
thing this context holds — and then tell the user what each of the two notices
means, since only they saw which one appeared. If it said subagents were still
running, they run `/clear` themselves. If it said `/end-session restart` recorded
no stop, the hook sends `/clear` and `/start-session` once this stop is recorded,
and a `/clear` from the user as well can wipe that `/start-session`.

- **Step 3 runs `wfctl end --continued`**, not bare `wfctl end`. A restarted
  session is one the next session carries on without being asked, and
  `/start-session` reads that from the stop this records. A bare `end` says the
  work was wrapped up, which is the opposite.
- **Step 4 is filled in full**, as on any other run, and its accomplishments,
  decisions and **Next Session TODO** are written for a session that will read
  nothing else. Add one line saying this was an automatic session restart and
  that the tree was left as found.

  **`## In Flight` is this path's section, and a stop the context forced is
  never "Nothing".** An attended close stops where the session chose to; this
  one stops mid-request with nobody at the prompt to re-ask. Write it first,
  whatever order it sits in on the page — it is the section nothing else can
  reconstruct, and the one a handoff cut short drops.

  The condition is what rules the empty answer out, not the word that was
  typed. Nothing here can tell the hook from a person typing the same input,
  and a person who types it at a clean stopping point has "Nothing; between
  tasks" as the true answer. Claiming otherwise would have them invent one.
- **Steps 6 and 7 are skipped.** Do not ask about committing or the tracker: the
  question would sit at a prompt nobody reads until `/clear` discards it. Leave
  uncommitted work uncommitted and the tracker untouched, and say so in the
  summary and the step 8 report.

Everything else runs as written, step 5 included.

Only the exact input `restart` does this. Any other input — none, a typo, a
sentence — is a normal end-session, so a mistyped argument cannot become an
unattended close. A person who types `/end-session restart` by hand gets the
same close as the hook; nothing here can tell the two apart, and it does not try.

## Workflow

1. **Capture the end timestamp** (used in the summary header; also the window for
   the git scan below):
   ```bash
   date -u +"%Y-%m-%dT%H:%M:%SZ"
   ```

2. **Scan this branch's work** to ground the summary in facts, not memory.
   `origin/HEAD` names the default branch when a remote is set; otherwise fall
   back to recent history so this never errors:
   ```bash
   BASE=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null || true)  # e.g. origin/main
   git log --format="%h %s" ${BASE:+${BASE}..HEAD} ${BASE:--20}   # branch commits, or last 20
   git diff --stat                                               # uncommitted changes in the tree
   git log -p ${BASE:+${BASE}..HEAD} ${BASE:--20} | grep -nE '^\+.*(TODO|FIXME)'  # TODOs added
   ```
   Read the commit subjects for what shipped, `--stat` for files touched, and note
   any new TODO/FIXME as follow-up candidates. The branch's own issue is already
   known — it's the branch key (`wfctl status` shows it), no scanning needed. If a
   commit subject says it *also* resolved another issue (your tracker's convention,
   e.g. GitHub `Closes #123` or Jira `Fixes PROJ-45`), note those as secondary
   issues to reconcile in step 7.

3. **Close the session and write the summary scaffold:**
   ```bash
   wfctl end
   ```
   This writes `session-summary.md` in the state dir (`$(wfctl state-dir)`) and
   prints what it observed:

   ```
   ✓ Session closed — implement 3/8 done, boundary answered, tree dirty.
     Summary: /Users/…/state/wfctl/<branch>/session-summary.md
   ```

   Three readings, no verdict. The scaffold it writes already carries them as
   `**Step**`, `**Boundary**` and `**Tree**` — leave those lines alone. They are
   what `wfctl` could see; the prose below them is what only you know.

   **It writes only when the file is absent.** A summary already there survives
   untouched, and `end` says so:

   ```
   ✓ Session closed — brainstorm, boundary unanswered, tree clean.
     Summary: /Users/…/state/wfctl/<branch>/session-summary.md
     ⚠ kept — this session wrote nothing; last modified 2026-09-05T22:14:03Z.
   ```

   On that line the file is **not** a scaffold, and `end` cannot tell you which
   of the two it is:

   - **A handoff**, written *for* this branch by `worktree-handoff` before any
     session ran on it. Its own first line says so. It uses its own shape, so
     the `**Step**` / `**Boundary**` / `**Tree**` lines are simply not in it.
   - **The last session's summary**, carrying those three lines filled with
     readings that are now hours or days old.

   Both are normal — a fresh worktree gets the first the moment it is created,
   and a long-lived branch like `main` gets the second on every session after
   its first. Read the file before step 4 either way, and take the `**Step**` /
   `**Boundary**` / `**Tree**` values from the `Session closed` line above
   rather than from the file, which is the one place the two cases need the same
   thing of you.

4. **Fill in `$(wfctl state-dir)/session-summary.md`** using the scan from step 2.
   Keep it concrete — this is the next session's starting context:

   ```markdown
   # Session Summary: {YYYY-MM-DD, today} — {branch}

   **End time:** {timestamp from step 1}
   **Step**: {from the `Session closed` line — already in the file if `end` wrote it}
   **Boundary**: {from the `Session closed` line — already in the file if `end` wrote it}
   **Tree**: {from the `Session closed` line — already in the file if `end` wrote it}
   **Focus:** {one line — what this session was about}

   ## What We Accomplished
   - {from commit subjects: what shipped}

   ## Decisions Made
   - {decision} — {why} (even small ones; future-you won't remember)

   ## Files Changed
   - `path` — {what changed} (from git diff --stat)

   ## In Flight
   - {the last thing the user asked, quoted — or "Nothing; between tasks"}
   - {how far it got: what ran, what came back, whether an answer was reached}

   ## Next Session TODO
   - [ ] {highest-priority next step}
   - [ ] {new TODO/FIXME found in step 2, if worth tracking}

   ## Blockers / Open Questions
   - {anything blocking, or "None"}
   ```

   **CRITICAL:** Fill every field with the actual data from step 2's scan — never
   leave `(fill in)` or template placeholders. No commits this session → "No
   commits." No blockers → "None."

   **In Flight is the only section about work that landed nowhere.** The other
   five describe something that already exists: commits, files, decisions the
   session reached, blockers it hit. Three of those the step 2 scan can rebuild
   on its own, and the other two the session can write from what it settled. A
   request it never got to is held by the turn writing this and by nothing else,
   which also makes it the first casualty of a handoff written in a hurry —
   nothing on disk is there to remind the writer it happened. A question asked a
   hundred seconds before the context filled had nowhere to land, so a correct
   handoff threw it away and the user re-asked it from memory (#397).

   Write it in the past tense, as a record of what was happening. **Anything
   that still needs doing also gets a `Next Session TODO` item** — that is the
   section `/start-session` step 8 quotes to name a first action, and a line
   here that reads as an instruction competes with it for that role. In Flight
   carries the context a one-line TODO cannot hold; the TODO carries the
   instruction.

   Then copy each open finding the last handoff carried under `## In Flight`,
   word for word, below this session's lines, including any entry that starts
   with `private, until fixed:`. That entry is a pointer with no details, so
   copy the pointer word for word and add nothing to it, since the handoff is
   stored with the rest of the state dir. `resolving-engineering-findings`
   keeps an open finding under `## In Flight` until it's fixed, filed, or
   rejected with the check that settled it, and rewriting the section from
   this session alone drops it.
   A reused branch name gets the earlier branch's handoff. That's why you judge
   only an entry that names this branch (`git branch --show-current`) or this
   feature, the last folder of the `FEATURE_DIR` that `wfctl feature-paths`
   prints, and carry every other entry word for word, including one that
   names neither.
   Leave an entry out only once its finding is fixed, filed, or rejected with
   the check that settled it. Then say how it closed in `What We Accomplished`:
   the commit, the issue, or the check and its result. For an entry that
   started with `private, until fixed:`, write the line as `private:`, its
   pointer, and the commit or issue that closed it, since a check can describe
   the case. For one rejected with its check, write `private:`, its pointer,
   and `rejected`, and give the user the check and its result in the
   conversation, so the handoff still says how the entry closed. Keep the line out of the progress
   comment in step 7. A `rejected: plan review`
   entry is the exception. It waits on the maintainer, so carry it until the
   maintainer signs off the plan or says the BLOCKER stands. If the maintainer
   said it stands, carry the `stands: plan review` line in its place, as
   `commands/plan-review.md` section 3 writes it. Drop a `rejected:
   plan review` entry once its `plan.md` identity no longer matches `cat
   <path> | git hash-object --stdin`, with `plan.md` in that `FEATURE_DIR` as
   the path, since plan review no longer counts it.
   The spec folder can sit outside the worktree, and a `cat` that finds no
   file still prints a hash, so read `cat`'s error before dropping an entry. Drop a
   `stands: plan review` entry once a plan review marks that BLOCKER fixed or
   the maintainer signs off the plan.
   A `deferred: plan review` entry is an exception too. Its finding is filed,
   but plan review reads the entry to know the finding is decided, so carry it
   until a plan review marks that finding fixed.

   "Nothing; between tasks" is a real answer and the common one. A session that
   ends at a clean stopping point had nothing in flight, and saying so is not
   the same as leaving the section unfilled.

   Do not add a status line. There used to be one — `in progress | complete |
   blocked` — and nothing could observe which of the three was true, so it was
   guessed and the next session read the guess as fact. Where the work stands is
   the `**Step**` line above, which was read rather than decided. Say what is
   unfinished in **Next Session TODO**, where it is a statement of intent and
   reads as one.

5. **Outward actions are asked for, attempted, and recorded — never skipped for
   want of a setting.** Step 7 below reaches outside the repo: a comment, a
   closed or new issue. wfctl does not decide whether those may run.
   Your host's permission layer does, and it refuses before wfctl ever starts
   (`wfctl-records-outward-actions-and-never-gates-them`). The same holds for a
   push, which this step tells you to record below. Step 6 commits and reaches
   nobody, as does writing the summary.

   **Ask as each step is written.** An attended session gets the question. A run
   where nobody answers takes the action rather than stopping on the question —
   there is no mode to read that says which of the two this is, and reading one
   would be the second permission system this replaced.

   **If the host refuses, report it rather than routing around it.** Reaching
   for `gh` or another client directly defeats the one gate that exists. What
   the refusal needs is a record, so the next session reads the step as
   unfinished rather than done:

   ```bash
   wfctl report-block issue-close --reason "<what your host said>"
   ```

   The name is `issue-<verb>` for a tracker write, which is the name `wfctl issue`
   records when that write succeeds — so a later successful `wfctl issue close`
   lifts the hold with nothing else typed. `push` for a push.

   **Record what wfctl cannot see.** `wfctl issue` logs its own writes, so a
   comment, a label or a close needs nothing from you. A push does — no wfctl verb
   performs one:

   ```bash
   wfctl report-action push       # after it succeeded
   ```

   A push leaves no other trace a restarted session can read: the summary is
   written in step 3, and `/clear` follows the handoff.

6. **Ask before committing.** If step 2 showed uncommitted changes, ask the user:
   "Commit these with a message referencing the active issue?" On yes, commit with
   a clear message (include your tracker's close keyword if it has one, e.g. GitHub
   `Closes #N`). On no, leave them as-is and note it in the report.

7. **Ask before touching the tracker.** Ask the user: "Update the issue tracker —
   close it (work complete), add a progress comment (partial), or skip?" Act on
   their choice with `wfctl issue` (skip silently if no tracker is configured or a
   verb is unsupported — `wfctl issue` no-ops in both cases). The branch's issue
   key is already known — `wfctl status` prints it. Verbs are backend-agnostic
   (GitHub, Jira, or a custom tracker):

   ```bash
   ISSUE=<branch issue key from `wfctl status`>

   # View first, then close only if still open. Idempotent: handles trackers that
   # already auto-closed the issue on merge, and those that don't — no tracker-
   # specific assumption needed.
   wfctl issue view "$ISSUE"
   wfctl issue close "$ISSUE" --comment "Completed this session."   # only if still open

   # If work is only partially done, leave it open with a progress note. Its
   # state is not yours to set here: `wfctl issue start` and `stop` carry that,
   # and a repo running the workmux lifecycle has already called them. Write
   # the note ("Partial progress: <what remains>") to a file first, since bash
   # runs any backticks or $(...) typed between double quotes.
   wfctl issue comment "$ISSUE" --body "$(cat <file>)"

   # Reconcile any secondary issues noted in step 2 the same way.
   ```

   An issue comment is public, so leave an unfixed security case out of it,
   including every `private, until fixed:` entry in the handoff, as
   `resolving-engineering-findings` step 6 says.

   **A progress comment follows the `writing-an-issue` skill's section
   "Commenting on an existing issue".** When the comment changes the issue's
   scope, a premise, its priority, or its dependencies, that section updates the
   issue body in the same step.

   **File new work through the `writing-an-issue` skill**, as agent-initiated
   when you decided it needs an issue, and as user-requested when the user named
   it. The skill searches for an issue that already covers the work before it
   creates one, and drafts the body in the repository's format.

   **If your host refuses one of these commands**, file the block step 5
   describes, under the verb's own name — `issue-close`, `issue-comment`,
   `issue-create`. A person who then takes the action outside wfctl lifts the
   hold with `wfctl report-action issue-close`; a later successful
   `wfctl issue close` lifts it by itself.

8. **Report:** session closed, summary written, whether the work was committed and
   the tracker updated (per the user's choices in 6–7), next steps, any blockers.
   **Name every outward action the host refused**, with the action and what the
   host said — a run that filed a block and a run that had nothing to tell anyone
   leave the same tracker, and only the report says which this was.
   If ending because context is filling, remind the user they can `/clear` and
   `/start-session` to resume from the summary.

   **Also report uncommitted specs when they live in a different working tree.**
   With a spec root outside the working repo, the spec dir is somewhere the user
   never opens, so uncommitted work there is invisible:

   Run `wfctl feature-paths` and read `FEATURE_DIR` from its output — the plain
   command, not `eval "$(…)"`, which the command's pre-approval would not match,
   costing an approval prompt every session. Substituting that real path:

   ```bash
   git -C <FEATURE_DIR> rev-parse --show-toplevel   # → SPEC_ROOT, or fails
   git rev-parse --show-toplevel                    # → THIS_ROOT
   ```

   Call those two outputs `SPEC_ROOT` and `THIS_ROOT` and substitute them below
   the same way you substitute `FEATURE_DIR`.

   Say nothing at all when the first command fails — the spec dir is in a plain
   directory, or this branch has no spec dir, and it fails identically for both —
   or when `SPEC_ROOT` equals `THIS_ROOT`, since step 6 already covered that
   case. Otherwise count the lines of
   `git -C <SPEC_ROOT> status --short -- <FEATURE_DIR>` and, if non-zero, add one
   line to the report naming `SPEC_ROOT` and the count. An absolute pathspec is
   correct here: it scopes the count to this branch's spec dir and excludes any
   sibling branch's.

   Compare the two `rev-parse` outputs, never `$FEATURE_DIR` against a toplevel
   directly — `rev-parse` resolves symlinks (on macOS `/var` → `/private/var`),
   so a direct comparison misfires. `status --short` rather than `git diff`,
   because a new spec dir is untracked and `diff` reports nothing on the most
   common case.

   **Report only.** Do not stage, commit, push, or delete anything in the spec
   root yourself, and do not offer to. The user can store or commit the files
   when they want to. What they can't do is notice that a directory they never
   open has uncommitted work in it, which is why the report line matters.

   When the spec root is a spec store with an upstream branch, the report line
   also names `wfctl store specs` as the way to store the files, and says not to
   `git add` or `git commit` them there by hand. A hand commit in the store can
   take in other branches' spec dirs, while `wfctl store specs` commits only
   this branch's folder and then pushes it. To tell whether the spec root has an
   upstream branch, run this, which prints the branch, such as
   `origin/specs-trunk`, or fails when there is none:

   ```bash
   git -C <SPEC_ROOT> rev-parse --abbrev-ref --symbolic-full-name @{u}
   ```

   For example, the line for a spec store with an upstream reads:

   ```text
   3 uncommitted files in /Users/you/project-specs. Store them with
   `wfctl store specs`, not by hand with `git add` or `git commit`.
   ```

   In any other layout, the line names `SPEC_ROOT` and the count, and nothing
   more.

   Any *working tree* other than this one qualifies, including a sibling worktree
   on an orphan branch — it shares an object store but has its own toplevel.

**Before reporting done:** confirm `session-summary.md` has real content (no
`(fill in)` placeholders) and that steps 6–7 were offered to the user. If the
summary is still a scaffold, you haven't finished — go back to step 4.
