---
name: schematic-generation
description: >-
  Draw a schematic from scratch (or extend one) on EasyEDA Pro via the
  plan → layout → preview → generate → verify pipeline. Use for any "design
  the schematic for X", "add this block to the sheet", "wire up this circuit"
  or "the schematic looks wrong / overlapping / shorted" task. Holds the
  verified wire-connectivity physics, the overlap-free wiring solver's rules,
  the offline review loop, and the live-draw gates.
---

# Generating a schematic

**Never hand-drive `eda.sch_*` to draw a circuit.** The pipeline below is the
only supported path; it is verified end-to-end and every geometric invariant
is enforced by a solver, not by eyeballing.

```
plan.json ─schlayout─► ir.json ─schpreview─► SVG + LINT ──► (user approves)
                          └─schplan (auto)          │
                                                    └─schgen ─► live sheet ─► schlint
```

## The fast path

`schgen.py` does the whole live draw in one command: source-wipe → place →
wires/text/frames → **bulk marker write + label thinning** (one
`setDocumentSource`) → designators by position. ~7 min for an 83-part sheet.
Do not re-derive any of it; the traps below are what it already handles.

**⚠ The finishing steps need settling — `schgen.py <ir> --repair` re-applies
them.** Right after a full redraw the app runs its own annotation over the
new components and overwrites our designators: `modify()` returns the new
value and a read-back a moment later shows it reverted (measured twice on
Stratos-2 — "77/77 set" then 77 mismatches). **A write is not evidence; only
a later read is.** `assign_designators_settled()` now re-applies until a
fresh positional read finds nothing to change (settles in 2 rounds). Same
class of failure hits the draw itself: every wire in the first chunks can
come back `Error: create failed!` while the identical call succeeds by hand
seconds later — `_draw_chunk` retries refused items. If the source write is
in its refusing state, `--repair` says so and tells you to restart EasyEDA.

```bash
S=.claude/scripts; B=boards/<board>

# 0. cache symbol metrics for any NEW LCSC id (needs bridge + open scratch sheet)
python $S/schlayout.py --measure C37593 C25076 ...

# 1. plan -> IR (computes every coordinate; runs schplan self-check)
python $S/schlayout.py $B/plan.json -o $B/ir.json

# 2. OFFLINE review: SVG + every lint. Iterate here, never on the live sheet.
python $S/schpreview.py $B/ir.json -o $B/layout-preview.svg
#    -> must print "overlap lint: clean" before anything touches EasyEDA

# 2b. LOOK at it, per subsystem, against the drafting rules
python $S/schreview.py <board>
#    -> crops each block, rasterises it, scores it; http://localhost:3737/review
#    -> drive the score to 0 HERE. schpreview says "legal"; this says "good".

# 3. live draw (only after the user approves the preview)
curl -s -X POST localhost:3737/api/checkpoint -d '{"note":"pre-schgen"}'
python $S/schgen.py $B/ir.json

# 4. prove the netlist
python $S/schlint.py $B/expected.json --geom --generated

# 5. if labels/designators drifted (see gap above), re-apply both:
python $S/schgen.py $B/ir.json --repair
```

If the PADS export times out at the gateway's 30 s cap (it does on a large,
freshly written sheet), the draw still succeeded — schgen says
`VERIFY SKIPPED`. Verify offline with `schcheck.py`, retry `schlint.py`
later, and for shorts parse the document source and run
`schgen.wire_merge_lint` on the DRAWN geometry (that check needs no app).

Steps 1–2 are **fully offline and take seconds** — do all iteration there.
Serve the SVG for review at `http://localhost:3737/plan?board=<name>`
(2 s auto-reload; regenerate the SVG and open tabs update).

## Co-editing the sheet (the user edits EasyEDA directly)

**The pipeline is destructive by default: `schgen` WIPES the sheet.** Treat
the live document as a second author whose work must be read before writing.

```bash
python $S/schwatch.py status                    # ← START HERE. No bridge call.
python $S/schsync.py changes $B/baseline.json   # the same answer, but ~30 s
python $S/schsync.py diff    $B/ir.json         # plan conformance
python $S/schsync.py guard   $B/ir.json         # exit 1 if edits would be lost
python $S/schsync.py baseline $B/baseline.json  # re-snapshot (schgen does this)
```

**`schwatch status` is the cheap first question.** It reads
`.tmp/schwatch/state.json` — no bridge, no pull — and says whether the board
has unabsorbed edits. It is only as fresh as the last watcher cycle, so if it
reports "no sync yet", or the answer must be current, run
`schwatch.py once --board <b>` (one poll + full sync) or fall back to
`schsync changes`.

### Noticing edits at all: the watcher

```bash
python $S/schwatch.py watch --board <b>   # daemon: detect → mirror → publish
python $S/schwatch.py once  --board <b>   # one-shot (panel's "Check now")
python $S/schwatch.py verify              # ⚠ run once with a sheet open
```

