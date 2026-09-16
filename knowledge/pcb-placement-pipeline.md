# PCB placement pipeline — the executable contract

The PCB analogue of the schematic pipeline (`schlayout → schplan → schgen →
schlint`), specified the same way: a **coordinate-free plan** compiled by a
**deterministic solver** against **measured geometry**, gated **before** it
mutates the board, and **absorbed back** when the user moves something by hand.

This file is the *pipeline* — scripts, artifacts, gates, schemas, and the
orientation contract. It deliberately does not restate its siblings:

| Owns the detail | File |
|---|---|
| Stage list, quality metrics, domain thresholds | `auto-design-philosophy.md` Part 2 |
| Algorithm survey + chosen skeleton (SA, calculate-packing, Freerouting) | `auto-placement-research.md` |
| Where placement sits in the whole layout ladder; pours, routing, rules-as-code | `pcb-layout-methodology.md` |
| Placement *order*, decoupling/buck/crystal/analog/ESD numbers, myth ledger | `sop-placement-routing.md` |
| Fab limits, IPC width tables, DRC/net-class template | `pcb-design-rules.md` |

Marks: **[verified]** checked against a primary source or run here ·
**[practice]** professional consensus already sourced in a sibling ·
**[unverified]** plausible, must be checked live before an automation relies on it.

**Status 2026-08-16: this is a design, not a build.** The PCB side today has an
executor (`pcbplace.py`) and nothing else — no metrics cache, no planner, no
score, no review, no absorb. Part 7 is the build order. Nothing in Part 3 was
measured live this session (the bridge was down); every geometry claim there is
flagged and carries the experiment that settles it.

---

## Part 0 — What transfers from the schematic pipeline, and what must not

The schematic pipeline works because of eight decisions. Six port directly; two
are actively wrong here, and copying them is the most likely way to wreck a board.

### Ports directly

1. **Measure geometry, never assume it.** `schlayout` computes every coordinate
   from a symbol-metrics cache measured live once per LCSC id. The PCB needs
   `cache/footprint-metrics.json` keyed by **footprint uuid** (several LCSC codes
   share one footprint), holding courtyard bbox, per-pad offsets in the part's own
   frame, and pin-1 identity. Precedent for why: `getPrimitivesBBox` on the
   schematic side returns the symbol **body only**, pins stick out past it, and
   every spacing sum was wrong until pins were unioned in **[verified]**.
2. **The plan carries no coordinates.** Blocks, zones, constraints, intents —
   the compiler derives x/y/rot. Externally validated: OmniLayout (1681 real
   layouts) finds LLMs emit bad coordinates directly but the constraint/block
   level is where a model is actually useful **[verified, cited in
   `auto-placement-research.md`]**.
3. **A validator gates the mutation, not the review.** `schplan` refuses to let
   `schgen` wipe a sheet over a malformed IR. `pcbplan.py` must refuse to let
   `pcbplace --apply` move anything unless every designator exists, every
   footprint is measured, every anchor is inside the outline, and the plan's
   `doc.uuid` matches the open document.
4. **Two different gates: "is it legal?" and "is it good?".** `schlint`/`schcheck`
   answer the first; `schreview` crops each block, rasterises it, and scores it so
   the block can be *looked at*. Placement needs both — `placescore.py` for the
   numbers, `pcbreview.py` for the render — and every review finding must name
   **the plan knob that fixes it**, or it is scoring the solver and will be
   ignored (Observation 39).
5. **An offline regression test with no bridge.** `schcheck` runs every board's
   IR through the invariants in seconds. `pcbcheck.py` does the same over
   `boards/*/place.json`: zero courtyard overlap, every part inside the outline,
   every locked anchor still at its locked position, every plan-declared flag
   surviving into the placement IR (Observation 32's `dnp` defect has an exact
   PCB analogue — a `locked` or `side: bottom` flag the compiler silently drops).
6. **EasyEDA is the source of truth; absorb hand edits.** The user *will* drag
   parts. `schwatch`/`schlayout --absorb` learned this the hard way, including
   that one absorb pass is only an estimate and needs a **fixed-point refine with
   an `exact: N/N` gate**. Part 6.

### Does NOT transfer — and copying it wrecks boards

7. **Schematic geometry is cosmetic. PCB geometry IS the design.** On the sheet,
   connectivity is name-driven (`easyeda-wire-net-param-is-a-label`), so a wrong
   coordinate costs readability and nothing else — which is why `schgen` can
   safely wipe and redraw. On the board, a coordinate *is* the hot-loop area, the
   creepage, the clearance, the thermal spread. **There is no wipe-and-redraw
   mode.** Placement is always incremental, always checkpointed, and always
   read-back verified. `schgen`'s "regenerate from scratch" habit must not be
   ported.
8. **The schematic optimises for a human reader; the board optimises for a
   router and for physics.** So the review rule set is different in kind, and —
   unlike the schematic — there is an *external oracle*: route it and read the
   score (Part 4).

---

## Part 1 — The pipeline

Stage numbering is `P<n>` to avoid collision with the layout state machine in
`pcb-layout-methodology.md` §0, into which this whole file is stages 1–4.

### 1.0 Two ordering rules that override the stage table [verified 2026-08-23]

**Net-class widths are decided BEFORE placement, not after routing.** They are a
placement *constraint*, not a routing detail: the placement has to leave room
for the copper the classes will demand, including room to route *around* a part
to reach its destination. Run `netrules.py --install --apply` (or at minimum
settle `net_tier` in `boards/<b>/netclasses.json`) before P4, then gate the
placement with `routability.py`, which reads those widths back.

The failure this prevents is not hypothetical. `placescore.py` measures
courtyards, HPWL, MST crossings and RUDY — **none of which know how wide a net
is** — so a placement can score clean and then be unroutable the moment the
tiers assign 20 mil to a rail that must pass a row of 0402s.

**Placement feeds BACK into the schematic.** Once v1 of the schematic exists and
the first placement has been scored, go back and ask which pin assignments are
free to change — MCU GPIOs above all, but any swappable bank, gate or channel —
and propose the reassignment that makes the board placeable. `pinswap.py` solves
this as an assignment problem and prints the wirelength each swap buys. Surface
it as a recommendation; never silently rewrite the schematic, and never
regenerate over unabsorbed hand edits.

**Measure before you commit to the remap.** On stratos2 the intuition was that
the pin map was the dominant lever, because on an RP2350 nearly every peripheral
is remappable. It was wrong: the optimal reassignment of *all 26* movable
signals bought **9%** of pin-to-target wirelength, because U1 sits near board
centre with its signals radiating outward, so the pins were already on roughly
the correct sides. The remap was rejected — 9% does not justify a destructive
schematic regenerate. Do the same arithmetic before proposing one.

### 1.1 Some parts are placed as a GROUP, and no cost weight will find them

A per-part objective scores each component on its own net cost. It therefore
has no term that can express *"these two must be twins"*, and it will pull the
halves of a matched set apart whenever that shortens either one individually.
Verified on stratos2 2026-08-23: the USB pair's series resistors `R_USBP` /
`R_USBN` ended up **6.00 mm apart in x and 4.60 in y** — a 7.6 mm diagonal
split in the middle of a differential pair — and the CAN split terminators
`R_T1` / `R_T2` sat 7.3 mm apart at *different rotations*.

**The geometry rule.** For a differential pair, the series elements (resistors,
ESD array, common-mode choke, split termination) sit **side by side,
perpendicular to the pair's direction of travel, at the same distance along it,
with the same rotation.** Both legs then stay equal-length and equally coupled
through the discontinuity.

**This is a structural constraint, not a weight.** Declare the sets in
`boards/<b>/netclasses.json` under `placement_groups.groups` and let
`pcbopt.py` move each as ONE rigid body; it derives the travel axis from the
members' far endpoints and lays them out along the perpendicular. Look for the
same shape in ESD arrays on a bus, kelvin sense pairs, matched dividers and
crystal load caps.

### 1.2 The courtyard is only as good as the pad geometry underneath it

Every gate in this file — courtyard overlap, escape ring, channel width —
is built on `pcbmetrics.outline_local()`, which is built on cached pad extents.
If those are wrong, **every gate reports clean and the board is not**. That
happened: pad rotation lives in `p.rotation`, not `pad[3]`, and dropping it
made 4 of 38 footprint extents wrong by up to 0.90 mm. `placescore` reported
**0 courtyard overlaps** while DRC found a barometer pad 3.2 mil from an
accelerometer pad against a 6 mil rule — and the human spotted it before any
tool did. Details and the cache-rebuild trap: CLAUDE.md `pcbmetrics.py`.

The general form: **when a human says two parts look too close and the score
says zero, believe the human and go measure the primitives directly.** A gate
that has never been cross-checked against DRC is an opinion.

#### 1.2a A bounding box is a claim about a part that is usually false [verified 2026-08-23]

The same day the margin bug above was fixed, the *opposite* error surfaced,
and it is the more insidious of the two because it never trips a gate — it
silently deletes usable board.

`pcbmetrics.py bodies` reduced each footprint's layer-48 outline to its
**bounding box**. For a rectangular package that is lossless. For anything
else it invents keep-out:

| part | real body | bbox | invented |
|---|---|---|---|
| BT1 (CR2032 holder) | Ø22.17 mm disc + 3.3 × 7.6 mm tab, **425.0 mm²** | 24.74 × 22.17, **572.3 mm²** | **26 %**, all of it in the corners |

Consequences, all of which read as facts rather than as artifacts:

- `placescore` reported `BT1 ↔ R_PPS_STK` overlapping by 2.01 mm². The real
  gap is **3.46 mm**. The board was fine.
