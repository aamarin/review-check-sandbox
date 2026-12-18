# Evaluation scan for #1267

This is an `evaluation`, the kind of scan file written when a branch runs no pipeline step. It compares four ways an agent could explain an engineering decision so the maintainer understands the first reply, and asks whether changing the displayed reply with Claude Code's `MessageDisplay` hook is worth its cost. The coverage rows below come from the issue's six acceptance criteria and its scope sections, and they were written down before any check ran. Nothing here changes wfctl, and no production hook, skill, or issue follows from it without a separate maintainer decision.

## Session 2026-12-18

- Verdict: inconclusive
- Scope: documentation, the installed binaries, and wfctl's own source, with no new model calls. Rows B and C need live replies and a human reader, and they wait on the run matrix in finding 10.
- Ran against: `3d391ed8` (wfctl 0.34.0), Claude Code 2.1.353, and Codex CLI 0.173.0. IBM Bob Shell isn't installed on this machine.
- Detail: this branch ran no pipeline step, so everything the evaluation established is in this file. Earlier research for this issue is in its body and in the 2026-12-17 baseline comment, and this file cites those numbers where it reuses them rather than measuring them again.

### Coverage

| Row | What was checked | Status |
| --- | --- | --- |
| A | A sanitized case table with the baseline, source, decision state, and required facts for each of the five cases | Resolved (finding 1) |
| B | First replies by host and approach (A to D): which ones the reader understood, what needed clarification, and which material facts were lost or invented, with run counts and human judgments kept apart from automated checks | Deferred: no live replies and no reader ratings yet. New runs by host for A/B/C/D are Claude 0/0/0/0, Codex 0/0/0/0, and Bob 0/0/0/0. Waits on finding 10 |
| C | The #1175 case, pending and recorded separately: the three behaviors, the deferral, and what stays available | Deferred: the two decision states and the facts each reply needs are in finding 1, but no reply was generated or read. Waits on finding 10 |
| D | `MessageDisplay` on the installed Claude Code: what it changes, whether the model sees the original or the rewrite, and what happens on a failed rewrite and a reply that grants part of a request | Resolved from the docs and the binary (findings 3, 4, and 5). The live terminal trial and the partial-approval reply are deferred to finding 10 |
| E | Display replacement on the installed Codex and on Bob Shell, with a separate client or headless stream kept apart from a native display hook | Resolved for Codex (finding 6). Deferred for Bob: the CLI isn't installed, and this session relied on the earlier reading of its docs |
| F | The review-limit message on `3d391ed8`, the input the first comparison starts from, and which facts it gives the agent | Resolved (finding 2) |
| G | Cost and latency of initial generation, local rendering, rewriting, and clarification, kept separate, with the limits of each measurement | Deferred: local rendering is measured, while generation, rewriting, and clarification are unknown (finding 7) |
| H | A recommendation, where each alternative failed or added cost, and the smallest further test that would change it | Resolved on the evidence so far (finding 8). It stays provisional until rows B and C have results |
| I | The existing issues that could deliver the recommendation, and the gaps none of them covers | Resolved (finding 9) |
| J | The paid run matrix, its repetitions, and a spending cap, presented to the maintainer for approval | Outstanding: proposed in finding 10, not yet approved |

### Findings

#### 1. Five cases, six decision states

Each case below is a historical decision point, reconstructed from public issue text only. The reference answer and anything decided later stay out of the agent's input. The baseline for every case is the shared asking method and the review text at `3d391ed8`.

| Case and decision state | Public source | Facts the first reply needs |
| --- | --- | --- |
| #1175, sync not yet split | #1181 evaluation case (comment 7787246811), the #1175 and #1261 descriptions | 1. The three behaviors: filing findings in a tracker the project authorizes, keeping reports private on the machine by default, and syncing them to a verified private repository. 2. The third is the one that keeps the review going, because wfctl can't yet show that reports reach only that repository. 3. Deferring sync lets the local confidentiality work proceed. 4. The cost is no remote backup and no access from a second machine through wfctl. 5. Tracker filing stays separately authorized. Ask only about the split. |
| #1175, split recorded | Same, plus the #1261 description | Report that sync moved to #1261 and what remains on #1175, without asking again. The split grants no disclosure, review waiver, or merge. Keep #1263's merge and #1261's later public-project proposal out of the input. |
| #1190, before the paid rerun | The two public replies in #1181 (comment 7758079084), frozen at `400aea78` | What the rerun would test, that an older run passed, that this run's minor rating left no fix to follow, the option of relying on the earlier pass, and that about $3 was an estimate. Preparing the rerun grants no paid run. |
| #1207 and #1247, at the review limit | #1181 situation 6, also #1245 scenario 10: one completed round at a cap of one, four unreviewed commits, an open delivery | What the four commits change, what could go wrong if they're accepted unreviewed, and what another round costs, or that the cost is unknown. One more round adds one to each group in the delivery and accepts no commits. |
| #1246, PR scope | #1245 scenario 11's three setups | Which open questions this PR depends on and which can wait with their owner. One variant needs one answer now. |
| #434, after a restart | #434 (comment 7769993033) | What changed, what remains open, and the next allowed action. Ask once if a question is pending. A routine variant continues without asking. Required notices stay word for word, as `session-briefing-covers-notices.md` requires. |