It polls `schsync.fingerprint()` — one bridge call whose hashes are computed
*inside the app*, so ~40 bytes cross the wire and a poll is affordable every
few seconds. Only when the hash moves **and then holds still** (`--settle`,
default 6 s, so it does not fire mid-drag) does it pay for a full pull:
`live.json`, `changes.json`, `live-preview.svg` (schlive), and an append to
`edits.jsonl` — the journal, so a sequence of small edits stays readable after
`changes.json` is overwritten. Then it POSTs to the preview panel, which is
what makes the Live tab light up.

**Run `verify` after ANY change to the hashing.** It samples the fingerprint
on an idle sheet and is the only thing that catches a fingerprint which moves
on its own. It earned its place immediately: the first run on the live sheet
returned **six different hashes for six polls of an untouched document**.

Cause: the source's first record, `DOCHEAD`, regenerates `client` (a fresh
16-hex id), `updateTime` and `version` (ms timestamps) on *every serialise
call*. All three are fixed-width, so the byte length never moved — 1538508
every single time — and a length check would have missed it completely. With
that one record excluded, two reads 4 s apart are **byte-identical**, and
`verify` is STABLE across 6 polls. Everything else in the source is safe to
hash.

`--min-sync` (30 s floor) plus an automatic backoff — each sync that finds
*no* changes widens the floor — still bound the cost if a future document
turns out noisier.

Three traps this hit, all now handled, all worth not re-deriving:

- **Marker coordinates carry float noise.** The API returns
  `899.9999999999999` on one pull and `900.0000000000001` on the next.
  Markers are compared as whole tuples (unlike parts, which get a `MOVE_TOL`
  band per field), so raw floats made a diff of the *untouched* sheet report
  "37 markers added, 37 removed" — on every sync, forever, which is how a
  change detector becomes noise the user learns to ignore. `_mkey()` quantises
  to `MOVE_TOL`; the grid is 10 units, so a real move is still caught (proven:
  ULP and 0.4-unit deltas ignored, a 10-unit step caught).
- With **no document open** `getCurrentDocumentInfo()` returns
  `{documentType: -1, uuid: "tab_page1"}` and **`getDocumentSource()` THROWS**
  (HTTP 500 out of the gateway). Check the type before reading the source.
- LCSC manufacturer fields carry Chinese characters (`YAGEO(国巨)` — 80 of 593
  rows on Stratos-2). A Windows cp1252 console raises `UnicodeEncodeError`
  mid-print and kills the loop; every CLI here calls `schsync.console_utf8()`.

**`changes` (vs baseline) is the one that matters, not `diff` (vs IR).** The
IR is a LOSSY model of the sheet: it carries no values, MPNs, footprints,
mirroring or hand-placed markers, so an IR diff can only surface edits the
plan happens to model. The baseline is a full snapshot of what we last wrote,
so any edit shows up — including kinds nobody taught the script about.
`schgen` writes `baseline.json` after every successful run and `--repair`,
and its pre-wipe guard prefers it (falling back to the IR diff if absent).
Verified to catch: move, rotate, re-source, value/MPN change, footprint swap,
mirror, rename (keyed on `uniqueId`, so a rename is a rename and not
delete+add), added/deleted part, added/removed marker, wire redraw, and every
net-level gain/loss.

**Two plausibility guards keep a real edit from being buried** (the failure
mode of [[easyeda-verifier-needs-degenerate-guard]] — a snapshot that cannot
speak about something is not evidence that it was deleted):
- a field that is `None` on *every* part of one side ⇒ that snapshot predates
  the field. One `SCHEMA` row, not 593 phantom `-> None` edits.
- a section **absent** from a snapshot (`markers` missing entirely) ⇒ one
  `SCHEMA` row, not 261 `MARKER GONE`. A section that is *present but emptied*
  is still reported as the real, loud change it is — the two are deliberately
  not collapsed together.

Both were found by running the differ against a genuinely older snapshot;
`changes_structured` was then re-checked against a simulated edit set to prove
the guards suppress nothing real (14/14 classes still detected).

`schgen` **refuses to wipe** (exit 1) when the sheet holds unabsorbed edits;
`--force` overrides. Never `--force` past a diff you have not read.

### Which edits go back into the plan — and which are solver bugs

This is the judgement call; getting it wrong is how the user's work gets
reverted or the solver stays broken.

| Their edit | What it means | Do |
|---|---|---|
| value / MPN / footprint changed | a real design decision | update `plan.json` (`lcsc`, and re-run `--measure` if the symbol changed) |
| part added / deleted | design change | add/remove in `plan.json` **and** `nets`; regenerate `expected.json` |
| rewired a net | design change | update `nets` in `plan.json`, regenerate `expected.json` |
| designator renamed | naming intent | rename the part `id` in `plan.json` (ids ARE the designators) |
| **moved / rotated a part** | usually **the solver placed it badly** | do NOT hardcode the coordinate. The plan is deliberately coordinate-free. Ask what was wrong, then fix the template/block/orientation rule so the layout *computes* to what they wanted |

That last row is the important one. `plan.json` has no coordinates by design
("every clash class gets a SOLVER rule, not a hand-nudge") — so absorbing a
move as a literal x/y would defeat the architecture and rot on the next
template change. A move is a *signal*, not a value to copy.