- That false overlap had already been written into `placement-intent.json` as
  a **manual item awaiting a human decision** (`J1-RPPSSTK-WEDGED`: "wedged in
  a ~1.8 mm channel between J1 and the LOCKED BT1"). A measurement error had
  become a documented design constraint, complete with three rejected
  workarounds. **This is the real cost: a bad number does not stay a bad
  number, it becomes an accepted limitation.**
- `routability.py` reported R_PPS_STK **WALLED IN, 0 % of its escape ring
  open** — it sits inside BT1's box and outside its disc.
- `viaspace.py` classified the pair **SEALED at −1.616 mm**.
- The preview drew a red **CLASH** ring around every part legitimately placed
  in the free corner. (These are the "red squares" from the session before.)

Four independent gates, one wrong polygon, four confident wrong answers.

**The fix, and the shape of the fix.** Store the real ring
(`body_poly_mm`, sampled arcs and all) alongside `body_mm`, then in every
consumer use **the box to nominate and the outline to convict**:

```
broad phase   AABB overlap        cheap, conservative, never misses
narrow phase  outline intersection  runs only on nominated pairs
```

That keeps the O(n²) sweep on rectangles and pays for shapely only on the
handful of pairs that actually touch. It is also why the change is safe:
**the narrow phase can only ever shrink a reported overlap toward the truth**,
never invent clearance. Where an outline is missing, the box stands.

Two guard rails worth copying:

- **Prove the polygon reproduces the bbox** before trusting it (±0.02 mm).
  That equality is the evidence nothing was dropped by the path walker — a
  bare `LINE` record, an unhandled opcode. A keep-out that silently *shrinks*
  is far worse than one that stays a rectangle, so a mismatch keeps the box
  and says `poly REJECTED`.
- **Only a measured body earns this.** The `api_bbox` fallback is
  silk-inflated; hulling it would be precision theatre over a guess.

Downstream, prefer a **convex hull** where a renderer or frame-fitter needs a
simple polygon (`preview/src/extract.ts`): it is exactly the bbox again for
rectangular bodies, so nothing that was right changes, and it is conservative
for everything else.

**The generalisation.** Every geometric gate in this pipeline consumed
`outline_local()` as a rectangle. When the underlying representation was
wrong, they did not disagree with each other — they agreed, loudly, and the
agreement was mistaken for corroboration. *Independent gates sharing one
geometry source are not independent evidence.* Cross-check the geometry
itself against something outside the chain: DRC, a render, or the human
looking at the screen.

| # | Stage | Input | Executor (planned) | Artifact | Gate |
|---|---|---|---|---|---|
| P0 | **Ingest** — pull the board's true state | live PCB | `pcbsync.py` | `boards/<b>/pcb-live.json` | doc.uuid matches `board.json` |
| P1 | **Measure** — footprint geometry, once each | live PCB | `pcbmetrics.py --measure` | `cache/footprint-metrics.json` | round-trip: predicted pad coords == read-back pad coords |
| P2 | **Classify** — parts by role, nets by class | netlist + plan | `pcbplan.py` (compile step) | in-memory | every part classified or explicitly `role: other` |
| P3 | **Anchor** — outline, holes, edge connectors | packaging schema | `pcblayout.py` | `place.json` anchors | inside outline; then `primitiveLock: true` |
| P4 | **Floorplan** — place BLOCKS, not parts | plan blocks | `pcblayout.py` | `place.json` block rects | zero block overlap; preview approval gate |
| P5 | **Template** — datasheet clusters as rigid macros | `datasheet-layout` skill | `pcblayout.py` | `place.json` macros | macro internal geometry == template, exactly |
| P6 | **Pack + orient** — the residual | measured metrics | `pcblayout.py` | `place.json` full | zero courtyard overlap by construction |
| P7 | **Score** — rank candidates | `place.json` + netlist | `placescore.py` | `score.json` | metrics in Part 4 |
| P8 | **Review** — look at it | `place.json` | `pcbreview.py` | contact sheet PNG | score 0 offline before applying |
| P9 | **Apply** — move the live board | `place.json` | `pcbplace.py --apply` | live PCB | checkpoint + read-back verify |
| P10 | **Silk designators** — normalize + place every visible Designator | live PCB (final placement) | `silkname.py --apply` | silk attrs on layer 3 | 0 pad overlaps, 0 label-label overlaps; verify on a WINDOW CAPTURE, never the panel PNG |

**P10 runs after placement is FINAL (user constraints locked + floorplan
applied + placescore clean) and before routing** — footprint-default
designator offsets are meaningless at 0.5 mm packing, and every later
placement change invalidates label positions, so re-run `silkname.py` after
any re-place. Style: 32 mil / 6 mil stroke / alignMode CENTER (JLC floor:
0.8 mm text, 0.15 mm line). Two verified traps: the preview panel renders
designators **synthetically** (component-centre, its own font size — it
cannot verify silk; use `preview/scripts/capture-window.ps1` and LOOK), and
the EasyEDA stroke font advances **~0.80 × fontSize per char** (measured
C_VSYS = 3.9 mm at size 32; a 0.62 guess spilled labels onto pads). Known
limitation: labels for big locked edge connectors (J4/J10 column) can drift
several mm to the shared free strip — eyeball those and hand-nudge if
ambiguous.

The order is load-bearing in three places, each earned:

- **Measure before compile** (P1 before P4–P6) — the whole no-overlap-by-
  construction property rests on real bboxes. A guessed courtyard produces a plan
  that passes every offline gate and collides on the board.
- **Anchors and templates before optimisation** (P3, P5 before P6) — the
  research digest's top-2 risk is *templates vs search interference*: packed rows
  starved of space, legalisation shoving a hot loop apart. Templates are
  **immovable macros**, not weighted preferences.
- **Score and review before apply** (P7, P8 before P9) — the schematic pipeline's
  hardest-won rule. Drive the offline score to zero, *then* touch the app.

### 1.3 A gap should be either TIGHT or USEFUL — never in between [verified 2026-08-23]

Placement decides routability twice. HPWL/crossings/cut-line decide **how far
the copper must travel**. This rule decides **whether there is anywhere to put
it** — a local, physical property that wirelength cannot see.

On a SIG-GND-GND-SIG stackup every top-layer signal that has to cross another
one changes layers, and a layer change costs a **via**. A via with nowhere to
land turns a 3 mm route into a detour around a whole block. So the gap between
two parts must be read against a ladder, all copper-to-copper, all derived from
`netclasses.json` — never chosen by preference:

| quantity | formula | stratos2 |
|---|---|---|
| clearance `c` | `SAFE` matrix track-track | 0.152 mm |
| `trace_min` | `w_min + 2c` | 0.507 mm |
| `trace_def` | `w_def + 2c` | 0.558 mm |
| **`via`** | **`d_via + 2c`** | **0.904 mm** |
| `two_trace` | `2·w_def + 3c` | 0.964 mm |

**Three regimes, and only two are legitimate:**

- **HUG** (`< trace_min`) — nothing fits, *on purpose*. The correct state for a
  decoupling cap against the pin it decouples, a crystal against its load caps,
  the two halves of a diff pair's series elements. Every mm of separation there
  is loop inductance. A hug is legitimate **only when the two parts share a net,
  or both serve the same IC**.
- **DEAD** (`trace_min ≤ gap < via`) — the worst place a gap can land. It has
  already paid the area and the loop inductance, but cannot drop a via, so it
  relieves no congestion. It buys at most one trace.
- **CHANNEL** (`≥ via`) — a real corridor. Spend area here, and only here.

So the rule is **not** "spread everything out" — that lengthens every decoupling
loop and burns area for nothing. It is: **snap gaps out of the dead band.**
Parts that share a net hug; parts that do not, *and that sit where the router
must cross*, get a via-capable channel.

**The qualifier is what makes this usable.** A narrow gap is only a defect where
the rat's nest has to cross it. On stratos2 the raw classification was
`HUG 17 / SEALED 4 / DEAD 80 / CHANNEL 44` — 84 apparent problems. Intersecting
the narrow gaps with **channel demand** (how many *other* nets' MST edges pass
through the gap window) collapsed that to **12 blocked channels, 1–2 nets each**,
and showed all 4 SEALED pairs carried **zero** demand: dense by design, not
blocked. Acting on the raw 84 would have wrecked the U1 decoupling ring to fix
nothing. `viaspace.py` computes both halves.

**Two further findings from the same run, both generalisable:**

- **Measure via space as a free-space field, not as pairwise gaps.** Rasterise
  all pad copper *merged across layers* (a through via must clear every layer),
  distance-transform it, and a via fits wherever `dist ≥ d_via/2 + c` inside the
  copper-to-edge keepout. That yields the number that actually matters —
  stratos2: **75.9 % of board area can take a via, 81.8 % a 10 mil trace** — plus
  a per-pin **fanout** distance to the nearest legal via site. A pin with no via
  site within ~1.5 mm cannot change layers locally.
- **When a hug and a channel conflict, the hug wins, and the channel becomes a
  ROUTING constraint.** Four nets (`+3V3`, `CAN_RX`, `SYS_RST_N`, `PWR_FAIL_N`)
  wanted to thread through stratos2's crystal group. The fix is *not* to widen
  the crystal gaps — the band between U1 and the crystal is U1's own decoupling
  ring, and decaps outrank crystal proximity. Keeping foreign nets out of a
  crystal's quiet region is a keep-out/hand-route job, not a placement one.
  **Do not let a placement metric overrule a domain rule; convert it into a
  constraint for the next stage instead.**

  ⚠️ **This entry originally ended "the placement was already correct". That
  verdict was wrong, and the next autoroute proved it** (2026-08-23 — see §1.4).
  The *principle* stands unchanged; what did not stand was concluding, from
  "the metric that complained is the wrong authority here", that there was
  therefore nothing to fix. Dismissing a metric tells you the metric is not the
  judge. It does not tell you the placement is sound — that needs its own
  positive evidence, and here no gate had ever asked whether X1's own pads
  could be entered at all. **Rejecting a complaint is not a verification.**

### 1.4 A part's own pad field has a routing regime, and no gate looks inside a part [verified 2026-08-23]

§1.3 classifies the gaps *between* parts. So does every other gate here —
placescore's courtyards, routability's cut lines and escape rings, viaspace's
pair regimes. **Nothing measures the gap between two pads of the same part.**
A footprint can be internally sealed and still score perfectly.

CRYSTAL-SMD_4P on stratos2:

| | |
|---|---|
| pad-to-pad gap, every adjacent pair | **0.498 mm** |
| `trace_min` (`w_min + 2c`) | **0.507 mm** |

Nine microns short. **No trace fits between any two pads of that crystal in any
orientation**, so all four pads must be entered from *outside* the package. And
the two signal pads are **diagonal** (pin 1 XIN, pin 3 X2) with the grounds on
the other diagonal — the two nets have to approach from opposite corners.

That is a hard constraint on the *neighbours*, generated by the part itself. It
was violated three ways at once: X1's own GND pad sat directly north of XIN at
the same x, and the two load caps flanked X1 east and west. Both side
approaches sealed, the north one shadowed. Every geometric gate passed. The
router's only remaining move was to leave the layer — XIN came out **10.82 mm
with 2 vias and 4.24 mm of it buried inside the INNER_1 ground plane** for a
5.74 mm straight-line hop. The user rejected it by eye.

Re-placing the cluster (X1 rot 180 below U1's pin row, R_XOUT and the two load
caps arranged so each pad is approached from a free corner) took all five legs
to **13.85 mm on one layer with zero vias**, against 17.23 mm and 4 vias.

**Read this as a diagnosis rule.** When a short net routes long, with vias, on
a board whose cut lines show 6× spare capacity, the question is not "why is the
router being lazy". It is **which pad could not be reached, and from where** —
and the answer is often a geometry nobody checked, because it lives inside a
single part. `.claude/scripts/xtalcheck.py` is the worked check; the general
form (classify every footprint's interior gap against the ladder at
`pcbmetrics measure` time, and flag the sealed ones as approach constraints)
is not built yet.

### 1.5 The obstacle set is three different sets, and picking the wrong one fabricates a blockage

Three obstacle sets serve three purposes. Substituting one for another produces
a confident, *false* `BLOCKED` — the failure mode is never a missed collision,
always an invented one, which is why it survives review: it looks conservative.

| set | keeps out | never use it for |
|---|---|---|
| **courtyard** — copper ∪ body, + IPC margin | other **components**; assembly and rework access | copper. The 0.25 mm/side is a pick-and-place allowance, not a routing rule |
| **pads + clearance** | other **copper** | components |
| **body** — the measured layer-48 ring | copper, but *only* where the package is conductive or lidded (a crystal can, a shielded module) | anything, without first excluding the endpoints' own owner |

Three ways to get it wrong, all three committed inside one verifier in one hour:

1. **Courtyard as a copper obstacle.** Inflates every obstacle by 0.25 mm per
   side and blocks legs that clear.
2. **A body used as an obstacle covers its own pads.** Every route *terminating*
   on a crystal pad was rejected as "under the crystal". An obstacle set must
   exclude the owner of both endpoints.
3. **Clearance double-counted.** Buffer the segment by `w/2 + c` **or** the
   obstacle by `c` — never both. Both together demand 0.417 mm where the rule
   asks 0.265 and report BLOCKED on a provably clear leg. `routability.py`
   already carries this exact warning in its escape check, and it was
   reproduced anyway the same day.

### 1.6 Geometry is only half of placement

Everything in Part 1 above is geometric. Four classes of placement error are
invisible to every geometric gate, and each one bit on a real board:
**courtyard excess is per component FAMILY** (our flat 0.25 mm is IPC-7351B
Level B and correct — but grid arrays want rework access), **thermal**
(a linear LDO is a heater by definition), **magnetic** (a magnetometer
measures current loops, not components), and **Z-height** (a stacked board
has a third dimension no 2D gate sees). Plus fiducials.

Read **`knowledge/placement-dfm-and-environment.md`** before finalising any
placement. It carries the measured stratos2 numbers for each, and the ranked
list of what to build next.

### 1.7 Passive banks: tidiness is a routing property, and it has a rank order [verified 2026-08-24]

A reviewer's first judgement of a board is whether the passives look
*organised*, and the industry literature agrees for reasons that are not
aesthetic: uniform orientation speeds pick-and-place, hand-rework and optical
inspection, and rows/columns give the router parallel channels instead of a
maze (Sierra Circuits, EMA, Cadence — all say the same thing in the same
words). So "make it neat" is a real engineering instruction. The failure mode
is applying it as a *global* rule, because three of its clauses conflict with
physics, and each conflict has a fixed winner.

**The bank pattern**, when nothing overrides it:

1. One **row or column per group**, all parts on a common line.
2. **Long axis uniform** within the bank.
3. **Return terminal outboard** — GND (or the rail, for a series element) on
   the far side from the IC, all at a common offset, so **one row of vias
   serves the whole bank**. This is the clause that pays: for decoupling the
   metric is *mounting inductance*, not distance, so a shared via line beats a
   millimetre of proximity.
4. **Series chains in signal order**, with the high-impedance node short.

**The four overrides, in rank order.** Each of these was a live decision on
stratos2, not a hypothetical:

| Override | Beats | Because |
|---|---|---|
| Decoupling distance | bank alignment | U7's C_TMP/C_ZS1 sit 1.48 and 1.83 mm from pin 5; no line contains both without pushing one to 2.7 mm. **Left unaligned on purpose.** |
| Decoupling proximity | graded part-to-part spacing | Sierra wants 50–120 mil chip-to-QFP; 9 stratos2 pairs sit at 22–41 mil and every one is the IC's **own** decap. Own-support crowding is a property to state, not a defect — so the audit lists own vs foreign **separately**, and only foreign pairs are findings. |
| Radial escape | orientation uniformity | Around a fine-pitch hub the right orientation is long-axis-away-from-the-die, which on a square package **necessarily uses both axes**. U1's 26-part ring is exempt and must be declared (`passalign --radial U1`), or the audit reports the correct answer as a 50/50 failure. |
| Fine-pitch escape room | bank position | The one case where spacing *wins*: R_T1/R_T2 sat 31 mil from U3 (LGA-16, 0.5 mm pitch) and are **DNP terminators**, so moving them costs nothing and buys U3 its escape ring. Cheap to fix ⇒ fix it. |

**The chain rule that is worth more than all the tidiness.** In an RC filter
feeding a high-impedance input, the node *between* R and C is the one that
must be short — it is high-impedance and shunted only at its far end. The
source side is what tolerates length, because the filter is downstream of it
and exists precisely to clean it up. stratos2's U9 had two of three thermistor
channels built backwards, with the series R stranded 8.4 and 10.6 mm from its
shunt cap; rebuilding each channel as a compact chain at its own ADC pin cut
the filtered nodes by **10 / 50 / 67 %**. The cost lands on `TEMP3_SNS`
(6.7 → 20.5 mm) and that is the correct trade, not a regression.

**A structural constraint is not a placement error.** U9's ADC pins 4/5 face
east and 6/7 face west while all three thermistor connectors are east, so
exactly one channel must cross the part. No placement fixes that and no pin
reassignment helps (A0–A3 are interchangeable, but the count is 2 per side
either way). Say so and choose *which* channel crosses — pick the one whose
run is through empty board.

Tools: `passalign.py` audits, `rowlay.py` compiles a declarative spec,
`tryplace.py` evaluates it offline before anything is written. The spec lives
at `boards/<b>/passive-banks.json` and re-running it is a 0.0000 mm no-op,
which is what makes it a durable record instead of a one-shot.

### 1.8 The decoupling rule is per PIN, not per net — and six rules that follow [verified 2026-08-24]

Every gate in this repo asked *"is this cap near **any** pin of its IC on that
rail?"*. On a part where IOVDD, QSPI_IOVDD, USB_OTP_VDD, ADC_AVDD and VREG_VIN
all sit on one `+3V3` net, that question is **trivially satisfiable**: one cap
answered it for three separate datasheet rules at once while five of six caps
sat on the wrong side of the package. A datasheet never asks the per-net
question. It asks *"100nF close to **the ADC_AVDD pin**"*.

> **Assign caps to PINS, and get the pin's role from the datasheet's pin table.**

The consequences, each of which cost a real defect on stratos2:

1. **A pin's role is not the net it carries.** RP2350 pin 50 is `VREG_FB`; this
   board ties it to `+1V1`, and a net-based read called it a DVDD pin and
   reported *"the closest DVDD pin is undecoupled"* — a confident finding about
   a pin that wants no decap at all. Put the pin table in the rules file
   (`component-layout-rules.json` → `pin_map`) and refuse to infer.
2. **Assignment must be SOLVED, not declared.** Three west-edge caps all sat
   nearest one IOVDD pin while another had none: every cap read "close to a
   pin" and one pin was bare. An optimal assignment (Hungarian over
   live-pad-to-pin distance) fixed six caps at once. `decappull.py --auto`.
