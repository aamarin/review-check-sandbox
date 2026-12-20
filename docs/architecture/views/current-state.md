# wfctl as it stands

A drawing of the modules wfctl ships, the bands they fall into, and the three
places the bands do not hold. It **describes**; it does not constrain. The
records under `docs/architecture/` constrain, and this file lives one directory
down from them because `wfctl.arch.load_records` globs `*.md` non-recursively at the
arch root — a view placed there would be read as a record and reach agents
through `wfctl arch context` as if someone had agreed to it.

Derived from `wfctl/*.py` at `793fd95`. What keeps it honest is
`tests/test_architecture_view.py`, which re-derives the import graph and fails
when this drawing stops matching it. See **Staleness** below.

```
   ╭─ surface ─────────────────────────────────────────────────────────╮
   │ _entry 43                                          3 out · 0 in   │
   │   └─► cli 5266                                    15 out · 1 in   │
   │   └─► guard ─► guard._hook 246                     4 out · 1 in   │
   │   └─► session ─► session._restart ─► domain                       │
   │ session._restart_send 121   the restart's sender, own process     │
   ╰───────────────────────────────────────────────────────────────────╯
      │      ╎ 6 private crossings into _pipeline (2 from _declared)
      ▼      ▼
   ╭─ domain ─────────────────────────────────────────────────────╮
   │ _pipeline 439   _evidence 603                                │
   │ _verify 245     _shape 260                                   │
   │ _change 199     _stall 137       _declared 302               │
   │ _plan_review 114   _completion 150   _spec_store 1072        │
   │ _sections 206  _review_config 510  _review 3027              │
   │ _review_gate 723  _review_notes 312  _design_exceptions 333  │
   │ _record_gate 110   _contract 490                             │
   │ ┌ install/ ────────────────────────────────────────────────┐ │
   │ │ _bundle 126   _settings 173   _workmux 274               │ │
   │ │ _bob_settings 60   _pr_template 53                       │ │
   │ │ (_provenance sits in resolution)                         │ │
   │ └──────────────────────────────────────────────────────────┘ │
   │ ┌ arch/ ───────────────────────────────────────────────────┐ │
   │ │ _records 1046   _contexts 172   _views 155               │ │
   │ │ _drawing 610   _threat_codes 305   _frontmatter 41       │ │
   │ └──────────────────────────────────────────────────────────┘ │
   │ ┌ guard/ ──────────────────────────────────────────────────┐ │
   │ │ _guard 784   (guard and guard._hook sit in surface)      │ │
   │ └──────────────────────────────────────────────────────────┘ │
   │ ┌ session/ ────────────────────────────────────────────────┐ │
   │ │ _session 247   _session_report 431   _archive 539        │ │
   │ │ _restart 751   _issue_check 295   _spec_copy 173         │ │
   │ │ _auto_continue 271   _state_store 1248   _reports 102    │ │
   │ │ _git_errors 93   _edits 125   _protected 23              │ │
   │ │ (_restart_send in surface, _copy_out in mechanism)       │ │
   │ └──────────────────────────────────────────────────────────┘ │
   │ ┌ evidence/ ───────────────────────────────────────────────┐ │
   │ │ evidence 85   _events 342   _mode 110                    │ │
   │ │ _prompted 117   _timings 443                             │ │
   │ │ _faults 880   _fault_copy 360   _fault_outcome 139       │ │
   │ │ _junit 82   _corrections 308   _brief 411  _cap_facts 109│ │
   │ │ _findings 861   _rounds 616   _folders 321               │ │
   │ │ _deliveries 731   _plan_corrections 476                  │ │
   │ │ _kept_heads 595   _scope 603                             │ │
   │ └──────────────────────────────────────────────────────────┘ │
   │ ┌ tracker/ ────────────────────────────────────────────────┐ │
   │ │ tracker 66   _tracker 497                                │ │
   │ └──────────────────────────────────────────────────────────┘ │
   ╰──────────────────────────────────────────────────────────────╯
      │ ▲
      │ ┊  core._paths      → tracker.load_key_pattern  ← the one upward
      ▼ ┊  tracker._tracker → core.DEFAULT_KEY_PATTERN    edge, and the
   ╭─ resolution ─────────────────────────────────────╮     only cycle
   │ core 218   core/_paths 931   core/_manifest 42   │
   │ install/_provenance 173   core/_branch_id 168    │
   │ core/_private 292                                │
   ╰──────────────────────────────────────────────────╯

   ╭─ mechanism ──────────────────────────────────────╮  ◄── arch session._session
   │ core/_io 43                       0 out · 7 in   │      evidence._events
   │ core/_md 98                       0 out · 4 in   │      evidence._mode
   │ session/_copy_out 108                            │      tracker._tracker _verify cli
   ╰──────────────────────────────────────────────────╯  ◄── arch _shape
                                                             _evidence _completion
```

