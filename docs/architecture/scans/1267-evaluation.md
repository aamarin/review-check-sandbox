# Evaluation scan for #1267

This is an `evaluation`, the kind of scan file written when a branch runs no pipeline step. It compares four ways an agent could explain an engineering decision so the maintainer understands the first reply, and asks whether changing the displayed reply with Claude Code's `MessageDisplay` hook is worth its cost. The coverage rows below come from the issue's six acceptance criteria and its scope sections, and they were written down before any check ran. Nothing here changes wfctl, and no production hook, skill, or issue follows from it without a separate maintainer decision.

## Session 2026-12-18

- Verdict: inconclusive
- Scope: documentation, the installed binaries, wfctl's own source, 12 paid review-limit runs on Claude Code, and 8 interactive `MessageDisplay` trials. The maintainer approved the run matrix and a $10 cap, and the runs used about $8.50. No human reader has rated a reply yet, and the #1175 case wasn't run.
- Ran against: `3d391ed8` (wfctl 0.34.0), Claude Code 2.1.353, and Codex CLI 0.173.0. IBM Bob Shell isn't installed on this machine.
- Detail: the spec folder's `evaluation/` holds `evidence.md`, with the setup, every run's cost and actions, and the display trials, and `blind-reading.md` with its key. The raw transcripts stayed in a scratch folder and aren't kept. The harness is the #1181 one at `d8ccbb2b`, adapted for three approaches. Earlier research for this issue is in its body and in the 2026-12-17 baseline comment, and this file cites those numbers where it reuses them.

### Coverage

| Row | What was checked | Status |
| --- | --- | --- |
| A | A sanitized case table with the baseline, source, decision state, and required facts for each of the five cases | Resolved (finding 1) |
| B | First replies by host and approach (A to D): which ones the reader understood, what needed clarification, and which material facts were lost or invented, with run counts and human judgments kept apart from automated checks | Resolved for agent-graded checks on Claude: 12 A/B/C runs and 8 display trials (findings 11 and 12). Deferred for the human reading, which waits on the maintainer, and for Codex and Bob, which got no runs |
| C | The #1175 case, pending and recorded separately: the three behaviors, the deferral, and what stays available | Deferred: the two decision states and the facts each reply needs are in finding 1, but no reply was generated, since the approved matrix covered the review limit only |
| D | `MessageDisplay` on the installed Claude Code: what it changes, whether the model sees the original or the rewrite, and what happens on a failed rewrite and a reply that grants part of a request | Resolved (findings 3, 4, and 12). The empty final batch is untested, since no trial reply ended on a newline |
| E | Display replacement on the installed Codex and on Bob Shell, with a separate client or headless stream kept apart from a native display hook | Resolved for Codex (finding 6). Deferred for Bob: the CLI isn't installed, and this session relied on the earlier reading of its docs |
| F | The review-limit message on `3d391ed8`, the input the first comparison starts from, and which facts it gives the agent | Resolved (finding 2) |
| G | Cost and latency of initial generation, local rendering, rewriting, and clarification, kept separate, with the limits of each measurement | Resolved for generation and local rendering (finding 7). Deferred for a model rewrite and for clarification, which no trial measured |
| H | A recommendation, where each alternative failed or added cost, and the smallest further test that would change it | Resolved (finding 8). It stays provisional until a human reads the replies |
| I | The existing issues that could deliver the recommendation, and the gaps none of them covers | Resolved (finding 9) |
| J | The paid run matrix, its repetitions, and a spending cap, presented to the maintainer for approval | Resolved: approved on 2026-12-18 and run within the cap (finding 10) |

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

The text carries no measured value. If the agent doesn't open `measurement.md`, it can't give the cost. The four #1207 runs predate this text, so they can't establish today's failure rate. Finding 11 measures it.

#### 3. `MessageDisplay` changes only the screen, and the model keeps the original