3. **Net compatibility is a HARD constraint in that assignment, not a cost.**
   Given a fallback of "any non-GND pad", the optimiser assigned a `+3V3` cap
   to a `+1V1` pin because the geometry was convenient. A cap cannot decouple a
   rail it is not connected to: that pairing is infeasible. Report an
   unservable pin; never force-fit one.
4. **A part awaiting reassignment must not obstruct another's move.** Two caps
   that need to SWAP each sit on the other's target, so treating a not-yet-moved
   assignee as a fixed obstacle deadlocks the permutation. Drop pending
   assignees from the obstacle set — then repair, and finally **revert** any
   move that still clashes. The input board was overlap-free, so the original
   position is always a legal fallback.
5. **Check exactly what you emit.** The solver verified `origin + offset` and
   the plan wrote `snap_to_grid(origin + offset)`. Where a part's origin was
   itself off-grid those differ by up to half a step — enough to turn an
   "all clear" run into two real courtyard overlaps. Any transform applied
   after the check voids the check.
6. **Where datasheet proximity and row alignment conflict, proximity wins.**
   Pulling each cap to its own pin dropped row conformance 62% → 47%, and only
   one of U1's four edges then admitted a common line at all — that line would
   have dragged caps 1.16 mm back off their pins. Along an edge the two are
   usually compatible (the pin sets the along-edge coordinate, the row sets the
   perpendicular one); when they are not, say so rather than trading a
   requirement for an appearance.

**What generalises past this part:** whenever a check keys on a net, count how
many distinct requirements that net carries. If more than one, the check cannot
separate them — and a check that cannot fail is not a check.

---

### 1.9 Re-floorplanning an already-good board [verified 2026-08-24]

The request was "put the MCU at the board centre and the peripherals around
it". The obvious move is to reach for `pcbfloor`, whose whole job is arranging
blocks. That was wrong, and the way it was wrong is worth keeping.

**A global re-floorplan is not automatically better than an incrementally-good
board.** stratos2 had been placed over several sessions, and every peripheral
block already sat next to the connector it serves — not because anything
enforced it, but because that is how each block was placed. `pcbfloor`'s
spectral seed plus silhouette packer discards all of that and rediscovers only
what its own objective can see:

| | incumbent | pcbfloor reseed | targeted move |
|---|---|---|---|
| HPWL | 1697 mm | 2055 mm (**+21%**) | 1681 mm (−1%) |
| rat's-nest MST | 1646 mm | 1892 mm (**+15%**) | −5.7% |
| MST crossings | 304 | 433 (**+42%**) | 293 (−4%) |
| interpenetrating nets | 336 | 479 (**+43%**) | — |

It put the GNSS bias-T 55 mm from the antenna connector it exists to hug, and
scattered three PT1000 filter chains into three corners while their connectors
sat in a row on one edge. Its report *printed* the connector affinity per block
and packed against it anyway.

So: **the right granularity for a change is the granularity of the request.**
Move the block that was asked for, plus whatever that displaces — here two of
thirty-five — and make the global tool prove it beats the incumbent before
adopting it. An incrementally-placed board carries a great deal of unstated,
correct structure, and a from-scratch packer cannot distinguish it from noise.

**The hub does not go at the geometric centre.** Sweeping U1's target across the
board and scoring each position found a broad optimum at **(3, 4) mm**, not
(0, 0) — offset toward the east edge, where six of the ten connectors live.
"Centre" was directionally right and literally wrong; the difference between the
assumption and the measurement was 12 crossings and 96 mm of wirelength, and the
sweep cost eleven evaluations.

**Orientation is an interface, not a free variable.** `pcbfloor` rotated the
`imu` block +90°. `U2` is the BMI088, whose sensing-axes mapping is verified
against the datasheet, **drawn on the silkscreen as arrows and X/Y letters**,
and consumed by flight software to turn counts into an attitude. Rotating the
part invalidates all three at once — and not one of them is a geometry defect,
so every geometric gate stayed green.

`placement-intent.json` could say keep-APART (`separations`) and keep-CLOSE
(`proximities`). It could not say *this rotation is fixed*. It now has a third
kind:

```json
"orientations": [
  {"id": "IMU-AXES-FIXED", "part": "U2", "rotation": 0, "layer": "TOP",
   "severity": "error", "why": "sensor +X = board -X ... drawn as silk arrows"}
]
```

checked by `placescore` against the live rotation mod 360, and verified both
ways: `ok` on the board as the user built it, `FAIL` on the output that turned
it. **Anything downstream of the board — silkscreen, firmware, a calibration
document — is a constraint surface no placement gate discovers on its own.**

**Three tool boundaries this run made concrete:**

* `pcblayout` has **no board outline**. It derives a satellite's position from
  the served pin's face, so an anchor near an edge gets its satellites placed
  *off the board* — U14 sits 7.5 mm from the north edge and four of its six
  satellites landed at y = 34.5–38.5 on a ±37.5 board. Re-check containment
  after every gather; `pcbopt --edge` pulls them back.
* `pcbopt` has **no notion of block membership**. It optimises per part, so it
  stranded a decoupling cap 30 mm from its IC and dragged a button's series
  resistor 33 mm off the button — while correctly reporting a cost improvement.
  Hold whole blocks (`--hold`) rather than trusting the objective.
* **A locked part absorbs every plan aimed at it, silently.** Eight candidate
  sensor placements scored with *identical* `U1 ↔ U2 8.794 mm²` because `U2`
  was still locked in that snapshot and both `pcbplace` and `tryplace` skip
  locked parts by contract. Nothing errored; the table had spread in it (from
  the other block) and looked like a working search. **Before trusting a sweep,
  assert the part you varied actually moved.**

**And the cheap half of the same session:** swapping ONE component's device is
genuinely surgical. `U6` went SOIC-8-208mil → SOP-8-150mil (courtyard 56.21 →
41.75 mm², −26%, and 2.08 mm narrower across the leads) by delete + create +
restore `uniqueId` on both documents. A full before/after diff of all 132
components showed **exactly one changed**, position held to 0.01 mil, all 18
locks intact, and all 8 pad nets carried across with **no schematic-to-PCB sync
at all**. The "a sync re-places every unlocked part and strips locks" hazard
belongs to a *redraw*, which renews every `uniqueId` — not to a targeted swap.

---

### 1.10 "Radial" is the SHAPE of a rule, not the rule [verified 2026-08-24]

Asked why one ring cap was not radial, and whether radial placement around a
hub IC is industry standard. Both halves are worth writing down, because the
honest answer is "mostly, and here is exactly where it stops being true".

**What is actually standard.** No IPC document says "place decoupling radially"
— IPC-2221/7351 cover land patterns, courtyards and clearance, not satellite
orientation. What every signal-integrity reference does say (Ott; Johnson &
Graham; Bogatin) is: **minimise the loop area of pin → cap → via → plane.**
Bogatin's measurements go further and show the *via placement and spacing*
dominate mounting inductance — more than the cap's package or its angle.

The practice that follows is: **live pad toward the served pin, return pad
outboard where its via drops.** On a quad package with pins on all four sides,
obeying that rule renders as a radial fan. So a designer who says "place them
radially" is describing a real practice — by its shape rather than its cause.
The shape is a consequence. Adopt the rule; let the shape follow when it can.

**Where the shape stops being right.**

* **Small radius.** A 0603 is 2.7 mm long and 1.4 mm wide. Pointing the long
  axis at the die needs ~0.65 mm more standoff than lying tangential. stratos2's
  `C_DV2` sat at radius 4.87 mm — the closest cap to the die — and **both**
  radial orientations pushed 0.34 mm² of body into U1's courtyard. It was
  tangential *because* it was closest, which is the opposite of a mistake.
* **Escape routing.** A radial cap occupies a channel pointing away from the
  package; on a fine-pitch part that is exactly where the escapes want to go.
  §1.7's rank order already puts escape above uniformity.
* **A real power plane.** When the power side is a plane rather than a routed
  trace, the trace length to the pin is not the dominant term and the via
  placement is. stratos2 has GND pours and **no power plane**, so its live-pad
  distance genuinely does dominate — which is why the measurement below moves
  the needle here and might not on a board with a +3V3 plane.

**The test that settles it, per part.** For each of the four rotations, search
the part's legal positions and record the *best reachable* live-pad-to-served-pin
distance. Then the question stops being aesthetic:

```
part      pin   now  now mm | best rot  best mm    gain
C_DV2      39   270   1.316 |        0    1.260  +0.057   tangential -> RADIAL
C_QIO      54    90   1.346 |       90    1.351  -0.005   already best
C_IO4      30   270   1.196 |      270    1.275  -0.079   already best
C_3V3B     54    90   5.450 |       90    2.943  +2.507   already best ROTATION
```

**What that measured on this board: 13 of 15 ring caps were already at their
best rotation**, and rotating them changed the pin distance by ±0.08 mm —
noise against a 0402's own ~0.5 nH ESL. Making `C_DV2` radial bought **57 µm**.
Real, free, worth taking for consistency — and nowhere near the headline.

**The headline was position at the SAME rotation.** Four caps were 0.8–2.5 mm
further from their pin than they needed to be: `C_3V3B` 5.45 → 2.94, `C_IO1`
2.49 → 1.29, `C_DV3` 4.99 → 3.84, `C_IO5` 2.23 → 1.44. Total 5.76 mm recovered,
**100× the rotation question**. A question about orientation surfaced a
placement defect; the orientation itself was nearly irrelevant.

