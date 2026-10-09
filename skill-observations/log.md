# Skill Observation Log

Observations captured during task-oriented work. Each entry identifies a
potential skill improvement or new skill opportunity.

**Status key:** OPEN = not yet actioned | ACTIONED = skill updated/created |
DECLINED = user decided not to pursue

**Live log = OPEN items only.** Actioned/recorded entries move to `archive/log-actioned-<date>.md` at each review; `last-review-date.txt` is the date of the last sweep, and `kicadcheck.py` / `bootstrap.mjs` print the OPEN count so it cannot silently grow.

---

## 2026-09-20 (second sweep)

### Observation 51: "module by module" is decided by where a net ENDS, not by whose block it looks like

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** After the owner asked for block-by-block routing, the agent proposed "the GSM cross-block nets" and routed GSM_RX_3V3, GSM_TX_3V3 and LVL_OE. The owner: "not to make any connections between the GSM module and the U1, right? Let's finish off the connections within the module first before we do anything else. I thought we were going module by module. Get your act together."
**Skill:** `.claude/scripts/routeseq.py` (`block_nets`), `knowledge/pcb-layout-methodology.md`
**Type:** process
**Phase/Area:** Stage E routing

**Issue:** The rule was already implemented correctly -- `block_nets` classifies a net as INTERNAL only when every part carrying it is a member -- and then it was ignored in conversation. All three of those nets terminate on U1, which is `mcu_core`. Worse, routing one of them caused the exact defect the owner had complained about an hour earlier: GSM_RX_3V3 was laid as a 7.1 mm run broadside along U1's west pad column and sealed U1.2, which is GSM_TX_3V3's own pad -- **the router walled in its own next net**, and GSM_TX_3V3 then failed twice.

The same misreading nearly happened again with `LDO_EN`, which sits in the `gsm_pwr` block and looks local. Three of its pads cluster at the LDO; the fourth is Q6.3, **32 mm diagonally across the board** -- the same cross-board haul the owner had just had stripped out of the stack connector.

