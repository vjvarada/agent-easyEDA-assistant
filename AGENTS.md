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

## Safety gates (non-negotiable)

- `placePcbOrder()` / `placeSmtComponentsOrder()` spend real money — explicit
  per-order confirmation, always.
- Checkpoint (`POST :3737/api/checkpoint`) before any mutation run; restore is
  one call.
- Never mutate shared/public libraries; never hand-drive `eda.sch_*` for
  from-scratch drawing (use the schlayout→schplan→schgen→schlint pipeline).