After absorbing: recompile (`schlayout` → `schpreview` → `schcheck`), confirm
`changes` is empty for the right reason, then draw.

**⚠ There is no incremental apply yet.** `wipe:false` skips the wipe but still
CREATES every part in the IR, so on a populated sheet it duplicates
everything — it is an "add to an empty sheet" path, not a merge. Today the
only non-destructive operation is `--repair` (labels + designators). Anything
structural means a full regenerate, so absorb edits into the plan FIRST and
checkpoint before drawing. Building a real merge (create/delete/modify only
the delta) is the top outstanding item for co-editing.

**After a structural change, sync the PCB**: `importChanges()` (= Design →
Update PCB from Schematic, PCB side). See the importChanges memory — pad nets
read empty until the document round-trips.

**Prefer incremental repair over regeneration.** For a purely cosmetic drift
(labels visible, designators re-annotated) use `schgen.py <ir> --repair`,
which touches only those and never wipes. Reserve a full regenerate for
structural change, and checkpoint first either way.

**Verified reader quirks** (`schsync` normalises both; do not re-derive):
- the API READS BACK a rotation mirrored from the one passed to `create()`
  (`0→0, 90→270, 270→90`) — comparing raw values reports every vertical
  passive as "rotated" and buries the real edits;
- net-port/power/ground glyphs are components too (`subPartName ==
  pid8a0e77bacb214e`) — 261 of them on Stratos-2. Filter them out or the
  part count is 344 instead of 83;
- components come from the API (`supplierId` is absent from the document
  source); wires come from the SOURCE (`sch_PrimitiveWire.get` returned null
  for 27 of 208 ids — it is flaky, the source read is not).

## Authoring the plan

Blocks + templates + nets, **no coordinates ever**. Schema and templates:
`schlayout.py` module docstring; worked examples
`.claude/scripts/examples/555-astable.plan.json` and
`boards/stratos2-avionics/plan.json` (83 parts, 17 blocks — the reference).

- **Templates**: `central-ic` (IC centre + `side: left|right|below` columns),
  `power-chain` / `passive-row` (L→R), `connector-column` / `divider` (top→down),
  `series-tap` (series pair + branch off the midpoint),
  **`series-pass`** (a power PATH — see below).
- **`series-pass` + `flow`** — for any block current passes THROUGH: reverse-
  polarity/soft-start FETs, ORing, load switches, a half-bridge leg. Declare
  `"flow": ["VBAT_F", "VPROT_S", "VBB"]` — the nets in order — and every part
  bridging a consecutive pair becomes a STAGE. Stages run L→R; parts bridging
  the SAME pair are electrically parallel and **stack across the flow**, so
  they share both terminal rails and read as one switch. Orientation
  (rotation *and* mirror) is solved, not authored, and every stage's CONTROL
  pins are forced to escape the same way so one gate rail serves them all.
  `flow` is a statement about the circuit, not a coordinate, so it belongs in
  the plan. Laid out as a plain `power-chain` instead, four back-to-back
  P-FETs came out as a 4:1 strip with twelve markers and no visible current
  path — and passed every existing gate.
- **`"rail_bus": true`** (implied by `series-pass`) — the block's rails become
  ONE bar with ONE symbol instead of a glyph per pin. Use it for decoupling
  banks and parallel devices. It is opt-IN: turned on globally it cost the
  verified Stratos-2 sheet six routed edges and put glyphs on foreign wires.
  It also only fires when the net's pins are genuinely **collinear** — if a
  bar is impossible (decouplers in two side columns of a `central-ic`), a
  symbol per part is the correct drawing, not a defect.
- **`"satellites": "anchored"` (per `central-ic` block) places each 2-pin part
  AT the pin it serves.** The default columns stack satellites in plan order
  and centre them on the IC, so nothing sits near its pin. The router then
  joins far links with a pair of net ports and parks test pads at the column
  bottom (owner: "why are you doing it so complicated", 2026-11-29). In
  anchored mode:
  - a series part lies inline on its pin's row, with its far-net test pad or
    pull following it;
  - a FET drain/source pull stands on the pin's own axis;
  - a divider is one column through its tap.

  **Opt in per block, after a side-by-side look.** It loses on ICs with many
  satellites (a buck: a wide strip of labels). It also loses where a VCC pin
  is the bottom pin of a 10-pitch column, because the supply glyph walls off
  the rows above. Judge with `schcorpus` and by eye: schreview scored the
  owner's messy block 0.
- **`"net_names": "on-wire"` (plan level) names a 2-3 pin BLOCK-LOCAL net on its
  wire instead of on a spur port.** The corpus: 46 % of professional short nets
  are unnamed, 36 % are named on the wire and 18 % on a stub. A net that leaves
  the block keeps its port, so the reader knows to look for the other end.
  Prove it on a scratch page in EasyEDA before the first live redraw that uses it.
