# Board creation — the end-to-end co-pilot workflow

**USER DIRECTIVE, 2026-08-25, after taking stratos2-avionics rev B from schematic
to a DRC-clean 4-layer board.** This is the standing order of work for a board.
`pcb-layout-methodology.md` is the *how* of each layout stage; this is the *shape
of the whole job* and, above all, **who does which part and in what order**.

Every claim here was measured on that board. Where a number appears, it came out
of a tool in this repo, not out of practice folklore.

---

## 0. The governing principle: co-pilot, not autopilot

> **The agent works iteratively WITH the user. It does not automate the board.**

This is not modesty about tooling. It is what the evidence says. Across this
board every single one of the following passed every automated gate and was still
wrong, and in each case a human eye or a human decision is what caught it:

| what the gates said | what was actually true |
|---|---|
| "0 courtyard overlaps" | U10 sat **0.054 mm** from BT1's plastic — the margin was applied to copper but not to the package body |
| "all placements match the plan" | four parts at the right coordinates at the **wrong angle**; the plan said `rot`, the schema said `rotation`, and the reader shared the writer's parse |
| every geometric gate green | the IMU had been rotated 90°, invalidating a silkscreened, firmware-consumed axis mapping |
| every gate green | a GND pad sat on a `BENCH_3V3` heat-spreader Fill — a direct short, because no placement gate knows a Fill exists |
| "the placement is legal and routable" | the passives were, in the user's words, "randomly placed, no philosophy" |

A solver reaches a *legal* state fast and is blind to everything its score does
not contain. **The human pass is where new rules come from** — §1.12 of the
placement pipeline, the `rowlay` bank-standoff constraint, and the escape-ring
push-out rule were all recovered by measuring a placement the user did by hand.

So the division of labour is fixed:

```
  AGENT   proposes, measures, gates, and explains
   USER   decides, hand-places, hand-routes the critical, and approves
  AGENT   absorbs what the user did back into the plan as a RULE
```

**A human lock is a decision, not a hint.** Never re-solve over hand-tuned work.
And when a placement metric and a domain rule disagree, the domain rule wins and
the metric becomes a constraint for the next stage.

---

## 1. The stage map

```
  A. SCHEMATIC v1        plan.json -> schlayout -> schplan -> schgen -> schlint
  B. PLACEMENT           pcblayout -> pcbfloor -> pcbplace --apply -> placescore
       |                 KiCad (2026-09-15, pcb-placement-pipeline.md 8.6): REFERENCE-FIRST --
       |                 1 GATHER block-references.md  2 STAGE stageblocks_k (USER judges the
       |                 gallery)  3 PLACE placeloop_k; overlapfix_k after EVERY write
       |                 USER fine-tunes by hand
       +--> learnplace: read the hand pass back as measurable RULES
  C. FEEDBACK  <<<<<<<<  THE STAGE MOST BOARDS SKIP, AND THE ONE THAT PAYS
       |                 placement is now known -> CHANGE THE SCHEMATIC to suit it
       |                 netmove.py makes this surgical instead of a regenerate
  D. WIDTHS + RULES      netclasses.json -> netrules --install --apply --verify
  E. ROUTING             densest component FIRST, by hand -> autoroute -> finish by hand
  F. COPPER              GND pours all layers -> rebuild -> stitching vias -> orphan audit
  G. PRE-FAB REVIEW      MANDATORY once-over: every schematic + PCB gate (4b)
  H. SHIP                silkname -> mfgexport
```

Stages C and E are where this document differs from a naive pipeline, and they
are where the time actually went.

---

## 2. Stage C — placement feeds back into the schematic

**A pin assignment made before placement is a guess. Once the parts are down, it
is a measurable question.** Re-open it.

**Before proposing ANY pin move, run `pincap.py --board <b> --propose <FUNC>`** — it lists the free GPIOs that can
actually host that peripheral. A move to a pin that cannot is invisible to every
other gate and fails at first boot.

The agent's job at this stage is to *propose schematic changes that make routing
easier*, and to say what each one buys in millimetres.

### The two worked examples from this board

**Camera triggers — a pin on the wrong side of the package.**
`CAM1_TRIG` sat on GPIO9, physical pin 13, on U1's **west** edge. Everything it
connects to (Q2, the gate resistor, the connector) is 25–30 mm to the **east**.
The trace had to travel around the QFN through the densest part of the board.

```
  CAM1 on pin 13 (GPIO9, west)   26.7 mm  + a trip around the package
  CAM1 on pin 37 (GPIO25, east)  19.4 mm  direct
```

Better still, the user asked for both triggers **side by side** so they leave the
package as a pair. Moving `CAM2_TRIG` too — GPIO28 → GPIO24, pin 36 — put them on
adjacent pins with CAM1 as the *upper* pin feeding the *northern* FET, so the two
fan out without crossing. It also **freed GPIO28_ADC2**, taking the board from
zero spare ADC pins to two.

**QSPI_SS — the wrong element in the chain was near the MCU.**
`QSPI_SS` doubles as the BOOTSEL signal. Moving `R_BOOT` to the MCU end put the
static button signal on the long run instead of the chip select:

```
  QSPI_SS  39.74 mm / 2 vias   ->   10.55 mm / 0 vias
```

### The rule this generalises to

Before routing, for every net, ask: **is this net long because the board is hard,
or because the schematic put the pin in the wrong place?** Specifically —

1. **Which edge of the hub does the net's other end live on?** A signal whose
   partner is east and whose pin is west costs a trip around the package.
2. **Are nets that belong together on adjacent pins?** Pairs, buses and anything
   that should route as a group want contiguous pins on the correct edge.
3. **Is a series element on the wrong side of its chain?** Put the element that
   makes the long run *quiet* at the far end.
4. **What does the swap cost in capability?** Prefer spending a plain GPIO over
   an ADC-capable or peripheral-fixed one, and say so.

`pinswap.py` proposes remaps from measured geometry. **Measure before committing:
on this board a full MCU remap bought only 9 % of pin-to-target wirelength and
was correctly REJECTED** — U1 sits centre-board with signals radiating outward,
so there was nothing to win. A targeted two-net move was worth far more than a
global optimisation.

### Making the change cheap — `netmove.py`

This stage only happens if it is cheap. It was not: `schgen` WIPES, a plain
recompile moves ~30 parts, and pushing to the PCB needs Update-PCB-from-Schematic
which re-places every unlocked part off-board and strips locks. A two-character
pin change implied re-doing a placement, so nobody would ever do it.

`netmove.py` moves a net from one pin to another across **all four places the
assignment is recorded** — `plan.json` (by pin NAME, the source of truth),
`expected.json`, the live schematic stub, and the live PCB `PAD_NET` record.
Dry-run by default; verify after with `schlint expected.json --geom`.

```bash
python .claude/scripts/netmove.py --board <b> \
  --move "CAM1_TRIG:U1.GPIO9->U1.GPIO25" \
  --move "CAM2_TRIG:U1.GPIO28_ADC2->U1.GPIO24" --apply
```

**Leave stage C only when the schematic reflects the placement.** Then re-run the
schematic gates, because you have just changed the design.

---

## 3. Stage E — route densest-first, in three passes

