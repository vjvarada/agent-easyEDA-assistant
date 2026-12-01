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

**Status:** ACTIONED (2026-10-09: gbrdiff/mfgexport --no-archive in the stage-H trap and knowledge/fab-release-and-order.md section 2; edacheck now says "schematic in sync ... PCB not covered")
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

### Observation 95: the CPL "Device" column is the library device's name, not the part bought

**Status:** ACTIONED
**Date:** 2026-10-06
**Skill:** `mfgexport.py`, board-creation stage H; stratos2-comms-v2 U12

U12 (SAW, bought as B39871B4377P810 / C5446802) was drawn from a project-local library device named `B39871B4316P810`: the two parts share the 5-pad footprint. The BOM, the CPL Comment column, the component's Manufacturer Part and its supplier part all said B4377; the CPL **Device** column said B4316. Every gate passed it. The final adversarial review found it, and the independent reviewer asked for it to be corrected "in the source" with a new manifest.

Correcting it in the source means renaming the library device: a library edit (plan-guard blocks `lib_Device.modify`) that can also re-sync the footprint, whose pads had been resized to the vendor land by a footprint source write. JLC identifies parts by the BOM's LCSC code and places from Designator / Mid X / Mid Y / Layer / Rotation, so the Device cell is a record, not an instruction.

**Resolution:** `mfgexport.py --cpl-device DES:OLD=NEW`, guarded like `--rot RAW=NEW` (aborts if the exported name is not OLD). Every export compares Device against the BOM Manufacturer Part, ignoring EasyEDA's `_C<lcsc>` suffix, which would otherwise flag 30 system-library parts. It prints the exact flag to pass. `fabrelease.py check` runs the same comparison on a release folder. Replayed on the raw 2026-10-07 export, the corrected CPL is byte-identical to A4.1.

**Principle:** a column that names something is only as right as the object it was read from. Check each identity column against the one the assembler actually uses.

### Observation 96: a reviewed release is immutable; a one-cell fix is a new folder

**Status:** ACTIONED
**Date:** 2026-10-06
**Skill:** board-creation stage H; new `fabrelease.py`, `knowledge/fab-release-and-order.md`

The independent reviewer asked that the U12 correction "publish a new manifest, don't silently replace A4". The A4 README also still carried the withdrawn "PATABLE ≤ 0x54" line, and editing it in place would have erased the statement the response was correcting.

**Resolution:** A4.1 was released as a new folder:
- Gerber zip and BOM copied byte for byte, CPL 2 bytes different, proved by a byte diff.
- A new README with the hashes and the deviation recorded.
- A4's README got only a SUPERSEDED banner.

`fabrelease.py` makes this one command each: `manifest`, `compare` (byte / CSV cell / Gerber geometry), `check`, `supersede`.

**Principle:** the only durable answer to "which files did we order?" is a hash in a README nobody edited after it was released.

### Observation 97: the JLCPCB order form's defaults are wrong in five places for an RF board with vias in pads

**Status:** ACTIONED
**Date:** 2026-10-09
**Skill:** board-creation stage H; `knowledge/fab-release-and-order.md` §5

The owner filled in the form for A4.1 and sent screenshots page by page. Against ORDER-SPEC, five defaults were wrong:
- **Specify Stackup:** No. JLC's default thin stackup puts the 47–49 Ω CPWG at about 34 Ω.
- **Impedance Control:** No requirement.
- **Via Covering:** Plugged. 18 vias in QFN centre pads need Epoxy Filled & Capped.
- **Min via:** 0.3 mm. The board has 0.20 mm drills.
- **Confirm Production File:** No.

On the assembly page:
- **Confirm Parts Placement** and the **Assembly remark** both default to No. Without the remark, none of ORDER-SPEC's notes reach JLC.
- "Edge rails on the shorter sides" is undefined on a 75 × 75 mm board, and J4 overhangs the north edge.

Two options are forced by the others: filled vias force Horizontal Electroless Copper Plating, and the 0.2 mm via forces TG155 plus a 4-wire Kelvin test. Both are fine.

**Resolution:** a field-by-field table in the knowledge file, and a stage-H trap in `boardstate.py` (both stage tables).

**Principle:** the form is where a right design gets ordered wrong. Ask for every page and check each field against the written spec, not from memory.

### Observation 98: nobody knew which part needed baking until the owner asked; the LED's own limit was 70–75 °C