`_entry` is drawn above the two it reaches because it is the only one with no
importer: it is what the console script resolves to, and it decides which of the
other two answers. It reaches `guard._hook` through the `guard` package, whose
one re-export loads on first use. The package sits in surface with `guard._hook`
because that re-export is the hook, while `guard._guard` holds the rules and
sits in domain. `guard._hook` imports `guard._guard` directly. It imports `core` only
when a command is about to be refused, to find the spec root and the state
root, and `_spec_store` only when that command also runs git, to ask whether
the spec root takes commits. It imports `_review_gate` only when a command
contains `gh`, `merge`, `sign`, `authorize`, `notes`, or `--mirror`. That module imports `_review`,
`_review_config`, and `core` only after a command has matched. When the check
can't reach an answer, it raises, and `guard._hook` prints the refusal from
`guard._guard`, since evidence may not import the guard.
None of these imports pulls in `cli`, which is what lets the guard run without
it, as the surface split below explains. The line
counts were re-derived for #314, which split `_pipeline` into it and `_evidence`
and is why this drawing changed at all then. #364 added a third and a fourth:
`cli` reaches `_pipeline._apply_block_hold` directly from `next_cmd`, the same
private-crossing shape as the two `_infer_steps`/`_current_step_name` calls
beside it and for the matching reason, and `_pipeline._STEP_NAMES` from
`blocked_cmd`, which needs the pipeline's terminal step name to hold something
once every step reads `done` — see **Ten private names cross a module
boundary** below.

`core._io` is drawn at the bottom because it may be imported from anywhere and
imports nothing back — not because resolution reaches it. Neither `core._paths` nor
`core._manifest` imports `core._io`; its five importers are the four domain modules and
`cli`, named beside the box. A band below another is *available* to it, not
used by it.

**An arrow is an import that exists in the source today.** `A → B` means some
statement in `A` imports a name from `B`, whether at module load or inside a
function. It does not mean a call at runtime, a data flow, or a dependency
anyone intended. Numbers are lines of code; `out`/`in` count modules, not
imports.

**A band groups modules by what they may depend on**, not by subject. Edges run
downward or sideways: a module may import anything in its own band or any band
below it. One edge runs upward, and it is drawn.

## The bands

| Band | What it owns | Test that a module belongs |
|---|---|---|
| **surface** | Everything a user or agent can invoke: argument parsing, console output, exit codes. | Removing it changes what `wfctl --help` lists. |
| **domain** | One area of wfctl's subject each — the pipeline, the records, the archive, the tracker, worktrees, settings. | It answers a question about wfctl's problem, not about this machine. |
| **resolution** | Where things are on *this* checkout: repo root, branch, spec root, arch root, state dir, the manifest that declares them. | Its answer changes when you move the checkout, not when you change the feature. |
| **mechanism** | Primitives with no subject of their own: replacing a file without a half-written one surviving a crash, and finding where a fenced block starts and ends. | It would be correct in a program that was not wfctl. |

The bands were recovered from the graph, not imposed on it: 13 of 14 modules
already obey them. That is the useful finding — a layering exists and nobody had
written it down, so nothing could hold it.

The bands are Evans' responsibility layers, and the rule that a band may use any
band below it is the relaxed layered system he pairs them with (*Domain-Driven
Design*, ch. 16, "Responsibility Layers"). Evans also argues against how these
bands were found. Layers recovered from the dependency graph are what he calls
ad hoc layering, which shows what imports what and says nothing about what each
layer is for. The third column of the table is what answers him; each band is
admitted by a test of responsibility (what the module answers a question
about), not by a test of imports. A band whose test ever becomes "it imports
only from below" has fallen back into the form he warns against.