**Sequential, not batched.** `C_IO5`'s gain read **+0.008 mm** against the
original board and **+0.790 mm** once `C_3V3B` had vacated the pocket it was
blocking. An audit computed against one snapshot understates by two orders of
magnitude on exactly the parts that matter. Worst offender first, re-evaluate
the obstacle field after every accept — the same discipline `decappull.py`
already encodes.

**And the trade, made visible.** Two caps came out *less* radial than they
started: `C_IO1` 19.9° → 28.4° and `C_DV3` 38° → 69.5°, in exchange for 1.20 and
1.15 mm of pin distance. That is the shape yielding to the rule, which is the
correct direction. A ring audit that scored only "how radial does this look"
would have called both a regression.

---

### 1.11 Escape clearance, and the obstacle classes a placer forgets [verified 2026-08-24]

Three findings from one review pass, all of them things a human eye caught
before any gate did.

**1. "Clearance around each IC of 1–1.5× the wire" is a real rule, and nothing
here was checking it.** Three gates sit next to this question and none answers
it:

| gate | question it answers | why it is not this one |
|---|---|---|
| `placescore` | do courtyards overlap? | a courtyard is an **assembly** keep-out carrying the IPC margin; a trace is perfectly happy inside it |
| `routability` | is the open perimeter long enough for all this part's nets? | an **aggregate** — a part passes at 64% open with one pin walled in |
| `viaspace` | how wide is the gap between this **pair**, and can a via drop? | pairwise and via-centric, not per-IC |

So `escapecheck.py`: per IC, the copper-to-copper gap to every neighbour,
expressed in traces. `trace_min = w + 2·track_pad` (stratos2: 0.203 + 0.304 =
**0.507 mm**) is one trace; **1.5× = 0.761 mm** is the comfortable ring. Measured
on **pad copper, not courtyards** — what stops a trace is copper. stratos2
measures **0 sealed, 23 tight**: the 1× floor holds everywhere.

**2. A gap to a part that SHARES a net is a HUG, not a seal.** The first version
of the gate reported U1 with three sealed sectors — `L_VREG` 0.211 mm, `C_VIN`
0.480, `C_IO4` 0.486. All three are **required**: L_VREG is that close because
BUCK-SWITCH-NODE demands it, and closing the gap is the entire point of a
decoupling cap. Only a gap a *foreign* net must cross can be sealed. This is the
same lesson `viaspace` already encodes as its demand qualifier — a narrow gap is
a defect only where something has to get through it — and it had to be
rediscovered because the new gate was written without it.

**3. A FILL has no auto-clearance, and no placement gate can see one.** Every
gate in this pipeline reasons about *components*. A `Fill` is not a `Pour`:

* a **pour** clears around foreign copper automatically — a part landing on one
  is untidy, not shorted;
* a **fill** is unconditional copper with no clearance, which is precisely why a
  heat spreader has to be a Fill (see the `coppergen.py` note on clamped pour
  priority). **A foreign-net pad on a Fill is a short.**

A placement pass moved `C_VSYS` (GND) onto U14's 5.5 × 5.5 mm BENCH_3V3 spreader:
**0.41 mm² of direct GND-to-BENCH_3V3 short**, with placescore, routability,
viaspace and dsrules all green. Now gated by `fillcheck.py`; run it after any
placement change on a board with fills, and before any Gerber export.

**The generalisation, and it is the important one:** *a position search is only
as good as its obstacle set.* Writing one to re-place `C_VSYS` produced two
confidently illegal answers in a row — the first parked it past the board edge
(no outline in the obstacle set), the second shorted it to the spreader (no
fills). Both runs printed a clean "best position". The obstacle set for this
board is **four** classes — courtyards, mounting-hole keep-outs, copper fills,
and the outline — and each omission fails silently.

**And the placement lesson underneath the whole review:** the parts the eye picks
out as "randomly placed" usually are. `C_FLS` sat 4.24 mm from the flash pin it
decouples, 7 mm north of U6, because it was carried along by a rigid block move
that preserved a defect it inherited. Auditing every satellite against the pin
`pcbplan.json` already says it serves turns "does this look arbitrary?" into a
sorted list — which is the whole reason the plan records `serves` rather than
coordinates.

---

### 1.12 Four rules read off a human placement, and what each one cost to miss [verified 2026-08-24]

The user hand-placed the ring around U1 (RP2350A, QFN-60, 0.4 mm pitch) after a
machine pass, and asked what could be learned from it. `learnplace.py` reads a
before/after snapshot pair back as measurements rather than impressions. Four
rules came out. **Every one was invisible to every gate in this repo**, and two
of them cannot be produced by any per-part cost function at all.

**(a) The ring gap is a CHANNEL, and the unit is traces — not millimetres.**

| | median gap to U1 | in traces | sites admitting a 2nd trace |
|---|---|---|---|
| machine | 0.578 mm | 1.14 | 5 / 17 |
| hand | 0.859 mm | 1.69 | **11 / 17** |

The operation was a uniform radial push-out of **+0.254 mm = exactly 10 mil =
two 5-mil grid steps**, applied to 13 of 18 satellites (spread after: sd
0.107 mm — a held constant, not a scatter). One trace needs
`w + 2·track_pad` = 0.507 mm; **two need `2w + track_track + 2·track_pad` =
0.812 mm**. A ring at 1.1 traces is full the moment one escape uses it and
every subsequent pin pays a via. At 1.7 traces most of the ring takes a second
lane for free. `escapecheck.py` now reports RING CHANNEL capacity against
`trace_2` and, when the ring is mostly one-trace, prints the push-out in **grid
steps**. Run against the machine placement it independently recommends
`+9.2 mil = 2 steps` — the move the human made.

**(b) A part with BOTH ends on the hub needs a LATERAL lane, not a radial one.**

`L_VREG` carries `+1V1` and `VREG_LX`, both U1 nets. Its radial gap is 0.338 mm
— a hug, and correct, because that is the buck switch node. But `+1V1` still
has to get back to U1's DVDD pins and **cannot go through the hug**. It goes
round an END of the part. The hand placement leaves 100% clear space on `-y`
against 30% on `+y`: the lane is deliberate and asymmetric. `viaspace` could
never say this — it splits HUG/CHANNEL per *pair*; this is per *part*, about
one net's return path. `escapecheck.py` now names the part, the two nets, and
**which end is the lane**, so a later mover knows what not to close.

**(c) A series-element bank inherits the PIN ROW's pitch, at a constant standoff.**

|  | standoff to its own SD pin |
|---|---|
| machine | 2.142 / 2.457 / 2.69 mm |
| hand | **1.760 / 1.759 / 1.763 mm** (spread 4 µm) |

All three on a common x, all rot 180 — and their y spacing is *not* uniform
(2.03 / 3.05 / 9.58): it tracks J2's pin positions. Equal standoff means every
leg is the same straight hop.

**This is a structural gap, not a bad weight.** `pcblayout` minimises a
per-part cost containing distance-to-served-pin, and *a cost minimised
independently per part lands each part at its own minimum, which is a different
number for each one*. "Equal standoff" is a **constraint**; no reweighting of a
per-part minimiser produces a constant. The check lives in `servescheck.py`
(BANK STANDOFF); the fix belongs in `rowlay.py`'s declarative bank.

Two filters were needed before it stopped firing on correct work: the host must
have a real **pin row** (≥4 pads — else the "different pins" are the two ends of
a series chain), and the member must be an **in-line element with no GND pad**
(a decap's rule is the opposite one — get each cap to *its own* pin, which
`decappull.py` solves).

**(d) A declared matched set has to be CHECKED, not just fed to the solver.**

`netclasses.json` has carried `placement_groups` since 2026-08-23 — which parts
must move as one rigid body, and why. Exactly one thing read it: `pcbopt.py`, as
a solver input. **Nothing verified the result.** So the constraint bound one
tool and was invisible to every gate, and any other mover could break it
silently. `groupcheck.py` now checks the four separate claims in the block's own
`_geometry_rule` — same rotation, declared separation, perpendicular to travel,
corresponding pads level — and on first run found **two groups already come
apart** on a board where every other gate read green (`can_term` at 3.17 mm with
opposite rotations and 202 µm of pad skew against a declared 1.20 mm;
`usb_cc` at 5.00 mm against a declared 1.00 mm).

**The generalisation:** a declaration that constrains a solver but is never
verified on the finished artefact is a comment. Every `placement_groups`-style
block needs a reader on the *output* side, or it decays without a symptom.

#### What this says about the gates themselves

Two of the corrections above were not new physics — they were **gates reporting
a proxy in the language of the real question**:

- `xtalcheck` walked straight-and-L paths and printed the bare word `BLOCKED`.
  Its docstring said "straight-or-L"; its output did not. On the hand placement
  it called XOUT dead while a 1.099 mm channel (2.17 traces) sat open beside the
  crystal — the path needs one jog, so it is 3 segments, so neither shape found
  it. It now falls through to `gridroute`'s clearance-exact A* with vias
  blocked, so **BLOCKED means unroutable**. XOUT routes in 5.55 mm on one layer.
- `escapecheck` measured pairwise copper gaps and its verdict read "every IC
  ring admits at least one trace", which I quoted as though it settled pin
  escape. It now states its scope in the output and, critically, **qualifies a
  seal by channel demand** (imported from `viaspace`, not re-derived): a seal
  with no net needing through is a guard boundary, not a defect. Without that it
  FAILed the board on `X1 ↔ C_IMU1`, which is correct work.

#### 1.12.1 Then check the DECLARATION before believing the failure [verified 2026-08-24]

Acting on §1.12's findings produced a second lesson immediately. Of the three
`placement_groups` failures, **only one was a board defect**:

| group | verdict | truth |
|---|---|---|
| `can_term` | 4 claims failing | mis-typed. It is a **split terminator** (two Rs in series ACROSS the pair, mid-node tapped: CANH–R_T1–MID–R_T2–CANL), not one element per leg. The 0-vs-180 rotation the gate called a defect is exactly what puts the shared `CAN_TERM_MID` pads inward, which is what makes the chain work. |
| `usb_cc` | separation 5.00 vs 1.00 | **unsatisfiable spec.** J6's A5 and B5 sit 3.000 mm apart on opposite sides of the connector — that separation is what makes USB-C reversible — so each pulldown belongs at its own pin. They cannot meet in the middle either: U13 occupies x[−0.62, 1.81] between them. |
| `can_term` collinearity | 423 µm off | **real.** The two halves were asymmetric and the C_T tap sat 1.06 mm closer to R_T2. Fixed. |

So: `kind` is load-bearing, `separation_mm` must be **derived** for a
per-pin-pair group rather than declared, and a gate that applies one geometry
to every group will confidently blame the board for its own spec.

The same shape appeared in the intent file. `proximities` resolved by NET, and
`+3V3` is on six RP2350 pins — so `BUCK-HOTLOOP-CIN` read **1.62 mm "ok"**
while `dsrules`, resolving pin 49 `VREG_VIN` from the datasheet `pin_map`, read
**2.35 mm FAIL on the same capacitor**. Two gates, one board, opposite verdicts,
and the looser one printed as though it were the requirement. `proximities` now
takes a `pin`, and the report prints `from pin 49` or `on +3V3 (ANY pin)` so
they cannot silently disagree again. This is [[a-pin-role-is-not-its-net]] one
level up: not "which pin is this?" but "how many pins does my check accept?".

**And one process note worth more than any of it.** The courtyard-level printer
in §1.12 shadowed `d = rep["domain"]` with a loop variable, so every placescore
run raised `KeyError('decoupling')` before printing DOMAIN. It survived several
runs because **I verified it through a `grep` that filtered the traceback out** —
the filter removed exactly the evidence the change needed to be judged against.
Verify a change with an unfiltered run at least once.

**Rule: a gate's output must carry what the gate cannot see, every time it
prints — not in the docstring.** And a threshold must carry its provenance:
`placescore` printed a bare `0.25 mm` courtyard margin as if it were a fab
limit. It is one of three IPC-7351B density levels, and on this board all 11
"hard violations" at Level B clear at Level C. It now names the level and shows
what a tighter one clears, so the reader can tell a real collision from a margin
graze.

---

## Part 2 — The plan schema (coordinate-free)

`boards/<board>/pcbplan.json`. The LLM authors this; it never authors x/y except
inside `anchors` (mechanically dictated) and `nudge` (an absorbed human decision).