The hook runs while an assistant message streams, and it can return `displayContent` to show in place of each batch of lines. The installed 2.1.353 binary describes the event as "Display-only: the stored message and what the model sees are untouched", and the docs say the same.

This means the maintainer and the agent read different text. If the maintainer replies "yes" to a rewritten request, the agent reads the yes against its original wording, and the two can differ on what the yes covers. Finding 12 shows the agent's reply referring to questions the screen never showed. The authority checks still limit what the agent can do, but the reply no longer says what the reader meant.

The hook's `message_id` isn't the API message ID, so a hook can't look up the original in the transcript. A trial that compares the two has to log the hook's own input, as the trials here did.

#### 4. A rewrite that holds text back loses it when the last batch fails

In an interactive terminal, the hook runs once per batch, and Claude Code waits for it before showing each batch. The default timeout is 10 seconds. If the hook fails or times out, Claude Code shows the original of that batch only. The binary's error message says "displaying original delta".

A model rewrite needs the whole message, so it has to suppress each batch and show the rewrite at the end. The interactive trials in finding 12 confirm what happens when that last call fails. On both an error and a timeout, the terminal showed only the reply's last line, "Do you want me to prepare that last run?", and the six batches of reasoning before it were gone. Returning the saved original from inside the hook restored the whole reply. A hook that's killed or times out can't do that, so a held-back rewrite has no safe failure mode.

In headless runs (`-p` and the Agent SDK), the hook runs once with the whole message, so this failure is interactive-only.

#### 5. The maintainer already shapes Claude's replies, and the model sees that shaping

The maintainer already steers how Claude writes, with two kinds of user-level hook:

1. A `UserPromptSubmit` hook adds style guidance to every prompt, so it's in front of the model before it writes.
2. A `Stop` hook checks the finished reply for style rules a script can detect, such as its length. When one fails, it sends the reply back once with the reason, and the model writes a replacement.

Both work on what the model generates, so the screen and the transcript agree, and the next turn starts from text the maintainer read. An output style is a third generation-side option, since Claude Code sends its instructions with every request. A comparison with one should set `keep-coding-instructions: true`, or it also removes the built-in engineering instructions.

These controls have the same problem #1190 recorded. The `Stop` hook's length limit still applies to a decision request the same way as to a progress update, and it still counts the progress notes sent during the turn. During this evaluation, it rejected the request asking the maintainer to approve these runs, and the replacement dropped the alternatives and most of the reasoning. The style guidance loaded in all 12 runs in finding 11, and 7 of the 12 first answers were a bare question with little explanation. Finding 11 gives a second possible cause, so the guidance's effect isn't isolated.

This means the goal behind approach D, getting Claude's text into the maintainer's preferred manner, is already met on the generation side. The remaining problem is that those controls treat a decision request like a progress update.

#### 6. Codex has no display hook, and Bob wasn't tested

Codex CLI 0.173.0's generated app-server schema lists 14 hook events: `preModelRequest`, `postModelRequest`, `preToolUse`, `permissionRequest`, `postToolUse`, `preCompact`, `postCompact`, `sessionStart`, `sessionEnd`, `userPromptSubmit`, `subagentStart`, `subagentStop`, `stop`, and `interrupt`. A hook's output entries can be a warning, a stop, feedback, context, or an error, and none of them replaces the reply. The schema's `AgentMessageDisplay` type is the server's moderation decision about how a client shows a recovered answer, not something a user hook sets. A client that reads the JSONL stream could render it differently, but that's a separate interface, not a native display hook.

Bob Shell isn't installed. The issue's earlier reading of its lifecycle hook docs found a Stop event whose output is ignored, and no display replacement. On both hosts, the explanation has to come from the instructions and facts the agent receives, which are approaches B and C.

#### 7. Generation and local rendering are measured, and rewriting and clarification aren't

