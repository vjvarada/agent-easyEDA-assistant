# Skill Observation Log

Observations captured during task-oriented work. Each entry identifies a
potential skill improvement or new skill opportunity.

**Status key:** OPEN = not yet actioned | ACTIONED = skill updated/created |
DECLINED = user decided not to pursue

**Live log = OPEN items only.** Actioned/recorded entries move to `archive/log-actioned-<date>.md` at each review; `last-review-date.txt` is the date of the last sweep, and `kicadcheck.py` / `bootstrap.mjs` print the OPEN count so it cannot silently grow.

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