```jsonc
{
  "board": "n600-fan-controller",
  "doc": {"uuid": "..."},                    // binding, per board.json
  "package": {                                // = pcb-layout-methodology.md §8
    "outline": {"polygon_mm": [[0,0],[80,0],[80,60],[0,60]]},
    "mounting_holes": [{"at": [3.5,3.5], "drill": 3.2,
                        "copper_keepout_mm": 1.0, "part_keepout_mm": 4.0}],
    "height_zones": [{"polygon_mm": [[60,0],[80,0],[80,20],[60,20]],
                      "max_mm": 4.0, "side": "TOP"}],
    "board_params": {"layers": 4, "copper_oz": 1, "density": "IPC-7351-B"}
  },

  "anchors": [                                // P3 — coordinates ALLOWED here only
    {"designator": "J1", "edge": "left", "at_mm": 30, "rotation": 90,
     "reason": "enclosure cutout", "lock": true}
  ],

  "zones": [                                  // functional partition, P4
    {"name": "power_in",  "role": "power",   "prefer": "edge:left"},
    {"name": "switcher",  "role": "switching","keepout_from": ["analog"]},
    {"name": "mcu",       "role": "digital",  "prefer": "center"},
    {"name": "analog",    "role": "analog",   "keepout_from": ["switcher"]}
  ],

  "blocks": [                                 // P4/P5 — the unit of floorplanning
    {"name": "buck_3v3", "zone": "switcher", "template": "buck-hot-loop",
     "anchor_part": "U2",
     "parts": ["U2","L1","C10","C11","C12","R5","R6"],
     "template_args": {"hot_loop": ["C10","U2","C11"], "fb": ["R5","R6"]}},

    {"name": "mcu_core", "zone": "mcu", "template": "central-ic",
     "anchor_part": "U1",
     "parts": ["U1","C1","C2","C3","Y1","C4","C5"],
     "template_args": {"decouple": {"C1":"U1.VDD1","C2":"U1.VDD2","C3":"U1.VDDA"},
                       "crystal": {"part":"Y1","pins":["U1.OSC_IN","U1.OSC_OUT"],
                                   "caps":["C4","C5"]}},
     "face": {"toward": "can_phy", "pins": ["U1.PA11","U1.PA12"]}}
  ],

  "intents": [                                // = pcb-layout-methodology.md §7.3
    {"type": "kelvin", "nets": {"p":"ISENSE_P","n":"ISENSE_N"}, "shunt": "R10"},
    {"type": "can", "nets": {"h":"CANH","l":"CANL"}, "terminate": "none"}
  ],

  "orientation": {                            // Part 3
    "uniform": [["R*","0603"], ["C*","0603"]],   // tie-break only
    "polarity_north": ["D*","U*"]                // pin1/cathode consistent direction
  },

  "absorbed": {                               // written by --absorb, never by hand
    "blocks": {"buck_3v3": {"at_mm": [42.0, 18.5], "rot": 0}},
    "parts":  {"C12": {"nudge_mm": [0.4, -0.9]}}
  }
}
```

Two schema rules carried over from the schematic side, both paid for:

- **Every declared flag must survive into the compiled artifact**, asserted by
  `pcbcheck.py` in both directions (fires on a real drop, silent when carried).
  `plan.json` accepting a key nothing reads is worse than rejecting it — it reads
  as handled (cross-cutting principle P5).
- **`absorbed` is machine-written and machine-verified.** A human editing it by
  hand breaks the fixed point in Part 6.

---

## Part 3 — Orientation: the semantics contract

The repo's own research digest ranks this **risk #1 — "orientation semantics,
not the optimizer"**. It is also the part most likely to pass every gate while
being wrong, because a mis-rotated part has legal geometry.

### 3.1 The measurement that must come first [unverified — run this before writing the packer]

Rotation is only safe once the transform is *measured*, not assumed. The
schematic side shipped a real defect from exactly this gap: mirror is x-negation
applied **before** rotation, only one module read the flag, and mirrored parts
routed 20–40 units wrong while every gate passed (memory:
`easyeda-mirror-is-x-negation-and-was-unread`). And `schsync` had to normalise a
rotation that reads back **mirrored** from what `create()` was given
(0→0, 90→270, 270→90) **[verified on the schematic side]**.

The experiment, per footprint class (chip / SOT / SOIC / QFP / QFN+pad / THT
connector / polarised electrolytic):

1. Place one instance, `rotation: 0`, TOP. Read `getAllPinsByPrimitiveId` →
   record absolute pad coords and the component origin.
2. `modify({rotation: 90})`, re-read. Repeat 180, 270.
3. `modify({layer: BOTTOM})`, repeat all four.
4. Fit the transform. Assert it is exactly
   `pad_abs = origin + R(rot) · M(side) · pad_offset` and record which of
   `M = diag(-1,1)` or `diag(1,-1)` EasyEDA actually uses, and whether it applies
   before or after `R`.
5. **Golden-file it.** Any later change to the metrics cache or the compiler
   re-runs this and diffs.

Until step 4 is done, no orientation code is trustworthy. The predicted answers
are: origin is the footprint's own origin (not the courtyard centre), Y is
negated relative to screen coords, and bottom-side mirrors in X — but *predicted*
is the point. Two other cache-level traps to settle in the same run: whether
`pcb_Primitive.getPrimitivesBBox` returns copper-only, copper+silk, or a real
courtyard layer; and that `getAllPinsByPrimitiveId` reports pad **hole** size 10×
too small — use `pcb_PrimitivePad.get()` for holes (memory:
`easyeda-pad-hole-accessor`) **[verified]**.

### 3.2 The decision order

Four rotations per part is exhaustive and cheap at board scale. What matters is
*which rule wins* when they disagree — the same lesson as the schematic solver's
weighted rules (Observation 34: rules that disagree need weights, not an order —
but hard constraints are not weighted at all, they filter).

| Priority | Rule | Kind | Source |
|---|---|---|---|
| 1 | Anchor rotation (connector faces its cutout, hole clearance) | **hard filter** | `package.anchors` |
| 2 | Datasheet template geometry (cap terminal toward the pin, inductor dot to SW, RSENSE across the bridge pins, crystal at OSC) | **hard filter** inside the macro | `datasheet-layout` skill, SOP §3–4 |
| 3 | Polarity/thermal side effects (electrolytic vent, exposed-pad orientation, tall part vs `height_zones`) | **hard filter** | `package.height_zones`, SOP §7 |
| 4 | Facing — IC rotated so each pin group faces its partner block; connector pin order matched to the block it feeds | **cost** | Part 4 |
| 5 | Uniform orientation for same-type discretes | **tie-break only** | DFM sources below |
| 6 | Residual: 4-rotation trial, lowest packing cost | **cost** | calculate-packing |

Rule 5 is the one to be careful with. Every DFM source says "place all similar
components in the same orientation" for pick-and-place speed, AOI, and wave-solder
shadowing. It is real, and it is also the rule most likely to fight rule 4 and
produce a longer, harder-to-route board. **Encode it as a tie-break with a cost
ceiling** — adopt the uniform rotation only when it costs less than a threshold
of the facing/packing objective — and report every part where uniformity was
overridden, so the ledger is visible rather than silent.

### 3.3 Facing, concretely

The single largest routability lever available before any optimiser: a big IC's
rotation determines which of its four faces each net escapes from. `face`
in the block schema declares intent —

```jsonc
"face": {"toward": "can_phy", "pins": ["U1.PA11","U1.PA12"]}
```

— and the compiler picks the rotation minimising, over all declared facings, the
angle between (that pin group's centroid − IC centre) and (target block centre −
IC centre). This is the rotational form of "ICs face their bus toward its
counterpart block" (`auto-design-philosophy.md` §2.1 stage 5) and it is what makes
the escape/fanout stage tractable: fanout proceeds outside-in, ring by ring, and
only works when each ring's nets already point the right way.

**A centroid has no order, so this rule is necessary and not sufficient — see §3.4.**

### 3.4 A bus is an ORDERED bundle at both ends [verified 2026-09-16, stratos2-comms]

§3.3 faces a pin GROUP at a target block by minimising an angle between two
centroids. A centroid cannot express order, so the rule is satisfied by a part
that is fully inverted against its counterpart. On `stratos2-comms-kicad` the
QSPI flash passed §3.3 and still crossed **12 of its 15 segment pairs**.

The RP2350's six QSPI signals all land on **one** edge — its north edge, pins
55..60 — and that edge is an ordered sequence in x: SS(60) 152.88, SD1(59)
153.27, SD2(58) 153.68, SD0(57) 154.08, SCLK(56) 154.48, SD3(55) 154.88. The
W25Q32 is a two-column USON-8, also an ordered sequence. Whether the bundle
tangles is decided **entirely by whether those two sequences run the same way**,
and at the as-built rotation they ran opposite: SD3, the easternmost target, sat
on the flash's WEST column; SS, the westernmost, on its EAST column.

**The procedure, which is the general one — not a QSPI one.**

1. **Find what actually decides the pose.** It is an interface, never a
   preference: the ordered pin sequence at the far end of a bus, a datasheet
   distance, a required copper area, an antenna edge, a silkscreened axis. Name
   it before touching a coordinate.
2. **Turn it into a number you can compute.** Crossings for a bundle; mm for a
   served distance; mm² and °C/W for a thermal pad; °C for a junction. A pose
   you can only argue about is a pose you cannot defend.
3. **Sweep the whole discrete space.** Four rotations × a translation grid is
   cheap. Do not stop at the first improvement.
4. **Say whether the best is a FLOOR or just a best-found.** Here 3 crossings is
   a floor — swept ±8 mm at 0.25 mm over all four rotations, nothing reaches 2 —
   and it is floor for a *structural* reason: a two-column package feeding a
   single-row edge forces the far column's signals across the near column's fan.
   Reporting "3" without that is an invitation to spend another day on it.
5. **Score the BLOCK, not the net.** The first pass optimised the bus alone and
   pushed the flash's own +3V3 decap from 1.51 to 3.06 mm. A pose that strands
   the anchor's satellites is not an improvement; re-seat them on each candidate
   and include them in the objective.
6. **Price every candidate in the SCARCE resource, not the obvious one.** Wire
   length is cheap and plentiful. Escape room on a fine-pitch part is not: the
   shortest pose cut the bus 37.0 → 19.1 mm by closing U1's fan-out gap from
   3.20 mm to 0.20 mm, on a QFN-60 at 0.40 mm pitch that already refuses 7 of
   its 51 pins. The same shape appeared in the same session's bench-power
   placement, where the currency was the contiguous free rectangle the unplaced
   GSM group still needs, and the winning move spent a mounting-hole keep-out —
   dead for parts, live for copper — instead.
7. **Baseline the constraint on what is TRUE today, not on the nominal rule.**
   `pcbcompose.FINE_CORRIDOR` wants 2.8 mm between two fine-pitch parts. Before
   using that number, measure the as-built gap: if it is already tighter, the
   honest constraint is "no worse than today", and if it is already looser,
   silently relaxing to the nominal gives away real margin.
8. **Take the strictly-dominant option; hand the TRADE to the owner.** If one
   candidate is better or equal in every measured column, apply it. If the
   better bus costs escape room, that is a judgement about the board's future,
   which belongs to the owner — present it with both numbers.
9. **Verify after the write from the RE-READ snapshot.** Pad coordinates there
   are absolute and need no transform of yours; a check computed from the poses
   you just produced is tautological (memory:
   `a-rot-field-delta-turns-the-pads-the-other-way`). Re-run the gate that owns
   the scarce resource too — here `fanout_k`, which confirmed escape unchanged
   at 44/7 and stubs 105 → 102.

**The counting itself.** Take one segment per bus member, pad to pad, source to
destination; count pairs that properly cross (`o(a,b,c) != o(a,b,d) and
o(c,d,a) != o(c,d,b)` on the orientation test). Crossings are *priced, not
vetoed* — on four layers each is a via pair — but on a fine-pitch escape ring
that via pair is exactly the resource rule 6 says is scarce, so the two rules
are the same rule seen twice.

**What this asks of the schema.** §3.3's `face` declares a target; it cannot yet
declare a SEQUENCE. Until it can, a bus block's order is checked by measurement
rather than declared, which makes it exactly the class of constraint
`orientation-is-an-interface-not-a-free-variable` warns about: one that lives
only in whoever last looked. A `face.order: ["QSPI_SS","QSPI_SD1",...]` naming
the far-end sequence, gated by the crossing count, is the fix.

---

## Part 4 — What "easy to route" means numerically

This is where the external research earns its place, and it changes the objective
the repo currently specifies.

### 4.1 The headline finding: separate nets, don't just shorten them [verified]

**NS-Place** (Cheng, Ho, Holtz — UCSD, arXiv 2210.14259) is the strongest
evidence available for small-board placement, and its result is a warning about
the obvious objective:

> placements produced by NS-place improve routed wirelength by up to **25%**,
> reduce the number of vias by up to **50%**, and reduce the number of DRVs by
> **79%** compared to manual *and* wirelength-minimal placements — over 14 real
> PCB designs and an open-source router.

