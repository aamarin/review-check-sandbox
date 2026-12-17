---
description: Commit and push the state dir by running `wfctl store state` once and reporting what it printed. Use only when the user asks to store, push, or back up the wfctl state, such as "push up the state repo". Never start it on your own.
---

## User Input

```text
$ARGUMENTS
```

Read what the user typed as part of the request.

## 1. Before the store

One command does the whole store, `wfctl store state`. It commits and pushes the
session state of every worktree on this machine, not only this one. If the user
asks for only one worktree's state, tell them that before you run it. Any
review reports stay on this machine.

Run nothing else that writes to the state repository. Do not run `git add`,
`git commit`, or `git push` there yourself, because wfctl first checks whose
repository it is, and a command run by hand skips that check.

## 2. Run the store

```bash
wfctl store state
```

Wait for it to finish before you report. A slow remote can take a few minutes,
and a second store must never start while the first one is running.

Repeat the output word for word. Then read every line of it, not only the
first, and tell the user which of these it is:

1. The output starts with `✓` and names the remote branch, such as
   `origin/main` or "the upstream branch", the command exits 0, and no later
   line says something stayed on this machine. The state is backed up. If
   nothing was waiting, say the state is already stored.
2. The output starts with `✓` and names the remote branch, but the command exits
   1 or a later line says something stayed. That line says files or reports
   "stayed on this machine", or an edit "is saved at" a path. The state is only
   partly backed up.
3. The output starts with `✓` and names no remote branch. Nothing was waiting
   to be stored, so claim nothing about a backup or a remote.
4. The output starts with anything else, including output you don't recognize.
   The state isn't backed up, even when the command exits 0. If the output says
   there was nothing to store or nothing was committed, say nothing was stored.

Whichever it is, name anything the output says is still only on this machine,
since that can be the only copy. When you call the state backed up or partly
backed up, add that the store doesn't send review reports. It usually prints
nothing about them.

Leave any step the output suggests to the user, such as deleting a lock file or
storing again. Do not run the store again, and do not push another way.

## 3. When your host refuses the command

The store pushes to a remote, so your host can refuse to run it. Then wfctl
never started, and there is no output to repeat. Tell the user what the host
said, that the state isn't backed up, and that they can run `wfctl store state`
in their own shell. Then stop. Do not push another way, such as with `git push`
or another client, and do not record the refusal with wfctl.
