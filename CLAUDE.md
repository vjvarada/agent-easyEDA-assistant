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

**Owner gates are ENFORCED, not just described.** `.claude/hooks/plan-guard.mjs` (a fail-closed
`PreToolUse` hook, gates declared in `.claude/plan-guard.config.json`, tested by
`node .claude/hooks/plan-guard.test.mjs`) blocks the actions this file reserves for the user:
placing a JLCPCB order, mutating a shared library, force-pushing, deleting the measured footprint
cache, writing the `.eprj2`, hand-editing `.kicad_pcb`/`.kicad_sch` or a measured cache, and
switching branches while EasyEDA Pro is open. A block is a stop-and-report, never a detour.
**Read the row before the file**: every knowledge file's contract is in `knowledge/AGENTS.md`,
every script's in `.claude/scripts/AGENTS.md` (this file keeps one line each). The read-only
`board-verifier` agent (`.claude/agents/`) re-runs stage G with no shared code path.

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

One line per file here; the full contract (why it exists, the traps it encodes) is the same row in `knowledge/AGENTS.md` -- read that row before reading the file.

| File | Use for (first sentence; full contract in `knowledge/AGENTS.md`) |
|---|---|
| `auto-design-philosophy.md` | Read before drawing any schematic or placing any PCB component from scratch. |
| `pcb-placement-pipeline.md` | Read before placing or orienting any PCB component that is not already down. |
| `placement-dfm-and-environment.md` | The non-geometric half of placement — read with `pcb-placement-pipeline.md` before finalising any placement. |
| `easyeda-pro-automation.md` | API creation surface, org extensions, autorouting, sourcing, import/export, limits... |
| `eagle-migration.md` | Migrating EAGLE `.sch`/`.brd`/`.lbr` → EasyEDA Pro: import mechanism, netlist-preserving workflow, BOM/LCSC relink + availability, ERC/DRC rebuild + LionCircuits.dru mapp... |
| `pcb-design-rules.md` | JLCPCB fab limits, IPC trace-width-vs-current, thermal vias, creepage, DRC/net-class template... |
| `house-rules-fracktal.md` | The company's own PCB standard — 6-layer stackup, 24 mil default trace, 8 mil clearance, 0.20 mm vias, 30 mil copper-to-edge, zero-violation-DRC-before-Gerbers. |
| `sop-placement-routing.md` | Placement/routing methodology SOP (human best practice, distilled): placement order, decoupling mounting-inductance numbers, buck hot-loop, crystal, analog partition-by-p... |
| `sop-schematic-style.md` | Schematic drafting SOP: flow/power-port/net-naming conventions, labels-vs-wires verdict, function-grouped symbols, 4-way-junction rule, sheet order, prioritized review ch... |
| `sop-interconnect-highspeed.md` | Interconnect sizing SOP with APPLIES-WHEN qualifiers: edge-rate→critical-length table, which diff pairs need impedance control (USB HS yes; FS/CAN/RS-485 no — topology on... |
| `circuit-support-rules.md` | The per-interface support-circuit completeness contract — read before ANY schematic review, and consult when adding an interface to a design. |
| `schematic-functional-review.md` | Is the circuit CORRECT, not merely COMPLETE — read before answering "will this board work?" and as the first half of stage G. |
| `component-layout-rules.json` (+ `.claude/scripts/dsrules.py`) | What each PART's own datasheet demands of the layout — read before placing any IC's satellites, and before believing a board is done. |
| `stepper-drivers.md` | TMC2209/5160/2240 circuits, RSENSE/current math, layout, board architecture... |
| `power-mcu-io.md` | Input protection, buck rails, heater/bed/fan MOSFETs, STM32/RP2040 support, sensor front-ends... |
| `klipper-canbus-toolhead.md` | CAN transceivers, MCUs, EBB36/42 peripherals, power-over-CAN, termination... |
| `canbus-toolhead-reference-designs.md` | Reproduction-grade — block-by-block STM32G0B1 + RP2040 reference schematics with exact parts/pin maps, open-source/EasyEDA-source matrix, form factors, 4-layer stackup, f... |
| `datasheet-reading.md` | Read before trusting any spec, curve value or pinout taken from a PDF. |
| `kicad-fork-plan.md` (+ `kicad-research/01..08`) | Read before any KiCad work. |
| `auto-placement-research.md` | Evidence-backed plan for the local placement engine (SA-over-blocks + calculate-packing port), local Freerouting flow (headless CLI + official EasyEDA extension), schemat... |
| `board-creation-workflow.md` | THE ORDER OF WORK FOR A WHOLE BOARD — read this first on any new board, before the per-stage docs. |
| `pcb-layout-methodology.md` | The end-to-end layout playbook — §0.1 is THE HUMAN/AGENT LOOP, the standing division of labour for every board: agent rough-places → user fine-tunes by hand → agent re-me... |
| `blocks/` (+ `.claude/scripts/blocks.py`) | Reusable parametric subcircuits — verified plan fragments with {PORT_*} templates, bounded parameters, recalc formulas, LCSC search queries. |
| `fab-release-and-order.md` | Read when a board becomes files someone will order, and before the owner fills in the JLCPCB form. |
| `sota-gap-analysis-2026-11.md` | Read before deciding what to build next in the harness, before routing a ≥1 Gbps board (CM5 carrier), ordering a flight board, or upgrading Freerouting: 2026-11-28 SOTA survey vs our gaps, 49 rules ready for the index (owner-gated write pending), 38 owner decisions pending. |
| `design-review-and-response.md` | Read when the owner asks "will it work first time?", and whenever an independent reviewer's findings arrive. |

## Project skills (`.claude/skills/`)

| Skill | Use for |
|---|---|
| `board-creation` | **THE ENTRY POINT FOR ANY WHOLE-BOARD WORK — invoke it before anything else on "design a new board", "what's next on this board", "is this ready to fab", or whenever work resumes on a half-built board.** The executable half of `knowledge/board-creation-workflow.md`: the eight-stage state machine (`boardstate.py`), the per-stage gates, and the user handoffs the agent must NOT cross on its own. Carries the co-pilot contract, the per-stage trap list, and the ending rule (Stage G is mandatory; ordering needs explicit per-order confirmation). |
| `schematic-generation` | **Drawing any schematic from scratch, extending a sheet, or diagnosing "the schematic looks wrong/overlapping/shorted".** The plan→layout→preview→generate→verify pipeline, the verified wire-connectivity physics (crossings safe; endpoint/collinear = short), the overlap-free solver's rules, the offline review loop and the live-draw gates. |
| `easyeda-ui-dom` | Read/drive the EasyEDA UI via the bridge's DOM access (no CDP, no restart). Use when an `eda.*` API is dead or missing and you need the real menu path, a dialog's contents, or to verify a UI-only operation. Verified v2 menu map included. |
| `pcb-bulk-select` | Select or bulk-restyle PCB attributes (designators, part names) by regex/key/layer. Handles "select all the resistors and capacitors", silkscreen crowding, sub-6-mil line widths. Auto-falls back to document-source decoding on v2, where `pcb_PrimitiveAttribute.getAllPrimitiveId()` hangs. |
| `datasheet-database` | **"Download all the datasheets for this project" / "where did this circuit come from".** Builds `<hardware>/datasheets/` (every BOM part's datasheet as markdown + sha256) and `<hardware>/reference-circuits/` (which figure/table each schematic block was derived from, tagged VERIFIED / CITED / DERIVED / CONTRACT). Run `dsdb.py build`, then verify claims by grepping the markdown it just produced rather than restating the spec. |
| `datasheet-layout` | **Mining IC datasheets for layout/thermal/pad guidance and recreating it as copper.** fetch→locate→LOOK (render pages to PNG, read visually — never reconstruct a figure from text)→encode plan JSON→apply (coppergen/pcbplace/tracegen/netclass)→verify. Holds the verified traps: closed-ring polygon sources, netclass API no-ops, rebuildCopperRegion. |
| `pcb-part-swap` | **Any component change, and any "are the nets still right?" question.** Device Standardisation vs true substitution (preflight tells you which), rebuilding a big IC's I/O when the official symbol is regrouped by function, repairing the short caused by **dragging a symbol that has stub wiring**, and proving the result against pre-change evidence. Also holds the verified table of which `eda.*` calls lie, hang, or detach pads. |

## Shared tooling (`.claude/scripts/`) — reuse these, don't re-derive them

One line per script; the full contract is the same row in `.claude/scripts/AGENTS.md` (read it before running a script for the first time in a session), and `python <script> -h` is the live usage.

| Script | Use for (first sentence; full contract in `.claude/scripts/AGENTS.md`, and `python <script> -h`) |
|---|---|
| `edaapi.py` | Compact API lookup — always prefer this over reading `references/*.md`. |
| `rules.py` | Design-rule retrieval — ask it before re-reading an SOP. |
| `boardstate.py` | The board build state machine — run `status` alongside `edacheck` at the start of any session on a board. |
| `edacheck.py` | Full-chain diagnostic — run it FIRST in any session that will touch a board, and before any destructive run. |
| `edabridge.py` | Canonical bridge client. |
| `mfgexport.py` | One-command manufacturing export of the live PCB — Gerber + BOM + CPL in one call, with the guarded EAGLE CPL-rotation fix (`--rot DES:RAW=NEW`, aborts if the raw rotatio... Also the guarded CPL Device fix (`--cpl-device DES:OLD=NEW`): the CPL Device column is the LIBRARY device's name, so every run compares it with the BOM Manufacturer Part (ignoring the `_C<lcsc>` suffix) and prints the flag to pass (U12 on stratos2-comms-v2). |
| `fabrelease.py` | Release bookkeeping for a fab package folder: `manifest` (SHA-256 table for the README), `compare OLD NEW` (byte / CSV-cell / Gerber-geometry diff), `check` (BOM<->CPL, LCSC codes, CPL Device vs BOM part, `--forbid TEXT`), `supersede OLD NEW --reason` (the banner; old README otherwise untouched). |
| `gbrdiff.py` | Geometric diff of two Gerber/Excellon zips (primitives by aperture shape, then copper XOR in mm2) -- "is this still the release?" after a hang and before upload; exit 0 = same board. |
| `gbr2shp.py` | RS-274X -> shapely renderer (apertures, macros, arcs, regions, polarity) used by gbrdiff and fabdfm. |
| `fabdfm.py` | DFM measured on the exported zip itself: drills + via count (sets the order form's min-via option), min trace, distinct-piece copper gaps (net-labelled with a copper.json), copper-edge, rings, silk < 6 mil, BOM/CPL reconciliation. |
| `stackcheck.py` | Does every board in a stack agree on the stack connector? Pin matrix across boards' netlists (paths or git refs) vs the ICD, pull-up owners per open-drain line, CAN terminator count (jumpers listed apart); a board with no connector found fails loudly. |
| `mslcheck.py` | Each BOM part's moisture-sensitivity level and bake limit from its own datasheet (dsdb md, else PDF) -> which parts go in the assembler's bake remark; UNKNOWN printed as a gap. |
| `jlcsearch.py` | Live JLCPCB parts search (stock, Basic/Extended, price) over many keywords + a regex filter -- the substitute hunt for a part JLC barely stocks. |
| `schsync.py` | Live-sheet reader + differ — but prefer `schwatch.py status`, which answers the same question for free. |
| `schwatch.py` | The change DETECTOR — EasyEDA is the source of truth. |
| `schlive.py` | Renders the LIVE sheet (`live.json`) to SVG — the local mirror, as opposed to `schpreview.py` which renders the *plan*. |
| `circuitcheck.py` | Interface support-circuit verifier — the "is the design complete?" gate, run for any schematic review and after adding/removing an interface. |
| `ncflag.py` | Unused-pin census and no-connect flags — the ERC gate, run in every pre-fab review. |
| `schlint.py` | EasyEDA only; on KiCad use `schgen_k --verify-only` (netlist == IR + ERC, draws nothing). Schematic netlist verifier — the correctness gate for any schematic edit (manual or generated). |
| `schplan.py` | IR validator — gates schgen BEFORE it wipes/mutates the sheet: structure, ≥2-pin nets, wire polyline sanity, pin existence per the symbol-metrics cache; `--live` also res... |
| `schgen.py` | IR-driven schematic generator — schplan gate + `preflight()` + live device check, Multi-page: plan `pages:[{key,title}]` + per-block `page:` draws each page as its own ca... |
| `schartwork.py` | Real vendor symbol artwork for the offline renderers (Plan + Live tabs draw actual coils/diodes/connector bodies instead of boxes). |
| `dsdb.py` | Per-board datasheet database in one command — `build --board <name>` reads the BOM out of `plan.json`, resolves every LCSC code to a vendor datasheet, downloads it, conve... |
| `schdatasheet.py` | Fills each component's `Datasheet` property on the live sheet from the board's datasheet database, so the vendor link is in EasyEDA's own property panel instead of a side... |
| `refcite.py` | Makes every reference-circuit figure traceable. |
| `datasheet.py` | Datasheet ingestion + extraction. |
| `copperrebuild.py` | Copper Manager > Rebuild All through the DOM and **closes the dialog again** -- it is modal over drawing, and left open EasyEDA refuses every track with "You need to close the copper manager before drawing". |
| `coppergen.py` | Copper plan JSON → live pours/fills/vias/thermal-via arrays, component-anchored (mm, rotation-aware, bottom-side auto-mirrored). |
| `stitchvias.py` | Board-wide GND stitching vias — WRITTEN, NEVER RUN (no `--apply` has executed yet; treat every number in it as unvalidated). |
| `pcbplace.py` | Placement plan JSON → move/rotate PCB components (`relative_to` a reference part for datasheet-style "cap ≤2 mm from pin" offsets), with read-back verify; `--dump` export... |
| `outlinegen.py` | Board outline + mounting holes from a spec (`--rect 100x80 --radius 3 --holes-in-corners 3.2 --apply`), drawn LOCKED as ONE closed polyline (the form the Auto Routing dialog demands); `--convert` turns an old line ring into it; `--status`/`--clear`. |
| `blockframes.py` | Mirrors the subsystem block frames INTO EasyEDA (DOCUMENT layer rectangles + name labels) so the human sees block identity while hand-placing. |
| `pcbmetrics.py` | Footprint ground truth for all placement math. |
| `placescore.py` | Placement scorer — HARD gates (courtyard overlap, mounting-hole clash, containment, edge, locked, INTENT) vs COST ranks (HPWL, MST, crossings, NS-Place net-separation mar... |
| `pcblayout.py` | Coordinate-free block plan → intra-block placement. |
| `pcbfloor.py` | Arrange solved blocks as RIGID bodies (translation + NEW whole-block 0/90/180/270 rotation — members rotate with the block, intra-block geometry survives byte-exact). |
| `routability.py` | WIDTH-AWARE placement gate — run it BEFORE accepting any placement, and after any net-class width change. |
| `escapecheck.py` | Is there room to route OUT of each IC's pins? |
| `spreadergen.py` | The LARGEST legal heat spreader a board can actually give — run before drawing any thermal copper. |
| `servescheck.py` | Is every satellite actually AT the pin it exists to serve? |
| `learnplace.py` | Read a HUMAN placement back as measurements — run after the user hand-places anything. |
| `groupcheck.py` | Is every declared matched set still matched? |
| `fillcheck.py` | Foreign-net pads on a copper FILL — the short no placement gate can see. |
| `viaspace.py` | Is there anywhere to PUT the copper? |
| `xtalcheck.py` | Can the oscillator route on ONE layer? |
| `pcbopt.py` | Local placement improvement against the ROUTING objective — `cost = HPWL + 8·crossings + 40·decap-excess + 2000·courtyard-overlap`. |
| `netmove.py` | Move a net from one pin of a component to another, surgically — the tool for "minor iterations" on a board that is already placed and part-routed. |
| `pinswap.py` | Which MCU pins to REASSIGN so the board becomes placeable — the placement→schematic feedback step. |
| `pincap.py` | **Can that GPIO actually BE that peripheral?** The gate nothing else performs: `circuitcheck` checks the support circuit, `schlint` checks the net reaches the pin, `pinswap` does not know the GPIO function tables. Reads `boards/<b>/pin-intent.json` against `knowledge/mcu-pin-capability.json`, resolves net → package pin → GPIO, and catches a bus **split across two instances** (SDA on I2C0 + SCL on I2C1 is legal per-pin and a dead bus). `--propose FUNC` lists free GPIOs that can host it — run before any stage-C pin move. No `pin-intent.json` = nothing checked, a gap not a pass. |
| `dsrules.py` | What does each part's OWN datasheet require of the layout? | Reads values from `annotation.json` (a plan id is not a designator) and measures the satellite `pcbplan` ASSIGNS to the pin, not whichever cap drifted nearest.
| `decappull.py` | Pull each decoupling cap to the SPECIFIC pin it serves (`--assign "C_AVD:44,C_OTP:53,…"`, pin numbers from the datasheet `pin_map`). |
| `passalign.py` | Is the passive placement TIDY, and is it the kind of tidy that helps? |
| `rowlay.py` | Declarative row/column layout for passive banks → a pcbplace plan. |
| `tryplace.py` | Apply a pcbplace plan to a SNAPSHOT, offline — the loop that makes placement iteration free. |
| `dsngen.py` | Specctra DSN of the live PCB for the Freerouting oracle — `getDsnFile()` is a silent no-op on V3.2.149, so this builds the file from one chunked pad scan + BOARD_OUTLINE... |
| `silkname.py` | Designator silkscreen pass — the standing step AFTER placement finalization, BEFORE routing (pipeline stage P10). |
| `powervias.py` | A locked via drop (+ stub) at every rail pin an inner power region serves, placed where the live board has clearance; create BEFORE the pours (coppergen), fine-pitch pins are fed by their decap. **`--budget power-budget.json --top-up` sizes each drop to the current that terminal carries** (vias = A_rms x factor / ~0.9 A per 0.3 mm via) and widens the stub to the pad -- the pad-to-plane hop is part of the power budget. |
| `fppad.py` | Resize one placed part's project-local footprint pads to the vendor land (`--ref U12 --size WxH`, dry run, `--apply`): a source-level width/height edit with a field-by-field read-back, because `pcb_PrimitivePad.modify` corrupts padAngle and mask expansion; reopen the PCB tab to see it. `--paste-windows 2x2 --on-board` = windowpane paste on one pad (pad paste closed in the footprint, windows as PCB paste fills). |
| `padfield.py` | Draw a high-current terminal as one rectangular copper TAB with its vias in a row, instead of a pile of stubs at different angles and widths; clearance-checked against every foreign pad/track/via (a Fill has no auto-clearance). Run after `powervias --top-up`. |
| `netconnect.py` | Which pads of a net are not actually joined to it, unioned from the live copper (pads, vias, tracks, fills, poured pieces) instead of read off the DRC rat's-nest ledger. Blocking gate once power is poured. |
| `planecheck.py` | Is the POURED power copper good enough: fragments, the neck (widest-path over the distance transform) vs the class floor, ampacity on RMS, IR drop in mOhm, vias and thermal spokes per terminal, slivers -- measured on the live fill against `boards/<b>/power-budget.json`. Run after any pour change. |
| `regioncheck.py` | Offline gate for an inner-layer power-region plan (outline inset, foreign-region gaps, every existing via inside its own region, every rail pad reached or listed as an outer-layer leftover) -- run BEFORE powervias/coppergen, needs no bridge. |
| `tracewiden.py` | Different widths within one net: widen a routed net segment by segment where clearance allows (`--net X --width 16 --apply`), the taper the router never draws. |
| `tracegen.py` | Routing plan JSON → deliberate traces + vias for named nets (power feeds, kelvin sense, hot loops — the nets the SOPs say to route with intent). |
| `plancheck.py` | Offline gate for any tracegen plan — run BEFORE --apply, every time. |
| `routecheck.py` | Clearance-check a proposed route against the LIVE board — the companion `plancheck.py` cannot do. Pass `--board <b>` for net-class clearance (the bare matrix is 6 mil). |
| `rfcheck.py` | Is the RF section laid out so its return path, via fence and shield can EXIST? `boards/<b>/rf-plan.json` + snapshot/copper: fence room, GND-pad vias, stitch room, can band at placement; Inner1 continuity, fence gaps, stitch density once copper exists. Stage B/E/F gate. |
| `gridroute.py` | Clearance-exact residual finisher for trapped pins — the last-resort router for nets an autorouter refuses. |
| `netclass.py` | Net classes / diff pairs / per-net rule bindings. |
| `netrules.py` | Configures the BUILT-IN EasyEDA autorouter end-to-end — `--install` writes the width tiers + the router's own config into the live document, `--apply` binds every net to... |
| `routeorder.py` | THE ROUTING LADDER — every net ranked most-critical-first (plane / shape / fine-pitch bus / rail / bus / control / leftover); `--write` at the end of stage D, `--check` gates D and E, stage E walks it tier by tier. |
| `schreview.py` | Per-SUBSYSTEM schematic review — crop, rasterise, score. |
| `schcheck.py` | Offline solver regression test — run after ANY edit to schgen/schlayout/schpreview. |
| `schlayout.py` | Plan → IR compiler. `--absorb <live.json>` reads a hand-repacked sheet back into the plan and now... |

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

## KiCad fork (branch `kicad`) — the files-first toolchain

The `kicad` branch targets **KiCad 10.0.6** instead of EasyEDA Pro. There is no bridge: the
agent writes `.kicad_sch` / `.kicad_pcb` / `.kicad_pro` / `.kicad_dru` directly and asks
`kicad-cli` to judge them; the IPC API (`kicad-python` 0.8.0) is only a live accelerator
while pcbnew is open. Plan: `knowledge/kicad-fork-plan.md`; every verified contract:
`knowledge/kicad-semantics.md` (read it before touching any coordinate — mirror is applied
AFTER rotation in the schematic, pad angles are ABSOLUTE in a board, a T needs a junction,
collinear overlap does NOT merge). Set `AGENT_CACHE_DIR=.claude/scripts/cache-kicad` so
the unchanged offline scorers read the KiCad caches.

Start every KiCad session with `python .claude/scripts/kicadcheck.py --board <b>` (health, sync, parity, annealing backlog) and `boardstate.py status`; `python .claude/scripts/kicadtest.py` is the 45-step end-to-end regression (~51 s) to run after ANY change to a `*_k` script.

| Script | Use for (first sentence; full contract in `.claude/scripts/AGENTS.md`) |
|---|---|
| `kicaddoc.py` | Lossless s-expression parse/write (`--roundtrip` proves identity). |
| `kicadcli.py` | `kicad-cli` oracle: `netlist()` (`{net:[REF.PIN]}`), `erc()`/`drc()` (JSON → mm; ERC pos is mm/100, DRC pos is mm), `refill_zones()` (the only headless fill: `drc --refil... |
| `kicadsch.py` | `.kicad_sch` builder: embeds library symbols (flattens `extends`), places instances, wires/labels/junctions/no-connects, power symbols; `pin_world()` fitted 0.0000 mm (E2... |
| `kicadpcb.py` | `.kicad_pcb` builder: footprints from `.kicad_mod` (top/bottom via `flip_to_bottom`, absolute pad angles), segments, vias, Edge.Cuts; `pad_world()`. |
| `kicadsnap.py` | KiCad board → the snapshot JSONs the 26 offline gates read (placescore `--from`, `.tmp/all-pads.json`, `.tmp/live-geom.json`, `footprint-metrics.json` with `F.Fab` bodies... |
| `kicadlib.py` | `fetch --board <b> --from-plan`: LCSC codes → `boards/<b>/lib/` via JLC2KiCadLib 1.3.1 (pads match EasyEDA to ≤0.002 mm), `kicad-cli fp/sym upgrade` (JLC2KiCadLib writes... |
| `schgen_k.py` | schgen IR (from the unchanged `schlayout.py`) -> `.kicad_sch`; `--verify-only` proves a sheet on disk against the plan without drawing. Signal names terminate in a `global_label` port (the EasyEDA net-port look; KiCad has no shaped LOCAL label), and a wire crossing 3+ others becomes a named tail at each end. It draws the block frames but does not fit them: schtidy_k refits them from `relieve()`, because schgen_k is not the last writer to the sheet (E12.14). |
| `schannotate_k.py` | Name / value / description as three fields + `annotation.json`, the STABLE id->designator record (never reassigns one). Values resolve from the JLCPCB mirror (`100nF`, `10k`, `12MHz`) instead of printing the MPN; the plan's `_note` becomes `Description`. `--style numbered` for R1/C1 on a NEW board; default `semantic` keeps the stack matching the fabricated avionics silkscreen. **`designators()` resolves the map before schgen_k draws** -- a reference lives in the symbol's `instances` block, so renaming the property alone renames nothing (E12.11). `--renumber` is the deliberate style change and refuses once a `.kicad_pcb` exists. |
| `schtidy_k.py` | Does the sheet READ? Text-overlap audit and relief for a `.kicad_sch` -- the schematic's `silkname.py`. Labels slide along their own stub (with the wire grown and the swept run cleared against every other net first) or FLIP their box to the other side of the anchor, which moves no wire at all; Reference/Value move to the symbol's own edges. A property's box side comes from `justify`, flipped by its symbol's rotation (E12.9) -- modelling properties as centred hid 93 real overlaps. `--board <b>`, `--apply`; schgen_k and schannotate_k both run it before saving. `clashes_split()` is THE verdict over every class of drawn object -- including a FRAME LINE through a wire or a name, whose repair (`fit_frames`) runs from `relieve()` so every writer in the chain gets it. A label is a BOX: a FOREIGN wire drawn through it is an obstacle class, and it is invisible to the netlist and to ERC because a wire crossing a box is not a wire crossing a net (E12.13); *foreign* comes from connectivity, a crossing is priced rather than vetoed, and the slide reaches 28 steps because a label inside a fan has to clear the whole fan. |
| `pcbgen_k.py` | IR + sheet → netted `.kicad_pcb` with schematic parity links and a block-row seed placement; runs `placescore` and `kicad-cli pcb drc --schematic-parity`. Pin lookups cross a plan-id/designator boundary (`live_netnames`): getting it wrong put 24 pads on the wrong net and is invisible on a `semantic` board (E12.15). |
| `netrules_k.py` | `netclasses.json` -> `.kicad_pro` net classes + per-net assignments + board minimums, and a `.kicad_dru` with the `{min,opt,max}` width triple per class. |
| `pcbplace_k.py` | Placement plan (same schema as `pcbplace.py`, mm y-down) -> footprints rebuilt at the new pose with identity transplant (uuid, path, pad nets, fields); lock contract; `--... |
| `outlinegen_k.py` | Edge.Cuts rectangle with real arcs + `MountingHole` footprints (locked, `board_only`); ring-closure and `invalid_outline` gate. |
| `dsngen_k.py` / `freeroute_k.py` / `sesimport_k.py` | The Freerouting loop, files-first: DSN with rules from the PROJECT net classes, plane/ignored pads as obstacle nets in their real class, `class_class` pair clearances (Ki... |
| `kicadroute.py` | KiCad's own single-layer finisher (Route -> Attempt Finish Selected, Shift+F) scripted: pcbnew + IPC pad selection by class/net + hotkey + ESC + save, then a SEMANTIC non... |
| `coppergen_k.py` | Copper plan (same schema as `coppergen.py`) -> zones / netted `gr_poly` fills / vias / via arrays; `--gnd-pours` writes outline-wide plane-net zones; `--refill` = the hea... |
| `mfgexport_k.py` | DRC-gated (errors, unconnected, parity) Gerber+Excellon zip, JLCPCB BOM (Comment/Designator/Footprint/LCSC Part #) and CPL (Designator/Mid X/Mid Y/Layer/Rotation) via kic... |
| `kicadcheck.py` | Run FIRST in any KiCad session. |
| `kicadrun.py` | Runs any offline gate/solver against a KiCad board unchanged: sets `KICAD_PCB` (placescore.read_live() then returns a kicadsnap snapshot) + `AGENT_CACHE_DIR`, refreshes s... |
| `pcbplan_k.py` / `ripup_k.py` / `pcbupdate_k.py` | Draft `pcbplan.json` from ir.json (anchor + serves); remove copper (by net/class/zones, locked kept) before a re-place; sync an existing board to a regenerated sheet WITH... |
| `silkname_k.py` / `tracegen_k.py` / `stitchvias_k.py` | Unchanged silkname solver -> Reference properties; deliberate traces/vias with plancheck + routecheck gates and `--lock`; stitching vias + orphan audit fed from the file... |
| `schsync_k.py` / `schwatch_k.py` | live.json / baseline.json / changes.json from the `.kicad_sch` in the EasyEDA shapes (schsync.changes_structured, schlayout --absorb, schlive run unchanged); file-hash wa... |
| `fpvalidate_k.py` / `bomcheck_k.py` | Symbol pins vs footprint pads, courtyard/fab/3D presence, EasyEDA-cache cross-check; BOM stock / Basic-Extended / price from the local JLCPCB mirror with its age printed... |
| `boardstate_kicad.py` | The KiCad stage table `boardstate.py` selects for any board dir holding `.kicad_pcb`/`.kicad_sch`: same stages/owners/handoffs, files-first chains, offline gates. |
| `replicaparity_k.py` | **Is a generated schematic the same CIRCUIT as the board that was actually FABRICATED?** Compares the sheet's netlist against the 1:1 EasyEDA import (`<board>-easyeda-replica.kicad_pcb`) by PARTITION -- which pins share a net -- never by net name, because the two tools name nets differently and always will. "I generated it from the same plan" is not evidence: the plan is the thing that could be wrong. Run it before trusting a rebuilt board as a reference for the flight article. |
| `kicadrender.py` | PNGs for in-chat verification: `--view top|bottom|iso` and `--sch`. Renders are stamped with the board sha; `--check` lists which existing pictures (`.tmp/` and `outputs/`) are STALE. |
| `netmove_k.py` | Move a net between pins of a part in ONE guarded command: plan.json -> IR -> sheet (schgen_k) -> board (pcbupdate_k, no re-place) -> ripup_k on the moved nets -> DRC. |
| `autolayout_k.py` | **THE automatic layout: after the user's locked parts, COMPOSE the rest (pcbcompose: power spine, control shelf, stamped twins, connectors on edges), fit the outline, gate it (placescore + routability + tidyscore), then pour power/thermal copper, route in order (power nets locked first, then classes widest-first), finish, stitch, score, and feed the router's leftovers back.** `--place-only`, `--route-only`, `--candidates N`, `--legacy-floor` (the old pcbfloor+pcbopt minimiser), lab copy by default, `--apply` for the board itself. |
| `pcbcompose.py` | **The placement as a COMPOSITION, not a cost minimum**: rigid tiles (pcblayout IC+satellites, ROW templates for all-small or same-footprint blocks, repeated blocks stamped from one template) laid as a power SPINE along the top edge in flow order (stacks = a column across the flow), a control SHELF of aligned rows under it, W/E/S connectors on the edges, a block with `attach: "Q6.1"` set against that pad's part (the shunt at the source column), a 2.8 mm fan-out corridor round fine-pitch parts, everything on the 0.5 mm grid; rotation by rat's nest + board area, geometry by template. |
| `tidyscore.py` | Does the placement LOOK designed? rows / orientation / twins / fill / spine straightness / isolated parts as numbers next to placescore (`TIDY:` line); the placement regression holds them. Plus **dead space**: free area narrower than one routing channel but wider than abutting (2026-11-28). |
| `powerpoly_k.py` | The power copper DRAWN, not routed: high-current TERMINALS (FET tabs, 1210 caps, shunt ends, screw pins, a power part's pin rows) as pad fields, joined by straight grid BARS of the class width routed round everything else, the far outer layer + via arrays when the own layer has no path, a lane round the part's own other pins; thin branches (controller pins, pull-ups) left to the router; poured BEFORE routing and exported to Freerouting as planes. |
| `fanout_k.py` | Locked escape stubs + staggered dog-bone vias (`--via`) on every fine-pitch part (>= 8 SMD pads, pitch <= 0.65 mm) before any router runs, cleared on real pad shapes (`viaclear_k`); the QFN escape ORDER is what Freerouting gets wrong. | `--staged` measures a block parked OUTSIDE the outline (the edge check otherwise refuses everything and reads as a dead part); `--detail REF` names the pin and the copper that refuses it. At 0.40 mm pitch about half the pins is the ceiling -- measure a BARE part before blaming the ring.
| `gndvias_k.py` | A plane via for every plane-net SMD pad (`--all` when the outer layer has no pour): an array inside a big pad, else a via overlapping the pad edge, else a stub; every spot cleared by `viaclear_k`. |
| `viaclear_k.py` | The one clearance oracle for vias and stubs: real pad shapes on every layer, tracks, vias, holes, the DRC matrix; `via_ok` / `seg_ok`; used by gndvias, fanout, stitchvias, powerpoly. |
| `resolvepins_k.py` | Plan pin NAMES -> NUMBERS against the board's KiCad symbols (`_pin_aliases` for typos); the EasyEDA-era pinmap is not needed. |
| `easyedaimport_k.py` | One-to-one replica of the live EasyEDA Pro board in KiCad (bridge `.epro` export + KiCad's importer through SWIG pcbnew, headless) and what a rebuilt board borrows from it: placement plan, outline, EasyEDA-only footprints, copper, and `--graphics-into` the free graphics (logos, board title, connector labels) that a plan-generated board never has. |
| `designfilm_k.py` | The design as a film in the GPT-6 Astra layout: pcbnew-style 2D canvas with rat's nest left, real per-frame `.kicad_pcb` 3D renders right (parts fly in block by block, copper accretes net class by net class until the rat's nest is gone, the planes pour, then the silkscreen lands last), translucent solder mask so the copper reads in 3D, captions naming the net class, `--zoom auto` fitting the whole board (overhanging connectors included) into the pane; `--layout tall` stacks the panes 1080x1920 for a phone; ffmpeg H.264. |
| `model3d_k.py` | Audits and fixes where each footprint's 3D MODEL sits, measured by rendering the part with and without it (JLC2KiCadLib writes EasyEDA canvas coordinates into `(offset ...)`, which puts bodies metres from their pads); `--fix --apply`, `--z`, `--set`, and `--look REF` to see one part with its silk/fab/courtyard outlines drawn on it. Only moves a body whose COURTYARD describes it -- for a part whose body sits off its pads the silk or F.Fab is the outline, and `--fix` refuses and says so (E11.11). |
| `boardview_k.py` | pcbnew-canvas 2D raster of a board from the file (KiCad default theme, zones, silk incl. TEXT, rat's nest) in ~0.3 s, plus `Connectivity` (union-find over pads/tracks/vias/zone fills) that says what is still unconnected. **It frames what is DRAWN, not the outline** (`--fit all`, the default): pcbgen_k seeds unplaced parts outside the board, so framing Edge.Cuts cropped 129 of 135 footprints away and the render read as an empty board -- the one failure a picture cannot report about itself, so `outside_report()` says it in words. `--fit outline` forces the product framing. **`--fit near` is a CLUSTER, not a radius**: the frame grows while any footprint sits within NEAR_MM of what it already holds, so the staging gallery comes in whole -- a master block composed past the last gallery row sat 131 mm out and simply vanished from the hub (2026-09-15, the user saw a block clipped at the canvas edge and nothing beyond it) -- while one part left a metre away on its own still cannot turn the board into a dot. `cropped_report()` then names whatever the frame DOES drop, for the same reason `outside_report()` exists: a picture cannot report its own missing content. **The image takes the frame's shape**, `--size` being the LONG side: a square canvas round a 229 x 84 mm gallery spent 63 % of its pixels on background and drew every part that much smaller. `--window x0,y0,x1,y1` frames an arbitrary mm box (one block out in the gallery). **`--blocks` frames TWO levels**: every `pcbplan.json` block, and round them the MASTER frame of each schematic GROUP (`plan.json` `groups`, with its title) -- a master whose sub-blocks are far apart is clustered at 30 mm and framed once per piece, the smaller ones labelled `(part)`. **The boxes are DATA, not pixels** (user, 2026-09-15): `--frames-json` writes every frame in mm with the render's exact mm->px map (`s`, `ox`, `oy`), the hub renders WITHOUT `--blocks` and lays them over the raster as SVG, so any of them can be switched off. `block_frames()` computes them and `draw_blocks()` paints exactly those, so an overlay and a baked picture can never disagree. Two things it used to draw invisibly: a hole is painted in the BOARD's colour, so a non-plated hole -- pad and drill the same diameter, zero-width annulus -- rendered as bare background until holes got a rim; and only the Reference was drawn as text, so every silk legend and polarity mark was missing from the picture while being present in the Gerber. |
| `placereview.py` | **Does the placement follow the DESIGN?** Four measured things the legality gates never ask: satellite distance to the served pad (corridor-aware on fine-pitch parts), block cohesion (members > 12 mm from their anchor), edge hints (skipping locked anchors), and connected-block adjacency. Run it beside placescore; on 2026-09-15 it found 91/100 satellites far and the RP2350's ring scattered over the board while placescore said PASS. A part a block template marks `role: spine:*` is exempt from the satellite and cohesion counts and printed on its own: a bus SPINE strings the ESD out at the connector and the termination between it and the transceiver, so those parts are far from the anchor BY DESIGN -- judged as satellites, the fabricated avionics board fails its own pattern (D1 at 13.1 mm read as the worst stray on the board). |
| `placeloop_k.py` | **The AI-in-the-loop placement, bounded.** The model writes `boards/<b>/floorplan.json` (block anchor -> at/rot, pinned for the run in memory, never a board lock); each iteration runs the engine on a lab copy and returns one scorecard (placescore hard count, placereview, overlaps aggregated BY BLOCK PAIR, a render). MAX_ITER 8, MAX_MINUTES 45, stall = 3 iterations without improvement; `--apply` refuses unless the last scorecard has 0 hard violations. Rows anchor at their W end and extend +x. Never run two boards' pipelines in parallel: `kicadsnap --cache` replaces the shared cache. |
| `livehub.py` | **What the agent is DOING, on the live panel, as it does it.** `livehub.note(board, msg, stage=, iter=, hard=, review=, hpwl=)` appends one JSON line to `.tmp/preview/activity.jsonl`; the panel polls `/api/activity` every 1.5 s, shows the latest note in the strip under its header (with the scorecard numbers), and with **Follow** on (default, key `f`) switches itself to the board named -- the `_lab-<b>` copy an iteration writes, which the file watcher then redraws on every write. `placeloop_k` notes every phase of an iteration and its scorecard; `autolayout_k`'s stage lines go through `say()`. A file, not a request: it survives a panel restart, needs no server, and a pipeline must never fail because nobody was watching. The user's 2026-09-15 ask: feedback on the hub as changes happen, not a folder of PNGs afterwards. |
| `stageblocks_k.py` | **Step 2 of the reference-first placement: every block composed as a rigid group and laid OUTSIDE the board** (a gallery E of the outline, on a lab copy) so the user judges the groups before any board placement. `pcbcompose --stage --templates`: satellites from the measured avionics slots where matched, else the rule solver; super-blocks (flash, crystal, inductor row, 3V3 bulk round the RP2350; u.FL, SIM socket, VBAT bulk round the SIM800C; termination beside the CAN transceiver) at the `neighbours` offsets in `block-templates.json`, measured off Raspberry Pi's RP2350 minimal design and the datasheets; every source in `boards/<b>/block-references.md`. Overlap is judged on F.CrtYd. The gallery on 2026-09-15 had 0 tile overlaps and 11 courtyard overlaps, 9 of them inside the user's locked N band. |
| `anchorplace_k.py` | **Step 3a: the satellites of every block whose anchor the USER fixed, composed round that anchor from the human reference** (the avionics board's own slots, else the human standoff on the served pad's edge), legalised by the cheapest move, courtyards allowed to touch; `--at`/`--neighbours` only for a block the user names; lab copy by default, crops per block. |
| `tidyrows_k.py` | **The tidy pass after any placement write, before the overlap pass**: nearly-aligned two-terminal parts snap to one line, a nearly-even run of one footprint snaps to one pitch; nudges <= 1 mm, legal, never a locked part. |
| `masterblock_k.py` | **Step 3b-i: a master block (schematic group) composed outside the board from its sub-blocks, interleaved as the reference board has them**, the fan-out corridor (from fanout_k's constants) applied before legalisation and the exit channels (from the netlist, per side) reserved and drawn; the user judges the crop before it moves in. |
| `ringdesign_k.py` | **A fine-pitch IC's satellites at their DATASHEET distance per pin function**, with the escape room of the pins they shadow priced rather than bulldozed; distances are data in `block-templates.json` `rules.ring`; measures the pad on the shared net and will turn a part to face its pin. Used by `anchorplace_k --master`. |
| `overlapfix_k.py` | **THE STANDARD STEP AFTER ANY PLACEMENT WRITE** (user, 2026-09-15): every F.CrtYd courtyard checked; for each overlapping pair the part that can move (unlocked; the smaller of two) goes to the nearest legal spot -- clear of every courtyard, inside the outline if it was, off the hole keep-outs -- nearest the pad it serves; a 90 degree turn when no translation within 8 mm works; passes repeat to convergence. What cannot move is a FLAG with its reason (locked x locked, or no legal spot), and the exit code is the flag count. Run by `stageblocks_k`, `autolayout_k` (so `placeloop_k` too) after their `pcbplace_k --apply`. It exists because J4's CC resistors sat inside the locked LED's courtyard for a day: the composer skipped locked x locked tile pairs in silence and nothing re-checked courtyards after the write. |
| `placebench.py` | **Is the placement any GOOD, not merely no worse than last time?** Scores two or more placements of the same board side by side with the pipeline's own gates (placescore, tidyscore, routability), the first being the baseline. The baseline that means something is a HUMAN placement of the same board with the same footprints -- `stratos2-avionics-kicad` carries the placement of the board that was fabricated. Measuring the engine only against its own previous output hid four defects for months (`knowledge/auto-placement-research.md`, "Measured against a human"): the outline was an output rather than a constraint, locked parts were slid away from rather than composed around, tiles were built from reset-grid coordinates `pcblayout` never assigned, and a flat 2 mm inter-tile gap pushed a 71 %-full board to 99 % occupancy. HPWL went from 5.2x the human's to 1.37x. |
| `placetest.py` | The engine's regression: `--place-only` (~15 s: placescore hard errors, crossings, tidiness vs `fixtures/placetest-<b>-place.json`) and the full routed run (`fixtures/placetest-<b>.json`); `--record` after reading the numbers. |
| `kicadboard.py` | The board-level helpers every `*_k` PCB tool imports (net names, plan-net -> KiCad-net match, copper layers, file insertion point, `.kicad_pro` readers, `drc_hard()`): one implementation each, never re-derive them. |
| `boardlog_k.py` | **What each tool DID to the board**: `kicaddoc.save()` journals every write under `boards/`, and this diffs them semantically (parts moved/added/removed, 3D offsets, copper per layer, graphics, zones) -- `--board <b>`, `--show N`, `--render N` for a before/after picture. |
| `kicadstatus.py` | Static HTML status page, change log FIRST (boardlog_k), every picture badged current/STALE against the live board sha; `--watch N` self-refreshes. Build state, health, sheet sync, ERC/DRC, placement gates, BOM, renders, schematic SVG -> `.tmp/<b>-status.html`; open in Simple Browser. |

Verified slice (2026-09-10): `boards/555-astable-kicad` runs plan → sheet (netlist == plan, ERC 0) → netted board (0 parity) → net classes → outline + holes → Freerouting (0 unrouted) → GND pours + refill → **DRC 0 errors / 0 unconnected** → Gerber zip + JLCPCB BOM/CPL. Second board n600 (47 parts, 4 layers) runs the same chain through Freerouting + pours + export. The placement solvers write back through `pcbplace_k` (`kicadrun`), silk/copper/stitching/co-editing/sync are ported, `boardstate` runs the KiCad stage table. The preview panel is NOT ported by design: pcbnew/eeschema are the human's view, `kicadrender`/`kicadstatus` the agent's, git the checkpoint, `boardstate handoff` the approval. Open: the E7 JLCPCB test order (CPL rotation), a real placement + copper plan on n600, the live JLCPCB stock check (user decision), KiCadRoutingTools as an optional second finisher.

## Non-negotiable design safety facts (do not violate)

- A **15 A heated-bed rail cannot be a trace** (needs ~12.6 mm on 1 oz) — use a copper pour or an external MOSFET module.
- **Never hot-plug a stepper motor** (kills the driver); every driver needs VM bulk cap + TVS.
- CAN bus: **exactly two 120 Ω terminators**, one at each physical end (measure ~60 Ω).
- Reverse-polarity P-FET at 24 V/48 V **requires a gate-source Zener** (VGS(max) is ±20 V).
- Heater/fan gate needs a **10 kΩ pulldown** so it stays off during MCU reset.
- Mains (AC bed via SSR): ≥3–4 mm creepage + isolation slot; EasyEDA Pro has **no creepage DRC** — enforce via net-class clearance.
- Thermistor = 100 kΩ NTC + 4.7 kΩ pull-up + RC filter, referenced to a **quiet analog ground** (single-point tie).
- An ESD clamp on a **TRANSMIT** antenna must stand off the PA's **peak RF voltage**, not the DC rail: V_peak = √(2·P·50 Ω), so 2 W / 33 dBm = **14.1 V**. A receive-grade 3.3 V part conducts on every burst and destroys itself. Need >15 V standoff AND <1 pF (polymer suppressor class, **0603+ only**) — otherwise leave the land empty and record it.
- An RF feed's keep-out is **COPLANAR — the signal's own layer only**. The plane under a 50 Ω microstrip is its reference and must stay solid; clearing it makes the line >100 Ω with no return path. (An **inductor's** keep-out is the opposite — all layers, for eddy currents. Clear ALL layers for an antenna only when the radiator is on the PCB.)
- A **worst case is a product of every spread**: reference × tolerance × **tempco**. ±100 ppm/°C on a divider is ±1.3 % of ratio at −40 °C — as big as ±1 % parts. Name the temperature range before computing one.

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
view as a dependency-free standalone page. Component occupancy outlines are the **convex hull of the copper extent and the
measured layer-48 ring**, not their bounding box — so a CR2032 holder draws as the
circle it is, and the red **CLASH** rings stop firing on parts legitimately placed in
a round package's free corner (the hull is exactly the bbox again for a rectangular
body, so nothing previously correct changes). Render engine ported from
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
`npm`, the vite bundle, and the `requirements.txt` deps — `PyMuPDF`
for `datasheet.py`, plus `shapely`/`numpy`/`scipy` for the outline-aware
placement gates, all of which degrade gracefully if absent), then starts the preview server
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

**On the `kicad` branch the EasyEDA panel is OFF and a different one is ON.**
`.claude/bootstrap.config.json` carries `{"preview": false, "kicadPreview": true}`: bootstrap
skips the preview npm install, the web bundle and the :3737 server (nothing here talks to that
bridge), and instead starts **`.claude/scripts/kicadpreview.py` on :3838** -- the fork's own live
panel, **schematic AND board, rebuilding as the files change**. `.vscode/tasks.json` opens it in
Simple Browser at folder-open. It is stdlib-only (no node, no npm): it watches
`boards/<b>/*.kicad_sch` and `*.kicad_pcb` by mtime+size, draws the sheet with
`kicad-cli sch export svg` and the board with `boardview_k.py --ratsnest`. **The paper trap it
works around:** schgen_k tags every sheet `(paper "A3")` while the solver lays blocks over a
canvas metres tall, so a straight export clips to a near-empty A3 frame -- it re-tags the paper
on a throwaway copy in `.tmp` and **never touches the board's own file**. It is a panel you NAVIGATE, not a picture: a search box that jumps to any part,
value or net label on the sheet (`/`), a block sidebar and block-map minimap, independent
pan/zoom on **Schematic / Board / Split**, colour invert, per-board view memory and a keyboard
map (`?` lists it). The search index is built server-side from the export's invisible `<text>`
elements, whose coordinates are the sheet's own millimetres. `slim_svg()` then rewrites the
SERVED file: it strips those `<text>`/`<desc>` runs (an SVG in an `<img>` has no reachable DOM,
so after the index is built they are ballast), rounds 4-decimal coordinates to 2, and
`fold_svg()` folds `kicad-cli`'s **one-`<path>`-per-line-segment** into one path per group --
45,441 paths -> 2,725 on comms, 3.20 -> 1.67 MB -- hoisting the 17 repeated style strings to
classes. Folding is identical only for a stroke with NO fill (linecap/linejoin are per-subpath,
and with no fill there is no fill rule for subpaths to interact through), so the fill is CHECKED
per group, not assumed; `kicadtest` guards that clause, and the fold was proved by rasterising
both files in Chromium and diffing pixels (3 of 4 views bit-identical, the 4th 62 px of
symmetric antialiasing jitter in 810,000).

**The panel's biggest cost was never rendering, it was the transport.** It binds 127.0.0.1
**and** ::1, because `localhost` resolves to `::1` first and a v4-only listener made every
client eat an IPv6 refusal -- 215 ms of pure connect time, per connection, measured. The stdlib
default `protocol_version` of HTTP/1.0 then paid that on *every* request (130+ sockets in
TIME_WAIT), so it speaks HTTP/1.1 with TCP_NODELAY, caches each built artifact with a gzip of it
keyed on (mtime, size), and serves content-stamped URLs `immutable` -- returning to a board
already seen costs 744 bytes. Page open 1667 -> 129 ms. **The stamp in those URLs is a HASH of
the built artifacts, never a rebuild counter.** A counter lives in memory, restarts at 0 with
the process and re-issues `r=3` over different content, so a browser holding the old `r=3` --
immutably, for a year -- shows it for ever and never asks; that shipped on 2026-09-14 and drew
the comms board as a bare outline while the server served a correct picture of 135 footprints.
For the hash to be worth having the sheet must be REPRODUCIBLE, so `slim_svg()` also strips the
export timestamp `kicad-cli` writes into the svg's `<title>` (keeping the title, which
`fold_svg` anchors its stylesheet on); without that the token changes every rebuild and the
cache never hits. An ETag rides alongside so a revalidating client can still find out. Client-side, pan/zoom writes the transform
immediately but defers the minimap and the view memory to one requestAnimationFrame, and the
pane's `getBoundingClientRect()` is cached and invalidated by a ResizeObserver: reading layout
during a gesture forced 219 synchronous style+layout flushes per drag (now 119, costing 0.7 ms
against 33). The poll stops while the tab is hidden.  **The board's block boxes are a switchable overlay, not baked pixels**: the server ships `pcbblocks.json` (frames in mm plus the render's own mm->px map) and the panel draws them as SVG over the raster -- a **Boxes** button in the header (and `x`) toggles all of them, and in board mode the sidebar is an ACCORDION -- one folding section per MASTER block (bold, with its own switch and an n/n count that toggles the whole section) holding its sub-blocks indented beneath it, plus a `no master` section for blocks in no schematic group -- so which name is a master and which belongs to it is visible without reading 33 names; All / None / Masters sit above it and the fold state persists. The trap it cost: `hidden` is an **HTMLElement** property and an `<svg>` is an SVGElement, so `svg.hidden = false` sets an expando, leaves the attribute from the markup in place, and the UA's `[hidden]{display:none}` keeps a correct 33-rect overlay invisible while every read says `hidden:false`; an `<svg>` in an HTML tree is also `display:inline`, whose width/height ATTRIBUTES give it no layout box at all. Use the attribute, and set the size in CSS. `AGENT_KICAD_PREVIEW=0`
turns it off for a run; `AGENT_PREVIEW=1` brings the EasyEDA panel back. pcbnew/eeschema remain
the human's editing surface, git the checkpoint, `boardstate handoff` the approval.
