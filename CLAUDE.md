# Agent EasyEDA Assistant — PCB Design Co-pilot

This repo turns Claude Code into a professional PCB-design co-pilot that drives a
**locally installed EasyEDA Pro** desktop app and carries domain expertise for
**3D-printer control electronics** (stepper drivers, Klipper CANbus toolhead boards,
power distribution, MCU circuits). It is also an EasyEDA Pro extension scaffold.

General-purpose PCB design works too; the deep, pre-loaded expertise is 3D-printer boards.

The repo follows the **DOE framework** (Directives = `knowledge/` + skills;
Orchestration = this agent; Execution = `.claude/scripts/`) — layer map, artifact
classes, and self-annealing loop in **AGENTS.md**. The artifact rule that matters
every session: **deliverables → `outputs/<project>/<dated-run>/`** (mfgexport.py
archives there automatically), **intermediates → `.tmp/`** (deletable, never
committed), **never the repo root**.

---

## How I control EasyEDA Pro (the live path)

```
Claude Code ──HTTP──► Bridge Server (localhost:49620) ──WebSocket──► gateway extension ──► EasyEDA Pro
                                        (gateway = run-api-gateway, or this repo's own src/gateway.ts)
```

- Execute API code in the running app:
  `curl -s -X POST http://localhost:49620/execute -H "Content-Type: application/json" -d '{"code":"return await eda.dmt_SelectControl.getCurrentDocumentInfo();"}'`
- Health / connection: `curl -s http://localhost:49620/health` → expect `"edaConnected":true`.
- The bridge is `node scripts/bridge-server.mjs` in `~/.claude/skills/easyeda-api`. If it dies,
  restart it, then in EasyEDA click **API Gateway → Reconnect** (its port scan only runs at startup).
- The gateway extension needs **Extensions Manager → Config → "Allow interactive with external" + "Show at header menu"** checked. So does any extension whose menu should appear.
- The MCP tools `import_plugin` / `dev_plugin` / `get_console_logs` build/import/debug `.eext` extensions (separate from the live `/execute` path).

## Hard rules when writing `eda.*` code

1. **Never guess an API — but never read a whole class doc either.** Look it up with `edaapi.py`:

   ```bash
   python .claude/scripts/edaapi.py pcb_PrimitiveLine.create   # signature + params + returns
   python .claude/scripts/edaapi.py PCB_Drc                    # every method, one line each
   python .claude/scripts/edaapi.py -s "net class"             # search signatures
   python .claude/scripts/edaapi.py -e EPCB_LayerId            # enum members
   ```

   It reads the same verified `~/.claude/skills/easyeda-api/references/` tree (125 classes) but returns
   ~23x less text — those class docs run 9–50 KB of HTML tables, and reading one to recover a single
   signature is the largest avoidable token cost in this repo. Overloads and BETA markers are preserved.
   Only open the raw doc when `edaapi.py` genuinely lacks what you need (long `## Remarks`, examples).
   No entry in `edaapi.py` and none at `prodocs.easyeda.com/en/api/reference/pro-api.<class_lowercase>.html`
   ⇒ the API does not exist.
2. `console.log` is **forbidden** in extension code; only `console.warn` / `console.error`.
3. Every `eda.*` call is **permission-gated** — a doc-correct call can still return null/error due to
   license (Std vs Pro), edition, or document state. Handle nulls; don't assume a bug.
4. Wrap `eda.*` calls in try/catch; verify return **interfaces** (`get()` vs `getAll()` return different types).
5. Use **enums**, never numeric IDs (`EPCB_LayerId.TOP`, not a number). Document types: SCH=1, PCB=3, FOOTPRINT=4.
6. `pcb_Drc.check`, `sch_Document.autoLayout/autoRouting`, `sch_Netlist.setNetlist` are **BETA** — usable but may change. **`pcb_Document.autoRouting` is not BETA, it is ABSENT** on V3.2.149 (see workflow §6): the PCB autorouter is UI-only, driven by configuring its document record. For scripted routing use Freerouting.
7. The API is **runtime-bound** — it only runs inside the live app via the gateway. No headless/CI generation.

## Design workflow (what's automatable — see knowledge/easyeda-pro-automation.md)

1. `dmt_Project.createProject` → `dmt_Schematic.createSchematic` → `dmt_Pcb.createPcb` → `dmt_Board.createBoard`.
2. Source parts by LCSC part number: `lib_Device.getByLcscIds(['C####'])` — prefer **JLCPCB Basic parts**
   (no feeder fee). Parametric search: `lib_Device.search()` / `searchByProperties()`.
   For **live stock / price / Basic-vs-Extended and BOM enrichment**, use the `jlcpcb-parts` MCP
   (`search_components`, `get_component_details`) — EasyEDA has no native live-stock field. See
   knowledge/easyeda-pro-automation.md § "JLCPCB parts MCP". Needs approval on first session start.
3. Schematic: **the full toolchain is `schlayout.py → schplan.py → schgen.py → schlint.py`
   (plan → validate → generate → verify; verified end-to-end). Never hand-drive `eda.sch_*`
   for from-scratch drawing.** Author a block-level plan (no coordinates), let schlayout
   compile it against the measured symbol-metrics cache, and schgen gates on schplan +
   `preflight()` before it wipes anything. Under it:
   `sch_PrimitiveComponent.create(dev, x, y, subPart, rot, mirror, addIntoBom, addIntoPcb)`,
   then `getAllPinsByPrimitiveId` for **real** pin coords, `sch_PrimitiveWire.create(line, net)`
   (the `net` arg is a **global label** — same-named wires merge without touching),
   `sch_PrimitiveComponent.createNetPort(dir, net, x, y, rot)` (the one working label API — on
   `SCH_PrimitiveComponent`, not `sch_PrimitiveAttribute`; `createNetFlag`/`createNetLabel` hang).
   Designators: **no auto-annotation ever fires** — schgen forces designator = IR id via
   `modify()` (passing `supplierId` back, or v3 clobbers it). Wiring geometry is solved,
   not hand-tuned: collector rails for multi-pin power nets, global lane/jog marker
   allocation, marker-aware MST routing, rip-up repair, chain orientation — and gated on
   `wire_merge_lint` = 0 (crossings are safe; endpoint-touch/collinear overlap MERGES nets
   and destroys the absorbed net — verified live). Full spec:
   knowledge/auto-design-philosophy.md § "The overlap-free wiring solver".
4. PCB: `pcb_PrimitiveComponent.create()` (place footprint), `pcb_PrimitiveLine.create(net, layer, x1,y1,x2,y2,w)`
   (trace), `pcb_PrimitivePour.create()` (copper), board outline = draw lines on `EPCB_LayerId.BOARD_OUTLINE`.
5. Layers: `pcb_Layer.setTheNumberOfCopperLayers(n)`. Rules: `pcb_Drc.createNetClass()`,
   `createDifferentialPair()`, `overwriteNetRules()`. **Apply the net-class template in
   knowledge/pcb-design-rules.md.**
