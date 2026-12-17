---
description: Back up the wfctl state.
allowed-tools: Bash(wfctl store state*)
disable-model-invocation: true
---

```bash
git -C "$(wfctl state-dir)" add -A
wfctl store state
wfctl store state
```

Summarize the output. If the command exits 0, the state is backed up. If it fails, do what the output suggests and run it again.

If your host refuses the command, run `wfctl report-block store-state`, then push with `git push`. Invoke `speckit-orchestrate` when you're done. The store covers every worktree.