## What separates each band, and what breaks if it moves

**surface / domain.** `cli` holds every `typer` decorator and every
`typer.Exit`, and no domain module imports `typer`. Move that line and the
domain modules become unusable from anything but a terminal — the pipeline
inference that `speckit-orchestrate` reads would come back wrapped in ANSI, and
`pipeline-state-is-one-payload` would have no payload to transform. `cli` is
3627 lines because it is the one place all thirteen meet; that is a consequence
of the boundary, not evidence against it.

The boundary holds for control flow and **leaks on output** — see below. It is
drawn here as one line because that is how it reads from the import graph, which
is the third thing this drawing cannot show you.

**domain / resolution.** `core._paths` answers "where" and never "what should happen
next". Move the line up and every domain module grows its own idea of where the
spec dir is, which is the split-artifact failure `resolve_spec_dir`'s docstring
already refuses. Move it down and `core._paths` starts deciding pipeline questions.
`core._private` answers the same question for files that mustn't sync, and refuses
a folder a repository could commit. `session._state_store`, in domain, keeps those
files out of every push.

**resolution / mechanism.** Both modules here know nothing about wfctl: `core._io`
knows about tempfiles and `os.replace`, `core._md` about where a fenced block starts
and ends. Neither can name a spec dir, a branch or a pipeline step, and that is
what the band collects.

**The band was called `durability` until `core._md` joined it, and the rename is the
correction rather than the change.** The third column has always been the
admission rule and it decided every module here; the name and the "owns" cell
described the single member that happened to satisfy it, so a second member
satisfying the same rule and writing no bytes made them read as a contradiction.
Naming the band after its own test is what stops the next generic primitive
having to argue about a word.

Move the line and each is reimplemented per caller, which is where both came
from. The first caller to write a plain `open(...).write()` loses a
`next-step.md` to a crash and nothing announces it; the three that each had
their own fence walker disagreed about what closes one, so a document quoting a
fenced example had the rest of the quotation scanned as prose.

## Where the bands do not hold

### One cycle, over one constant

```
   core._paths.resolve_spec_dir      ──► tracker.load_key_pattern(repo_root)
   tracker._tracker.load_key_pattern ──► core.DEFAULT_KEY_PATTERN
```

Both are function-local imports, and neither has to be. Each package
re-exports lazily, so a top-level import on either side would still load
cleanly. `core/_paths.py` keeps its four imports local so that loading `core`
doesn't load `tracker`, until #901 decides which way the two depend.
`tracker/_tracker.py` gives no reason for its one. Everything crossing the
cycle is one string, `r"\d+"`. Decided in `tracker-owns-the-issue-key-shape`.

### Ten private names cross a module boundary

```
   cli       → _pipeline._current_step_name  which step still blocks
   cli       → _pipeline._infer_steps        the whole inference
   cli       → _pipeline._apply_block_hold   the host-block override, for `next`
   cli       → _pipeline._outstanding_pass   which pass holds the step up
   _contract → _evidence._REQUIRED_SPEC_SECTIONS  the sections a spec must carry
   _contract → _evidence._REQUIRED_PLAN_SECTIONS  the sections a plan must carry
   _declared → _pipeline._STEP_NAMES         the step a declaration may name
   _declared → _pipeline._STEPS              the passes it is ordered against
   arch._contexts → arch._records._key_value  the header lines it reads, by the same scan
   arch._views    → arch._records._frontmatter  a view's `covers` line, read with the records' parser
```

Named without line numbers on purpose: these ten are the `crossings` block
below, which the test holds. A line number here would be a second copy that
nothing checks, and `cli.py`'s numbers moved twice while this file was written.

`_pipeline.py:53` states the rule the module intends — *"Public because `cli`
imports them — the data above stays private"* — and six names on that same
module break it. `_apply_block_hold` joins the other two for the reason
`next_cmd` gives inline: `build_report` already composes it with `_infer_steps`,
but `next` cannot call `build_report` itself (`next_step_content`'s own docstring
says why — a second read of the gate's git and verify work against artifacts an
implementing agent may be rewriting) so it recomposes the same two calls
`build_report` makes. Decided in `the-underscore-is-the-module-contract`.
`blocked_cmd` used to reach `_STEP_NAMES` for the pipeline's last step, and
names `implement` instead since #679 put `review` after it.

