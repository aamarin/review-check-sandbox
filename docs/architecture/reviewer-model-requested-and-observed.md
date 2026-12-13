---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, agent-host
---

# wfctl records requested and observed reviewer models separately

## Decision

wfctl records the model each reviewer was asked to use, and the coordinating agent names that model when it starts the reviewer. The model a reviewer ran on comes only from the agent's logs, read by the delivery measurement, and a mismatch or missing log is reported and never blocks.

## Boundary

![wfctl records the requested model, and the observed model comes from agent logs.](drawings/reviewer-model-requested-and-observed-data-flow.svg)

A dotted arrow is a file read later. A solid arrow is a call.

## Context

Evaluations of the engineering method compare models, so they need to know whether a review ran as intended. wfctl doesn't start Claude reviewers, the coordinating agent does, and a session can change models partway through.

## Direct baseline

Record only the requested model. Nothing shows when a reviewer ran on another one.

## Owns truth

wfctl records "which model did the user ask for?", from the panel it computed. The agent's logs answer "which model ran?". wfctl can't know that when a run starts, and the agent's own statement shouldn't count, since it is the party under review.

The delivery measurement (#1143) is the only code that reads the logs.

## Considered

- **Have each reviewer name its model in its report.** It needs no log reader. We didn't choose it because it is the agent's own claim, and the logs are better evidence.
- **Start each reviewer as its own command, such as `claude -p --model sonnet`.** The command then fixes the model. We didn't choose it because it changes how Claude reviewers get permissions, and no requirement needs that yet.
- **Read the logs from the review code.** `wfctl review check` could show a mismatch right away. We didn't choose it because it would be a second log reader beside #1143's.

## Consequences

A user doesn't see a mismatch until the delivery measurement ships, so logs from trial runs have to be kept until then. Codex and Bob Shell reviewers report the observed model as unavailable.

## Log

- 2026-12-12  proposed    — #1154 level 2; the maintainer asked for requested and observed models to be kept apart
- 2026-12-12  accepted    — approved at the permission prompt · drawing drawings/reviewer-model-requested-and-observed-data-flow.svg sha256:b0ad1ef8a6d3