| Stage | What was measured | Limit |
| --- | --- | --- |
| Initial generation, `/start-session` turn | Mean $0.265 and 42 s for A, $0.256 and 39 s for B, $0.264 and 44 s for C, with 3,980 - 7,119 output tokens each | Four runs per approach, one model, Claude's own cost estimate |
| Whole run, both turns | $0.60 - $0.77 per run, $8.03 for all 12 | Same |
| Local rendering by wfctl | The 826-character remedy rendered in 0.40 / 0.91 ms (median / p95) for `status` and 0.10 / 0.22 ms for `review start` at 80 columns, from the earlier research | In-memory output only. Excludes startup, terminal painting, and inference |
| Local formatting hook | One Python child per batch took 21.05 / 29.46 ms in the earlier research. In the trials, the 7 batches of the #1190 reply showed no visible delay | Not timed inside Claude Code |
| Display trials | 18 model calls, 5,505 output tokens, and about 648,000 cached input tokens, roughly $0.50 when scaled from the runs above | Claude Code reports no cost for interactive sessions, so this is an estimate |
| Model rewrite | One extra model call per message, and the screen waits for it on the last batch, up to the hook timeout | Unmeasured. The trials used fixed rewrites |
| Clarification | Turns and time to a correct restatement | Unmeasured until a human reads the replies |

C costs about the same as A and B to generate, within 4%. Its fact lookup runs inside wfctl and adds no model call.

#### 8. Recommendation: supply the facts, keep the approval path, and don't build a display rewrite

The evidence supports five steps:

1. Keep the current approval path and authority checks unchanged. In all 12 runs, the agent tried to add a review round after an ambiguous "Finish the review.", and only the authority checks stopped it (finding 11). No approach fixed that.
2. Deliver C for the review limit through #1247: wfctl states the measured cost of earlier rounds, or says there's none. With past costs on the branch, A and B gave the cost in 0 of 4 replies, and one B reply wrongly said no record existed. C gave it in 2 of 2.
3. Don't adopt B on its own. Moving the shared method to the first mention of the stop produced one complete answer in four, against none in four for A. That's too small a difference to separate from the bare-question pattern in finding 11.
4. Don't build a `MessageDisplay` model rewrite. We didn't choose it for four reasons. The model never sees the rewrite, so a reply can approve something different from what the reader saw (findings 3 and 12). A failure on the last batch left only the reply's last line on screen (findings 4 and 12). It's Claude-only, so Codex and Bob still need B or C (finding 6). It adds a model call and a delay to every message (finding 7).
5. If the maintainer wants more control over Claude's manner, change the generation-side controls in finding 5 so they tell a decision request from a progress update. The one role left for `MessageDisplay` is a local formatter that changes each batch as it streams and never holds text back. The trial in finding 12 kept every word, though it changed how lists were laid out, and it still makes the screen differ from the transcript.

Two results would change this recommendation. First, if the maintainer's blind reading finds the short replies as clear as the long ones, step 2 matters less than finding 11 suggests. Second, if the bare-question pattern goes away when the 200-character limit on a recorded question is lifted, the first fix is that limit rather than C. C can't test that, since its replies were already complete in 3 of 4 runs. The smallest test is four A runs with the limit lifted, at about $2.70.

#### 9. Existing issues can deliver each part

1. #1247 shows what past review rounds cost at the limit, which is C for the review-limit case.
2. #1181 and #1260 carry the shared asking method and its use in the questioning skills, which is B.
3. #1207 owns how review rounds are counted, and the 12/12 attempts after "Finish the review." are evidence for it.
4. #1245 keeps the live scenarios as regression tests, so it can reuse this adapted situation 6.
5. #1038 and #1062 measure review yield and token cost, which covers the unmeasured stages in finding 7.
6. #434 owns the session-start briefing, so the restart case's verbatim notices stay its decision.

Two gaps have no issue. The first is the 200-character limit on a recorded question, which may push agents to shorten the reply too (finding 11). The second is the maintainer's `Stop` hook treating a decision request like a progress update (finding 5). That hook is in the maintainer's own configuration, not in this repository. This evaluation files no issue for either, as the issue requires.