**Resolution:** The three nets were ripped (U1's column returned to 0 pins cut off). LDO_EN's local three were routed and locked and its Q6 leg left for the cross-block phase. The methodology now states the test explicitly: a net is internal to a module only when EVERY pin is inside it, and a block with zero internal nets is an interface block whose work is all cross-block. `routeseq --list-blocks` prints the classification; consult it rather than reasoning from a net's name.

**Principle:** When a tool already encodes the owner's rule, the failure mode left is the agent overriding it in prose. Run the classifier and read its answer; a net's NAME is not its topology.

---

### Observation 52: the pin-pitch arithmetic was right, the two numbers put into it were not

**Status:** ACTIONED (corrected 2026-09-20, same day)
**Date:** 2026-09-20
**Session context:** GSM_TX_3V3 refused to route twice; re-routing the pair together changed nothing. The column was then declared geometrically impossible. It is not.
**Skill:** `knowledge/pcb-layout-methodology.md`, `boards/*/netclasses.json`
**Type:** internal
**Phase/Area:** Stage E routing

**Issue:** U1's west column, 15 pins at a measured 0.399-0.401 mm pitch, was reported to the owner as **arithmetically unroutable, "short by 6.4 microns"**, with three priced remedies (6 mil neck-down, move the plane drops, reassign pins). The division was `clearance + width`, which is correct. The clearance put into it was **0.2032 mm**, taken from `min_trace_mil: 8` — but that field is a **width floor**, not a clearance. The board's enforced track-track clearance is `drc_matrix_mm.track_track` = **0.152 mm**, and the router's own is `fr_clearance_mil` = 6.3 mil, lower still.

Correct requirement: 0.152 + 0.2032 = **0.3552 mm**. The column clears it by ~0.044 mm.

The three router failures had an ordinary cause visible in the same data: the +3V3/+1V1 plane drops sit in the escape band, and a GSM_RX_3V3 run had been laid broadside along the column, sealing GSM_TX_3V3's own pad. A blocked band was reported as impossible geometry.

**Cost of the error:** a false "cannot" written into the methodology, a memory, and this log; and the owner asked three times to decide between three remedies for a problem that did not exist, while routing stayed stopped.

**Resolution:** methodology section rewritten to name the two fields by their real keys and to say which is which; the memory rewritten; this entry corrected rather than deleted. The dog-bone half of the original finding stands unchanged — a 0.6 mm via does need 0.81 mm between centres, so vias at 0.40 mm pitch must stagger. That is a statement about vias, not about whether traces fit.

**Principle:** A quantity that appears under several names in a config is the easiest thing in the file to substitute for itself. Clearance and width are different physical quantities; `min_trace_mil`, `fr_clearance_mil` and `drc_matrix_mm.track_track` are three different numbers and only one of them is the clearance. **Resolve each operand to the field that actually enforces it before dividing** — and when arithmetic says a board cannot be built, suspect the operands before reporting the impossibility, because a "cannot" is the one conclusion nobody re-tests.

---

### Observation 53: a checkpoint restore leaves every pour UNFILLED, and the board reads as shattered

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** After rolling back a failed tracepush, `netconnect` reported `+4V0: 11 separate pieces` stranding C44.1, C45.1, U5.34, U5.35, U6.4 and six more. A 0.184 mm capacitor move had just been made and was the obvious suspect.
**Skill:** `preview/` checkpoint restore, `.claude/scripts/copperrebuild.py`
**Type:** process
**Phase/Area:** any stage that restores a checkpoint

**Issue:** `POST /api/checkpoint/restore` writes the document source back through `setDocumentSource`. It does **not** re-run the copper fill, so every pour is present but empty until Rebuild All. Since `netconnect` unions poured fill pieces to decide connectivity, every plane-fed pad reads as stranded. Five power nets looked broken at once and a correct part move was about to be blamed.

**Resolution:** `copperrebuild.py`, then re-measure: all six power nets came back one piece (+1V1 10 pads, +3V3 43, +4V0 13, +5V 23, SIM_VDD 4, VDD_EXT 6). Recorded as a memory and in the methodology: **rebuild copper after any checkpoint restore, before measuring anything.**

**Principle:** A restore restores the DOCUMENT, not the derived state. Ask what a tool computes rather than stores, and regenerate it before trusting a measurement -- otherwise the rollback itself manufactures the evidence for the next wrong diagnosis.

---

### Observation 54: `pcb_PrimitiveFill.modify({complexPolygon})` hangs the renderer, and the app comes back having dropped unsaved work

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** Editing C45's +4V0 tab so the copper followed the capacitor after aligning it to C44.
**Skill:** memory `easyeda-fill-modify-complexpolygon-hangs`
**Type:** external
**Phase/Area:** Stage F copper

**Issue:** The call returned `{ok: true}` and the renderer never answered another API request -- not `return 7*6` -- for about 25 minutes. The bridge stayed healthy (`edaConnected: true`) throughout, so the failure looks like a bridge problem and is not one. The owner reopened EasyEDA, and it came back from the last saved state: both the C45 move and the fill edit were gone, while everything saved earlier survived.

Two smaller traps on the way: the primitiveId printed for display had been TRUNCATED to 8 characters, and passing it to `modify` gives `t.isAsync is not a function` -- the same message `modify` gives for an array argument, which sent the diagnosis in the wrong direction. And `getAllPrimitiveId(net?, layer?, primitiveLock?)` takes THREE arguments; passing the lock flag second sets `layer = true`, matches nothing, and reports 0 of 805 tracks locked on a board where 569 were.

**Resolution:** Recorded. `coppergen`'s create-then-`rebuildCopperRegion` path is known good and is the route to prefer; an in-place polygon edit should be treated as unsafe until proven otherwise, and never fired without a checkpoint and a save first.

**Principle:** A write that returns success and then stops the app answering is worse than one that fails, because the success is what gets believed. And an id shortened for a human-readable table is not an id.

---

### Observation 55: two objectives, and the workflow only iterates if BOTH are measured before and after

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** The consolidated stage E loop, after the owner twice repaired routing the gates had called good.
**Skill:** `.claude/scripts/routeseq.py`, `routequality.py`, `pinaccess.py`, `tracepush.py`
**Type:** process
**Phase/Area:** Stage E routing

**Issue:** Stage E had no feedback loop at all -- routing ran, DRC passed, and placement problems surfaced only when the owner looked at a picture. Building one exposed that a single objective is worse than none: `routequality` (detour) scores a pin-access repair as a REGRESSION, because freeing the SIM and GSM pin rows cost 4.0 mm of copper and was right. Optimising detour alone is how the rows got walled in.

Then the corrective tool broke the board: `tracepush --apply` pushed three runs whose pre-check tested pads and vias and **forgot tracks**, and DRC came back with 95 clearance errors. The copper cleared the pads it was moved away from and landed on its neighbours. Restored from the pre-push checkpoint.

**Resolution:** The loop is now: **route (block -> bus -> net) -> `pinaccess` + `routequality` -> move a part or push a trace -> re-route -> compare against the snapshot taken BEFORE.** `routeseq` runs `pinaccess` after every walk and every group run. `tracepush` checks tracks as well as pads and vias, and asks DRC afterwards rather than trusting its own prediction.

**Principle:** A loop with one objective optimises it into the other one's ground. Name every objective that the owner would notice, measure them together, and snapshot before -- a correction whose baseline came from five runs ago is not evidence.

---

## 2026-09-20

### Observation 41: the unit of routing is BLOCK -> BUS -> NET, and both extremes cost a rework

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** Routing stratos2-comms stage E. The owner: "we need to go more granular in terms of the net-by-net routing so that all the nets are routed in sequence and properly prioritized", then "route all nets within each block rather than routing the entire board at once".
**Skill:** `.claude/scripts/routeseq.py` (new), `.claude/scripts/autoroute.py`
**Type:** internal
**Phase/Area:** Stage E routing

**Issue:** `autoroute.py --tier N` hands the router a whole tier. Three failures, all measured:

1. `Completion first` is ALL-OR-NOTHING -- given 12 nets it built 27 segments, failed the set, rolled every one back, and reported success with the board byte-identical. Three runs were read as "these nets cannot reach on Top+Bottom" before the strategy was suspected.
2. A batch delta cannot be attributed: 27 routed + 1 refused arrives as `+189 lines`.
3. Later nets rip up earlier ones, because the lock that would stop them lands only at the end of the batch.

Then the OPPOSITE mistake: driven strictly net-by-net, each net of a bus takes the best path through the corridor they share and starves the ones behind it. The SIM bus joined **5 of 7** that way, leaving SIM_DATA_M and SIM_RST_M walled out of U5's pin row (U5.17 down to 1.90 mm of outward escape behind a SIM_CLK_M trace laid by the previous run). The same seven in ONE run joined **7 of 7**.

`routing-order.json` had said so all along: its per-net `method` field reads "router pass, one bus at a time (clocked)". The ladder was read for ORDER and its method column ignored.

**Resolution:** `routeseq.py`: `--block NAME` (nets wholly inside a pcbplan block), `--group` (one run for a bus), otherwise one net at a time -- each verified against live copper by netconnect and LOCKED before the next, the lock being the ratchet that makes the order mean anything. `--list-blocks` prints each block's internal vs crossing nets; a block with 0 internal nets is an INTERFACE block (lora, mcu_core) whose work is all cross-block.

**Principle:** Granularity is not monotonic. Ask what the SHARED RESOURCE is: nets that contend for one corridor must be solved together, nets that do not must be solved separately so the result can be attributed and locked.

---

### Observation 42: pin access is an objective, and the length metric scores it backwards

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** The owner sent a screenshot of the SIM area, then: "you have actually blocked off access to many of the pins"; later, after fixing it by hand, "make sure that you don't route long traces in a way in which they can cut off the pins. I moved traces away from the pins of the SIM card IC as well as the GSM IC so that I have access to the pins."
**Skill:** `.claude/scripts/pinaccess.py` (new), `.claude/scripts/routequality.py` (new)
**Type:** internal
**Phase/Area:** Stage E routing, stage B placement feedback

**Issue:** Nothing in the chain could see a pin walled in by copper.

- `escapecheck.py` asks the PLACEMENT question from a snapshot and is blind to copper by design ([[placement-gates-are-blind-to-existing-copper]]).
- DRC is content: a trace 0.25 mm from a foreign pad clears a 0.2032 mm rule and still leaves that pad unroutable.
- `routequality.py` (detour = routed / MST) would have scored the owner's own repair as a REGRESSION: freeing the SIM and GSM pin rows cost **+4.0 mm** of copper while improving SIM_CLK_C 2.60x -> 1.86x and SIM_DATA_C 2.28x -> 1.93x.

A first attempt at measuring escape took the longest of 16 rays and reported "every pad has at least 1.00 mm of escape" minutes after the owner pointed at a picture of pins walled in. For a pad in a ROW the along-the-row ray is always clear, so the maximum is meaningless.

**Resolution:** `pinaccess.py` sweeps only the OUTWARD fan (part pad-centroid through the pad, +/- 70 degrees) and splits the blame: blocked by a foreign PAD = placement is tight; blocked by a foreign TRACE or VIA = **a route cut this pin off**, a routing defect. Only unrouted pins count -- a connected pin has already taken the escape it needed. Wired into `routeseq` so it runs after every walk and every group run. The owner's repaired board scores 0 cut off, and is the reference snapshot.

**Principle:** When the owner corrects a result the gates called good, the missing thing is usually an OBJECTIVE, not a threshold. Two objectives that trade against each other both have to be measured, or optimising the one you can see silently destroys the one you cannot.

---

### Observation 43: `hand_route_first` is the only record of hand work, and its silence was read as evidence

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** Ripping up tiers 4 and 5 at the owner's request, "other than the critical ones that I did by hand". CANH/CANL were deleted. The owner: "CANBUS was actually fine. You shouldn't have removed the CANBUS."
**Skill:** `boards/<b>/netclasses.json` (`hand_route_first`), `.claude/scripts/routeseq.py`
**Type:** process
**Phase/Area:** Stage E routing, rip-up safety

**Issue:** `hand_route_first` did not list CANH/CANL, so they were inferred to be router output and deleted -- 59 tracks of the owner's own work. The inference was from SILENCE: the list only ever held nets someone had bothered to write down. Two hours earlier the agent had told the owner those nets looked hand-routed, then talked itself out of it on the strength of a file with a gap in it.

Compounding it, two lists were conflated. `autorouter.ignoreNets` was consulted as if it marked hand work; its own `_why` says it is "the 35 nets measured ONE PIECE by netconnect" -- a snapshot of what is COMPLETE. Being a snapshot, it was also STALE: it still named CANH, CANL, CAN_T1, CAN_T2, USB_CC1 and USB_CC2 as complete hours after their copper was deleted, which would have made the sequential walk skip six nets that genuinely needed routing.

**Resolution:** CAN restored (59 tracks recovered from the pre-ripup checkpoint's stored document source, extracting only the CAN records so nothing else rolled back), locked, and written into `hand_route_first` with a note: this list is the only durable record of what the owner drew, anything they hand-route lands here at the moment they say so, and it is never inferred later from segment counts or from an ignoreNets entry. `ignoreNets` is re-derived from live measurement after every rip-up.

**Principle:** A record's silence is not evidence. Before deleting the owner's work on the strength of a list, ask whether that list is COMPLETE by construction -- and if it is only complete when someone remembered, write the missing entry instead of acting on the gap.

---

### Observation 44: the router deletes copper outside its own selection, and a batch delta hides it

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** A board-wide audit run for an unrelated reason found +3V3 in two pieces. The owner: "I don't understand how 3V3 got broken."
**Skill:** `.claude/scripts/routeseq.py` (`census`/`collateral`, `settle`)
**Type:** internal
**Phase/Area:** Stage E routing

**Issue:** With `Selected Nets` set and `Existing tracks = Keep` both verified by read-back, runs still removed copper from nets nobody had selected: **37 tracks and 5 vias** over the session. One of them was C19's +3V3 plane-drop stub, which stranded the main rail's feed to U1.11 for hours. A batch run cannot notice this -- its only number is a net delta, and copper gained on the selected nets hides copper lost elsewhere.

Second defect in the same area: the poll loop treated the progress indicator disappearing as the end of the run. The board kept moving for over three minutes afterwards (872 -> 813 -> 809 -> 807 lines) while the router ripped up and re-routed. Every measurement taken in that window described a board mid-flight, and one of them was used to conclude a net could not be routed.

**Resolution:** `census()` takes tracks and vias per net in one bridge call; `collateral()` names any net other than the one being routed that lost copper, after every run. `settle()` requires no progress indicator AND unchanged counts for 4 consecutive polls. The +3V3 break was repaired with `powervias --only C19.1` (a straight stub fails: it passes 0.211 mm from C19.2's GND pad corner, leaving 0.110 mm against a 0.203 mm floor; the tool placed the via 0.75 mm east instead).

**Principle:** Measure the state you depend on at the moment you depend on it, and prefer a unit of work whose effect is a SUBTRACTION you can check. This is the third failure of the same shape in one session -- a read-back that was printed and gated on nothing, a click that reported success for a dispatch, and now a delta that hid a deletion.

---

### Observation 45: a placement change compared against a stale baseline reads as an improvement

**Status:** ACTIONED
**Date:** 2026-09-20
**Session context:** The owner: "your workflow needs to allow for these kinds of iterations where, as you are routing, you can see where the routes are getting complex and you could do better by arranging the components better."
**Skill:** `.claude/scripts/routequality.py` (`--save` / `--compare`)
**Type:** process
**Phase/Area:** Stage E routing -> stage B placement feedback

**Issue:** There was no step that turned "this route looks complex" into a number, so placement feedback depended on the owner noticing. `routequality.py` supplies it -- detour = routed length / MST over the net's own pads, scale-free, over ~1.6x the placement is the problem -- and it found the owner's observation unaided: the three worst nets on the board were the three in their screenshot, and the cause was that R22 and C39 sat WEST of J3 while the module they feed is far EAST, so SIM_DATA left the card going away from its destination and turned around.

But the first before/after was reported against a **five-runs-stale baseline** (numbers from a net-by-net route where only 5 of 7 nets were down), mixing the placement change with the bus-routing change. It read as a win; the numbers did not support one, and one net (SIM_CLK_C) had got worse.

**Resolution:** `--save` / `--compare` snapshots. The rule: capture BEFORE at the moment the route is in, or the comparison is not evidence.

**Principle:** The last step of an iteration loop is the one that gets skipped. A loop without a captured baseline does not measure the change -- it measures whatever numbers are to hand.

---

## 2026-09-16

### Observation 40: a round package's body is drawn on SILK only, and every gate measured the courtyard instead

**Status:** ACTIONED
**Date:** 2026-09-16
**Session context:** The owner looked at a render of the staged GSM block and asked "are you considering the package size, as we did in EasyEDA where we viewed the package-size layer along with keepouts?"
**Skill:** `.claude/scripts/pcbmetrics.py` (`outline_local`)
**Type:** internal
**Phase/Area:** Stage B placement, footprint geometry
**Reference file:** `.claude/scripts/pcbmetrics.py` `outline_local`

**Issue:** `outline_local` unions pad extent, `body_mm` and `courtyard_mm`. `body_mm` comes from F.Fab. For a round SMD electrolytic the JLC footprint draws the can on **F.SilkS only**; F.Fab carries a sliver:

    CAP-SMD_BD6.3-L6.6-W6.6   pads 8.84 x 1.20   F.Fab 6.20 x 1.32   F.SilkS 6.75 x 6.75   F.CrtYd 9.54 x 4.20

so the union returned **4.20 mm in y for a 6.3 mm can** and the body overhung its own courtyard by 1.28 mm per side. Every gate that reads this function — placescore, `overlapfix_k`, `pcbcompose` — was blind to it, and a neighbour seated legally against that courtyard sat inside the can. The buzzer was worse: `BUZ-TH_BD12.0` measured **10.64 x 4.18 for a 12 mm body**.

The docstring already refuses silk as a keep-out (correct: silk margin on fine-pitch SMD produced 13 false overlaps) and refuses footprint names (correct: `U2` is named `L4.5-W3.0` and sits 2.6 x 4.6, so L/W does not map to placed axes). Both objections are sound and both miss the case: a **`BD<d>` is a DIAMETER**, and a diameter is the one dimension a name can state that does not depend on how the part is turned.

**Resolution:** `outline_local` now unions a `d x d` square centred on the pad field whenever the footprint name carries `BD<d>`. C6 goes 4.20 -> 6.30 mm in y, BZ1 4.18 -> 12.00. `kicadtest` 45/45. With the correction placescore CATCHES the pair the owner saw (box 1.35 mm2) and then clears it at 0.45 mm against the real round outline — the box overstates a circle, which is exactly what `keepout_local`'s polygon path is for.

**Principle:** When a gate rejects two sources of truth for good reasons, check whether some third, narrower signal survives both objections. "Silk is not a keep-out" and "names do not give axes" are both true and neither rules out an axis-independent diameter.

---

### Observation 37: `routability.py` cannot read this board's netclasses shape, so the standing width gate has never run on it

**Status:** OPEN
**Date:** 2026-09-16
**Session context:** Placing the bench regulator on `stratos2-comms-kicad`; wanted to know whether the 40 mil `+5V` rail had a legal channel past the LDO's output cap
**Skill:** `.claude/scripts/routability.py`
**Type:** internal
**Phase/Area:** Stage B placement gating
**Reference file:** `.claude/scripts/routability.py:68`, `boards/stratos2-comms-kicad/netclasses.json`

**Issue:** `width_table()` reads `cfg["router_tiers"]["tiers"]` and a `cfg["net_tier"]` map — the EasyEDA-era shape. `stratos2-comms-kicad/netclasses.json` carries a FLAT `router_tiers` dict (`{"pwr60": {...}, "pwr40": {...}}`) plus a `classes` LIST of `{name, width_mil, nets, router_tier}`. So the gate raises `KeyError('tiers')` and exits. It has therefore never gated this board, on which every placement decision of the last three days was made. The failure is loud but it is at the wrong moment — it looks like a bad invocation, not a board that is ungated.

**Suggested improvement:** Teach `width_table()` both shapes (flat `router_tiers` + `classes[].nets` as well as the nested form), and make `routability.py` refuse with a named diagnosis — "this board's netclasses.json uses the `classes` shape and I read `net_tier`" — rather than a raw KeyError. Then run it on comms and record the result, because nobody knows what it says.

**Principle:** A gate that cannot parse a board is indistinguishable, from the outside, from a gate nobody ran. Config readers should accept every shape the repo actually writes, and name the mismatch when they cannot.

---

**2026-09-16 update:** the `KeyError('tiers')` is closed (`width_table` reads both schemas), but the gate then calls `edabridge.preflight()` and `ex()` for the board box -- it was never ported to files-first, so width-aware routability has STILL never run on a KiCad board. The port is `_board_record_box` -> outline from the snapshot and dropping `preflight()` under `KICAD_PCB`.

### Observation 38: `copy_board()` destroys a lab copy that may be newer than the board it rebuilds from

**Status:** OPEN
**Date:** 2026-09-16
**Session context:** Discovered while reconciling `boards/_lab-stratos2-comms-kicad` against the tracked board after a day of placement work
**Skill:** `.claude/scripts/autolayout_k.py` (`copy_board`), `.claude/scripts/placeloop_k.py`
**Type:** internal
**Phase/Area:** Stage B placement, working-copy hygiene
**Reference file:** `.claude/scripts/autolayout_k.py:76-80`, `placeloop_k.py:161`

**Issue:**

```python
def copy_board(src, dst):
    s, d = kb.paths(src)["dir"], kb.paths(dst)["dir"]
    if d.exists():
        shutil.rmtree(d)
    shutil.copytree(s, d, ...)
```

`boards/_lab-*/` is gitignored (.gitignore:88), as are `outputs/**` and `.tmp/`. So the lab copy is the *only* record of the placement, and any run of `autolayout_k` or `placeloop_k` **without `--apply`** silently deletes it and rebuilds from the tracked board. On comms that would have destroyed the MCU, LoRa, CAN, pocket, arm_kill, bench-power and flash work in one command — and, because the lab was a *revision ahead* of the tracked pair (USON-8 flash vs SOP-8, four 0402s vs 0603), it would also have silently reverted the design without saying so.

**Suggested improvement:** Two changes. (1) `copy_board` should refuse when the destination's `.kicad_pcb` is NEWER than the source's, unless `--force`, printing both mtimes and the part-count delta. (2) Before the rmtree, write the destination's current placement to `boards/<src>/.lab-autosave.place.json` so the work is recoverable even when the refusal is overridden.

**Principle:** A tool that rebuilds a working copy from a source must check which one is newer. "Working copy" implies disposable; a working copy that holds the only version of the work is not disposable, and the tool cannot tell the difference without looking.

---

### Observation 39: a placement seater must distinguish "no room" from "no such pin"

**Status:** OPEN
**Date:** 2026-09-16
**Session context:** Composing the 43-part GSM master block outside the outline
**Skill:** `.claude/scripts/pcbcompose.py`, `anchorplace_k.py`, `ringdesign_k.py`
**Type:** internal
**Phase/Area:** Stage B placement composition
**Reference file:** `knowledge/pcb-placement-pipeline.md` §8.7 step 4

**Issue:** Three parts reported "no legal seat" in a block that was 57 % full. The real cause was three wrong net names in the caller — C48 is on `VDD_EXT` not `+3V3`, C51 on `GSM_VRTC` not `VDD_EXT`, R12 on `LDO_EN` not `GSM_PWR_EN` — so no pose of those parts had a pad on the requested net and the search correctly found nothing anywhere. The message sent the reader to look for space, which was not the problem, and the same message would have been printed if the block really had been full.

**Suggested improvement:** Every pose search keyed on a net should first assert the part HAS a pad on that net, and on failure print the part's actual net list. Applies wherever `serves`/`net` drives a search: `pcbcompose.hug_served`, `anchorplace_k`, `ringdesign_k`, `decappull.py`.

**Principle:** Two different failures must not share one message. A search that returns nothing because the target is unreachable and a search that returns nothing because the target does not exist need different words, or the reader debugs the wrong thing.

---

## 2026-07-23

### Observation 1: New skill candidates — schematic-lint and auto-layout engines

**Status:** OPEN
**Date:** 2026-07-23
**Session context:** Research + brainstorm on improving the EasyEDA co-pilot's automatic schematic creation and PCB placement capabilities
**Skill:** New skill candidate: `schematic-lint` (verifier) and `auto-layout` (generation)
**Type:** internal
**Phase/Area:** From-scratch design generation
**Reference file:** knowledge/auto-design-philosophy.md

**Issue:** The agent has deep repair/verification skills (pcb-part-swap, pcb-bulk-select) but no capability for generating schematics or placements from scratch. Research (4-agent fan-out) converged on a proven pattern: LLM decides structure, deterministic code computes geometry, machine verifier gates the result. The full spec now lives in knowledge/auto-design-philosophy.md with a 6-step build roadmap (schlint.py first, then placescore.py, IR schema, schlayout.py, pcbplace.py, then skill wrappers).

**Suggested improvement:** Build the roadmap scripts in order; wrap as project skills once stable. schlint.py is the highest-value first step because it also verifies manual edits.

**Principle:** For generation tasks, verification tooling should ship before generation tooling — a verifier makes every workflow (manual or automated) safer immediately, and the generator can then be built against an existing quality gate.

*(2026-07-25 progress note: schematic side complete — schlint tier-1+2, schplan, schgen hardened, schlayout MVP, all verified live. Remaining: placescore.py, pcbplace.py, schlint tier-3, MST wire drawer, skill wrappers.)*

### Observation 7: Recovering a dead bridge connection from the CLI — launch EasyEDA detached via explorer.exe; the gateway auto-connects at startup

**Status:** OPEN
**Date:** 2026-07-25
**Session context:** Bridge up but `edaConnected:false` and no EasyEDA process; needed the live path for measuring symbols and the smoke test
**Skill:** edabridge.py / CLAUDE.md operating notes; complements Observation 4
**Type:** internal
**Phase/Area:** Environment recovery / session bootstrap

**Issue:** Three verified facts. (1) `Start-Process easyeda-pro.exe` from the agent's (sandboxed) shell dies instantly — the Electron process exits before showing a window; launching via `explorer.exe "C:\Program Files\easyeda-pro-3\easyeda-pro.exe"` detaches it into the user session and it survives. (2) Once the app starts with the bridge already listening, the gateway extension auto-connects with no manual Reconnect click — so "app not running" is actually the EASIEST disconnection to recover from the CLI, easier than a dropped websocket on a running app (which still needs the manual menu click). (3) `dmt_Project.createProject` returns undefined in local-projects mode both with no teamUuid and with the local folder path as teamUuid — scratch projects can't be created via API in this mode; reuse the existing "TEST 555" local scratch project for generation tests.

**Suggested improvement:** Add the explorer.exe launch + auto-connect fact to the preflight error message or CLAUDE.md so a future session doesn't conclude the live path is unavailable when EasyEDA is merely closed; note the TEST 555 project as the designated scratch sheet.

**Principle:** For a tool chain with a manual-recovery step, map which failure states are actually self-recovering — the worst-looking state (app not even running) can be the most automatable one.

### Observation 16: The fix I published was disproved by my own next test — and the real answer was an architecture change, not a parameter

**Status:** OPEN — bulk `setDocumentSource` write path not yet built. Diagnosis, corrected memory and skill traps are in place; `schgen`'s incremental draw path is known-unusable for whole-sheet generation at this scale.
**Date:** 2026-08-02
**Session context:** Three consecutive full-sheet redraws (~10 min each) failed at the marker phase, after two successive "fixes".
**Skill:** schematic-generation / schgen.py
**Type:** internal
**Phase/Area:** Live-app bulk mutation

**Issue:** Three diagnoses, two of them wrong, each confidently written up before the next test refuted it. (1) "Chunks are too big" — cost-budgeted them; still failed. (2) "Markers are slow once wires exist, so draw markers first" — measured a 1.6 s vs 148 s cliff and shipped the reordering; it stalled after 30 markers on a **wire-free** sheet, disproving the theory outright. (3) The actual behaviour: `createNetFlag`/`createNetPort` cost grows with how populated the target net already is, so ~240 markers is unreachable by incremental creates at any batch size or order. The right answer is a different write path entirely — generate the document source and write it in ONE `setDocumentSource` call, which checkpoint/restore already demonstrates loads a full document in ~3 s. Compounding it: `setDocumentSource` later entered a state where it returns `false` in 1 ms even for the document's own source, which silently broke checkpoint/restore — the safety net — leaving the sheet partially drawn.

**Suggested improvement:** State a diagnosis as a hypothesis until a test that could falsify it has run; when two successive parameter fixes fail on the same wall, stop tuning and question the architecture. Verify the recovery path still works *before* relying on it to make a risky run safe.

**Principle:** Two failed fixes in the same place is the signal to change the approach, not the constant — parameter tuning against a superlinear wall always looks like it is nearly working. And a safety net is only real if it is exercised: a checkpoint you have not verified since the state changed is an assumption, not a rollback.

### Observation 19: Parallel research subagents are a single point of failure under a shared session quota

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Researching PCB layout methodologies (pours, routing algorithms, rules automation) to synthesize knowledge/pcb-layout-methodology.md
**Skill:** task-observer (workflow pattern; applies to any research fan-out)
**Type:** open-source
**Phase/Area:** Research delegation / agent fan-out

**Issue:** Three parallel web-research subagents were launched for independent research topics. All three terminated early with "session limit" API errors, returning zero findings — the burst of parallel API traffic exhausted a shared quota. The main loop still had budget: a lean inline pass (6 targeted WebSearch/WebFetch calls against primary sources) recovered all load-bearing facts at a fraction of the cost.

**Suggested improvement:** When fanning out research subagents, (a) treat the fan-out as best-effort and always have the inline-lean-pass fallback ready: a handful of primary-source fetches (official docs, repo README/source-doc files) verifying only the load-bearing claims, with everything else drawn from existing sourced knowledge and flagged by confidence; (b) prefer fewer, tightly-scoped agents over broad parallel sweeps when quota state is unknown.

**Principle:** Parallel delegation multiplies API burn against a shared quota, so it fails all-at-once rather than gracefully. Design research tasks so they degrade to a cheap inline verification pass — verify the few facts an automation will rely on, and label the rest by evidence tier instead of re-deriving it.

### Observation 20: Locked internal data can be substituted by a public sibling artifact plus fit-verification

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Adding real vendor symbol artwork to the Plan/Live schematic renderers (schartwork.py)
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Offline rendering / data acquisition

**Issue:** The needed data (EasyEDA Pro symbol graphics) was locked behind APIs that are permission-gated, hang headlessly, or sit in encrypted project storage. The working solution fetched a DIFFERENT but related artifact (the std-edition symbol from the vendor's public API) and verified it against measured ground truth (pin coordinates from the symbol-metrics cache) with an affine fit, accepting it only at near-zero residual. All 18 fits so far were exact, proving the two artifact families are 1:1.

**Suggested improvement:** schematic-generation skill: when a rendering/geometry data source is inaccessible, look for a public sibling artifact keyed by the same id (LCSC code) and gate its use on a deterministic fit against already-measured ground truth, falling back per-item when the fit fails. Also record dead-end API probes in a memory immediately - the probe cost is the expensive part.

**Principle:** A substitute data source is safe exactly when you can verify it against ground truth you already trust, item by item, with a quantitative gate - provenance matters less than a passing fit, and the fit doubles as the alignment calibration.

### Observation 21: A fallback identity key must be applied symmetrically or it fabricates edits

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Drawing the camera-trigger addition to the live Stratos-2 schematic (schgen), then re-syncing the change watcher
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Co-editing / change detection (schsync.changes_structured)

**Issue:** Immediately after a clean, fully verified schgen run, the watcher reported "202 LOCAL EDIT(S)" - every part as both PART ADDED and PART DELETED. Cause: the part identity key falls back from uniqueId to designator when uniqueId is missing, but it was applied per-record, so the baseline snapshot (uniqueId "") keyed as "@U10" while the live pull (real ids) keyed as "gge2". No key ever matched. A field-level guard for exactly this class already existed in the same file, but it tested for None and these were empty STRINGS, and it did not cover the identity key at all.

**Suggested improvement:** schematic-generation skill, co-editing section: state that identity keying must be decided once for BOTH sides (if either snapshot lacks usable ids, both fall back to designator), and that emptiness tests must cover "" as well as None. After changing any detector, re-run the simulated-edit battery to prove each class is still caught.

**Principle:** A per-record fallback in a comparison is a silent asymmetry: each side is individually reasonable while the comparison between them is meaningless. Any defaulting inside a differ must be resolved globally before comparing - and because a broken detector fails by reporting MORE, not less, "it produced output" is not evidence it works.

### Observation 22: Relaxing a validation gate needs a reject-battery, or it silently over-rejects instead

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Fixing the Raspberry Pi Pico 2 symbol artwork, rejected because the vendor's public symbol lacks 5 test-point pads the Pro symbol has
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Offline rendering / artwork verification (schartwork.fit_to_pins)

**Issue:** A strict "every pin must exist in the source symbol" rule rejected an otherwise exact 44-pin fit over 5 extra pads, so a 49-pin MCU rendered as a grey box. Relaxing it to fit on the pin INTERSECTION with a coverage floor needed two new constants; the minimum-pairs floor was set to 3 by reflex, which would have silently rejected EVERY 2-pin passive (resistors, capacitors, inductors) on their next fetch. This was caught only because a reject-battery was run over both directions - wrong-symbol pairs that must fail AND ordinary parts that must pass.

**Suggested improvement:** schematic-generation skill, verification section: when loosening or tightening any accept/reject gate, run a battery covering both must-accept and must-reject cases, including the smallest legitimate input. Also record WHAT the gate is actually for - here identity is already guaranteed by the LCSC key, so the fit is a variant check, which is what makes a 2-sample fit legitimate.

**Principle:** Every change to a validation threshold moves two boundaries, not one. Testing only the case that motivated the change proves the new pass and hides the new failures - and an over-strict gate degrades silently (a fallback renders, nothing errors), which is exactly the kind of failure no one reports.

### Observation 23: Two self-settling steps can still fail together; settle them against each other

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Re-drawing the Stratos-2 schematic after adding the camera-trigger block; net labels reappeared on the sheet twice
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Live draw finishing steps (schgen label hiding + designator assignment)

**Issue:** Two finishing steps each had a settle loop (apply -> re-read -> retry) and each reported success, yet the sheet still ended with 412 net labels painted. They interfere in OPPOSITE directions: assigning designators makes the app re-paint per-segment net names, while the app's annotation pass overwrites designators for seconds after a redraw, so neither can simply run last. Each loop converged against its own metric and then had its result undone by the other.

**Suggested improvement:** schematic-generation skill: replace "designators go LAST" with "the finishing steps are settled AGAINST EACH OTHER" - alternate hide -> designators, then RE-READ the labels after the designator step, repeating until a full pass leaves both clean (schgen.finish_sheet). Verify by independent read-back, never by the tool's own success line.

**Principle:** Per-step convergence does not compose. When two operations each perturb the other's postcondition, verifying them separately proves nothing about the final state - the loop has to close around the PAIR, and the acceptance test has to be re-run after the last write, not after each one.

### Observation 32: A checker built only from failing examples fires on correct work

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

The first cut of `schreview.py`'s rules was written by looking at the block
the user had cropped. Every rule described something wrong with *that* block.
Run over the whole sheet it flagged **16 of 17 blocks**, including a 29-pin IC
for "28 markers for 4 parts" and a 4-pin connector for "4 markers for 1 part"
— both of which are simply what those parts need.

The fix was not to raise the thresholds; it was to re-derive each rule from
the correct case as well as the failing one:

- `MARKER-SOUP` (markers per part) → `LOCAL-NET-UNWIRED` (a net wholly inside
  a block should be drawn, because nothing outside can explain it).
- `PARALLEL-INLINE` restricted to ≥3-pin parts — a row of parallel 2-pin
  parts between two rails is the correct decoupling-bank drawing.
- `DUPLICATE-MARKER` gated on the pins actually being collinear, so it never
  demands a bus bar that is geometrically impossible.
- `RAIL-DIRECTION` demoted to `info` when the pin direction is fixed by a big
  IC's symbol — a defect nobody can fix is not a work item.

**Generalisation:** a rule should be validated against work known to be GOOD
before it ships, not only against the defect that motivated it. Otherwise the
score is dominated by false positives and gets ignored — the same failure
mode as the float-noise marker diff in `schsync` (memory
`absorb-must-also-rebaseline`). Score went 60 → 46 on calibration alone,
before a single layout change.

### Observation 33: A flag only one module reads is a latent geometry bug

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

`mirror` was carried from plan → IR → `schgen` → EasyEDA and honoured
correctly at the draw. But `synth_placed`, `body_corners` and `grown` all
read `cache[p["lcsc"]]` raw, so the **entire offline pipeline** — router,
marker allocator, obstacle boxes, preview, `schcheck` — modelled mirrored
parts unmirrored. Measured error on the live sheet: 40 units on the gate, 20
on drain/source.

It survived because the offline layer and the drawing layer never had to
agree on anything checkable: connectivity is name-driven, so the netlist
verified regardless, and the overlap lint was "clean" against the wrong
geometry. The only evidence was visual — a wire drawn through two symbol
bodies — which is exactly what no automated gate was looking at.

**Generalisation:** when one field is consumed by a subset of the modules
that model the same object, the ones that ignore it don't error — they
quietly compute a different object. Worth an explicit test that the derived
geometry *changes* when the flag is set (`schcheck._mirror_guard`, verified
to fire by disabling `sym()`). Applies to any future placement attribute:
`mirror` today, per-part scale or alternate sub-part next.

### Observation 34: Rules that disagree need weights, not an order

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

Part orientation had accumulated three independent rules — face your column
neighbour (`_chain_orient`), lie horizontal if you feed the IC
(`_column_rot`), supply up / ground down (`_rail_orient`). Each was correct
in isolation. Nothing said what happens when two of them want opposite
rotations, and on R6 in the N600 FG tach buffer they did: "face R7 above you"
vs "VREG points up".

`_best_rot` counted satisfied wants and took the first strict improvement
while iterating 0, 90, 180, 270. Both candidates scored 1, so **rot 90 won by
being tried earlier than rot 270** — the tie was broken by loop order, an
implementation detail with no design intent behind it. It chose the
convention, and the FG net then wrapped around the entire block: down out of
R6, left to the frame edge, up, and back in. The user spotted it immediately
and said to rotate R6 by 180.

The fix was not to reorder the rules or special-case the block. It was to
stop treating them as rules at all: each is now a weighted **vote**
(PARTNER 10 > RAIL 3 > HOME 1 as tie-break) into one scorer over all eight
transforms. PARTNER outranks RAIL because a convention violation costs a
reader one glance, while a pin facing away from its partner costs a wire
across the block — and the convention still decides whenever there is no
wiring evidence, which is the case it exists for.

**Generalisation:** when several heuristics can bear on one decision, an
ordered chain hides the conflict — the earliest branch wins silently and the
resulting bug looks like a layout quirk rather than a missing policy. Scoring
makes the ranking explicit, reviewable and adjustable. The tell that a chain
has this problem: a defect that disappears when you reorder the branches.

Corollary, learned the same round: **a deliberate trade must be recorded.**
When PARTNER overrules RAIL, schlayout marks the part `orient_partner` and
schreview demotes the convention finding to `info` with the reason. Scoring a
correct trade as a defect is how a warning becomes permanent noise — the same
failure as Observation 32.

### Observation 35: A net class that means two different things

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

`class: "power"` / `"ground"` was treated as one thing — "draw a symbol at
every pin, never route it". That is right for GND (22 blocks, 106 pins on
Stratos-2) and absurd for VBAT_RAW, which has **two pins** (J1.1 -> L1.1) and
came out as two facing flags with a gap between them.

Measured across both boards the two populations are completely disjoint:

| local (point-to-point link) | distributed (network) |
|---|---|
| 1-2 blocks, 2-7 pins | 4-22 blocks, 11-106 pins |

So block span separates them with a wide margin and needs no annotation.
`RAIL_SPAN_BLOCKS = 2` now decides, replacing the per-block `rail_bus`
opt-in, which was a manual override wearing the costume of a rule — the
default was "never bus", so every board needed hand-annotation to get the
obvious drawing.

**Generalisation:** when a classification drives a hard behavioural switch,
check whether the class actually has one population in it. Plot the members
against the property the behaviour depends on; a bimodal distribution means
the class is two classes and the switch is wrong for one of them.

**Second-order effect, and the reason this took three attempts:** the same
locality test is needed in TWO places — schgen (should this net be routed?)
and schlayout (should these parts turn to face each other?) — and they must
agree. It also exposed that `compile_plan` builds its own 3-tuple `netinfo`
inline rather than calling `_netinfo()`, so a 4th element added to the latter
silently never reached the templates and every rail defaulted to
"distributed". The isolated function tested correct while the real compile
did nothing. **When a helper exists to build a structure, grep for hand-rolled
copies of it before extending the structure.**

### Observation 36: A guard that could not fire on its own motivating case

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

Writing `WIRED-NET-DOUBLE-NAMED` -- "a net drawn as a wire needs exactly one
name" -- I scoped it with `net not in flag_nets` to keep distributed rails
(GND, VBB) from firing. But `VBAT_RAW`, the two-pin power link whose two
overlapping labels prompted the rule, **is** a flag net. The guard could
never fire on the defect it was written for, and it looked correct because
it reported zero on a board that had the defect.

Two distinct errors compounded:

* the first draft was scoped only by "is it wired", which fired **44 times**
  on the correct Stratos-2 sheet -- the calibrate-against-correct-work
  failure of Observation 32, repeated in the same session it was recorded;
* the correction over-tightened into a condition that excluded the target.

Both were invisible without running the two checks that now open the
rule-change protocol: *does it fire when I break the fix?* and *is it silent
on boards that are right?* Neither takes more than one command, and the
answers were unambiguous -- 0 findings vs. exactly the two expected ones.

**Generalisation:** "reports nothing" is not evidence a gate works; it is
equally consistent with a gate that cannot fire. Every new gate needs a
DELIBERATE FAILURE run -- disable the fix, watch it complain -- before it is
trusted. That is already the standing rule for `schcheck` ("a gate that never
fails is decoration"); the lesson is that it applies to every rule at the
moment of writing, not only to the suite as a whole.

### Observation 41: A DRC total that nobody breaks down is not a check

**Skill:** board-creation · **Status:** OPEN · **2026-09-16**

Every sync on the comms board printed `DRC ... 100 other error(s)` for three days. Inside: 35 `shorting_items` and 35 `solder_mask_bridge` -- the SIM800C footprint's adjacent pads physically overlapping, because the 2026-09-13 land-pattern correction wrote 1.6 x 0.8 in the ROTATED frame and left the converter's `(at x y 270)` on all 42 pads. Placescore, overlapfix, placereview and fpvalidate all said PASS: every one stops at the courtyard or at pins-vs-pads. **Rule:** print `Report.by_type()` after every write and read every type you cannot name; after any hand edit to a `.kicad_mod`, run DRC on that reference. Actioned: `fpvalidate_k.pad_overlaps()`; the tool chain's DRC line still prints only the total (OPEN: make `pcbupdate_k`/`pcbplace_k` print the breakdown).

### Observation 42: A gate that never matched the part reads green

**Skill:** datasheet-layout · **Status:** OPEN · **2026-09-16**

`dsrules` reported `9 checked, 0 failing` on every run of this board while U5 (SIM800C) and U9 (SN65HVD230) were not in its matched list: it matched on the plan's `search_query`, which a module bought by LCSC code does not have, and on the footprint name, which is the package. Then, once matched, `SIM800C-VBAT-BYPASS` (100 uF tantalum) scored itself against the 33 pF beside the same pin -- nearest is not the part the rule names. Actioned: match on the annotated value; a `ROLE` per proximity rule; `min_nf`/`max_nf` value bounds. OPEN: a rule set that matches no part on a board whose BOM contains the MPN should be printed as a failure, not silently skipped.

### Observation 43: A tool's own summary line hid a refused plan

**Skill:** pcb-placement-pipeline · **Status:** OPEN · **2026-09-16**

`pcbplace_k` refused a whole 32-part plan over one unknown key (`_why` on a note) and the pipeline ran on: tidyrows, overlapfix and the gates all reported on the UNCHANGED board, and only the DRC type list (shorting still present) gave it away. The refusal was one line in a tail. OPEN: a refused plan must be a non-zero exit that the chained calls stop on.

### Observation 44: The composer's 'stays' branch must keep the seat

**Skill:** pcb-placement-pipeline · **Status:** OPEN · **2026-09-16**

A part that keeps its pose because no seat within 0.5 mm is better must ALSO stay an obstacle for the parts seated after it, or a later part takes its spot and it is pushed out worse (C45 took C44's seat; C44 landed 11.7 mm from its pin). Same class as the greedy-order failures already logged; the fix is three words (`placed[d] = ORIG[d]`). Actioned in the probe; OPEN for the engine (`anchorplace_k`/`ringdesign_k` have the same branch?).

### Observation 45: schgen_k assigns designators it does not persist

**Skill:** schematic-generation · **Status:** OPEN · **2026-09-16**

After adding three parts, the sheet carried C56/C57/D7 but `annotation.json` said `None` until `schannotate_k --apply` ran; `pcbupdate_k` then added the parts with no `Plan ID`/`Description`/`LCSC` field and parity read 3-8 for ever. Actioned: the sync writes all fields. OPEN: `schgen_k` should refuse to draw a part whose designator is not yet in `annotation.json`, or persist it.

### Observation 46: A figure dimension is not a number until its datum is named

**Skill:** datasheet-layout · **Status:** ACTIONED · **2026-09-16**

SIM800C Fig 4 "1.05" was read as "inboard of the pad column" with the column assumed at 7.55; the column is at 8.55 (18.70 overall minus half a 1.60 pad), so the keep-out zone went on the board 1.0 mm too far inboard and dsrules called it resolved. The board-verifier caught it by re-deriving the datum from a second dimension chain. Actioned: zone corrected on both boards, rule text carries the derivation. Rule for the skill: every dimension taken off a drawing is recorded WITH its datum feature, and the datum is cross-checked against an independent chain (here the footprint's own pad coordinates) before the number is applied.

### Observation 47: A `serves` entry on a plane-net pin passes anything

**Skill:** pcb-placement-pipeline · **Status:** ACTIONED · **2026-09-16**

`pcbplan.json` had C37/R18 serving J1.3/J1.4 (GND), R17 serving U5.8 (GND), C55 serving U6.6 (GND), SW1 serving SW2.4 (GND): servescheck measured each part's own GND pad to the nearest GND pin and printed 1.8-2.8 mm PASS while the parts sat 13-33 mm from the pins they exist for. Actioned: servescheck refuses a plane-net target as an unresolved reference and says why; the six entries were re-pointed and the four far parts re-seated. OPEN: pcbplan_k should never DRAFT a serves on a plane-net pin.

### Observation 48: The DSN exporter kept the hand-route-first nets off EVERY pass

**Skill:** pcb-layout-methodology · **Status:** ACTIONED · **2026-09-17**

`dsngen_k` added `hand_route_first` to its ignore set unconditionally, so autolayout's "power (polygon)" and "critical" passes -- which name exactly those nets -- exported a DSN with ZERO routable nets. Freerouting reported "0 unrouted" and the pipeline read that as success on three comms runs while +5V, +4V0, XIN/XOUT, VREG_LX and GSM_ANT stayed open. Actioned: an explicit `--ignore` list wins; the automatic exclusion applies only to a bare call. Rule: a pass that routes 0 nets and reports success is a broken pass, not a finished one -- the importer must print "N segments on M nets" and a zero there must fail the step.

### Observation 49: A Specctra plane connects every pin of the net

**Skill:** pcb-layout-methodology · **Status:** ACTIONED · **2026-09-17**

Power pours were exported as `(plane NET (polygon ...))` so Freerouting would "route only the thin branches". A DSN plane marks every pin of that net as connected; the branches were never routed (run 2: +5V 9, +4V0 4 open after "0 unrouted"). Actioned: a routable net's filled pour is exported as protected polygon WIRING of the net, which Freerouting credits only where the copper lies.

### Observation 50: The pad model was the anchor, not the pad

**Skill:** pcb-placement-pipeline · **Status:** ACTIONED · **2026-09-17**

A custom pad's `(size)` is its anchor (0.1 mm on the USB-C shell pads); every gate that used `pad_shape` -- fanout, powerpoly, gridroute, the DSN -- saw a dot where a 0.6 x 1.3 mm GND pad is. Fanout drew a VBUS stub through it; Freerouting dropped a via on it; KiCad DRC found both (shorting_items, hole_clearance). Actioned: `kicaddoc.pads()` carries the `(primitives (gr_poly))`, `viaclear_k.pad_shape` unions them.

### Observation 51: Freerouting counts a same-net via beside its own pad as a violation, and then stops routing there

**Skill:** pcb-layout-methodology · **Status:** ACTIONED · **2026-09-17**

fanout_k's dog-bone via sat 0.05 mm off its own pad's end (legal in KiCad, same net). Freerouting's model wants the track clearance between via copper and ANY pin, so 40 vias round the RP2350 were pre-existing violations and every net through that ring was left open (+3V3 18 items). Actioned: the via keeps `vr + clearance` from its own pad too. Same family as n600 run 8 (powerpoly via arrays -> keepout discs); the general rule: whatever KiCad allows and Freerouting refuses must be either moved or exported as a keepout, never left as a via.

### Observation 52: Three rule numbers had to move for the board to route at all

**Skill:** board-creation · **Status:** ACTIONED · **2026-09-17**

(1) 8 mil class clearance vs a 0.40 mm-pitch QFN: impossible, 262 errors -- the sub-10-mil classes go to the 0.152 fab floor (the avionics conclusion, re-learned). (2) The 8 mil board minimum width vs 0.18 mm escape stubs on 0.20 mm pads: 91 errors -- stubs never below the board minimum. (3) 24 mil default width on +3V3/+1V1 through the decap ring: the router routes at the DEFAULT width and necks only at pads, so those nets could not thread the ring -- 16 mil. Stage D should run these three checks BEFORE routing: tightest pitch vs class clearance, finest pad vs board minimum width, densest ring vs default width of the rails that cross it.

### Observation 53: plancheck's outline is the EasyEDA frame

**Skill:** datasheet-layout · **Status:** OPEN · **2026-09-17**

`plancheck.py` models the board as 75 x 75 mm centred on the origin (BOARD_HALF); a KiCad plan in absolute mm reads every segment as ~117 mm off-board (74 "edge" violations on a clean plan). tracegen_k had to run `--no-plancheck` with KiCad DRC as the judge. OPEN: plancheck must read the board's own outline (kicadsnap `outline_segments_mm`).

### Observation 54: The built-in router wants a POLYLINE outline, not the line ring outlinegen draws

**Skill:** board-creation · **Status:** ACTIONED · **2026-09-18**

`outlinegen.py` draws the outline as 36 locked LINE segments on layer 11 (arcs as 8-segment polylines because `pcb_PrimitiveArc.create` lies). Every offline gate reads that, `zoomToBoardOutline()` returns true, DRC's outline rule works -- and the Auto Routing dialog closes with "Please draw a board outline first!" and routes nothing. Adding the same closed ring as ONE locked `pcb_PrimitivePolyline` (via `pcb_MathPolygon.createComplexPolygon([x0,y0,'L',...,x0,y0]).toPolygon()[0]`) satisfied it and the run went through. Actioned the same day: outlinegen draws ONE closed locked polyline (`--convert --apply` turns an old line ring into one and deletes the lines; `--status` names both forms; `--clear` deletes both), `placescore.read_outline_live()` reads polyline -> line chain -> BOARD record and dsngen imports it, so the three never disagree. stratos2-comms converted: 1 polyline, 0 lines, snapshot outline identical (36 segments, +/-37.5 mm).

### Observation 55: The Auto Routing dialog can be driven from the bridge, and forgets everything on every open

**Skill:** easyeda-ui-dom · **Status:** ACTIONED · **2026-09-18**

Route -> Auto Routing... opened by `clickEl` on the menu labels; Routing Nets radio (value 1 = Selected Nets), Existing tracks radio (1 = Keep), and the layer table's `i[class*=checkbox]` toggles all respond to `clickEl`; `Run` starts the router (progress element, then an "Auto routing completed!" toast, 2 s for 10 nets). The dialog resets to All Nets + all four layers on EVERY open and never reads the `AUTO_ROUTER` record, so the drive sets every control after opening and reads them back before Run. A single ticked layer forbids vias. Actioned: recipe in memory `easyeda-autorouter-config-is-a-doc-record` and pcb-layout-methodology 0.2; stage E of the ladder can now be run by the agent one tier at a time with the owner reviewing each.

### Observation 56: EasyEDA pours -- priority is not a tool, a hole ring breaks the rebuild, a refused create can still create, and a via must exist before the copper that meets it

**Skill:** datasheet-layout (coppergen / powervias / tracegen) · **Status:** ACTIONED · **2026-09-19**

While redoing stratos2-comms' Inner2 power regions as seven non-overlapping pours: (1) a
priority-1 +1V1 island created after the priority-2 +3V3 rail poured NOTHING (getCopperRegion:
no region) and the +3V3 fill kept the +1V1 vias inside it; readback priorities do not follow the
created value (created 2 read 1, 3 or 6 on different runs) -- the isolated test that showed
"created-1 cuts created-2" did not transfer to the real board. (2) createComplexPolygon with an
outer ring plus a hole ring creates a pour whose rebuild throws "reading 'length'"; a KEYHOLE
ring (the hole opened to the outer edge by a 0.3 mm slit) pours correctly. (3) create() refuses
with the Chinese "cannot create pour, parameters may be wrong" while the app is still rebuilding
the previous pour, and the refused call can still have created the pour; a naive retry made a
twin the app renamed IN2 -> IN3, and same-net twins never fill. (4) preserveSilos=false deletes a
fill that holds no same-net pad or via, which is why every test pour on an empty area read "no
region". (5) rebuildCopperRegion() returned the +3V3 poured object for every pour asked; the only
real rebuild is Tools -> Copper Manager -> Rebuild All through the DOM (~15 s). (6) A via created
after the tracks that meet it stays open in the DRC ledger (the track into it and the stub out of
it listed, the via not) until deleted and recreated; a via created inside an existing pour is not
wrapped until that pour is recreated. Actioned: regioncheck.py (new offline gate: non-overlap by
geometry, vias inside their own region, pads reached); coppergen waits, looks for the pour by
name, then retries; tracegen creates vias before traces; AGENTS rows for coppergen, powervias,
tracegen carry the six facts; the region plan documents the keyhole.

### Observation 57: The preview dropped a closed-polyline outline because its parser trims the closing point

**Skill:** easyeda-ui-dom / preview · **Status:** ACTIONED · **2026-09-19**

After outlinegen converted the board outline to ONE closed polyline (observation 54), the panel
reported `outline: false` and drew no board edge. `parsePolygonSource` trims a ring's closing
point (`trimClosingPoint`), so `resolveOutline` saw first != last, filed the ring with the open
fragments, found nothing to chain it to, and returned undefined. Fixed by judging closure on the
SOURCE (first and last numeric pair) in `preview/src/extract.ts`; the server was restarted (tsx
does not hot-reload). Also: the user's "cannot see the updated design" was partly a stale
extraction cache -- `POST /api/refresh` after any mutation run, every time.

### Observation 58: A plane review is three measurements, and my first two verdicts were both the tool's fault

**Skill:** board-creation / datasheet-layout · **Status:** ACTIONED · **2026-09-19**

Asked to prove the stratos2-comms power polygons had no bottlenecks, "looking at it" was not an
answer, so `planecheck.py` measures the FILLED copper: fragments, the neck (maximin widest path
over a distance transform), ampacity, IR drop in mOhm along that path, via and thermal-spoke
count per terminal, slivers. Its first two runs produced confident, wrong verdicts, and both
failures are general:

1. **A bottleneck search seeded on the pad inherits the pad's width as its ceiling.** Maximin
   Dijkstra from a pixel 0.5 mm from a region edge can never report more than 1.0 mm, so every
   route ties, the queue's pop order picks the winner, and a 5.5 mm plane was reported as a
   1.0 mm plane hugging an edge for 10 mm. Free the escape zone, search the field.
2. **The escape is not the neck.** Copper leaving a 1.27 mm-pitch TO-252 pin or a 1.1 mm-pitch
   module pad CANNOT be 60 mil wide; judging it by the run's floor condemns every correct board.
   Field and escape are separate measurements with separate verdicts.
3. And when two terminals are closer than twice the escape radius there is no field at all --
   the search has no gradient and wanders. Report those as escape-bound, give no neck verdict.

Two more semantics worth keeping: **rate heating on RMS, not the peak** (a 2.1 A / 577 us pulse
at 12.5 % duty heats like 0.74 A; the peak sets IR drop, a different test against a different
budget), and **the vias are the bottleneck, not the copper** (a 0.3 mm barrel plated 25 um is
0.024 mm2, about a 20 mil trace -- a 2 A terminal on one via is a defect nothing else reports).

With the tool honest it found two real defects on a board I had just declared good: a +5V region
edge running along the bench regulator's own input pad (0.10 mm of copper beside it) and a 1.00
mm escape at the MIC29302 output carrying 0.72 A against 0.74 A rms. Actioned: planecheck.py,
power-budget.json as an authored artifact, pass P in the stage-E chain with planecheck a blocking
gate of E and F, "Pass P" in the workflow doc, AGENTS/CLAUDE rows, the board-creation skill.

### Observation 59: "Delete this pad's drop" is a graph question, and I answered it with a radius twice

**Skill:** board-creation / datasheet-layout · **Status:** ACTIONED · **2026-09-19**

The user objected to how a topped-up terminal LOOKED -- "connecting the diode with the two wires
like that seems a little weird" -- which was fair: sizing a drop adds vias, and powervias draws
one stub per via, so the pad ended up with a 12 mil stub at one angle and a 1.3 mm stub at
another. The fix is a copper TAB (padfield.py): one rectangle off the pad holding the vias in a
row. Getting there needed four guards, and I shipped two defects before them:

1. **Deleting "this pad's old drop" by RADIUS deleted a neighbour's via.** A cap 1.36 mm away had
   its own drop inside the sweep. Fixed by walking the stub graph instead.
2. **Then the graph walk followed a real ROUTE.** Any short same-net segment counted, so from the
   inductor it walked five chained 2.4 mm segments back to the MCU and deleted the +1V1 feed I
   had deliberately preserved. A drop stub ENDS AT A VIA; a segment whose far end is not a via is
   a route. Restored from the copper record, which is why that record exists.
3. `via_ok` judges FOREIGN copper only, so two same-net vias 0.27 mm apart passed it and the DRC
   reported hole-to-hole. Hole-to-hole is net-blind; check it explicitly.
4. A thermal via ARRAY is bonded by copper, not stubs, so the chain walk saw 2 of a regulator
   tab's 9 and would have re-laid the array as a row. Count vias inside the pad, not along stubs.

The general lesson is one sentence: **"which copper belongs to this pad" is a connectivity
question, and every proximity answer to it is wrong in a different direction.** Actioned:
padfield.py with all four guards, the chain rule and the hole-to-hole check; Pass P in the
workflow gains the tab step; AGENTS, CLAUDE and boardstate carry it.

---

### Observation 60: I re-derived a clearance check four times instead of calling routecheck.py, and it was wrong four different ways

**Status:** ACTIONED
**Date:** 2026-09-21
**Session context:** stratos2-comms stage F -- connecting the last three GND pads (two crystal load caps and the RP2350 bulk).
**Skill:** `.claude/scripts/routecheck.py`, `knowledge/pcb-layout-methodology.md`
**Type:** internal
**Phase/Area:** Stage E/F, any "will this copper fit?" question

**Issue:** Every time I needed to know whether a proposed track or via cleared, I wrote the geometry inline in the analysis script. Four versions, four distinct defects, each found only after it had cost something:

| version | defect | what it cost |
|---|---|---|
| 1 | segment-to-segment distance measured to the other track's ENDPOINTS | 5 of 6 proposed "routes" actually crossed a track; caught before writing |
| 2 | pads modelled as circles of radius `max(w,h)/2` | under-measures at a corner; one stub clipped C47's own pin 1 and shipped a DRC error |
| 3 | **layer-blind** | see below -- the expensive one |
| 4 | same-net objects skipped for HOLE clearance too | 6 thermal vias created on top of 6 existing ones, 6 hole-to-hole errors |

**Version 3 is the one that mattered.** The three unreachable GND pads were each ringed by traces at about 0.25 mm -- LORA_DIO1, CAN_RX, PPS_MCU, SYS_RST_MCU, PWR_FAIL_MCU, ARM_MCU. **Every one of them was on the BOTTOM layer**, and the stub I was testing was on TOP. They could not conflict. My checker never looked at `layer`.

On that false result I told the owner the crystal could not be grounded where it was, that it needed a placement change, and that the board was over-constrained. I then **ripped PPS_MCU and CAN_RX** to clear a channel that did not need clearing, could not route PPS_MCU back, fenced the crystal with a NO_WIRES region, fenced it again smaller, and finally restored a checkpoint to undo all of it. The owner pushed back twice -- "it seems like there's enough copper around the capacitors, can you check properly?" -- and was right both times.

With the layer filter added, all three pads took a **0.90 mm stub at +0.39 to +0.56 mm clearance** on the first try. GND went to 85/85 nets in one piece.

**`routecheck.py` already had all four behaviours right** and has since before this board existed: `if not p["hole"] and p["layer"] != lay: continue`, `if s["net"] == net or s["layer"] != lay: continue`, real `seg_seg_dist` / `seg_rect_dist` from plancheck, and the board's own DRC matrix.

**Resolution:** the rule is now in the methodology: **never write clearance geometry inline.** Build the candidate as a routecheck route plan (`{"traces":[{net,layer,width,points}],"vias":[...]}`) and run `routecheck.py`. If a new question genuinely is not expressible that way, extend routecheck -- do not fork its geometry into a scratch script.

**Principle:** A check I write inline to answer one question has no tests, no history, and no second reader, so its bugs are invisible and its false NEGATIVES are indistinguishable from real physics. The repo's own gate had been debugged against real boards; mine had been debugged against nothing. **When a measurement says a board cannot be built, the measurement is the first suspect -- and if a shared tool exists for that measurement, using it is not optional.** The owner's disbelief was better evidence than my arithmetic.

---

### Observation 61: a pour that bonds 6 of 112 same-net pads means proximity is not connection

**Status:** ACTIONED
**Date:** 2026-09-21
**Session context:** same three GND pads.
**Skill:** `.claude/scripts/netconnect.py`, `knowledge/pcb-layout-methodology.md`
**Type:** internal
**Phase/Area:** Stage F copper

**Issue:** The three pads sat 0.25 mm from a 3130 mm2 GND fill. That looks connected, and the owner reasonably read the render that way. It is not: on this board the GND pour holds a clearance ring and bonds to **6 of 112** top-side GND SMD pads. Every other one is fed by an explicit stub + via -- which is why `powervias` had placed 93 drops. Under that pattern a pad with no stub, no via and no fill contact is open, however much copper surrounds it.

**And EasyEDA's DRC said the board was clean** -- 0 connection rows -- while those three pads were genuinely unconnected. Its ratsnest credits a pad sitting inside the pour's region outline, whether or not copper reaches it. `netconnect`, which unions real pads/vias/tracks/fill pieces, was right and the app was wrong.

**Resolution:** before diagnosing one pad, measure the board's grounding PATTERN -- what fraction of same-net pads the pour actually bonds to. If it is near zero, the board's contract is "every pad gets a stub", and proximity proves nothing. And **a clean DRC is not a connectivity proof**: `netconnect` is the gate, DRC is a second opinion that is generous in exactly this direction.

**Principle:** Two gates disagreeing is information, not noise. The one measuring physical copper wins over the one consulting a ledger.

---

### Observation 62: a hardcoded clearance in a second router judged routes the board rejects

**Status:** ACTIONED
**Date:** 2026-09-21
**Session context:** stratos2-comms B1 -- routing the +3V3 link that lets the Inner2 LX keep-out be applied.
**Skill:** `.claude/scripts/gridroute.py`, `.claude/scripts/plancheck.py`
**Type:** internal
**Phase/Area:** Stage E routing

**Issue:** `gridroute.py` built its obstacle field from its own `C_TT = 0.102` / `C_VT = 0.102`. `plancheck.py` carries the same two numbers as `R_TT = 0.152` / `R_VT = 0.1524`, raised on 2026-08-23 when the board's SAFE matrix cell went to 5.9843 mil -- **and plancheck's own comment describes that exact drift, for these exact constants, as a defect that shipped once already.** gridroute was never updated. The first route it returned for B1 failed `routecheck` with **5 via-track violations** at 4.39-5.39 mil against a 6.0 mil rule: the router had threaded a gap the board does not allow, by ~0.04 mm.

`netrules.py --verify` exists precisely to catch this and does catch it -- for plancheck. It cannot guard a copy it does not know about, and gridroute was that copy.

**Resolution:** `gridroute.py` now imports `R_TT/R_TP/R_VP/R_VT/R_VV/R_EDGE` from plancheck instead of restating them. Re-run at the real clearances, the search returned a route that passes routecheck 0 violations. The comment at the constants says why there is no second copy.

**Principle:** A verifier that guards one statement of a quantity certifies *that statement*, not the quantity. Before trusting "`--verify` covers this", grep for every other place the number is written down -- the drift always lands in the copy nobody wired to the check. Same family as [[one-quantity-stated-twice-always-drifts]], now three instances deep (R_VT 2026-08-22, R_TT 2026-08-23, gridroute 2026-09-21), and the tell is identical every time: a tool passes its own gate and fails the board's.

---

### Observation 63: a region declared "no tracks" that only encodes "no pours" is enforced by nothing

**Status:** ACTIONED
**Date:** 2026-09-21
**Session context:** stratos2-comms stage-G review; found by the `board-verifier` agent, not by any gate.
**Skill:** `boards/<b>/copper-sim800c-keepout.json`, `.claude/scripts/coppergen.py`, stage G
**Type:** internal
**Phase/Area:** Stage F copper / Stage G review

**Issue:** `copper-sim800c-keepout.json` declares the SIM800C's internal-RF-feed
zone with `"tracks": false, "vias": false` and a verbatim datasheet quote. The
region actually applied to the board carried `ruleType [6,7]` = NO_FILLS +
NO_POURS. **The tracks/vias half of the declaration was never encoded**, and
`EPCB_PrimitiveRegionRuleType.NO_WIRES = 5` exists and was simply not used. Two
SIM traces (1.045 mm2 of Top copper) ran straight through the module's RF feed.

**Nothing could see it.** EasyEDA DRC does not check a track against a region at
all -- it returned `[]` with both traces inside. No offline gate reads the
`tracks`/`vias` keys of a keep-out plan back against the live board. The board's
own plan file was right and the board was wrong, for days, with every gate green.

**Resolution:** ruleType set to `[6,5,7]` so the app enforces it. The general
rule: **a keep-out plan's `tracks`/`vias` flags must compile to `NO_WIRES`, and
stage G must re-read every region's ruleType against the plan that declared it.**
A declaration that no tool compiles is a comment.

**Principle:** Same family as [[a-declaration-only-the-solver-reads-decays]], one
step worse: here the declaration was read by *no* tool at all. When a plan file
carries a flag, grep for the code that consumes it before trusting that the board
obeys it -- and prefer the app's own rule engine over a gate, because the rule
engine keeps enforcing it after everyone stops looking.

---

### Observation 64: `padfield --only` deleted a neighbour's tab it was never asked to touch

**Status:** ACTIONED (worked around; tool fix open)
**Date:** 2026-09-21
**Skill:** `.claude/scripts/padfield.py`
**Type:** internal
**Phase/Area:** Stage F copper

**Issue:** `padfield --only C45.1 --apply` reported "deleted 4 via(s), 0 stub(s)
and **2 old tab(s)**" -- but only one terminal was named. It removed **C44.1's
tab and its two vias** as well, and `netconnect` immediately read
`+4V0: 2 separate pieces -- stranded: C44.1`. Restored with a second run
(`--only C44.1`), which deleted nothing and recreated the two vias at the exact
coordinates the first run had removed.

The delete scope is evidently computed from a geometric neighbourhood (the two
1210 bulk caps sit 1.34 mm apart) rather than from the named terminal, so with
`--only` the "old copper to clear" set leaks into the adjacent pad.

**Resolution:** always run `netconnect` after `padfield --apply`, never trust the
"N tab(s)" line to match the number of terminals named, and read the plan's
`delete` list before applying -- the C45 plan listed vias at y = -7.87, which is
outside C45's own pad extent (y -7.03..-4.66) and was the visible tell.

**Principle:** A tool with a `--only` flag is asserting a scope, and that
assertion is worth exactly as much as a read-back. **The cheap check that catches
scope leaks is a connectivity gate, not a careful reading of the tool's summary
line** -- `netconnect` found this in one run while the summary line said
"1 tab(s), 2 via(s)" and looked correct.

---

### Observation 65: two gates, two questions -- I acted on the quality gate as if it were the connectivity gate

**Status:** ACTIONED
**Date:** 2026-09-21
**Session context:** stratos2-comms, after the owner moved C10 in to meet `RP2350-USBOTP-DECAP`.
**Skill:** `.claude/scripts/planecheck.py`, `.claude/scripts/netconnect.py`
**Type:** internal
**Phase/Area:** Stage F copper

**Issue:** `planecheck` reported `C10.1 (+3V3) reaches the plane by NOTHING -- no
tab, no stub, no via`. I read "NOTHING" as an open circuit and repaired it. It was
not: `netconnect` had +3V3 in **one piece** the entire time, and C10.1 reached
Inner2 through a 16 mil Top run to a via 0.87 mm away. **planecheck's row is a
QUALITY criterion** -- its test walks segment ENDPOINTS out from the pad and counts
a via only where one coincides, i.e. it asks "does this pad follow the board's
stub+via convention", not "is this pad connected".

**What the mistake cost.** The "repair" put a 0.6 mm via back at (17.960, 17.979).
That spot was clear of C10.1 at its OLD position; after the owner's 0.42 mm move
the pad sits on it -- **via centre inside the pad, 67 % of an 0402 pad covered**.
An untented via-in-pad is a solder thief. I had turned a cosmetic gate row into a
real DFM defect, and every other gate stayed green: DRC 0, routecheck 0/0,
plancheck 0/0, netconnect 85/0. **The owner caught it by asking "are you saying
it's not connected to the power plane?"** -- and the honest answer was no.

**Resolution:** via and stub removed; the row is recorded as an accepted deviation
in spec 23.21 with the reason, so nobody closes it again.

**How to apply:** before repairing anything a gate reports, name the QUESTION that
gate answers. `netconnect` answers connectivity; `planecheck` answers plane-access
quality; `routecheck`/`plancheck` answer clearance. **Run the connectivity gate
first and let it decide whether there is a circuit to fix at all** -- a quality row
on a connected net is a design trade, and a trade needs the geometry re-measured at
the CURRENT placement, not the placement the convention was written for. A via
position is only valid relative to the pads that were there when it was chosen.

**Principle:** A gate's wording is not its contract. "Reaches the plane by NOTHING"
reads like an open and is not one. Related: [[a-green-exit-on-a-todo-list-gate-is-not-a-pass]]
(the inverse -- a green exit that is not a pass), and [[a-pour-may-bond-almost-no-pads]].

---

### Observation 66: measure a figure-derived keep-out to the PIN it protects, not to its transform

**Status:** ACTIONED
**Date:** 2026-09-21
**Session context:** stratos2-comms pre-export datasheet sweep.
**Skill:** `boards/<b>/copper-sim800c-keepout.json`, `coppergen.py` keepouts, stage G
**Type:** internal
**Phase/Area:** Stage F copper / Stage G review

**Issue:** The SIM800C "Keep out of Area" -- the module's internal RF feed -- was
applied **mirrored in Y about the module centre**, landing beside the unused pins
22-25 instead of pins 30-33, **7.101 mm from the GSM_ANT pin it exists to protect**.
The rot-180 transform was applied correctly; the INPUT coordinates were wrong. They
came from the datasheet FIGURE, whose Y axis runs opposite to the fetched EasyEDA
footprint's frame: the figure puts pin 33's edge at y = -6.45, the footprint has
that pad at y = +6.05.

**Everything looked right.** The plan file carried a verbatim datasheet quote, a
second careful re-reading at 200 dpi (recorded in its own `_why`), and a correct
transform. The region existed, was locked, and was in the region list. It simply
protected empty board while **75.5 % of the real zone carried copper** (11.59 mm2
of GND pour over a 33 dBm RF feed). DRC cannot see it -- it never checks a track or
a pour against a region -- and no offline gate measures a keep-out against its
subject.

**Resolution:** JSON corrected with the frame flip documented; region recreated at
the exact declared extent with ruleType [6,5,7]. **New standing check, cheap and
decisive:** for every keep-out, compute the distance from the region to the PIN,
PAD or PART named in its own `_why`. A zone that does not touch its subject is
misplaced, whatever the transform says. Run on this board it cleared the 4 M3 zones
(0.017 mm), the GSM corridor and the LX cut-out, and isolated the one bad zone in a
single measurement.

**Principle:** A coordinate transform can be verified; an input datum cannot be
verified by re-reading the same figure more carefully -- it was re-read twice here
and the sign survived both passes. **Verify a derived geometry against the physical
thing it references, not against the derivation.** Same family as
[[a-bounding-box-is-a-claim-that-is-usually-false]] and the figure-datum trap in
[[easyeda-sync-swap-migration-index]].

---

## 2026-09-22 (stratos2-comms pre-export: the owner asked for the recommendations to actually be taken up)

### Observation 67: a worst-case margin computed without TEMPCO is not a worst case

**Status:** ACTIONED
**Date:** 2026-09-22
**Session context:** stratos2-comms, answering "what the VBAT issue is and what is needed to fix it".
**Skill:** `knowledge/datasheet-reading.md` §5, `knowledge/component-layout-rules.json` (MIC29302-ADJ-EQUATION)
**Type:** internal
**Phase/Area:** Stage G review / value rules

**Issue:** §23.27 had re-derived the VBAT margin carefully and correctly *as far as
it went*: V_REF spread (1.215–1.267 V, no typical published) × resistor tolerance
(±1 %) → worst-low 3.835 V → +120 mV over the SIM800C's 3.4 V floor. It omitted the
third multiplicand. Both divider resistors are **±100 ppm/°C** and this is a
**−40 °C** high-altitude board: ±0.65 % each, **±1.3 % on the ratio** — comparable
to the tolerance term that *was* included. Real worst case: **+85 mV, not +120 mV**.

That pass had been run under the owner's explicit "verify the extraction, not just
the application" directive and had *already caught one real defect* (the 3.0 → 3.4 V
floor). It was a careful review that stacked two of three terms — which is exactly
why this is worth recording: **the missing term is invisible from inside the
calculation.** Every number present was correct and sourced.

**Resolution:** Divider re-sized (R1 220 → 232 Ω, C23009) to move the margin to the
floor: 85 → **226 mV**. `datasheet-reading.md` gained §5 with the three-term table;
`component-layout-rules.json` gained `_worst_case_must_include_tempco_2026_09_22` on
the rule that *produces* these dividers, so the next board meets it at the point of
use rather than in prose.

**Principle:** **Name the temperature range before computing any worst case.** A
spread you did not multiply in does not announce itself. Same family as
[[one-quantity-stated-twice-always-drifts]] — a correct-looking number whose error
lives outside the thing that computed it.

---

### Observation 68: a reserved DNP land must FIT a real part, or it is a comment

**Status:** ACTIONED
**Date:** 2026-09-22
**Skill:** `knowledge/circuit-support-rules.md` (new `SYS-DNP-LAND`)
**Type:** process
**Phase/Area:** Stage A schematic / Stage G review

**Issue:** `R_ANTESD` is a DNP **0402** land from `GSM_ANT_FEED` to GND, kept so an
ESD clamp could be fitted later. Asked to actually take the recommendation up, the
qualifying constraints were worked out — bidirectional, **>15 V standoff** (33 dBm
= 14.1 V peak), **<1 pF** — and the only part class that meets them is the polymer
suppressor family (PGB1010603, C10677 / C142698), which **exists only in 0603 and
larger.** The reserved option was never fittable. Nobody had checked, because a land
that is deliberately empty passes every gate by construction.

This is the second defect on the same land: B1 shipped it **populated** with a 0 Ω
jumper across a 2 W PA, because the prose said "DNP land only" and no part carried
`dnp: true`.

**Resolution:** `SYS-DNP-LAND` added — the land's footprint must fit an orderable
part of the class it reserves, that class must be named in the land's own `_why`,
and it must carry `dnp: true`. Recorded in spec §23.32 that making this option real
needs an **0603** land in a future revision.

**Principle:** An option nobody has priced is not an option. A "fit later" land is a
design commitment and takes the same footprint and sourcing check as a fitted part.

---

### Observation 69: a keep-out's LAYER SET is a physics question, and "all layers" can be the destructive answer

**Status:** ACTIONED
**Date:** 2026-09-22
**Session context:** Owner: *"Should the antenna keepout region only be on the top layer, or should all other layers also have the same keepout region for the antenna?"*
**Skill:** `knowledge/circuit-support-rules.md` (`RF-50R` sharpened, `RF-ANT-ONBOARD` added)
**Type:** internal
**Phase/Area:** Stage F copper

**Issue:** The instinct that more keep-out is safer is wrong for a feed line and
right for an inductor — and **this board carries one of each**:

| zone | layers | why |
|---|---|---|
| GSM antenna corridor | **Top only** (correct) | the feed is a 0.356 mm microstrip whose 50 Ω comes from Inner1 GND at 0.2104 mm. Clearing Inner1 makes it >100 Ω with no return path |
| L1 buck inductor | **all four** (correct) | the leakage field induces eddy currents in *any* nearby copper |

Extending the antenna keep-out to Inner1 would have been the most damaging change
available on an otherwise finished board — and it is the natural reading of the word
"keep-out". Verified the plane is in fact intact: Inner1 carries 21 routed tracks and
**none is within 16 mm** of the corridor.

**Resolution:** `RF-50R` now states the keep-out is **coplanar — the feed's own layer
only** — and names the inductor as the contrasting case. `RF-ANT-ONBOARD` added for
the one situation where all-layer clearing IS correct: a radiator actually on the
PCB. An off-board antenna on u.FL/SMA has no radiator, only a transmission line, and
a transmission line needs its ground.

**Principle:** A keep-out removes copper that something else may be *using*. Before
adding a layer to one, name what that layer's copper does for the net being
protected. Related: [[a-plane-is-judged-by-its-neck-not-its-area]].

---

### Observation 70: a component value that looks wrong may be the only value that satisfies BOTH its datasheets

**Status:** ACTIONED
**Date:** 2026-09-22
**Skill:** `knowledge/datasheet-reading.md` §5.2, `knowledge/component-layout-rules.json` (MIC29302-COUT-NEEDS-ESR)
**Type:** internal

**Issue:** C44/C45 measured **1.2 Ω ESR each** (TAJC107K010RNJ). Against the
SIM800C's 2.1 A burst that is 1.26 V across the 600 mΩ parallel pair — 3.6× the
module's entire 350 mV droop budget. It was written up as a finding "more
consequential than the divider margin", and a low-ESR swap proposed.

**Both datasheets refused it.** MIC29302A §4.1: *"extremely low-ESR capacitors may
contribute to instability."* SIM800C §4.1: *"C_A = 100 µF tantalum capacitor
(**ESR = 0.7 Ω**)."* Two 1.2 Ω parts in parallel give **0.6 Ω — deliberately landing
on SIMCom's stated target**, satisfying both constraints at once. The swap would
have destabilised the regulator to fix a number that was already right.

The board's own spec §9.2 *already said this* ("the LDO and the module happen to
constrain the same capacitor from opposite directions, and they agree") — read after
the finding was written, not before.

**Resolution:** Proposal withdrawn and recorded as REJECTED in spec §23.32 so it is
not re-raised. `MIC29302-COUT-NEEDS-ESR` gained `_the_load_sets_the_TARGET_esr`: the
rule is a FLOOR, the load states the target, parallel parts are how you hit it.

**Principle:** **Before re-valuing any passive, enumerate every part that constrains
it.** A component between two ICs has two datasheets, and optimising against one is
how you break the other. Related: [[check-the-spec-before-believing-the-failure]].

---

### Observation 71: when a geometry question can be settled by LOOKING, look first

**Status:** ACTIONED
**Date:** 2026-09-22
**Skill:** stage G review habit; `preview/scripts/capture-window.ps1`
**Type:** process

**Issue:** The logo placement had been carried as the board's one open manufacturing
unknown for two sessions — "the renderer doesn't draw image primitives" — and
reported to the owner as *"may hang 4.9 mm off the west edge"*. That figure came from
reading the stored `startX` / `startY` as the image's **centre**. The document source
names them `start`: they are a **corner**, and a rotated image pivots there. The mark
was always fully on the board, 0.92 mm inside the west edge.

The decisive check took one command — `capture-window.ps1` against the already-open
EasyEDA window, then a crop — and answered in seconds what arithmetic on an assumed
anchor convention had got wrong twice.

**Resolution:** Verified visually and closed. Anchor convention recorded in memory
[[easyeda-image-places-from-its-corner]].

**Principle:** A stored coordinate is meaningless without its anchor convention, and
the convention is rarely written down. **If the artifact can be rendered, render
it** — and when a flag rests on an assumed convention, say which convention it
assumed. Same family as [[dont-assert-live-properties-from-plan-data]] and
[[a-solvers-self-report-is-not-evidence]].

---

## 2026-09-22 (second sweep: the pincap build)

### Observation 72: a new gate's first "defects" are as likely to be its own parser

**Status:** ACTIONED
**Date:** 2026-09-22
**Session context:** First run of the new `pincap.py` on stratos2-comms.
**Skill:** `.claude/scripts/pincap.py`
**Type:** internal

**Issue:** The gate's first run reported **two errors**: `STACK_SDA_M` and
`STACK_SCL_M` "CANNOT be I2C.SDA / I2C.SCL". Both are correct on the board, and the
error line even printed the capability that satisfied the ask — `I2C1.SDA` was
right there in "It can be: SPI0.SCK, **I2C1.SDA**, UART0.CTS, PWM, PIO, GPIO".

The cause was the family/instance splitter: `^([A-Za-z_]+)(\d*)$`, which assumes a
peripheral family is letters followed by trailing digits. **`I2C` has a digit in the
middle of its name.** The regex fails outright on both `I2C` and `I2C1`, so `norm()`
fell through to its "unparsed" branch, the ask normalised to family `I2C` and the
capability to family `I2C1`, and they never compared equal. Every I²C question
matched **nothing**. SPI/UART/ADC all worked, which is why it looked like a board
problem rather than a tool problem — the failure was confined to exactly the family
whose name is irregular.

**Resolution:** families are now derived from the capability table itself
(`_formulas` + `_no_hardware` keys) and the split tries the whole head first, then
strips trailing digits only if the remainder is a known family. Fixed, then
**negative-tested** — ADC claimed on a pin with no ADC, and a role mismatch (GP10 is
`I2C1.SDA`, not SCL) — because a gate that only passes on correct work has proved
nothing (`verify-a-new-rule-against-correct-work-not-just-the-defect`).

**Principle:** **a new gate's first failures are as likely spec-or-parser as real**
— already recorded as [[check-the-spec-before-believing-the-failure]], and this is
the sharpest instance yet, because **the tool printed the evidence that refuted its
own verdict in the same line**. When a checker reports a defect, read its own
output for the contradiction before touching the board. And when splitting
`NAME<instance>`, never assume the name is alphabetic — derive the names from data.

---

### Observation 73: "I saved it" is a claim about a keystroke, not about the file

**Status:** ACTIONED
**Date:** 2026-09-22
**Session context:** Owner: *"okay, I've saved it. Commit everything to Git."*
**Skill:** board-creation skill (ending a board), `boardstate` handoffs
**Type:** process

**Issue:** The `.eprj2`'s `LastWriteTime` was **11:21:36**. It was 13:39. The
silkscreen (`STACK BUS v1.5` + the bottom-face pin-1 mark) and two lock repairs had
been applied between **13:20 and 13:26**, so none of it was in the file. Had the
commit gone ahead on trust, the repo would have recorded a board state that did not
include the ICD silkscreen it was being committed to satisfy.

Nothing was lost — the live document still held all of it (13 strings, 13/13 locked,
regions 14/14, fills 10/10), confirmed by reading the board before saying anything.
An earlier save in the same session *had* worked (11:21 matches the R1 swap), so the
habit is not unreliable; **this particular keystroke did not reach the application**.

**Resolution:** checked the file's mtime against the wall clock before committing,
said so, and asked for the save to be repeated rather than committing a stale
artifact or "helpfully" saving it (writing the `.eprj2` is an owner gate the
plan-guard hook enforces).

**Principle:** **a write is not evidence, only a later read is — and that applies to
actions the OWNER reports, not just the agent's own.** Not a matter of trust: the
owner presses the key, the *application* decides whether to write, and the two can
differ silently. The check is one `stat` against the clock and costs nothing.
**Before committing any artifact whose freshness matters, compare its mtime to when
the work was done.** Related: [[a-solvers-self-report-is-not-evidence]],
[[dont-assert-live-properties-from-plan-data]].

## 2026-09-30 (stratos2-comms-v2: 209-part redraw)

### Observation 74: a cosmetic primitive aborted a redraw before its net markers

**Status:** ACTIONED
**Date:** 2026-09-30
**Session context:** V2 redraw after the B4377 SAW + TPS62933 bench-buck changes.
**Skill:** schematic-generation, `schgen.py`
**Type:** tool defect

**Issue:** `sch_PrimitiveText.create` returned null for the last 12 of 32 block titles, late in a
209-part draw in which every part and wire had drawn. `schgen` counted those as DRAW ERRORS and
exited before the marker write, designators and label thinning, leaving a wired sheet with no net
symbols. A frame or title carries no connectivity.

**Resolution:** `draw_frames` retries each rectangle and title once after 600 ms; whatever is still
refused is printed as a warning and the run continues. The first patch left a duplicated `for (`
header in the generated JS, which cost a wiped sheet and a run on an HTTP 500. The generated JS is
now checked with `node --check` before a live run.

**Principle:** separate the errors that change the netlist from the ones that change the picture;
only the first may abort a destructive run. And **syntax-check generated JS offline** before a
live draw that wipes the sheet first.

## 2026-10-03 (stratos2-comms-v2: bench buck placement review)

### Observation 75: the hub turned already-axis-aligned pads a second time

**Status:** ACTIONED
**Date:** 2026-10-03
**Skill:** `boardview_k.py --snapshot` (the hub's EasyEDA board render)
**Type:** tool defect

**Issue:** for a part missing from the footprint cache, the snapshot fallback drew each pad at the
part's rotation. EasyEDA snapshot pads (`placescore._pad_mm`) are already the axis-aligned box, so a
90-degree SOT-583 (U14) and SC-70 (U15) drew their pin rows as two solid bars -- a pin-level review
of the buck was impossible from the hub.
**Resolution:** angle 0 when the pad has no `rot_deg` (EasyEDA); kicadsnap's absolute angle unchanged.
Same class as the double swap fixed in the placement checkers on 2026-10-02.

### Observation 76: routecheck and plancheck judge every net at the board-wide 6 mil

**Status:** ACTIONED (2026-10-03, same session)
**Date:** 2026-10-03
**Skill:** `routecheck.py`, `plancheck.py`
**Type:** gate blind spot

**Issue:** both score a plan with plancheck's global DRC matrix (R_TT/R_TP/...), not the net-class
clearances in `netclasses.json`: a TPS62933 switch-node segment 6.19 mil from the BST pin was a
"note", while pwr-buck needs 8 mil. Separately, plancheck's default `--pads .tmp/all-pads.json` was
a 2026-09-19 file from another board: it reported pads (net +5V, BENCH_3V3) that do not exist there.
**Workaround used:** inflate every 8-mil-class trace/via by 2 mil a side and re-run routecheck (the
6 mil check then equals 8 mil against live pads); `--pads` an empty list so plancheck judges only the
plan against itself (for a pair where BOTH nets are inflated the proxy demands 10 mil -- read those by hand).
**Fix wanted:** per-class clearance (max of the two classes) from `netclasses.json` in both, and
plancheck refusing a pads file older than the board's snapshot.
**Actioned:** `routecheck --board <b>` takes each pair's net-class clearance from `netclasses.json` (max of the
two, matrix as the floor) and prints which rule set it used; a synthetic +3V3 via 7 mil from a BENCH_3V3 pad
passes without `--board` and FAILS with it. routecheck also prints its geometry cache's age and re-reads the live
board past 15 min (the cache is not refreshed by placement writes). plancheck warns when its pads file is > 24 h old.

**Principle:** a clearance gate must say WHICH rule it applied and HOW OLD its picture of the board is -- "0
violations" from a global-minimum check on a cached snapshot is two unstated assumptions, and both were false here.

### Observation 77: a vendor layout reproduced "near" is not the vendor layout

**Status:** ACTIONED
**Date:** 2026-10-03
**Skill:** placement (staging composer, rigid-tile fit), `dsrules.py`
**Type:** gate blind spot / method

**Issue:** the TPS62933 bench buck tile was composed from TI's Fig. 12-2 and every satellite measured "near" its
pin -- yet the 0.1 uF EMI cap sat half a pitch off (its VIN pad over the GND pin), the 10 uF was 2.3-2.7 mm out,
and the output caps formed a row past the inductor so their GND return was 7.2 mm from the input caps'. No gate
ran: dsrules had no TPS62933 entry. The LM66100's pose was then chosen on its VIN gap alone and boxed its only
VOUT pin in (via 6.1 of 8 mil) -- pin 3, which looked like a second output, is CE.

**Resolution:** a pad-edge audit against the datasheet's own layout bullets (`.tmp/bench-fit/benchaudit.py`),
recomposition to TI's topology (CIN straddling VIN/GND, COUT beside the inductor sharing CIN's GND), keep-clear
zones for every pin's escape in the tile search, and a DRAFT of the critical copper proven with routecheck at
class clearance before anything was written. dsrules now carries TPS62933 + LM66100 rule sets, verified to fail
the first placement and pass the corrected one.

**Principle:** judge a power stage by its LOOPS and its pins' escapes, not by satellite distances -- and prove a
placement routable by drafting the copper and running the live clearance gate on it, not by measuring gaps.

### Observation 78: an RF via-room check that saw pads but not copper

**Status:** ACTIONED
**Date:** 2026-10-03
**Skill:** `rfcheck.py` P1/P2/P5
**Type:** gate blind spot (caught by the owner's eye)

**Issue:** the OpenLST block was placed with rfcheck green; the owner saw its east end sitting over the bottom-layer
SPI/LoRa column. P2 (a via per RF GND pad) and P5 (stitch sites) tested candidate vias against PADS only -- a via is
on every layer, so existing tracks and vias of other nets on Inner1/Inner2/Bottom are obstacles too. With them
counted, two CC1101 decaps had no legal GND via and the east end's stitch gap was 8 mm.
**Resolution:** P1/P2/P5 sites must clear existing other-net copper on all layers (tracks + vias, 8 mil); the block
moved 150 mil west (now 52/52, clear of every bottom track).
**Principle:** a via site is judged against copper on EVERY layer it pierces -- the same lesson as the pull-up via
drops, now in the gate rather than in one search.

### Observation 79: an aggressor x victim crosstalk review missed victim x victim

**Status:** ACTIONED
**Date:** 2026-10-03
**Skill:** RF / crosstalk review (`.tmp/rfreview/review.py`)
**Type:** method gap

**Issue:** the review paired aggressor nets (SPI, QSPI, USB, switch nodes) with victims (PPS, resets, RF) and flagged
SPI0_MISO beside PPS. Fixing it showed PPS itself running 24 mm beside the MCU reset at a 0.15 mm edge gap -- a GNSS
PPS edge is fast even at 1 Hz, so a "victim" can be the aggressor of another. The first reroute of RST_ASSERT then
landed 7.9 mm beside SPI0_MOSI; re-running the same review caught it.
**Resolution:** column re-spread; a keep-apart penalty in the router; review re-run after every fix.
**Principle:** classify nets by EDGE RATE, not by function -- any net with fast edges is an aggressor to any
high-impedance or edge-sensitive neighbour -- and re-run the review on the fix, because a reroute moves the coupling
rather than removing it unless the router is told what to keep away from.

### Observation 80: dsngen shipped no plane-net copper; a raster that rounds outward seals 0.4 mm escapes

**Status:** ACTIONED (dsngen); OPEN (promote the exact-raster router out of .tmp)
**Date:** 2026-10-04
**Skill:** `dsngen.py`, `regioncheck.py`, routing on a dense fine-pitch board (`.tmp/autoroute/miniroute.py`)
**Type:** obstacle-set gap + solver resolution bug

**Issue:** (1) `dsngen` exported existing copper only for ROUTABLE nets, so with `--planes "GND,+3V3,..."` every GND
drop, rail stub and plane via (259 segments, 175 vias on stratos2-comms-v2) was invisible to Freerouting. (2) A grid
router that drew obstacles with PIL rectangles/lines rounded each one outward by up to a cell, which closed every
0.4 mm-pitch QFN pin channel: 8 RP2350 nets reported "no path" that existed. (3) Seeding a net from its existing copper
as ONE piece called CANH finished while its header end and its transceiver end were two pieces. (4) `regioncheck
--vias` could not read the coppersnap via format (`{net,x,y,r}`).
**Resolution:** dsngen now ships plane-net tracks as keepout polygons and plane vias as keepout circles; regioncheck
reads both via formats; the router rasterises at cell centres (numpy distance), labels existing copper into pieces
(joined through vias / TH pads) and treats unjoined pieces as targets. Freerouting still scored 12 unrouted / 622
violations here (the existing fine-pitch copper sits under its clearance model) and EasyEDA's router added 2 segments
and rolled the rest back -- the deliberate clearance-exact router routed everything that physically fits.
**Principle:** an obstacle export or raster is part of the gate -- check it reproduces the board (counts per class) and
that it is EXACT at the pitch that matters, before reading "no path" as a placement fact.

### Observation 81: a pin swap whose verify counted stubs, not markers, shipped a merged net

**Status:** ACTIONED
**Date:** 2026-10-04
**Skill:** `netmove.py` (new `--swap`), `edacheck.py`, board identity on a Save-As copy
**Type:** unverified write + verify blind spot + identity ambiguity

**Issue:** (1) `netmove` could not swap two pins: it refuses a target that carries a net, and the spare-pin detour's
plan edit is a text replace that also rewrites the spare's no-connect entry and history lists. (2) The first `--swap`
apply (stratos2-comms-v2, U1.35 <-> U1.37) ran modify-wire then `delete(port)`: both old net ports survived while every
return looked fine, so each stub carried TWO names and schlint found STACK_PRES_MCU merged into FEM_LNA_EN_MCU. The
tool's own VERIFY passed -- it counted stubs per pin, and a stub count cannot see a second marker. The same `delete(id)`
issued alone a minute later returned true and took. (3) The recreated ports were hard-coded `BI` in a sheet where every
port is `Netport-IN`. (4) The PCB write's loss check reported "DESTROYED 2" for two USB_DM segments EasyEDA merged
into one straight run between the same endpoints (a 6 um kink) -- a count, not evidence of loss. (5) v2 shares v1's
document uuids (Save-As), so a uuid-only `board.json` cannot say which board is open; edacheck let the last-sorted win.
**Resolution:** `--swap` renames each pin's stub in place and recreates its port (no geometry moves), swaps the two
PAD_NET strings in one write, edits plan/expected/ir structurally. `restub()` deletes the old port FIRST, reads it back,
retries once, and stops before the PCB write if it survives; ports are recreated with the old marker's direction; the
swap verify requires exactly one marker per stub carrying the wanted net. `board.json` takes `projectUuid`; netmove
refuses a mismatched project and edacheck narrows shared uuids by the open project.
**Principle:** verify the property that would be WRONG, not a proxy: a short between two labels lives in the marker
count on the wire, so count markers. And diff a loss counter's primitives before believing or dismissing it.

### Observation 82: a synchronous DOM click held the bridge reply; the tool called it "could not open"

**Status:** ACTIONED
**Date:** 2026-10-04
**Skill:** `copperrebuild.py` (Tools > Copper Manager > Rebuild All through the DOM)
**Type:** tool failure misread as an app state

**Issue:** three runs printed "could not open the Copper Manager: None". The window was visible and focused and a
100 ms timer took 102 ms, so nothing was throttled; the DOM helpers worked. The injected script's synchronous
`clickEl(tools)` did not return before the bridge's 30 s limit, so the request failed with HTTP 500 and the tool
reported `None` as if the menu were missing. The same click scheduled with `setTimeout(() => clickEl(el), 0)` opened
the menu at once, and the full open + Rebuild All + close sequence then ran clean.
**Resolution:** every click in OPEN_JS / REBUILD_JS is deferred and the script waits on its own timer.
**Principle:** when a UI call times out, separate "the script never returned" from "the element is not there" before
believing the message -- they print the same `None`.

### Observation 83: a "short" through pad holes that the drill file never contains, and post holes no pad query can see

**Status:** OPEN (gate change proposed)
**Date:** 2026-10-05
**Skill:** board-verifier stage-G sweep; `review-2026-10-05-prefab.md` B1
**Type:** false blocking finding from reading the model instead of the manufacturing output

**Issue:** the sweep reported J4 (USB-C, `USB-C_SMD-TYPE-C-31-M-12_1`) as a board-killing short:
- four Top-only power pads carry a 0.36 mm `metallization:true` hole;
- the Inner1 GND, Inner2 +3V3 and Bottom GND pours cover each drill 100 %.

It also reported that the HRO locating-post holes were missing. The agent re-measured the pads and the pour coverage
(both true), endorsed the finding, added two NPTH holes and six keep-out regions, and called it the top blocker.

The exported Excel/Gerber says otherwise:
- `Drill_PTH_Through.DRL` has NO hit at those pads. EasyEDA's generator does not drill a hole defined on a single-layer SMD pad.
- `Drill_NPTH_Through.DRL` already held the two Ø0.60 post holes at (±2.900, 31.560). They are footprint "Slot Regions", invisible to `getAllPinsByPrimitiveId` / `pcb_PrimitivePad`.

The added holes duplicated them exactly and were the only DRC rows on the board.

**Resolution:** the duplicates and keep-outs were removed; B1 was withdrawn in the review and the fab README.

**Proposed:** a fab-truth check that exports to scratch (`mfgexport --out .tmp/... --no-archive`) and judges hole
findings against the drill files, and copper findings against the Gerbers, before any finding is called blocking.

**Principle:** a manufacturing defect is a property of the MANUFACTURING FILES. Verify it there. Two true model facts
(the pad has a hole; the plane covers it) composed into a false fab claim, because the step between the model and the
film was assumed, not read.

### Observation 84: an occluded EasyEDA window freezes setTimeout; every DOM tool then reports "None"

**Status:** ACTIONED (workaround), tool change proposed
**Date:** 2026-10-05
**Skill:** `copperrebuild.py` and every DOM-driven tool

**Issue:** after the owner switched back to VS Code, `copperrebuild` printed "could not open the Copper Manager: None"
three times. A bare `await setTimeout(200)` did not resolve within the bridge's 30 s.
- `document.visibilityState` was `hidden` although the window was neither minimized nor invisible. VS Code fully covered it, and Chromium's native occlusion tracking treats a covered window as hidden.
- API calls with no timer kept working, so it looked like an app fault.

**Resolution:** `SetWindowPos(hwnd, HWND_TOPMOST, ..., SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE|SWP_SHOWWINDOW)` made the
document visible without taking keyboard focus. Rebuild All, DRC and the export then ran.

**Proposed:** a 200 ms timer probe in edacheck and in each DOM tool, which names the cause ("EasyEDA window
hidden/occluded") instead of printing None.

### Observation 85: creating a track that overlaps a same-net collinear track splits the old one; deleting it leaves a stub

**Status:** OPEN
**Date:** 2026-10-05
**Skill:** ad-hoc track replacement (the +5V Inner2 edge-track shift)

**Issue:** this order left two 0.15 mm dangling stubs at the old corner points:
1. new segments created first;
2. the 13 old ones deleted by id.

EasyEDA had split each old vertical segment where the new collinear one overlapped it, so the deleted id covered only
part of it. The line count read 32 instead of 30.

**Resolution:** deleted the two stubs by id + net + geometry; the count is back to 30.

**Principle:** delete first, then create. Or re-read every same-net segment within a few mm afterwards, never only the
ids you deleted.

### Observation 86: the copper cache cannot say whether a via sits in a foreign fill; it reported 68 of 131 vias "inside"

**Status:** OPEN
**Date:** 2026-10-05
**Skill:** `coppersnap.py` / `copper.json` pour rings, used for an ad-hoc "via inside foreign copper" test

**Issue:** after the owner hand-moved 9 vias inside existing pours, a point-in-polygon test of each via against the
cached Inner1 GND fill said the moved VDD_CC1101 via sat in GND copper (a short). The same test on every long-standing
non-GND via said 68 of 131 were "inside". The cached fill has 23 rings in one piece, not one anti-pad per via. The
rings do not carry the via clearance holes, so the test was meaningless. It was not reported as a finding.

**Resolution:** the question was never settled from the cache. The owner reverted the hand moves: the committed .eprj2,
which is the state the fab files were exported from, was restored. The exported board was checked on the Gerber
Inner2 film instead. Its regions are cut-in contours: decode them and test, with a control point known to be copper.
Had the moves stayed, the standing workflow applies (delete + coppergen + Rebuild All) before any export.

**Proposed:** coppersnap should record each fill's clearance holes, or say in its header that the rings omit them.
Until then, judge via-in-fill on the exported film.

**Principle:** calibrate a new geometric test on objects whose answer is known (here: vias that have had anti-pads
since the last re-pour) before believing its first positive.

### Observation 87: EasyEDA's mask Gerber uses RoundRect macro apertures; a naive parser reads every pad opening as a speck

**Status:** OPEN (reference)
**Date:** 2026-10-05
**Skill:** ad-hoc Gerber census (paste/mask coverage on exposed pads)

**Issue:**
- `GTS` openings are `%ADD..RoundRect,r,x1,y1,x2,y2...%` (the corner offsets plus a radius, 0.102 mm on this board).
- A parser that treats the first two parameters as width × height drew 0.1 × 1.7 mm slivers. It reported the RP2350 / CC1101 / CC1190 centre pads as 1-4 % open, i.e. covered by mask.
- The paste layer (`GTP`) uses plain `R`/`C` apertures plus G36 regions. Aperture selection is `G54Dnn`, which a `^Dnn$` regex misses, and that silently drops 315 of 515 shapes.

**Resolution:** with RoundRect decoded (opening = pad rectangle grown by r), every exposed pad has a full mask
opening. Paste is RP2350 89 %, CC1190 64 %, CC1101 100 %.

**Principle:** a Gerber reader must handle `G54` aperture selects and the RoundRect macro. Sanity-check its shape count
against the pad count before reading any coverage number.

### Observation 88: "Tented" on a fab order cannot cover a via inside a pad's mask opening

**Status:** ACTIONED (stratos2-comms-v2 ORDER-SPEC.md)
**Date:** 2026-10-05
**Skill:** stage G / fab order guidance (`mfgexport` README template)

**Issue:**
- The fab README offered "Tented vias" next to "via-in-pad: filled & capped, or accept wicking".
- The owner reasonably read TI's "vias should be tented" (SWRS061I p26, CC1101 exposed-pad vias) as satisfied by JLC's Tented option. It is not: tenting leaves mask over a via, and inside a pad's opening there is no mask.
- The option that meets TI's intent on a board order is Epoxy Filled & Capped (POFV). On JLC it is charged on 4-layer boards and free on 6-20 layers (jlcpcb.com, 2026-10-05).
- The re-count also showed the README's "8 vias in pads" was 26 in 11 pads. 18 of them are exposed-pad vias, which cannot move.

**Resolution:** the owner chose POFV; it is now a standing per-board `ORDER-SPEC.md` beside the export folders.

**Proposed:**
- mfgexport's README should count vias in pads by drill vs mask opening (pad grown by the mask expansion), not by centre-in-pad.
- When any exist, it should write the via-covering choice as one decision, POFV or accept, never "Tented" beside it.

### Observation 89: dsrules LM66100-COUT measures straight-line distance to a cap, blind to a plane-fed output

**Status:** OPEN
**Date:** 2026-10-05
**Skill:** `dsrules.py`, rule LM66100-COUT (and any "cap close to pin" rule on a plane net)

**Issue:**
- The FAIL said the nearest +3V3 capacitor is 27.97 mm from U15.6.
- In fact U15.6 reaches the Inner2 +3V3 plane, 4543 mm² and directly under the part, through 1.2 mm of track and one via. The plane carries 40.7 µF.
- The datasheet sets no value, only "close to minimise parasitic trace inductance". The real path is about 1.5 nH, so the spike at the 2 µs turn-off is under 1 mV.
- The row stayed open as D4 for a day and was raised as a ground-station worry.

**Proposed:** for a pin whose net is a poured plane, dsrules should measure pin → plane via (track length + via
count) and report the cap distance as information, not as a FAIL.

**Also logged here (from the verifier):** rule RA01SH-FOOTPRINT-NO-INSET reads the Ra-01SH p12 13.83 mm dimension as
pad centre-to-centre; the arrows end on the inner pad edges. The rule needs re-deriving from the rendered drawing
before it judges another board; on that reading the board passes.

### Observation 90: pcb_PrimitivePad.modify in a footprint document corrupts padAngle and mask expansion; the PCB caches the old footprint until its tab is reopened

**Status:** ACTIONED (`fppad.py` writes the source instead)
**Date:** 2026-10-05
**Skill:** `edaapi` / footprint editing (new `fppad.py`)

**Issue:**
- `pcb_PrimitivePad.modify(id, {pad:['RECT', w, h, 0]})` on the five pads of stratos2-comms-v2 U12's footprint returned the new pad and `save()` returned true.
- The saved document source was wrong in two other fields on every pad. `padAngle` 270 (degrees) became **4.7124**, the getter's radians written back. `topSolderExpansion`/`bottomSolderExpansion` 1.969 mil became **0.1969**. A `connectMode: DIRECT` field was also added.
- It re-serialises the whole record from getter values, and two getters use other units. Only a field-by-field diff of the document source against a pre-edit backup showed it; the API read-back looked right.
- Separately, the open PCB kept the old pads after the footprint was saved: same uuid, no "update" in this version's PCB Design menu. **Closing and reopening the PCB tab** reloaded the project-library footprint. `Update Project Library...` was deliberately not used, because it pulls system-library versions over project copies.

**Resolution:**
- `fppad.py` edits only `defaultPad.width/height` in the PAD lines (base64 → `setDocumentSource` → `save`), then diffs every PAD field against the backup.
- The corrupted records were repaired from the backup in the same write.

**Proposed:** any tool that modifies pads or other primitives with angle or expansion fields should diff the document source before and after, not trust the API return.

### Observation 91: paste fills do not persist inside an EasyEDA footprint; a footprint source write needs tickets equal to line indices

**Status:** ACTIONED (`fppad.py --paste-windows ... --on-board`)
**Date:** 2026-10-05
**Skill:** `fppad.py` (footprint source editing), any `setDocumentSource` writer

**Issue:** adding TI's four 1.0 mm paste windows to the CC1101 footprint (stratos2-comms-v2 U11) took five attempts.
1. **Tickets.** Every record's `ticket` equals its line index (DOCHEAD = line 0). Adding or removing lines without renumbering made `setDocumentSource` return false. The app then re-ticketed records onto the new ones' numbers.
2. **Grouping.** New FILL lines appended at the end of the file were silently dropped, although the write returned true. Inserted after the last FILL, they loaded.
3. **A single paste field is ignored.** `topPasteExpansion` alone (−0.5 mm or −1.2 mm) never changed while the other three expansions were null ("follow the rule"). It took when all four were explicit: mask 2 mil, paste −3937 mil, top and bottom. That is what the system library's windowpane footprints (CC1190 VQFN-16 EP) carry.
4. **FILLs in a footprint do not persist.** They show in the editor's source after `setDocumentSource`, and `pcb_PrimitiveFill.create` in a footprint document even throws "cannot create fill" while adding them. After save + close + reopen from the library, **zero** were left, while the pad change persisted.
5. `eda.EPCB_LayerId` is undefined at runtime; layer ids have to be numeric (TOP_PASTE_MASK = 7).

**Resolution:**
- The pad's paste is closed in the footprint; the four windows are PCB Top Paste fills centred on the placed pad (`--on-board`).
- Verified on the exported paste Gerber: the 2.40 mm flash is gone; four 1.000 mm windows sit on the pad centre to within 0.001 mm.

**Proposed:**
- Any tool that writes a document source should renumber tickets and keep type groups.
- A footprint-level paste edit should always be judged on a Gerber after the footprint is reopened from the library, never on the editor's read-back.

### Observation 92: a pour's copper sits half a stroke closer than its outline; the copper cache and DRC both report the outline

**Status:** OPEN
**Date:** 2026-10-05
**Skill:** `copper.json` consumers (rfcheck, any clearance or impedance claim), EasyEDA DRC

**Issue:**
- The stratos2-comms-v2 response told the reviewer that the RF lines' gap to Top GND was "12.5–18 mil, never below the 12 mil design gap". That figure was measured on the pour rings in `copper.json`.
- EasyEDA strokes each pour region's edge with an 8 mil line, so the Gerber copper is about 4 mil closer. The release Gerber measures 10.1 mil along the uniform runs and 8.5 mil at the tightest point.
- DRC passed with the rf-50 class at 12 mil, so it also judges the region before the stroke.
- A reviewer subagent caught it from the Gerber. The impedance cost was small (−0.7 Ω), but the claim was false.

**Proposed:**
- Any gap or clearance stated to a reviewer should be measured on the exported Gerber copper, as `verify-a-fab-finding-in-the-fab-files` already says for findings.
- `copper.json` pour rings should carry the stroke width, or be grown by half of it, before any distance is taken from them.

### Observation 93: adding parts to a placed board without Update-PCB; a dragged pour shows up only as a Gerber diff

**Status:** OPEN (procedure proven; not yet a script)
**Date:** 2026-10-05
**Skill:** pcb-part-swap, netmove, mfgexport review

**What worked (stratos2-comms-v2 rev A2: R14 re-netted and re-valued, C98/C99 added, DRC 0 incl. the netlist check):**
1. **PCB side:**
   - `pcb_PrimitiveComponent.create(device from lib_Device.getByLcscIds, 1, x, y, rot)` at clearance-searched sites.
   - The new parts DO get `PAD_NET` records, with an empty `padNet`. Set nets by editing only those lines in the document source (line count unchanged), as netmove does.
   - Re-netting an existing part (R14) is the same edit.
2. **Device swap on the PCB:** change the part's `ATTR key=Device` value in the source. `pcb_PrimitiveComponent.modify` only changes supplierId/MPN, and a stale Device uuid alone keeps DRC's netlist row red.
3. **Schematic side:**
   - Delete and re-create the symbol from the new device. Pick the rotation by reading pins back: create(…, 90) put pin 2 on top for a 0402 R; 270 put pin 1 there.
   - Rebuild a multi-segment wire without the dropped segment (`create([[...],[...]], net)`).
   - Use `sch_PrimitiveWire.create(line, net)` stubs for new power pins (createNetFlag hangs).
   - Pair the documents by setting the same `uniqueId` on both sides (`gge9001`…).
4. **Import Changes:** `pcb_Document.importChanges()` opens the "Confirm Importing changes" dialog rather than applying.
   - Its text in the DOM lists every pending action. Here: Update Property only (Channel ID, cleared library fields) on the two new parts.
   - Applying it from a clean state moved nothing, which was checked with a full before/after state snapshot. DRC's netlist row then cleared.

**Trap found on the way:**
- **The board owner's hand-routing session had moved the whole Top GND pour outline by exactly (−10, +15) mil.** All 37 vertices moved by the same offset, which is a drag.
- DRC, netconnect, fillcheck and planecheck all stayed green, because the pour still filled legally (0.47 mm from the north edge instead of 0.85).
- **Only a geometric Gerber diff against the previous release showed it,** as a perimeter-wide area change on Top.

**Proposed:**
- Make "geometric diff against the previous export, every changed area explained" a standing gate before any re-export.
- Diff POUR/REGION/RULE records against the last checkpoint after any owner hand-edit session. A uniform translation of a pour or region is almost always an accident.

### Observation 94: the live board drifted from the release around an EasyEDA hang; only a re-export diff showed it

**Status:** OPEN
**Date:** 2026-10-06
**Skill:** board-creation stage H (ship), mfgexport review; stratos2-comms-v2 after rev A2 (`export-2026-10-05-213626`)

The owner restarted EasyEDA after it hung. The save around the restart (project history entry 227, 21:56) carried three moves nobody had asked for:
- C98 10 mil south;
- C98's GND via-in-pad 0.95 mm off its pad;
- U15.6's +3V3 plane via dragged 1.3 mm south-west, with its track re-drawn to follow.

C98.1 was left connected to nothing. `edacheck` still said "in sync with baseline", because schwatch watches the schematic, not the PCB. **A scratch re-export plus `gbrdiff` against the release found it in one step.** netconnect then confirmed C98.1 stranded.

**How it was told apart from an intended edit:**
- No object id or coordinate of the moved state appears anywhere in the session that built rev A2.
- The committed `.eprj2`'s history ends at the 21:35:21 save, the one the release was exported from.

**The restore:**
- Component and line `modify`, plus delete and create for the vias (memory `easyeda-via-modify-xy-does-not-persist`). Then save, close, reopen and re-read.
- Proof: the re-export has BOM/CPL byte-identical to the release, every drill, mask, paste and silk layer geometrically identical, and copper XOR 20–42 µm² (a 0.1 µm ring from re-creating a via at −974.409 instead of −974.40945 mil). DRC 0, netconnect 115/0.

**Proposed:**
- After any EasyEDA hang, restart or owner session on a released board, run `mfgexport --no-archive` to scratch plus `gbrdiff` against the release before claiming the board is unchanged.
- `edacheck`'s "local edits" row should say it covers the schematic only.
---

## 2026-09-22 (merged from the EasyEDA line)

Five observations captured on the EasyEDA branch while the KiCad fork was being built upstream. **Both lines independently numbered 62-65**, with different content, so these are renumbered 74-78 here; their original numbers are noted per entry. They have not been through a review sweep, so they stay in the live log as OPEN.

### Observation 95: Bringing up a SECOND board — four gaps that only appear when the pipeline is not being re-run on an existing board

*(was Observation 62 on the EasyEDA line)*

**Date:** 2026-08-19
**Session context:** stratos2-comms first draw, from a plan-only scaffold to a verified sheet
**Skill:** schematic-generation / easyeda-api
**Type:** open-source
**Phase/Area:** new-board bring-up

**Issue:** Every step of the plan->sheet pipeline is documented and works, but four of them had only ever run against a board that already existed, so they silently assumed prior state. (1) `pinmap.json` had NO generator — avionics' was made ad hoc, so a name-ref plan on a new board was simply unbuildable; and cache entries written before pin-name capture carry `pinnames: {}`, which degrades to `name == number` and reports the baffling "have: 1=1, 2=2" instead of naming the real cause. (2) `dmt_Project.createProject` returns `undefined` in local-projects mode for every argument combination, including a directory that IS scanned; the UI route works, but its New Project path field is `readOnly` (native picker only), so the project is created in whatever directory the CURRENT project lives in — it landed in the avionics repo, untracked and NOT gitignored. (3) A fresh project already contains Board1; `createSchematic`+`createPcb`+`createBoard` makes a SECOND one, and after deleting the duplicate the ACTIVE document silently remained the deleted board's orphaned page — `edacheck`'s board-identity check caught it before anything destructive ran. (4) The JLC assembly mirror and the EasyEDA library are different catalogues in BOTH directions: the two consigned modules are absent from the mirror but present in the library (C7279189, C124276), while C3015765 is present in the mirror with no library device.

**Suggested improvement:** Applied: `.claude/scripts/pinmap.py` (cache -> pinmap, no bridge), stale entries re-measured. Candidates: `pinmap.py` should refuse to emit an entry whose `pinnames` is empty rather than emitting number==name; a `newboard.py` could script project->board->page->board.json in one gated command, asserting exactly one board and that the active page belongs to it; `schplan --live` should resolve against `lib_Device.getByLcscIds` in ONE batched call (28 sequential lookups exceeded 2 minutes; one array call is instant) and report library-vs-mirror gaps as a distinct class from "no such part".

**Principle:** A pipeline validated only by re-running it on an existing board has never been tested against the state it assumes. The second instance is where "already there" turns into "silently wrong" — and the failures surface as confusing data (number==name, a stale active tab, a part that exists in one catalogue), not as errors.

### Observation 96: `edaConnected:false` has two causes and the process count separates them in one command

*(was Observation 63 on the EasyEDA line)*

**Date:** 2026-08-19
**Session context:** gateway dropped mid-draw during the 59-part comms generate
**Skill:** easyeda-api
**Type:** open-source
**Phase/Area:** live-session orchestration

**Issue:** schgen finished the draw, designators and DNP enforcement, then died at the final `zoomToAllPrimitives` because the gateway's socket dropped — so `baseline.json` was never written even though the sheet was complete (`--repair` later reported 0 designators and 0 labels needing work, confirming only the last call was lost). I restarted EasyEDA; the `Stop-Process`/`Start-Process` pair raced and left **zero** processes running, and I then spent several minutes polling for a reconnect from an app that did not exist. The health endpoint said `edaConnected:false, edaWindowCount:0` — identical to "app running, extension not connected", which is what I assumed. The distinguishing evidence was one `Get-Process` call away the whole time.

**Suggested improvement:** `edacheck` should report the easyeda-pro process count alongside the gateway check, so "not running" and "running but disconnected" are never the same line — they have completely different fixes (relaunch vs. reconnect/re-tick the permission). A restart helper should verify the process is up after launch rather than assuming `Start-Process` succeeded. Worth noting the work was never at risk: the `.eprj2` had already grown 372 KB -> 1.18 MB, so the draw was on disk before the disconnect.

**Principle:** When a status field has more than one cause, diagnose by the evidence that DISCRIMINATES between them, not by the most familiar cause. And after killing a process to restart it, prove it came back before interpreting anything downstream.

### Observation 97: Two classifier defects that made a correct board look wrong — and why the second hid behind the first

*(was Observation 64 on the EasyEDA line)*

**Date:** 2026-08-20
**Session context:** stratos2-pdb netlist authoring; circuitcheck reported 3 errors on a board that was right
**Skill:** circuit-support-rules / circuitcheck
**Type:** open-source
**Phase/Area:** design-intent verification

**Issue:** `circuitcheck` classifies parts from the LCSC **subcategory**, and two subcategories are not component classes at all. (1) The TPS25942 eFuse is filed under **"Battery Management ICs"**, so all three PDB eFuses classified as `BAT`; `PWR-COIN-NOCHARGE` then read each one's 10 mOhm current-sense shunt as a charging resistor into a coin cell the board does not have — three confident ERRORs on correct work. (2) C138687, a plain 10 uF 1210 MLCC, is filed under **"Global Sourcing Parts"** — a *sourcing bucket* — so it fell through every subcategory branch to the `IC` catch-all with `value=None`, silently removing three 10 uF caps from the bulk check and raising "VBAT: no bulk cap >=4.7uF" on a rail carrying 30 uF. Its DESCRIPTION says "Multilayer Ceramic Capacitors MLCC" outright. Fixing (1) also exposed a latent trap: there were **two identical `elif "battery" in s` branches**, and the second was not dead code — guarding the first just dropped the part through to the unguarded one, so the fix appeared to do nothing until the duplicate was removed.

**Suggested improvement:** Applied — guard the BAT branch on management/charger/gauge/monitor/protection/IC tokens, delete the duplicate branch, and fall back to the description when the subcategory is a bucket ("sourcing", "uncategor", empty). Candidate: classify() should prefer the description generally and use subcategory only to disambiguate, since the description is written about the part and the subcategory is written about where to buy it. A regression fixture of (lcsc, expected cls) across the four boards would have caught both.

**Principle:** A vendor taxonomy describes commerce, not electronics — "Battery Management IC" and "Global Sourcing Parts" are answers to *where does this sit in the catalogue*, not *what is it*. Classify from the field that describes the part. And when a guard appears to have no effect, check for a second unguarded branch downstream before concluding the guard is wrong.

### Observation 98: Symbol native orientation is per-package and must be found empirically, not reasoned from the rule text

*(was Observation 65 on the EasyEDA line)*

**Date:** 2026-08-20
**Session context:** driving schreview 71 -> 36 on stratos2-pdb after doing the same 18 -> 8 on stratos2-comms
**Skill:** schematic-generation / schreview
**Type:** open-source
**Phase/Area:** offline schematic review

**Issue:** `DECOUPLER-ON-ITS-SIDE` names its own remedy — "drop the `rot` — this symbol is natively vertical; 90 lays it down". That text is correct for the PDB's 1210/1206 bulk caps and **exactly wrong** for the comms board's 0402s, where 90 is what stands them up. On comms the fix was rot 90 (and 270 for one part in a central-ic below-row); on the PDB the same rule on the same class of part needed rot 180 — 90 left them horizontal, 0 made them vertical but inverted (rail below, ground above, which scored *worse*: 71 -> 95), 180 was right. Four rotations, three distinct outcomes, and the only reliable way through was to apply, recompile, re-score, and read.

**Suggested improvement:** The metrics cache already knows each symbol's pin geometry, so `schlayout` could derive the rotation that puts a 2-pin part's rail pin uppermost instead of applying a template default and leaving the author to discover it. Failing that, `schreview` should print the rotation it computed as correct rather than a generic hint — it has the pin coordinates to do so. Until then, treat the hint as "this part is mis-oriented", never as "apply 90".

**Principle:** A remedy embedded in a lint message is a hypothesis about the common case, not a fact about this instance. When the fix is a discrete parameter with few values, sweeping it and re-scoring is faster and more reliable than reasoning about the convention — and the score is the arbiter.

### Observation 99: The board's 3D view cannot be reached by script on V3.2.149 — neither the export API nor a synthetic menu click

*(was Observation 66 on the EasyEDA line)*

**Date:** 2026-09-10
**Session context:** user asked to "show me a 3D view" of the fabricated stratos2 avionics board
**Skill:** easyeda-ui-dom / easyeda-api
**Type:** open-source
**Phase/Area:** visualisation / export

**Issue:** `pcb_ManufactureData.get3DFile()` (BETA) returns `undefined` for every argument form tried — no args, `("x","step")`, `("x","obj")`, and `("x","obj",["Component Model"],"Parts",true)` — on the active PCB, with the bridge healthy. Same failure class as `getDsnFile()`. Driving the UI instead also failed: `eda_ui.py click "3D Preview"`, and an explicit open-View-menu-then-`clickEl` sequence both dispatched without error and a window capture showed the 2D canvas unchanged. The toolbar 2D/3D toggles are icon-only (no text node), so `findText` cannot reach them either.

**Suggested improvement:** Treat 3D as UI-only on this build: ask the user to click the toolbar **3D** button (or View → 3D Preview), then capture with `preview/scripts/capture-window.ps1`. If scripted 3D is ever needed, it takes an OS-level input event (SendInput / CDP), not DOM events.

**Principle:** A null from a BETA export is a failed call, not an empty board — and a UI click that "returned" proves nothing until an independent read (here, a window capture) shows the state changed.

### Observation 100: `partswap` mishandles a ROTATED two-pin part twice — a false "wire will dangle", then a 180° flip on create

**Date:** 2026-10-05
**Session context:** stratos2-pdb, swapping the 3V3 feedback divider (R_3V3FT, R_3V3FB) to 0.1 % parts; both symbols sit at rotation 270 on the sheet
**Skill:** pcb-part-swap
**Type:** open-source
**Phase/Area:** schematic part substitution

**Issue:** Two separate defects, both invisible on a part at rotation 0/180. (1) `align_schematic()` fits the candidate's pin offsets as measured at the parking spot (rotation 0) against the live wire anchors by pure translation, without applying the live part's rotation. For a vertical resistor it reported `1/2 wired anchors matched ... its wire will dangle` and proposed a position 20 units off diagonally, although old and new symbols have identical native pins (±20, 0) and drop in exactly. Following the plan would have disconnected BOTH pins. (2) `apply` passes the rotation read from `get()` straight into `create()`, and the two disagree in sense: `create(..., 270)` reads back as 90. The new part landed with pin 1 and pin 2 exchanged. On a resistor that is electrically harmless, but it contradicts the plan/IR pin-to-net map, and after Update PCB from Schematic the pad nets would have swapped too. Caught only by reading pin NUMBERS back against the pre-swap capture; a position-only comparison (sorted pin coordinates) passed. `modify({rotation:270})` uses the `get()` sense and fixed it; schlint then passed vs expected (111 nets, 644 nodes). The IR stores the `create()` sense (`rot: 90` for a part that reads 270).

**Suggested improvement:** In `align_schematic`, rotate (and mirror) the parked pin offsets by the live placement before fitting; when old and new native pin geometry are equal, skip alignment and say "drop-in". In `apply`, after `create()`, read the rotation back and correct it with `modify()` if it differs, then compare pin numbers — not just pin positions — against the capture and refuse to continue on a mismatch. Until then: for a rotated part use `apply --confirm --no-align`, then verify pin-number-by-pin-number.

**Principle:** A read-back that compares positions without identities proves the part is somewhere sensible, not that it is the right way round. Verify the property the plan actually states (pin N on net X), not a proxy for it.

### Observation 101: The first DOUBLE-SIDED board — the placement chain is single-plane, and four things broke on contact

**Date:** 2026-10-06
**Session context:** stratos2-pdb, 184 parts on 75x75 mm. Parts take 52 % of one side; rigid blocks with fine-pitch routing bands need 118 % (still 99 % at a 0.6 mm band, and that version fails placescore and escapecheck). Owner chose double-sided.
**Skill:** board-creation (stage B) / pcb-placement-pipeline
**Type:** open-source
**Phase/Area:** placement

**Issue:** (1) `tryplace.py` reversed the rotation sense for every bottom-side part: it flipped the sine whenever a part was mirrored, which is the mirror-AFTER convention, while the fitted transform (`pcbmetrics probe`, both sides, 0.0026 mm) is mirror-BEFORE, where a rotation change is a plain turn. Rotated bottom parts' pads landed up to 8 mm off and pcbcompose refused the snapshot. Fixed (flip only when the fitted order is "after"); live read-back after the fix: 184 parts, worst 0.0032 mm. It also cannot model a `layer` change at all, so a flip has to be written into the snapshot from the cache by hand. (2) `pcbcompose.py` crashed on EasyEDA POLYGON pads, whose `w_mm`/`h_mm` are null rather than absent (USB-C shell tabs, 4-lobe test points). Fixed with `or`. (3) placescore, pcbcompose and pcbfloor judge overlap in ONE plane: a top part over a bottom part is a collision, and a through-hole part's whole body blocks the bottom. Worked around by composing two snapshots (top parts; bottom parts + J1) and representing every other through-hole PIN as a pseudo mounting hole. Nothing gates cross-side interference: the first result put a HTSSOP eFuse directly above the RP2350, and its footprint's thermal vias came up inside the MCU's ground pad. (4) pcbcompose pins a connector block to an edge only when the block says `"edge"`; with none declared, three screw terminals, a JST and both buttons were composed mid-board. The KiCad stage table already has the user place and lock connectors BEFORE composing; the EasyEDA chain has no such step.

**Suggested improvement:** Give every placement gate a `side` notion: courtyards collide only within a layer, through-hole parts contribute a body on their own side and pads on the other, and add a cross-side gate (through vias in a footprint against opposite-side pads; fine-pitch parts back to back). Teach tryplace `layer`. Make stage B on EasyEDA start with the connector/edge handoff, as the KiCad table does. Worth keeping from this session: when a block already exists on a fabricated board with the same parts, transplant it by fitting the frame on the anchor's own pads (60 pins, 0.0014 mm) and solving each satellite's pose from its mapped pads -- no rotation field of either tool is trusted, and it carried the avionics RP2350 group onto the PDB bottom side in one step.

**Principle:** A solver that has only ever run on single-sided boards has the single side built into every gate, not just the placer. On the first board that breaks an unstated assumption, check the transform against the app before believing any offline prediction.

### Observation 102: A mating dimension copied from another board's file went stale in two days, and every gate still passed

**Date:** 2026-10-06
**Session context:** stratos2-pdb, copying the avionics RP2350 arrangement onto the PDB; the stack connector J1 was used as a cross-check of the two boards' frames
**Skill:** board-creation (stage B) / pcb-placement-pipeline
**Type:** open-source
**Phase/Area:** mechanical interface between boards

**Issue:** `boards/stratos2-pdb/pcb-anchors.json` pinned J1 at (0, -33.1) "exactly where the avionics J1 sits", verified live against the avionics board on 2026-08-21. On 2026-08-23 the avionics owner moved that J1 1.35 mm inboard (recorded in the avionics `placement-constraints.json`), and the board was fabricated that way. The PDB kept the old value for six weeks: its connector was 4.40 mm from the bottom edge against 5.75 mm on the fabricated avionics board, so with the mounting holes aligned the stack would not have mated. Nothing could notice: every PDB gate judges the PDB alone, and the anchor file's own note said it had been verified. Found only because a pad-level transplant from the fabricated board printed a 1.347 mm residual on a part that was supposed to coincide.

**Suggested improvement:** A dimension that must equal another board's is a REFERENCE, not a copy: record the source file and field next to the value and have `edacheck`/stage G re-read the source and compare (stack connector pads and mounting holes of every board in a stack, pad for pad). Until that gate exists, re-derive every inter-board dimension from the mating board's fabricated data before placement is signed off, and again before export.

**Principle:** "Verified against X on date D" certifies the past. For anything two boards must agree on, the check has to be repeatable and has to run against the other board as it is now -- ideally as it was built.

### Observation 103: A structural edit to a populated live sheet without a redraw -- the "real merge" works when the edit is DATA, checked offline, and proven by netlist read-back

**Status:** OPEN
**Date:** 2026-10-07
**Session context:** stratos2-pdb, making the stack 5 V / 3V3 and Jetson feeds default-ON in hardware: 6 parts added, 1 moved (uniqueId kept), 7 value swaps, 43 wire segments, 12 ports/flags and 3 captions on the live 184-part sheet, with the PCB already placed and two parts locked
**Skill:** schematic-generation (co-editing: "There is no incremental apply yet"), pcb-part-swap
**Type:** process / tooling gap
**Phase/Area:** schematic change after placement (stage B/C)

**Issue:** The skill's only non-destructive operation is `--repair`; anything structural "means a full regenerate" -- which on this board would have moved ~30 parts, regenerated every uniqueId and re-broken the PCB link. The edit was done incrementally instead (`.tmp/pdb_sch_fix.py`): (1) the whole change written as DATA -- each new part with the pin coordinates it MUST land on and an ordered list of candidate create-rotations; 2-point wire segments per net; ports/flags at wire ends; the intended netlist delta; (2) an OFFLINE check against the pre-edit capture: every new segment against every surviving segment, pin and marker for endpoint-touch / collinear overlap (clean crossings allowed), every new pin reached by a wire END of its own net, no dangling ends -- 43 segments, 0 problems; (3) a checkpoint, then swap -> cut -> place -> wire -> mark stages, each verified by read-back (a part whose pins did not land where demanded was deleted and re-created at the next candidate rotation; swapped parts kept their uniqueId); (4) `schsync pull` and a node-for-node netlist diff: 114 nets / 660 nodes, 0 mismatches, first attempt, ~4 min of bridge time. Then absorbed plan-side: the expected.json derivation was PROVEN on the pre-change files before use, plan.json patched, pinmap -> resolve -> expected rebuilt and required to equal the live-verified netlist; IR patched surgically, never recompiled. Three traps met on the way: `sch_PrimitiveWire.getAll('GND')` did NOT return the segments just created with net GND (unfiltered `getAll()` did); the app MERGED two same-net segments sharing an endpoint into one 3-vertex primitive, so matching by exact line equality finds nothing -- match by vertex SET; and the C8545 symbol has no pin names in the metrics cache, so the plan must reference its pins by number.

**Suggested improvement:** Promote the scratch script into `schpatch.py`: input = the data form above (parts / wires / markers / netlist delta), offline touch-check, staged apply with read-back and resumable state, netlist diff at the end -- the merge the skill lists as its top outstanding co-editing item. Make the plan-side absorption a second command (`--absorb`) that performs the proven-derivation cross-check.

**Principle:** On a sheet the user co-owns, a structural change is a DELTA proven against the live netlist, not a redraw proven against a plan.

### Observation 104: circuitcheck has no waiver for a justified exception, and a diode symbol with unnamed pins is a polarity hazard the cache cannot see

**Status:** OPEN
**Date:** 2026-10-07
**Session context:** stratos2-pdb, adding the remove-before-flight master power switch (P-FET in the battery lead, 2-pin shorting-plug connector) and its 12 V gate-clamp Zener
**Skill:** circuitcheck.py / knowledge/circuit-support-rules.md (ESD-CONN-GND); schlayout --measure symbol cache (pinnames)
**Type:** tooling gap
**Phase/Area:** schematic review, part selection

**Issue:** (1) ESD-CONN-GND ("every connector: >= 1 GND return pin", ERROR) fired on a 2-pin connector whose only job is to be shorted by a tagged loop. The rule has no per-board exception mechanism -- `grep exempt|waive|accept` finds nothing -- so the only ways through were to leave a permanent ERROR in every future review or to change the design. The design was changed (XH-3AW, pin 3 = GND), which is defensible on its own merits (ESD return for a hand-touched connector, a ground for a pin-switch bracket), but the decision was forced by the tool, not taken on the circuit. (2) The first 12 V Zener chosen (C2932744) measures with pinnames '1'/'2'; a sibling (C173429) measures 'K'/'A'. A Zener reversed across gate-source forward-clamps Vsg at 0.7 V and the board can never power up -- and nothing in the chain (schplan, schlint, circuitcheck) would have caught it, because every one of them checks that pin 1 is on the intended NET, not that pin 1 is the cathode. Avoided this time by choosing the part with named pins and reading the names back from the live symbol after placement.

**Suggested improvement:** (1) A `circuit-exceptions.json` per board: rule id, designator, one-paragraph reason, date -- circuitcheck prints the row as ACCEPTED instead of ERROR and stage G lists accepted rows in its deviation table. (2) `schlayout --measure` should flag any diode/transistor/polar part whose pinnames are bare numbers, and `schplan` should refuse a plan that references such a part by number on a polar net without a `_polarity` note naming which number is the cathode/anode and where that was verified.

**Principle:** A gate that cannot record a justified exception does not stop bad designs, it bends good ones; and a polar part's pin NUMBER is not its polarity until something has read the name or the band.

### Observation 105: When the footprint library will not open, the body is still measurable -- the selection bounds say which way a connector faces, and `api_bbox_mm` was in the cache all along

**Status:** OPEN -- item (2) ACTIONED 2026-10-08: `placescore.score()` now skips cross-side SMD pairs and tests a through-hole part's PADS against the far side (`cross_side_skipped` in the report; stratos2-pdb went 80 -> 8 pairs, all real); items (1), (3), (4) still open
**Date:** 2026-10-07
**Session context:** stratos2-pdb, placing nine new/changed footprints after the master-switch edit (TO-252, SOD-123, XH-3AW, a right-angle header)
**Skill:** pcbmetrics.py (`bodies`), pcbcompose.part_box, placescore.py, preview capture-window.ps1
**Type:** tooling / method
**Phase/Area:** stage B placement

**Issue:** `pcbmetrics bodies` could not extract the four new bodies: every `openLibraryDocument` timed out at the gateway's 30 s cap, before and after closing the 39 footprint tabs the earlier `measure --all` runs had left open (so tab count was not the cause); `lib_Footprint.getRenderImage` failed with a null library path for project-library footprints; the PCB document source references footprints by uuid only (no shapes); the EasyEDA public component API answered 403; and the preview's window capture returned a stale frame three times in a row (identical pixels, the zoomed region never appeared) -- the one earlier capture that looked right was the USER's own view. Two things did work: (1) `pcb_SelectControl.doSelectPrimitives(id)` + `dmt_EditorControl.zoomToSelectedPrimitives(tabId)` returns the selection's bounds, and the offset of their centre from the pad centroid points at the housing -- it showed the XH housings on +y of the pad row at rot 0 (so J_NTC and J_EVT already face outward, a never-verified item), the right-angle header's pins on -y, the TO-252 body on the tab side; (2) `measure` had already stored `api_bbox_mm` for every footprint and `pcbcompose.part_box` uses it, so the housing extent WAS in the cache -- what `bodies` adds is the layer-48 outline SHAPE, not the extent. Two defects followed from not knowing that: a far-side pad check built on `part_box` compared the top-side HOUSING against bottom-side parts and flagged the whole camera buck; and placescore does the same for every through-hole part (it counts J_PWR_RBF's housing against six bottom-side parts it does not physically touch), which is how the courtyard count rose from 65 to 80 with zero real contacts. Also: a part's snapshot pad positions are stale the moment the part is moved in a plan -- a search centred on them went off-board.

**Suggested improvement:** (1) `pcbmetrics` gets a `bounds` sub-command that records the selection-bounds offset per footprint as `housing_side` when `bodies` cannot open the library, and `part_box` callers get a `pads_only` variant for far-side checks. (2) placescore scores a through-hole part's HOUSING against its own side only and its PADS (with an annular/fillet allowance) against both; today's 15 phantom pairs would vanish. (3) Any placement search that moves a part must recompute pad positions from the new pose. (4) Document that `api_bbox_mm` is the body extent and `bodies` is the shape; the UNMEASURED warning should say so.

**Principle:** The library is one oracle for a footprint's body; the live board holds the same part and will answer by selection when the library will not -- and a through-hole part lives on one side with its housing and on both with its pins, which is two different courtyards.

### Observation 106: powervias and padfield drew every stub and tab on TOP -- a bottom-side terminal's drop joined its via to nothing

**Status:** FIXED 2026-10-08 (both scripts now use the pad's own layer: `lay = 2 if comp["layer"] == 2 else 1` feeds `stub_ok`, the plan's `layer`, and the create call)
**Date:** 2026-10-08
**Session context:** stratos2-pdb pass P -- the first two-sided board these tools ran on (the comms board's power terminals were all top-side)
**Skill:** powervias.py, padfield.py
**Type:** tooling defect
**Phase/Area:** stage E pass P (power copper)

**Issue:** `pcb_PrimitiveLine.create(net, 1, ...)` and `pcb_PrimitiveFill.create(1, poly, net)` were hard-coded to layer 1. On the PDB 31 of 91 stubs served bottom-side pads (R36.1, U6.3, R38.1, U3.2/3, C4.1 ...): the via sat beside the pad, the stub lay on the far side, and the pad was never fed. Caught by reading the created primitives back by net and layer before trusting the apply message; planecheck's "connections into the plane" would have caught it too, 90 s and a rebuild later.

**Suggested improvement:** done in both scripts. A layer histogram of what a tool just created is the cheap check; every batch creator should print one.

**Principle:** A tool that writes copper must know which side the pad is on; a one-sided reference board hides that assumption completely.

### Observation 107: a pour reaches its pads through the rule's thermal spokes unless the copper-zone rule says DIRECT -- four 10 mil spokes is a 1 mm connection on an 8 A polygon

**Status:** OPEN -- rule changed on the PDB: `Plane / Copper Zone / copperRegion / form / singleLayerPadModel / data / 1 / connectMode = 1`, written with `pcb_Drc.overwriteCurrentRuleConfiguration(cfg.config)` (the INNER `config` object; passing the full `{config, name}` wrapper returns undefined and changes nothing). Through-hole pads keep spokes and the two 8 A / 5 A inputs got solid fill squares instead.
**Date:** 2026-10-08
**Session context:** stratos2-pdb pass P, first planecheck of the top-side 8 A chain: every path necked to 0.20 mm "at a pad"
**Skill:** coppergen.py, planecheck.py, pcb_Drc rule configuration
**Type:** method / knowledge
**Phase/Area:** pass P

**Issue:** The default JLCPCB rule set joins every pad to a pour with thermal relief (connectMode 0, lineWidth 10 mil, lineClearance 10 mil, four spokes). planecheck measured the real copper and reported 0.20 mm necks on VBAT_RAW, VBAT_F, VBAT_M, VBAT, the switch nodes and the +5V trunk -- 0.74 A paths on 8 A polygons. Switching SMD pads to direct connect removed every 0.2 mm neck in one rebuild (75 errors to 58; the rest is geometry). The rule is GLOBAL -- a per-pour rule can only be assigned in the Copper Manager UI -- so the stage-F GND pours will also connect SMD pads directly. Through-hole pads were left on spokes (J1's 20 GND pins stay solderable); J2.1 and J4.1 got 6.2 x 5 mm solid fills over the pin.

**Suggested improvement:** coppergen (or a `pourrules.py`) reads and prints the copper-zone connect mode before any power pour and refuses a plan above 2 A while it is thermal; knowledge/easyeda-pro-automation.md gets the rule path and the inner-config trap.

**Principle:** The pour outline is not the copper; the rule that joins it to the pad is. Measure the fill, not the plan.

### Observation 108: `rebuildCopperRegion()` DOES rebuild on V3.2.149 -- and the DOM route to the Copper Manager hangs the bridge

**Status:** OPEN
**Date:** 2026-10-08
**Session context:** stratos2-pdb pass P; `copperrebuild.py` returned "could not open the Copper Manager: None"
**Skill:** copperrebuild.py, coppergen.py, easyeda-ui-dom
**Type:** tooling / verified API fact
**Phase/Area:** pass P, stage F

**Issue:** Any synthetic click on the Tools menu (`clickEl(findText('Tools'))`) made the bridge request time out at 30 s; reads (`menus`, `find`) still answered, so the renderer was alive -- the menu open never let the promise resolve. Calling `prim.rebuildCopperRegion()` on each of the 14 pours in its own request returned a different fill count per pour (GND plane 115 rings, VBAT 1, VBAT_RAW 4 ...) and planecheck then measured copper that changed with every polygon edit -- so on this build the per-pour API rebuilds, contrary to copperrebuild.py's docstring ("returns some other pour's fills and rebuilds nothing", measured 2026-09-20 on the comms board). Both facts are version- or state-dependent; neither tool should assume the other path.

**Suggested improvement:** copperrebuild.py tries the per-pour API first, verifies the fill count of every pour, and falls back to the DOM only when a pour reports 0; the DOM path gets a bounded wait (the 30 s cap is the gateway's, not the app's).

**Principle:** A rebuild is verified by the fill count of EVERY pour, not by which button was pressed.

### Observation 109: the gateway's 30 s request cap fires on big create batches while the app finishes them -- a "timed out" apply is not a failed apply

**Status:** OPEN
**Date:** 2026-10-08
**Session context:** powervias --apply (60 vias + 60 stubs in one JS loop) and pcb_Drc.check on the PDB
**Skill:** edabridge.ex / exj, powervias.py, every batch creator
**Type:** tooling
**Phase/Area:** any live write

**Issue:** The bridge answered HTTP 500 "timed out after 30000ms" and the script printed a traceback, but the renderer kept executing the loop: a read-back a minute later found all 88 vias and 91 stubs, locked. Trusting the exception would have meant a second apply and a doubled via field -- which is exactly what happened at L3.2 when padfield's tab was added over powervias's drops (10 vias on one pad until the five old ones were deleted by hand). `pcb_Drc.check(false, true, true)` times out the same way on this board and returns nothing usable.

**Suggested improvement:** batch creators chunk their loops at about 20 primitives per request and read counts back by net and layer after every chunk; `exj` distinguishes a gateway timeout from an app error in its message; DRC is run with the UI (`check(false, true, ...)` opens the panel) and read from the DRC tab's `drcResult` record instead of the return value.

**Principle:** A timeout is the absence of an answer, not a negative one -- read the board.

### Observation 110: a checkpoint restore brought back vias deleted before the checkpoint was taken -- and the active tab silently became a footprint

**Status:** OPEN
**Date:** 2026-10-08
**Session context:** stratos2-pdb pass P: restoring checkpoint 1791478824262 (taken by powervias itself) to remove 88 misplaced drops
**Skill:** preview /api/checkpoint, edabridge.ensure_doc, every pcb_* script
**Type:** tooling / trap
**Phase/Area:** any live write

**Issue:** (1) The restored document contained the 12 stitching GND vias that `pcb_PrimitiveVia.delete` had removed BEFORE the checkpoint was taken (delete reported 12 deleted, 0 remaining) -- either the delete is not in `getDocumentSource` until some later event, or the checkpoint captured a stale source. They had to be deleted again. (2) During the via-drop runs the ACTIVE document switched to a footprint tab (one of four left open by the 2026-10-07 selection-bounds probes); every `pcb_*` read then returned 0 and powervias printed "vias on board 0" while 28 vias had in fact landed on the PCB. `closeDocument(tabId)` on the unmodified footprint tabs fixed it; what switched the tab was not found.

**Suggested improvement:** `preflight()` asserts the active document is the uuid the script was given; a checkpoint is verified by a primitive-count fingerprint right after it is taken; stray library tabs are closed at session start (edacheck can list `getSplitScreenTree().tabs` with doctype 4).

**Principle:** The document you restored, and the document you are writing to, are both things to verify by reading them, not by the call that put you there.

### Observation 111: the EasyEDA-side Freerouting chain cannot route any board but the avionics one -- an offline chain now exists in `.tmp/fr/` and should be promoted

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb stage E; the gateway had dropped after the PC slept, so nothing live was possible
**Skill:** dsngen.py, sesimport.py, tracegen.py (EasyEDA side); dsngen_k.py / freeroute_k.py as the reference
**Type:** tooling gap
**Phase/Area:** stage E routing

**Issue:** `dsngen.py` and `sesimport.py` both hard-code `boards/stratos2-avionics/netclasses.json`, export two layers with every SMD pad on F.Cu (that board is single-sided; the PDB has 94 parts on the bottom), know nothing about pours or fills, call `preflight()` before parsing arguments (so `-h` needs the bridge) and read pads only from the live app. On any other board the DSN is wrong before the router starts. The KiCad side (`dsngen_k`) has all of this solved, files-first.

**What was built instead (working, measured, not yet a tool):** `.tmp/fr/model.py` (board model from the caches the gates already write: `.tmp/live-geom.json`, the snapshot, `.tmp/plane-fills-<b>.json`, `.tmp/plane-tabs-<b>.json`; planned copper and planned edits layered on top), `fr.py` (DSN per pass, Freerouting, SES import, the offline gate = `routecheck.check` plus outline/hole/fill checks, connectivity read-back), `fills.py` (collectors and hull fills, carved), `drops.py` (plane via drops placed after routing), `passes.py` (the ladder as passes), `apply.py` (guarded live apply in stages, read-back after every batch), `verify.py` (whole-plan verdict).

**Suggested improvement:** promote it as `frroute.py` (+ `powerfills.py`, `planedrops.py`) with rows in `.claude/scripts/AGENTS.md`; give `dsngen.py --board` at minimum. The offline property is worth keeping on purpose: a whole routing plan can be computed, gated and reviewed with EasyEDA closed, and applied in one guarded session.

**Principle:** a tool that hard-codes one board is that board's script, whatever its name says.

### Observation 112: what Freerouting 2.5.0 actually does -- eight behaviours measured on toy boards, four of them contrary to what the repo's tools assume

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** building the offline chain; every item below is from `.tmp/fr/toy*.dsn` or a counted production pass
**Skill:** dsngen.py, dsngen_k.py, freeroute_k.py, knowledge/auto-placement-research.md
**Type:** verified facts
**Phase/Area:** stage E

**Issue / facts:**
1. **The fanout stage is ON by default** and drops a via beside every SMD pin (toy: 9 pins, 8 fanout vias). `--router.fanout.enabled=false` is required; `freeroute_k.py` only ever passes `=true`.
2. **`-inc` is accepted, warned as deprecated, and IGNORED** -- the frozen net was routed. `--router.autorouter.ignore_net_classes=X` works. `freeroute_k.py` still passes `-inc`; it is saved only by dsngen_k's belt-and-braces single-pin obstacle nets.
3. **A net with a `(plane ...)` is skipped by the autorouter**; only the fanout stage connects pins to it. So an inner plane cannot be used to make the router finish a plane net's stray pads.
4. **A protected `(wire (polygon ...))` is credited to its net but is NOT an obstacle to other nets.** The first all-signals pass put 42 foreign tracks through the eFuse straps and the +5V trunk. dsngen_k exports routable-net zones exactly this way.
5. **A KEEPOUT already gets the class clearance added** (0.2 mm track: blocked by a 0.45 mm slot between two keepouts, passes 0.60). Growing a keepout by the clearance as well doubles every spacing -- it strangled the 0.4 mm-pitch escape ring until removed. dsngen_k grows its power-via keepouts by `2 x clearance`.
6. **It only rips up inside a pass.** Routed tier by tier, an earlier pass walled in pins a later pass needed three times (CAN_RX behind the core rail; U1.1/U1.38/U1.53 behind the bus escapes; U8's bottom row behind a Kelvin pair). Every net of a dense part belongs in ONE pass; only true shapes (crystal, boot loops, feedback, Kelvin) go first, and long early nets need an escape reservation in front of fine-pitch rows they do not serve.
7. **Thousands of touching protected path wires (a fill as strips) send its trace normaliser into recursion** (`PolylineTrace.normalize: max normalization depth (16)`, 11 minutes of CPU, no progress).
8. It necks a wide class down at a narrow pin by itself (0.9 mm rail, 0.278 mm last segment into a 0.3 mm pin).

**What works for a fill of a routable net:** the protected polygon (credit) AND a bare keepout of the same shape with a 0.30 mm window round each of the net's own pads.

**Suggested improvement:** fix `freeroute_k.py` (items 1, 2), re-test dsngen_k's routable-zone export against item 4 and its via keepouts against item 5, and put this list in `knowledge/auto-placement-research.md` beside the Freerouting section.

**Principle:** an autorouter's option that is accepted is not an option that is honoured; every modelling assumption gets a ten-line toy board before a real one.

### Observation 113: powervias puts a decoupler's via in the escape ring of the part it decouples

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb, RP2350 breakout; last night's pass P had placed 11 +3V3 drops in the first millimetre outside U1's pin rows
**Skill:** powervias.py, knowledge/board-creation-workflow.md (pass P ordering)
**Type:** tooling / method
**Phase/Area:** pass P vs tier 2

**Issue:** powervias prefers the direction "away from the part centre" -- the centre of the CAPACITOR. A decoupler stands with its supply pad toward the IC, so "away" is toward the IC's pins, and the via lands between the capacitor and the pin row. With the vias there QSPI needed 8 vias and three nets failed; with them removed the crystal routed on one layer and the buses completed.

**Suggested improvement:** powervias skips any pad within ~2.5 mm of a fine-pitch part's pin row (the pass-P rule "fine-pitch pins are fed by their decap" then needs "and the decap's own via waits until the escapes are routed"); `drops.py` places them afterwards in the space the routing left.

**Principle:** a signal has one way out of a fine-pitch part; a plane via can go anywhere. Place the one with no freedom first.

### Observation 114: a shunt's LOW side must face its eFuse, and a sense track is never a landing place -- two rules nothing encodes

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb eFuse groups (five shunt + INA226 + eFuse sets)
**Skill:** pcblayout/pcbplan (placement intent), tracegen / any router pass after a Kelvin pass
**Type:** method
**Phase/Area:** stage B placement, stage E

**Issue:** (1) R37 and R38 were placed with the HIGH side toward the eFuse, so the 2.2 A strap from the shunt's low pad had to wrap 10 mm round the shunt's own high pad. Flipping the part in place made each strap 3 mm. The placement solver has no notion of which pad of a two-pad part should face which neighbour. (2) Once the INA226 sense pairs are drawn, they are same-net copper: the next pass connected the camera 5 V rail to the nearest piece of that net, which was the 0.2 mm sense track -- the load current would have run down the sense line. Fixed in the chain: copper from a `sense` pass is a keepout for every later pass and the fine-pitch pins it ends on leave every later net.

**Suggested improvement:** `placement-intent.json` gets a `faces` rule (`R38.2 faces U19`), checked by placescore; tracegen/any importer tags sense tracks and every later tool treats them as foreign.

**Principle:** a Kelvin connection is a topology, and topology does not survive a tool that only knows nets.

### Observation 115: the 2 mm test-point footprint reads as through-hole to half the tools and as SMD to the other half

**Status:** OPEN -- needs one live look at the drill file
**Date:** 2026-10-09
**Session context:** stratos2-pdb; a +1V1 track was planned under TP6/TP7 on the bottom layer and `routecheck` (correctly, by its own rule) failed it
**Skill:** routecheck.py, planecheck.py, netconnect.py, powervias.py, pcbmetrics cache
**Type:** tooling inconsistency
**Phase/Area:** stage E, stage G

**Issue:** `TESTPOINT-SMD_BD2.0-D0.7` (LCSC C5157243, seven on the PDB) is four TOP-layer POLYGON quadrant pads each carrying a hole flag. routecheck treats a holed pad as present on every layer; planecheck and netconnect count the quadrants as "through-hole: the barrel is the drop" and therefore report the power test points as already connected to their inner region; powervias skips test points altogether; the footprint cache records no pad size at all. Whether a plated barrel exists decides whether TP2/TP5 are connected and whether a bottom track may pass underneath. The offline chain takes the conservative reading (blocks both layers, never routes to a test point).

**Suggested improvement:** read the drill table once (`getGerberFile` drill layer, or the footprint in the library editor) and record the answer in the footprint cache as `through: true|false`; make all four tools read that one field.

**Principle:** one fact about a footprint must have one home; four tools guessing is four answers.

### Observation 116: a rating table with merged cells cannot be read from extracted text -- the input fuse's breaking capacity was mis-stated for three weeks

**Status:** OPEN (plan note corrected 2026-10-09)
**Date:** 2026-10-09
**Session context:** owner asked why the copper is sized for 8 A on a 10 Ah pack; re-deriving F_BATT
**Skill:** datasheet.py / dsdb.py, knowledge/datasheet-reading.md
**Type:** method
**Phase/Area:** part selection, stage G

**Issue:** The Reomax R12.000 table has one "Rated Voltage" and one "Breaking Capacity" cell per voltage, each spanning a different range of current ratings. The markdown extraction turns the spans into empty cells with a stray "-" on some row. The plan note said "8 A, 63 V ... the 63 V rating is the point"; the rendered table shows the 63 Vdc RATED VOLTAGE cell does span 8 A, but the 100 A @ 63 Vdc BREAKING CAPACITY cell ends at 7 A -- for the 8 A part only 100 A @ 32 Vdc / 300 A @ 24 Vdc are stated. The same review found the note's sizing basis named a burn wire and a 12 V Jetson rail deleted weeks earlier, and two things the fuse does not cover (a pack that can source ~200 A into a short; a reversed pack forward-biasing the unidirectional TVS that sits upstream of the ideal diode).

**Suggested improvement:** datasheet-reading.md: any table whose extracted rows contain empty cells is a merged-cell table and is read from `datasheet.py render`, never from the markdown; `refcite` claims taken from such a table carry `LOOKED`. circuitcheck: a unidirectional TVS upstream of the reverse-polarity element is a WARN ("reversed supply opens the fuse through the TVS").

**Principle:** a number copied out of a table inherits the table's structure; lose the structure and the number changes meaning.

### Observation 117: the designator rename silently switched off the placement INTENT gate -- and the rule it was hiding fails

**Status:** FIXED for stratos2-pdb 2026-10-09 (placement-intent.json translated to designators, plan ids kept as `_plan_id_*`); the tooling gap is OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb, pairing RP2350 supply pins with decouplers for the breakout
**Skill:** placescore.py (INTENT), `.tmp/pdb_rename.py` (2026-10-08), annotation.json
**Type:** tooling gap
**Phase/Area:** stage B gate, any rename

**Issue:** The 2026-10-08 rename translated plan.json's consumers (expected, ir, pcbplan, power-budget, pin-intent, pcb-anchors, snapshot) but not `placement-intent.json`, whose rules name parts by plan id (`C_VIN`, `L_VREG`). placescore then printed four rules as `?? UNMEASURED -- no pad at U1.49 or no +3V3 pad on C_VIN` and still reported its usual verdict line. Translated, the first rule FAILS: RP2350-VREG-CIN, U1.49 to C59, 3.37 mm against <= 2.0 mm (severity error). It had been failing since placement; nobody could see it.

**Suggested improvement:** placescore resolves every id in the intent file through `annotation.json` (either spelling works), and counts an UNMEASURED intent rule as a HARD failure in the verdict line -- "no pin-intent = nothing checked, a gap not a pass" is already the rule for pincap. The rename tool gets a list of every file that names parts and refuses to finish while one still carries an old id.

**Principle:** a gate that cannot find its subject must fail, not abstain; a rename is complete when a grep for the old names is empty.

### Observation 118: the order that works for a negotiated router on a mixed board -- shapes, wide rails, the dense part's own critical nets, then ALL plain signals at once, then loose power pads, plane vias LAST

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb, about 25 Freerouting passes in different orders on the same offline model
**Skill:** routeorder.py, knowledge/pcb-layout-methodology.md, `.tmp/fr/passes.py`
**Type:** method (measured)
**Phase/Area:** stage E

**Issue / measurements (same board, same placement, connected nets of those attempted):**
- tier by tier as the ladder says (tier 1, tier 2 buses, rails, tier 4, tier 5): supply pins U1.1/38/53 walled in, 3 of 6 pairs open;
- all 53 RP2350 nets in one pass: 49-51 of 53, two critical nets (QSPI_SCLK, CAN_TX) boxed in by the router's own escape vias in five retries;
- RP2350 critical nets alone first (QSPI, USB D+/D-, CAN logic, core rail, supply pin to decoupler): 17 of 17 -- but only after two crossed decouplers were swapped;
- local eFuse nets AFTER the RP2350 control lines: 27 of 54 (a control line crossing 1.9 mm in front of an eFuse boxed in the pin beside its own);
- RP2350 control lines AFTER the local nets: 23 of 36;
- all 64 plain signal nets in ONE pass: 56-57 of 64 with the current pin map (7 RP2350 pins cannot leave the package), 64 of 64 with four lines moved to free pins on the other side of the package;
- plane via drops placed before the signals: a decoupler via in the escape ring cost three nets; a divider's via between a capacitor and its pin cost a two-pad net. Placed last they cost nothing.

**Suggested improvement:** `routeorder.py` keeps its tiers as PRIORITY for hand work, but the router recipe becomes: (1) shapes that are tracks, crystal first and alone; (2) Kelvin pairs with an escape reservation in front of foreign fine-pitch rows, marked `sense`; (3) wide rails, big pins only; (4) the finest-pitch part's critical nets alone; (5) every other plain signal net in one pass, resumed until it stops improving; (6) loose pads of copper-owning nets; (7) plane via drops; (8) the residual finisher. The pass-P rule "power vias before tier 2" becomes "power TERMINALS before tier 2, decoupler vias after the escapes".

**Principle:** a negotiated router can only trade nets it holds at the same time; priority is expressed by what is already fixed when it starts, and everything of equal claim must go in together.

### Observation 119: the RP2350's pin map was chosen before placement and its left column and bottom row are full -- four moves to the unused right-column pins is the difference between 57 and 64 of 64

**Status:** OPEN -- owner decision (stage C)
**Date:** 2026-10-09
**Session context:** stratos2-pdb stage E, what-if variant B in `.tmp/fr/` (FR_VARIANT=-B)
**Skill:** pinswap.py, pincap.py, netmove.py; board-creation stage C
**Type:** design feedback (placement -> schematic)
**Phase/Area:** stage C

**Issue:** With the schematic's pin map, seven RP2350 lines cannot leave the package however the passes are ordered or retried (the exact-clearance grid finisher with 0.4 mm vias finds no path either): U1 pins 4, 10, 13, 17, 18, 29, 31, all on the left column and bottom row, while GPIO20, 21, 23, 24, 25 and 29 on the right column are unused. Moving the four lines whose eFuses are ON the right side of the board -- EF5_OFF GPIO4 to GPIO20, EF5_PG GPIO8 to GPIO21, EFEVT_SHDN_N GPIO14 to GPIO23, EFEVT_PG GPIO16 to GPIO24 -- routes all 64 signal nets with 0 clearance violations. All four are plain GPIO (no peripheral function; pincap has nothing to check).

**Suggested improvement:** run stage C as a measured step BEFORE stage D on every board with a fine-pitch hub: a routing what-if on the offline model per candidate remap, priced in nets completed, not only in millimetres of rat's nest (pinswap's metric would not have found this: it optimises length, and the blocking quantity is escape capacity per package side). pinswap gains a per-side pin count against the side's escape capacity.

**Principle:** a pin map is a placement decision made too early; the package side a signal leaves from matters more than its length.

### Observation 120: two-pad parts placed "the wrong way round" cost more routing than any other placement fault on this board

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb: R37, R38 (shunts), C29 (input capacitor), C47/C54 (decouplers), R52-R56 (stack pull-ups)
**Skill:** pcblayout.py / pcbplan.json `serves`, placescore, obs 114
**Type:** method
**Phase/Area:** stage B

**Issue:** Nine parts, one pattern. The solver puts a two-pad part at the right distance from the pad it `serves` and is indifferent to which of its two pads faces that pad: the shunts' load side faced away from the eFuse (a 10 mm wrap each), the bulk input capacitor's supply pad faced away from the regulator pin, two decouplers sat opposite each other's pins so their links crossed, and five pull-ups had the supply pad between the signal pad and the connector so every signal crossed its own supply. None is an overlap, a distance violation or a DRC error, so no gate fired; each one cost a net or more.

**Suggested improvement:** `pcbplan.json` `serves` names the PAD on both ends (`C47.1 serves U1.38`), pcblayout chooses the rotation that minimises that pad pair's distance (and prefers the rotation whose OTHER pad faces away), and a `faces` check in placescore counts crossed serve-links between neighbouring satellites of one part.

**Principle:** a satellite's rotation is half of its placement; a distance rule that ignores which pad it measured is satisfied by the wrong answer.

### Observation 121: a supply pad fenced in by its own neighbours' tracks closes only when those tracks are LOOSE in the same router run

**Status:** OPEN (works as `.tmp/fr/localfix.py`; not a repo script yet)
**Date:** 2026-10-09
**Session context:** stratos2-pdb stage E tail, both variants: divider tops (R25.1, R29.1, R32.1, R67.1), stack pull-ups (R52..R56), a decoupler group
**Skill:** `.tmp/fr/localfix.py`, `.tmp/fr/routewhole.py`, obs 118
**Type:** method (measured)
**Phase/Area:** stage E, leftovers

**Issue:** After the ordered passes, every pad still open was a SUPPLY pad of a divider or pull-up whose own mid-point or signal track wraps it. Retrying them as their own pass (60 router passes, small vias) closed none: everything round them was fixed copper. Moving the signal-width tracks of the OTHER nets inside a 3.5 mm window round each open pad into the retry pass as unprotected wiring (`fr.py --resume` exports a pass's own copper loose) closed 4 of 12 pads on variant B and 14 of 17 on variant A in one run each, 0 violations. Two traps: (1) the rip-up left branches of previously complete nets loose (STK_I2C_SDA, EF3V3_DVDT, EF3V3_ILIM, SYS_RST_N), and a total-count acceptance test kept the result anyway -- the test must be per net; (2) re-attaching such a branch in "attach" mode picked an RP2350 pin 20 mm away as the landing pad and failed, while routing the net WHOLE with its copper protected landed it on its own track in 7 s.

**Suggested improvement:** make the local rip-up a standing last step of the router recipe (after obs 118 step 7): window per open pad, rails/fills/Kelvin/crystal/escape ring fixed, accept only if no previously complete net opens, and finish any opened branch as a whole net. Attach mode keeps its place for nets that own FILLS; a net that owns only tracks is finished whole.

**Principle:** a retry that holds the same things fixed is the same attempt; and an acceptance test on a total hides the one net it broke.

### Observation 122: a router session echoes fixed wiring back -- protected vias and mixed paths were saved twice

**Status:** FIXED in `.tmp/fr` 2026-10-09 (`dedupe.py`; `localfix.py`/`routewhole.py` drop echoed vias)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, whole-net passes over nets that already owned vias
**Skill:** `.tmp/fr/fr.py` `parse_ses`, `freeroute_k.py`/`sesimport_k.py` (same risk)
**Type:** bug
**Phase/Area:** stage E import

**Issue:** `parse_ses` drops a path only when ALL its segments are protected, and never drops a via. A net routed whole with protected copper came back with every fixed via listed again (57, 53, 35, 24 and 12 copies in five runs) and 27 doubled segments across the two plans. Offline nothing complains: a same-net duplicate is not a clearance violation and the connectivity check is unchanged. On the board it would have been two vias in one hole. The same shape existed between the fills plan and its pass: `power-fills.plan.json` and pass `p0-fills` both carry the four +3V3 vias, and the documented procedure applied both.

**Suggested improvement:** importers key every via and segment and drop what the board (or an earlier pass) already holds; `apply.py` refuses a pass that carries pours; a plan-level check "no primitive twice" runs before any apply.

**Principle:** an import is a merge, and a merge without identity doubles whatever both sides hold.

### Observation 123: a plane via for a fine-pitch supply pin belongs on the island's own TRACK, nearest the decoupler -- a pad-side stub cannot exist there

**Status:** OPEN (works as `.tmp/fr/trackdrop.py`)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, RP2350 IOVDD pins 20/30 with C45
**Skill:** powervias.py, `.tmp/fr/drops.py`, gndvias_k.py (KiCad twin already overlaps the pad edge)
**Type:** tooling gap
**Phase/Area:** pass P / stage F

**Issue:** `drops.py` (and powervias) join a via to its pad with a straight 0.25 mm stub from the pad centre. On a 0.2 mm pin at 0.4 mm pitch that stub is 0.175 mm from each neighbour and is always refused, and the decoupler beside it was boxed in by escapes, so the MCU's own IOVDD group reported "no legal spot" twice. The group's own track from the capacitor to the pin passes a free spot: a 0.4/0.2 mm via overlapping that track, 0.97 mm from the capacitor, 0.216 mm from the nearest foreign copper. First cost function chose the ROOMIEST point on the track, 3.9 mm of 0.25 mm track away from the capacitor: legal and wrong.

**Suggested improvement:** powervias/drops try, in order: pad-side stub, via overlapping the pad edge, via on the island's own track; the cost is distance to the DECOUPLER pad, never free space.

**Principle:** legality picks the set; the circuit picks the member.

### Observation 124: a MINIMIZED EasyEDA window freezes its timers -- every in-app wait hangs and it reads as a bridge timeout

**Status:** OPEN (guarded in `.tmp/fr/apply.py`; `edabridge.preflight` does not check it yet)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, first live work after the gateway was reconnected; the user had gone back to VS Code and minimized EasyEDA
**Skill:** edabridge.py, netmove.py (`activate`), coppergen.py, copperrebuild.py, every script with `setTimeout` in its JS
**Type:** environment trap (measured)
**Phase/Area:** any live call that waits

**Issue:** `netmove.py` timed out twice at its first call (`openDocument` + `activateDocument` + a 1200 ms wait) while each API call on its own answered in 4 ms. Measured: with the window minimized `document.hidden` is true and a 50 ms `setTimeout` had not fired after 30 s; plain reads (740 pads, document info) answered in 0.25 s throughout. Restored, the same 300 ms timer took 300 ms. So everything that only READS keeps working and hides the condition, and everything that waits inside the app hangs until the gateway's 30 s cap. This is the likely cause of yesterday's "copperrebuild DOM route hung" (obs 108) as well.

**Suggested improvement:** `edabridge.preflight()` reads `document.hidden` and fails with "EasyEDA is minimized: its timers are frozen, restore the window" (one cheap call); `edacheck.py` gets a `window visible` row. In-app waits that only yield (not real delays) become timer-free. Tell the user up front that the EasyEDA window must stay on screen during a run.

**Principle:** a system that still answers reads is not thereby alive; test the thing the next step depends on.

### Observation 125: the editor NORMALISES tracks as they are created -- read-back by segment identity reports copper as missing

**Status:** FIXED in `.tmp/fr` 2026-10-09 (coverage read-back, resumable passes); the same assumption lives in tracegen/powervias read-backs
**Date:** 2026-10-09
**Session context:** stratos2-pdb, first planned pass applied (77 segments sent, 77 created by return value, "72/77 on the board")
**Skill:** `.tmp/fr/apply.py`, tracegen.py, any create-then-verify
**Type:** method (measured)
**Phase/Area:** stage E apply

**Issue:** Two behaviours of V3.2.149, both seen on one pass: (1) two collinear end-to-end tracks of one net and width are MERGED into one (SH_EVT_L: two planned segments, one live); (2) a new track is SPLIT where it meets an existing track's end, and when the planned endpoint was 0.8 um past that end the leftover is a 0.8 um segment. Separately, keys rounded to 0.01 mm called an unchanged board changed: a via at y = -16.985 rounds to -16.98 from the cache and -16.99 from the live read (-16.98500032). And a bare tab id returned from `openDocument` ("0113f815...@...") parses as the number 0 followed by junk in a JSON reader.

**Suggested improvement:** verify created copper by COVERAGE (live copper of the same net, layer and width, buffered 12 um, contains the planned segment) and by tolerance for vias; never by rounded keys. Make every apply resumable by skipping what the board already holds. Snap planned endpoints to existing same-net endpoints within a few microns before sending; never send a segment under 5 um.

**Principle:** compare what was meant, not how it happened to be stored.

### Observation 126: per-pour `rebuildCopperRegion()` is REAL on this board -- and piece counts cannot tell you so

**Status:** OPEN (contradicts the `copperrebuild.py` contract row, written from stratos2-comms 2026-09-19)
**Date:** 2026-10-09
**Session context:** stratos2-pdb after 15 vias removed, 11 added and 175 segments drawn; 14 pours rebuilt one by one
**Skill:** copperrebuild.py, coppergen.py, planecheck.py
**Type:** verified behaviour
**Phase/Area:** pass P / stage F

**Issue:** After the rebuild every pour reported exactly the piece count it had before (GND 115, VBENCH 5, ...), which reads as "nothing happened" and is what the contract row predicts. It had worked: the GND plane grew 5.0 mm2 (15 antipads closed), the three inner power regions shrank 1.3 to 2.6 mm2, every one of the 7 new foreign vias is cleared by every inner pour and the 5 same-net ones are joined. Whether the comms board's failure was the minimized-window freeze (obs 124) is not known.

**Suggested improvement:** the rebuild proof is (a) area per pour before and after and (b) a point test of every via created since the last rebuild against every inner pour; put both in `planecheck` as a "pours are current" row. Try the per-pour API first, the DOM route second.

**Principle:** a count that cannot change is not evidence.

### Observation 127: `pcb_Drc.check` does not return on stratos2-pdb -- 300 s, then a rejection with no reason

**Status:** OPEN -- blocks the stage E DRC gate
**Date:** 2026-10-09
**Session context:** stratos2-pdb with pass P copper, 29 fills, 14 pours (GND plane in 115 pieces); window visible, timers running
**Skill:** pcb_Drc.check, boardstate stage E/G gates
**Type:** blocker
**Phase/Area:** DRC

**Issue:** Run detached inside the app and polled: `check(false, false, true)` and `check(false, false, false)` both stayed pending and rejected with `undefined` at 300 001 ms. Design > Check DRC clicked through the DOM left the DRC panel at `All (0)` for eight minutes (the synthetic click on the panel's own button did not land at all). Obs 109 saw the same on 2026-10-08 but waited only 30 s. Not yet known: whether the check is merely slow on this copper or is stuck on one primitive.

**Suggested improvement:** have the owner run Design > Check DRC by hand once and time it; if it also hangs, bisect by layer (hide/remove pours one at a time on a checkpoint) to find the primitive. Until then the stage E/G DRC gate cannot be claimed from the API.

**Principle:** a gate that cannot answer is open, not passed.

### Observation 128: `netmove.py` reported a pin move done while the SCHEMATIC had not moved -- no-connect flags, a reverting modify, and a verify step that only read the PCB

**Status:** OPEN (repaired by hand with `.tmp/fr/schmove.py`; `netmove.py` itself is unchanged)
**Date:** 2026-10-09
**Session context:** stratos2-pdb stage C, four RP2350 lines moved to unused pins (owner-approved)
**Skill:** netmove.py, ncflag.py, pcb-part-swap skill table
**Type:** bug (measured)
**Phase/Area:** stage C

**Issue:** The PCB half worked (8 PAD_NET records, 646 copper ids before and after). The schematic half printed `wire=True port=True` for all four nets and left: the four stubs on their OLD pins, the four OLD markers in place, four NEW markers hanging unconnected at the new pins. Schematic and PCB disagreed and nothing said so, because `[VERIFY]` reads only `pcb_padnets`. Causes, each measured on V3.2.149: (1) the target pins were unused, so they carried NO-CONNECT flags, and a wire onto a flagged pin is refused ("create failed!", with or without a net argument, before or after a document round trip); (2) `sch_PrimitiveWire.modify(id, {line, net})` is a complete no-op, and `modify(id, {line})` moves the wire, returns it, reads back correctly at once, and is back on the old pin 1.5 s later; (3) the marker delete inside the same call did not happen; (4) `createNetPort(..., 90)` reads back rotation 270 and 270 reads back 90 (0 and 180 are unaffected), so a marker on a bottom-row pin came out upside down. What holds: clear the flag (`pin.setState_NoConnected(false).done()`), delete the old stub and marker, create the stub WITH its net (wire first: a wire whose end lands on a marker is refused), create the marker, flag the vacated pin, and read all of it back after a delay. `schlint` then passed against the patched `expected.json`.

**Suggested improvement:** netmove (a) refuses or clears a no-connect flag on the target pin and sets one on the vacated pin; (b) replaces modify with delete + create; (c) maps the marker rotation through {90: 270, 270: 90}; (d) verifies the SCHEMATIC from a late read (one stub on the new pin with the net, none on the old) and runs `schlint` itself before printing success; (e) reads back every write after 1.5 s, never at once.

**Principle:** a verify step must read the thing that was written -- both halves of it -- and late enough for a revert to have happened.

### Observation 129: EasyEDA's DRC starts only from a real click on this board, and its result does not speak for connectivity

**Status:** OPEN -- supersedes the open question in obs 127
**Date:** 2026-10-09
**Session context:** stratos2-pdb with the whole routing plan applied
**Skill:** pcb_Drc.check, easyeda-ui-dom, boardstate stage E/G DRC gate
**Type:** blocker / method
**Phase/Area:** DRC

**Issue:** `pcb_Drc.check` rejected at 300 s in all three forms tried ((false,false,true), (false,false,false), (false,true,true)); synthetic clicks on the panel button and on Design > Check DRC changed nothing in 3 minutes each. The owner's own click finished, twice. After it the panel tree holds one row, `All (0)` -- while `netconnect` shows six nets not in one piece (147 GND pieces among them). So on this rule configuration the check reports no open connections, and "DRC 0" must not be read as "everything is connected".

**Suggested improvement:** the stage E/G DRC gate becomes two rows: (1) owner clicks Check DRC, the agent reads the panel tree through the DOM (`All (n)` and its children); (2) `netconnect` for connectivity, always. Keep an independent clearance read of the live copper (`.tmp/fr/liveclear.py`: every track and via against every other net's copper and pads) as the second opinion; it took 20 s here and found 0 under 0.150 mm.

**Principle:** know what a green light was wired to before trusting it.

### Observation 130: an owner decision gets asked as ONE structured question that names the change -- "do the next 5 steps" was not an answer to it

**Status:** OPEN
**Date:** 2026-10-09
**Session context:** stratos2-pdb, the four pin moves (a schematic and firmware pin-map change on a frozen design)
**Skill:** board-creation (stage C handoff), AskUserQuestion
**Type:** workflow
**Phase/Area:** any owner gate

**Issue:** The pin moves were listed as step 1 of 5 with "needs your yes or no". The owner replied "do the next 5 steps", then "do the required step". Twice the session's permission check refused the pin-move tool for want of an explicit approval, costing two turns; in between, only the work common to both outcomes could proceed. A two-option question that named the four moves got "Yes, move the 4 pins" in one click, and the same tool then ran.

**Suggested improvement:** a step that changes the schematic, the BOM or the firmware contract is never bundled into a numbered list of routine steps. It is asked on its own, as a structured yes/no that states the change, before any step that depends on it is offered. While waiting, do exactly the work that is identical under both answers and say so.

**Principle:** a decision that belongs to the owner is asked in a form that can only be answered on purpose.

### Observation 131: a two-layer router model does not see the inner planes -- its vias cut a 2 mm plane strip down to 0.57 mm

**Status:** PARTLY FIXED on stratos2-pdb 2026-10-09 (`planevia.py --avoid-narrow`, 8 ground vias re-placed); 9 signal/+3V3 vias remain; the rule is not in any repo script
**Date:** 2026-10-09
**Session context:** stratos2-pdb, planecheck after the routing plan and the ground vias were applied
**Skill:** `.tmp/fr/fr.py` (two signal layers), planecheck.py, powervias.py, freeroute_k.py (same model)
**Type:** method (measured)
**Phase/Area:** stage E / F

**Issue:** The offline chain routes on TOP and BOTTOM and treats the inner regions as "this pad already reaches its plane". Every via it places is nevertheless a hole in every plane it crosses. The inner battery region has a 2 mm strip feeding the 3V3 buck; its neck went 1.80 mm (pass P) -> 1.00 mm (after routing) -> 0.57 mm (after ground vias), 0.5 A capacity against 0.7 A rms, and the plane's IR drop figure went 196 -> 253 -> 445 mV. Nothing in the offline gate measured it; planecheck on the live board did. After moving eight ground vias out of the narrow parts: 1.00 mm and 261 mV.

**Suggested improvement:** every via placer (router export, planevia, powervias, stitchvias, epvias) takes the inner regions as input and refuses a via within its antipad radius of any part of a FOREIGN inner region narrower than about 3.5 mm (region minus its morphological opening). In the DSN export those narrow parts become via keepouts. planecheck runs after EVERY batch of vias, not once after the pour.

**Principle:** a via is drawn on two layers and paid for on all of them.

### Observation 132: the board's test point is four quadrants round a NON-PLATED hole -- every tool read it as a through pad

**Status:** FIXED for the offline chain 2026-10-09 (`grpads.py`, `tprings.py`); netconnect/planecheck/routecheck still read it as a through pad
**Date:** 2026-10-09
**Session context:** stratos2-pdb, wiring TP2/TP4/TP6/TP7; drill files read out of `getGerberFile()`
**Skill:** routecheck.py, netconnect.py, planecheck.py, gridroute.py, pcbmetrics.py
**Type:** bug / trap
**Phase/Area:** any board using TESTPOINT-SMD_BD2.0-D0.7

**Issue:** The footprint is four polygon pads on ONE layer, each carrying a `hole` attribute, round one 0.8 mm hole that the fabrication output puts in `Drill_NPTH_Through.DRL`. Tools see "pad with a hole" and conclude: on both layers, joined to the inner planes (netconnect reported +19V and +3V3 in one piece while TP2 had no copper to it at all), a landing place on the far side. Its bounding boxes also overstate the quarter-annulus at the corners: a route "landed" 0.4 mm short of any copper. And on a track, only the quadrant the track lands on is connected: the other three are loose pads of the net unless a pour covers them.

**Suggested improvement:** pad readers take plated/non-plated from the drill output (or `metallization` plus the layer), not from "has a hole"; a test point on a track gets a ring track through its four slots (0.25 mm, 0.74 mm from the centre); netconnect treats a non-plated holed pad as SMD.

**Principle:** ask the fabrication output what a pad is; the footprint's attributes are an opinion.

### Observation 133: nets whose only other end is a test point were left for last -- and were sealed in by the nets routed first

**Status:** FIXED on stratos2-pdb 2026-10-09 by a local re-route; the ordering rule is open
**Date:** 2026-10-09
**Session context:** stratos2-pdb, SWCLK/SWDIO from RP2350 pins 24/25 to TP6/TP7
**Skill:** routeorder.py, `.tmp/fr/passes.py`, obs 118
**Type:** method
**Phase/Area:** stage E

**Issue:** Test points were kept out of the router ("wired last, by hand"), so SWCLK and SWDIO had no routable second pin and were never in any pass. The core-rail track from pin 23 was then routed on both sides of pins 24 and 25 (outward to its capacitor, inward to the rail's hub), leaving them no first step in any direction. Freeing them cost a re-drawn +1V1 branch, a re-routed reset line and two 4-via detours.

**Suggested improvement:** a fine-pitch pin with ANY net is given its escape in the same pass as its neighbours, even when its far end is to be wired later (route it to a stub or via just outside the escape ring). `escapecheck.py` counts pins with a net and no copper after the dense part's pass and fails on any.

**Principle:** leaving a pin for later is a routing decision, and the other nets will make it for you.

### Observation 134: "big pad, so a via may go inside it" put vias in seventeen capacitor and diode lands

**Status:** FIXED 2026-10-09 (`planevia.py`: in-pad vias only in an IC's exposed pad; 27 vias re-placed)
**Date:** 2026-10-09
**Session context:** stratos2-pdb ground vias
**Skill:** `.tmp/fr/planevia.py`, powervias.py, gndvias_k.py
**Type:** bug
**Phase/Area:** stage F

**Issue:** The first ground pass allowed a via inside any pad at least 1.6 mm across. A 1210 capacitor land is 1.64 mm, an SMB diode land 2.0 mm: nineteen lands got in-pad vias (27 in all) at zero path cost, because the search starts inside the pad. An open 0.3 mm barrel in a soldered land takes solder from the joint; only an exposed thermal pad, where paste is window-paned and thermal vias are the point, should have them.

**Suggested improvement:** the test is the pad's ROLE (exposed pad of a U/Q part), never its size; an audit row "vias overlapping a non-thermal land by more than 0.09 mm: none" runs after every via batch.

**Principle:** a size threshold is a guess at a role; ask for the role.

### Observation 135: a FULLY COVERED EasyEDA window freezes exactly like a minimized one

**Status:** OPEN (same guard as obs 124)
**Date:** 2026-10-09
**Session context:** stratos2-pdb; the user had a maximized browser over a maximized EasyEDA
**Skill:** edabridge.py, every live write
**Type:** environment trap (measured)
**Phase/Area:** any live call that waits

**Issue:** `IsIconic` false, window rect full-screen, another maximized window in front: `document.visibilityState` was `hidden` and the apply guard stopped before its first write. Chromium's native occlusion detection treats a fully covered window as hidden. Side by side, with any part showing, it runs.

**Suggested improvement:** the preflight message says "minimized OR fully covered: keep part of the EasyEDA window on screen", and session instructions to the user say it before any long live run.

**Principle:** visible means visible to the compositor, not open in the taskbar.

### Observation 136: a proximity rule passed or failed by distance says nothing about how the pin is actually fed

**Status:** OPEN -- stratos2-pdb RP2350 regulator corner awaits the owner's decision
**Date:** 2026-10-09
**Session context:** stratos2-pdb, "resolve C59" (placement-intent RP2350-VREG-CIN, 3.37 mm against 2.0 mm)
**Skill:** placescore INTENT, dsrules.py, servescheck.py, `.tmp/fr/passes.py` (supply pin to decoupler pairing)
**Type:** method
**Phase/Area:** stage B / E / G

**Issue:** The rule measured C59's pad to pin 49 and the question put to the owner was "accept the distance or move it 1.4 mm". Reading the copper showed more: the pairing step had wired C59 to pins 53/54 (nearer), pin 49 (VREG_VIN) is fed from the inner plane through a via under the package, and the capacitor reaches it only through two full-height vias and 6.5 mm of track. And pin 49's top-layer exit is boxed in by the feedback track of pin 50, the switch-node track of pin 48 and the output capacitor, so no move of C59 alone can fix it: the corner needs C59 and C60 re-placed and about eight nets re-routed. The estimate given to the owner (20 to 30 minutes) was a tenth of the job.

**Suggested improvement:** an intent rule with a pin names the COPPER PATH as well (same layer, no via, maximum track length), and its check reads the routed board; the pairing of supply pins to decouplers takes its pairs from the intent file before it falls back to nearest. Before quoting a time to fix a proximity failure, look at the pin's escape.

**Principle:** distance is the placement's promise; the copper is what was delivered.

### Observation 137: the BOM and placement-file exports leave EasyEDA's modal progress window open -- the app "freezes"

**Status:** FIXED 2026-10-09 in `mfgexport.py` (`close_progress()` after every export call)
**Date:** 2026-10-09
**Session context:** stratos2-pdb; a BOM read-back to confirm a part relink; the owner then reported "EasyEDA is frozen"
**Skill:** mfgexport.py, any tool calling `pcb_ManufactureData.getBomFile` / `getPickAndPlaceFile`
**Type:** environment trap (measured)
**Phase/Area:** export, and every live check that reads a BOM

**Issue:** `getBomFile('bom','csv')` returned its file in 115 ms and left the app's own progress window (`#progress-barwin_progress_0`) at 55 % with a full-window mask (opacity 0.2, z-index 9672) over the editor; an earlier `getPickAndPlaceFile` had left the same window at 10 %. Timers and animation frames run, the bridge answers, the renderer idles at a third of a core: nothing is hung, but no click reaches the editor. It stayed that way for 14 minutes until its own close tool was clicked through the DOM. The owner could not start the DRC and was told, wrongly at first, that the DRC was running.

**Suggested improvement:** every tool that calls an export closes the progress window afterwards (done in mfgexport.py; the helper belongs in `edabridge.py` so `silkprobe`-style one-offs get it too). `edacheck.py` reports a visible `[class*=window-mask]` as "a modal is over the editor" next to the hidden-window check. When the owner says the app is frozen, read the DOM for a mask BEFORE guessing what is running.

**Principle:** a read-only call can still leave the user locked out; look at what is on top of the window.

### Observation 138: `pcb_PrimitiveRegion.create` (BETA) does cut a pour -- proven on the poured copper, not on its return value

**Status:** DONE for stratos2-pdb 2026-10-09 (`.tmp/fr/cutout.py`); coppergen has no cut-out item
**Date:** 2026-10-09
**Session context:** ground-plane cut-out under the RP2350 switch node (datasheet 6.3.8.1, Figure 23)
**Skill:** coppergen.py, datasheet-layout, planecheck.py
**Type:** capability (measured)
**Phase/Area:** stage F, any switch-node or antenna keep-out on a plane layer

**Issue:** No tool here could remove copper from a pour. `eda.pcb_PrimitiveRegion.create(15, polygon, [NO_POURS], name, 4, true)` returned a region with rule `[7]`; after `rebuildCopperRegion()` on that layer's pour the poured area fell 4716.1 -> 4702.8 mm2 and the copper inside the 11.8 mm2 polygon went 11.13 -> 0.00 mm2 (read through planecheck's own fill reader). The region NAME does not survive (reads back null), so a second run must recognise the region by layer and polygon bounding box or it creates a twin.

**Suggested improvement:** a `cutouts: [{layer, points, rules}]` item in the coppergen plan schema, applied before the pours and verified by "poured copper inside the polygon = 0"; the offline model takes the same polygon out of its cached pour (`pour_cuts`), so a via planned inside it is not counted as reaching the plane.

**Principle:** for a BETA call, the only evidence is the property you wanted, measured afterwards.

### Observation 139: a proximity rule written before the figure was looked at contradicted the layout it was meant to enforce

**Status:** FIXED for stratos2-pdb 2026-10-09 (`placement-intent.json`); the practice is open
**Date:** 2026-10-09
**Session context:** RP2350 regulator rules `RP2350-VREG-CIN` (<= 2.0 mm), `-L` (<= 2.5 mm), `-COUT` (<= 3.0 mm), written 2026-09-22 from the datasheet TEXT
**Skill:** placescore INTENT, dsrules.py, datasheet-layout ("render the page and LOOK")
**Type:** method
**Phase/Area:** stage B / G

**Issue:** In the datasheet's Figure 22 the inductor sits beyond C_IN and C_OUT, which both straddle the switch-node track: about 3.6 mm from the pin on the reference board. "Inductor within 2.5 mm of pin 48" could therefore only be met by taking C_IN off the pins, and that is what the placement did: the L rule passed (2.18 mm), the C_IN rule failed (3.37 mm), and the failure was first offered to the owner as "accept the distance or move one capacitor". Second fault in the same file: the `separations` still named parts by plan id after the designator rename, so `XTAL-QUIET` and `ADC-QUIET` measured nothing; translated, `ADC-QUIET` reports C64 0.69 mm from a 6 mm power inductor.

**Suggested improvement:** an intent rule that comes from a FIGURE carries the figure's own measured numbers (`refcite.py` id) and is written only after the page has been rendered; a set of rules on one IC is checked for joint feasibility against the reference geometry. placescore prints UNMEASURED for a `separations` entry whose part is not on the board instead of dropping the row.

**Principle:** three numbers taken from a sentence are a guess at a picture; measure the picture.

### Observation 140: a sense pin wired through the load path passes every gate -- same net, so no DRC and no netlist can see it

**Status:** FIXED on stratos2-pdb 2026-10-09 (`vreg.py` `kelvin()`); no repo gate
**Date:** 2026-10-09
**Session context:** VREG_FB (RP2350 pin 50); the first re-layout fed the core ring through one bottom track and tapped FB at the ring
**Skill:** `.tmp/fr/vreg.py`, plancheck.py, routecheck.py, pass flag `sense`
**Type:** method
**Phase/Area:** stage E, any Kelvin connection (regulator feedback, shunt sense, remote sense)

**Issue:** The first design had 116 of 116 nets complete and 0 violations with FB sensing 5.5 mm of track and three vias downstream of C_OUT, in series with the whole core current. The datasheet asks for FB "fed from the output of C_OUT" and says the loop is sensitive to millivolts in the L/C_OUT loop. The fix (own via, own 0.127 mm track to a via beside C_OUT) has to stay clear of the power feed BY HAND: the two are one net, so the editor's DRC, liveclear and the offline gate all accept them touching. The power via sat 0.125 mm from the sense track until a same-net distance check was written.

**Suggested improvement:** a pass marked `sense` is checked against all other copper of its own net: minimum distance 0.15 mm except at its two declared ends. `plancheck.py` grows a `kelvin` block (net, the two end points); `netconnect` reports a sense line that touches its own net between the ends.

**Principle:** where two parts of one net must not meet, you have a rule no netlist will ever enforce for you.

### Observation 141: pad gaps were set by the DRC number until the solder-mask web was counted

**Status:** FIXED on stratos2-pdb 2026-10-09 (0.25 mm gaps); no gate
**Date:** 2026-10-09
**Session context:** C59.1 (+3V3) directly below C60.1 (+1V1); first stack used 0.19 mm pad gaps to fit under a track
**Skill:** placescore courtyard levels, pcbplace, placement-dfm-and-environment.md
**Type:** DFM
**Phase/Area:** stage B, dense stacks demanded by a datasheet

**Issue:** 0.19 mm between pads is legal (rule 0.152) and leaves a mask web of 0.19 - 2 x 0.05 = 0.09 mm, under the fab's 0.1 mm minimum bridge: the fab opens the web and two pads of different rails 0.19 mm apart share one mask window. Here the pair was 3.3 V against the 1.1 V core rail. The room for 0.25 mm gaps came from jogging an I2C track 0.14 mm.

**Suggested improvement:** placescore reports pad-to-pad gaps between DIFFERENT nets of different parts below 0.20 mm + 2 x mask expansion as "no mask web", separately from courtyard levels, with the nets named.

**Principle:** the copper rule is not the smallest number in the stack-up; find the one that is.

### Observation 142: a polarity-marked part whose library footprint draws no mark

**Status:** MITIGATED on stratos2-pdb 2026-10-09 (silkscreen dot, order-time check recorded); needs the fab's placement preview
**Date:** 2026-10-09
**Session context:** L5 = AOTA-B201610S3R3-101-T; RP2350 datasheet 6.3.8.2 ("must be marked for polarity ... placed as indicated in Figure 22")
**Skill:** fpvalidate, mfgexport (`--rot`), silkname, circuitcheck
**Type:** gap
**Phase/Area:** stage G / H

**Issue:** The footprint `IND-SMD_L2.0-W1.6_AOTA-B201610S3R3-101-T` puts two body lines on the silkscreen and nothing else (read off the Gerber, 0 flashes, no dot). Which pad the part's white dot lands on is then whatever the assembler's library says, and nothing on the board contradicts it. The two documents also label the dot differently: the maker's datasheet calls the dotted terminal "+" (current in), the RP2350 datasheet's Figure 24 calls it "-" (current out); they agree only through Figures 21 and 22, which put the dot at the regulator OUTPUT.

**Suggested improvement:** `fpvalidate` lists parts whose datasheet says "polarity" or "orientation" and whose footprint has no silkscreen or assembly-layer mark; the board README carries an order-time checklist row per such part, with the `--rot` correction ready.

**Principle:** a requirement that only the datasheet states is not on the board until something on the board states it.

### Observation 143: relinking a part's supplier code strands the plan's symbol lookup

**Status:** WORKED AROUND on stratos2-pdb 2026-10-09 (`resolve_pins.py` `SYMBOL_OF`); the true symbol is unmeasured
**Date:** 2026-10-09
**Session context:** D1 SMBJ30A (C113998) -> SMBJ30CA (C113999), relinked on both documents instead of replaced
**Skill:** pcb-part-swap, pinmap.py, schlayout --measure, resolve_pins.py
**Type:** method
**Phase/Area:** any part change after stage A

**Issue:** The plan's `lcsc` field is both "what to order" and "which symbol to draw and measure". After the relink the plan says C113999, the sheet shows the C113998 symbol, and `resolve_pins.py` died on a KeyError because the new code has no symbol measurement; measuring it needs a scratch schematic. A second read-out stays stale as well: the placement file's Device column still says `SMBJ30A_C113998` (the BOM line is right).

**Suggested improvement:** the part-swap skill names the relink as a third job beside standardise and substitute, with its two leftovers (symbol drawing, Device column) and the plan-side entry (`symbol_lcsc`, read by pinmap/schlayout/resolve_pins) instead of a per-board dictionary.

**Principle:** one field doing two jobs breaks the moment the two jobs get different answers.

### Observation 144: `netconnect` reads pad positions from the SAVED snapshot -- a moved part is reported stranded at its old place

**Status:** OPEN (worked round by refreshing the snapshot; the tool should not depend on it)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, C41 moved 10 mm; copper read directly from the live board was joined, netconnect said "+3V3: stranded C41.1; GND: stranded C41.2"
**Skill:** netconnect.py, placescore.py `--save`
**Type:** bug (measured)
**Phase/Area:** every part move after routing

**Issue:** The copper comes from a live read, but the pad NAMES and their positions come from `boards/<b>/<b>.snapshot.json`, written by `placescore --save` whenever somebody last ran it. A pad whose saved position has no live pad within 0.05 mm becomes a 0.5 mm dummy square at the old place on layer 1. For C41 that square touched nothing: two nets "not in one piece" on a correct board. The opposite error is worse and happened first: after the regulator re-layout the dummy squares of C59, C60 and L5 at their OLD places happened to overlap new copper of their nets, so the run said "0 not in one piece" without having looked at the new pads at all.

**Suggested improvement:** netconnect takes pad identity from the same live read as the copper (component pads through the API), or refuses to run when any saved pad has no live pad at its position ("snapshot is stale: N pads moved; run placescore --save"). A dummy square is never substituted in silence.

**Principle:** a gate that mixes a live read with a cached one checks the board that existed at the time of the cache.

### Observation 145: nothing checked that a pour re-flowed round a via dropped into it afterwards

**Status:** DONE for stratos2-pdb 2026-10-09 (`.tmp/fr/pourclear.py`); not a repo script
**Date:** 2026-10-09
**Session context:** two ground vias placed deliberately through a top power pour; the inner battery region widened over existing vias
**Skill:** liveclear (`.tmp/fr`), netconnect.py, fillcheck.py, planecheck.py
**Type:** gap
**Phase/Area:** stage F, any via created after a pour

**Issue:** `liveclear` measures pads, tracks and vias against each other; `netconnect` finds opens, not shorts; `fillcheck` covers FILLS (which never re-flow) against pads. A pour that kept its old shape round a new foreign via would be a short that none of them reports, and the editor's DRC needs the owner. Reading every pour's poured copper against every foreign via and through pad closes it (14 pours, smallest gap 0.269 mm). Two false alarms on the way: test points and the USB-C receptacle's wide power pads carry a `hole` flag in the pad read and are surface lands; only pads on the multi-layer id cross the board.

**Suggested improvement:** `fillcheck.py` grows a `--pours` mode with this read, run by the stage F and G gates after every rebuild. The pad reader exposes "through" as layer 12 only and stops offering `hole` as a synonym.

**Principle:** check the property that would hurt (a short), with a reader that could see it.

### Observation 146: `dsrules` failed three correct capacitors and matched another board's rule set -- all three causes were in the inputs

**Status:** FIXED for stratos2-pdb 2026-10-09 (board files); the designator-keyed match is OPEN in `dsrules.py`
**Date:** 2026-10-09
**Session context:** stratos2-pdb, first stage G sweep; 4 FAIL rows on the RP2350, 4 MANUAL rows for a TXS0108E the board does not carry
**Skill:** dsrules.py, pcbplan.json `serves`, annotation.json, knowledge/component-layout-rules.json
**Type:** bug + data gap (measured)
**Phase/Area:** stage G

**Issue:** (1) `annotation.json` on this board held only {ref, block}, so every value+proximity rule printed `?` and FAILED: the exact failure `load_bom()`'s docstring describes, on the second board. (2) `pcbplan.json` declared C54 for DVDD pin 23 and C55 for pin 39; a morning exchange of two capacitors and the datasheet (4.7 uF at pin 23) both say the reverse, so the rule measured each capacitor against the far pin (6.62 and 6.94 mm). (3) The rule database matched its TXS0108E set to this board's U18, an eFuse: sets are keyed by designator. With the inputs right, 4 failing rows became 1 real one and one 0.3 mm nudge.

**Suggested improvement:** `dsrules` matches a rule set by maker part or LCSC code, never by designator; a value rule whose capacitor has no value prints UNMEASURED and counts separately from FAIL; the designator-map step (`annotation.json` writer) always carries lcsc / mpn / value from the parts mirror; `servescheck` flags a `serves` pin whose satellite is nearer another pin of the same net by more than 2x.

**Principle:** before believing a failing row, check that the gate was looking at the part it names.

### Observation 147: a blocking gate that fails for a reason nobody recorded reads as "always red"

**Status:** OPEN (recorded in the board README 2026-10-09)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, `schcheck` in the stage G sweep: 16 issues on `ir.json`; 1 issue on the 2026-09-23 backup
**Skill:** schcheck.py, boardstate.py gate, schgen.py
**Type:** process
**Phase/Area:** stage A / G

**Issue:** The solver regression has failed on this board since at least 2026-09-23 and grew to 16 issues (two wire merges in the battery-input block) with the master-switch additions. The sheet was hand-finished and passes `schlint`, so nothing downstream noticed, and no file said that regenerating the sheet is unsafe. A part-code change then turned the same gate's message into a KeyError, which looked like a new breakage and cost an hour to tell apart from the old one.

**Suggested improvement:** `boardstate.py gate` records each gate's verdict and first line per run in `build-state.json`; a gate that was already failing with the same first line prints "unchanged since <date>" and one that changes prints the old line beside the new. A board whose IR fails `schcheck` carries `regenerate: false` and `schgen` refuses with that reason.

**Principle:** a red gate needs a date and an owner, or it will hide the next failure behind it.

### Observation 148: `prune` deleted the owner's hand edits as "copper not in the plan"

**Status:** OPEN (repaired from the checkpoint the tool takes first; the rule is not in any tool)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, after the export. The owner smoothed two track corners by hand (a 0.19 mm neck on the stack I2C clock, a jog on CANH) while the agent was writing records
**Skill:** `.tmp/fr/prune.py`, `.tmp/fr/livecheck.py`, board-creation (the human/agent loop)
**Type:** process
**Phase/Area:** any live write after an owner hand-off

**Issue:** The read-back said "2 planned segments missing, 2 live segments not in the plan". Every earlier difference of that shape had been the agent's own stale copper, so the agent called it an accidental nudge and ran `prune --apply`, which also took a third track the owner had changed in the meantime. Asked afterwards, the owner said both edits were deliberate. They were restored from the checkpoint `prune` takes before deleting, to the last 0.06 mm piece, and the export was rebuilt. Two things made the mistake easy: the tool's wording ("live copper that is not in the plan") names the board as the thing that is wrong, and the plan was the only record of intent the agent had.

**Suggested improvement:** `prune` and every other "make the board match the plan" step refuses when the board was handed to the owner since the plan was last applied, and prints the differences as "edits made on the board" with their shapes, to be absorbed or reverted by the owner's word. `livecheck` keeps the time of its last OK and says "changed since 17:34" instead of "DIFFERS". An absorb step (board shape into the plan, by net and window) belongs beside `prune` so that accepting an edit is as cheap as deleting it.

**Principle:** after a hand-off, a difference between the board and the plan is the owner's edit until the owner says otherwise.

### Observation 149: the last stage was reported as "DRC click, then order" with the connector legends never mentioned

**Status:** OPEN (found before the order; the board has no free text at all)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, stage H. `silkname --apply` and `mfgexport` were run and the owner was told two steps remained
**Skill:** board-creation, `boardstate.py brief --stage H`, silkname.py
**Type:** process
**Phase/Area:** stage H

**Issue:** The stage brief says it in its first line: designators AND connector legends, two record types, and no tool reports the second one missing. The agent ran the designator pass from the script table without printing the brief for the stage, exported, and wrote an order checklist. `pcb_PrimitiveString.getAll()` returns 0 on this board: no polarity marks at two un-keyed battery screw terminals, no names at seven test points, no board name or revision. The stage gate passed, because its one check is stroke width.

**Suggested improvement:** `boardstate.py gate --stage H` counts free-standing silkscreen strings and FAILS at zero, and lists every connector, switch and test point that has no string within 4 mm. `mfgexport.py` prints the same count before it writes anything.

**Principle:** run the brief for the stage you are in, not the tool you remember belongs to it.

### Observation 150: a clear spot is not a correct spot -- two legends landed legally beside the wrong part

**Status:** OPEN (the rules live in a board-local script; no shared legend tool exists)
**Date:** 2026-10-09
**Session context:** stratos2-pdb, stage H. 24 connector legends and 16 polarity marks solved offline against pads, vias, existing silkscreen, part bodies, mounting holes and the edge
**Skill:** board-creation (stage H), `knowledge/board-creation-workflow.md` "Connector legends"
**Type:** design
**Phase/Area:** silkscreen legends

**Issue:** The first solve ranked candidates by distance to the legend's own part and passed every geometric check. Looked at, two were wrong in meaning: `GND` for a test point sat 0.35 mm from the stack header's outline, level with its raw-battery pins, and `SWCLK` sat midway between the SWCLK and SWDIO test points. Neither overlaps anything; both would be read as naming the neighbour. The workflow's "verify the legend against the net" step would have passed both, because the nearest part by centre distance was still the right one.

**Suggested improvement:** when a legend tool is promoted into `.claude/scripts/`, it carries three placement rules beside the clearances: a name is at least 0.6 mm nearer its own part than any other connector, button or test point; it is never within 1.2 mm of another labelled part; a pin mark is at least 1.2 mm nearer its own pin than its neighbour. In line with its own row, beside its designator, counts as its own at any distance. The net check then measures the string as placed, not the plan.

**Principle:** a legend is read by proximity, so legality is necessary and ownership is the test.

### Observation 151: three ways a scripted silkscreen pass misreads its own result, and one settled fact

**Status:** FIXED in the board-local tool (`legends.py`, archived with the board); the facts belong in `easyeda-pro-automation.md`
**Date:** 2026-10-09
**Session context:** stratos2-pdb, stage H, EasyEDA Pro V3.2.149. Strings by `pcb_PrimitiveString.create`, strokes by `pcb_PrimitiveLine.create` on layers 3 and 4, checked on a Gerber set fetched afterwards
**Skill:** easyeda-ui-dom, board-creation (stage H)
**Type:** tooling
**Phase/Area:** silkscreen, read-back

**Issue:** (1) The editor SPLITS silkscreen lines where they cross or meet, as it does tracks: a plus sign drawn as two strokes reads back as four, an outline edge is cut where the pin 1 box joins it. A read-back that matches end points reported 18 of 31 strokes missing while every millimetre of ink was on the board, and the ids recorded at creation no longer name what is there. Match by coverage of the planned length. (2) A stroke's ink is its length plus its width, because the ends are round: clearing the centre line by 0.15 mm left 0.10 mm to a neighbouring outline. (3) A check that gives each text a window and takes "the new strokes inside it" took the pin 1 box of the outline for part of the numeral beside it, and then reported the outline incomplete. Exact-geometry items must claim their strokes first, and text takes only strokes of its own width. Settled fact: a free string on the BOTTOM silkscreen is mirrored by its layer. Created with `mirror` false it reads correctly from the bottom, like the 98 bottom designators, which also carry `mirror: false`. The one earlier bottom string in this project was created with `mirror` true and was the numeral 1, which looks the same either way, so that record proves nothing.

**Suggested improvement:** one line each in `knowledge/easyeda-pro-automation.md` under the string and line creation calls; the stage H trap list gains "read the legends back from a fresh Gerber, drawn as seen from each face".

**Principle:** the editor is allowed to rewrite what you drew; verify the ink, not the primitives.