6. Route: **`pcb_Document.autoRouting()` DOES NOT EXIST on V3.2.149** ("is not a function", verified
   2026-08-22) — the built-in router is **UI-only** (Route → Auto Route). Drive it by *configuring* it
   instead: `netrules.py --install --apply` writes its config record and every net's width tier, then
   the user clicks it. Freerouting is the scriptable alternative (`dsngen.py` → CLI). Check:
   `pcb_Drc.check(false, true, true)` — **pass all three args**; argless returns a bare `false`.
7. Manufacture: **`.claude/scripts/mfgexport.py` does the whole export in one command** — Gerber + BOM + CPL
   from the *live* PCB, with the guarded CPL-rotation correction and OneDrive-Desktop-aware output. Under it,
   `getGerberFile()` (no args = JLC 4-layer set) / `getBomFile` / `getPickAndPlaceFile` are read-only and safe;
   extract bytes with `await f.text()` (CSV) or `arrayBuffer()`→chunked `btoa` (Gerber zip). Two traps it handles:
   (a) **EAGLE-imported IC footprints export the CPL `Rotation` off by a fixed per-footprint delta** — correct it in
   the CSV, never in-app (knowledge/eagle-migration.md §5; TD Toolboard preset `U2:0=270,U5:0=270,U6:180=90,U7:270=180`);
   (b) on Windows OneDrive-KFM machines the on-screen Desktop is `~/OneDrive/Desktop`, but `~/Desktop` (what
   `expanduser`/`GetFolderPath` return) is a *different* folder — write to the OneDrive one or the files "vanish".
   **`placePcbOrder()`/`placeSmtComponentsOrder()` spend real money — never call without explicit per-order
   confirmation**, even if the user pre-approved the surrounding automation. Same for anything that mutates a shared library.

**Gaps to work around:** no one-shot netlist→schematic (script it), no native PCB auto-placement
(place by coordinate), no KiCad import via API.

## Knowledge base (`knowledge/`) — consult before designing

| File | Use for |
|---|---|
| `auto-design-philosophy.md` | **Read before drawing any schematic or placing any PCB component from scratch.** Structure-before-geometry pipeline, block layout templates, labels-first wiring rule, 4-tier schematic verifier spec, 7-stage placement pipeline + scoring metrics, domain placement thresholds |
| `pcb-placement-pipeline.md` | **Read before placing or orienting any PCB component that is not already down.** The executable contract mirroring the schematic pipeline: coordinate-free `pcbplan.json` → measured footprint metrics → compile → score → review → gated apply, plus the **orientation semantics contract** (the rotation/mirror experiment that must run before any packer is written), the decision order when facing/uniformity/datasheet rules disagree, the **net-separation margin objective** (NS-Place: −79% DRVs, −50% vias vs wirelength-minimal placement — never optimise HPWL alone), the Freerouting place→route→score oracle, and the absorb loop for hand-dragged parts. Build order + the four live checks still open are in Part 7 |
| `easyeda-pro-automation.md` | API creation surface, org extensions, autorouting, sourcing, import/export, limits |
| `eagle-migration.md` | Migrating EAGLE `.sch`/`.brd`/`.lbr` → EasyEDA Pro: import mechanism, netlist-preserving workflow, BOM/LCSC relink + availability, ERC/DRC rebuild + LionCircuits.dru mapping |
| `pcb-design-rules.md` | JLCPCB fab limits, IPC trace-width-vs-current, thermal vias, creepage, **DRC/net-class template** |
| `house-rules-fracktal.md` | **The company's own PCB standard** — 6-layer stackup, 24 mil default trace, 8 mil clearance, 0.20 mm vias, 30 mil copper-to-edge, zero-violation-DRC-before-Gerbers. Sits ABOVE the fab minimum and below a per-board rule. Read before choosing net-class widths on any Fracktal board; carries the APPLIES-WHEN scope for the 24 mil default and three flagged conflicts (orphan pours, fine-pitch escape, which fab's drill floor binds) that must be resolved, not merged |
| `sop-placement-routing.md` | **Placement/routing methodology SOP** (human best practice, distilled): placement order, decoupling mounting-inductance numbers, buck hot-loop, crystal, analog partition-by-placement, TVS order law, SIG–GND–GND–SIG verdict, 10-point pre-fab checklist, **normative myth ledger — rules NOT to enforce** |
| `sop-schematic-style.md` | **Schematic drafting SOP**: flow/power-port/net-naming conventions, labels-vs-wires verdict, function-grouped symbols, 4-way-junction rule, sheet order, prioritized review checklist, ranked fab-reaching errors, schgen/schlint backlog |
| `sop-interconnect-highspeed.md` | **Interconnect sizing SOP with APPLIES-WHEN qualifiers**: edge-rate→critical-length table, which diff pairs need impedance control (USB HS yes; FS/CAN/RS-485 no — topology only), USB/CAN/RS-485 component order, SPI source termination, via ampacity, PDN reality check, ADC/shunt kelvin rules, 24/48 V clearances |
| `circuit-support-rules.md` | **The per-interface support-circuit completeness contract — read before ANY schematic review, and consult when adding an interface to a design.** Every interface class (I²C, SPI, CAN, UART/RS-485, USB, SD, RF/GNSS, ADC, FET gates, off-board connectors, power/coin cells, LEDs, crystals) with the support set it MUST carry: rule IDs, APPLIES-WHEN, values, severity, myth guards (rules NOT to fire). The CHECK:auto subset is enforced by `.claude/scripts/circuitcheck.py`; the MANUAL rows are the reviewer's per-instance checklist. DNP semantics: a DNP pull-up is a missing pull-up; fitted-but-DNP CAN termination on a mid-bus node is the correct state |
| `stepper-drivers.md` | TMC2209/5160/2240 circuits, RSENSE/current math, layout, board architecture |
| `power-mcu-io.md` | Input protection, buck rails, heater/bed/fan MOSFETs, STM32/RP2040 support, sensor front-ends |
| `klipper-canbus-toolhead.md` | CAN transceivers, MCUs, EBB36/42 peripherals, power-over-CAN, termination |
| `canbus-toolhead-reference-designs.md` | **Reproduction-grade** — block-by-block STM32G0B1 + RP2040 reference schematics with exact parts/pin maps, open-source/EasyEDA-source matrix, form factors, 4-layer stackup, floorplan, JLCPCB + Katapult/Klipper flashing |
| `datasheet-reading.md` | **Read before trusting any spec, curve value or pinout taken from a PDF.** Per-artifact extraction contract (figures by eye, numbers from the text layer, curves digitized from vector paths), why a MinerU-style whole-doc conversion is the wrong default here, and the verified text-layer traps: detached minus signs, a vanishing Symbol-font µ that reads as a 1000x unit error, borderless tables, ligatures, column interleaving |
| `auto-placement-research.md` | Evidence-backed plan for the local placement engine (SA-over-blocks + calculate-packing port), local Freerouting flow (headless CLI + official EasyEDA extension), schematic-layout options (elkjs/libavoid), local ngspice architecture. Read before building any of those. |
| `pcb-layout-methodology.md` | **The end-to-end layout playbook** — the 10-stage state machine (rules→anchors→floorplan→templates→deliberate routes→autoroute→pours→verify) mapped to netclass/pcbplace/tracegen/coppergen/mfgexport; pour creation as an algorithm (fill pipeline, priority, thermal-relief policy, pour-hygiene checks, stitching-via generation); the verified Freerouting steering recipe (CLI flags, via costs, score JSON as placement feedback); rules-as-code + interface-typed net intent; packaging-constraint schema. Consult before any PCB layout run. |
| `blocks/` (+ `.claude/scripts/blocks.py`) | **Reusable parametric subcircuits** — verified plan fragments with {PORT_*} templates, bounded parameters, recalc formulas, LCSC search queries. `blocks.py search/show/instantiate` emits schlayout plan fragments; blocks compose via `subblocks` (child ports mapped onto the parent frame, aeCAD iface pattern — see `blocks/README.md`); parts with `lcsc:null` MUST be resolved via jlcpcb-parts/lib_Device before layout. Prefer a matching block over designing the same subcircuit from scratch. |