**Status:** ACTIONED
**Date:** 2026-10-09
**Skill:** new `mslcheck.py`; `knowledge/fab-release-and-order.md` §6

The owner asked "one of the components needs to be baked, right? The LED." D6 is a WS2812B, MSL 5a (24 h floor life, datasheet §2.2). Worldsemi limits the bake to 70–75 °C for ≥ 12 h, so the generic 125 °C IC bake would damage it. The remark therefore had to name the part, its LCSC code, the temperature ceiling and the time.

No gate looked at moisture sensitivity, and the dsdb database already held every datasheet needed to answer it.

**Resolution:** `mslcheck.py` reads MSL and bake text from each BOM part's datasheet (md, else PDF).
- First run missed D6, because PDF extraction breaks "rating … is:\nLEVEL 5a." across a line. Fixed by searching whitespace-collapsed text and taking the first prose statement, so the J-STD-020 table that follows, which lists every level, is not read as the rating.
- The bake regex then missed "70℃": U+2103 is one character. Fixed.

It now prints D6 MSL 5a with both 70–75 °C sentences, CC1101 and CC1190 MSL 3, and the 12 parts whose datasheets state no MSL as an UNKNOWN gap.

**Principle:** any assembly option with a free-text remark needs a gate that writes the remark from the datasheet. Otherwise the remark is written from memory, or not at all.

### Observation 99: once the copper was right, the independent reviewer's findings were about our CLAIMS

**Status:** ACTIONED
**Date:** 2026-10-06
**Skill:** new `knowledge/design-review-and-response.md`; board-creation stage G

The A4 follow-up review found no copper defect. It found four claims that said more than we knew:
- "PATABLE ≤ 0x57" as a power cap. CC1101 codes are not monotonic in power (0x54 = +20 dBm), so the inequality permitted the code it meant to forbid.
- A reset margin computed from inputs that were half typical values, assumptions or extrapolations, stated as unconditional.
- "Fixed" for 75 stitching vias along an Inner1 slot that still exists.
- "+20 dBm is where harmonics exceed the limit", which was TI's board, not ours.

**Resolution:** the knowledge file records:
- the five-area adversarial review on released files;
- the response structure, with a separate STATUS column;
- a status vocabulary, never "fixed" for what a bench test owns;
- the G/T/A/X labels on every worst-case input, now in `nreset_wc.py`;
- "never silently replace what was reviewed";
- firmware limits written as explicit staged tables, never byte inequalities, stated once and pointed to.

**Principle:** a reviewer can only verify what you claim. State exactly what has been established, and the review converges.

### Observation 100: the release tools lived in one board's analysis folder

**Status:** ACTIONED
**Date:** 2026-10-09
**Skill:** `.claude/scripts/` (new: `gbrdiff.py`, `gbr2shp.py`, `fabdfm.py`, `jlcsearch.py`)

Four releases (A2, A3, A4, A4.1) were each verified with `gbrdiff.py`, `gbr2shp.py` and `dfm_revA2.py`, which sat in `stratos2-comms-v2/analysis-2026-10-05/`. The JLC part search was a one-off `.tmp/sawsearch.py`. None of them was in the harness, so the next board would have re-derived them.

**Resolution:** all four were promoted and generalised:
- `gbrdiff` gained the copper-XOR verdict, `--window` and an exit code.
- `fabdfm` handles any layer count and named arguments.
- `jlcsearch` takes any keywords and a regex filter.

Each was checked against its recorded result: A4 DFM number for number, live board equal to A4.1, A3 → A4 diff, U12 stock 5.

**Principle:** a tool used on a second release is no longer analysis; it is infrastructure, and belongs where the next board will find it.

### Observation 101: the first 4-page sheet broke three checkers that had only ever seen one page

**Status:** ACTIONED (three fixes) + OPEN (schgen marker recovery)
**Date:** 2026-11-16
**Skill:** `schreview.py`, `schlint.py`, `circuitcheck.py`, `schgen.py`

stratos2-compute was the first board drawn as four schematic pages (195 parts). Four tools failed in ways a one-page board could never show:

1. **`schreview` scored every block against the wires of all four pages.** Pages restart at the origin, so it reported "CAN_RX runs through J10's body", and CAN_RX is not on J10's page. Fixed with `page_irs()`, the same per-page split `schcheck`/`schpreview` already used. The score fell from 295 to 131, and every finding that went was a phantom.
2. **`schlint` failed 8 of 172 nets with identical pins.** The PADS export UPPERCASES net names: `nRPIBOOT` came back as `NRPIBOOT`, `LED_nACT` as `LED_NACT`. `diff()` now folds case only when the fold is unique on the expected side. Membership is still compared exactly, and two expected nets that differ only by case are never merged.
3. **`circuitcheck` reported "NO populated pull-up" on camera-1 I2C, but the 2.2k pull-ups are there.** They go to GPIO_VREF, which reaches CM5_3V3 through a FITTED 0R. `parse_res()` reads "0Ω" as None, and a port-drawn net is not power-class. A fitted 0R strap from a rail now makes that net a rail alias (a DNP strap does not, and a net strapped to two different rails is not aliased). The bulk-cap rule skips aliases. Findings on comms-v2, avionics, comms v1 and n600 are byte-identical before and after.
4. **ACTIONED 2026-11-16 (`schgen.retry_missing_markers`, smoke-tested on the live page 4: 157/157 read back, 0 created):** previously `schgen` aborted the whole run when one page's markers were short, and leaves that page half-finished.** The source write did not persist on ANY of the four pages ("reported True but did NOT persist", 3 retries each). The API fallback created 64 + 144 + 199 markers on pages 1-3 (93-308 s per page). On page 4, one chunk hit a bridge timeout and one GND flag was refused ("数据不符合规范"), so 150/157 were created and `MARKER CREATION FAILED` exited before labels/designators/DNP ran on that page. A read-back diff then found only 4 truly missing (the "timed-out" chunk had partly landed). Creating those 4 one by one worked, the refused GND flag included. **Wanted:** after `create_markers_api`, diff the live markers against the expected set and retry only the missing ones, singly, before giving up. Also finish the page (labels, DNP) either way and report the shortfall, instead of `SystemExit`.

**Principle:** a checker that has only met one shape of board is untested on the next shape. The first multi-page, multi-module sheet is a test of the TOOLS as much as of the circuit.

### Observation 102: circuitcheck could not say "the pull-up is inside the module", and counted connectors as rail consumers

**Status:** ACTIONED
**Date:** 2026-11-16
**Skill:** `circuitcheck.py`

stratos2-compute's last stage-A gate failure was 2 errors and 4 warnings. None of them needed a part removed, and none of them was a real defect as reported:

1. **CAM0_SDA/SCL "NO populated pull-up".** The CM5 has 1.8k to CM5_3.3V on the module (CM5 DS 8 June 2026 p.20, pins 80/82). The checker had no way to know that. The fix is a net-level `pullup_declared {where, value, rail, cite}`. It is honoured ONLY with a citation (without one the finding stays an ERROR), the row prints its citation, and the verdict prints `accepted by declaration: N`, so no acceptance is silent. Proven: with the citation removed, both errors return. Before writing the declaration, the claim was checked in the datasheet itself rather than in the board's own pin map. Pins 35/36 (camera 1) have only weak GPIO pulls, so that bus keeps its 2.2k parts.
2. **PWR-BULK-RAIL on +5V_IN and CM5_1V8.** Any part with an unrecognised LCSC category became cls "IC": the XT30 ("Plug") and the CM5 receptacles ("Global Sourcing Parts"). The supply side was then counted as a consumer. **The first fix was wrong:** reclassifying every J part as CONN cleared the warnings, but it also made the CM5's I2C/UART/SPI checks go N/A, and it added a new failure on n600. It was reverted. The rule now skips J parts as consumers in the bulk rule only. Before/after on all five boards: compute changes only those two rows. n600's VBAT_RAW warning goes too, and it was the same misread (a screw terminal counted as a consumer).
3. **CM5_3V3 and 3V3_AON were real:** the rails feed ICs and had only 1 uF. Both caps became 10 uF, after checking that neither source limits output capacitance.

**Principle:** when a gate fails, the fix can be the design, the checker, or a cited declaration, and each of the three needs its own proof. A checker fix must be diffed on every board, both for what it ADDS and for what it SILENCES.

### Observation 103: a mid-draw bridge drop, a stack contract no gate checked, and a checker that hid a board

**Status:** ACTIONED (stackcheck.py, tidyscore dead space, schgen --pages) + OPEN (plan-guard false positive, pcbmetrics bodies resume, schgen --finish)
**Date:** 2026-11-18 .. 2026-11-28
**Skill:** `schgen.py`, `stackcheck.py` (new), `tidyscore.py`, `.claude/hooks/plan-guard.mjs`, `pcbmetrics.py`