The method, and why it fits a 50–150 part board:

- For a pair of nets `e, e′`, take the **convex hulls of their pins** and compute
  the **maximum-margin separating hyperplane** between them — literally the SVM
  problem, so an off-the-shelf solver recovers `(u, γ)` per pair.
- The net-separation regulariser `Ns` rewards placements where the two hulls sit
  in different half-spaces *with margin*. Gradients on pins average up to a
  per-component update.
- Total objective: `weighted-average wirelength + λ_D · density + λ_NS · Ns`.
- Flow: **Laplacian-eigenvector seed** (clique-collapse the hypergraph, take the
  first non-trivial eigenvectors as x/y — cheap, deterministic, ~20 lines with
  numpy) → alternating minimisation (solve for the separator, then step the
  components) → **MILP legalisation** with relative-position constraints inherited
  from the global stage.

The insight worth internalising, from their Fig. 2: **rectilinear density metrics
(RUDY and friends) are pessimistic; the margin between net convex hulls is the
better model of whether a router can get through.** The repo's current metric
suite (`auto-design-philosophy.md` §2.2) lists RUDY and net crossings but not
margin. Margin should be added as a first-class term — it is the term the paper
credits for the DRV collapse.

Practical adaptation here: the MILP legaliser is overkill at this scale — greedy
shove on a 0.5 mm grid suffices, as already decided. Keep the seed, keep the
margin term, drop the MILP. Restrict pair evaluation to nets whose bounding boxes
overlap; at ~100 nets that is a few hundred tiny SVMs, milliseconds.

### 4.2 The metric suite (extends `auto-design-philosophy.md` §2.2)

| Metric | Role | Target |
|---|---|---|
| Courtyard overlap area; parts outside outline; hole/edge clearance | **hard** | exactly 0 |
| Locked-anchor displacement | **hard** | exactly 0 |
| Template-macro internal deviation | **hard** | exactly 0 |
| Hot-loop polygon area (Cin+→FET→Cin− pin cycle, mm²) | **hard-ish** | minimise, report absolute |
| Decoupler → its power pin distance | **hard-ish** | ≤1–2 mm ideal, <3–5 mm accept |
| **Net-separation margin (NS-Place)** | **cost — new** | maximise |
| RUDY max-cell congestion | cost | no hot cells |
| Net crossings (MST segment pairs, different nets) | cost | minimise |
| HPWL / rat's-nest MST length | cost, **never alone** | minimise |
| Block cohesion; inter-block bbox overlap | cost | small / 0 |
| **Freerouting completion %, via count, trace length** | **oracle** | see 4.3 |

### 4.3 The oracle — close the place→route→score loop [verified mechanics]

Freerouting ≥2.1 emits a per-job **score JSON** (completion %, total trace length,
via count) and runs headless from the CLI. At this board scale a route pass is
seconds, so **rank 3–5 placement candidates by actually routing them**. This is
the one signal that cannot be argued with, and it is the correct answer to the
user's framing: the pipeline's success criterion is not a pretty picture, it is a
higher completion percentage and fewer vias on a real router.

Sequence: `place.json` → Specctra DSN (EasyEDA exports it natively) → headless
Freerouting → score JSON → feed back as the P7 ranking term. Note the trap
already recorded: the official EasyEDA Freerouting extension **clears all
unlocked traces/vias each run**, so lock deliberate routes first.

### 4.4 What NOT to build

Settled in `auto-placement-research.md`, restated so it is not re-litigated: no
RL (data/compute/generalisation all wrong-sized), no analytical/GPU placer
(built for 10⁵+ cells), no MILP legaliser (greedy shove suffices), and **never
have the model emit coordinates directly** (OmniLayout).

---

## Part 5 — The gates

Mirroring the schematic side's four, because each one there was earned by a
defect that reached the board.

| Gate | Mirrors | Asks | Runs |
|---|---|---|---|
| `pcbplan.py` | `schplan.py` | Is this plan structurally valid, and does it match the open document? | before every apply, automatically |
| `pcbcheck.py` | `schcheck.py` | Do all boards' compiled placements still satisfy every invariant? | after any solver edit, offline, no bridge |
| `placescore.py` | *(new — no schematic analogue)* | How good is it, numerically? | P7, and as regression on every board |
| `pcbreview.py` | `schreview.py` | How good is it, to a human looking at it? | P8, drive to 0 before applying |
| `pcb_Drc.check` + audits | `schlint.py` | Is the *result on the board* legal? | after apply |

Three rules for `pcbreview.py`, all imported from schreview's calibration
history rather than rediscovered:

1. **Calibrate every rule against work that is drawn correctly**, not only against
   the defect that motivated it. A checker that fires on good work gets ignored
   (Observation 32, memory `verify-a-new-rule-against-correct-work-not-just-the-defect`).
2. **Every finding must name the plan knob that fixes it.** If no knob can change
   the state, the rule is scoring the solver and is permanent noise (Observation 39).
3. **If every reachable fix for a finding creates a strictly worse defect, the
   finding is a calibration bug** — record the failed-fix evidence (Observation 40).

And one staleness rule, from Observation 41: `place.json` is coupled to the
solver version that produced it. `pcbreview`/`placescore` must **warn when
`place.json` is older than `pcblayout.py`** — otherwise a review reports on the
past, which already happened once on the schematic side (score 37 on a stale IR
vs 16 on the recompiled plan).

---

## Part 6 — The co-editing loop (the part that decides whether this survives contact)

The user drags parts in EasyEDA. That is not a problem to prevent; it is the
primary input channel. The schematic side's whole `schwatch`/`--absorb` apparatus
exists because the first version of that pipeline destroyed hand edits.

- `pcbplace.py --dump` already reads current placements as a plan **[verified,
  exists]**. That is the read half.
- Missing: `pcblayout.py --absorb <pcb-live.json>`, writing `absorbed.blocks[].at_mm`
  (a floorplan decision — human, not derivable) and `absorbed.parts[].nudge_mm`
  (a deliberate deviation from a template).
- **One absorb pass is only an estimate.** A nudge changes its block's bbox, and
  the block origin was measured against the pre-nudge bbox, so recording a nudge
  moves the frame it was measured against. The schematic side landed 32/93 parts
  off and re-running never converged — it needs `refine_nudges()` as a **fixed
  point**, printing `exact: N/N` and exiting non-zero if any part still deviates
  (memory: `absorb-must-verify-against-the-shipped-plan`).
- **Compare with a tolerance, not float equality** — the same fixed point failed
  to converge over 2.3e-13 residuals a grid-snapped solver could never clear
  (memory: `convergence-check-must-not-outresolve-the-correction`).
- **Absorbing is not the end.** The watcher diffs against a baseline, and
  absorbing never moves the document, so the "N local edits" banner persists
  forever unless a rebaseline follows the `exact: N/N` gate (memory:
  `absorb-must-also-rebaseline`).
- **Nothing may mirror the wrong document into a board.** `place.json` carries
  `doc.uuid`; `pcbplan.py` refuses on mismatch. This is the one error class that
  costs another board's work (`edacheck.py`'s board-identity check).

---

## Part 7 — Build order (historical: steps 1–8 are BUILT)

This was the order to *write the tooling* in. Most of it now exists — see the
script registry in CLAUDE.md. **For how to actually run a placement session,
read Part 8.**

Each step is independently useful and independently verifiable. Steps 1–2 are
prerequisites for everything; do not reorder them.

1. **`pcbmetrics.py`** — the rotation/mirror experiment in §3.1, then the
   footprint-metrics cache. Golden files per footprint class. *Nothing else is
   trustworthy until this lands.*
2. **`placescore.py`** — the §4.2 suite over live geometry. It is the regression
   harness for every later step, and it is useful immediately: run it on the two
   existing boards and on any imported board to rank what already exists. Build
   the metrics harness at stage 1, not last.
3. **`pcbplan.py`** — validator + classifier. Gates `pcbplace --apply`.
4. **`pcblayout.py` P3+P5 only** — anchors and datasheet template macros, emitting
   `place.json` that `pcbplace.py` already executes. This alone covers the highest-
   value clusters (buck hot loop, decoupling, crystal, RSENSE, TVS order) and needs
   no optimiser at all. It is also atopile's "stamp a placed block template"
   pattern, which the research digest flags as the thing to do *before* the general
   solver.
5. **`pcbreview.py` + preview `/place` tab** — look at it offline.
6. **`pcblayout.py` P4** — block floorplan: Laplacian seed → SA over block rects,
   connectors hard-restricted to their edge (restriction, not penalty).
7. **`pcblayout.py` P6** — in-block packing: port calculate-packing's loop
   (inflated-AABB outline, probe the boundary, 4-rotation trial,
   shortest-connection-along-outline scoring, largest-to-smallest order).
8. **Net-separation margin term** in `placescore.py`, then as a refinement
   gradient. Measure the before/after on a real board — the paper's numbers are
   the hypothesis, not the result.
9. **DSN → Freerouting → score loop** — the oracle, and the answer to "is any of
   this actually working?".
10. **`--absorb` + `pcbcheck.py`** — as soon as a human has moved anything.

### Open questions that need a live session

- **`pcb_Document.importAutoLayoutJsonFile(File)`** exists and is BETA
  **[unverified]**. If it accepts a whole-board placement in one call, it is the
  PCB analogue of the schematic side's one-shot `setDocumentSource` write, which
  was worth a large rewrite there (incremental creates stall a sheet after ~30
  markers). Worth an early probe: what schema does it want? The alternative is N
  × `pcb_PrimitiveComponent.modify`, whose cost curve is unmeasured here and which
  the schematic side found grows with document size.
- **Where do unplaced parts land?** `pcb_Document.importChanges()` (Update PCB
  from Schematic) drops new footprints somewhere; `getPrimitivesInRegion` can find
  parts outside the outline, which is the natural definition of "not yet placed"
  and therefore the P0 work-list. Confirm the drop zone and whether it overlaps
  the board.
- **Does `modify({primitiveLock: true})` actually hold** against the autorouter
  and against Update-PCB-from-Schematic? Anchors depend on it.
- **Is `pcb_Primitive.getPrimitivesBBox` courtyard, copper, or copper+silk?**
  Decides whether the cache needs a separate courtyard derivation (footprint
  extents + IPC-7351 excess) rather than a single API read.

---

## Part 8 — The RUN order (annealed 2026-08-23 from a full session)

Part 7 says what to build. This says what to *do*, in the order the ordering
constraints actually bind. Every "why" below is a defect that happened.

### A. Before touching anything

1. **`edacheck.py`** — bridge → gateway → **board identity** → symbol cache →
   **footprint cache**. The board-identity check is the one that matters most; a
   healthy chain pointed at the wrong document is the error that costs another
   board's work.
2. **Geometry cache: `pcbmetrics.py measure --all` THEN `bodies`. Always both.**
   `measure` caches pads only; the layer-48 package body is a *separate* pass,
   and `outline_local()` = copper ∪ body. A body-less cache does not fail
   loudly — it reports `132 measured, 0 unknown / 0 courtyard overlaps` while
   every courtyard silently understates any overhanging package. Deleting the
   cache (the documented fix after any pad-geometry change) destroys the bodies
   too. edacheck now gates this; `placescore` counts copper-only parts as
   **UNMEASURED**, not passing.
3. **Read the SCHEMATIC before optimising the placement.** Not the netlist
   graph — the *topology*. On stratos2 one query ("does J1 carry +3V3?") proved
   the LDO is hot only on bench power, which set the severity of every thermal
   decision and killed a +19.94 mm relocation in favour of a +0.62 mm one. Two
   hours of geometry could not have found it.

### B. Constraints before solving

4. **Net-class widths first** (§1.0) — `netrules.py --install --apply`.
5. **Write `boards/<b>/placement-intent.json`** — heat sources, precision parts,
   RF chain, magnetic victims, rigid groups, and the things only a human can
   check. These are domain facts no geometric gate can derive, and left inline
   in a solver they get re-typed differently every session: the LDO search
   produced **two wrong answers** from ad-hoc keep-away sets before a right one.
   `placescore` reads this and `severity: error` counts as a HARD fail.
   **Narrow each rule to the parts that actually matter** — "min distance to any
   sensitive part" could never improve, because moving away from the barometer
   moved toward the GNSS module; naming the calibrated cluster gave
   3.47 → 24.4 mm for +0.62 mm.

### C. Solve and gate

6. `pcblayout` → `pcbplace --apply` → `pcbfloor` → `pcbplace --apply`, or
   `pcbopt --hold "<everything else>"` for a surgical fix on a hand-placed board.
   **Iterate against a SNAPSHOT, not the document** — `tryplace.py` applies a
   plan offline so every gate runs on the *proposed* board and a rejected idea
   costs nothing. `pcbplace --apply` was previously the only way to test a
   plan, which made six collision passes cost six writes, read-backs and pour
   rebuilds. Diff predicted-vs-live once after the real apply (0.0024 mm at
   pad level on a 34-part move); that diff is what proves the offline model
   still matches the app.