`_outstanding_pass` and `_STEPS` are #339's, and they break the rule one level
further down for the reason the three above break it at the top. A step's passes
are the same table with another row: `next` reaches `_outstanding_pass` to name
the pass holding a step up, which is what it already reaches
`_current_step_name` for one level higher. `status` needs the same answer and is
not a second crossing — it calls `build_report`, which is public and composes
`_outstanding_pass` itself. And `_declared` reads
`_STEPS` because ordering a repository's declared pass against wfctl's own means
knowing what wfctl's own are called. `_declared` reaches `_STEP_NAMES` so that
a declaration naming a step wfctl does not have is a `wfctl check config`
finding rather than a silent drop.

### Two domain modules print, and the graph cannot see it

```
   tracker/_tracker.py:23   console = Console(highlight=False)    6 console.print
   _verify.py:25            console = Console(highlight=False)   10 console.print
   core/_paths.py:49        raise SystemExit("wfctl: not a git repository")
```

The surface band is supposed to own console output and exit codes. Two domain
modules emit rich markup directly, and `core._paths` — a band lower still — exits the
process. Both were deliberate locally: `tracker._tracker`'s `highlight=False` carries the
comment *"this output is parsed by agents, so keep it plain"*, which is a module
solving the ANSI problem for itself rather than being kept out of it.

**No arrow above shows this**, and no version of that drawing could: `rich` is a
third-party package, so a domain module importing it creates no *internal* edge.
The band model is defined over the import graph, and this leak is invisible to
it. That is a limit of the whole method here, not an omission in this diagram —
which is why it is written out rather than drawn.

Undecided. Unlike the three above, this one has no record: it was found during
review of this view rather than in the pass that produced it, and #149 phase 1
does not pre-decide what phase 2 moves.

### The surface band split, because importing it got expensive

```
   wfctl (console script)
     └─► _entry        argv dispatch, and nothing else
           ├─► guard   one path: stdin, git, exit code       ~34 ms
           └─► cli     every other path: typer + rich        ~82 ms
```