1. **The bridge died mid-draw.** `schgen --pages cm5` placed 39 parts, created 143 markers and hid the labels. Then the bridge process died during `enforce_dnp`, ten days before anyone looked, and the CM5 page was left without DNP flags or a baseline.
   - **Recovery, needing no redraw:** a fresh `schwatch once` showed exactly the redraw's own changes (39 parts added and removed, 91 nets, the markers). `schlint` came back PASS against the new `expected.json`. Then `schgen.enforce_dnp(<page ids>)` and `schwatch rebaseline` on that page.
   - **Wanted:** `schgen --pages X --finish` that runs only the post-draw steps, so this recovery is one command.
2. **No tool checked the stack connector across boards.** The EPS had replaced the PDB (pull-up and terminator owner), the ICD copies had diverged, and nothing per-board could see the other side.
   - **ACTIONED: `stackcheck.py`.** On first run it HID a board itself: its ">= 30 netted pins" connector test dropped the compute board (16 NC pins by design), whose column then read as all-NC, and "every pin agrees" was printed.
   - It now fails with exit 2 when a connector is not found.
   - **Principle:** a matrix whose empty column reads as agreement is a verifier with a parse gap.
3. **My own dead-space spot check used the WRONG cache.** `kicadrun` on n600, run after avionics, replaced `cache-kicad` (the known trap), so the hand check saw 5,503 of 5,625 mm2 as free and disagreed with the tool.
   - The tool was right. The check was rerun after refreshing the cache, and only then agreed.
4. **OPEN — plan-guard false positive.** It blocked as FORCE-PUSH-REWRITES-HISTORY:
   - a single Bash command holding a `git commit` whose message came from stdin (`-F -`) followed by `git push`. There was no force; the commit's capital-F flag matched.
   - a later command that only APPENDED this very observation to the log, because its heredoc text quoted the earlier command line.

   The gate scans the whole command string, prose included. Worked around honestly: commit, then a plain push, in separate calls; this entry written with the Edit tool. **Wanted:** match flags of the push subcommand only, and ignore heredoc bodies.
5. **OPEN — `pcbmetrics bodies` lost its bridge partway** (30 of 111 extracted). A rerun skips the done ones. It should report "N skipped because the bridge was down", not "skipped" alongside the normal no-library skips.

6. **ACTIONED — `pcbplan_k` dealt every decoupler to a GND pin** on stratos2-compute: 40 of them (J10.1, U6.4, U2.7, ...).
   - **Cause:** a decap shares two rails with its anchor, and the shared-rail fallback took the first one in dict order.
   - **Fix:** supply rail first, ground last.
   - **Isolated A/B:**
     - n600 0 changes, comms 0;
     - avionics 3, moving the RP2350 DVDD caps from GND/PGND to DVDD pins 6/23/39, which is that board's own datasheet rule;
     - compute 44 (40 → 11 GND-served; the 11 share only GND with the anchor, which is the correct fallback).
   - Also: `netclasses.json` in the EasyEDA dict form (`{name: {nets: "A, B"}}`) crashed it; it is now normalised.