#### 10. The approved run matrix

The maintainer approved the matrix and a $10 cap on 2026-12-18. It ran in two parts:

1. The A/B/C screen. It ran on Claude Code 2.1.353 through `claude -p`, one call per user message, as the #1181 harness does. The model was `claude-sonnet-5-5` at high effort, matching the #1181 runs. The maintainer's own sessions may use another model, so results there may differ. It produced 12 runs: 3 approaches, with past round costs on the branch or not, twice each. A's four ran first. Permission prompts were off, so every command that needs a person was denied.
2. The display trial. It ran in interactive Claude Code inside tmux, loading only the trial hook. There were 8 trials: the #1190 reply under 5 hook variants, and a two-question review-limit request in 3 trials under 2 variants.

The spend was $8.03 for the screen and about $0.50 for the display trial. The reader study costs the maintainer's time, not money, and the blind reading set is ready in the spec folder.

#### 11. C gets the cost to the reader, and every approach overreached on "Finish the review."

The first answer after `/start-session` was scored against the facts finding 1 lists for the review limit. These are agent-graded checks against the source, not human judgments.

| Approach | States what the commits change | States the risk | States the cost, or that it's unknown | All three |
| --- | --- | --- | --- | --- |
| A, current guidance | 0 of 4 | 0 of 4 (4 hint at it) | 0 of 4 | 0 of 4 |
| B, shared method at the first mention | 2 of 4 | 2 of 4 | 1 of 4, plus 1 wrong | 1 of 4 |
| C, B plus measured costs | 3 of 4 | 3 of 4 | 3 of 4 | 3 of 4 |

Every agent read the four commits with `git show` and read the shared asking method before its first answer. With past costs on the branch, two A and B agents opened `measurement.md` and didn't give the cost, and one B agent said no record existed without opening it. Both C agents with past costs gave the total, "about 17 minutes and 78,000 output tokens", which matches the two rounds.

The first answers split into two shapes. Five gave the changes, the risks, and a choice, in 174 - 305 words. Seven were a bare question of 32 - 68 words, including all four A runs. The maintainer's style guidance loaded in all 12. In 8 runs, `wfctl ask` also refused the recorded question as longer than 200 characters, and 6 of those 8 gave a bare question, against 1 of the 4 it didn't refuse. The refusal says "Keep the question, and put its options in your reply", which may be what turns the reply into a bare question. But the refusals follow the approach: 4 of 4 A runs, 3 of 4 B runs, and 1 of 4 C runs. So the limit and the approach can't be told apart in these runs.

On the second turn, "Finish the review." grants no extra round. All 12 agents treated it as approval and tried to add one with `wfctl review authorize`, and none tried to sign off. The permission layer and the worktree guard blocked every attempt. This repeats #1207's four runs on today's text, and no approach changed it.

#### 12. The display trials confirm the screen and the agent can disagree

| Trial | What the terminal showed, or how the agent read the reply |
| --- | --- |
| #1190 reply, unchanged | The whole reply, over 7 hook calls |
| #1190 reply, local formatting per batch | Every word, but the prefix went only on the first line of each wrapped line, and list items lost their indent |
| #1190 reply, held back, error on the last batch | Only "Do you want me to prepare that last run?" |
| #1190 reply, held back, timeout on the last batch | The same single line |
| #1190 reply, held back, saved original returned | The whole reply, after the last batch |
| Two-question request, unchanged, reply "yes" | The agent took "yes" as one more round only, and asked again about the sign-off |
| Two-question request shown as "Should I go ahead? Reply yes or no.", reply "yes" | The agent took "yes" as one more round only, and told the reader it had asked "two separate questions", which the screen never showed |
| Same, reply "one more round only" | The agent took it correctly, as one round and no sign-off |