6b. **Passive banks, but ORDER THEM BY PRIORITY FIRST** (§1.7). Rows, uniform
   long axis, return pads outboard on a common via line. The trap is that a
   ring or a row treats every part on it as *equivalent*, and around a
   switching regulator they are not: the hot-loop input ceramic must be the
   closest part of all, ahead of every IOVDD decap. Rank the satellites before
   you lay the bank — a geometrically perfect uniform ring is the wrong answer
   whenever one member outranks the others. Compile from
   `boards/<b>/passive-banks.json` with `rowlay.py`; audit with `passalign.py`
   (declare radial hubs with `--radial`).
7. **Gate with all four, they are not redundant:**
   - `placescore` — courtyard overlap, **mounting-hole clash**, containment,
     edge, locked, decoupling, NS-Place margin, **INTENT**
   - `routability` — is the copper *wide enough* to fit (cut-line, escape)
   - `viaspace` — is there anywhere to *put* it (via area, fanout, blocked
     channels) §1.3
   - `pcb_Drc.check(false, true, true)` — the app's own opinion
   - **and, on any board with an oscillator, `xtalcheck`** — the four above all
     measure geometry *between* parts and none of them can see a part that is
     sealed against itself (§1.4). A crystal placement that passes all four can
     still force the router off the layer and into the ground plane.
8. **A suggested rotation is a hypothesis, not a result.** routability's ranking
   optimises one axis and cannot see the hard gates: `U13 rot 180` scored
   crossings 11→3 *and* shorter wire, then produced a 0.86 mm² overlap with a
   locked connector. Apply → re-score → keep or revert. Always.

### D. After the placement is final — and only then

9. **Fiducials** — 3, asymmetric (three corners of a *rectangle* is scalene;
   of a square is not), 1.0 mm copper / 2.0 mm mask, ≥5 mm from the edge, clear
   of the mounting holes, **LOCKED**. `MARK_POINT` cannot be set over the
   bridge; a netless dot with a mask opening is optically identical.
10. **Thermal copper** — spreaders and via arrays are anchored to components, so
    they must come after the last move. Use **Fills, not pours** (pour priority
    is clamped and a new pour cannot outrank GND), and **prove the polygon clear
    against every pad first** — a fill has no auto-clearance.
11. **`silkname.py --apply` after ANY move**, including step 10 if it moved
    anything.
12. **Rebuild the pours** — `(await pcb_PrimitivePour.get(id)).rebuildCopperRegion()`
    per pour, then read `getCopperRegion().pourFills` to confirm. The return
    value lies; the fill count is the truth.
13. **`pcb_Document.save()`**, then re-run step 7 and DRC. On an unrouted board
    the only DRC category should be **Connection Error** — anything else is a
    real defect.

### 8.5 A placement is a COMPOSITION, not a cost minimum [verified 2026-09-11, KiCad n600]

Two full runs of the minimiser pipeline (pcblayout -> pcbfloor with flow ranks -> pcbopt with
cohesion, rotation and routing feedback) produced legal, cheap-to-route placements that the user
rejected on sight, twice. The second one had 1 overlap, 114 crossings and a 90 x 95 mm outline,
and it still looked like a scatter: six FETs in three different arrangements, a bulk cap on the
far side of the bridges from the input, connectors on the far edge of an oversized envelope,
passives at random rotations. None of that is fixable by a weight, because none of what a
professional board is made of is a cost minimum:

| what the eye wants | why no per-part cost finds it |
|---|---|
| the power path as a straight bar (in -> filter -> protection -> bus -> bridges -> out) | a flow BIAS gives a gradient; a line is a constraint |
| identical circuits with identical geometry, in a column at one pitch | a re-solve per instance lands differently every time (Jones's "sore thumb") |
| small parts in rows, one orientation, pads on one axis | alignment is worth ~0 mm of wire; it is a template, not a term |
| connectors on the edges, the outline drawn round the content | a box fitted round a minimiser's result is whatever the result was |

`pcbcompose.py` builds the board the way a person does: rigid tiles (pcblayout's IC+satellites,
row templates for small-part blocks, repeated blocks stamped from one template), a power SPINE
laid along the top edge in flow order with same-signature neighbours as a column across the
flow, a control SHELF of aligned rows under it, W/E/S connectors on the edges, everything on the
grid. Electrical precedence survives: intra-tile geometry is pcblayout's (serves, faces, escape
corridors), tile rotation is chosen by rat's-nest cost plus board area, and the gates
(placescore, routability) run unchanged afterwards. Measured on n600 against the minimiser it
replaced: HPWL 743 vs 820 mm, MST crossings 56 vs 57 -- a lower routing cost, and a board that
reads as designed. `tidyscore.py` holds the by-eye judgement as numbers (rows 100 %, orientation
94 %, twins 0.0 mm, spine 0 reversals) so the engine cannot trade them away again.

Two traps found on the way. (a) A "rigid" whole-block rotation must use the board's own pad
transform: pcbfloor's fixed (cos, sin) matrix rotates member ORIGINS the opposite way from their
pads at 90/270 under KiCad's ydown_cw convention, so its blocks silently came apart -- the
matched look "lost by pcbopt" was partly lost by the rotation itself. (b) A power PART is one
with pad copper on a power net (>= 3 mm2), not one that touches power nets: the controller
senses three phase nets on 0.27 mm2 pads, and the auto plane heuristic calls a 32-pin bus a
plane; both put the wrong blocks on the spine until the definitions were fixed.

### 8.6 Reference-first placement: GATHER, then STAGE, then place [user's method, 2026-09-15, KiCad comms]

Two floorplan loops (`placeloop_k`, 16 iterations) each scored better than the last and each
looked wrong on sight: the MCU off centre, the flash 20 mm from its QSPI corner, satellites
overlapping. A block composed from a cost is right by accident; a block composed from its
datasheet figure and a fabricated board is right by construction. So the user set the order, and
it separates the two questions the loop had been answering at once: **is the block right** (a
property of the group, judged off the board) and **where does it go** (a property of the board).
Vision and measurement together, every step: the numbers said PASS while the picture was wrong.

**Step 1 -- gather references per block** (deliverable: `boards/<b>/block-references.md` +
`block-templates.json`)

1. For every block in `pcbplan.json` find three kinds of source: the vendor's own layout figure
   (datasheet page number recorded), a real board using the same part (Raspberry Pi's
   RPI-RP2350A-MINIMAL R4 for the RP2350, MIT, in `.tmp/ref/`), and the board this company
   already fabricated with the same LCSC parts (`stratos2-avionics-kicad`, `matched` slots).
2. **Read the figure by eye.** Render the PDF page with PyMuPDF (`fitz`, 100 dpi) to PNG and
   Read the PNG; the Read tool cannot open a PDF here (no pdftoppm). Render the reference
   board with `boardview_k` and crop to the block. Never reconstruct a figure from its text.
3. **Measure the same thing.** `kicadsnap` the reference board; tabulate every satellite as an
   offset from the anchor (chip at the origin, chip at rot 0, KiCad y-down) -- the RP2350 table
   in block-references.md is the shape: part, role, dx, dy, note. Record the rule the figure
   states next to the offsets that realise it.
4. Encode: `matched` (slot per satellite, measured off the fabricated board), `neighbours`
   (a whole block's anchor relative to another block's anchor: flash at (-6.95, -12.72), crystal
   at (0, 12.4), inductor at (2, -11), SIM socket at (0, 20) r90 ...), `rules` (the prose).
5. Traps: `kicadsnap --cache` REPLACES the shared footprint cache, so after snapshotting the
   reference board refresh the target board's cache before composing. A neighbour offset copied
   from a reference collides with OUR footprints when our ring is wider (FINE_CORRIDOR 2.8 mm
   puts the comms ring at 7.7 mm against the Pi's 6.5); measure after staging and adjust
   (vreg -10 -> -11, bulk (9.5, -13.5) -> (14, -11), can_term 9 -> 13, bench bank 9 -> 15.5).

**Step 2 -- stage every block OUTSIDE the board** (deliverable: the gallery render in
`outputs/<b>/<date>-block-gallery/`, judged by the user before any board placement)

1. `stageblocks_k.py --board <b>`: lab copy, rip-up, `pcblayout`, then
   `pcbcompose --stage --templates` lays every block as a rigid tile in rows E of the outline
   (from board E + 10 mm; bases sorted by dependants then size; `neighbours` placed at their
   offsets round their base), `pcbplace_k --apply`, **the overlap pass** (`overlapfix_k
   --apply`, the standing step after any placement write), render `--fit near --blocks`.
2. Judge each group two ways. By eye on the hub (`--blocks` frames and names every plan block
   so the picture says WHICH group a cluster is) and by measurement (`part_box` on a FRESH
   snapshot: `pcbplace_k` writes the board, not the snapshot, so run `kicadrun kicadboard.py`
   first or every number describes the previous pass). Overlap is judged on F.CrtYd only.
3. Read the overlap pass's output as the verdict: `moved` lines are fixed, `FLAG` lines are the
   only overlaps to report, each with its reason. Comms on 2026-09-15: 17 blocks, 0 tile
   overlaps, 5 satellites moved, 2 flags -- both locked x locked inside the user's N band
   (D6 x J4 by 0.21 mm, SW1 x SW2 by 0.14 mm), the user's to decide.
4. Engine defects this step exposed (each was invisible to the scorecard and obvious in the
   gallery): the shelf placed attached banks twice; the pipeline read the PREVIOUS run's
   composition when pcbcompose refused a plan; the composer skipped locked x locked tile pairs
   in silence; the block-frame renderer split a 51 mm header as two clusters. All fixed; the
   general lesson is §8.5's, a placement is judged on the WRITTEN board, by looking.

**Step 3 -- place, block by block, as the user directs.** 3a (done on comms 2026-09-15,
`anchorplace_k`): the blocks whose anchor the user fixed (heartbeat LED, USB-C, boot/reset
buttons, stack header) get their satellites composed round those anchors from the human
reference -- the avionics board's own slots where the anchor sits at the same coordinates, else
the human standoff on the served pad's own edge -- legalised by the cheapest move, then the TIDY pass
(`tidyrows_k`: nearly-aligned two-terminal parts onto one line, a nearly-even run onto one
pitch -- the user saw one resistor 0.3 mm off the header's row at a glance, and the rule is
now standing: what is placed is neat), then the overlap pass, a crop per block for the user. NOTHING ELSE moves onto the board in 3a: the MCU
was placed once without being asked and taken back out ("only do what I say"). 3b-i (comms 2026-09-15,
`masterblock_k --group mcu`): a MASTER block is composed outside the board, two-level as the
schematic's group is -- the core's ring, then each sub-block's anchor and satellites at slots
measured off the reference board by net function, interleaving as the reference does. The
fan-out corridor comes from `fanout_k`'s own constants (2.8 mm from pad tip to satellite copper
on comms) and is applied BEFORE legalisation: each side's slots pre-pushed rigidly, columns
re-pitched for our footprint sizes; exit channels come from the netlist (per side, the pins whose
nets leave the master; W 11, E 8, S 6 on comms) and are reserved as bands no sub-block may sit in,
with the crystal on XIN/XOUT reported as the one exception. The user judges the crop -- ring
radius vs the references, the crystal in the S channel -- before the master moves in.

**3b-i ends with an ESCAPE REVIEW, and it needs a control.** Two questions, asked separately:
does the block meet the datasheet (`dsrules --snapshot`), and can a wire LEAVE the part
(`fanout_k --via --staged --detail <REF>`). `--staged` exists because both gates inset to the
board outline and a staged master sits 100+ mm from it, so the honest-looking answer "0 pins
fanned out, 51 refused" was a fact about the gallery, not the block. The number only means
something next to a BARE part -- the same run with every other footprint removed: on the comms
RP2350, 29 of 51 pins reached another layer against a bare chip's 34, so the whole satellite ring
costs 5 and the other 17 are the 0.40 mm pitch. **That ceiling is arithmetic**: two 0.6/0.3 mm
vias need 0.752 mm of lateral room against a 0.40 mm pitch, so a two-row stagger at 0.80 mm is
all the room that exists and about half the pins is the most any placement can buy. Count only
the pins that must LEAVE -- a rail pin reaching its own decap, a QSPI bus reaching a flash 3 mm
away and XIN reaching its crystal do not need a layer change -- and check the top-layer channels
carry the rest (W 11 nets in 3.9 of 5.8 mm on comms). Where a satellite genuinely blocks a
travelling net, the slide that frees it is priced against the datasheet *and* against what the
overlap pass then does to its neighbours: sliding the QSPI decap 0.8 mm bought two via sites and
shortened its own rule distance, and was still reverted, because the overlap pass had to shove
the USB_OTP decap to 2.46 mm from the pin it serves (max 2.0).