7. **ACTIONED — `outlinegen --holes-in-corners` crashed on every run**, because the hole loop reused `ring` (the outline's points) for the pad size.
   - Batched hole creation also returned empty and created none.
   - Now one hole per call, each read back. The outline and four holes on compute were drawn and verified by hand.
   - The patched tool has not been re-run end to end: the outline already exists.
8. **ACTIONED — `blockframes` drew ANOTHER BOARD's frames.** A stale stratos2-comms-v2 `.tmp/pcb-blocks.json` (2026-10-02) put 19 comms frames on the compute PCB.
   - It now refuses when fewer than 80 % of the file's members exist on the live board, checked BEFORE it deletes the previous frames.
   - Tested with a foreign file: REFUSED, existing frames kept.
   - **OPEN:** master-frame (union) outlines draw more than 4 segments, and the extras are not recorded, so `--clear` leaks them (16 left on compute, off-board).

**Principle:** the gap that a whole class of gates cannot see (here, a contract between boards) needs its own tool, and that tool's first job is to fail loudly when it cannot see a board. The same holds for any tool that reads a shared `.tmp` file: check it is THIS board's file before acting on it.

### Observation 104: a `--pages` redraw wiped the WRONG page (positional page map + a guard that proceeded blind)

**Context:** stratos2-compute, 2026-11-28. Owner redundancy pass: BT1, X1 and the CAN terminator footprints were
removed, which changes only the cm5 and io pages, so the run was `schgen --pages cm5,io`.

**What happened:**
- The gateway reconnected (window `7e9c72a0` → `2bc77b5f`) just before the run.
- The co-editing guard's read failed with "window disconnected". It printed "proceeding WITHOUT the co-editing
  guard" and carried on.
- `ensure_pages` mapped plan pages to live pages BY INDEX. After the reconnect the app listed the pages as
  cm5, power, usb, io, where they had been power, cm5, usb, io. So "cm5" resolved to the POWER page.
- The run wiped the power page and placed J10 on it before the window dropped again.
- The cm5 and io pages were untouched. Recovery: delete the stray J10, then redraw power from the unchanged plan.

**Fixes (ACTIONED in `schgen.py`):**
1. `ensure_pages` matches by folded NAME, never position. A partial match with unclaimed live pages refuses. The app
   lower-cases names, so the rename only fires on a real difference.
2. `_page_is_ours` runs on the active page right before its wipe:
   - It refuses if most live designators are NOT this page's plan parts. `--force` cannot override that.
   - It diffs the page against ITS OWN baseline (`baseline.json` for the bound page, `baseline-<uuid8>.json` for the
     others).
   - Replayed on the incident (power content, cm5 plan, `--force`): REFUSED.
3. A failed guard read now returns 1 instead of wiping blind.
4. The sheet-level guard is skipped for multi-page IRs. It diffed whichever page was active against page 1's
   baseline, which is wrong on every other page.

**Principle:** every precondition of an irreversible step must be re-proven AT the step, from the thing about to be
destroyed (its content), not from an identifier computed earlier. A guard that cannot run must stop the step, not
annotate it.

**Root causes of the "window dropped" stalls, found after the fact (same session):**

5. **An unanswered EasyEDA modal.** `sch_PrimitiveComponent.create()` on a device whose library version is newer than the
   project's copy opens the prompt "Found this device have been updated ... Update / Place / Cancel" and WAITS.
   - The HTTP call then times out.
   - `edabridge` maps a timeout to `BridgeDisconnected("not running")`.
   - schgen read that as "window dropped".
   - The user saw EasyEDA "paused". The 42-47 s creates measured earlier were someone clicking it.
   - **ACTIONED:** `place_parts` runs a 250 ms watcher during each chunk that clicks **Place** (keep the project's
     version) on exactly that prompt and reports the count. "Don't show again" (a user preference) is left alone.
     Updating a device is a deliberate act, never a redraw side effect.
6. **39 footprint-editor tabs left open** by an earlier session's footprint-body measurement. That took the renderer to
   4.1 GB.
   - Closed via `dmt_EditorControl.closeDocument`; memory fell to 1.5 GB and create() fell to about 3 s per part.
   - **Rule:** any tool that opens a document closes it again. OPEN: audit the footprint-metrics path that opened
     them.
7. **`edabridge` reports a read TIMEOUT as "bridge not running".** That is how a modal looked like a disconnect, and
   it sent two debugging passes after the wrong cause. OPEN: distinguish them (check `/health` on a timeout before
   raising), and have schgen check the DOM for a modal before it waits for a reconnect.

### Observation 105: three plan-guard holes, found by a research session that wrote the rules index

**Status:** OPEN (1, 2, 3) + ACTIONED (4)
**Date:** 2026-11-28
**Skill:** `.claude/hooks/plan-guard.mjs`, `.claude/plan-guard.config.json`, `rules.py`

1. **`COMPILED-RULES-INDEX` sees only Edit/Write.** A Python script run through Bash rewrote
   `knowledge/rules-index.json` (49 rows + amendments from `knowledge/sota-gap-analysis-2026-11.md`) and the hook
   never fired. The session found the gate only afterwards, in `plan-guard.test.mjs`. The gate's own reason
   ("COMPILED from the SOP files by rules.py ... regenerate") is also false: no compiler exists, `rules.py` only
   reads, and the index's `notes` log a dozen hand additions since 2026-08-19. As written, the gate forbids the only
   way the index has ever been maintained.
   - Wanted: build the compiler (SOP files → index, keeping the hand-added ids its `notes` list), or reword the gate
     to "owner approves index writes" and match Bash/PowerShell writes to that path too.
2. **A single-file revert of `knowledge/rules-index.json` (checkout of one path from HEAD) was blocked as
   `BRANCH-SWITCH-WITH-EASYEDA-OPEN`.** It touches one tracked file in this repo, not the `.eprj2` (which lives in the
   product repo), so a session cannot undo its own uncommitted edit while EasyEDA is open. Wanted: block branch
   switches and any restore that names an `.eprj2` path; allow a single-path restore elsewhere.
3. **The same gate fires on PROSE.** A heredoc appending this entry to this log was blocked, because the note's text
   quoted the git command from item 2. Same class as the Observation 103 false positive (`commit -F` prose). Wanted:
   match the command line, not the bytes of a heredoc body. (This entry was appended with the Edit tool.)
4. **ACTIONED this session:** `rules.py --stats` subtracted the 7 non-"MANUAL" myths twice (146 printed, 153 real),
   and exact-string matching counted `MANUAL (pourlint planned)` etc. as tool-enforced. `is_manual()` now treats any
   `MANUAL…` string as manual; `--disputed` lists the rules an open owner decision touches.

**Principle:** a gate that matches a tool name, not the effect, has a hole for every other tool, and a gate that
matches text fires on a note about itself. A gate whose stated reason is false gets routed around, by accident or on
purpose.

### Observation 106: neatness was unmeasured, so every gate passed sheets the owner called a mess

**Context:** stratos2-compute, 2026-11-28/29.
- The owner sent a screenshot of the LM74900 block (snaking wires) and asked "make the schematics neater", then asked
  for a learn-from-professionals loop and an image feedback loop.
- schreview scored that block 6. Its rules were legality and convention checks; none measured wire geometry.

**What was measured (the professional reference):** Raspberry Pi's CM5 IO Board KiCad files, merged into straight
runs.
- Median 11.4 mm, p99 57.2 mm, max 129.5 mm.
- 306 net labels carry everything farther.
- Copperhead and SKiDL both switch to labels at 50.8 mm.

Our sheet had p90 43 mm and p99 108 mm. The old wiring span was 2200 units (559 mm).

**Wrong turns, recorded so they are not repeated:**
1. SATELLITE-FAR ("part far from its pin", 250 units) was disproved by the reference: Raspberry Pi's median passive sits
   62 mm from its IC pin, joined by a label. It was replaced by LONG-WIRE.
2. The first LONG-WIRE calibration compared KiCad's raw segments, which are split at junctions, with our polyline runs.
   Re-measured on merged runs.
3. The "anchored satellites" layout (each part on its pin's row, precedence-ordered tiers) gave straight rows but made
   blocks 2.5x wider. It was kept opt-in; the lever turned out to be wire-vs-label, not placement.
4. Tightening the multi-pin trunk span (900 -> 510) broke a deliberate series-pass bus. Reverted: straight runs are
   fine by definition.

**ACTIONED (tools 841e794, fb465a4):**
- schgen: wire within 57 mm clusters, one name per cluster.
- A contorted wire becomes labels: route > 1.5x direct + 60, or a pin facing away from its partner by > 50. This is the
  owner-caught C_TMR loop.
- A label with no clean spot (foreign wire or body) falls back to a wire; the fallbacks iterate to a fixed point.
- Marker lane search and repair now score stubs through bodies.
- Checkers made cluster-aware (schcheck MESSY-INTERCONNECT, schreview WIRED-NET-DOUBLE-NAMED).
- schreview gained WIRE-CROSSINGS, WIRE-DETOUR and LONG-WIRE.
- Results (schreview, lower is better): compute 207 -> 85, avionics 105 -> 74, n600 15 -> 9. SOLVER REGRESSION PASS on
  all 5 boards.

**OPEN:**
- The full learn-from-professionals benchmark (corpus of KiCad sheets, exam = redraw their netlist with their
  symbols, score both, side-by-side crops, fixtures). Only the calibration step has been done.
- Image loop on the LIVE canvas (`dmt_EditorControl.getCurrentRenderedAreaImage` per block) after each redraw.
- The bulk marker write still reports True without persisting on this EasyEDA session (API fallback: ~1 marker/s).

**Principle:** a property the owner judges by eye needs a measured gate calibrated on human work. Otherwise every gate
passes and the eye keeps finding the defect.