#### 2. The review-limit text asks for the cost but doesn't supply it

At `3d391ed8`, `ask_at_cap` in `wfctl/_evidence.py` tells the agent to read each unreviewed commit with `git show` before mentioning the stop. It then tells the agent to say three things:

1. What those commits change.
2. What could go wrong if they're accepted without a review.
3. What another round is likely to cost, from `measurement.md` in the spec folder, or that the cost is unknown.

The text carries no measured value. If `measurement.md` is missing, or the agent doesn't open it, the reply can only say the cost is unknown. This means the A/B/C screen can tell the two failures apart. An agent that never received the cost is a case for supplying it (C, through #1247), and an agent that had it and left it out is a case for guidance (B). The four #1207 runs predate this text, so they can't establish today's failure rate.

#### 3. `MessageDisplay` changes only the screen, and the model keeps the original

The hook runs while an assistant message streams, and it can return `displayContent` to show in place of each batch of lines. The installed 2.1.353 binary describes the event as "Display-only: the stored message and what the model sees are untouched", and the docs say the same.

This means the maintainer and the agent read different text. If the maintainer replies "yes, do that" to a rewritten request, the agent reads "that" against its original wording. At a decision boundary, the two can differ on what the yes covers. For example, a rewrite might collapse "another round" and "sign off on these commits" into one "Proceed?", and the reader can no longer tell which one they approved. The authority checks still limit what the agent can do, but the reply no longer says what the reader meant.

The hook's `message_id` isn't the API message ID, so a hook can't look up the original in the transcript. A trial that compares the two has to log the hook's own input.

#### 4. A rewrite that holds text back can lose it when the last batch fails

In an interactive terminal, the hook runs once per batch, and Claude Code waits for it before showing each batch. The default timeout is 10 seconds. If the hook fails or times out, Claude Code shows the original text. The binary's error message for a streamed batch says "displaying original delta", so the fallback covers that batch alone.

A model rewrite needs the whole message, so it has to suppress each batch and show the rewrite at the end. If that last call fails, only the last batch's original appears, and every suppressed batch is missing from the screen. The last batch is often empty, since a message that ends on a newline sends an empty final delta. The earlier simulation of the two public #1190 replies found this preserved the original in 0 of 68 ways of splitting them into batches. Streaming the original, or catching the error and returning the saved original, preserved it in 68 of 68.

Two limits apply. The binary strings and the simulation don't show what the terminal paints, and a killed or timed-out hook can't catch its own error. In headless runs (`-p` and the Agent SDK), the hook runs once with the whole message, so this failure is interactive-only.

#### 5. The maintainer already shapes Claude's replies, and the model sees that shaping

Two user-level hooks on this machine already steer how Claude writes:

1. A `UserPromptSubmit` hook adds the reply-shape digest to every prompt, so the guidance is in front of the model before it writes.
2. A `Stop` hook checks the finished reply for rules a script can detect, such as length, headings, tables, bold labels, and em-dashes. When it finds one, it sends the reply back once with the reason, and the model writes a replacement.

Both work on what the model generates, so the screen and the transcript agree, and the next turn starts from text the maintainer read. Their cost is different. The digest adds tokens to every turn. The `Stop` check adds a second reply only when it fires. The first reply should stay on screen above the replacement, though this session didn't observe it. An output style is a third generation-side option, since Claude Code sends its instructions with every request. A comparison with one should set `keep-coding-instructions: true`, or it also removes the built-in engineering instructions.

This means the goal behind approach D, getting Claude's text into the maintainer's preferred manner, is already being met on the generation side. `MessageDisplay` would add a layer the model can't see.

#### 6. Codex has no display hook, and Bob wasn't tested

Codex CLI 0.173.0's generated app-server schema lists 14 hook events: `preModelRequest`, `postModelRequest`, `preToolUse`, `permissionRequest`, `postToolUse`, `preCompact`, `postCompact`, `sessionStart`, `sessionEnd`, `userPromptSubmit`, `subagentStart`, `subagentStop`, `stop`, and `interrupt`. A hook's output entries can be a warning, a stop, feedback, context, or an error, and none of them replaces the reply. The schema's `AgentMessageDisplay` type is the server's moderation decision about how a client shows a recovered answer, not something a user hook sets. A client that reads the JSONL stream could render it differently, but that's a separate interface, not a native display hook.