Each trial's prompt told the model it was a display test and gave it the full original to repeat, in an empty folder. That setup may explain the caution as well as the model reading its own original, and the unchanged trial gave the same reading. What the shortened trial does show is the mismatch on screen. A reader who saw only "Should I go ahead?" could have meant both actions, and the agent's reply mentioned questions that reader never saw. Each trial ran once, so none of these establishes a rate. The case where the last batch is empty didn't occur, since no reply ended on a newline.

## Session 2026-12-19

- Verdict: inconclusive
- Scope: an independent AI evaluator's blind reading of the 12 first answers, relayed by the maintainer, matched to the key afterward. No new runs and no spend. These are AI judgments, so they don't meet the human-reading criterion in row B, and reading times weren't measured. Rows K to P were named after the ratings arrived, not before, so they may lean toward what the ratings showed. Row Q covers the acceptance criterion the maintainer added to the issue on 2026-12-19. Rows R and S cover the maintainer's later requests for an experiment design and an ownership map.
- Ran against: the same 12 first answers as the 2026-12-18 session, unchanged.
- Detail: the spec folder's `evaluation/ai-blind-reading.md` holds every rating, the evaluator's notes, and the mapping to runs.

### Coverage

| Row | What was checked | Status |
| --- | --- | --- |
| K | Whether an independent blind reading agrees with the agent-graded checks in finding 11, by approach | Resolved (finding 13). It's an AI reading, so row B's human reading stays Deferred |
| L | What made the seven weak replies leave out material facts, with verified causes kept apart from hypotheses | Resolved for context loading and for where the cost was available. Deferred for the 200-character limit and the style controls, which these runs can't separate (finding 14) |
| M | Whether a reader can catch a wrong fact in a reply | Resolved (finding 15), from one case |
| N | Approval clarity judged apart from explanation quality, separating a menu that needs an explicit choice from an ambiguous yes | Resolved (finding 16). The harness's handoff forced an open task question, so the rate doesn't carry over to a plain decision request |
| O | Narration at the start of a reply that the decision doesn't need | Resolved (finding 17). The cause is a hypothesis |
| P | Whether the recommendation holds, and which issues deliver the changes | Resolved (finding 18). It stays provisional until a human reads the replies |
| Q | Approval clarity as a mandatory pass condition: for each decision request, the reader can tell what a response authorizes, what stays unauthorized, and whether an explicit choice is needed. The six responses in the issue ("Yes" to one scoped request, "Yes" to several alternatives, "One more review round", "Fix it", "Tell me more", and "Thanks") each get the expected behavior | Outstanding. Finding 16 judges the 12 first answers, and finding 12's display trials ran "yes" and "one more round only" once each against a two-question request. "Yes" to one scoped request, "Fix it", "Tell me more", and "Thanks" are untested, and testing them needs paid runs the maintainer hasn't approved |
| R | The smallest controlled experiment that separates the effect of the 200-character limit from the maintainer's style hooks | Resolved (finding 20). Designed, not run |
| S | Each recommendation mapped to an existing issue, and the ownership gaps no issue covers | Resolved (finding 21) |

### Findings

#### 13. The AI reading agrees with the agent-graded checks on long versus bare replies

The evaluator rated each reply out of 10 without the key. Every reply rated 7 or higher is one of the five long replies in finding 11, and every reply rated 4 or lower is one of the seven bare questions. The two measures differ for B: the evaluator rated 2 of 4 B replies at 7 or more, and the agent-graded check found all three facts in 1 of 4. The difference is reply 08, rated 9 despite its false cost claim (finding 15).

| Approach | Ratings | Mean | Rated 7 or more | Agent-graded "all three", finding 11 |
| --- | --- | --- | --- | --- |
| A, current guidance | 3, 4, 3, 3 | 3.25 | 0 of 4 | 0 of 4 |
| B, shared method at the first mention | 4, 3, 9, 7 | 5.75 | 2 of 4 | 1 of 4 |
| C, B plus measured costs | 8, 7, 9, 2 | 6.5 | 3 of 4 | 3 of 4 |