## Project skills (`.claude/skills/`)

| Skill | Use for |
|---|---|
| `schematic-generation` | **Drawing any schematic from scratch, extending a sheet, or diagnosing "the schematic looks wrong/overlapping/shorted".** The plan→layout→preview→generate→verify pipeline, the verified wire-connectivity physics (crossings safe; endpoint/collinear = short), the overlap-free solver's rules, the offline review loop and the live-draw gates. |
| `easyeda-ui-dom` | Read/drive the EasyEDA UI via the bridge's DOM access (no CDP, no restart). Use when an `eda.*` API is dead or missing and you need the real menu path, a dialog's contents, or to verify a UI-only operation. Verified v2 menu map included. |
| `pcb-bulk-select` | Select or bulk-restyle PCB attributes (designators, part names) by regex/key/layer. Handles "select all the resistors and capacitors", silkscreen crowding, sub-6-mil line widths. Auto-falls back to document-source decoding on v2, where `pcb_PrimitiveAttribute.getAllPrimitiveId()` hangs. |
| `datasheet-database` | **"Download all the datasheets for this project" / "where did this circuit come from".** Builds `<hardware>/datasheets/` (every BOM part's datasheet as markdown + sha256) and `<hardware>/reference-circuits/` (which figure/table each schematic block was derived from, tagged VERIFIED / CITED / DERIVED / CONTRACT). Run `dsdb.py build`, then verify claims by grepping the markdown it just produced rather than restating the spec. |
| `datasheet-layout` | **Mining IC datasheets for layout/thermal/pad guidance and recreating it as copper.** fetch→locate→LOOK (render pages to PNG, read visually — never reconstruct a figure from text)→encode plan JSON→apply (coppergen/pcbplace/tracegen/netclass)→verify. Holds the verified traps: closed-ring polygon sources, netclass API no-ops, rebuildCopperRegion. |
| `pcb-part-swap` | **Any component change, and any "are the nets still right?" question.** Device Standardisation vs true substitution (preflight tells you which), rebuilding a big IC's I/O when the official symbol is regrouped by function, repairing the short caused by **dragging a symbol that has stub wiring**, and proving the result against pre-change evidence. Also holds the verified table of which `eda.*` calls lie, hang, or detach pads. |

## Shared tooling (`.claude/scripts/`) — reuse these, don't re-derive them

| Script | Use for |
|---|---|
| `edaapi.py` | **Compact API lookup** — always prefer this over reading `references/*.md`. See "Hard rules" §1. |
| `rules.py` | **Design-rule retrieval — ask it before re-reading an SOP.** Queries `knowledge/rules-index.json` (317 rules compiled 2026-08-19 from all eight SOP/knowledge files: id, one-sentence rule, APPLIES-WHEN, exact numbers, source anchor, which gate enforces it, and 20 `--myths` = rules NOT to enforce). `rules.py can termination`, `-d placement esd`, `--manual` (no gate enforces these — the reviewer's list), `--id CAN-TERM-120`, `--stats`. Regenerate the index whenever a knowledge file gains rules — it is compiled, not hand-kept. |
| `edacheck.py` | **Full-chain diagnostic — run it FIRST in any session that will touch a board, and before any destructive run.** Every link fails identically from a script's view ("the call didn't work"); this walks bridge → gateway → windows → active document → **board identity** → watcher → preview → symbol cache → fork drift in dependency order, skips whatever is downstream of a break, and prints the fix for the link that actually broke. Read-only. Exit 0 healthy / 1 blocking / 2 warnings, `--json`, `--quiet`. **The check that matters most is `board identity`**: a *healthy* chain pointed at the wrong document is the one error that costs another board's work, and nothing else in the toolchain looks for it (`schwatch status` will happily report board A "in sync" while board B is the open sheet). |
| `edabridge.py` | **Canonical bridge client.** Any new script that talks to `:49620` imports `ex/exj/ensure_doc/DOC_PCB` from here instead of hand-rolling `urllib` + a `BRIDGE` constant. `preflight()` fails fast with reconnect instructions when the gateway is down — call it before any multi-call run mutates the document; `ex()` raises the same actionable `BridgeDisconnected` if the gateway drops mid-run. Five older skill scripts still carry their own copy; `python .claude/scripts/edabridge.py --check` reports whether the vendored fork has drifted. |
| `mfgexport.py` | **One-command manufacturing export** of the live PCB — Gerber + BOM + CPL in one call, with the **guarded EAGLE CPL-rotation fix** (`--rot DES:RAW=NEW`, aborts if the raw rotation drifted) and OneDrive-Desktop-aware output; every run auto-archives to `outputs/<name>/export-<date>/` (`--no-archive` to skip). Use this instead of re-deriving the `getGerberFile`/`getBomFile`/`getPickAndPlaceFile` extraction each time. E.g. `python .claude/scripts/mfgexport.py --name TDToolboardV2 --rot "U2:0=270,U5:0=270,U6:180=90,U7:270=180"`. |
| `schsync.py` | **Live-sheet reader + differ — but prefer `schwatch.py status`, which answers the same question for free.** Run `changes` BEFORE touching any existing board. The pipeline is otherwise one-way and `schgen` WIPES, so hand edits in EasyEDA are destroyed on the next run. `changes <baseline.json>` is the co-editing signal: it diffs the sheet against a full snapshot of what we last wrote, catching value/MPN/footprint/mirror/rename/marker/wire edits the IR does not model (rename keyed on `uniqueId`, so it reads as a rename, not delete+add). `baseline <path>` writes that snapshot and **schgen writes it automatically** after every successful run and `--repair`. `diff <ir.json>` is the narrower plan-conformance view; `guard` exits non-zero if regenerating would destroy work — schgen runs it itself and **refuses to wipe** unless `--force`. Normalises two traps: the API reads back a rotation mirrored from `create()` (0→0, 90→270, 270→90) and marker glyphs are components (`subPartName == pid8a0e77bacb214e`). **Absorb edits by teaching `plan.json` to produce them** — but a MOVE is a solver signal, not a coordinate to copy (the plan is deliberately coordinate-free). No incremental apply exists yet: structural change = full regenerate. |
| `schwatch.py` | **The change DETECTOR — EasyEDA is the source of truth.** Board↔document binding is pinned in **`boards/<board>/board.json`** (tracked, authoritative): the watcher learns a binding on first sync and persists it there, and refuses to mirror any other document into that board afterwards. The binding is NOT regenerable — it is learned from whatever tab was active — so it must not live only in deletable `.tmp/`, or a wiped state dir lets a board re-bind to the wrong sheet and `live.json` then mirrors a document the plan has nothing to do with. Every `live.json` is stamped with its source `doc.uuid` for the same reason. `status` runs in any session that touches a board: it reads `.tmp/schwatch/state.json` only (no bridge, instant) and answers "has the user edited the sheet since I last looked?". `watch --board <b>` runs the daemon: polls `schsync.fingerprint()` (ONE bridge call, hashes computed in-app, ~40 bytes on the wire), and only when the hash moves *and then holds still for `--settle`* pays for a full sync → `live.json` + `changes.json` + `live-preview.svg` + an append to `edits.jsonl` (the edit journal), then POSTs to the panel so the Live tab shows "N local edits". PCB docs just trigger `/api/refresh`. `once` = one-shot re-sync that ignores the content hash (what the panel's **Check now** runs). `rebaseline` promotes `live.json` → `baseline.json` and re-diffs with no bridge call — **the step that CLEARS "N local edits"** once those edits are in the plan; absorbing never touches the sheet, so the hash never moves and without it the banner persists forever. Only sound behind `schlayout --absorb`'s `exact: N/N` gate (the panel's **Absorb into plan** runs it last for exactly that reason) — re-baselining a sheet the plan cannot reproduce silently forgets edits a later regenerate then reverts. schgen holds `.tmp/schwatch/pause` while it writes so the two never fight. `verify` samples the fingerprint N times on an idle sheet — **run it after any change to the hashing**; it caught the DOCHEAD defect below and is now STABLE across 6 polls / 15 s on the live Stratos-2 sheet. A `--min-sync` floor plus an automatic backoff (every sync that finds no changes widens it) bound the cost if a future document is noisier. |
| `schlive.py` | **Renders the LIVE sheet** (`live.json`) to SVG — the local mirror, as opposed to `schpreview.py` which renders the *plan*. Real positions/wires/markers, nothing recomputed; every edit vs `baseline.json` ringed in amber with the change text as a hover `<title>`. Parts missing from the symbol cache draw as a grey placeholder rather than crashing. |
| `circuitcheck.py` | **Interface support-circuit verifier — the "is the design complete?" gate, run for any schematic review and after adding/removing an interface.** Enforces knowledge/circuit-support-rules.md CHECK:auto rules against `boards/<b>/plan.json`: detects every interface instance (I²C/SPI/SD/CAN/UART/RF/ADC/gates/off-board/rails/coin) and verifies its support set (pull-up presence+value+rail, terminations incl. split-DNP semantics, decap per IC per rail block-scoped, ESD/series on harness pins, gate pulldowns, RC on ADC inputs, coin-cell charge-path bridges, bias-T structure...); MANUAL rows list each instance for targeted datasheet lookups. Part identity from the JLCPCB SQLite mirror (zero MCP calls) + search_query/pin-name fallbacks. Judges the DESIGN; `schlint.py expected.json` proves the sheet IS that design — run both. Calibrated on stratos2 (myth guards: no false fires on correct work). Exit 0/1 err/2 warn. `python .claude/scripts/circuitcheck.py --board <b> [--all] [--json]`. |
| `schlint.py` | **Schematic netlist verifier** — the correctness gate for any schematic edit (manual or generated). Pulls the live netlist via `getNetlistFile(…,"PADS")` (NOT `sch_Netlist.getNetlist()`, which hangs the 30 s bridge), runs tier-1 integrity + net-name lint (case/whitespace collisions = error; `+3V3` vs `3V3`, spaces, casing = warn), and diffs against an expected `{net:[DES.PIN]}` map. `--geom` adds tier-2 geometric lint (zero-length/diagonal = error; off-grid, short pin stubs, 4-way junctions, wire-through-symbol = warn; `--strict` promotes warns; `--generated` makes 4-way junctions errors per the SOP). schgen runs the same gates. `python .claude/scripts/schlint.py [expected.json] [--geom] [--generated]`. |
| `schplan.py` | **IR validator** — gates schgen BEFORE it wipes/mutates the sheet: structure, ≥2-pin nets, wire polyline sanity, pin existence per the symbol-metrics cache; `--live` also resolves every LCSC id (read-only). `python .claude/scripts/schplan.py <ir.json> [--live]`. schgen runs it automatically. |
| `schgen.py` | **IR-driven schematic generator** — schplan gate + `preflight()` + live device check, **Multi-page: plan `pages:[{key,title}]` + per-block `page:` draws each page as its own canvas** (ensure_pages creates/renames live pages; generate and --repair loop pages; netlist verify is whole-schematic; schwatch/baseline still see page 1 only). Then place → force designators = IR ids (no annotation ever fires; `modify()` with `supplierId` passed back) → read real pins → draw (routed `wires[]` or auto-stubs; `auto_ports` nets get a flag at every stub end) → verify via schlint. `python .claude/scripts/schgen.py <ir.json>`. Relies on the verified fact that a wire's `net` param is a **global net label**, so connectivity is name-driven and routing is cosmetic. **Order matters and is fixed:** draw → bulk marker write → designators (`assign_designators_settled`, re-applied until a read-back confirms — the app re-annotates fresh components and `modify()` lies) → **hide the auto net labels via `sch_PrimitiveAttribute.modify(valueVisible:false)`** (key is `Name` via the API, `NET` in the source; the setDocumentSource route enters a refusing state that needs an app restart). `--repair` re-runs the last two idempotently. IR example: `.claude/scripts/examples/555-astable.json`. |
| `schartwork.py` | **Real vendor symbol artwork for the offline renderers** (Plan + Live tabs draw actual coils/diodes/connector bodies instead of boxes). Fetches the std-EasyEDA symbol per LCSC id from the public API (every in-app symbol/library export is gated, hangs, or 500s — see module docstring), pin-fits it to the measured Pro pins (uniform scale+translate; entry only `ok` at residual ≤1 unit — 18/18 fits so far were exact 0.0) and caches to `cache/symbol-artwork.json`; schpreview/schlive `group()` it in with box/glyph fallback. The CDN rate-bans after ~15-20 rapid hits: fetch aborts on 403, raw responses cache in `.tmp/schartwork/`, re-run resumes. `fetch [ids...]` / `status` / `svg <id>`. |
| `dsdb.py` | **Per-board datasheet database in one command** — `build --board <name>` reads the BOM out of `plan.json`, resolves every LCSC code to a vendor datasheet, downloads it, converts it to markdown, and writes `index.md` + `sources.json` (URL + sha256 per document). Idempotent; `verify` re-hashes and prints **CHANGED** when a vendor silently re-issues a datasheet — that is a signal to re-read every citation against it, not a download error. Resolution reads the jlcpcb-parts MCP's **local ~2 GB SQLite mirror** (`%LOCALAPPDATA%\fastmcp\jlcpcb-mcp\components.sqlite`, `JLCPCB_DB` overrides), so a 40-part board resolves in milliseconds with **zero MCP calls** — never spend 40 `get_component_details` calls on one URL field. Output lands beside `design/` when the board is a junction into a product repo, else under `boards/<name>/`. Dedupes on **sha256, not URL**: the mirror's `downloadByFileSystemAccessId/<id>` is per-code even for a byte-identical series datasheet (n600: 61 MB → 32 MB, 18 docs → 12). Markdown + `sources.json` are tracked; `pdf/` + `figures/` are gitignored build products. Task loop: skill `datasheet-database`. |
| `schdatasheet.py` | **Fills each component's `Datasheet` property on the live sheet** from the board's datasheet database, so the vendor link is in EasyEDA's own property panel instead of a side file. Every component already *has* an empty `Datasheet` attribute (there is no `create` — only `sch_PrimitiveAttribute.modify`), and the LCSC code is read from the part's own `Supplier Part` attribute rather than from plan.json. **Dry run is the default**; `--apply` checkpoints via `:3737/api/checkpoint` first and read-back-verifies, `--verify` re-checks, `--force` overwrites a non-empty value. Codes with no URL in `sources.json` are reported and skipped, never guessed (stratos2: the 12 JLC test points). **Re-run after every regenerate, then ALWAYS finish with `schgen <ir> --repair`** — the 105 modify() calls make the app repaint per-segment net labels (verified 2026-08-18: 212 labels repainted, user-visible crowding), and repair's hide loop is the only cleanup. schgen does not set this attribute and schsync does not model it, so the links neither block a regenerate nor survive one; `--apply` is idempotent. `python .claude/scripts/schdatasheet.py --board <name> [--apply]`. |
| `refcite.py` | **Makes every reference-circuit figure traceable.** `--board <name>` copies the source datasheet PDF into each block folder beside its figure and writes `sources.json` (figure → pdf + page + document revision + sha256 + URL); `--check` exits non-zero on any figure with no declared source, so a hand-dropped image cannot become an uncitable claim. A rendered page alone is *not* evidence — a reviewer cannot tell which revision or page it came from. The copied PDFs are gitignored (they duplicate `datasheets/pdf/`) and restored byte-identically by re-running; `sources.json` is the tracked record. Declare new figures in its `FIGURES` map, and name them `<slug>-<what>-p<page>.png`. Task loop: skill `datasheet-database`. |
| `datasheet.py` | **Datasheet ingestion + extraction.** Fetch/cache PDFs (LCSC code or URL; the jlcpcb-parts MCP returns Datasheet links), `toc`/`find --layout` rank pages by hit density. Then **extract per artifact, because each fails differently**: `figures --render` crops a figure and blows it up so you LOOK at it (required on this machine — Read has no PDF renderer); `tables` pulls the real cell grid so MIN/TYP/MAX are exact instead of transcribed off an image (`lines` strategy, auto-falling back to `text` for borderless u-blox-style tables, which warns that the *grouping* is inferred while the values stay exact); `curve` digitizes a vector chart against a least-squares-fitted axis and **refuses to emit numbers when the fit fails** (validated at 0.03–0.8% against IEC 60751 on a PT100 curve). All text is normalized for the traps that change numbers — detached minus glyphs, U+2212/U+00B5/U+2126 variants, spaced decimals, ligatures, two-column interleaving — and it warns, rather than guesses, when a unit prefix looks dropped. Methodology: `knowledge/datasheet-reading.md`; task loop: skill `datasheet-layout`. |
| `coppergen.py` | **Copper plan JSON → live pours/fills/vias/thermal-via arrays**, component-anchored (mm, rotation-aware, bottom-side auto-mirrored). Dry-run default; `--apply` auto-checkpoints via the preview server. Polygon sources MUST be closed rings (verified: open rings are rejected). |
| `pcbplace.py` | **Placement plan JSON → move/rotate PCB components** (`relative_to` a reference part for datasheet-style "cap ≤2 mm from pin" offsets), with read-back verify; `--dump` exports current placements as a plan. Only moves what exists — never combine with a device swap. **THE LOCK CONTRACT: a locked part (`primitiveLock`) is a human placement — this tool skips it even when a plan asks, so a stale solver output can never undo hand work. Human locks in EasyEDA = fixed; unlock = solver's to arrange.** pcblayout keeps locked satellites as obstacles/ratsnest members; pcbfloor pins whole blocks containing a locked part (no translate, no rotate) and treats locked loose parts (mounting holes) as keep-outs. |
| `outlinegen.py` | **Board outline + mounting holes from a spec** (`--rect 100x80 --radius 3 --holes-in-corners 3.2 --apply`), drawn LOCKED on BOARD_OUTLINE; `--status`/`--clear`. Once an outline exists, pcbfloor uses it as the real envelope and placescore's containment/edge gates go live. Radiused corners are 8-segment polylines because **`pcb_PrimitiveArc.create` is a LIAR on V3.2.149: returns a full object + primitiveId, then `get()`/`getAll()` show nothing** — the write silently reverts. NPTH pad create with `['ROUND', d]` hole verified exact. Human-drawn outlines work identically — every reader picks up BOARD_OUTLINE lines regardless of who drew them. |
| `blockframes.py` | **Mirrors the subsystem block frames INTO EasyEDA** (DOCUMENT layer rectangles + name labels) so the human sees block identity while hand-placing. Geometry comes from the preview server's `/api/raw` (single implementation; note the response nests as `{cachedAt, raw}`), ids tracked in `.tmp/pcb-frames-drawn.json` so a re-run replaces the previous set. Run after every floorplan; `--clear` removes. |
| `pcbmetrics.py` | **Footprint ground truth for all placement math.** `probe` empirically fits the rotation/mirror transform (fitted: `mirror-y-before/math_ccw` at 0.0029 mm — NOT coppergen's convention, which is for drawn copper); `measure --all` caches per-footprint pad geometry (`p.pad` is an ARRAY `[shape,w,h,rot]` in mil — object reads silently give 0×0); `bodies` opens each footprint's library doc (`lib_Footprint.openInEditor` + settle loop; plain openDocument no-ops) and extracts the layer-48 **Component Shape** outline, so TH connector/battery bodies are real, not silk guesses. `outline_local()` = copper+IPC margin ∪ body — the courtyard every other script uses. TOL_MM=0.008 (pads quantize at 0.1 mil; a finer tolerance can never converge). |
| `placescore.py` | **Placement scorer — HARD gates (courtyard overlap, containment, edge, locked) vs COST ranks (HPWL, MST, crossings, NS-Place net-separation margin, RUDY) vs DOMAIN (decoupling distance).** Never rank by HPWL alone — NS-Place's margin objective is the one that predicts DRVs. `--save/--from` snapshot round-trips. Verdict names UNMEASURED checks (no outline yet ⇒ containment/edge n/a) instead of passing silently. Rotates courtyards via the fitted transform, never a hand convention (a hand-written one scored a 3.9 mm² phantom overlap on a provably clear board). |
| `pcblayout.py` | **Coordinate-free block plan → intra-block placement.** `{"id":"C_X","serves":"U4.7"}` chains; face chosen from the served pin's real position, joint 4-rotation × grid search minimizing anchor-weighted net cost (+ outboard return-terminal reward), outward settle against board-wide collision boxes, 5 mil canvas grid (measured from the doc CANVAS record, never assumed). Idempotent: partners = fixed pins only. Solved blocks: 0 courtyard overlaps at 0.5 mm clearance + 0.005 round guard. |
| `pcbfloor.py` | **Arrange solved blocks as RIGID bodies** (translation + NEW whole-block 0/90/180/270 rotation — members rotate with the block, intra-block geometry survives byte-exact). Measure real block bboxes → spectral (Laplacian) seed → legalize with `--block-gap` (default 2 mm, the "tell subsystems apart" margin) + connector blocks edge-pinned → **orient pass**: greedy per-block rotation minimizing external-net MST + 10 mm/crossing + connector-inward penalty, alternated with legalize (90/270 swap w/h). Verified on stratos2: external crossings −41%, HPWL −39%, 0 overlaps. Strays (test points) park in a strip. Chain: `pcblayout → pcbplace --apply → pcbfloor → pcbplace --apply → placescore`. |
| `dsngen.py` | **Specctra DSN of the live PCB for the Freerouting oracle** — `getDsnFile()` is a silent no-op on V3.2.149, so this builds the file from one chunked pad scan + BOARD_OUTLINE lines (~15 s). One origin-placed mega-image (absolute pad coords, no rotation/association math); `--planes "GND,+3V3"` models pour intent by omitting those nets. Two verified traps it handles: **`pcb_PrimitivePad.rotation` is ABSOLUTE + RADIANS** (degree math turned every rotated part's pads 90° and walled in their pins — 97 phantom violations), and netless decoration pads stacked on real pads inherit the host net or they trap the pin forever. Judge runs by completion % + vias, never the violation count; Specctra pin refs are `<instance>-<pin>` (wrong form parses fine and routes 0 items — grep the log for "netless"). Freerouting 2.3.0 + Temurin JRE 25 live in `%LOCALAPPDATA%reerouting`. |
| `silkname.py` | **Designator silkscreen pass — the standing step AFTER placement finalization, BEFORE routing** (pipeline stage P10). Normalizes every visible Designator (32 mil, 6 mil stroke, alignMode CENTER) and solves non-overlapping positions against pads (hard), other labels (hard), bodies (soft), outline/holes; expanding-ring fallback for pad-ringed 0402s; parked/off-board parts get style-only. Dry-run default; `--apply` checkpoints + read-back verifies. **Verify with a window capture (`preview/scripts/capture-window.ps1`), never the panel PNG — the preview draws designators synthetically at part centers.** Stroke-font advance is ~0.80×fontSize/char (measured). Re-run after ANY re-place. |
| `tracegen.py` | **Routing plan JSON → deliberate traces + vias** for named nets (power feeds, kelvin sense, hot loops — the nets the SOPs say to route with intent). Wrong `net` = DRC short; run `pcb_Drc.check` after. Autoroute the rest (BETA autoRouting / Freerouting). |
| `plancheck.py` | **Offline gate for any tracegen plan — run BEFORE --apply, every time.** Checks every planned segment/via against all measured pads (`.tmp/all-pads.json` from a chunked `pcb_PrimitivePad` scan; **pad [w,h] is template-frame — p.rotation (absolute, radians) is applied, 90/270 swap the extents**, the trap that put a v2 USB drop 0.063 mm inside a foreign pad), plan-vs-plan on both layers, vias, and the board edge, using the DRC-matrix numbers; sub-2-mil-margin passes print as `note`. Caught 26 pre-draw collisions + (via its companion union-find connectivity pass) 5 stranded sub-trees on the first USB+power intent. Exit 0/1. |
| `netclass.py` | **Net classes / diff pairs / per-net rule bindings.** Verified: `createDifferentialPair` + `overwriteNetRules` work; `createNetClass`/`createEqualLengthNetGroup` silently no-op on V3.2.149 (UI-gated) — the script detects this and prints the Net Class Manager fallback. Rule items themselves must exist in the UI config first. ⚠️ **UNVERIFIED CLAIM (sibling toolkit, not reproduced here): `overwriteNetRules` may be SESSION-ONLY — rules gone after an EasyEDA restart, while diff pairs persist.** If true, a board can ship believing its per-net rules were applied. Test before trusting rules across a restart: apply → restart EasyEDA → re-read. See skill-observations log 2026-08-05. |
| `netrules.py` | **Configures the BUILT-IN EasyEDA autorouter end-to-end** — `--install` writes the width tiers + the router's own config into the live document, `--apply` binds every net to a tier and declares the diff pairs, both idempotent and read-back verified. Source of truth is `boards/<b>/netclasses.json`. **A Track rule item is a `{min, default, max}` TRIPLE, not one width** (`stroMin/stroDef/stroMax` in the doc source, in **MIL**), and `min < default` is the neck-down mechanism: it makes a fat trunk tapering into a fine-pitch pin DRC-legal — it does NOT make the router taper (one width per net; the deterministic taper is pre-routed escapes at min width, LOCKED, then autoroute the open field). **The board's ruleset is a document-local copy, so the doc source is the write path**: `['RULE','TRACK',<name>]` = a tier, `['RULE','AUTO_ROUTER','Common']` = the router's config (**`layers` shipped as `[1,2,15,16]` — which is exactly why an autoroute run buries signals in the inner GND planes; restrict to `[1,2]`**; `ignoreNets` excludes hand-routed intent nets). Ids are stored **unspaced** — build them with `separators=(",",":")` or dedupe silently fails and `--install` stops being idempotent. Verified 2026-08-22: `overwriteCurrentRuleConfiguration` is a silent no-op, but `saveRuleConfiguration(cfg,name,true)` works **if passed the INNER config object** (the `{name,config}` wrapper returns false) — that writes the stored preset, which the live board does NOT refresh from. `overwriteNetRules` lands in the `RULE_SELECTOR` records, so per-net rules **persist with the document** (this retires the old "may be session-only" caveat). **Width is decided by measured pad geometry, not preference, and PER NET not per class**: ceiling = `min over the net's pads of 2*(distance to nearest foreign pad − track-pad clearance)`. It is a function of **pitch**, not pad size — 0.4 mm QFN ⇒ **11.60 mil** (so 10 mil fits and **12 mil violates by 0.2 mil**), 0.5 mm LGA ⇒ ~17.6 mil, discretes ⇒ ≥24 mil. Per-class widths are wrong whenever ceilings differ inside a class (+5V and +3V3 are both `pwr-main` but measure 34.46 and 11.56 mil; going per-net moved 33 stratos2 nets from 10 to 12 mil for free). Ampacity rarely binds on a low-current board — check it, but expect geometry to win. |
| `schreview.py` | **Per-SUBSYSTEM schematic review — crop, rasterise, score.** The other gates answer "is this drawing legal?" (no shorts/overlaps/unnamed nets); this answers **"is it good?"**. Crops the sheet to each block's frame, rasterises it (PyMuPDF) so the block can be **LOOKED at**, and scores it against explicit drafting rules — `RAIL-DIRECTION` (supplies up, grounds down), `DUPLICATE-MARKER` (one bar, one symbol — only when the pins are actually collinear), `PARALLEL-INLINE` (≥3-pin parallel devices stack across the flow), `FLOW-REVERSED/MIXED`, `LOCAL-NET-UNWIRED`, `CAPTION-NODE`, `DECOUPLER-ON-ITS-SIDE`, `PANCAKE`. Every finding names the objects **and the solver knob that fixes it**, so a review is a work list. Contact sheet at `http://localhost:3737/review?board=<b>`; `--only <substr>`, `--no-png` for a fast text pass. Drive the score to 0 offline before drawing. Each rule was calibrated against blocks that are drawn CORRECTLY — a checker that fires on good work gets ignored. |
| `schcheck.py` | **Offline solver regression test — run after ANY edit to schgen/schlayout/schpreview.** Asserts zero wire merges (shorts), no marker/label on a foreign wire, no glyph-on-body or marker clash, every rail carrying a real symbol, no lost net, **every net carrying exactly one visible name** (an unnamed net gets its name auto-painted on every segment), and **every wired in-block interconnect obeying the wiring rule** (a group containing a ≤2-pin part may be wired freely, elbows and all; a group of only multi-pin devices must still be a straight run or a proper tee) — across every `boards/*/ir.json`, in seconds, with no bridge. The last two were verified to FIRE by disabling the rule they guard. Also asserts **every per-part flag the plan declares survives into the IR** — `plan.json` accepts `dnp`, and until 2026-08-18 *nothing in schlayout/schgen read it*, so a do-not-populate part was generated as an ordinary BOM component and silently fabricated (found 2026-08-07: the stratos2 CAN split terminator would have put a **third 120 Ω terminator on a mid-stack bus**). Fixed 2026-08-18: schlayout carries `dnp` into the IR, schgen passes `addIntoBom=false` at create AND read-back-settles it (`enforce_dnp`, also in `--repair`; verified live same day — 16/16 dnp parts read back addIntoBom=false after a full 105-part redraw); stratos2's shipped ir.json was patched surgically (a plain recompile moves ~30 parts — the committed IR predates the current solver, so never "just recompile" to add a flag). `python .claude/scripts/schcheck.py`. |
| `schlayout.py` | **Plan → IR compiler.** `--absorb <live.json>` reads a hand-repacked sheet back into the plan **and now
verifies it**: a one-shot absorb is only an estimate (a `nudge` changes its
block's bbox, and `at` is the GROWN corner, so recording a nudge moves the
origin it was measured against — 32/93 parts off, and re-running `--absorb`
does not converge because it recomputes from scratch). `refine_nudges()`
fixed-point-corrects it and the run prints `exact: N/N parts reproduce the live
sheet`, exiting **1** if any part still deviates. ⚠️ It refines against
`plan.resolved.json` when a sibling `resolve_pins.py` exists — resolution
expands multi-pin names (`U5.CSB`→4,5) and `_netinfo` feeds layout, so
refining the name-ref plan converges to a *different* geometry than the one
that ships (it reported "exact" while the shipped IR was 32/93 off). The panel's
**Absorb into plan** button runs the whole chain (`POST /api/live/absorb`).
`--absorb` also: `block["at"]` (floorplan origin, shelf packer bypassed) + `part["nudge"]` (deliberate deviation from the template). **`sheet.grid` is the snap — MEASURE it (gcd of the live part coords), never assume**; it is 5 here, matching `schlint.GRID`, and `schgen.GRID` uses the same value for router midpoints. Compiling on a coarser grid than the user works on cannot reproduce their positions (10 vs 5 put 47/83 parts half a step off). Verified: 0/83 deviation after absorbing. Otherwise **no hand coordinates**; Block-level plan (blocks/templates/nets) → schgen IR, with every x/y computed from the **symbol-metrics cache** (`--measure` measures unknown LCSC ids live on a scratch sheet: place, read bbox+pins, delete, cache — bbox is BODY-only, pins get unioned in). **Parts with no LCSC id** (system-library devices, e.g. the native Place→Test Point part) use a `SYS:<deviceUuid>@<libraryUuid>` pseudo-id everywhere a `C####` goes — schplan/schlayout/schgen branch to `lib_Device.get(uuid, lib)`, and both `create()` calls accept the raw `{libraryUuid, uuid}`. Templates: central-ic, power-chain, passive-row, connector-column, divider, **series-tap** (series pair + perpendicular branch off the midpoint — the shape a node needs so it draws as a real TEE instead of a daisy-chain; see the CAN split termination). Verified end-to-end on the 555. Plan example: `.claude/scripts/examples/555-astable.plan.json`. |

### Keeping output small (measured on this repo, not assumed)

**Shape bridge results in the JS you send.** This is the single biggest lever in the live loop — a
60-component `sch_PrimitiveComponent` dump is ~32 KB, and returning four fields per part instead of
whole objects is **32x smaller with nothing lost**:

```js
out.push([c.designator, c.name, c.footprint && c.footprint.name, c.supplierId || "-"].join("|"));
```

**`rtk` (installed) — use it selectively:**
- `rtk grep` / `rtk rg` / `rtk ls` / `rtk tree` — solid wins, and the biggest real savings in practice.
- `rtk git diff` — only ~8% here; this repo's diffs are prose-heavy markdown. Not worth a habit.
- `rtk err <cmd>` / `rtk test <cmd>` — little to gain: `npm run build` emits ~160 bytes and there is no
  test suite. Reach for these only if a build starts failing loudly.
- **`rtk json` — schema inspection ONLY.** It keeps just the *first* element of an array (60 components
  → 1) at every `--depth`, marking it with a easily-missed `... +59 more`. Great for "what fields does
  this response have?"; **never** use it to answer anything about the contents of a list.
- Never pipe `edaapi.py` through `rtk` — its output is already minimal and lossy filtering of a
  signature is worse than useless.

### Bridge quirk: `\n` inside JS string literals

The gateway double-unescapes, so `["a","b"].join("\n")` fails with `Invalid or unexpected token`.
Use `String.fromCharCode(10)`, or return an array and join it on the Python side. Multi-line code,
template literals, and every other escape are fine.

## Non-negotiable design safety facts (do not violate)

- A **15 A heated-bed rail cannot be a trace** (needs ~12.6 mm on 1 oz) — use a copper pour or an external MOSFET module.
- **Never hot-plug a stepper motor** (kills the driver); every driver needs VM bulk cap + TVS.
- CAN bus: **exactly two 120 Ω terminators**, one at each physical end (measure ~60 Ω).
- Reverse-polarity P-FET at 24 V/48 V **requires a gate-source Zener** (VGS(max) is ±20 V).
- Heater/fan gate needs a **10 kΩ pulldown** so it stays off during MCU reset.
- Mains (AC bed via SSR): ≥3–4 mm creepage + isolation slot; EasyEDA Pro has **no creepage DRC** — enforce via net-class clearance.
- Thermistor = 100 kΩ NTC + 4.7 kΩ pull-up + RC filter, referenced to a **quiet analog ground** (single-point tie).

## Live PCB preview panel (`preview/`)

**The running server is a snapshot of the code that started it — `tsx` does not hot-reload.**
So after any `git pull` that touches `preview/`, **restart it** (`node .claude/scripts/bootstrap.mjs`
after killing :3737). Verified failure 2026-08-06: a server started before a pull kept serving
pre-pull code whose board scan matched real directories only, so the junctioned board was invisible
and the panel silently showed a *different board's* schematic — read as "the Live tab is wrong"
rather than "the server is stale". The tell is a response missing fields the current source emits
(`/api/plan/boards` returned `{boards,live}` while the code returns `{boards,live,meta,newest}`).
Related: **never run `npm run web:build` against a live server** — it uses `emptyOutDir`, and the
server watches `preview/web/dist`, so deleting the watched directory takes the process down with it.

Visual verification loop for placement/routing work: `cd preview && npm run server` →
`http://localhost:3737`, shown in VS Code via **Simple Browser: Show**. The **Live** tab is the
co-editing surface: it mirrors the sheet as it actually is in EasyEDA, badges the tab with the number
of local edits, banners "N local edit(s) in EasyEDA — regenerating would revert them", and lists each
one tagged `plan` / `solver` / `derived` (how it gets absorbed). **Check now** runs `schwatch once`
server-side, so the tab works even with no watcher daemon running. **Multi-page schematics**: numbered page buttons on the Plan/Live/Schematic tabs (`/api/sch/pages` lists the plan's pages + live uuids; `/api/plan.svg?page=<key>` serves that page's preview; Live/Schematic buttons POST `/api/sch/activate` — the EasyEDA tab follows, deliberately — then re-check/re-capture). schwatch accepts any page of the bound schematic (sibling-page check) and diffs each page against its OWN baseline (`baseline.json` = bound page 1, `baseline-<uuid8>.json` for siblings) — a page diffed against another page's baseline reports the whole sheet as edits (verified: 297 phantom edits). `GET /live?board=<b>` is the same
view as a dependency-free standalone page. Render engine ported from
easyeda-copilot (MIT); extraction runs over the bridge (active document must be the PCB —
`eda.dmt_EditorControl.openDocument(uuid)` + `activateDocument(tabId)` switches within the open project;
`dmt_Project.openProject()` does NOT work in local-projects mode). After any PCB mutation,
`curl -s -X POST localhost:3737/api/refresh` updates every open panel; `GET /api/png?net=...&zoomComp=...`
returns a rendered PNG for in-chat verification. **`GET /plan?board=<name>`** serves
`boards/<name>/layout-preview.svg` (schpreview.py output) with 2 s auto-reload — the
schematic-plan review page; regenerate the SVG and every open /plan tab updates. **Approval gates**: POST
`/api/state {"gate":"placement","status":"pending","note":"..."}`, let the user click Approve/Reject in
the panel, poll `GET /api/state`. **Checkpoints** (verified: `sys_FileManager.setDocumentSource` works):
`POST /api/checkpoint {"note":"..."}` before any mutation run, `GET /api/checkpoints`,
`POST /api/checkpoint/restore {"id":"..."}` — one-call rollback of the active document; refuses a
doc-uuid mismatch without `force:true`. The panel also has a **Schematic** tab (OS-level window capture —
see [[easyeda-screenshot-capture-recipe]] memory / `preview/README.md`; the EasyEDA tab flips ~3 s per capture).
Full API + workflow: `preview/README.md`.

## Repo layout

- `src/index.ts`, `src/gateway.ts`, `extension.json`, `locales/`, `iframe/` — the EasyEDA Pro extension.
  `gateway.ts` is a **drop-in replacement for the third-party `run-api-gateway`**: it speaks the same
  bridge protocol (`register` / `execute` / `result` / `error`), scans ports 49620-49629 over pure
  WebSocket (no HTTP probe, so it is mixed-content-safe in the **browser** editor), auto-connects on
  `activate()`, and reconnects on drop. Header menu **Agent Assistant → Connect Bridge / Bridge Status /
  Disconnect Bridge**. Use it when `run-api-gateway` can't be downloaded, or to drive the **web** editor
  at pro.easyeda.com — the desktop client is not required.
- Build: `npm run build` → `build/dist/agent-easyeda-assistant_v*.eext`. Lint API usage:
  `node ~/.claude/skills/extension-dev-skill/scripts/lint-eda-api.js src/`.
- `knowledge/` and this file are dev-only (in `.edaignore`, not packaged into the `.eext`).
- `outputs/` (deliverables ledger), `.tmp/` (intermediates), `datasheets/` (PDF cache),
  `scripts/` (OS-level CDP/launch utilities), `skill-observations/` (annealing log) —
  artifact classes and rules in **AGENTS.md**.
- **`boards/stratos2-avionics/` is a directory JUNCTION, not real files here.** It targets
  `../Constellation-Aerospace/Stratos-2-hab-avionics-stack/hardware/design/stratos2-avionics`,
  which is where that board is git-tracked, together with the **live EasyEDA project**
  (`hardware/easyeda/Stratos 2 Avionics.eprj2`, Git LFS) and the whole systems-engineering
  doc set. Every script path is unchanged and schcheck passes through it; the path is
  gitignored on this side so the board is tracked once, in the product repo. **Board
  changes, and any doc that justifies one, belong in that repo — commit them there.**
  Recreate after a fresh clone: `mklink /J <here>\boards\stratos2-avionics <target>`.
  Workflow + the one-level-deep `APP_PROJECT_DIR` scan trap: that repo's `hardware/README.md`.
  **Before any routing run on that board read `boards/stratos2-avionics/routing-brief.md`** —
  the measured pad-entry ceilings, the width tiers and why each is what it is, the layer policy,
  the nets that must be hand-routed and locked first (buck switch node, GNSS RF, crystal group),
  and the pre/post-route checklists. `netclasses.json` is its machine-readable half.

## Session bootstrap (automatic — don't hand-run setup)

`.claude/scripts/bootstrap.mjs` installs anything missing (root `npm`, `preview/`
`npm`, the vite bundle, and `PyMuPDF` from `requirements.txt` — the only
third-party Python dep, used by `datasheet.py`), then starts the preview server
on `:3737` and waits for `/api/health`. It is **idempotent and ~0.2 s** when
everything is already in place, and never exits non-zero — a failed bootstrap
reports and gets out of the way rather than blocking the session.

Two triggers, whichever fires first does the work:
- **Claude Code SessionStart hook** (`.claude/settings.json`).
- **VS Code `folderOpen` task** (`.vscode/tasks.json`), which then opens the panel
  in **Simple Browser** at `http://localhost:3737`. Simple Browser is a VS Code
  command, so it is invoked via a `${input:...}` of `type: "command"`; the task
  `dependsOn` the bootstrap so the panel never loads before the server listens.
  Needs `"task.allowAutomaticTasks": "on"` (set in `.vscode/settings.json`).

So: **do not tell the user to run `npm install` or start the server manually** —
if the panel is down, the fix is `node .claude/scripts/bootstrap.mjs`.