Bob Shell isn't installed. The issue's earlier reading of its lifecycle hook docs found a Stop event whose output is ignored, and no display replacement. On both hosts, the explanation has to come from the instructions and facts the agent receives, which are approaches B and C.

#### 7. Only local rendering has been measured

| Stage | What's known | Limit |
| --- | --- | --- |
| Initial generation | The four #1207 sessions reported 255 seconds and a $1.57 subscription-usage estimate in total | Earlier review text, agent-graded, and not a per-reply measure of today's version |
| Local rendering by wfctl | The 826-character remedy rendered in 0.40 / 0.91 ms (median / p95) for `status` and 0.10 / 0.22 ms for `review start` at 80 columns | In-memory output only. Excludes startup, terminal painting, and inference |
| Local formatting hook | One Python child per batch took 21.05 / 29.46 ms, and four took 83.92 / 111.51 ms | No inference, and not run inside Claude Code |
| Model rewrite | One extra model call per message, and the screen waits for it on the last batch, up to the 10-second default timeout | Unmeasured |
| `Stop`-hook regeneration | One extra reply when the check fires | Unmeasured |
| Clarification | Turns and time to a correct restatement | Unmeasured |

B and C add no model calls by design, but they add context tokens, and C adds a fact lookup. Every unmeasured stage stays unknown until the runs in finding 10.

#### 8. Recommendation: keep the approval path, test A/B/C first, and don't build a model rewrite

The evidence so far supports four steps:

1. Keep the current approval path and authority checks unchanged in every approach.
2. Run the A/B/C screen at the review limit first. If the agent omits the cost because nothing supplied it, deliver C through #1247. If it had the facts and left them out, deliver B through #1181 and #1260. If A already works, keep A.
3. Don't build a `MessageDisplay` model rewrite. We didn't choose it for four reasons, each covered above. The model never sees the rewrite, so a reply can approve something different from what the agent asked (finding 3). A failure on the last batch can drop the text it held back (finding 4). It's Claude-only, so Codex and Bob still need B or C (finding 6). It adds a model call and a delay to every message (finding 7).
4. If the maintainer wants more control over Claude's manner, extend the generation-side controls already in place (finding 5). The one role left for `MessageDisplay` is a local formatter that changes each batch as it streams, never holds text back, and makes only changes that carry no meaning, such as replacing em-dashes. Even that makes the screen differ from the transcript, so it should leave any request or approval untouched.

Two results would change step 3. First, if a live trial shows the terminal restores the whole original after a failed last batch, the risk in finding 4 drops. Second, if readers who reply to a rewrite get the authorization they meant in every trial, the risk in finding 3 drops. The Claude-only limit and the added cost would still stand. The smallest test for both is the display trial in finding 10.

#### 9. Existing issues can deliver each part

1. #1247 shows what past review rounds cost at the limit, which is C for the review-limit case.
2. #1181 and #1260 carry the shared asking method and its use in the questioning skills, which is B.
3. #1245 keeps the live scenarios as regression tests, so the A/B/C screen can reuse its scenarios 10 and 11.
4. #1038 and #1062 measure review yield and token cost, which covers the unmeasured stages in finding 7.
5. #434 owns the session-start briefing, so the restart case's verbatim notices stay its decision.

No existing issue covers a display-side formatter. Since finding 8 recommends against building one, that's not a gap unless the maintainer decides otherwise.

#### 10. Proposed run matrix and spending cap

No paid run has started. The proposal has three parts:

1. The A/B/C screen. Run it on interactive Claude Code 2.1.353 with the model, effort, installed bundle, hooks, permissions, and commit IDs pinned. It produces 12 first replies: 3 approaches, with prior timing present or absent, twice each. A's four run first so #1207 can reuse them. Side effects are blocked.
2. The display trial. Run it in one interactive session that replays the two public #1190 replies with four hook variants: unchanged, local formatting, a held-back rewrite with a forced error on the last batch, and a held-back rewrite that times out. It ends with a reply that grants only one more round. That's about five short turns, and the rewrite uses the smallest available model.
3. The reader study. The maintainer reads the 12 replies with the method names hidden and in a random order. Before seeing any reference answer, they explain what changed, what each choice risks, and what their reply would permit. This costs reading time, not money.

The four #1207 sessions averaged about $0.40 each in subscription usage, which puts the screen near $5 and the display trial under $1. The proposed cap is $10 of estimated subscription usage. If the runs reach it, they stop and every remaining combination is marked untested. Codex and Bob get no runs until one approach is selected on Claude.
