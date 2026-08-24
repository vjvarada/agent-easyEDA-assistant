# Agent EasyEDA Assistant — DOE organization

This repo is organized per the **DOE Framework**
([vjvarada/DOE-Framework-Agentic-AI](https://github.com/vjvarada/DOE-Framework-Agentic-AI)):
**Directives** (what to do, natural language) → **Orchestration** (the LLM decides
routing and applies judgment) → **Execution** (deterministic scripts do the work).
The layers here are Claude-Code-native; this file is the map. The operating manual
with the verified API facts is **CLAUDE.md** — read it first.

## Layer map

| DOE layer | Lives here | Notes |
|---|---|---|
| **Directives** | `knowledge/*.md` (SOPs, design rules, reference designs), `.claude/skills/*/SKILL.md`, `CLAUDE.md` | SOPs carry APPLIES-WHEN qualifiers and a normative myth ledger (rules NOT to enforce). Skills bundle a directive with its scripts. |
| **Orchestration** | The agent session (Claude Code) | Reads directives, sequences tools, applies judgment, holds approval gates. |
| **Execution** | `.claude/scripts/*.py` (bridge tools: schgen, mfgexport, coppergen, …), `.claude/skills/*/scripts/`, `scripts/` (OS-level launch/CDP utilities), `preview/` (live render server) | Deterministic, verified against the live app; either succeed or fail loudly. |

**Tool registry equivalent:** the script/skill tables in CLAUDE.md are the
registry — always in context, one line per tool with when-to-use. `edaapi.py`
is the schema lookup for the `eda.*` API surface. Before writing a new script,
check both tables; before calling an unknown API, look it up — never guess.

## Artifact management (the rules that keep the repo clean)

| Directory | Class | Rule |
|---|---|---|
| `outputs/<project>/<export-date>/` | **Deliverables** | Gerber/BOM/CPL the user orders from. `mfgexport.py` archives every run here automatically (Desktop copy remains the upload set). Gitignored; `git add -f` a run to version a fab record. Never edit in place — re-export to a new dated folder. |
| `.tmp/` | **Intermediates** | Debug captures, scratch plans, logs, superseded scripts. Deletable at any time, never committed, always regenerable. Anything a task produces that isn't a deliverable or knowledge goes here — never the repo root. |
| `datasheets/` | **Reference cache** | Fetched PDFs + page renders (`datasheet.py`). Gitignored, regenerable by re-fetch. |
| `inputs/<project>/` | **Reference cache** | External requirement/spec repos cached locally (often private). Gitignored, regenerable by re-fetch (`gh api .../tarball`). |
| `boards/<board>/` | **Design source** | Committed. Per-board build spec, block plan, schgen IR — the inputs the pipeline compiles into the live EasyEDA project. Deliverables still go to `outputs/`. |
| `knowledge/`, `.claude/skills/`, `.claude/scripts/` | **Source of truth** | Committed. Improvements land here via the self-annealing loop. |
| `memory/` (Claude auto-memory, outside repo) + `skill-observations/` | **Memory** | Verified live-app facts → memory files; skill-improvement observations → `skill-observations/log.md` (reviewed periodically, integrated into skills). |
| `src/`, `iframe/`, `locales/`, `extension.json` → `build/dist/*.eext` | Extension product | The gateway extension itself; `knowledge/` + agent files are `.edaignore`d out of the package. |

**Key principle (DOE):** local files are for processing; deliverables live where
the user consumes them (Desktop upload set + `outputs/` ledger). Everything in
`.tmp/` and `datasheets/` can be deleted and regenerated.

## Self-annealing loop (already in force)

When something breaks: fix it → update the script → re-verify against the live
app → update the directive (SOP/skill/CLAUDE.md) → store the lesson (memory file
for live-app facts, `skill-observations/log.md` for skill-process gaps). Examples
on record: pour closed-ring format, netclass create no-op, CPL rotation offsets.

## Compiling directives into the tools (the gap that bites)

**A directive that lives only in `knowledge/` is not enforced.** Every Execution-layer
tool carries its own configuration, and wherever that configuration contradicts a
directive, the tool wins — silently, because it has no idea a directive exists.

Verified 2026-08-22: the stackup directive *"4-layer SIG–GND–GND–SIG, the inner pair
is solid ground"* is written in three knowledge files. EasyEDA's built-in autorouter
keeps its own record, `['RULE','AUTO_ROUTER','Common']`, which shipped as
`layers:[1,2,15,16]` — and layer ids 15/16 are typed `SIGNAL`, so nothing in the app
knows the inner pair is meant to be ground. Left alone it filled both planes with 189
signal segments across 44 nets. The fix was not more documentation; it was
**compiling the directive into the tool's own config** (`netrules.py --install`
writes `layers:[1,2]`).

So for any directive a tool could violate, ask: **where does that tool store its own
opinion of this, and have we written to it?** Rules-as-code
(`boards/<b>/netclasses.json` → `netrules.py`, `netclass.py`) exists for exactly this
boundary. Same shape as the pattern already in force for schematic generation: the
plan is compiled, not narrated.

### The way back out — overriding a compiled directive

Compilation creates a hazard in the opposite direction, and it caught this exact
directive one day later. 2026-08-23 the user said *"I'm going to be routing on all
four layers"*, reversing the stackup rule above.

**Before compiling, an override that lived only in conversation was merely forgotten
next session. After compiling, it is actively reverted** — the next
`netrules.py --install` would have restored `layers:[1,2]`, and the user would have
found their decision undone by a tool run they had no reason to connect to it.

Worse, the compiled entry carried its own `_doc` rationale *with the evidence behind
it*. Recording evidence is right, and it is also a trap: the next reader meets a
persuasive, sourced argument for the opposite of what the user decided, with no record
that a decision was ever taken, and "fixes" it back.

> **An override of a compiled directive must land in the compiled artifact, and must
> rewrite the rationale, not just the value.** Changing the value alone leaves a live
> argument against itself sitting in the file.

Write the new value, the attribution and date, that it **supersedes** the prior
reasoning, and the consequences now *accepted* rather than treated as defects. Do not
delete the superseded rationale — recording why the old reading was reasonable is what
stops the next session re-deriving it and re-litigating a settled decision.

## Before declaring a capability missing

Two failure modes seen repeatedly, both of which end with the agent telling the user
to do manual work that was actually scriptable:

1. **A truncated listing is not evidence of absence.** `edaapi.py PCB_Drc | head -40`
   cut the alphabetical list mid-way; `saveRuleConfiguration` sat just past the cut,
   and the conclusion "rule config is UI-only" went to the user as fact. One dead
   method (`overwriteCurrentRuleConfiguration`, a genuine silent no-op) does not mean
   the capability is missing — read the whole surface first.
2. **A `false` return can be an argument-shape bug, not a permission refusal.**
   `saveRuleConfiguration` returns `false` for the `{name, config}` wrapper that
   `getCurrentRuleConfiguration()` hands back, and `true` for the inner `config`
   object alone. Distinguish `undefined`/no-op (feature gated) from `false`
   (call is live and rejecting your input) before concluding anything.

When a capability really is gated, say which of the two it is and what was tried.

## Safety gates (non-negotiable)

- `placePcbOrder()` / `placeSmtComponentsOrder()` spend real money — explicit
  per-order confirmation, always.
- Checkpoint (`POST :3737/api/checkpoint`) before any mutation run; restore is
  one call.
- Never mutate shared/public libraries; never hand-drive `eda.sch_*` for
  from-scratch drawing (use the schlayout→schplan→schgen→schlint pipeline).
- **Anything shared that you modify while probing, restore.** App-level presets
  (e.g. the `JLCPCB Capability(...)` design-rule configurations) are global across
  every board the user opens — a board-specific edit left in one is a landmine for
  the next project. Back it up first, restore it after, and verify by read-back that
  the live document kept what it needed independently.
