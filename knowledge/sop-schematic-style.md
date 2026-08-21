# SOP — Schematic drafting style & review practice (codified for generation + lint)

Professional schematic conventions distilled for a copilot that GENERATES
schematics (schlayout/schgen) and LINTS them (schlint). Sources: KiCad KLC,
Zuken, Sutherland/Hackaday 2025, Memfault review checklist, Espressif
checklists, TI SPRACU5, IEEE 315/ASME Y14.44, IEC 60062, Feranec, Lathrop.
Where sources conflict, the stated position is the majority verdict.

## 1. Flow

- Signal left→right (inputs/sensors left, processing center,
  outputs/drivers right); voltage stacks vertically (high rails top, ground
  bottom).
- **Sanctioned exception**: feedback paths flow right→left, routed visually
  distinct (above/below the forward path).
- Wires cardinal H/V only; exit a pin straight ≥2 grid units before turning.
  One diagonal exception: short 45° jogs crossing a bus bundle.
- Everything on grid; never join pin-tip-to-pin-tip — always via a wire
  segment.

## 2. Power & ground symbols

- **Per-instance power ports at every consumer** — never a rail wire snaking
  across the sheet (the #1 clutter source).
- Positive rails point UP, grounds point DOWN — orientation is information.
- Distinct symbols + net names per ground type (GND / AGND / PGND / earth);
  the AGND↔GND single-point tie drawn as an **explicit net-tie component**
  with a note — never implicit.
- Power tree (source → protection → regulators → rails) on a dedicated sheet,
  first after the cover.

**NORMATIVE — flag vs port. A power/ground net gets a net FLAG; a signal net
gets a net PORT. Never the reverse, and this binds hand edits exactly as much
as generated ones.**

| Net class | Symbol | API |
|---|---|---|
| Ground (GND / AGND / PGND) | ground glyph, hangs **below** its anchor | `createNetFlag('Ground', net, x, y)` |
| Positive rail (+3V3, +5V, VBAT…) | power glyph, sits **above** its anchor | `createNetFlag('Power', net, x, y)` |
| Signal / bus (SD_MOSI, CAN_TX…) | directional pennant | `createNetPort(dir, net, x, y)` |

`createNetPort` on a ground net *connects* — the netlist reads GND and every
check passes — but it draws a bidirectional pennant among ground symbols, so
the sheet stops being scannable at a glance. Connectivity passing is not
evidence the symbol is right; **look at the render**.

The generator already obeys this (`schlayout.py` `flag_kind()` →
`auto_flags`, glyph UUIDs in `schsource.py`). The failure mode is an *ad-hoc
live fix* that hand-drives `eda.sch_*` and bypasses the pipeline's rule —
that is how a pennant reached a GND stub on Stratos-2 (2026-08-03). When
patching a live sheet by hand, copy the convention off a neighbouring
instance (`get()` an existing marker and match `componentType` +
`component.name`, e.g. `netflag` / `Ground-GND`) before creating anything.

## 3. Net naming

- Name every net a human will probe; never ship auto-names.
- Rails: `+3V3`, `+1V8`, `VBUS`; domain-qualified when needed
  (`VDD_ANA`, `+3V3_SB`). Letter-as-decimal (3V3) survives print.
- Active-low: `_N` suffix (one convention repo-wide); name states the
  asserted action (`RESET_N`, `CS_N`).
- Buses: `DATA[0..7]`; group members share a prefix (`SPI1_MOSI`).
- One casing convention (UPPER_SNAKE), linted — inconsistent case = silent
  net splits.
- **Labels vs wires (majority verdict)**: real drawn wires WITHIN a
  functional block (topology must be visible at a glance — dividers,
  feedback, filters); net labels BETWEEN blocks/sheets. Never a sea of
  two-pin stubs.
  - Our pipeline note: EasyEDA's wire-net-param-as-global-label makes us
    structurally label-driven; block templates must still draw real wires
    inside blocks for reviewability.
- NC flags on every intentionally-unused pin; a bare unconnected pin is an
  error, and an NC flag on a must-tie pin is also an error.

## 4. Annotation

- Designator classes per IEEE 315: R C L D Q U J P K F FB Y SW TP X.
  Sequential, no gaps, never `?` (schgen's designator=IR-id rule complies).
- Value format: pick ONE repo-wide — RKM (`4k7`, `0R15`) preferred for print
  survivability, or explicit `4.7k`. Caps always with units (`100nF`, never
  `.1`); voltage rating stated when derating matters (>25 V rails, bulk);
  dielectric when load-bearing (C0G filters, X7R decoupling).
- Tolerance shown only when non-default (1 % dividers, 0.1 % references).
- DNP: one term repo-wide, visible mark on schematic AND a BOM column.
- Text horizontal only, never overlapping wires; designator above/left, value
  below/right.

## 5. Symbols

- IC pins grouped **by function** (inputs left, outputs right, power top,
  GND bottom, interfaces clustered per port) — KLC S4.2. Exception:
  **connectors stay in physical pin order** (read against the mating cable).
- High-pin-count parts split into functional sub-units (core+power,
  per-port); duals/quads as A/B units + power unit.
- Power pins always visible (invisible-VCC is rejected practice) — dedicated
  power sub-unit drawn beside its decoupling caps.
- **Decoupling drawn as a cluster adjacent to its IC's power unit** — cap
  farms hide missing caps and destroy the schematic→layout proximity hint
  (majority verdict; farms tolerated only for dense BGAs with per-pin notes).
- Canonical shapes over generic boxes where they exist (opamp triangle, FET
  with body diode).

## 5a. Topology shapes — draw the circuit, not the parts list

These are the shapes a reader recognises without tracing. They are enforced
programmatically by `.claude/scripts/schreview.py` (one rule each, named in
brackets) and produced by `schlayout`'s `series-pass` template + `rail_bus`.

- **A power path runs left→right and must be VISIBLE** [`FLOW-REVERSED`,
  `FLOW-MIXED`]. A block whose input and output nets are not separated along
  x is a parts list, not a schematic. Declare the path with `flow`.
- **Parallel multi-terminal devices stack ACROSS the flow** [`PARALLEL-INLINE`,
  `PARALLEL-SCATTERED`]. Two FETs in parallel drawn side by side read as a
  series chain; stacked, they share both terminal rails and read as one
  switch. Restricted to ≥3-pin parts on purpose — a ROW of parallel 2-pin
  parts between two rails is the correct decoupling-bank drawing.
- **A bank hangs off ONE bar with ONE symbol** [`DUPLICATE-MARKER`] — supply
  bar above, ground bar below, parts standing between. Only when the pins are
  genuinely collinear; decouplers in two side columns of a `central-ic` can't
  share a bar, and repeating the symbol there is correct.
- **Supply pin up, ground pin down** [`RAIL-DIRECTION`, `DECOUPLER-ON-ITS-SIDE`]
  — the most agreed convention in every source, and the one that lets a
  reader find the supply without tracing. Two exemptions with no "up" to get
  right: a flying cap between two supplies (VBB↔VCP), and a rail pin whose
  exit direction is fixed by a big IC's symbol.
- **A net wholly inside one block is a WIRE, not two names** [`LOCAL-NET-UNWIRED`].
  Nothing outside the block can explain the connection.
- **A block is not a strip** [`PANCAKE`] — aspect beyond ~4.5:1 means the row
  should wrap or the parallel devices should stack.

Sources: Lathrop's schematic guide (positive up / ground down, inputs left,
outputs right, and "common subcircuits drawn the same way every time so they
pop out"); the layered-then-pattern-placement structure of the Weave
netlist→schematic paper (arXiv 2607.03835), whose classification of rails as
flags outside the layout graph plus special-cased placement patterns is the
same split we use (`flag_kind` + templates); IEEE-315/IEC-60617 house style.

## 5b. Orienting a part — the weighted-vote algorithm

**Orientation is chosen before routing and largely determines how hard
routing will be.** A pin that exits *away* from the thing it connects to
cannot be reached with a straight run: the router must wrap around the part,
a detour of roughly twice the part's span plus a clear lane. The longest,
ugliest wires on a sheet are almost all of this kind. So orientation is not a
styling step — it is the cheapest place to remove wire length.

The mistake to avoid is treating it as a checklist of rules applied in order.
The rules **disagree** constantly, and whichever is consulted first silently
wins. Instead, collect the evidence and let it vote.

### The algorithm (`schlayout._best_rot`)

For each part, for each candidate transform T ∈ {0°, 90°, 180°, 270°} ×
{unmirrored, mirrored}:

```
score(T) = Σ  weight(v) · [ exit_dir(pin, T) == wanted_dir(v) ]
        over votes v on each wired pin
```

Take the highest score; break ties toward T = 0° / unmirrored.

### The votes, and why they rank this way

| Vote | Weight | Raised when |
|---|---|---|
| **PARTNER** | **10** | the pin's net has a partner in a known relative direction — the column neighbour above/below, the row neighbour left/right, the block's central IC |
| **RAIL** | **3** | supply pin (wants up) or ground pin (wants down) |
| **HOME** | **1** *(tie-break only)* | prefer 0° / unmirrored, so layouts stay stable and re-compiles diff small |

**PARTNER must outrank RAIL.** Violating the rail convention costs a reader
one glance; pointing a pin away from its partner costs a wire across the
whole block, every time. They collided on R6 in the N600 FG tach buffer —
*"face R7, which is above you"* vs *"VREG points up"* — both scored 1, and
the tie fell to whichever rotation the loop tried first (90 before 270). It
picked the convention, and FG then wrapped around the entire block. With
weights, R6 flips 180°, FG becomes a straight vertical run, and VREG points
down as the deliberate price.

**HOME must be a tie-break, not a term.** As a weighted term it accumulates
and can outvote real evidence on a part with few wired pins.

### Two properties worth preserving

- **The convention still wins when there is no wiring evidence** — which is
  exactly the case it exists for. A decoupler with both pins on rails has no
  PARTNER vote, so RAIL decides it: supply up, ground down, every time. That
  is what makes a decoupling bank come out uniform.
- **A trade must be recorded, not hidden.** When a PARTNER vote overrules
  RAIL, schlayout marks the part `orient_partner` and `schreview` downgrades
  the resulting `RAIL-DIRECTION` finding to `info` with the reason. A
  deliberate trade scored as a defect is how a warning becomes permanent
  noise on work that is correct.

### Where this leaves the older rules

`_chain_orient` (face your column neighbour), `_column_rot` (a signal into
the IC lies horizontal) and `_rail_orient` (supply up, ground down) are no
longer independent rules that can contradict each other — they are three
*sources of votes* feeding one scorer. New evidence should be added as a new
vote with a weight, never as another branch that runs first.

## 6. Junctions

- **4-way junctions prohibited** — stagger into two T-junctions. (KiCad ERC
  has a dedicated check; for GENERATED output this is an error, not a warn.)
- Dot at every T; no-dot crossing = not connected; minimize crossings
  structurally before reaching for labels.

## 7. Sheets

- One functional block per sheet/region; never split a function mid-circuit.
- **Net-class closure decides the sheet count (user directive 2026-08-19,
  APPLIES-WHEN: any multi-sheet split is being considered).** A signal net
  class (a bus and all its endpoints: SPI, I²C, UART, CAN, SD, PPS, trigger
  lines) must live WHOLE on one sheet; only power/GND may cross sheets
  freely. Partition = connected components of the blocks-linked-by-signal-nets
  graph. On a hub-MCU board every class touches the MCU, so the closure is one
  sheet — accept that ("if this means only one or two sheets, so be it").
  Splitting a bus across sheets is inspection-hostile even though name-driven
  connectivity makes it electrically free. Readability on a big merged sheet
  comes from block spacing and wiring gates, not from paging.
- Order: (1) cover/block diagram + rev table, (2) power, (3) MCU core,
  (4) peripherals, (5) connectors/mechanical.
- Flat for ≲4 sheets; hierarchical when many/reused/multi-engineer.
- Cross-sheet signals via explicit ports with cross-references — never a bare
  label silently continuing elsewhere.
- Title block every sheet (project, title, n/N, rev, date); rev history on
  sheet 1.
- **Design-intent notes on the sheet**: expected rail voltages at test
  points, divider math, pull-up rationale, current budgets, strapping
  constraints, layout imperatives ("keep <5 mm from U3"). The schematic is
  the design record.
- Every test point: designator + labeled expected value.

## 8. Review checklist (priority order)

**Power**: every IC power pin connected to the right rail; decoupling per
pin + bulk per region; regulator support passives per datasheet (ESR type!);
enable pins tied/driven; sequencing; protection at every external connector;
current budget vs regulator rating.

**Pins/config**: reset pull + RC; boot/strap pins correct at power-up and
not loaded by peripherals (Espressif archetype); enables/CS defined during
MCU reset; pull-up on every open-drain line (I2C, interrupts); unused inputs
tied per datasheet; crystal load caps computed; full GPIO map audit
(Memfault's signature item).

**Interfaces**: UART TX→RX crossover checked against BOTH datasheets; I2C
address collisions; SPI CS per device; termination present and only where it
belongs; level shifting verified not assumed.

**Symbol/footprint integrity (the respin killers)**: pin numbers vs
datasheet; footprint pin 1 vs symbol pin 1; pad count = pin count; connector
pinout vs mating side; polarized part orientation; every net ≥2 pins; no two
outputs on one net; no near-duplicate net names (`3V3` vs `+3V3`); ERC to
zero with documented waivers.

**Debug/mfg**: SWD header, test points on all rails/buses/analog nodes, DNP
coherence, BOM orderability (jlcpcb-parts MCP).

## 9. Errors that actually reach fab (ranked, indicative)

1. Power errors (~21 %: wrong rail, missing power pin, sequencing)
2. Footprint↔symbol mismatch (most-cited respin cause)
3. Net contention (~18 %: two drivers, fought strap pins)
4. Missing decoupling / wrong regulator passives
5. Floating inputs (CMOS, enables, CC pins)
6. Interface pin swaps (TX-TX, SDA/SCL, P/N)
7. Polarity/orientation
8. Wrong passive values (decimal-point casualties)
9. Silent net splits (near-duplicate names, off-grid wires, single-pin nets
   — our EAGLE degenerate-wire findings are this class)
10. DNP/BOM drift

Items 1, 3, 5, 9 are fully machine-checkable — the highest-value schlint
targets.

## Implications for our pipeline (actionable backlog)

- **schgen/schlayout**: decoupling-cluster template pinned beside each IC;
  NC flags from IR; design-intent note objects as first-class IR fields; DNP
  as IR attribute → schematic mark + BOM column.
- **schlint promotions** *(DONE 2026-08-01)*: 4-way junction warn→ERROR via
  `--generated`; single-pin-net check (tier-1 `<2 nodes`); near-duplicate
  net names (case/whitespace collision = ERROR, `+3V3` vs `3V3` = warn —
  deliberately no generic edit-distance so `CAN_P`/`CAN_N` pairs stay clean);
  naming lint (casing, spaces). `name_lint()` also runs inside schgen's gate.
  Still open: open-drain-has-pullup as an expected-map convention.