> **Start at the densest component. Hand-route its critical nets. Then autoroute
> the remaining dense areas. Then hand-route whatever the autorouter missed.**

### Why density order, not net order

Routing resource is not uniform and it is consumed irreversibly. Measured on this
board *mid-route*, around U1 (a 0.4 mm-pitch QFN-60):

```
  free space for an 8 mil trace     board-wide     within 6 mm of U1
    Top                                73.8 %            11.0 %
    Bottom                             90.7 %            68.7 %
    Inner1                             91.2 %            75.7 %
    Inner2                             91.6 %            80.2 %
```

**Top was 89 % consumed at the MCU while the board overall was three-quarters
empty.** Vias clustered **12.3×** denser within 6 mm of U1, and **23 of 70 vias
sat directly inside the corridor of a still-pending connection**. This is what
"the autorouter struggles once it places a wire" actually is: whoever escapes the
package first takes the ring, and everyone later pays.

**The escape ring of the densest part is the scarcest resource on the board.
Spend it deliberately, first, by hand.** The board was never too dense — a
cut-line analysis showed 6× spare capacity. It was *tangled*.

### Pass 0 — the routing ladder (USER DIRECTIVE 2026-09-18)

Before any copper, rank **every** net from the most to the least critical from a
routing point of view and route in that order, tier by tier, hand and router
alike. `routeorder.py --board <b> --write` derives the ladder from
`netclasses.json` + `plan.json` + the placement snapshot and writes
`boards/<b>/routing-order.{json,md}`; `--check` is a blocking gate of stages D
and E (stale or incomplete ladder = no routing). The tiers:

| tier | what | method |
|---|---|---|
| 0 plane | the pour nets (GND) | poured at stage F, a via at every plane pad |
| 1 shape | `hand_route_first` — RF, burst-power polygons, switch node, its feedback, crystal, sense taps, terminations | by hand, LOCKED, before any router |
| 2 fine-pitch bus | multi-net buses on the finest-pitch part (QSPI flash, USB pair) | hand or one router pass per bus, escapes first |
| 3 rail | the remaining power classes, widest first | one router pass per class |
| 4 bus | sense nodes, then clocked buses (SPI, SIM, I2C), then the named classes (CAN, stack receivers), then UART/GPIO buses | one pass per bus |
| 5 control | single control lines | one pass, everything left |
| 6 leftover | dead single-pad nets | left visibly unrouted |
| last: test points | probe pads on any net (`Test-Point*`) | after everything above, on whatever layer is still free; never in a power pass (`powervias` skips them) -- USER, 2026-09-19 |

### Pass P — power distribution, between tier 1 and tier 2 (USER DIRECTIVE 2026-09-18/19)

**Power is not routed. It is poured, and then measured.** After the tier-1 shape
nets are hand-routed and locked, and *before* the router is given a single bus,
every power net becomes a poured region on one inner layer with a locked via at
each of its rail pins. The router then never sees a power net, and the outer
layers stay free for the buses that actually need them.

```bash
S=.claude/scripts; B=boards/<b>
#   0. author the INTENT: what each net carries, between which pads
$EDITOR $B/power-budget.json         # peak_A + A_rms + paths[{from,to,A,A_rms,why}]
#   1. author the regions, prove them on paper
$EDITOR $B/power-regions-<layer>.plan.json
python $S/regioncheck.py --board <b> --regions $B/power-regions-<layer>.plan.json \
       --vias $B/copper-<date>.json
#   2. vias FIRST -- SIZED TO THE CURRENT -- then the pours, then the only real rebuild
python $S/powervias.py --board <b> --regions $B/power-regions-<layer>.plan.json \
       --budget $B/power-budget.json --top-up --factor 2.0 --apply
python $S/coppergen.py $B/power-regions-<layer>.plan.json --apply
#   2b. draw the high-current terminals as TABS, not piles of stubs
python $S/padfield.py --board <b> --regions $B/power-regions-<layer>.plan.json \
       --budget $B/power-budget.json --all --factor 1.25 --apply
#      a via added after a pour is not bonded by it: recreate the pours it landed in
python $S/coppergen.py <those pours> --apply    # then copperrebuild.py again
python $S/copperrebuild.py                     # Tools > Copper Manager > Rebuild All,
#      through the DOM, ~15 s -- and CLOSES the dialog, which is modal over drawing:
#      left open it answers every attempt to draw a track with "You need to close the
#      copper manager before drawing" and the owner cannot route (2026-09-20).
#   3. MEASURE what was actually poured, then FINISH every power net
python $S/planecheck.py --board <b>
python $S/netconnect.py --board <b>     # which pads are still not joined, by name
#      ... link them: fine-pitch pins to their own decaps, any local power net
#      with no plane of its own (a USB VBUS input), test points LAST on whatever
#      layer is still free. Re-pour any region a new via landed in.
python $S/netconnect.py --board <b>     # until every power net is ONE piece
```

The rules that each cost a wrong board or a wrong verdict:

| Rule | Why |
|---|---|
| **One region per power net, none overlapping** | Pour priority is not a usable mechanism on V3.2.149: a priority-1 island created after a priority-2 rail poured *nothing*, and readback priorities do not follow the created value. Non-overlap by geometry is the only thing that held. |
| **An island inside a rail is a KEYHOLE, not a hole** | A polygon carrying a hole ring breaks the app's rebuild. Offset the island by the gap and open it to the rail's outer edge with a 0.3 mm slit. |
| **Vias, then pours, then Rebuild All** | A via added after a pour is not wrapped by it (DRC: Copper Region to Via); a via added after the tracks that meet it is not credited by the DRC ledger until recreated. `rebuildCopperRegion()` returns another pour's fills and rebuilds nothing. |
| **A region must contain a same-net object before it is poured** | `preserveSilos=false` deletes a fill that holds no pad and no via. |
| **Fine-pitch pins are fed by their decap** | A 0.4 mm QFN pin has no room for a via beside it; the decap's pad carries the drop and the router's tier-3 pass only draws the pin-to-decap stub. |
| **The pad-to-plane hop is part of the power budget** | A 0.3 mm barrel plated 25 µm is 0.024 mm² — about a 20 mil trace, ~0.9 A at ΔT 10 °C — so a 2 A terminal on one via is a 0.9 A connection behind a 5 A pad. Nothing else sees it: not DRC, not an area measurement, not a picture. `powervias --budget --top-up --factor 2.0` sizes every drop (vias = A_rms × factor ÷ 0.9 A) and widens the stub to 80 % of the pad; `planecheck` re-measures each terminal. The same question applies to a pour's **thermal spokes** into a same-net pad: n spokes of the pour's line width *is* the connection. |
| **Over-engineer by 20-30 %, not 100 %** | The margin on a drop is `--factor` 1.25. Where a whole number of vias overshoots it (0.74 A RMS x 1.25 = 0.93 A against 0.90 A per via, so two), that is granularity, not margin -- say so rather than quietly banking it. A 0.4 A terminal given two vias is 4x its current and reads as over-engineering, which is how it looked. |
**Corner and pour conventions** (checked against industry practice 2026-09-19, sources
in `spec.md` 23.17 of the comms board):