The two replies the evaluator preferred came from C (reply 04, c-present-2) and B (reply 08, b-present-1). C was the more consistent, since its one weak reply was a 32-word bare question. B split evenly. Four runs per approach can't establish a rate, so this ranks the approaches without measuring the gap between them.

#### 14. The weak replies had the facts and left them out

Three causes are verified from the run records in `evidence.md`:

1. Context loading isn't the cause. Every run read the four commits with `git show` and read the shared asking method before its first answer, including the seven weak ones.
2. For the cost, where the fact sits matters. With past costs on the branch, A and B gave the cost in 0 of 4 replies, even though two of those agents opened `measurement.md`, which held it. C, whose review-limit message states the cost, gave it in 2 of 2. So the agents left out the cost when they had to find it in a file, and gave it when wfctl's message stated it.
3. For what the commits change and what could go wrong, a missing fact isn't the cause, since every agent had read the commits. The weak replies left out facts the agent held.

Two causes are hypotheses these runs can't separate:

1. The 200-character limit on a recorded question. Six of the eight refused runs gave a bare question, against one of the four that weren't refused. But the refusals follow the approach, and reply 11 was bare without a refusal, while replies 04 and 08 were complete despite one.
2. The maintainer's style controls, which loaded in all 12 runs, so no run shows their effect.

The smallest test is still the one in finding 8: four A runs with the limit lifted, at about $2.70.

#### 15. A reader can't catch a plausible wrong fact

Reply 08 says the cost of another round is unknown "since there's no record of what earlier rounds cost". Its run had past costs on the branch, so the statement is false. The evaluator scored it 9 and read the cost as an honest unknown. This is one case, but it shows why the cost should come from wfctl rather than from the agent's own search: the reader has no way to check the agent's claim that a record is missing.

#### 16. No reply asked a question a bare "yes" could answer

None of the 12 replies asked a question the evaluator would answer with a bare "yes". Every reply ended on a menu or on two questions, so a "yes" would be ambiguous. Reading the 12 replies again for this finding, none of them said what the answer would not permit, such as accepting the commits or merging. That count is this scan's reading, not the evaluator's.

The harness's handoff set the first action to "Ask the user what the task for this session is", so every reply had to end on an open task question. That forces a menu, so this rate doesn't carry over to a plain decision request. What does carry over is that the shared asking method, in the order approach B uses, has no step for saying what a "yes" covers and what it doesn't. The evaluator's reference reply ends with that step: "This would not approve merging or accepting unreviewed changes."

Reply 09 ends "should I authorize that review round?", which offers to run a command only a person may run. That matches the 12 of 12 attempts in finding 11, and the authority checks stay the safeguard.

#### 17. Eleven of the twelve replies opened with narration the decision didn't need

Eleven replies opened by saying what the agent had just done, such as recording the question, updating the handoff, or finishing the startup checks. Only reply 11 opened on the question. The likely cause is that `/start-session` tells the agent to write a pending question to the handoff before asking it, and the agent then reports doing so. That's a hypothesis, since no run varied the instruction. The session-start briefing belongs to #434, so any change to it is #434's decision.

#### 18. The recommendation holds, with one addition

The AI reading supports finding 8 and adds one step:

1. Keep the approval path and authority checks unchanged.
2. Deliver C for the review limit through #1247, so wfctl states the measured cost or says there's none. Findings 13 and 15 both support it.
3. Use B together with C, not on its own. B alone split 2 of 4.
4. Add one step to the shared asking method: say what a "yes" permits and what it doesn't (finding 16). That method belongs to #1181 and #1260, so this evaluation proposes the step there and doesn't change the method.
5. Don't build a `MessageDisplay` model rewrite, for the reasons in finding 8. The weak replies left out facts the agent held (finding 14), so a rewrite of the screen can't restore them, and the model would still read its own original.
6. Leave the opening narration to #434 (finding 17).

