# Auto-Design Philosophy — Schematic Generation & PCB Placement

How this agent creates schematics and places PCB components **from scratch, automatically,
and verifiably**. Synthesized 2026-07 from: the sales-prospector draw.io methodology, the
code-as-circuit ecosystem (tscircuit, SKiDL, JITX, atopile, circuit-synth, pcbGPT), academic
netlist-to-schematic and PCB-placement literature, KiCad's ERC taxonomy, and professional
layout practice (TI/ADI/ON app notes, Sierra, Phil's Lab). Routing is explicitly out of
scope — placement is optimized so routing becomes easy.

---

## Part 0 — The five core principles

Everything below derives from these. When improvising, fall back to them.

1. **Structure before geometry.** The LLM decides *structure*: the netlist, the block
   decomposition, the wire-vs-label policy, which template each block uses. Deterministic
   code (Python over the bridge) computes *every coordinate*. Never free-hand x/y per wire
   in prose reasoning. Evidence: LLMs emitting raw drawn geometry fail ~25% of the time
   (Schemato, arXiv 2411.13899); LLM→DSL→deterministic-layout+validation hits 0.90 pass@1
   (pcbGPT). circuit-synth needed 6 iterations of the same circuit even *with* rules.

2. **Constraint reduction over computation** (the sales-prospector lesson). Clean output
   comes from *removing degrees of freedom*, not from solving general layout: a rigid
   arithmetic grid, fixed symbol orientations, banned freedoms (no diagonal wires, no
   4-way junctions, no label-less long hauls), and canonical directions. If indices are
   integers and cell sizes fixed, overlap is impossible *by construction*.

3. **Templates over general graph layout.** tscircuit abandoned generic layout for
   template retrieval (PMARS: Partition→Match→Adapt→Refine→Stitch); the MLCAD 2022 RL
   paper first classifies netlist subgraphs into known building blocks, then places
   blocks. Our knowledge base already IS the template corpus: TMC driver channel, buck
   rail, CAN transceiver, MCU core, thermistor front-end. Lay out each block from its
   hand-authored archetype; only *between* blocks is there a layout problem, and at
   5–15 blocks it is trivial.

4. **Labels-first wiring.** Draw wires only intra-block, short, low-fanout. Everything
   else — power, ground, inter-block signals, buses, fanout>3 — gets a net port
   (`createNetPort`, the only label API that works — see memory). This converts one
   O(n²) sheet-routing problem into n independent local ones, and matches universal
   professional practice (power is *never* drawn as a routed wire).

5. **Machine-verify everything; the checklist is not the verifier.** sales-prospector's
   "non-negotiable" rules were enforced only by prompt discipline — and its own flagship
   example violates two of them. We have what it lacks: `getPrimitivesBBox`,
   `getAllPins`/`getAllPinsByPrimitiveId`, `SYS_Math.bboxIntersects`, and document-source
   decoding. Every generation step ends with a deterministic verification pass; the LLM
   only reviews what the verifier can't decide. Prove against pre-change evidence
   (memory: `easyeda-verifier-needs-degenerate-guard`).

---

## Part 1 — Schematic generation pipeline

### 1.1 Stages

```
1. PLAN (LLM):        parts list (LCSC ids) + netlist + block decomposition → JSON IR
2. VALIDATE IR:       every pin assigned, every net ≥2 pins, domain rules (Part 3 of
                      CLAUDE.md safety facts) checked against the IR — BEFORE drawing
3. BLOCK LAYOUT:      per block, instantiate its archetype → local (x,y,rot) per symbol
4. SHEET COMPOSE:     place block frames on a coarse sheet grid, signal order L→R
5. DRAW:              create symbols → read real pin coords via getAllPins →
                      wires (MST per net, orthogonal) → net ports → block boxes+titles
6. VERIFY:            lint tiers 1–3 (deterministic) → netlist diff vs IR → tier 4 (LLM)
7. REPAIR & RE-VERIFY loop until tier 1 = 0 errors and netlist diff = empty
```

The IR (intermediate representation) is the contract between LLM and layout code:

```json
{ "blocks": [{ "name": "stepper_x", "template": "tmc2209_channel",
    "parts": [{"ref":"U3","lcsc":"C169952","role":"driver"}, ...],
    "ports": ["STEP_X","DIR_X","EN_X","VM","GND"] }],
  "nets":   [{ "name": "STEP_X", "pins": ["U1.PA8","U3.STEP"], "class": "signal" }] }
```

Netlist-diff after drawing = extract nets from the live document and diff against
`nets[]`. This is the single correctness gate; everything visual is a quality gate.

### 1.2 Grid and geometry rules (constraint set)

- **Grid**: every pin, wire endpoint, and junction on 0.1 in (100 mil). Off-grid
  endpoints are the #1 cause of phantom opens (KiCad codifies this as an ERC error).
- **Cell arithmetic** (sales-prospector pattern, adapted): within a block, symbols sit at
  `x = col*colPitch + margin`, `y = row*rowPitch + margin`, with the pitch derived from
  the symbol's *grown* bounding box — bbox + pin stubs + net-port text extents
  (SKiDL's decisive trick: reserve label space **inside** the box before placing, and
  overlap becomes impossible).
- **Wires orthogonal only**; no zero-length segments (memory:
  `eagle-import-degenerate-wires`); pin stub ≥100 mil straight out of the pin before any
  bend — longer stubs also mitigate the drag-short hazard (memory:
  `easyeda-dragging-a-symbol-shorts-nets`).
- **No 4-way junctions** — split into two offset T-junctions.
- **No wire crosses a symbol bbox; no text bbox overlaps a wire or other text** —
  both are cheap intersection tests, and no existing tool checks them (unclaimed
  territory per the linter survey).
- **Orientation conventions**: signal flow L→R; V+ flags up, GND flags down, never
  sideways; all text at 0°; caps/resistors vertical when rail-to-rail, horizontal when
  in-series in signal path.

### 1.3 Wire vs net-port decision rule

Wire **iff** same block ∧ Manhattan distance ≤ 3 symbol pitches ∧ net fanout ≤ 3.
Otherwise net port. Always ports: power/ground class nets, bus members
(SPI/I2C/UART/CAN), anything crossing a block boundary. Net names: UPPERCASE,
functional (`PWM_FAN0`, not `NET1`), one active-low convention project-wide.

For a wired multi-pin net: draw the **minimum spanning tree** of pin pairs (Manhattan
metric), L/Z-shaped segments, shifting parallel runs by one grid step (tscircuit
schematic-trace-solver's pipeline). Wire only between *real* pin coordinates read back
from `getAllPins` after placement — never assume symbol geometry (vendor symbols vary;
circuit-synth's hardest-won lesson and ours from pcb-part-swap).

**Because the wire `net` param is a global label (see Part 3 substrate note),
connectivity does not depend on wires touching.** The reliable fallback for any net —
and the whole of schgen's *fast mode* — is one short named stub per pin; MST routing is
then a pure readability upgrade that cannot introduce an open.

### 1.4 Block archetypes (initial library)

Hand-author these as parameterized layout functions; each returns local (x,y,rot) plus
which pins get stubs vs ports:

| Archetype | Shape | Used by |
|---|---|---|
| `central-ic` | Big IC center; passives in ascending columns left/right; decouplers in a labeled row directly below/beside the IC, one per power pin | MCU, TMC driver, CAN transceiver |
| `power-chain` | Strict L→R: connector → protection (fuse/TVS/P-FET) → bulk C → regulator → out C → rail port | Power entry, each buck rail |
| `connector-column` | Connectors stacked at sheet edge, ESD/series parts immediately inboard | All I/O |
| `passive-row` | Uniform row, same orientation, shared rail rails top/bottom | Pull-up banks, jumpers |
| `divider/front-end` | Vertical rail-to-rail stack: pull-up → node → NTC/RC → GND | Thermistor, VBUS sense |

Multi-channel boards (4× stepper): instantiate the same archetype 4× with a fixed
translation offset — identical internal layout, IEC-style channel repetition.

### 1.5 Sheet composition

- One functional block per region; delimit with a graphic rectangle + title text.
- A plan `groups` entry says which blocks are ONE circuit: its members stay contiguous
  and get one titled MASTER frame round their block frames (two-level boxes) — see the
  2026-09 additions at the end of this file.
- Block frames placed on a coarse grid in signal order: power entry top-left,
  connectors at edges, MCU center, comms near its connector, one channel per row/column.
- >3 sheets → hierarchical with a top block-diagram sheet; small designs stay flat
  with ports.
- Incremental edits must preserve existing placement (JITX's rule) — never re-layout
  a block the user has touched.

### 1.6 Schematic verifier (schlint) — 4 tiers

Run after every drawing session. Tiers 1–3 are deterministic (document source +
batched `sch_*` reads, ≤300 ids/batch per memory); tier 4 is an LLM pass. KiCad 9's
ERC item table is the ported spec (names/severities 1:1 where applicable).

- **Tier 1 — netlist integrity (hard fail):** every pin on a net or NC-flagged; every
  net ≥2 pins; no single-use labels; no case-variant duplicate net names; power-input
  pins trace to a driver (regulator/connector); no duplicate or template designators
  (`U?` — memory: `lcsc-devices-ship-a-designator-template`); no zero-length wires;
  pin-type conflict matrix (Output↔Output = error) where pin types exist, missing
  types = warn only. **Plus the netlist diff vs the IR.**
- **Tier 2 — geometric lint (score + warn):** grid compliance; 4-way junctions;
  orthogonality; wire-through-symbol = 0; text overlaps = 0; stub lengths; crossing
  count per sheet (report as a rankable metric); flag orientations; frame bounds.
- **Tier 3 — convention lint (warn):** net-name regex/case; power nets flagged at every
  use; decoupling-cap adjacency (a cap on that VDD net within N mils of the IC or in
  its labeled decoupling row); block rectangles + titles present; title block filled.
- **Tier 4 — semantic review (LLM, DRCY-style):** shaped netlist + BOM grouped by
  functional block, judged against the knowledge base as the rulebook (gate pulldowns,
  VGS Zener, exactly-2 CAN terminators, thermistor front-end, bed-current rule,
  pull-up presence on open-drain buses, voltage-domain mismatches, strap/boot pins,
  cap voltage rating ≥150% of rail). Verdict per pin, citation required. Never let
  tiers 1–3 depend on this tier.

Optionally close the loop visually (EEschematic's Visual-CoT): screenshot the sheet via
the UI-DOM skill and eyeball crowding — but the deterministic tiers are the gate.

---

## Part 2 — PCB placement pipeline (no routing)

### 2.1 Stages

```
0. INGEST:    per component: courtyard bbox (footprint extents + IPC-7351 excess),
              pad offsets, net membership; classify nets (power/gnd/hot-loop/diff/
              crystal/analog/signal) and parts by role (connector/MCU/driver/regulator/
              FET/decoupler/bulk/crystal/terminator/passive)
1. ANCHORS:   mounting holes, connectors (board edge), enclosure-driven parts. TVS/ESD
              pinned directly behind their connector. These never move again.
2. FLOORPLAN: place BLOCKS not parts (5–20 blocks): each driver channel near its motor
              connector, power entry at its connector, buck between input and loads,
              CAN xcvr between MCU and CAN connector, MCU near-center, analog zone far
              from switchers. Sequence-pair + simulated annealing, or greedy + swap.
3. TEMPLATES: intra-block layout by domain template, NOT optimization — decoupler-to-pin
              adjacency, buck hot loop, crystal at OSC pins, RSENSE at driver bridge
              pins. Lock each templated cluster as a rigid macro.
4. REFINE:    remaining loose passives: simulated annealing (translate/rotate/swap),
              cost = w1·HPWL + w2·crossings + w3·RUDY-max + w4·rule-violations —
              anchors and macros locked.
5. ORIENT:    per part, evaluate 4 rotations (exhaustive — cheap at board scale): pick
              min Σ pad-to-net-centroid distance; ICs face their bus toward its
              counterpart block; same-type discretes uniform where cost-neutral.
6. LEGALIZE:  greedy shove to zero courtyard overlap; snap to 0.5 mm placement grid;
              re-check edge/hole clearances.
7. SCORE:     metric suite (2.2). Generate N candidates, rank, keep best
              (the Quilter pattern: many candidates → deterministic checkers → pick).
```

Critical insight from NS-Place (arXiv 2210.14259): **pure wirelength minimization is
actively harmful on PCBs** — leaving inter-net margin cut routed DRVs by 79% and vias
by 50%. Never optimize HPWL alone; always include the congestion and spacing terms.

### 2.2 Placement quality metrics (all computable from x,y,rot + netlist)

| Metric | Formula / method | Target |
|---|---|---|
| HPWL | Σ nets (max xi−min xi)+(max yi−min yi), weight power/critical nets higher | minimize |
| Rat's-nest MST length | Σ per-net MST edge lengths (better for many-pin nets) | minimize |
| Net crossings | count intersecting MST segment pairs from different nets | minimize — few layers means crossings hurt far more than in ASICs |
| RUDY congestion | per net spread HPWL·wire_width/area(bbox) over a grid; report max cell | no hot cells |
| Overlap/legality | Σ pairwise courtyard intersection area; edge/hole clearance violations | exactly 0 |
| Domain violations | each rule in 2.3 as boolean/distance check; hot-loop = polygon area of the Cin+→FET→Cin− pin cycle in mm² | 0 / minimal |
| Block cohesion | mean member distance to block centroid; inter-block bbox overlap | small / 0 |

### 2.3 Domain heuristics (thresholds)

| Rule | Threshold | Why |
|---|---|---|
| Placement order: connectors → power → ICs → passives | fixed stage order | mechanically constrained parts anchor everything |
| 100 nF decoupler to its power pin | ≤1–2 mm ideal, <3–5 mm acceptable; smallest cap innermost, bulk 20–50 mm | ~1 nH/mm kills HF decoupling |
| Each decoupler gets own plane vias at its pads | vias touch cap pads, never daisy-chained through a neighbor's via | shared via = shared inductance |
| Crystal + load caps at OSC pins | as close as physically possible; nothing switching nearby; away from heat | parasitics shift f, noise = jitter |
| Buck hot loop (Cin–FETs–IC) | minimize loop area above all else; FB parts near FB pin, far from SW/inductor; in-cap to out-cap 10–20 mm | highest di/dt loop = EMI |
| SW node / inductor vs analog | analog block entirely outside switcher zone | dV/dt aggressor into high-Z inputs |
| TVS/ESD | first part from connector pad, in-path | clamp at entry |
| CAN transceiver | near CAN connector; termination at connector end; exactly 2×120 Ω per bus | stub length drives emissions |
| TMC drivers | RSENSE tight to BRA/BRB pins; ≥100 µF low-ESR VM cap per driver; ground plane under | mΩ sense error = current error |
| Thermal | spread hot parts (FETs, drivers, regs), don't cluster; thermal pad copper 1.5–2× footprint | copper is the heatsink |
| Courtyard spacing | IPC-7351 density B: ~0.5 mm part gap (0.25 courtyard excess); chip-chip 10–20 mil, QFP-QFP ≥100 mil | rework/AOI/tombstoning |
| Board edge | parts/copper ≥0.5–1 mm from edge; ≥3–5 mm from mounting holes, 1 mm copper keepout at holes | depanel stress, screw heads |
| Grounding | one solid plane + placement zoning; single-point AGND tie only for the thermistor front-end | matches CLAUDE.md safety facts |
| MCU near-center | unless a dominant connector pulls it | ~20–30% shorter total routing |
| Signal-flow floorplan | input→output one direction; nothing returns through the input zone | prevents output→input coupling |

### 2.4 Algorithm choices (practicality-ranked)

- **Simulated annealing over (x,y,rot)** with the composite cost — the workhorse;
  150–300 lines Python, converges in seconds at 60–150 parts (SA-PCB reference:
  github.com/The-OpenROAD-Project/SA-PCB).
- **Sequence pair** for the block floorplan (overlap-free by construction, ~100 lines).
- **Force-directed** as a fast seed only (clumps; needs legalization).
- Skip: analytical/quadratic placement (built for 10⁵+ cells), MILP legalization
  (greedy shove suffices), RL (training infra; but copy its reward shape into the SA
  cost). Reference implementations: RL_PCB (github.com/LukeVassallo/RL_PCB) validates
  the metric suite.

---

## Part 3 — Implementation roadmap for this repo

Build in this order; each step is independently useful:

1. **`.claude/scripts/schlint.py`** ✅ **built (2026-07; tier-1 + tier-2)** — pulls the
   live netlist via `getNetlistFile(undefined,"PADS")` (NOT `sch_Netlist.getNetlist()`,
   which hangs the 30 s bridge cap; NOT the "EasyEDA" format, which has no nets
   array), parses `*SIGNAL*` blocks, runs tier-1 integrity (every net ≥2 nodes, no
   node on two nets) and diffs against an expected `{net:[DES.PIN]}` map.
   `--geom` adds the tier-2 geometric lint (zero-length + diagonal segments = error;
   off-grid endpoints, <100 mil pin stubs, 4-way junctions, wire-through-symbol-bbox
   = warn; `--strict` promotes warns). Tier-3 convention lint still TODO. This makes
   *every* schematic edit verifiable, including manual ones.
2. **`.claude/scripts/placescore.py`** — the 2.2 metric suite over
   `pcb_PrimitiveComponent.getAll` + `getAllPinsByPrimitiveId` (+ `pcb_PrimitivePad.get`
   for holes per memory). Rank existing boards; regression-check any placement change.
   **Still TODO (PCB side).**
3. **`.claude/scripts/schplan.py`** ✅ **built (2026-07)** — IR validator (step 2 of
   pipeline 1.1): structure, ≥2-pin nets, wire polyline sanity, grid, pin existence
   per the symbol-metrics cache, plus `--live` LCSC resolution. schgen imports it and
   refuses to touch the sheet on any error — a malformed IR can no longer cost the
   (wiped) document.
4. **`.claude/scripts/schgen.py`** ✅ **built (2026-07, hardened)** — IR-driven
   generator: gates on schplan + `preflight()` + live device check BEFORE wiping,
   places parts, **forces designators to the IR ids via `modify()`** (annotation never
   fires on its own; pass `supplierId` back or v3 clobbers it), reads back **real**
   pin coords, draws connectivity, places net ports, and verifies with schlint.
   Modes: *routed* (IR `wires[]`) and *fast* (auto-stub per pin; nets in
   `auto_ports` also get a net-port flag at every stub end). Worked example:
   `.claude/scripts/examples/555-astable.json`.
5. **`.claude/scripts/schlayout.py`** ✅ **built (2026-07, MVP)** — archetype library
   (1.4) + sheet composer (1.5): compiles a block-level PLAN (blocks/templates/nets,
   zero hand x/y) into a schgen IR. Coordinates come from the **symbol-metrics cache**
   (`--measure` places each unknown LCSC id once on a scratch sheet, reads bbox+pins,
   deletes it, caches) — grown bboxes make overlap impossible by construction.
   Templates: central-ic, power-chain, passive-row, connector-column, divider.
   Verified end-to-end 2026-07-25: plan → IR → schgen → schlint all green on the 555.
   Worked plan: `.claude/scripts/examples/555-astable.plan.json`. MST wire drawer
   (1.3, routed-IR emission) still TODO — fast mode + auto_ports is the default.
6. **`.claude/scripts/pcbplace.py`** — pipeline 2.1 stages 0–7; templates as rigid
   macros; SA refine; orientation pass; candidate ranking with placescore.
   **Still TODO (PCB side).**
7. **Skills**: wrap 1/3 as a `schematic-lint` skill and 4–6 as `auto-layout` skill once
   scripts stabilize; add a CLAUDE.md knowledge-table row (done) so this file is
   consulted before any from-scratch design.

API substrate verified live (2026-07, hardened during the first 555 generation run):

- **Placement/read:** `sch_PrimitiveComponent.create(device, x, y, subPartName,
  rotation, mirror, addIntoBom, addIntoPcb)`; `getAllPinsByPrimitiveId(pid)` returns
  pins with real absolute `{x, y, pinNumber, pinName}` — **always read these back after
  placing; never assume symbol geometry.** `createNetPort(direction, net, x, y,
  rotation, mirror)` and `getAllPinsByPrimitiveId` live on **`SCH_PrimitiveComponent`**,
  not `SCH_PrimitiveAttribute`.
- **Connectivity is by NAME.** A wire's `net` argument
  (`sch_PrimitiveWire.create(line, net)`) is a **global net label** — same-named wires
  merge into one net whether or not they physically touch (verified: two non-touching
  "VCC" stubs → one net). Net ports are name-based too. ⇒ routing is cosmetic; the
  correctness-carrying primitive is "a named stub per pin."
  (memory: `easyeda-wire-net-param-is-a-label`.)
- **Verification oracle:** `sch_ManufactureData.getNetlistFile(undefined, "PADS")`
  (fast, `*SIGNAL* net / DES.PIN` list). **Do NOT** use `sch_Netlist.getNetlist()`
  (hangs the 30 s bridge cap) or the `"EasyEDA"` netlist type (no nets array).
  (memory: `easyeda-getnetlist-hangs-use-padsfile`.)
- **Designator template on create:** `create()` returns the vendor **template**
  designator (`U?`, `R?`, `LED?`) and — verified 2026-07-25 — **no auto-annotation
  ever fires** (polling `get(pid).designator` returns `U?` forever, even while the
  PADS netlist export shows auto-numbered names). Assign designators yourself via
  `modify(pid, {designator, supplierId})` — passing `supplierId` back explicitly,
  or v3 clobbers it (memories: `lcsc-devices-ship-a-designator-template`,
  `easyeda-sch-modify-clobbers-supplierid`). schgen forces designator = IR id.
  Also: an LED's default designator prefix is `LED`, not `D`.
- **`getPrimitivesBBox` returns the symbol BODY only** — pin endpoints stick out
  beyond it (measured: passive body ±10.5, pins at ±20). Any spacing math must union
  the pin coordinates into the bbox first (schlayout's `grown()` does).
- **Geometry helpers:** `sch_Primitive.getPrimitivesBBox`,
  `SYS_Math.bboxIntersects/getBBox`; wires via `getAllPrimitiveId` + batched `get`
  (`getAll` is flaky on `sch_*`).

Known traps that apply here: bridge `\n`-in-string-literal escape bug (use
`String.fromCharCode(10)` or return arrays), `modify()` clobbering supplierId on v3,
pad-net reads stale until round-trip, never `pcb_PrimitivePad.modify({net})`.

### Key sources

sales-prospector `.github/instructions/diagram-creation.instructions.md` ·
tscircuit schematic-autolayout / schematic-match-adapt / schematic-trace-solver ·
SKiDL retrospective (devbisme.github.io/skidl/generating-editable-schematics-2023-07-14.html) ·
pcbGPT (arXiv 2606.01188) · EEschematic (arXiv 2510.17002) · Schemato (arXiv 2411.13899) ·
MLCAD'22 building-block RL (ieeexplore 9900093) · FITEE 2025 schematic-generation review ·
KiCad 9 ERC item table · azonenberg/pcb-checklist · DRCY (arXiv 2603.15672) ·
NS-Place (arXiv 2210.14259) · SA-PCB · RL_PCB · RUDY (DATE'07) ·
TI SLVAFJ3/SLVAFC1 · ADI AN-136/AN-1119/"Staying Well Grounded" · TMC2209 datasheet §layout ·
Sierra placement rules · IPC-7351 courtyard classes · Microchip AVR186 / SiLabs AN0016.

## The overlap-free wiring solver (schgen/schlayout, verified 2026-08-02)

Built after the J1 stack-connector spaghetti; grounded in channel routing
(left-edge/interval track assignment), libavoid's route-then-nudge model,
ELK's hyperedge slot assignment, and Weave's rails-are-flags-not-wires rule.
The Stratos-2 sheet (83 parts / 63 nets) lints clean under it: 0 wire merges,
0 marker-on-wire, 0 marker/label overlaps, 28 safe crossings total.

**Connectivity ground truth (live-verified, V2.2.47.7 — see memory
`easyeda-wire-touch-semantics`):** perpendicular interior×interior crossings
do NOT connect (cosmetic; costed, never forbidden); a wire ENDPOINT landing on
another wire, and any COLLINEAR overlap, MERGE the wires and silently destroy
the absorbed wire's net. `schgen._seg_conflict` encodes this; everything
below is built on it.

Solver stages, in order:

1. **Collector rails** (`_plan_side_trunks`): every multi-pin power/port net
   on a part side — adjacent or not — becomes ONE rail beside the part with a
   tap per pin and a single flag/port. Also rail-ified: a SINGLE flag pin on a
   horizontal-exit side with other pins beyond it in its glyph direction (a
   20-unit bend from a middle row always lands in another row). Rails whose
   full extents overlap stack outward TRUNK_GAP apart, smallest span nearest;
   each rail sits beyond the base-lane marker footprint of every foreign pin
   inside its FULL extent (escape run included, else the rail runs through
   port text). Rail coordinate is absolute (staggered pin rows tap at their
   own length). The marker end extends PAST the side's outermost pin row —
   an extension ending between rows lands its endpoint on a foreign tap =
   merge. Marker gets a small least-clash search (depth × glyph-slide).
2. **Run-bussing** for leftover consecutive same-net pins (signal runs).
3. **Naming / interconnect decision, per (net, BLOCK)** -- decides whether a
   real wire or a net port is drawn, and where the net's one name lives:
   - **Exactly one visible name per net, always.** EasyEDA auto-paints a net's
     name on EVERY segment of any net carrying no marker; a "self-evident,
     leave it bare" net is precisely the one that gets spammed. There is NO
     fallback case -- that silent degradation is what the user kept catching
     as "sometimes ports, sometimes labels -- is there an SOP?".
   - **Two-pin parts get WIRED; only all-multi-pin groups may use ports**
     (`_wire_group_ok`; user directive 2026-08-05, superseding the
     shape-only rule of 2026-08-02): "all two-pin connectors within a
     particular logical block can be interconnected directly or to other
     multi-pin connectors with best effort... components with more than three
     pins can be separated with net classes, unless the other two-pin
     connectors can be directly connected."
     - any contributing part with **<= SMALL_PART_PINS (2)** pins -> WIRE the
       group, elbows allowed, bounded only by GROUP_SPAN_SMALL (2200).
     - **every** contributor is a multi-pin device -> fall back to
       `_clean_interconnect`: a straight RUN (pins sharing x or y, trunk
       <= GROUP_SPAN) or a proper TEE (that run plus taps entering its
       INTERIOR square-on, tap <= GROUP_TAP). This is what still stops
       IC-to-IC spaghetti.

     "Best effort" is structural: the MST router drops any edge it cannot
     route conflict-free and leaves the net label-connected, so marking a
     group wirable only lets the router TRY -- it can never force a snaking
     wire. Measured on adoption: junction spurs 3->6 (N600), 7->21
     (Stratos-2), every other gate still green.

     Knock-on found while adopting it: more wiring means more captions, and
     `_place_captions` had never counted **wires** as obstacles -- only glyphs
     and bodies -- so a caption could land on a foreign wire and read as that
     wire's name. It now weights wires above glyphs and searches two axes
     (perpendicular across the stub, plus outward along it far enough to clear
     a whole port stem, ~60 units).
   - **A wired group's name rides a junction SPUR** (`_junction_port`), not a
     stub end: a node's stubs all aim inward at the junction, so a stub-end
     port consumes the very route that makes the tee visible. The spur starts
     on the net's own wire (same-net touching merges, which is wanted) and its
     glyph box is a HARD constraint -- a spot putting the name on a symbol, a
     foreign wire, or outside the frame is rejected and the net takes a
     caption instead.
   - Ports jog perpendicular as well as lane outward: lanes alone cannot
     escape a foreign wire running PARALLEL to the stub 5 units away.
   - Structure feeds this: a 3-pin node laid out as a daisy-chain has no free
     perpendicular gap, so it can carry no name at all. Use the `series-tap`
     template so nodes are TEES by construction.
4. **Marker allocation** (lane × jog, global obstacle set): longest footprint
   first; score = merges·1e7 + clash·1000 + crossings·200 + lane·10 + jog.
   Obstacles: pin clouds, part labels (shared `part_label_box`), every
   committed wire segment, all pin points. The candidate's WIRE is scored
   against existing glyph boxes too (wire-under-port-text reads as connected).
5. **MST routing** for signal nets with elbow/Z/U candidates; cost =
   MERGE 100000 / BOX = MERGE (a constraint since 2026-09-14, see the additions
   below) / ESCAPE 400 / CROSS 40 / LEN 1. Marker glyph boxes
   are router obstacles. Unroutable edges stay name-connected + captioned.
6. **Rip-up repair** (`repair_markers`): allocation runs before routing, so
   markers re-score against the fully drawn sheet when their glyph landed on
   a later wire OR their stub runs under a foreign glyph; move only on strict
   improvement. Trunk-end markers are exempt (rail geometry owns them).
   `repair_labels` does the same for designators — four slots (above / right /
   left / below, reordered so a wired up-pin never keeps `above`) plus ±30/±60
   slides along the chosen edge — scored against wires, bodies, glyphs and
   already-placed labels. The winner is stored on the placed dict (`_label`)
   so allocator, renderer and lint read one decision.
7. **Orientation solver** (`schlayout._chain_orient` + `_best_rot`): a 2-pin
   part sharing a signal net with the column part above/below gets the
   rotation that faces the shared pin at that neighbour (ground pin down,
   rail pin up as tiebreaks) — chains draw as straight vertical runs instead
   of wrap-around doglegs. `_column_rot` still lays IC-feeding parts
   horizontal; explicit plan `rot` always wins.
8. **Gate**: `schgen.wire_merge_lint` (zero conflicts required) + schpreview
   overlap lint (glyph-vs-body/label/frame/wire, label-vs-label,
   label-vs-wire) must BOTH be clean before any live draw, and
   `.claude/scripts/schcheck.py` (offline regression over every board IR)
   must PASS after any solver edit.

A crossing is **not** a short and must be reproduced faithfully — never
distort a layout to avoid one (user directive 2026-08-02). Only endpoint
contact and collinear overlap merge nets.

Iteration law learned the hard way: every clash class got a SOLVER rule, not
a hand-nudge — the same plan re-compiles clean from scratch. When a new clash
class appears, extend the model (obstacle, cost term, or geometry rule), never
patch coordinates.

### Additions from the Stratos 2 comms sheet (2026-09-13 → 09-17)

- **Plan `groups` — a MASTER frame round member block frames.** `plan.json` `groups:
  [{name, title, blocks: […]}]` declares which blocks are ONE circuit (comms: `mcu` = core +
  vreg + xtal + flash + boot; `gsm` = pwr + mod + sim + rf + level-shift; `stack` = if + bulk +
  can_xcvr + can_term; spec §13, user directive 2026-09-13). `schlayout` keeps members
  contiguous on one shelf band — a group straddling pages, naming a missing block, or a block in
  two groups is a hard error — and `schgen.group_frames` draws the heavier titled box round the
  FITTED member frames, computed off what was drawn rather than the predicted bbox, because a
  frame sized from the plan's parts left the stack header's GND rail 6.35 mm outside it (spec
  §18.1 B). The same declaration feeds the PCB side (`pcbplan` `group` → rigid tiles): a
  declaration only one tool reads decays (the `placement_groups` precedent). Ported to the
  EasyEDA writer and the preview on 2026-09-17 after the user judged the two-level boxes on the
  KiCad sheet better than the flat ones (commit a3f3e9c).
- **BOX is a constraint, not a cost.** `BOX_COST` was 300 — a weight the MST router could
  out-vote with enough length saving, which is why 9 `WIRE-THROUGH-BODY` wires still crossed
  symbol bodies on comms after every other gate passed (spec §13). It is now `MERGE_COST`: the
  router DROPS the edge and the net stays label-connected (schgen.py, commit 14238c7,
  2026-09-14). A wire that needs contortions becomes ports; readability outranks wiring (memory
  `ports-over-convoluted-wires`; the same lesson as `a-constraint-cannot-be-expressed-as-a-cost`).
- **A spur end is a connection point, so it snaps to the drawing GRID** (`schgen._snap_in`,
  strictly inside its segment). Rounding to the nearest IR unit put one comms spur 0.6 of a grid
  unit off: an off-grid endpoint no hand-drawn wire can actually land on.
- **Designators come from `annotation.json` when the plan uses semantic ids.** The EasyEDA writer
  stamps designator = IR id at create and never annotates afterwards, so a plan written as
  `C_RSTP` / `R_LRS` puts those on the silkscreen and in the BOM. `schlayout --designators
  <annotation.json>` renames every IR id to the permanent ref (`R_LRS → R39`, plan id kept as
  `plan_id`) and refuses a missing or duplicated ref, so schgen, schlint's `expected.json`,
  `pcbplan.json` and the placement export all speak the refs the fabricated-side files use.
  Choose the style before the board exists: a ref is the key of the lock list, the CPL and any
  hardware in hand (spec §17.1).
