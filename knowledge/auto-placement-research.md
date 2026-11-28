# Local autonomy research digest — placement, routing, schematic layout, SPICE (2026-07)

Distilled from a deep survey of placement literature and open implementations
(through mid-2026), targeted at recreating easyeda-copilot's cloud placement
solver locally. Companion to `auto-design-philosophy.md` (which holds our
placement pipeline spec); this file holds the external evidence and the chosen
algorithm skeleton.

## Landscape verdicts (evidence, not vibes)

| Approach | Best open artifact | Verdict for us |
|---|---|---|
| Simulated annealing | [SA-PCB](https://github.com/The-OpenROAD-Project/SA-PCB) (BSD-3, **archived 2026**) | Not a base — authors call it "very sensitive to parameters". Steal the Timberwolf cooling schedule + Ben-Ameur initial-temperature estimation only. |
| Analytical/GPU (ePlace family) | [Cypress](https://github.com/NVlabs/Cypress) (Apache-2.0, ISPD'25 best paper, on DREAMPlace) | Too heavy (CUDA) as a dependency; use as **objective-formulation reference + open PCB benchmark suite**. |
| Force-directed + legalization | DAC'24 "[Modern Automatic PCB Placement with Complex Constraints](https://dl.acm.org/doi/10.1145/3649329.3663495)" (no code); [kicad-pcb-api](https://libraries.io/pypi/kicad-pcb-api) `ForceDirectedPlacer` (MIT, pure Python) | The academic consensus pipeline is global → legalize → fine-tune. kicad-pcb-api is the readable open implementation to study. |
| RL | [RL_PCB](https://github.com/LukeVassallo/RL_PCB) (MIT, 6 training circuits); PCBAgent (no code); Quilter (commercial) | **Not viable for local v1** — data/compute/generalization all wrong-sized. |
| Greedy net-aware packing | [tscircuit/calculate-packing](https://github.com/tscircuit/calculate-packing) (MIT, TypeScript, active) | **The port target.** Outline-inflation packing with `minimum_sum_squared_distance_to_network` scoring + 4-rotation trial. Exactly the detail-placement primitive for inside a block. |
| LLM-direct placement | [OmniLayout benchmark](https://arxiv.org/html/2607.03261v1) (CC-BY-4.0, 1681 real layouts) | LLMs place badly vs. classical optimizers — **never have the model emit coordinates directly**; it should emit constraints/blocks. OmniLayout is our evaluation corpus. |

Two ecosystem facts worth keeping: KiCad's IPC API still has **no schematic
surface** (confirmed through KiCad 10, none committed for 11) — our live
EasyEDA bridge is ahead of anything KiCad-based; and every KiCad MCP server is
read/analyze-only or rides the dying SWIG API — none does placement.

## Chosen v1 skeleton (mirrors the DSL's own hierarchy)

Key insight from easyeda-copilot's DSL/instructions: **most constraints are
structural templates (cap rows, edge mounts, satellites), and only the residual
is an optimization problem.** Altium's abandoned auto-placers and KiCad's
unusable built-in show that global optimization without a constraint vocabulary
produces layouts engineers reject.

- **Stage 0 — constraint compile.** Netlist + block/constraint spec → block
  graph; block bboxes from Σ(footprint area × clearance halo)/density (0.4);
  pull satellites, capClusters, criticalPairs out of the searchable population.
- **Stage 1 — block placement.** SA over block rectangles (translate/rotate/
  swap/resize moves; connector blocks hard-restricted to their edge, not
  penalized). 5–15 blocks ⇒ seconds of CPU. This stage IS the "mechanical
  preview" gate — render SVG, get approval in the preview panel.
- **Stage 2 — in-block detail.** Main IC at anchor; **templates first,
  immovable**: bypass/capCluster rows snapped along the IC face nearest their
  power pins, rotated to face the shared bus; criticalPair partners with
  maxDistance as candidate *filter* (reject, don't penalize); everything else
  via the ported calculate-packing greedy loop.
- **Stage 3 — refinement.** Low-temperature nudge/rotate/swap over the merged
  board, pad-level HPWL + hard clearance via halo-inflated bboxes; finish with
  a shove pass on the 0.5 mm grid. Stage-3 moves must re-validate every hard
  constraint before acceptance — never fix violations by weight tuning.
- Board `auto()` sizing: outer loop — fix outline, place, grow/shrink 10%,
  re-place, ≤3 iterations.
- **Build the metrics harness at stage 1, not last**: HPWL, overlap count,
  constraint-violation list, connector-facing checks; benchmark on Cypress's
  suite + OmniLayout.

## Top risks (from the research, ranked)

1. **Orientation semantics, not the optimizer** — mapping faceAt0/faceTo/
   edgeMount onto real footprint origins (EAGLE-import origin/rotation offsets
   are a known trap in this repo). Golden-file tests per footprint class;
   render every stage.
2. **Templates vs. search interference** — packed rows starved of space,
   legalization shoves breaking hard pairs. Strict placement order; templates
   immovable in stage 2.
3. **SA parameter sensitivity + auto-outline non-stationarity** — cost
   normalization, multi-start, fixed-outline inner runs.

## Routing: solved locally (strongest concrete finding)

- **Freerouting v2.2.4** (GPL-3.0): headless CLI
  (`java -jar freerouting.jar -de board.dsn -do board.ses --gui.enabled=false`),
  local REST API (OpenAPI, localhost-bound), Docker, Python client. v2.2.0
  added a DRC + **scoring system — usable as a routability objective for the
  placement loop** (place → route → score).
- **Official EasyEDA integration exists**: `easyeda/eext-freerouting-intergration`
  (Pro ≥ V3.2, Freerouting ≥ 2.2.3, API service on port **37864**). Caveat:
  each run clears all UNLOCKED traces/vias. EasyEDA Pro also natively exports
  Specctra DSN, so the bridge can drive DSN → CLI → SES fully headlessly.

## Schematic layout & rendering

- **ELK/elkjs** (0.12, EPL-2.0, active): respects FIXED_POS ports with
  orthogonal routing, but **cannot rotate/mirror nodes** and assumes DAG-ish
  flow — analog needs pre-baked symbol orientations and per-instance VCC/GND
  stubs. Usable for inter-block arrangement; results read "generated".
- **libavoid-js** (LGPL-2.1 WASM, beta, active): obstacle-avoiding orthogonal
  connector routing over EXISTING placements — since EasyEDA connectivity is
  label-driven and wires[] are cosmetic, its polylines can go straight into
  schgen IR with **zero correctness risk**. Best upgrade path for wire
  aesthetics.
- **netlistsvg** (MIT, dormant, elkjs 0.3-pinned): analog skin with h/v symbol
  variants; useful as a quick IR→SVG schematic *preview* backend and as a
  worked ELK-options reference, not as a coordinate source.
- tscircuit's schematic auto-layout is corpus/template matching (beta) —
  independent convergence on our template-first philosophy; academia (MLCAD'22
  RL, Schemato ≤76% compile) confirms **deterministic template pipelines are
  ahead of learned approaches** for schematics today.

## SPICE: the ideal architecture is confirmed in EasyEDA's own API

- EasyEDA Pro ships **ngspice as a built-in engine**, and the extension API is
  shaped for an extension to BE the engine:
  `sch_ManufactureData.getSimulationNetlistFile(name, ESCH_SimulationNetlistType.NGSPICE)`
  returns the live schematic's SPICE netlist;
  `sch_Event.addSimulationEnginePullEventListener` (SIMULATE_NETLIST /
  VALIDATE_NETLIST) and `sch_SimulationEngine.pushData` (SIMULATION_RESULT /
  LOG_RESULT / ERROR_RESULT) let us pull the netlist, simulate locally, and
  push waveforms back into EasyEDA's own UI. All BETA, unverified live.
- Local runner: **ngspice-46** (BSD-3, Windows DLL+console builds) via
  subprocess `-b -r out.raw`; parse with **spicelib** `RawRead`/`SimRunner`
  (GPL-3.0, actively maintained, CLI-driven by design — process isolation
  means a diverged sim can't take the copilot down). **Avoid PySpice**
  (frozen 2021). AnalogCoder (AAAI'25) validates LLM→SPICE-code + a library of
  proven subcircuits — same pattern as our `knowledge/blocks/`.

## Code-defined EDA cluster (tscircuit / atopile / JITX)

- **Nobody in this cluster ships a local placement engine either** — tscircuit's
  is "coming soon", atopile punts to manual KiCad, JITX's is proprietary cloud.
  Confirms our placement plan is genuinely frontier work.
- **atopile's layout reuse** is the stealable placement complement: lay out a
  module once, then stamp the *placed block template* (relative coords per
  module type) into new boards. Maps directly onto EasyEDA via
  `pcb_PrimitiveComponent.create()` + our reference-design floorplans — do this
  BEFORE the general solver; it covers TMC2209 cells, CAN cells, buck cells.
- **atopile's parametric model** (toleranced specs `3.3V +/- 5%` → constraint
  solver → real-JLCPCB-part picker) is the upgrade path for `blocks.py`
  recalc: solve for E-series parts via the jlcpcb-parts MCP instead of
  emitting exact values.
- **tscircuit `@tscircuit/capacity-autorouter`** (MIT, local, ~2.3k commits):
  capacity-mesh autorouter with stepped-solver API — the open alternative to
  Freerouting worth benchmarking.
- **tscircuit bpc-graph + schematic-corpus** (MIT, beta): corpus of canonical
  sub-schematic layouts + graph matching + adapt — only serious open work on
  schematic layout; they already discarded one implementation (PMARS).
- **JITX** (proprietary, Python rewrite 2025): its open
  [jitx-skills](https://github.com/JITx-Inc/jitx-skills) repo is a production
  example of our exact architecture — 9 Claude Code skills split by concern
  (component-modeler, circuit-builder, substrate, physical-layout,
  interconnect-constraints, pin-assignment, code-review). Copy the taxonomy.

### aeCAD (aktos-io) — evaluated 2026-08-01, rejected as intermediate

Idea was: drive aeCAD (schematics-as-code, browser PCB editor) as an
agent-friendly layout intermediate, then transfer into EasyEDA. **Dead end,
three independent kill reasons**: (1) nothing to contribute at the layout
stage — "auto-placement" is literally column-stacking new parts off-board
(`schema/footprints.ls`), no autorouter, no DSN/Freerouting hook, no pours, no
multilayer (open issue #109); (2) no netlist-preserving exit — native format is
Paper.js canvas JSON; exports are SVG/DXF/Gerber only, so every net would be
re-entered by hand; (3) dormant one-person LiveScript project — 2 contributors,
one code-less commit since 2022-09, every recent issue self-filed, no LICENSE
file. Our bridge stack (schlayout/schgen + pcbplace/tracegen/coppergen +
planned Freerouting DSN loop) is strictly ahead on every axis.

**Worth stealing — the netlist DSL, not the tool**: circuits as plain
`{iface, netlist, bom, schemas}` objects; nets as `{name: "R1.1 Q1.b"}`
dotted-ref strings; subcircuits instantiated as BOM lines and wired through a
declared `iface` pin list (`C1.Input`); BOM↔footprint binding kept separate
from topology; `_x`/`__x` prefixes for exclude-from-BOM/netlist; topological
versioning (hash the net topology, not the file). Fold the `iface`/composition
pattern into `knowledge/blocks/` IR when blocks grow nesting.

## Related reusable code (from the wider survey)

- `kicad-pcb-api` (MIT, Python): `ForceDirectedPlacer` + hierarchical placement
  + Freerouting DSN round-trip — the readable open placement implementation.
- `kicad-sch-api` (MIT): Manhattan wire routing with obstacle avoidance —
  reference for schgen cosmetic wire routing; byte-exact .kicad_sch round-trip.
- SKiDL (MIT): `@subcircuit`-returns-`Interface` parametric pattern — validates
  our `knowledge/blocks/` + `blocks.py` design; also the model for IR → SPICE
  netlist dual-targeting.
- **Architecture validation**: PCBWorld (2026, 679 real boards) finds
  interactive tool-using LLM agents beat grid-action RL policies — direct
  evidence for the live-bridge design over one-shot generation; OmniLayout
  finds LLMs emit bad coordinates — the model should emit constraints, never
  x/y directly.

## Measured against a human, 2026-09-14 (the first time)

Everything above is external evidence. This section is ours: `placebench.py` scoring our engine
against the **human placement of the same board with the same footprints** --
`boards/stratos2-avionics-kicad`, rebuilt from the plan but carrying the placement of the board
that was actually fabricated. Same fixed 75 x 75 outline, same 17 locked parts.

Until this was run the engine had only ever been measured against **its own previous output**
(`placetest.py`), which catches regressions and cannot see whether a placement is any good.
Four defects had passed every gate for exactly that reason.

| | human | engine before | engine after |
|---|---|---|---|
| board area used | 5 621 mm2 | 37 757 mm2 | 5 621 mm2 (fixed) |
| HPWL | 1 672 mm | 8 687 mm | **2 292 mm** |
| rat's-nest MST | 1 535 mm | 8 202 mm | **2 095 mm** |
| MST crossings | 264 | 762 | 557 |
| courtyard overlaps | 108 | -- | 7 |
| tile overlaps | -- | 105 | **0** |
| fill | 44 % | 7 % | **44 %** |
| rows aligned | 60 % | -- | **68 %** |
| twin worst offset | 35.6 mm | -- | **1.5 mm** |

HPWL went from **5.2x worse than the human to 1.37x**. On tidiness the engine now *beats* the
human on row alignment and twin consistency and matches it on fill.

### The four defects, none of which any gate could see

1. **The board was an output, not a constraint.** `pcbcompose` sized its shelf from
   `sqrt(part_area / 0.55)` and the outline was fitted round the result afterwards. Right while
   the envelope is free; wrong for every board that has to fit a mechanical stack. Given the real
   75 x 75 it produced 97 x 228 mm of content. The outline now comes from the board's own
   Edge.Cuts, and a composition that does not fit **says so in millimetres and stops the
   pipeline** -- `autolayout_k` had been passing `ok=(0, 1)`, accepting pcbcompose's failure exit
   and placing an illegal board anyway.
2. **Locked parts were something to slide away from.** The whole strategy was to search a
   +-60 mm grid for ONE rigid translation of the entire assembly that cleared every locked box.
   With 17 locks spread around a board no such translation exists, so it logged
   `WARNING: no offset clears the locked parts` and placed on top of them. Worse, it was
   comparing against `Tile.box()` of locked tiles -- and `Tile.x/.y` are only assigned while a
   tile is being *composed*, which a locked tile never is, so all 17 boxes sat at the origin.
   Locked parts are now obstacles to compose **around**, in the same coordinates.
3. **Tiles were built from coordinates nobody chose.** `pcblayout` places only members that
   declare `serves`; the rest keep what the *reset* step gave them, on a 60 mm grid. That was
   survivable while `pcbopt` (which places everything) followed it -- when `pcbcompose` replaced
   it as the default, nothing placed them and the rigid tiles inherited the reset grid. And trust
   is **transitive**: `C_FLS serves U6.8`, `U6` has no `serves` and was never placed, so
   pcblayout dutifully put C_FLS at U6's pin 178 mm away. The mcu "tile" measured 13.8 x 200 mm.
4. **A flat 2 mm gap round every tile.** Raw tile area on avionics is 3 806 mm2 of a 5 329 mm2
   board -- 71 %, already tight. `TILE_GAP = 2.0` round all 34 tiles added 1 460 mm2 and took it
   to **99 % occupancy**, which no rectangle packer can place. A tile's box is already its
   courtyard, so the space between two tiles only needs the design's copper clearance. The gap
   now comes from the plan's `clearance_mm`.

### What changed algorithmically

A **free-rectangle packer** (the MaxRects idea) now packs the shelf whenever the board is
bounded. The row/skyline shelf cannot use the space beside an obstacle two rows up, and a board
with connectors pinned round it is nothing but such gaps. Tidiness is not traded away for it: a
candidate that lines an edge or centre up with something already placed is discounted, and
`tidyscore` says whether that worked rather than it being assumed. The row shelf is still the
default on a board whose outline is genuinely free, where its tidiness is worth more than a
density there is no pressure for. `--pack rows|free|auto` selects.

### Still open, honestly

* The engine loses to the human on **crossings (557 vs 264)**, RUDY congestion and **decoupling
  distance (38 vs 16 caps over threshold)**. Wirelength is close; *topology* is not.
* There is still **no legalizer**. Overlap is avoided by construction and then gated, never
  repaired -- 7 courtyard overlaps survive. The literature's global -> legalize -> fine-tune
  pipeline is still the thing we do not have, and it is the natural home for the crossings gap.
* The spine found **0 power blocks** on avionics, so the whole power-path composition was
  inactive and everything fell to the shelf. Unexamined.
* One board, one comparison. `placebench.py` makes more of them cheap; none have been run.

## Reviewed with fresh eyes, 2026-09-15: the workflow, not the numbers

The user rejected the placement -- "components that should be close to the RP2350 are not", "u.FL and
SIM should be on an edge", "follow the block diagram and the datasheet". `placereview.py` was written to
measure exactly those four things (satellite distance, block cohesion, edge hints, block adjacency) and
run against the engine's board and the human's:

| | engine (comms) | human (avionics) |
|---|---|---|
| satellites > 3 mm from their pad | 91 / 100 | 23 / 82 |
| RP2350 block members strayed > 12 mm | 14 / 15, worst 40.7 mm | 1 / 26 |
| edge hints honoured | 0 / 5 | -- |

Root causes, in the order they were found -- each one passed every existing gate:

1. **The concession ladder dissolved the block whose geometry is datasheet law.** Loosening now keeps
   the anchor and every served satellite rigid; only bus members go loose.
2. **The free packer had no edge term** and, once it ran (always, on a bounded board), `edge:` was dead
   text. It is priced at 25/mm now, and a hint against an edge > 45 % occupied by locked parts is
   re-hinted to the emptiest edge (S was 64 % J1; E and W were empty).
3. **A rail dealt its first pin to every capacitor.** Ten +3V3 pins, twelve caps, all on pin 1. Each pin
   is dealt once; the rest are bulk. **Bulk caps become their own attached bank block** (a ROW), because
   laned round a 6.6 mm D-Pak they made a 46 mm strip and seeded they collided with the lanes.
4. **The anchor rule was "most netted pins"**, which made a SOT-23 the anchor of the buzzer block and its
   12 mm buzzer a satellite nothing could hold. A large netted member anchors; size comes from the
   footprint cache via the snapshot, since ir.json carries only an LCSC code.
5. **Lane packing** (from two expert boards: the fabricated avionics and Raspberry Pi's MIT
   RPI-RP2350A-MINIMAL, which agree at 2.2-3.0 mm pad-to-pad) had six bugs found by measurement: lane
   depth from the deepest *remaining* part; spill on far edge; lanes centred at the first pin not on
   the pins; flip-inboard using an unplaced anchor's position; lanes rejected whole when any part hit
   a locked neighbour (clamp instead); dropped parts appended to an edge already processed (second pass).
6. **`kicadsnap --cache` REPLACES the shared footprint cache per board.** Snapshotting the Pi board
   emptied comms out of it and build_tiles filtered every member ("0 tiles"). Two boards must not run
   in parallel, and a cross-board measurement by hand refreshes the cache for the board it is about
   to compose.

Two things measured and NOT kept: a global greedy legalizer (ping-pongs against the outline, 4 030
shoves, made the rows worse) and pushing/stepping satellites past foreign locked parts (unbounded, tile
grows off the board). The recorded LEGALIZE stage is still open.

**Hybrid loop (user's call, right).** The greedy packer could not decide which block goes where -- with
correct rings the tiles are ~90-95 % of the board in boxes and it flipped between fitting and not on
every change. Which block goes where is a dozen design decisions; `floorplan.json` pins block anchors
for a run (in memory, never a board lock), `placeloop_k.py` scores each iteration with placescore +
placereview + a render and enforces MAX_ITER / MAX_MINUTES / stall detection. Eight iterations on comms:
hard 63 -> 38, HPWL 3375 -> 2978, review 1248 -> 658; two more code bugs were found from the scorecards
(rows anchor at their W end and extend +x; a fully-collided lane broke before deferring). Nine of the
final 27 overlaps are inside the N band between the user's five locked parts and their satellites.

## State of the art, 2026-11-28: delta since the July survey

Two research passes on 2026-11-28 (commercial/open-source tools, and 2024-26 academic work), each
claim with a URL. Load-bearing ones were re-checked at the source. **Verified** marks a claim read
first-hand (GitHub API, paper PDF, docs page). **Snippet** marks a claim seen only second-hand:
treat it as a lead, not a number.

**Verdict: the architecture holds.** Every system with a strong 2025-26 result puts the model above a
geometric engine: the model writes regions, constraint graphs or routing guides, and the engine
produces coordinates. Systems where the LLM emits the layout itself keep failing:
- **PCB Gym** (NeurIPS'26 workshop): frontier LLMs produce a DRC-valid, fully routed board on 32.1 %
  of attempts.
- **OmniLayout:** the model emitting coordinates directly places badly (July survey, unchanged).

**Every tool tells the human to lock the connectors first:**
- **Quilter** says to pre-place connectors, and to hand-place boards above ~20 % pin density (docs).
- **Elektor's run with free connectors** put two SMA connectors too close to use.

The July line "never have the model emit coordinates" is refined, not reversed:
- **MAGE** (arXiv 2607.18536, chip macros, preprint) emits coordinates and beats a human on timing.
  It works only inside a group-box → stamped-template → independent-auditor structure, which is the
  same shape as ours.
- **ModuPlace** (DAC'26): untuned GPT-4o and Claude-3.5 writing *constraint graphs with numeric
  offsets* did worse than plain SA. A fine-tuned 7B model did best (routed WL 1267 vs SA 1529; vias
  49 vs 82). So the model writes groups, anchors and template choice, never offsets. That is our
  coordinate-free plan, and it argues for gating the plan itself.

| Work | What it adds for us | Status |
|---|---|---|
| **HiePlace** (IEEE TCAD 45(1), 2026; [pdf](https://www.cse.cuhk.edu.hk/~byu/papers/J156-TCAD2026-HiePlace.pdf)) | Satellites grouped by IC pin side. The IC perimeter is unrolled to a line and satellites are swapped (DP) to minimise crossings. Module up/down/left/right relations are fixed before the expensive solve. 19 boards; scored on a weighted cost only, no routing | method clear; numbers not re-read |
| **PCB-Migrator** (DATE'26) | A reference layout becomes an **offset constraint graph**, solved as an MILP on the new board. Ordering and sidedness are kept, distances flex | method only |
| **ModuPlace** (DAC'26, [paper](https://yhhan.com/PDFs/ModuPlace_paper.pdf)) | Module tree + weighted relative-constraint graph (offset, rotation, **weight** per pair) → hierarchical optimizer. Evaluated on routed WL + vias across two routers × several configs | read via the research pass |
| **VeoPlace** (NeurIPS'26, [arXiv 2603.28733](https://arxiv.org/html/2603.28733)) | VLM proposes 8 region sets per call; regions become **soft anchors** λ‖x−x̂‖² for the analytical placer; an evolutionary history buffer, prompted with a top-stratified sample. Random regions did worse. Image vs text-only differed < 0.8 % (vision is cheap insurance, not a proven gain) | chip benchmarks |
| **MAGE** ([arXiv 2607.18536](https://arxiv.org/abs/2607.18536), [code](https://github.com/ABKGroup/MAGE)) | **Free-space metrics:** notch, pocket, whitespace rectangularity. Stateless auditor every iteration. Tournament of candidates. ≈ $310 and 10 h per design | chip; code public |
| **PCBRouteAgent** ([arXiv 2611.08175](https://arxiv.org/abs/2611.08175)) | LLM plans topology, order, corridors and layer changes; KiCad's router executes; failures come back structured. Real-board clean passes went 53.5 / 0 / 0 % → 94.9 / 100 / 40 % with the LLM replanning loop; ~10 % more WL and vias | routing |
| **PCBWorld** ([arXiv 2607.05915](https://arxiv.org/abs/2607.05915), [repo](https://github.com/LGAI-Research/PCBWorld)) + CADET | 679 real KiCad boards with 8 engine-checked metrics, plus a 100k synthetic set. Usable for **calibrating gates**, not for scoring a placer (the placement is given) | licence unchecked |
| **Freerouting 2.6.0** (2026-11-25, [release](https://github.com/freerouting/freerouting/releases/tag/v2.6.0)) | **Priority net classes:** routed first, never ripped up by later passes. That is the native home for `routeorder`'s ladder and our locked hand-routes. KiCad `.kicad_dru` parity, decoupling-cap identification, headless engine. Short CLI flags deprecated | **verified** (GitHub API); we pin 2.4.1 |
| **KiCad 10 Design Blocks; KiCad 11 nightly IPC schematic API** | Templates could ship as pcbnew-native blocks. The July "no schematic surface" fact is expiring (11 nightly, not released) | release notes |
| **Quilter** ([docs](https://docs.quilter.ai/llms-full.txt)) | Bypass-cap → pin assignment with **confidence levels** (explicit wire > voltage-named pin > equal split), confirmed by a human. Default part spacing = **2 × trace clearance + trace width**. Many candidates, ranked on routed completion + DRC + physics checks | docs |
| DeepPCB, Cadence Allegro X AI / AuraStack, Siemens, Zuken, Flux, Altium, JITX, Celus | No placement method published that could be checked | — |

**Adopted 2026-11-28:**
- **Dead space** in `tidyscore.py`: MAGE's pocket idea expressed through our own §1.3 rule ("a gap
  should be tight or useful").
  - Free area between 0.25 mm (abutting) and one routing channel wide (Quilter's spacing rule, from
    the Default net class).
  - Fabricated avionics (human) 48.1 mm² in 31 slivers; n600 engine fixture 3.9 mm². In `placebench`.
- **`stackcheck.py`:** inter-board connector contract (not from the survey; a gap the Stratos 2
  stack-integration review exposed).

**Backlog, ranked by expected value against our measured gaps** (the "Still open" list above:
crossings 557 vs 264, no legalizer, decap distance):
1. **Legalizer = offset-constraint-graph MILP** (PCB-Migrator / ModuPlace / DAC'24 all converge on
   it).
   - Store each `block-templates.json` slot as pairwise offsets with a **weight**. Datasheet distances
     stay hard constraints; tidiness offsets get weights.
   - Solve with the composition as the start point.
   - This is the missing global → legalise → fine-tune stage. Lets a template bend round a locked
     connector instead of failing as a rigid tile.
2. **Crossing-free satellite order on the unrolled perimeter** (HiePlace) inside `ringdesign_k`:
   targets the crossings gap directly.
3. **Proxy-vs-routed calibration** (no 2024-26 PCB study exists; a 2020 MIT thesis found WL/crossings
   "only correlate roughly").
   - Spearman of each gate (HPWL, crossings, RUDY, routability, dead space) against Freerouting
     completion and via count.
   - Run over the candidates `placeloop_k` already generates, then over PCBWorld boards.
   - Until then, rank candidates on routed results, not proxies.
4. **Freerouting 2.6 upgrade** in `freeroute_k`/`kicadcheck`: priority classes for the ladder.
   - Re-baseline `placetest` after the upgrade, because the verdict depends on router version.
   - Vary the configuration across runs: 2.5 made the optimizer deterministic, so repeated runs add
     nothing.
5. **Soft anchors + population search in `placeloop_k`** (VeoPlace): today one trajectory with pinned
   anchors. Ask for several floorplans per iteration, keep a scored history, prompt with a stratified
   sample.
6. **Decap → pin proposer with confidence levels** (Quilter) feeding `decappull --assign`, which is
   hand-written today. The most common error is the right part, wrong pin.
7. **Failure-to-replan loop for routing leftovers** (PCBRouteAgent) around `kicadroute` / `gridroute`.
8. **Escape side chosen during placement** (APPlace, analog): decide which pad edge a net leaves with
   the part's pose, not afterwards in `decappull` / `pinswap`.

**What none of this changes:** the human locks connectors first; the engine is measured against a
human placement of the same board; a write is not evidence until read back.