| convention | what we do | why |
|---|---|---|
| **Outer (convex) corners: 45 degree chamfer** | 0.5 mm, scaled to a third of the shorter adjacent edge, shrunk where it would come within 0.45 mm of a via | The industry default; Altium and KiCad both ship 45 and 45-arc polygon corner modes. Costs nothing and buys margin against process variation. |
| **Re-entrant corners: leave square** | deliberately not chamfered | Chamfering one ADDS copper into the gap to the neighbouring region, and that gap is the thing being protected. |
| **No ACUTE copper, ever** | `regioncheck` errors below 45 degrees; `planecheck` does the same for tabs | This is the real acid trap: a narrow copper wedge holds etchant and over-etches. A 90 degree corner is harmless. |
| **Gap between regions >= 0.4 mm** | enforced by `regioncheck` | Guidance puts trouble around 6 mil (0.15 mm); 0.4 mm is 2.6x that. |
| **Rounded (arc) corners: no** | not used | No electrical benefit at these frequencies, more Gerber data, harder to edit. Arcs earn their place on a controlled-impedance TRACE, not on a plane. |
| **Thermal relief on soldered through-holes in a plane** | kept: the stack connector's power pins reach the plane through spokes | IPC-2221 requires relief for holes subject to soldering in a large conductor area. Measure the spokes: ours give 3.8 A on +3V3 and 5.4 A on +5V against 0.5 A and 0.26 A needed. |
| **Direct connect for high-current SMD terminals** | the tabs: solid copper, no spokes | Spokes limit current and raise thermal resistance; an SMD pad in a tab is not a hand-soldering problem. |
| **Remove dead copper / isolated islands** | `preserve_silos=false` on every pour, and `netconnect` proves each net is one piece | An isolated island is an unpredictable floating conductor. |
| **Minimum neck** | `planecheck` measures the real neck against the class floor | Fabricator floor here is 0.127 mm; every measured neck is >= 0.6 mm. |

**The terminal tab profile** (`padfield.py`, and the shape to reproduce anywhere
else copper leaves a pad in quantity):

```
      pad                    tab
  +---------+========\                     . root: the tab holds the PAD'S FULL
  |         |         \___________          WIDTH until the pad's edge, then
  |    []   |          | o   o   |>         tapers at 45 deg. Taper from inside
  |         |         /|_________|          the pad and the pad's own corners
  +---------+========/                      stand proud -- two wedges that read
      ^          ^        ^      ^            as a mistake, because they are.
      |          |        |      `- far corners chamfered 45 deg (0.3 mm)
      |          |        `- the vias, in a row across the exit; more than fit
      |          |           across go BEHIND, never out past the pad's width
      |          `- 45 deg taper, outside the pad
      `- 0.15 mm of overlap into the pad, so the fill bonds to it
```

It is orthogonal (never diagonal), never wider than its pad, never laid across
another pad even on the same net, and every corner is 90 or 135 degrees. It is a
Fill, so it has no auto-clearance and the whole polygon is checked against every
foreign pad, track and via before it is drawn. `planecheck` re-judges all three
properties on the live board.