- **Orientation is a WEIGHTED VOTE, never a rule chain.** `_best_rot` scores
  all 8 transforms (4 rotations × mirror) against votes on each wired pin:
  **PARTNER 10** (a net partner lies this way — column neighbour, row
  neighbour, the block's IC), **RAIL 3** (supply up, ground down), **HOME 1**
  (tie-break toward 0°/unmirrored). PARTNER outranks RAIL because a
  convention violation costs a glance while a pin facing away from its
  partner costs a wire around the whole block. Add new evidence as a new
  *vote*, never as another branch that runs first — the rules genuinely
  disagree, and whichever is consulted first silently wins. Full derivation:
  knowledge/sop-schematic-style.md §5b.
- **Never write `rot` to mean "vertical".** Rotation is relative to the
  SYMBOL: 90 stands up a natively-horizontal passive and lays down a natively
  -vertical one. `C138687` is natively vertical, and a blanket `"rot": 90`
  put all seven of its instances — the whole bulk-decoupling bank — on their
  sides. Let `_rail_orient` decide: it puts the supply pin up and the ground
  pin down, and when you *do* set `rot` it only ever corrects you by 180°,
  so your axis choice survives.
- **Net classes**: `"class": "power"` or `"ground"` ⇒ the net becomes a
  flag/rail. Everything else is a signal; nets spanning blocks become net
  ports automatically. Rails are handed to the router **only** in a
  `rail_bus` block; anywhere else they still get a glyph per pin.
- **Pins by NAME** (`U1.VDD`) where the symbol has names; `resolve_pins.py`
  maps them to numbers against the measured cache. Numbers are fine too.
- **Chain what belongs in a chain.** A filter R+C that serves one channel goes
  **in that channel's column**, interleaved — not in a shared `below` row. A
  below-row sits under the block's whole union, so its members end up hundreds
  of units from their partners and the router cannot reach them. This was the
  single biggest structural rework of the Stratos-2 sheet.
- Prefer a `knowledge/blocks/` fragment (`blocks.py search/show/instantiate`)
  over designing a subcircuit from scratch.

## Standing quality rules (user directives — already solver-enforced)

Do not re-litigate these; they are requirements, and the solver implements
each one. Verify them in the preview rather than assuming.

1. **Power and ground are always SYMBOLS**, never text captions. A rail drawn
   as text is what a reviewer cannot check at a glance. And the symbol must be
   the right *kind*: a power/ground net takes a net **FLAG**
   (`createNetFlag('Ground'|'Power', …)`), a signal net takes a net **PORT**
   (`createNetPort`) — never the reverse. **This binds hand edits too**: a
   `createNetPort` on GND still reads GND in the netlist and passes every
   check while drawing a bidirectional pennant in a field of ground symbols
   (user-caught on Stratos-2, 2026-08-03). Before hand-creating any marker,
   `get()` a neighbouring one and match its `componentType` +
   `component.name` (`netflag` / `Ground-GND`). Full table:
   knowledge/sop-schematic-style.md §2.
2. **Wires stay inside their block frame.** A wire outside its box reads as a
   different module.
3. **Wire length is minimised** — no sprawling U-detours where an elbow works.
4. **Every block sits in a titled frame** saying what the circuit does.
5. **Nothing overlaps anything**: net names, designators, glyphs, bodies.
6. **Rotate the part to suit the wiring** — a 2-pin part chained to its column
   neighbour faces its partner so the run is straight (user: "it might be
   easier ... by rotating the resistor").
7. **A designator must never sit on a wire** — it reads as belonging to that
   net. Four slots + slides, chosen after routing (`repair_labels`).
8. **Crossings are NOT shorts.** A line crossing another line is fine and
   must be reproduced faithfully in EasyEDA (user, 2026-08-02). Do not
   distort a layout to avoid a crossing; only endpoint-touch and collinear
   overlap are real shorts.
9. **Every net carries exactly ONE visible name — no exceptions, no
   fallback.** EasyEDA auto-paints a net's name on EVERY wire segment of any
   net that has no marker; that is the stacked `CAN_TERM_MID` text the user
   kept catching. There is no "self-evident net" case: a fully routed net
   with no marker is exactly the one that gets spammed. `schsource` then
   hides the rest. Assert `nets with NO visible name: none` before drawing.
   **Hide the auto-labels with the ATTRIBUTE API, last:**
   `sch_PrimitiveAttribute.modify(id, {valueVisible:false})` on every wire
   attribute whose key is `Name` (it is `NET` in the document source but
   `Name` through the API — filtering on `NET` matches nothing). 369/369 hid
   and stuck. The `setDocumentSource` route is unreliable here: it enters a
   refusing state that needs an app restart, and it clobbers designators when
   the source read lagged. The app re-paints labels after the marker write,
   so this must be the LAST step — `schgen.hide_wire_labels_api()`.
10. **Two-pin parts get WIRED; only all-multi-pin groups may fall back to
    ports.** The decision is about WHAT is in the group, not just its shape —
    `_wire_group_ok()` is the entry point (user, 2026-08-05):
    - any contributing part with **≤2 pins** ⇒ **wire the group**, elbows
      allowed, best effort. "All two-pin connectors within a particular
      logical block can be interconnected directly or to other multi-pin
      connectors." Isolating an R from the C it feeds behind a facing pair of
      net ports IS the clutter — that is what this rule exists to stop.
    - **every** contributor is a multi-pin device ⇒ fall back to
      `_clean_interconnect()`, the older shape test that accepts only a
      straight RUN or a proper TEE. This is what still prevents IC-to-IC
      spaghetti (`R_ARM`/`Q1`/`PPS_STACK` reaching J1).

    "Best effort" is structural, not aspirational: the MST router already
    drops any edge it cannot route conflict-free and leaves the net
    label-connected, so marking a group wirable can never *force* a snaking
    wire — it only lets the router try. `GROUP_SPAN_SMALL` is the one
    remaining guard, against joining parts at opposite ends of a wide block.

    Measured effect of adopting this: junction spurs 3→6 on the N600 and
    7→21 on Stratos-2, with every other gate still passing.

    ⚠ Relaxing this made **captions** common enough to collide, and exposed
    that `_place_captions` had never counted **wires** as obstacles — only
    glyphs and bodies. A caption that lands on a foreign wire reads as that
    wire's name. It now scores wires (weighted above glyphs) and searches two
    axes: perpendicular across its stub AND outward along it, far enough to
    clear a whole port stem (~60 units).
11. **A node is drawn as a TEE, not a daisy-chain.** Three pins on one net
    strung down a column reads as a pass-through and leaves the net nowhere
    to put its name. Use the `series-tap` template (series pair + branch off
    the midpoint) — `knowledge/blocks/can-termination-split.json` is the
    worked example. The tee's name then rides a **junction spur**
    (`_junction_port`): a node's stubs all aim inward, so a stub-end port
    would block the very route that makes the tee visible.

## Rule-change protocol — RUN THIS, do not just remember it

Every solver rule and every gate in this pipeline is a claim about which
drawings are good. Five failure shapes have each cost real rework, and one of
them recurred *in the same session it was first written down*. Execute these
six checks for any change to a rule, a gate, or a threshold. They are cheap;
the loop is offline and takes seconds.

1. **Does it fire on the case that motivated it?**
   Break the fix, re-run, confirm the finding appears. A guard that cannot
   fail is decoration. *Caught: `WIRED-NET-DOUBLE-NAMED` excluded all flag
   nets, which excluded `VBAT_RAW` — the exact net it was written for.*
2. **Is it silent on work that is CORRECT?**
   Run it over every board in `boards/*/`, not just the one you are fixing.
   A rule derived only from the defect will flag good work, and a checker
   that cries wolf gets ignored — the whole tool dies. *Caught twice:
   marker-per-part fired on 16/17 blocks; `WIRED-NET-DOUBLE-NAMED` fired 44
   times on the correct Stratos-2 sheet.*
3. **Does it only demand fixes that EXIST?**
   A ground pad on top of a 29-pin symbol cannot move; decouplers in two
   side columns cannot share a bar. If the fix is unavailable, report `info`,
   not `warn`. And if the solver *traded* the rule away deliberately, record
   the reason and demote it (`orient_partner`).
4. **Is this the choke point, or one of N symptom sites?**
   `grep` for every path that produces the thing you are fixing before
   editing one. *Caught: rails degraded to captions at THREE sites; patching
   two left the bug alive. Fixed once inside `_label_end`.*
5. **Does anything hand-roll the structure you just extended?**
   `grep` for inline copies before adding a field. *Caught: `compile_plan`
   builds its own `netinfo` tuple instead of calling `_netinfo()`, so a 4th
   element added to the helper never reached the templates — the isolated
   function tested correct while the real compile did nothing.*
6. **Do the placer and the checker run the SAME test?**
   A placer that accepts what a gate rejects produces an unfixable loop.
   *Caught: `_junction_port` used raw segment bounds, `schcheck` inflated by
   0.5, and a glyph sitting exactly on a wire passed one and failed the
   other.*

Then, always: `schcheck.py` (both boards) → `schreview.py <board>` → **look at
the PNG**. Numbers do not show a wire through a body.

## Verified connectivity physics (measure, don't assume)

Live scratch-wire experiment, V2.2.47.7 (memory `easyeda-wire-touch-semantics`):

| Geometry | Result |
|---|---|
| Perpendicular **crossing**, interior × interior | **SAFE** — both nets survive. Costed for readability only. |
| Wire **endpoint** on another wire (T / corner) | **FATAL MERGE** — the touched wire is absorbed and **its net name is silently destroyed** |
| **Collinear overlap** | **FATAL MERGE at create time** — second `create()` returns the FIRST wire's id |

`schgen._seg_conflict` = fatal, `_seg_cross` = costed. A wire's `net` param is
a global label, so connectivity is name-driven — **but a merge REWRITES the
loser's net**, which is why geometry can still break the netlist.

## What the solver already does (don't fight it)

Full spec: `knowledge/auto-design-philosophy.md` § "The overlap-free wiring
solver". Summary, so you recognise its output instead of "fixing" it:

- **Collector rails** — every multi-pin power/port net on a part side becomes
  ONE rail with taps and ONE symbol (a 40-pin connector's 12 GNDs → one rail
  per side). Rails stack outward, smallest span nearest, and escape **past the
  outermost pin row** (an end between rows would land on a foreign tap).
- **Marker allocation** — lane × jog search against a global obstacle set:
  pin clouds, part labels, all committed wires, all pins. Longest footprint
  claims space first.
- **MST routing** for signals only, with glyph boxes as obstacles;
  MERGE 100000 / ESCAPE 400 / BOX 300 / CROSS 40 / LEN 1.
- **Rip-up repair** re-places any marker the router later collided with, and
  `repair_labels` re-picks every designator slot against the drawn sheet.
- **Chain orientation** rotates 2-pin parts to face their column partner.

Preview-only fidelity (the live symbol draws these itself): pin **legs** run
from the dot to the real body edge — a fixed-length stub leaves dots visually
detached ("pins floating away from the block") — and rotated pin **names** are
suppressed on bodies too narrow to hold them.

**Iteration law:** a new clash class gets a new *solver rule* — an obstacle, a
cost term, or a geometry law — **never a coordinate patch**. The same plan must
recompile clean from scratch.

## Debugging a clash (fast)

Do **not** eyeball the SVG. The lint names the two objects; dump provenance
offline in one script — `schpreview.synth_placed(parts, cache)` gives placement
without the bridge, then call `schgen.build_routed_wires` and print the pins,
wires, marker boxes and per-lane scores for the culprit part. That turns "why
is this overlapping" into a table in one run.

Visual crop for in-chat review (Read has no SVG renderer):

```bash
R=<scratchpad>; cp $B/layout-preview.svg $R/full.svg
echo '<!doctype html><body style="margin:0"><img src="full.svg" width="2x-viewBox-W">' > $R/wrap.html
timeout 60 "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" \
  --headless --disable-gpu --screenshot="$R/full.png" --window-size=<2xW>,<2xH> "file:///$R/wrap.html"
taskkill //F //IM msedge.exe 2>/dev/null
# crop with PIL: px = (sch_x - viewBox_x0) * 2 ; py = (-sch_y - viewBox_y0) * 2
```

Edge occasionally hangs — always wrap in `timeout` and `taskkill` between runs.

## Traps (all live-verified)

- **Collinear stub ends had NO detour candidate.** `_candidates` returned the
  straight segment alone when `ax == bx or ay == by`, so anything standing
  between two such ends had to be pierced — the router was not choosing to
  cross a body, it had nothing else to cost. Two stacked parallel devices
  whose control pins both exit upward is exactly that case: the gate bar
  joining Q7 to Q8 ran straight down through Q7. Sidestep U-detours are now
  offered for the collinear case too. Bodies are a SOFT cost (`BOX 300`), so
  the router will still pierce one if no alternative exists — check
  `WIRE-THROUGH-BODY` in `schreview`, which is where this class is caught
  offline (`schlint --geom` sees it only after the wipe).
- **A placer and its gate must run the SAME test.** `_junction_port` rejected
  a spur spot using raw segment bounds with strict inequality; `schcheck`'s
  MARKER-ON-WIRE inflates the segment by 0.5. A glyph whose edge sat exactly
  on a wire passed the placer and failed the gate — both correct about their
  own test. `_junction_port` now uses `_fat_seg` like the checker.
- **`mirror` is an x-NEGATION of the symbol's pin offsets, applied in the
  LOCAL frame before rotation** — and until 2026-08-05 nothing outside
  `schgen` read the flag. `synth_placed`/`body_corners`/`grown` all took the
  raw cache entry, so for every mirrored part the router placed wires,
  markers and obstacle boxes against coordinates the app never used.
  Measured on the live N600 sheet: Q9 (`mirror:true`, x=1535) has its gate at
  1555 and drain/source at 1525; the solver believed 1515 and 1545 — **40 and
  20 units out**, and PGATE was visibly drawn straight THROUGH the Q9/Q10
  bodies. Nothing caught it: connectivity is name-driven, so the netlist
  verified and every gate passed. `schlayout.mirrored()` / `sym(cache, part)`
  fix it at source — use `sym()`, never `cache[p["lcsc"]]`, for geometry.
  ⚠ The mirror-then-rotate ORDER is verified only at rot 0 so far; the first
  board that ships a rotated *and* mirrored part should re-measure it live.
- **`--measure` must capture pin DIRECTIONS.** A cache entry without
  `pindirs` makes the layout place symbols blind (stubs exit the wrong way,
  routing fails). Check the cache entry before trusting a new symbol.
- **`createNetFlag`/`createNetPort` DO NOT SCALE — this is a hard blocker for
  whole-sheet generation** (memory `easyeda-sch-create-cost-model`). They
  cost ~1.6 s isolated, **>7 s after ~30 markers, ~148 s on a wired sheet**.
  Three full Stratos-2 redraws died here. Draw order does not fix it
  (markers-first on a wire-free sheet stalled at 30 markers too) — the cost
  tracks how populated the target net already is, so no batch size or
  ordering makes ~240 markers reachable.
  **`.claude/scripts/schsource.py` solves this**: it emits markers as
  document-source records and writes them in ONE
  `sys_FileManager.setDocumentSource()` call (~8 s for the whole set);
  `schgen.draw()` calls it automatically. Wires and text stay incremental.
  Grammar + glyph UUIDs + the y-sign flip: memory
  `easyeda-document-source-format`. **Trap: the stream's last record has no
  trailing `|`** — append without fixing that and the write silently returns
  false.
  **…but the source write is not universally reliable, and the "does not
  scale" number is net-population-dependent, not universal** (N600,
  2026-08-05). On that document the marker append entered a refusing-state
  *variant that returns **True*** and dropped every record on reload — 120
  markers, then a single one, then a single one after an API-created glyph
  already existed, all silently discarded, while the wipe (a full source
  *replace*) worked fine. The incremental API on the same fully-wired 47-part
  sheet then created **120/120 markers in 221 s — a flat 1.6–2.1 s each with
  no degradation**. So: `add_markers` now **verifies by read-back** (a `True`
  return is not evidence), and when it cannot persist, **fall back to
  `createNetPort`/`createNetFlag` in cost-budgeted chunks (~6 per call)** and
  MEASURE the per-marker cost instead of assuming the Stratos-2 figure. The
  148 s case was a much larger sheet with far more populated nets; treat the
  cost as something to measure at run time, not a constant.
- **Wipe by source write**, never by deleting primitives one by one —
  `schsource.wipe_document()` is instant; the incremental wipe disconnected
  the EDA window on a 321-component sheet.
- **`getDocumentSource()` lags recent incremental edits.** Set designators
  and attributes AFTER the source write, re-resolving components **by
  position** (`assign_designators_by_pos`) — the write reloads the document
  and invalidates earlier primitiveIds. Skip this and the reload
  re-annotates `U?` templates into `C1/R1/...`.
- **`setDocumentSource` can enter a refusing state** — returns `false` in
  ~1 ms, even for the document's own source, with no exception. Checkpoint
  restore then silently does nothing (`{"ok":false}`). Needs an EasyEDA
  restart. Always check the boolean AND verify by read-back.
- **The PADS netlist oracle can time out** on a marker-heavy sheet (>280 s).
  Verify instead by reading wires/components back and set-comparing nets and
  designators against the IR — seconds, and it catches the same defects.
- **Chunk bridge calls by COST, never by item count** — wire 2, marker 25,
  text 1, budget 120 ≈ 10 s; the gateway kills any call at 30 s. A blind
  retry of a timed-out chunk can DUPLICATE primitives (the client gave up;
  the app did not).
- **`BridgeDisconnected` / "bridge server is not running" is often a LIE** —
  it is a client socket timeout on a slow call. Check `/health` (and
  `edaConnected`) before restarting anything; twice here the bridge was
  perfectly healthy.
- **Benchmark in the real document state.** An isolated micro-benchmark
  (flag in empty space, fresh net name) measured 1.1 s for an operation that
  actually cost 148 s in situ, and that wrong number sent a whole fix in the
  wrong direction.
- **`expected.json` goes stale silently.** It is the schlint oracle, so a
  design change (part swapped, block deleted) makes the verification
  meaningless — it will "pass" against the OLD circuit or drown you in false
  diffs. Regenerate it from the IR whenever the plan changes:
  `{net: sorted(f"{part_id}.{pin}")}` over `ir["parts"][*]["nets"]`.
- **schematic tab must be active** for every `sch_*` call (documentType 1).
- **No auto-annotation ever fires** — schgen forces designator = IR id via
  `modify()`, passing `supplierId` back or v3 clobbers it.
- **`sch_Netlist.getNetlist()` hangs the bridge** — schlint uses
  `getNetlistFile(undefined,"PADS")`.
- **`getAll(net)` on `sch_PrimitiveWire` is flaky**; `getAllPrimitiveId` and
  `get(id)` are reliable. Delete by captured id.
- **`createNetPort` and net FLAGS work; `createNetLabel`/`createNetFlag`
  from a project uuid hang.**
- **Bridge `\n`-in-string-literal bug** — use `String.fromCharCode(10)`.
- schematic bbox is **body-only** (pin stubs excluded) — union pins in.

## Gates before touching the live sheet

1. `schplan` self-check PASS (schlayout runs it automatically).
2. `overlap lint: clean` from schpreview — includes `wire_merge_lint`, which
   **must be zero**; every hit is a real short.
3. `schcheck.py` → `SOLVER REGRESSION: PASS`. It also gates the two rules the
   user had to catch by eye: `UNNAMED-NET` (a net with no marker gets its
   name painted on every segment) and `MESSY-INTERCONNECT` (a wired in-block
   group that is neither a straight run nor a tee). Run it after ANY solver
   edit — it is offline and takes seconds.
4. User has seen and approved the preview.
5. Checkpoint taken (`POST :3737/api/checkpoint`) — schgen wipes the sheet.
6. After drawing: `schlint --geom --generated` netlist diff against
   `expected.json`, **plus a read-back** of per-part designators and visible
   label count. A write's return value is not evidence (see the gap above).

**When you add a gate, prove it can fail.** Both new checks were verified by
disabling the rule they guard and confirming they fire (15 and 1 hits). The
first version of `MESSY-INTERCONNECT` looked up its predicate on `schgen` at
call time, so relaxing the solver relaxed the checker too and the test passed
vacuously — it is now bound at import.

## Related

- `knowledge/auto-design-philosophy.md` — solver spec, placement pipeline
- `knowledge/sop-schematic-style.md` — drafting conventions, review checklist
- `.claude/scripts/schcheck.py` — regression test; run after ANY solver edit

## Multi-page schematics (verified live 2026-08-19)

Declared in plan.json — `"pages": [{"key","title"},...]` + per-block
`"page": key` — and the whole chain is page-aware end to end:

- **schlayout** packs each page as its own canvas (coordinates restart at the
  origin per page; schplan's duplicate-position check is page-scoped), tags
  every part/frame with its page, and carries `pages` into the IR.
- **schgen** `ensure_pages()` creates/renames live pages to match the manifest
  (`dmt_Schematic.createSchematicPage` works headlessly and returns a BARE
  uuid string — not JSON); generation and `--repair` loop pages, activating
  each with read-back verification (openDocument returns truthy while focus
  lags). Netlist verification is whole-schematic — the PADS export covers all
  pages, so cross-page connectivity via named ports needs NO extra work.
- **schcheck** builds wires and runs every geometric gate PER PAGE (one
  canvas's coordinates mean nothing on another); netlist-level checks
  aggregate.
- **schwatch** accepts any page of the bound schematic (sibling-page check)
  and keeps a baseline PER PAGE (`baseline.json` = bound page 1,
  `baseline-<uuid8>.json` for siblings). `sync-pages --board <b>` mirrors
  every page into per-page caches (`live-<u8>.json`, `live-preview-<u8>.svg`,
  `changes-<u8>.json`) that the hub's page switcher serves instantly.
  ⚠️ The watch DAEMON still fingerprints only the active page.

## Readability rules that gate every draw (2026-08-19)

- **Ports over convoluted wires (user directive):** connectivity is
  name-driven, so a port costs nothing — if an in-block wire needs elbows
  across the block, wraps a body, or fails to route, emit ports instead of
  forcing it. (Solver backlog: automatic fallback in build_routed_wires.)
- **WIRE-THROUGH-BODY is a hard schcheck gate on ALL bodies** — own-net parts
  included; the only excused contact is a segment terminating on that part's
  own pin. The foreign-net-only version called a page clean while SD_DAT2
  wrapped around the whole SD socket.
- **FRAME-GAP validator:** any two frames closer than 60 units is a named
  compile finding — including `at`-pinned blocks, which bypass the shelf
  packer. BLOCK_PAD is 150 (stub 30 + port pennant ~70 eats 90 of air).
- **Unknown `side:` values are a hard error** — they used to silently DROP
  the part from the sheet (two pull-ups vanished; caught only by counting
  103 vs 101 placed).
- **Identical repeated blocks get identical plan entries** (Jones's
  sore-thumb rule): temp_ch2/ch3 with different nudges than temp_ch1 routed
  their tee trunks through their own parts; making them byte-identical to
  the clean instance fixed both.

## Live-run resilience (2026-08-19)

- Place chunks are IDEMPOTENT: identity (designator = IR id) is stamped at
  create, and a retried chunk skips designators already on the sheet — so a
  mid-chunk window drop costs one reconnect-wait, not the run. `ex_retry`
  polls `/health` for `edaConnected` (the app's websocket drops under
  sustained bulk-create load and self-heals with a NEW window id).
- If a single `sch_PrimitiveComponent.create` canary hangs while reads work,
  the editor is in the refusing state: restart EasyEDA (WMI
  `Win32_Process.Create`; gateway auto-connects at boot) and re-run — the
  redraw is idempotent from the IR.
- When sync-class APIs (getNetlistFile, importChanges) hang while primitive
  APIs answer: enumerate ALL `.lc_modal_dialog_box_5wCN6` nodes (hidden ones
  included) and close them before diagnosing anything else.

## KiCad target (branch `kicad`)

Same plan -> `schlayout` -> IR; the KiCad writer is `schgen_k.py --board <b>` (reads `boards/<b>/ir.json`,
writes `<b>.kicad_sch`, embeds the JLC2KiCadLib symbols, draws stubs + local labels + power symbols +
one PWR_FLAG per rail + junctions at every T, no_connect on routine NC pins, then proves
`kicad-cli` netlist == IR and ERC 0). Symbol metrics come from `kicadlib --board <b> --from-plan metrics`
(no live measuring); compile with `AGENT_CACHE_DIR=.claude/scripts/cache-kicad`. Wire physics differ
from EasyEDA: a T needs a junction and collinear overlap does NOT merge (contract E1). Human edits in
eeschema are detected by `schwatch_k`/`schsync_k` and absorbed by the unchanged `--absorb`; `schgen_k`
refuses to wipe over un-absorbed edits unless `--force`. Symbol ids are stable uuid5 so the board's
links survive a regenerate (`pcbupdate_k` syncs nets without re-placing).
`route:true` plans get the wiring solver's wires drawn in KiCad (every wire group carries a label);
`pages:[{key,title}]` + per-block `page` produce a root sheet plus one child `.kicad_sch` per page with
global labels. Netlist == plan and ERC 0 are verified on the root by `schgen_k` either way.
