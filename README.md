# Agent EasyEDA Assistant

A PCB-design co-pilot for [Claude Code](https://claude.com/claude-code). It drives a
locally running **EasyEDA Pro** desktop app through a WebSocket bridge, carries a curated
knowledge base of PCB design rules and reference circuits, and ships ~140 deterministic
scripts that take a board from a coordinate-free block plan to Gerber, BOM and CPL files
ready for JLCPCB. A `kicad` branch targets **KiCad 10** with the same workflow, files-first.

The pre-loaded domain expertise is 3D-printer control electronics (stepper drivers, Klipper
CANbus toolhead boards, power distribution, MCU circuits) and, more recently, avionics and
communications boards. General-purpose PCB work is supported too.

This is not a chatbot that answers questions about EasyEDA. It is an agent that reads a
design intent, generates the schematic, places and routes the board, verifies every stage
with a real gate, and hands specific decisions back to the human.

---

## What the agent actually does

The work is an eight-stage state machine (`boardstate.py`). Every stage has an owner, a set
of gates that must pass, and, where the owner is the user, a handoff the agent cannot cross
on its own.

| Stage | Agent | User |
|---|---|---|
| **A** Schematic | Authors a coordinate-free `plan.json`, compiles it to an IR, validates, generates the sheet, verifies the netlist. | Reviews the rendered plan before anything is drawn. |
| **B** Placement | Solves block placement, floorplans, scores against hard gates (courtyard overlap, containment, edge, locked parts) and cost ranks. | Places and locks the fixed parts first, fine-tunes by hand. |
| **C** Feedback | Proposes MCU pin reassignments priced in millimetres of routing saved, checks each GPIO can actually be that peripheral. | Approves each move. |
| **D** Widths + rules | Measures per-net width ceilings, installs net classes, writes the routing ladder (most critical net first). | |
| **E** Routing | Walks the ladder tier by tier: deliberate traces for power, kelvin sense and hot loops; the autorouter for the rest. | Hand-routes the dense part's critical nets first and locks them. |
| **F** Copper | Pours planes, verifies fill and connectivity, adds via drops and stitching vias, audits orphans. | |
| **G** Pre-fab review | Runs every gate, re-derives each part's layout rules from its datasheet, triages every finding. A read-only `board-verifier` sub-agent re-runs this stage independently. | Accepts or defers each finding. |
| **H** Silkscreen + ship | Designators, connector legends, lock pass, one-command manufacturing export to `outputs/`. | Places legends, **places the order**. The agent never spends money. |

Underneath the stages:

- **Schematics are compiled, not drawn.** The plan carries blocks, templates and nets, never
  coordinates. A solver produces overlap-free wiring from measured symbol metrics, and a hand
  edit made in EasyEDA is absorbed back into the plan as a signal to the solver, not pasted
  back as an x/y.
- **Every mutation is a script.** The agent chooses the script, supplies its input and reads
  its output. It does not improvise `eda.*` calls against the live document.
- **Every claim has a gate.** Schematic completeness (`circuitcheck`, ~70 rules with stable
  IDs such as `CAN-TERM-120` and `I2C-PU-PRESENT`), netlist equality (`schlint`), placement
  legality (`placescore`), routability, escape room, plane necks and ampacity (`planecheck`),
  copper connectivity (`netconnect`), datasheet layout rules (`dsrules`), pin capability
  (`pincap`), and DRC. Gates print what they cannot see, so a green exit is not mistaken for
  a pass.
- **Provenance travels with the design.** `dsdb.py` builds a per-board datasheet database
  (markdown plus sha256 per document) and `refcite.py` records which vendor figure each
  schematic block was derived from.
- **The self-annealing loop.** When something breaks: fix the script, re-verify against the
  live app, update the directive, store the lesson. Verified live-app traps live in the
  script tables and in `skill-observations/`.

`PROCESS.md` is the narrative walk through all of this. `CLAUDE.md` is the operating manual
with the full script and knowledge tables. `AGENTS.md` is the map of how the repo is organised.

---

## How it talks to EasyEDA Pro

```
Claude Code ──HTTP──► bridge server (localhost:49620) ──WebSocket──► gateway extension ──► EasyEDA Pro
```

The EasyEDA Pro API only exists inside the running app, so there is no headless mode and no
CI path. The bridge server ships with the
[`easyeda-api` skill](https://github.com/easyeda/easyeda-api-skill)
(`node scripts/bridge-server.mjs`). The gateway on the EasyEDA side is either the third-party
`run-api-gateway` extension or this repo's own extension, which is a drop-in replacement for it.

```bash
curl -s http://localhost:49620/health                      # expect "edaConnected": true
curl -s -X POST http://localhost:49620/execute \
     -H "Content-Type: application/json" \
     -d '{"code":"return await eda.dmt_SelectControl.getCurrentDocumentInfo();"}'
```

A live preview panel (`preview/`, `http://localhost:3737`) renders the open PCB and the
schematic plan inside VS Code, pushes refreshes after each mutation, holds approval gates the
user clicks, and takes checkpoints of the active document for one-call rollback.

### The extension in this repo

`src/` builds an EasyEDA Pro extension (`.eext`) named **Agent Assistant** that adds a header
menu with **Connect Bridge / Bridge Status / Disconnect Bridge**. It speaks the same
`register` / `execute` / `result` / `error` protocol as `run-api-gateway`, scans ports
49620 to 49629 over pure WebSocket (mixed-content safe, so it also works in the browser editor
at pro.easyeda.com), auto-connects on startup and reconnects on drop.

```bash
npm install
npm run build            # -> build/dist/agent-easyeda-assistant_v*.eext
```

Install the `.eext` through **Extensions Manager** in EasyEDA Pro and enable
**Config → "Allow interactive with external" + "Show at header menu"**.

---

## Getting started

**New to PCB design?** Read the [beginner's manual](docs/pcb-design-manual.md): the whole process, from
requirements to the order. For fill-in prompts and saved checklists, open `docs/pcb-design-manual.html`
in a browser instead.

Prerequisites: EasyEDA Pro desktop (V3.2.x), Node.js ≥ 20.17, Python 3.11+, Claude Code, and
the `easyeda-api` skill installed under `~/.claude/skills/` for its bridge server and API
reference. Windows is the tested platform.

1. Clone this repo and open it in VS Code with Claude Code.
2. Session start is automatic: a `SessionStart` hook runs `.claude/scripts/bootstrap.mjs`,
   which installs any missing npm and Python dependencies (`requirements.txt`) and starts the
   preview server. It is idempotent and takes about 0.2 s when everything is already present.
3. Start the bridge server, open EasyEDA Pro, and connect the gateway
   (**Agent Assistant → Connect Bridge**, or **API Gateway → Reconnect** for `run-api-gateway`).
4. Run the diagnostic before touching any board:

   ```bash
   python .claude/scripts/edacheck.py
   python .claude/scripts/boardstate.py status --board <board>
   ```

   `edacheck` walks bridge → gateway → window → active document → board identity → watcher →
   preview → caches in dependency order and prints the fix for the link that actually broke.
5. Ask for a board. "Design a new board for X", "what's next on this board", or "is this ready
   to fab" all route through the `board-creation` skill, which owns the state machine.

Python dependencies are deliberately few: PyMuPDF (render datasheet pages so figures are read
visually), shapely, numpy and scipy (real component outlines and via-space rasterisation in
the placement gates). Every gate degrades to a conservative bounding-box check if they are
absent.

---

## Owner gates are enforced, not described

`.claude/hooks/plan-guard.mjs` is a fail-closed `PreToolUse` hook. It blocks the actions
reserved for the human, declared in `.claude/plan-guard.config.json` and tested by
`node .claude/hooks/plan-guard.test.mjs`:

- placing a JLCPCB PCB or SMT order,
- mutating a shared EasyEDA or KiCad library,
- force-pushing or rewriting git history,
- deleting the measured footprint cache,
- switching git branches while EasyEDA Pro has a project open,
- writing the `.eprj2` project file, a `board.json` binding, or a `.kicad_pcb` / `.kicad_sch`
  by hand instead of through the toolchain.

A block is a stop-and-report, never a detour.

---

## Repository map

| Path | What it is |
|---|---|
| `CLAUDE.md` | The operating manual: verified API facts, every script and knowledge file with a one-line contract, hard rules, safety facts. |
| `AGENTS.md` | How the repo is organised (Directives / Orchestration / Execution), artifact classes, the annealing loop. |
| `PROCESS.md` | What the agent does, process by process, with what each gate catches and what it is blind to. |
| `knowledge/` | Design rules, SOPs, reference designs, circuit-support rules, per-part layout rules, reusable circuit blocks. `knowledge/AGENTS.md` carries each file's contract. |
| `.claude/scripts/` | The execution layer: ~140 Python scripts (about 40 of them `*_k.py` for the KiCad branch). `.claude/scripts/AGENTS.md` carries each script's contract. |
| `.claude/skills/` | Task loops: `board-creation`, `schematic-generation`, `datasheet-database`, `datasheet-layout`, `pcb-part-swap`, `pcb-bulk-select`, `easyeda-ui-dom`. |
| `.claude/agents/` | `board-verifier`, the read-only pre-fab second opinion. |
| `.claude/hooks/` | `plan-guard.mjs` and its test. |
| `boards/<board>/` | Committed design source per board: plan, IR, netclasses, placement constraints, datasheet database, build state. Some boards are directory junctions into their product repos. |
| `preview/` | The live PCB and schematic-plan panel on `:3737` (render engine ported from easyeda-copilot, MIT). |
| `src/`, `iframe/`, `locales/`, `extension.json` | The EasyEDA Pro extension. Everything else is `.edaignore`d out of the package. |
| `outputs/<project>/<dated-run>/` | Deliverables ledger (Gerber, BOM, CPL). Gitignored; `git add -f` a run to version a fab record. |
| `skill-observations/` | The annealing log and the cross-cutting principles distilled from it. |
| `.tmp/`, `datasheets/`, `inputs/` | Intermediates and reference caches. Deletable and regenerable, never committed. |

---

## The KiCad branch

The `kicad` branch is the files-first toolchain for **KiCad 10.0.6**. There is no bridge: the
agent writes `.kicad_sch` / `.kicad_pcb` / `.kicad_pro` / `.kicad_dru` through a lossless
s-expression layer and asks `kicad-cli` to judge them (ERC, DRC, netlist, schematic parity).
Freerouting runs headless for routing. The same eight stages, the same offline gates, its own
preview panel on `:3838`. Start there with:

```bash
python .claude/scripts/kicadcheck.py --board <board>
python .claude/scripts/kicadtest.py          # 45-step end-to-end regression
```

Close EasyEDA Pro before changing branches; the guard hook refuses otherwise. Plan and
verified semantics: `knowledge/kicad-fork-plan.md`, `knowledge/kicad-semantics.md`.

---

## Design safety facts the agent will not violate

A short list is kept in `CLAUDE.md` and enforced through the rulebook. Among them: a 15 A
heated-bed rail is a pour, not a trace; every stepper driver gets a VM bulk cap and a TVS and
is never hot-plugged; a CAN bus has exactly two 120 Ω terminators at its physical ends; a
reverse-polarity P-FET at 24 V or 48 V needs a gate-source Zener; heater and fan gates get a
10 kΩ pulldown; mains needs 3 to 4 mm creepage enforced through net-class clearance because
EasyEDA Pro has no creepage DRC.

---

## Credits and license

Apache License 2.0, see `LICENSE`.

The extension scaffold and build tooling derive from
[easyeda/pro-api-sdk](https://github.com/easyeda/pro-api-sdk) (Apache-2.0). The preview
panel's render engine is ported from
[biosshot/easyeda-copilot](https://github.com/biosshot/easyeda-copilot) (MIT). The bridge
protocol follows the [easyeda-api skill](https://github.com/easyeda/easyeda-api-skill). The
repo is organised per the
[DOE Framework](https://github.com/vjvarada/DOE-Framework-Agentic-AI). EasyEDA and JLCEDA are
trademarks of their owners and are used here only to describe what the extension works with.