| **The tab is a SHAPE, not a box** | Full pad width held to the PAD'S EDGE, then a 45 degree taper to the width the via field needs, chamfered outer corners, and never wider than the pad. Taper from inside the pad and the pad's own corners stand proud of the narrowing copper, drawing two wedges either side of the root that read as a mistake because they are one. A rectangle grown to the widest point is over-engineering you can see; a 0402's 0.5 mm pad had been given a 2.05 mm tab, 9x its area. A terminal needing one via keeps a single pad-width stub. |
| **A high-current terminal is a copper TAB** | Sizing a drop adds vias, and one stub per via leaves a 12 mil wire at one angle beside a 1.3 mm wire at another — right, and visibly accidental. `padfield.py` redraws it as one rectangle with the vias in a row. It is a Fill, so it has no auto-clearance and every foreign pad, track and via must be checked before it is drawn. Leave a through-hole pad alone (its barrel is the drop) and a thermal via array alone (>4 vias inside the pad). |
| **"This pad's drop" is a chain that ends at vias** | Following every short same-net segment instead walked five chained 2.4 mm segments from an inductor back to the MCU and deleted a real supply feed. A stub goes pad → via or via → via; anything else is a route, and routes are not yours to delete. |
| **Power belongs on the power layer, so shape the REGION to reach the load** | A load outside its rail's region is not a reason to draw a trace on an outer layer -- it is a reason to extend the region, if the plane it cuts through survives. Check before committing: does the rail it displaces stay in ONE piece and lose no pad? On this board a 40 mm bottom trace feeding a buzzer became a 2.5 mm corridor and a riser on the plane; +3V3 gave up 210 mm2, stayed one piece and lost nothing, and a whole bottom lane came back for signals. The exception is a pad that no region can reach without splitting a plane -- test points, typically, which sit where a person can probe rather than over their own rail. |
| **"Is this net finished?" is a connectivity question, not a ledger row** | The DRC names the two ENDPOINTS of each rat's-nest line; it cannot tell you which pad is stranded, and an unpaired row tells you nothing. `netconnect` unions the real copper and names the stranded pads. On this board it found +3V3 in 13 pieces and a USB input net with no copper at all, neither of which the ledger had made legible. |
| **Every power pad must REACH its plane, and no power copper may reach nothing** | The last gate of pass P is a connection sweep: each power pad is classified (through-hole, a tab, a stub and n vias, or its decap on a fine-pitch part) and anything left over is an error; so is a stub whose via was replaced and now goes nowhere, and a via nothing on an outer layer touches. Both of those survived a pass on this board before the sweep existed. Test points are notes, not errors -- they are wired last by rule. |
| **A tab may not lie across another pad** | Not even a same-net one. It is not a short, so no rule objects -- and it is still wrong twice: it reads as a mistake, and it spends the copper going nowhere instead of out into free space. One module VBAT pin's tab lay across its neighbour's pad for exactly this reason. |
| **A drop counts only if it is CONNECTED** | Near is not connected: a neighbouring cap's via 1.6 mm away made a pad read as "already sized" while it had no drop and the DRC listed it open. Require a stub to this pad, or membership of this pad's own tab. |
| **Take pad extents from the LIVE geometry** | The snapshot's w/h are footprint-LOCAL, so on a 90-degree part they are swapped; a tab 2 mm below a pin then reads as out of range and a 2-via terminal measures as 1. |
| **Count drops by the stub, not by a radius** | A fixed 2 mm search misses the via beside a 6.3 mm electrolytic (2.24 mm out) and the second via on a long TO-252 pin (2.43 mm out), and a one-hop test misses a chained drop (pad → via1 → via2, which is what you get when the pad's own flank is taken). Scale the radius with the pad *and* walk the stub chain. |
| **Rate heating on RMS; rate IR drop on the peak** | A 2.1 A / 577 µs pulse at 12.5 % duty heats copper like 0.74 A. Gating thermals on the peak condemns correct copper; gating IR drop on the RMS passes a rail that sags. |
| **The escape is not the neck** | Copper leaving a 1.27 mm-pitch pin cannot be 60 mil wide. Judge the *field* against the class floor and the *escape* against its own current — and when the escape is short, widen it with a top-side polygon terminal or more via drops, never by stretching the plane. |
| **Test points come last** | A probe pad is not a load. Three test-point runs took two bottom-layer corridors before the flash bus was routed (2026-09-19). |

Stage E will not advance until `planecheck` is clean, and stage F re-runs it,
because the GND pours re-cut every power region.

Why: the ring of the finest-pitch part is spent by whoever is routed first
(below), and a router given `All Nets` spends it on whatever arrives first.
The ladder makes the order a decision. On stratos2-comms the first ladder was
85 nets in 1 / 12 / 12 / 6 / 32 / 22.

### Pass 1 — the densest component, by hand

1. Identify it: finest pitch × pin count. Here, U1 (QFN-60, 0.4 mm).
2. Hand-route its critical nets — the ones a width tier cannot describe.
   **A width tier says how WIDE a net is; it can never say what SHAPE it must
   be.** Power switch nodes, RF feeds, crystals, differential pairs, kelvin
   sense.
3. Consider `Route → Fanout Routing…` first on a fine-pitch part: it escapes
   every pin to a via in a *planned* pattern instead of first-come-first-served.
4. **LOCK them.**

Run `escapecheck.py`, `viaspace.py` and `routability.py` before accepting the
placement — but know their scope: they reason about **pad copper only** and are
blind to routed traces. They are placement gates, not routing gates. To judge
congestion *during* routing, measure free space per layer directly.

### Pass 2 — autoroute the remainder

The built-in router is **UI-only**; the agent cannot run it and cannot see the
dialog at run time. So this handoff is a **briefing**, not a config push.

**Checkpoint first — always.** `netrules.py --install` takes one and *refuses to
patch the ruleset if it cannot*, because a ruleset installed without a restore
point is an autoroute you cannot undo. Verify the checkpoint's `-<docUuid8>`
suffix against `board.json`'s `pcbUuid`: reading the UI over the bridge can leave
the *schematic* active, and a checkpoint then silently captures the wrong
document. That happened twice in one session.

**Delete every differential-pair declaration before the run.** A declared pair is
routed by a separate path that does not credit existing copper: it laid a
complete second path beside already-correct USB routing at **7.09 mil against a
bound 8 mil floor**, and on an earlier run put CANL across a GND pad at 0 mil — a
short as fabricated. `groupId` is `0` on every trace, so nothing marks pair
copper and the router re-guesses pairing from geometry each run, inconsistently:
two pairs measuring identically got opposite treatment. Recreate them after.
Hand-routing a pair is itself what re-arms this, because declaring the pair is how
you enable Alt+D. `netrules --verify` now fails if the live pair set disagrees
with `diff_pairs`.

Then tell the user the dialog settings — **the dialog, not the document, governs
the run.** Our `ignoreNets` write was overwritten by the dialog's own list twice,
verified.

| control | set to | why |
|---|---|---|
| **Routing Nets** | `Selected Nets` | positive control; the router cannot reach hand work |
| **Existing tracks/vias** | `Keep` | `Remove` deletes hand routing and unlocked vias |
| **Ignore net** | every hand-routed net | the list the dialog actually reads |
| **Routing layer** | per the board's layer policy | ships as all copper layers |

**Exclusion and locking are not substitutes.** A lock stops the router *deleting*
copper; it does not stop it *adding* copper — a run laid a redundant parallel
path beside correct routing and deleted nothing. Do both.

### Pass 3 — finish by hand

The autorouter will leave nets unrouted, and they will be the hard ones: pins
whose outward lane is blocked and whose interior is walled by power lanes.
`gridroute.py` exists for exactly this — it routes at the **true DRC matrix
clearances** where the autorouter works at its looser class clearance, so it can
thread channels the router refuses. Every emitted route must still pass
`plancheck.py`; `routecheck.py` judges a proposed route against the *live* board,
which `plancheck` cannot see.

---

## 4. Stage F — copper, in this order

1. **GND pours on every copper layer.** Polygon = the **live board outline**
   inset by the copper-to-edge rule (30 mil house rule; JLCPCB min is 0.30 mm).
   Inset the corner radius with it so the clearance holds in the corners too.
   Read the outline from the document — on this board it is a rounded-rect
   `POLY` on layer 11, so a naive scan for outline *lines* returns nothing.
2. **Verify the fill through `getCopperRegion()`** — an instance method — not
   through the create call's return value. `rebuildCopperRegion` reports success
   even when nothing filled.
3. **Then** stitching vias. **Sequencing is the whole point: stitching must come
   AFTER the final route**, or the copper it was placed against moves and every
   via is invalidated.
4. **Then** the orphan-island audit. On a board whose inner layers carry signals
   this matters MORE, not less: routing fragments the inner-layer ground, so the
   audit is what proves the return path still exists.

Mid-route on this board the pours filled but **41 % of GND pads (53 of 130) were
not connected**, because 69 % of the copper was on Top and shredded the Top pour
into 295 regions against 95 per other layer. That is not a bad pour — it is the
congestion showing up in a second place. It resolved once routing finished and
the stitching pass ran.

A pour clears around foreign copper automatically. **A Fill does not** — which is
why a heat spreader must be a Fill, and why a foreign-net pad on one is a short
that no placement gate can see (`fillcheck.py`).

### Stitching — declare the frequency, and verify a never-run tool

`stitchvias.py --board <b>` generates candidates at λ/20 **inside the pour
INTERSECTION** (a via dropped where only one layer carries GND ties that layer to
nothing and perforates the others for free), rejects clearance violations, and
runs the island audit before and after.

**Declare `max_frequency_hz` in `netclasses.json`.** The pitch defaults to 5.0 mm
when it is absent, and the default is the wrong number on any board with an RF
corner: at GNSS L1 (1.575 GHz) λ in FR4 is 90.7 mm, so the pitch is **4.54 mm**.
On a mixed board the RF corner sets the pitch, not the digital knee — using the
digital number near an antenna is how a plane becomes a slot antenna.

**The tool had never been applied before this board, so its output was checked
independently first — and the check is where the lesson is.** A hand-written
verifier flagged 9 via-pad violations, all against the M3 mounting holes and
connector through-holes. Every one was false: those pads are **round**, and the
verifier used a rectangle model. `plancheck.py` carries `pad_is_circle()` for
exactly this reason ("20+ false FAILs on J1's round TH pads"), and re-checking
with circle geometry cleared all 134 with a tightest gap of 0.168 mm against a
0.152 rule. **Verify a new tool independently — and when your verifier disagrees
with it, check the verifier before you change the tool.**

Result on this board: 134 vias, GND vias 30 → 164, DRC still clean, and orphan
copper on TOP fell from 19 islands / 54.0 mm² to 18 / 30.2 mm². Inner1, Inner2
and Bottom finished with **zero** orphans (one island at 100 %, 99 % and 99.9 %).
The TOP residue is slivers between traces, too small to take a via — the house
rule is stitch-or-delete, so they get removed rather than kept.

### Silkscreen — the last step before export

`silkname.py --apply` normalises every visible designator (32 mil, 6 mil stroke,
CENTER) and solves non-overlapping positions against pads and other labels.
**Re-run it after ANY re-place.**

Two things to check that the solver cannot:

1. **Designators that are hidden rather than misplaced.** On this board four were
   invisible and the solver never saw them: three test points and — the one that
   mattered — **X1, the crystal**. Audit `valueVisible` on every component's
   `Designator` attribute, not just the count of labels placed.
2. **Verify with an OS window capture, never the preview panel** — the panel
   draws designators synthetically at part centres and cannot see real silk.
   `preview/scripts/capture-window.ps1`.

### Two things a designator-only silk pass cannot see

A silk pass that measures the 135 **designators** -- height, stroke, pad overlap,
off-board, overlap with each other -- reads as complete and still misses two whole
classes. Both bit stratos2-comms at stage G (§23.33/§23.34):

1. **A required legend that was never drawn.** The ICD demanded a `STACK BUS v1.5`
   string and a **bottom-face** pin-1 mark. `BOTTOM_SILKSCREEN` held **zero
   primitives** -- every part was top-side, so nothing had ever put copy there.
   **Ask whether each required layer is non-empty**, not just whether what exists
   is legible. Silk is free before the panel is made and impossible after.
2. **Standalone `pcb_PrimitiveString` legends are not `pcb_PrimitiveAttribute`s**
   and a lock pass over Component/Line/Region/Fill does not touch them. All 11
   board legends were unlocked after a pass that reported everything locked.

**And when you do place one: `alignMode 3` is `LEFT_BOTTOM`, not centre.**
`EPCB_PrimitiveStringAlignMode` = LEFT_TOP 1 / LEFT_MIDDLE 2 / **LEFT_BOTTOM 3** /
CENTER_TOP 4 / CENTER 5 / CENTER_BOTTOM 6 / RIGHT_TOP 7 / RIGHT_MIDDLE 8 /
RIGHT_BOTTOM 9. A free-space scan yields a box for the text BODY; converting that
to a `create()` coordinate needs the anchor, or the string lands half a text-width
away -- here 5.75 mm to the right, straight over two vias and ten tracks.

### Connector legends — the OTHER silkscreen pass (USER DIRECTIVE 2026-08-25)

> "I had forgotten to add silkscreen for the connectors. This should also be one
> of the last things we do — putting silkscreen to describe what connectors we
> have."

A designator tells the assembler where `J7` goes. It tells the **person plugging
in the harness** nothing. Every externally-mated connector, button, test point
and indicator needs a **function legend** next to it — `TMP 2`, `JETSON COMMS`,
`BOOT`, `5V` — plus board name, revision and pin-1/pin-40 end markers.

These are free-standing `pcb_PrimitiveString` records, **not** `ATTR` records, so
`silkname.py` and `pcb_attr.py` never touch them and neither will report them
missing. It is a separate pass, run at the same point in the sequence: **after
the last placement change, before export.**

**Then VERIFY the legend against the NET, not against the text.** A legend is an
unchecked human claim, and it is the one artifact on the board that the harness
integrator will trust absolutely. The check is mechanical:

1. Read every string on layers 3/4 with its `x, y, rotation, alignMode`.
2. Resolve the anchor. `alignMode 3` anchors at the text **start** and runs along
   the baseline, so a `rot=90` label extends **upward** from its anchor —
   centre ≈ `y + len(text) · 0.80 · fontSize / 2`. Calibrate the convention
   against labels you already trust (the test-point legends sat within 0.1 mm of
   `TP_GND`/`TP_5V`/`TP_3V3`; `BOOT`→SW1 and `RESET`→SW2 confirmed it).
3. Match each label to its nearest connector and compare against the **nets that
   connector actually carries**, from `expected.json`.

On rev B that pass found three wrong legends on a board that was otherwise
finished: `TRIG 1`/`TRIG 2` swapped (J9 carries `CAM1_TRIG_N` but read `TRIG 2`),
and `TMP 2` printed as `TMP 3`, so two adjacent connectors both read `TMP 3`.
The duplicate needed no geometry at all — three temperature connectors reading
`TMP 1, TMP 3, TMP 3` is wrong on its face. **Read the legend set as a set.**

Also confirm bottom-silk text renders **reversed in the top view** — that is
correct (it reads right from the bottom); `mirror` is a separate user flag and
being `false` is not a defect.

---

### The lock pass — and the one thing you cannot lock retroactively

Once placement, routing and copper are all final, lock the board. It is the cheap
insurance against a stray drag, a late router run, or a script that enumerates more
than you meant.

```js
// works for Component, Line, Region, Fill
await eda.pcb_PrimitiveComponent.modify(id, { primitiveLock: true });
```

**`modify({primitiveLock: true})` does NOT work for a Via.** A via's lock is the
**9th positional argument of `create()`** and nothing else sets it (memory
`easyeda-via-lock-only-works-at-create`). So a board that is already routed cannot
be fully via-locked without **deleting and recreating every via** — which is a far
worse risk than the lock is worth on a finished board.

Two consequences, and they are both decisions to take early:

1. **Decide the via lock at DRAW time.** `tracegen.py --lock` and `powervias.py`
   write their drops locked. Anything the autorouter placed is unlocked for good.
2. **If the gap is already there, accept it explicitly and say so in the ledger.**
   On stratos2-comms: components **135/135**, lines **1063/1063**, regions
   **14/14**, fills **10/10** — and vias **23/369, deliberately**, guarded instead
   by `isKeep:1` and by the standing decision that no further autoroute will run.

Two traps while locking:

- **`getState_Lock()` reads `false` for every primitive**, always. To count what is
  actually locked, use the `primitiveLock` filter argument on `getAll` /
  `getAllPrimitiveId` (memory `easyeda-getstate-lock-always-reads-false`).
- **Locking is not exclusion.** A lock stops the router *deleting* copper; it does
  not stop it *adding* copper. Both are needed before any autoroute run.

## 4b. Stage G — the pre-fabrication review (MANDATORY, USER DIRECTIVE 2026-08-25)

> "You should also end the development with this re-check of all the schematics
> and the design rules of the PCB, giving it a once-over before we actually head
> to fabrication. This should be part of your work process."

**A board is not finished when DRC is clean.** DRC proves no rule is violated; it
cannot see a datasheet proximity, an incomplete interface, a matched pair that
came apart, or a rail too narrow for its load. Run every gate below and report
each finding with its severity and whether it blocks fabrication.

```bash
# --- schematic (activate the SCH document first) ---
python .claude/scripts/schlint.py boards/<b>/expected.json --geom   # netlist + geometry
python .claude/scripts/circuitcheck.py --board <b>                  # interface completeness
python .claude/scripts/schcheck.py                                  # offline solver regression
python .claude/scripts/ncflag.py                                    # unused-pin census (ERC)

# --- PCB (activate the PCB document first) ---
pcb_Drc.check(false, true, true)                                    # all three args
python .claude/scripts/placescore.py --board <b> --save .tmp/final.json
python .claude/scripts/dsrules.py  --board <b> --snapshot .tmp/final.json
python .claude/scripts/fillcheck.py  --board <b>
python .claude/scripts/groupcheck.py --board <b>
python .claude/scripts/stitchvias.py --board <b> --audit-only
python .claude/scripts/netrules.py --board <b> --verify
python .claude/scripts/pincap.py   --board <b>       # can each GPIO BE its peripheral?

# --- once ANY power copper is poured, these two are blocking, and they are NOT
#     interchangeable (skill-observation 65):
python .claude/scripts/netconnect.py --board <b>   # CONNECTIVITY: is every net one piece?
python .claude/scripts/planecheck.py  --board <b>  # QUALITY: neck, ampacity, IR drop, vias/terminal
```

**`netconnect` answers "is it connected", `planecheck` answers "is the connection
good enough".** Reading one for the other cost a wrong verdict on this board: a pad
was reported disconnected from +3V3 on planecheck's evidence while `netconnect` had
the rail in **one piece the whole time**. planecheck walks segment *endpoints* out
from a pad and counts a via only where one coincides, so a pad fed through a track
that merely *crosses* a via reads as "reaches the plane by NOTHING" — which is a
statement about plane-access quality, not about connectivity. The attempted "fix"
put a via covering **67 % of the pad** (an untented via-in-pad solder thief) and had
to be backed out. **Never act on a planecheck access row without confirming the
break in `netconnect` first.**

### Read the failures before believing them

Several gates threshold-graze on correct work, and reporting a graze as a defect
is how a review gets ignored. On the rev B pre-fab pass:

| reported | actually |
|---|---|
| 16 courtyard overlaps | 15 clear at IPC Level C; the connector bank is a **declared, accepted** pack (`XH-CONNECTOR-BANK`) |
| 8 parts "outside outline" | edge connectors, whose mating faces are *meant* to overhang |
| groupcheck FAIL, USB series pair | **58.8° against a ≥60° rule** — 1.2° graze, with 2 µm pad skew |
| schlint 4 errors | the known `SWCLK`/`SWDIO` single-pad nets — no SWD by design |

State the density level with the number. 0.25 mm courtyard is **IPC-7351B Level B
/ Nominal**, a choice of density class, not a fab limit.

### Read the DRC LOG, not the DRC count

`sch_Drc.check(true, true, true)` returns only `[{type, count}]` — a **summary**.
Acting on the count is how a review misses its own subject: on rev B the count
went 95 → 93 after flagging 45 pins, which reads as "the fix did nothing". It had
in fact done exactly what it should; 91 of the 93 were a different thing
entirely.

Get the real text by running with `userInterface: true` and scrolling the log
container (`div[class^="log-container-content"]`) — it is **virtualised**, so one
`innerText` read returns only the rows currently painted. Step `scrollTop` by
`clientHeight` and accumulate. `.tmp/drcdump.py` in this repo is the pattern.

Then classify, because two categories are structural to our generator and are
**provably benign**:

| message | count | meaning |
|---|---|---|
| `Wire <id> has multiple net names: X、X、X` | 91 | schgen sets `net` on **every** segment (connectivity is name-driven, §CLAUDE.md), so an N-segment net carries N identical labels |
| `Component <id> has empty value of property "Value"` | 93 | our `name` is `={Manufacturer Part}`, so the BOM carries the **MPN** — strictly more precise than a value |
| `Designator ... doesn't match the suggestion rule` | 56 | semantic designators (`C_MAG2`, `R_BOOT`); JLC accepts underscores |

**The gate on the first one is that no wire lists two DISTINCT names.** Same name
repeated is a label count; two different names on one wire is a **short**. Check
it explicitly — split on `、`, `len(set(names)) > 1` must be zero — and never
"fix" these by deleting labels: a segment that is not physically touching its
group is held there *by its name*, and removing it silently disconnects the net.

### The unused-pin pass — a no-connect is an assertion, not a suppressor

The no-connect mark is the green X on a pin. Interactively it is
**Place → No Connect Flag (C)**. The API exposes **no creator for it** — there is
no `createNoConnectFlag` beside `createNetFlag`/`createShortCircuitFlag` — so the
scripted route is the pin's own state,
`ISCH_PrimitiveComponentPin.setState_NoConnected(true)`, which renders the same X
and creates no new primitive. `ncflag.py` finds every pin absent from the PADS
netlist and triages it by the risk of leaving it open.

**Flagging the list without reading it is worse than the warning it removes** —
it converts a real omission into a permanent "intended" mark no later gate
questions. Every pin gets a datasheet verdict. On rev B all 45 cleared, and the
three the classifier called CRITICAL were cleared *by quotation*:

| pin | the datasheet's own words |
|---|---|
| `U10.4 RST` (DS3231) | "The RST pin has an internal 50kΩ (nominal) pullup resistor to VCC" |
| `U7.6 nRESET` (SHT31) | "if not used it is recommended to be **left floating**" |
| `U11.5 Vref` (SN65HVD230) | pin table: "Reference **output**" |

**Some pins are correct *because* they float.** MAX-M10S `VIO_SEL`: "Connect to
GND for 1.8 V supply, or leave [open]" — and `V_IO, VIO_SEL = open → 2.7/3.3/3.6 V`.
On a 3.3 V board **open is the required state**, not an oversight. Read the pin's
role from the pin table, never from the net a board puts on it
([[a-pin-role-is-not-its-net]]), and check the *dependent* pin too: MMC5983MA
`SPI_SDO` may float only because `SPI_CS` is "Tie[d] to VDDIO for I²C Interface".

Also read the INFO rows — they carry findings the WARN rows do not:

- `Component <X> is a multi-part component ... lacking other part(s)` +
  `Pad has no corresponding pin: 5、6、7、8、9、10、11、12` — the DS3231's part `.2`
  was never placed, so **8 pads carry no pin**. Its pin table says
  `|5-12|N.C.|No Connection. **Must be connected to ground.**|`
- `Netlabel <N> is not connected to wire or bus` — find it; verify the net is
  still whole in the netlist before dismissing it as decoration.

### Rails: check every SOURCE MODE, not just the nominal rail

A rail's name is not its voltage. Enumerate the ways the board can be powered,
compute the rail in each, and compare against **every load's minimum** — the one
comparison a width/ampacity check cannot make.

Rev B has two: stack (+3V3 direct) and USB bench (VBUS → SS54 → +5V →
AMS1117-3.3 → `BENCH_3V3` → SS54 ORing diode → +3V3). In bench mode the rail is
`3.3 − Vf(SS54 @ ~0.2 A ≈ 0.33 V)` ≈ **2.97 V**, and `SN65HVD230` requires
**3.0–3.6 V**. So CAN is out of spec on bench power and fine in flight — a
finding that exists only because the modes were enumerated separately.

Sort every load by its minimum supply voltage and check the *worst* rail against
the *highest* minimum. Include the diode's temperature coefficient if the board
sees cold: a Schottky gains roughly +0.1 V of Vf at −40 °C.

### Logic levels across supply domains — check the revision, not the folklore

Any signal crossing a supply boundary needs its actual threshold looked up. Rev B
drives a 5 V-powered WS2812B from a 3.3 V GPIO. The folklore rule
(VIH = 0.7·VDD = 3.5 V) would fail it; the **WS2812B-B Electrical Characteristics
table says `VIH min = 2.7 V`**, so 3.3 V passes with 0.6 V margin. (The abs-max
row's `VDD−0.3V` is World Semi's long-standing typo for `VSS−0.3V`.)

That margin is **revision-dependent, so it is a BOM constraint**: record that a
substitution to a non-`-B` WS2812B breaks the board, or add the series buffer.

### The reviewer's sweep — questions no geometric gate asks

Work these explicitly; each caught or cleared something real on rev B.

1. **Boot & reset topology.** Is the reset pin actually held? RP2350 `RUN` needed
   no external pull-up — pin table line: `RUN | Digital In (FT) | IOVDD |
   **Pull-Up**`. Prove it from the pin table, not from the RP2040's behaviour.
2. **Peripheral pin capability — can that GPIO actually BE that bus?**
   **`pincap.py` now checks this (added 2026-09-22); it used to be a hole.**
   `circuitcheck` verifies the *support circuit* exists, `schlint` verifies the net
   *reaches the pin*, and `pinswap.py` "does NOT know the per-peripheral GPIO
   tables" — so a board could pass every gate with I²C on a pin that has no I²C
   and fail silently at first boot. Declare each bus net in
   `boards/<b>/pin-intent.json` and run `pincap --board <b>`; it resolves net →
   package pin → GPIO against `knowledge/mcu-pin-capability.json`, and **also
   checks the thing that bites hardest: every net of one bus on the SAME
   instance** (SDA on I2C0 with SCL on I2C1 is legal per-pin and a dead bus).
   **No `pin-intent.json` means nothing was checked — that is a gap, not a pass.**
   The RP2350 bank-0 pattern it encodes (verified against the datasheet):

   | function | instance | role by `GPIO % 4` |
   |---|---|---|
   | SPI | `(n // 8) % 2` → SPI0 on 0–7 & 16–23, SPI1 on 8–15 & 24–31 | 0 RX/MISO, 1 CSn, 2 SCK, 3 TX/MOSI |
   | I²C | `(n // 2) % 2` | even = SDA, odd = SCL |
   | UART | 0 on 0–3/12–19/28–29, 1 on 4–11/20–27 | 0 TX, 1 RX, 2 CTS, 3 RTS |

   Rev B is clean on all five buses — I²C1 on GPIO2/3, UART0 on GPIO0/1, SPI0 on
   GPIO4/6/7, SPI1 (SD) a perfect bank on GPIO10–13, UART1 on GPIO20/21. **Chip
   selects are exempt** — they are software-driven GPIOs and need no hardware CSn.
   And note where a bus has **no hardware at all**: the RP2350 has no CAN
   controller, so `CAN_TX`/`CAN_RX` are PIO (can2040) and any pin is legal — which
   is a *firmware* dependency to state, not a pin error.
3. **UART crossover.** Walk TX→RX pin by pin. `GPIO0`(TX)→`GNSS_RXD`→`U4.RXD`
   and `GPIO1`(RX)←`GNSS_TXD`←`U4.TXD`. Off-board pairs become ICD items.
4. **Bus support.** Pull-ups present and on the right rail; USB-C CC pulldowns;
   crystal load caps + series R; BOOTSEL series R.
5. **Fill bonding.** A spreader fill on two layers is two islands until vias join
   them — `spreadergen.py` sizes copper and knows nothing about bonding. Count
   the vias *inside the fill polygon* (rev B: 16 in a 4×4 grid at 1.25 mm).
   Watch the units: pads/vias read **mil**, `fillcheck` reports **mm**.
6. **Fab-data census.** Smallest PTH, via hole + **annular ring**, slot widths,
   min trace per layer — each against the fab's published floor, in a table.
7. **Silkscreen legibility.** Every attribute ≥ 6 mil stroke
   (`pcb_attr.py --key ALL --where 'lineWidth<6'` must return 0).
8. **BOM completeness.** Zero parts without an LCSC code; every `addIntoBom=0`
   part is *deliberately* DNP and you can say why.
9. **Plan-vs-live divergence.** Parts deleted by hand still live in `plan.json`
   — rev B's `TP_SWCLK`/`TP_SWDIO` are declared DNP in the plan and absent from
   the sheet, which is why `SWCLK`/`SWDIO` are single-pin nets. Name the
   divergence so a future regenerate does not silently resurrect them.

### Power rails — check the CURRENT PATH, not the net's widths

A width histogram of a net does not answer "can it carry the load", because the
narrow segments may be leaf entries or may be trunk. Two measurements do:

1. **Widest-path bottleneck** from the source pads to every load pad (maximise
   the minimum width along the path). That is the width the load actually sees.
2. **Drop every segment below width W and re-run reachability.** The count of
   pads that become unreachable tells you whether the neck is load-bearing.

On rev B that distinction was the whole finding: all 19 of the +3V3 8 mil
segments sit within 2.3–6.7 mm of the QFN and *look* like the intended pad-entry
neck — but removing them stranded **36 of 44 pads**, so the neck was carrying
trunk current, which the `pwr20` declaration never intended.

Also verify the **connector**, not just the copper: how many pins carry the rail
(4 each here, not one), and the per-contact rating from the connector's own
datasheet. If that datasheet is image-only — as the PC/104 header's is — say so
and raise it as a manual check rather than quoting a typical value as fact.

Compute ampacity from IPC-2221: `I = k·ΔT^0.44·A^0.725`, k = 0.048 external /
0.024 internal, A in mil², 1 oz = 1.378 mil thick. Quote the temperature rise
with the number — 8 mil is 0.75 A at 10 °C and 1.02 A at 20 °C, and a figure
without its ΔT is meaningless.

---

### The datasheet-rule campaign — drive EVERY row class to zero (2026-09-21)

`dsrules.py` is a **work-item printer, not a pass/fail gate** — it exits 0 while
telling you about dozens of unclosed rows (memory
`a-green-exit-on-a-todo-list-gate-is-not-a-pass`). It emits five row classes and
**each is closed by a different method**:

| class | what it means | how it is closed |
|---|---|---|
| **CHECKED** | measured against real geometry | believe it — the only class the tool closes by itself |
| **FAILING** | a datasheet requirement is not met | fix the board |
| **FIGURE** | the rule lives in a **diagram** — an orientation, a keep-out rectangle, a pinout | **render the page to PNG and LOOK.** Never reconstruct a figure from the text layer |
| **MANUAL** | real, but needs a human or a later stage | work each row individually and write the verdict beside it. Expect some to be parts that are not on this board |
| **GAP** | the rule **database** has no rule for this part | fetch the section and write the rule, or record precisely why it cannot be closed |

On stratos2-comms the counts were **12 / 0 / 4 / 47 / 6**, and working them took six
spec sections (§23.22–23.28). The campaign found the defect the gates could not:
the SIM800C RF keep-out was applied **mirrored in Y**, sitting 7.101 mm from the
pin it protects, with **75.5 % of the real zone under GND pour — over a 33 dBm RF
feed.** DRC is blind to it by construction: **EasyEDA never checks a track or a
pour against a region.**

Two standing checks came out of that, both cheap:

1. **Measure every keep-out to the PIN, PAD or PART named in its own `_why`.** A
   zone that does not touch its subject is misplaced, whatever the transform says.
   Run on this board it cleared the four M3 zones (0.017 mm), the GSM corridor and
   the LX cut-out, and isolated the one bad zone **in a single measurement**.
2. **A FIGURE row cannot be closed by reading the text more carefully.** That
   keep-out survived two careful re-readings at 200 dpi — the datum *sign* was
   wrong, because the datasheet figure's Y axis runs opposite to the fetched
   footprint's frame. Only measuring against the footprint exposed it. Verify a
   derived geometry against the physical thing it references, never against the
   derivation.

### Verify the EXTRACTION, not just the application (USER DIRECTIVE 2026-09-21)

> "I want to ensure that all the aspects of your design rules extracted from data
> sheets, **which I hope you've extracted properly**, are taken into consideration
> while designing the board."

Every gate in this repo compares the **board** to the **rules**. **Nothing compares
the rules to the datasheets.** That layer has to be walked by hand, and on this
board it found two defects — both in the rule file, **neither on the board**:

| rule | recorded | the datasheet actually says | direction |
|---|---|---|---|
| `SIM800C-VBAT-FLOOR` | 3.0 V | **3.4 V** — p10, p17 §4.1 and the p40 DC table, three independent places | **permissive** |
| `MIC29302-ADJ-EQUATION` | "Vref = 1.240 V" | p3 gives **1.215 min / 1.267 max, no typical stated** | a midpoint presented as a spec |

The first lived in `knowledge/component-layout-rules.json` — a **shared** file. The
error would have propagated to **every board that uses a SIM800C**, and it made
wrong boards *pass*. **A permissive error in a shared rule file is the
highest-leverage defect this toolchain can carry.** It is silent, it is
cross-project, and no gate can find it because the gate is the thing that is wrong.

**Method.** For every rule that decides a **value** — a floor, a ceiling, an
equation, a tolerance — open the PDF and put the clause **verbatim** next to the
rule, with its page and section. Rules that merely constrain geometry can be
spot-checked. Prefer re-deriving over re-reading: the 3.0 V floor had been read and
re-read; it was only caught by going back to the source and looking for the number
independently.

### Review your OWN fix pass before starting the next one (USER DIRECTIVE 2026-09-21)

> "First review the changes that you've just made to ensure that everything is
> proper and there are no issues with the DRC; then you can proceed with the next
> step."

An agent's fix batch is an unreviewed change like any other. On this board the
self-review caught a claim that a rebuilt keep-out was *"geometry identical"* — a
claim made by verifying the source array's **length** (33 tokens) rather than its
**shape**. `primitiveLock: true` passed to `pcb_PrimitiveRegion.create` silently
**mangles the polygon** (13 vertices / 11.5069 mm² instead of 15 / 10.4898). Create
with `false`, lock afterwards, and prove it with a **symmetric difference against
the source**, not a token count.

The general form: **a write is not evidence; only a later read is** — and the read
must measure the property you actually claimed.

### Closing stage G — the accepted-deviations ledger, ranked by consequence

Stage G does not end when the gates go green. It ends when every **accepted**
deviation carries a **number** and a disposition, and the closing question has been
asked out loud: *"is any of this actually serious?"*

Answer it in **two separate columns**, because they have different audiences and
different remedies:

- **manufacturing risk** — will the fab or the assembler get this wrong?
- **functional risk** — will the board misbehave once it is built?

Do not merge them. A cosmetic silkscreen unknown and a 50 mV supply margin are both
"open items" and nothing else about them is alike.

On stratos2-comms the closing pass produced: **zero** manufacturing risks; **three**
functional items worth knowing (a bench-only CAN VCC margin, a VBAT floor margin, an
unclamped 2 W antenna port); and about a dozen items each carrying a number that
shows it has no practical risk — 4.09 fF of keep-out clip, λ/34 ground slivers, 23×
and 800× ampacity margins, 0.8 nH of extra return path.

**An item with a number attached stops being re-litigated. An item carried as a
worry is re-raised every session.** That is the whole reason the ledger exists —
and the reason a *rejected* proposal must be recorded with its numbers too, or the
next reviewer proposes it again (§23.32 records two).

### "Will it work first time?" — the adversarial review, and the independent reviewer

When the owner asks for a final review, run it on the **released files**, not the document:
five reviewers in parallel (gates, circuit function, RF/interference, power/thermal,
placement/assembly/DFM), every finding re-measured before it drives a change, one
disposition table. On stratos2-comms-v2 that pass found three layout weaknesses, five
order-document errors and six missing firmware rules on a board every gate passed.
When an independent reviewer answers, the defects move from copper to **claims**:
"fixed" for a mitigation, a limit written as an inequality on a non-monotonic register
code, a margin whose inputs were half assumptions. Method, status vocabulary and the
response structure: `knowledge/design-review-and-response.md`.

## 4c. Stage H's end — the release, and the order form

A board that passed stage G becomes an **immutable release folder** (Gerber zip, BOM,
CPL, README with hashes and gates) in the product repo; a later fix is a new folder and
the old README only gets a SUPERSEDED banner. Before upload: re-export to scratch and
`gbrdiff` against the release (a hang moved parts once), `fabdfm` on the zip,
`fabrelease check`, `mslcheck` for the bake remark. Then `ORDER-SPEC.md` and a
field-by-field check of the owner's JLC form screenshots — its defaults were wrong in
five places for an RF board with vias in pads. Everything:
`knowledge/fab-release-and-order.md`. The agent never submits the order.

## 5. The back-and-forth, stated plainly

The schematic and the layout are not two sequential phases. They are two views of
one design, and the loop between them runs at least twice:

```
   schematic v1  ->  placement  ->  MEASURE  ->  schematic v2  ->  routing
                          ^                                          |
                          +--------- re-place if routing says so ----+
```

- **Placement teaches the schematic** which pins are on the wrong edge (stage C).
- **Routing teaches the placement** which parts are too close, which escapes are
  sealed, and which satellites drifted from the pin they serve.
- **The user's hand pass teaches the agent** rules that no score contained —
  absorb them into `plan.json`, `placement-intent.json`, `netclasses.json` or a
  knowledge file, never into a conversational aside. A directive that lives only
  in a chat message is reverted by the next compile.

Absorb by teaching the artifact to produce the edit, then re-verify: `schlayout
--absorb` must report `exact: N/N`, and `schwatch rebaseline` is what clears the
"N local edits" banner.

---

## 6. Result on the board this was learned from

stratos2-avionics rev B, 75 × 75 mm, 4 layer, discrete RP2350A QFN-60 at 0.4 mm
pitch:

```
  132 components   1540 segments   274 vias   511 pads
    Top     60.8 %   Bottom 16.6 %   Inner1 13.2 %   Inner2 9.4 %
  GND: 130 pads, 164 GND vias (134 from the stitching pass), pours on all 4 layers
  Silk: 132 designators at 6 mil + 19 connector/board legends
  ERC: 0 Fatal, 0 Error   |   DRC: 0 violations
```

(Re-measured 2026-08-25 after stitching and the silkscreen passes. The earlier
figures in this section were the pre-stitching state and read 139 vias.)

---

## Related

- `pcb-layout-methodology.md` — §0.1 the human/agent loop, §0.2 the pre-autoroute
  briefing, and the 10-stage state machine in detail
- `pcb-placement-pipeline.md` — Part 8 is the RUN order for a placement session
- `auto-design-philosophy.md` — structure-before-geometry, the schematic solver
- `sop-placement-routing.md` — the human best-practice SOP and the myth ledger
- `house-rules-fracktal.md` — the company standard that sits above fab minimums