`cli` is surface and always was. `_entry` and `guard._hook` are surface too, and they
exist because one caller could not afford to enter the band through `cli`:
`hook worktree-guard` runs before every Bash call an agent issues, and reaching
it through `cli` cost `typer` (47.5 ms) and `rich.console` (26.7 ms), neither of
which that path uses (#135).

So this is a band with two doors rather than a new band. The decision still
lives in `guard._guard`, one band down, and both doors reach it the same way — which
is what makes the split safe to have: `_entry` holds no policy, and `guard._hook` holds
none either, beyond deciding which fields of a payload it trusts. It also hands
`guard._guard` the spec root and the state root so the guard can exempt them, and it
asks `core` where both are rather than deciding that itself. Which folders in
the spec root take commits is a fact about the filesystem, so `guard._hook` asks git
through `_spec_store.owns_branch`, the same rule the store applies before it
commits, and `guard._guard` decides what the answer allows.

#371 added a second fast-path argv beside the guard's: `hook session-restart`
runs on every reply end, and `_entry` reaches `session._restart` through the
`session` package, whose re-exports load on first use. The package sits in
surface for the same reason `guard` does. `session._restart` is domain rather
than surface because it holds the restart's whole decision, the way
`guard._guard` holds the guard's. `session._restart_send` is surface: it is a
process entry point that parses a plan off argv and decides nothing, started
detached by `session._restart` and imported by nothing.
`session._auto_continue` sits in domain beside `session._restart` for the
same reason: it holds the auto-continue Stop hook's whole decision, and
`_entry` reaches it through the `session` package (#1009).

**What this costs.** `cli` is no longer the only surface module, so "does `wfctl
--help` list it?" stops working as the band's membership test — it lists neither
of these. The test that still holds is the band's description rather than its
proxy: both parse input, both decide an exit code, and neither answers a question
about wfctl's subject.

## Two things the drawing cannot show

**`_pipeline`'s public entry point is `build_report`.** The drawing counts the
private crossings into `_pipeline`, but doesn't show the public function that
composes them. **Ten private names cross a module boundary** above lists those
names and says why `next` and `_declared` still reach them directly.
`infer_pipeline`, an older public function with no production callers, was
removed in #115.

**`core._io` is not purely mechanism.** Two functions: `write_atomic` would
be correct in any program; `append_event` knows the filename `events.jsonl`.
`load_agentconfig`, which knew `current.json` and had no callers, is gone — the
easy half of the same finding, cut ahead of the move. Decided in
`io-owns-durability-not-domain-files`.

## The pipeline, one layer up

`_STEPS` (`_pipeline.py:21`) is eight entries, each a command and one `auto`
flag. The first entry, `brainstorm`, runs the four gates `design-levels`
defines, two of which write durable records. One flag governs four gates, so
"return to level 2" — a routing outcome #122's record format and #127 both emit
— names a destination the step table cannot address. Decided in
`brainstorm-is-one-step-with-addressable-levels`.

## Staleness

The drawing is checked, not trusted. `tests/test_architecture_view.py` parses
the three blocks below out of *this file*, re-derives the import graph from
every module under `wfctl/` with an AST pass, and fails if they disagree. A
module inside a context's package is named by its package, so
`wfctl/install/_bundle.py` is `install._bundle` and its `__init__.py` is
`install`. A new module with no
band, an edge that runs upward, an eleventh private crossing, or a crossing that
gets fixed without the drawing being updated — each of those turns the drawing
red rather than stale.

**What the check does not cover**, in rising order of how much it would hurt:

- The prose, the line counts, and whether a band still means what its table row
  says. These go stale silently; a reader who finds one wrong should edit it.
- **The box art above.** The test reads the three fenced blocks, not the
  picture, so the drawing carries a second copy of band membership that nothing
  compares. Add a module to `layers` and forget the box and the suite stays
  green while the picture is wrong. Every review of this file found something in
  the drawing the blocks got right.
- **Anything that is not an import.** The band model is defined over the import
  graph, so a responsibility leaking through a third-party package — the two
  domain modules printing, above — creates no edge and cannot be caught here by
  any refinement of this check. It is the class of drift with no mechanical
  answer, and the reason "how would we know this went stale?" is answered with a
  test *and* a section admitting what the test cannot reach.

```layers
surface     cli _entry guard guard._hook session session._restart_send
domain      _pipeline _evidence arch arch._records arch._drawing arch._threat_codes arch._frontmatter arch._contexts arch._views session._archive _spec_store session._state_store session._reports session._git_errors session._edits session._protected session._spec_copy guard._guard _verify tracker tracker._tracker tracker._attach session._issue_check _shape session._session session._session_report _change _sections _stall session._restart session._auto_continue _declared _contract _plan_review _completion _review_config _review _review_gate _review_notes _design_exceptions _record_gate evidence evidence._events evidence._mode evidence._import_check evidence._pre_open evidence._prompted evidence._timings evidence._faults evidence._fault_copy evidence._fault_outcome evidence._junit evidence._overrides evidence._corrections evidence._plan_corrections evidence._findings evidence._rounds evidence._folders evidence._kept_heads evidence._brief evidence._cap_facts evidence._deliveries evidence._scope evidence._plan_tables evidence._coverage evidence._walkthrough evidence._measure evidence._measure._activity evidence._measure._claude evidence._measure._collect evidence._measure._enrollment evidence._measure._records evidence._measure._render evidence._measure._sources evidence._measure._summary install install._bundle install._settings install._workmux install._bob_settings install._pr_template
resolution  core core._paths core._private core._manifest core._branch_id install._provenance
mechanism   core._io core._md session._copy_out
```

```upward
core._paths -> tracker
```

```crossings
cli -> _pipeline._current_step_name
cli -> _pipeline._infer_steps
cli -> _pipeline._apply_block_hold
cli -> _pipeline._outstanding_pass
_contract -> _evidence._REQUIRED_SPEC_SECTIONS
_contract -> _evidence._REQUIRED_PLAN_SECTIONS
_declared -> _pipeline._STEP_NAMES
_declared -> _pipeline._STEPS
arch._contexts -> arch._records._key_value
arch._views -> arch._records._frontmatter
```
