---
description: Run the checks that need the final branch with `wfctl pre-open`, fix what it lists, and leave what needs a person for the user or the PR body.
allowed-tools: Read Bash(wfctl pre-open*) Bash(wfctl feature-paths*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl scope check*) Bash(wfctl scope save*) Bash(wfctl scope record*) Bash(wfctl ask*)
---

## User Input

```text
$ARGUMENTS
```

Read `.agents/skills/pre-open/SKILL.md` (or `../skills/pre-open/SKILL.md` relative to this file, if `.agents/skills` isn't present) for the complete workflow.