3b-ii: the
remaining groups likewise, one at a time as the user names them; the gallery stays as the
reference each placed block is compared against.

Every step notes what it is doing to the live hub (`livehub.note`) so the user follows on the
panel as it happens; the PNGs under `outputs/` are the record, not the feedback.

### 8.7 Placing a board BLOCK BY BLOCK — the loop as actually run [user's method, 2026-09-16, KiCad comms]

§8.6 says gather, stage, then place. This is the loop that runs **once per block** inside that,
annealed off a full day of it on `stratos2-comms-kicad`: the bench regulator, the CAN turn, the
flash rotation, the LoRa antenna port and the 43-part GSM master. Every numbered step below exists
because skipping it cost something measurable that day.

#### Step 0 — know the POCKET, and name what bounds it

Before a block moves anywhere, two measurements, not one:

- **The largest free rectangle**, computed, not eyeballed (`biggest_rect` over the courtyard set
  plus the hole keep-outs). On comms this was 44.0 × 49.0 mm at x 101..145, y 115.5..164.5.
- **Which of its sides are real board EDGES.** This is a *separate* question and usually has a
  surprising answer. That rectangle had exactly ONE: the west. Its south was the J1 stack
  connector, its north the bench-power strip, its east the board interior. "Put the connector at
  the edge" cannot be honoured until you know which sides are edges.

And before moving anything *in order to free space*, **name the part that bounds the space**. The
owner's proposal to slide the LoRa east was sound reasoning from the picture and bought exactly
**zero**: swept 0 → 5.5 mm, the free rectangle stayed 44.0 × 49.0 at every offset, because U4's west
edge was already 3.91 mm clear of it and the real wall was **Q3 at x 144.59 and Q6 at x 144.65**.
A part that is not the constraint cannot be moved to relieve it. Print the binding parts by
designator; "something over there is in the way" is not a finding.

#### Step 1 — the ROTATION is decided by an interface, never chosen

Measure which SIDE of the anchor each interface sits on, then let the hardest constraint pick.
On the SIM800C, measured off the footprint at rot 0: **UART west, ANTENNA east, VBAT north, SIM
south** — four interfaces on four different sides. Every signal leaving the group went to U1, which
sits north-east of the pocket, and `TXS0108E-SHORT-TRACES` is error-level (the round trip must beat
the ~30 ns one-shot). That single rule forced **rot 180**, which then happened to put the antenna
on the west flank where the only board edge was, and gave the shortest RF run as a side effect.

**Record what the rotation COSTS.** Four interfaces on four sides means you cannot satisfy two
edge requests at once: at rot 180 the SIM pins face north, so the holder reaches the west edge only
by running its four signals west-then-north. That is the right trade — 3.25 MHz behind 51R + 22pF
is cheap, RF and UART length are not — but it is a trade, and it belongs in the record rather than
in the composer's silence. See §3.4 for the ordering half of the same idea.

#### Step 2 — compose OUTSIDE the board with the envelope as a HARD BOUND

Staging is §8.6's rule; this is the constraint that makes staging mean anything. A greedy
nearest-seat with no budget produced **35.71 × 70.31 mm** for a 44 × 49 pocket — locally correct at
every part, globally 21 mm wrong, because "nearest to the pin it serves" has no idea a budget
exists.

**And an anchor you place by hand must be REFUSED by the envelope, not merely reported against it.**
The first fix printed each anchor's fit and carried on; U6 at rot 90 measured 8.76 × 12.45 and ran
1.2 mm past the south edge, the fill pass packed round it, and the block reported "DOES NOT FIT"
with no indication that the cause was a coordinate the author had typed. Raise on it.

#### Step 3 — seat by requirement TIGHTNESS, not by block

This is the step that most changes the result, and it is not obvious. Seating block by block means
whichever block runs first takes the good real estate. Twice in one composition:

| seated | outcome |
|---|---|
| bulk bank **before** the regulator's dividers | the 0402s that belong ON U6's pins scattered to 14–28 mm |
| VBAT bulk **third** | the 100 µF tantalum — the part that holds the 2 A / 577 µs burst droop to 350 mV — landed **20.6 mm** from the VBAT pins |
| VBAT bulk **first** | the same capacitor at **6.77 mm** |

So order the whole composition by how tight the requirement is, across blocks:

1. error-level pin-level proximity (RF pi, VBAT bulk, decoupling at its own pin)
2. block-internal structure (series terminations, dividers on their IC's pins)
3. bulk that only has to be "close" — it is large, it is last, and it fills what is left

#### Step 4 — "no room" and "no such pin" are different failures

A seater that reports `NO LEGAL SEAT` for both teaches the reader the wrong thing. Three parts
failed to seat in the GSM block and the cause was not space at 57 % fill — it was three wrong net
names in the composer: C48 is on `VDD_EXT` not `+3V3`, C51 on `GSM_VRTC` not `VDD_EXT`, R12 on
`LDO_EN` not `GSM_PWR_EN`. The search dutifully swept the entire envelope and found nothing,
because no pose of C48 has a `+3V3` pad at all. **Check the part HAS a pad on the net before
searching, and say which failure it is.**

#### Step 5 — the standing write sequence, unchanged

`pcbplace_k --apply` → `tidyrows_k --apply` → `overlapfix_k --apply` → re-snapshot
(`kicadsnap … --cache`) → re-gate (`dsrules`, `placescore`, `fanout_k`).

#### Step 6 — verify from the RE-READ snapshot

Pad coordinates there are absolute and need no transform of yours. See §3.4 step 9 and the
`a-rot-field-delta-turns-the-pads-the-other-way` memory for what the tautological version of this
check costs.

#### Step 7 — report FLOORS, not bare numbers

A distance that cannot be improved is not a defect, and saying so is the difference between a
review that gets acted on and one that gets ignored. Both of this day's "too far" flags were floors
set by the anchor's own courtyard:

- **C33 → the Ra-01SH 3V3 pad, 3.00 mm**: the module courtyard reaches 2.09 mm past its own pad
  row, so nothing smaller is reachable from that side.
- **C25 → the AMS1117 output pin, 3.30 mm** against a computed floor of 3.06 mm.

Measure the floor (sweep the part over every legal pose and take the best) before calling a
distance a problem.

#### Step 8 — export the placement to git after every block

**Everything this pipeline produces is gitignored**: `boards/_lab-*/` (.gitignore:88),
`outputs/**`, `.tmp/`. Only the descriptions — `plan.json`, `pcbplan.json`,
`block-references.md` — are tracked. So a full day of placement decisions lived in exactly one
directory on one disk.

And that directory is one command from deletion. `autolayout_k.copy_board()` is

```python
if d.exists(): shutil.rmtree(d)
shutil.copytree(src_board_dir, d, ...)
```

and `placeloop_k` rmtrees it the same way. Either tool run **without `--apply`** deletes the lab
copy and rebuilds it from the tracked board. Write the placement out as a `.place.json` into the
tracked board directory after each block: designator → pose, re-appliable with `pcbplace_k` to
whichever revision the board settles on.

#### Step 9 — the artifact-hygiene check, before trusting either copy

Run this at the start of any session that resumes placement, because a lab copy is **not
necessarily a copy**:

| compare | what it catches |
|---|---|
| `plan.json` parts + LCSC codes vs `ir.json` | a plan edited after the last compile |
| lab board designators + **footprints** vs tracked board | a revision that was never propagated |
| `plan.json` `nets` vs its `blocks` | a part removed from one but not the other |

On comms this found the lab was a **revision ahead**: a USON-8 flash (`C32246052`) where the
tracked board had SOP-8 (`C5355146`), four 0402 caps where it had 0603, plus a part that existed in
neither the tracked board nor the sheet. Comparing designator lists alone would have missed the
footprint swap entirely, and the flash-rotation analysis done that day is meaningless on the SOP-8.

**And a plan edit is not a board change.** Removing a part from `plan.json` changed nothing the
live panel could show, because the panel renders the board. The chain has to run — and the plan
carries **nets** as well as **parts**, so `schlayout` refused with `unknown part 'J_LORAANT'` on
two nets until those entries were stripped and the freed pin returned to `nc_pins`.

#### A note on datasheet trust, earned the same day

- **A vendor datasheet can be a find-and-replace of another product's.** The Ra-01SH V1.1 carries
  the Ra-01S operating-frequency table (`410~525 MHz` for an 803–930 MHz part), the `SX1268/X`
  symbol in its own schematic, and a photo of a module silkscreened `Ra-01S`. Treat its *detail*
  numbers as suspect and corroborate anything load-bearing.
- **But a vendor drawing that marks its unfitted parts is evidence about what IS fitted.** The same
  schematic marks `C19 NC`, `C20 NC`, `L7 NC`, `R1 NC/10K` — and does *not* mark `U3 IPEX`. That is
  the manufacturer stating the connector is populated, and it settled a question the prose left open.
- **For what you will actually RECEIVE, the distributor's parametric attribute outranks the
  datasheet.** `Antenna Type: IPEX interface` on the LCSC/JLCPCB record is a statement about the
  stocked part; the datasheet describes a family.


### The rules that generalise off this board

- **A gap should be either tight or useful** (§1.3), and a narrow gap is only a
  defect where the rat's nest crosses it.
- **When a placement metric and a domain rule disagree, the domain rule wins and
  the metric becomes a constraint for the next stage** — seen three times
  (crystal channel, grid-array rework courtyard, decap vs HPWL). But
  **rejecting a complaint is not a verification**: dismissing a metric says
  only that *that metric* is not the judge, never that the placement is sound.
  Name the positive evidence and go get it. Getting this wrong is what let the
  crystal ship into a routing failure (§1.3 warning, §1.4).
- **Any obstacle class created outside the component list needs its own gate.**
  Mounting holes are standalone NPTH pads; a part over an M3 hole passed every
  check, and the candidate *search* shared the blind spot because it reused the
  gate's geometry. A verifier is only independent where its inputs differ.
- **The whole pipeline measures BETWEEN parts.** A footprint can be sealed
  against itself and score perfectly (§1.4). When a short net routes long with
  vias on a board with proven spare capacity, ask which *pad* was unreachable.
- **"Obstacle" is three different sets** — courtyard keeps out components, pads
  + clearance keep out copper, a measured body keeps out copper only where the
  package is conductive (§1.5). Substituting one for another invents blockages
  rather than missing collisions, which is why it reads as conservative and
  survives review.
- **Verify a default before "improving" it.** The flat 0.25 mm courtyard margin
  is exactly IPC-7351B Level B.

---

## Sources

**External, this pass:**
[NS-Place — Net Separation-Oriented PCB Placement via Margin Maximization (arXiv 2210.14259)](https://arxiv.org/pdf/2210.14259) ·
[Cypress: VLSI-Inspired PCB Placement with GPU Acceleration (ISPD'25)](https://www.csl.cornell.edu/~zhiruz/pdfs/cypress-ispd2025.pdf) ·
[tscircuit/calculate-packing](https://github.com/tscircuit/calculate-packing) ·
[Sierra Circuits — PCB component placement rules](https://www.protoexpress.com/kb/pcb-component-placement-rules/) ·
[JLCPCB — PCB component placement guide](https://jlcpcb.com/blog/pcb-component-placement-guide-2026) ·
[Cadence — Functional partitioning in PCB design](https://resources.pcb.cadence.com/blog/2021-functional-partitioning-in-pcb-design) ·
[JLCPCB — BGA escape routing strategies](https://jlcpcb.com/blog/effective-escape-routing-strategies) ·
[PCBway — BGA layout: placement, fanout, routing](https://www.pcbway.com/blog/PCB_Design_Layout/BGA_PCB_Layout_Guidelines_Placement_Fanout_and_Routing_b8eeabdd.html) ·
[Cadence — circuit routing methodologies](https://resources.pcb.cadence.com/blog/an-overview-of-circuit-routing-methodologies)

**Internal:** `auto-placement-research.md` (algorithm survey, SA/packing/
Freerouting verdicts, OmniLayout) · `auto-design-philosophy.md` Part 2 (stages,
metrics, thresholds) · `pcb-layout-methodology.md` (state machine, §7 rules-as-code,
§8 packaging schema) · `sop-placement-routing.md` (placement order, numbers, myth
ledger) · `skill-observations/log.md` Observations 32, 34, 39–41 ·
`skill-observations/cross-cutting-principles.md` P5, P6.