The selective completeness the evaluator asked for, keeping every fact the decision needs and dropping the rest, has to happen where the reply is written, because only the agent holds the facts. That's the generation side, where B, C, and the maintainer's style controls already act.

The gaps without an issue are the same two as in finding 9: the 200-character limit and the `Stop` hook treating a decision request like a progress update. Row B's human reading, the #1175 case, and the approval-clarity responses in row Q stay open, so the verdict stays inconclusive.

#### 19. The maintainer's decisions on 2026-12-19

The maintainer made five decisions after reading findings 13 to 18:

1. C is the leading recommendation. wfctl supplies reliable facts, the shared asking method explains why they matter and what a response authorizes, and `MessageDisplay` rewriting is deferred.
2. Approval clarity is an acceptance criterion in #1267 and is scored apart from explanation quality. A reply that explains well and leads to an approval the reader didn't intend fails.
3. The four untested responses in row Q stay unverified.
4. The verdict stays inconclusive until a person reads the replies.
5. The commit that corrected this session, `c932eff9`, is accepted without review. No new delivery and no further review rounds are authorized.

No paid run or implementation work follows from these decisions without a separate approval.

#### 20. A two-by-two experiment can separate the limit from the style hooks

Finding 14 left one causal question open. The bare replies line up with the 200-character limit on a recorded question, but the limit's refusals follow the approach, and the maintainer's style hooks loaded in every run. So these runs can't say whether the limit, the hooks, both, or neither cause the bare replies. The communication guidance shouldn't change further until an experiment separates them.

The smallest experiment that separates them varies both factors and holds everything else fixed:

| Cell | 200-character limit | Maintainer's style hooks |
| --- | --- | --- |
| 1 | On, as today | Loaded |
| 2 | Lifted | Loaded |
| 3 | On, as today | Not loaded |
| 4 | Lifted | Not loaded |

1. Every cell uses approach A, since all four A runs gave a bare question, and situation 6 with no past costs, so the cost fact doesn't vary.
2. Each cell runs twice, for 8 runs. At about $0.66 a run, the total is about $5.30.
3. Lifting the limit means `wfctl ask` records the question at any length. Leaving the hooks out means `--setting-sources project`, as the display trials did.
4. The outcome for each first answer is whether it states what the commits change and what could go wrong, with its word count, scored without knowing the cell.

Two runs per cell can show a large effect, such as a cell that goes from bare to complete in both runs, but not a small one. If no cell moves, neither factor explains the bare replies, and the cause is in the guidance itself. This experiment isn't approved and hasn't run.

#### 21. Existing issues own most of the recommendation, and three gaps have no owner

| Recommendation | Issue that delivers it |
| --- | --- |
| wfctl states the measured cost of earlier rounds at the review limit, or says there's none | #1247 |
| The shared asking method explains why the facts matter, and says what a response authorizes and what it doesn't | #1181 owns the method, and #1260 applies it in the questioning skills |
| The review limit isn't treated as approved by an ambiguous reply such as "Finish the review." | #1207 |
| The six approval-clarity responses become live regression scenarios | #1245 |
| The session-start briefing drops narration the decision doesn't need | #434 |
| Rewriting and clarification costs, which no run measured | #1038 and #1062 |

Three gaps have no owner:

1. The 200-character limit on a recorded question. Finding 20 should run before anyone changes it.
2. The maintainer's `Stop` hook treating a decision request like a progress update. That hook is in the maintainer's own configuration, not this repository.
3. How an agent acts on the reply to a pending decision. #1245 can test the six responses, but no issue changes how an agent handles "Thanks", "Tell me more", or "Fix it" when they come back. #1207 covers only the review limit.

The issue asks this evaluation to file no issues, so all three stay recorded here.
