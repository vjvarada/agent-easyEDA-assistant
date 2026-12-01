# PCB layout methodology — unified playbook (placement → routing → copper → verification)

Synthesized 2026-08-04 from the repo's existing SOPs plus a fresh verification
pass on tool internals (Freerouting CLI/settings docs, KiCad ZONE_FILLER
source docs, tscircuit capacity-autorouter, KiCad custom-rules DSL, atopile
interface model). This file is the **end-to-end execution playbook**: it wires
the methodology files to the scripts that execute each stage in EasyEDA, and it
holds the topics no sibling covers — **pour creation as an algorithm, the local
Freerouting steering recipe, rules-as-code, and the packaging-constraint
schema**. It deliberately does NOT restate what its siblings own:

| Owns the detail | File |
|---|---|
| Placement order, decoupling/buck/crystal/analog/ESD numbers, myth ledger | `sop-placement-routing.md` |
| Edge-rate→critical-length, which pairs need impedance, via ampacity | `sop-interconnect-highspeed.md` |
| Fab limits, IPC-2221 width table, DRC/net-class template, creepage | `pcb-design-rules.md` |
| Placement pipeline spec, scoring metrics, domain thresholds | `auto-design-philosophy.md` Part 2 |
| Algorithm survey evidence + chosen placement skeleton | `auto-placement-research.md` |

Facts below marked **[verified]** were checked against primary sources this
session; **[practice]** = professional consensus from the already-sourced SOPs;
**[unverified]** = plausible, needs a live check before an automation relies on it.

---

## 0. The layout state machine

Every board walks this ladder. Each stage names its decision source (what to
do), executor (how it lands in EasyEDA), and gate (what proves it landed).

| # | Stage | Decision source | Executor | Gate |
|---|---|---|---|---|
| 0 | Rules & net classes FIRST | `pcb-design-rules.md` §7 template | `netclass.py` (diff pairs + net-rule binding work; class creation is UI-gated — script prints the fallback) | `netclass.py list` read-back |
| 1 | Outline + packaging anchors | §8 schema below | outline lines on `EPCB_LayerId.BOARD_OUTLINE`; `pcbplace.py` for connectors/holes; then LOCK | preview PNG |
| 2 | Block floorplan | `auto-design-philosophy.md` §2.1 stage 2 | SA over block rects (planned engine) or hand plan → `pcbplace.py` | preview approval gate (`POST /api/state`) |
| 3 | Template clusters (decoupling rows, hot loops, crystal, RSENSE) | datasheet via `datasheet-layout` skill + SOP numbers | `pcbplace.py` `relative_to` plans | read-back verify + PNG |
| 4 | Refine / orient / legalize residual passives | pipeline §2.1 stages 4–6 | planned SA engine; today: plan JSON by hand | placescore metrics (TODO) |
| 4b | Silk designators — runs when placement is FINAL, re-runs after any re-place | `pcb-placement-pipeline.md` P10 | `silkname.py --apply` (32 mil / 6 mil / CENTER; pads + labels hard no-go) | read-back verify + **window capture** — the preview panel draws designators synthetically and cannot see real silk |
| 5 | Deliberate routing of intent nets | §2 below | `tracegen.py` | `pcb_Drc.check` + return-path walk |
| 6 | Autoroute the residual | §6 recipe | Freerouting DSN loop / official extension | completion % + score JSON |
| 7 | Copper pours + stitching | §5 below | `coppergen.py` | pour-hygiene checks §5.4 |
| 8 | Full verification | `sop-placement-routing.md` §10 checklist | DRC + manual walks + preview | all 10 items |
| 9 | Export | — | `mfgexport.py` | archived to `outputs/` |

The order is load-bearing in three places: **rules before geometry** (retro-fit
DRC finds violations after you've routed around them), **deliberate routes
before autoroute** (the autorouter must route *around* the intent nets, never
the reverse), and **pours after routing** (pours flow around what exists; pour
first and every later trace edit invalidates the fill).

---

## 0.1 Who does what — the human/agent loop

> **The whole-board order of work now lives in
> [`board-creation-workflow.md`](board-creation-workflow.md) — read that first on
> a new board.** It carries the co-pilot principle, the placement→schematic
> feedback stage, and the densest-first routing order. This section remains the
> layout-stage detail of the same loop.

**This is the standing division of labour for a board. USER DIRECTIVE
2026-08-25.** The state machine above says what happens; this says who does it,
and the handoffs are the point. **[verified — stratos2-avionics rev B]**

**Routing runs densest-first, in three passes** (workflow §3): hand-route the
densest component's critical nets and LOCK them, autoroute the remainder, then
finish the leftovers by hand. The escape ring of the finest-pitch part is the
scarcest resource on the board — measured mid-route on rev B, Top was **89 %
consumed within 6 mm of U1 while the board was 74 % free overall**, with vias
12.3× denser there. Whoever escapes the package first takes the ring.

```
  AGENT  1. Rough-place every component        stages 0-4
   USER  2. Fine-tune the placement by hand
  AGENT  3. Re-measure, then NAME the critical nets   -> hand_route_first
   USER  4. Hand-route exactly those, and LOCK them
  AGENT  5. Verify them, write them into ignoreNets   -> netrules --install --apply
         5a. ** CHECKPOINT ** -- taken automatically by --install, verified
         5b. ** DELETE EVERY DIFFERENTIAL-PAIR DECLARATION **  (see 0.2)
         5c. ** BRIEF THE USER ON THE DIALOG **                (see 0.2)
   USER  6. Autoroute the remainder
  AGENT  7. Restore the pair declarations, if the board wants them
         8. Post-route verification, pours, stitching, export
```

**Step 5a is not optional and is not a reminder.** Autoroute is the single most
destructive operation in the loop: it can rip up, reroute or delete hours of
hand work, and the dialog's `Existing tracks = Keep` is one checkbox away from
losing all of it. So the checkpoint is welded to the write that precedes it —
`netrules.py --install` takes one and **exits rather than patching the ruleset
if the preview server is down**, because a ruleset installed without a restore
point is an autoroute you cannot undo.

Verify it rather than trusting the id: compare the checkpoint's LINE/VIA/
COMPONENT records against the live document before handing over. A checkpoint
taken while the user is still routing captures a board that no longer exists —
settle first (poll the document hash until it holds still), then capture.

**Check the document identity on the checkpoint, not just that one was taken.**
Reading the UI over the bridge can change the active tab: on 2026-08-25,
opening the Auto Route dialog to read its controls left the *schematic* active,
and the next checkpoint captured the schematic while claiming to protect the
PCB. The tell was in the id — checkpoints are `<ms>-<docUuid8>`, so a suffix
that changes means the document did. `boards/<b>/board.json` pins `pcbUuid`;
compare against it and re-activate with `dmt_EditorControl.openDocument` +
`activateDocument` before writing anything.

## 0.2 The pre-autoroute briefing — what the agent MUST tell the user

**The built-in router is UI-only, so the agent cannot run it and cannot see the
dialog's state at run time.** Everything that governs a run lives in a dialog
the user drives, and the document record we write is *not* the authority:

> **The Auto Route dialog rewrites `['RULE','AUTO_ROUTER','Common']` from its own
> widget state on every run.** Verified twice on 2026-08-25: `netrules --install`
> wrote 29 nets into `ignoreNets`, read them back, and after the user's run the
> record held `["GND"]` — the dialog's own Ignore-net list. Writing the record is
> necessary for the *stored* config and worthless as protection.

So the handoff is a **briefing**, not a config push. State these before step 6:

| dialog control | set to | why |
|---|---|---|
| **Routing Nets** | `Selected Nets` (select only what needs routing) | positive control — the router cannot reach hand work. `All Nets` is the default and is what re-routes it |
| **Existing tracks/vias** | `Keep` | `Remove` deletes hand routing and unlocked vias outright |
| **Ignore net** | add every `hand_route_first` net | belt to `Selected Nets`' braces; this is the list the dialog actually reads |
| **Routing layer** | per the board's layer policy | ships as all copper layers; on a SIG-GND-GND-SIG stackup that buries signals in the reference planes |

**The agent can drive this dialog itself (verified 2026-09-18, stratos2-comms tier 1):**
select the tier's pads over the API, open Route -> Auto Routing... through the DOM, set
Selected Nets / Keep / the layer ticks, read the state back, click Run, poll the line and via
counts. Three facts: the dialog resets to All Nets and all four layers on every open (nothing
persists, the document record is not read); **a single routing layer is how you forbid vias**
(the router cannot change layer, so it places none -- tier 1 came out 88 segments / 0 vias);
and the router refuses a board whose outline is only LINE segments ("Please draw a board
outline first!") -- it wants a closed `pcb_PrimitivePolyline` on layer 11, which outlinegen's
36-line ring did not give it. Recipe in memory `easyeda-autorouter-config-is-a-doc-record`.

**Locking is not a substitute for exclusion, and vice versa.** A lock stops the
router *deleting* copper. It does not stop it *adding* copper: the 2026-08-25 run
laid a complete second path beside correct USB_DP/USB_DM routing and removed
nothing, so locks would have changed none of it. Exclusion defends against
addition; locking defends against deletion. Do both.

### The stage E loop, as a procedure

*(Consolidated 2026-09-20 on stratos2-comms, after the owner twice repaired
routing that every gate had called good. Before this, stage E had no feedback
loop at all: routing ran, DRC passed, and placement problems surfaced only when
a human looked at a picture.)*

```
  0. routequality --save before          capture the baseline NOW, not later
  1. routeseq --list-blocks              which blocks have internal work
  2. routeseq --block B [--group]        route ONE module, intra-block only
  3. pinaccess                           did this run wall any pin in?
     routequality --compare before       did it fight the placement?
  4. a net over 1.6x  -> move a part     a pin cut off -> tracepush / hand fix
  5. re-route, and compare again
  6. only when EVERY module is internally complete: the cross-block passes
```

**Step 0 is the one that gets skipped**, and without it step 5 measures nothing:
the first placement fix on this board was reported against a five-runs-stale
baseline and read as an improvement the numbers did not support.

**Step 2's unit is a MODULE, and a module's membership is decided by where a
net ENDS.** A net is internal only when *every* pin carrying it is inside the
block. `LDO_EN` sits in the `gsm_pwr` block and looks local; three of its pads
cluster at the LDO and the fourth is 32 mm diagonally across the board. A block
with zero internal nets is an **interface block** (`lora`, `mcu_core`,
`lvl_shift`) and has nothing to route inside it. Run `--list-blocks` and read
its answer rather than reasoning from a net's name.

**Step 3 needs BOTH measurements, because they trade against each other.**
`routequality` alone scores a pin-access repair as a regression — freeing the
SIM and GSM pin rows cost 4.0 mm of copper and was correct. Chasing detour
alone is how those rows got walled in.

### Before routing into any part, check its pin pitch — with the RIGHT two numbers

Two neighbouring traces need `clearance + width` between centres. Both numbers
have to be the ones the board actually enforces, and on 2026-09-20 they were
not: the clearance was taken as **0.2032 mm** because `min_trace_mil` is 8, and
8 mil is the open-field **width** target, not a clearance. The board's real
track-track clearance is `drc_matrix_mm.track_track` = **0.152 mm** (the
router's own is `fr_clearance_mil` 6.3, deliberately lower still).

So the requirement is 0.152 + 0.2032 = **0.3552 mm**, not 0.4064 mm.

U1's west column — 15 pins, measured pitch 0.399–0.401 mm — was declared
**unroutable, "short by 6.4 µm"** on the wrong figure. It clears by ~0.044 mm.
Three router failures were attributed to impossible geometry when the real
obstruction was what already sat in the escape band: the +3V3/+1V1 plane drops,
and a GSM_RX_3V3 run laid broadside along the column that sealed GSM_TX_3V3's
own pad. That misreading then cost three rounds of asking the owner to choose
between a neck-down, moving the plane drops, and reassigning pins — none of
which were needed.

**A board states clearance and width separately, and states each more than
once.** Read `drc_matrix_mm.track_track` for clearance and the class's width
tier for width. Never substitute one for the other, and never use
`min_trace_mil` as a clearance — it is a width floor.

Dog-bone escapes are a separate question with their own arithmetic: a 0.6 mm
via needs 0.81 mm between centres, so at 0.40 mm pitch vias must stagger. That
finding stands; it is about vias, not about whether traces fit.

When a pitch genuinely does fail the division, the fixes are, cheapest first: a
**neck-down on the escape ring only** (`router_tiers.min_mil`), **move the plane
drops out of the band**, or **reassign pins**. But do the division with the
enforced numbers first, and prefer clearing the band over changing the rules —
on this board the band was the whole problem.

### Never write clearance geometry inline -- routecheck.py is the gate

Any question of the form *"will this track/via fit here?"* goes through
`routecheck.py`, which snapshots the live board and scores a proposed route
against the board's real DRC matrix. Build the candidate as a route plan and
run it:

```json
{"traces":[{"net":"GND","layer":"TOP","width":0.2032,"points":[[x1,y1],[x2,y2]]}],
 "vias":[{"net":"GND","at":[x,y],"diameter":0.6,"drill":0.3}]}
```

On 2026-09-21 this rule cost a whole session to learn. Four inline clearance
checks were written in one afternoon and each was wrong differently:

- distance measured to the other track's **endpoints**, so two segments crossing
  mid-span read as clear -- 5 of 6 proposed routes actually crossed something;
- pads modelled as **circles of radius `max(w,h)/2`**, which under-measures at a
  corner -- a stub clipped a pad and shipped a DRC error;
- **no `layer` filter**, so a TOP stub was tested against BOTTOM traces;
- same-net objects skipped for **hole** clearance as well as copper -- six vias
  created on top of six existing ones.

The third one did the damage. Three GND pads each sat ringed by traces at about
0.25 mm; **every blocker was on the opposite layer.** On that false reading the
board was declared over-constrained, the owner was told the crystal needed
re-placing, and PPS_MCU and CAN_RX were RIPPED UP to clear a channel that was
never blocked. PPS_MCU then would not route back and the whole excursion had to
be undone from a checkpoint. With the layer filter added, all three pads took a
0.90 mm stub at +0.39 mm clearance on the first attempt.

`routecheck.py` had every one of those behaviours right already. A check written
inline to answer one question has no tests, no history and no second reader: its
false negatives look exactly like real physics. **If a shared gate exists for a
measurement, using it is not optional; if a new question will not fit its plan
schema, extend it rather than forking its geometry into a scratch script.**

**And never rip up working copper to test a hypothesis.** Checkpoint, or model
it offline. A net that routed once is not guaranteed to route again -- the space
it occupied is taken the moment it is freed.

### Establish the board's grounding PATTERN before diagnosing one pad

Measure what fraction of same-net pads the pour actually bonds to before
concluding anything about a single pad. On stratos2-comms the GND pour bonds
**6 of 112** top-side GND SMD pads: it holds a clearance ring and every other
pad is fed by an explicit stub + via (`powervias` placed 93). Under that
contract a pad with no stub is open no matter how much copper surrounds it --
and a render will look perfectly grounded.

**A clean DRC is not a connectivity proof.** EasyEDA reported 0 connection rows
while three pads were genuinely unconnected: its ratsnest credits a pad lying
inside the pour's outline whether or not copper reaches it. `netconnect.py`
unions real pads, vias, tracks and poured fill pieces and was right. When the
two disagree, the one measuring copper wins.

### Rebuild copper after any checkpoint restore, before measuring

`POST /api/checkpoint/restore` writes the document source back. It does **not**
re-run the copper fill, so every pour is present but empty until Rebuild All —
and since `netconnect` unions poured fill pieces to decide connectivity, every
plane-fed pad reads as stranded. On 2026-09-20 a restore made `+4V0` report
**11 separate pieces**, and a correct 0.184 mm capacitor move was about to be
blamed for it. After `copperrebuild.py` all six power nets were one piece.

A restore restores the DOCUMENT, not the derived state.

### The unit of an autoroute run is BLOCK → BUS → NET, never a tier

*(USER DIRECTIVE 2026-09-20, stratos2-comms: "route specific nets individually
to maintain a proper hierarchy … route all nets within each block rather than
routing the entire board at once. Connections between blocks can be made
later." Driven by `.claude/scripts/routeseq.py`.)*

Handing the router a whole tier fails three ways, all measured on this board:

1. **`Completion first` is all-or-nothing.** Given 12 nets it built 27 segments,
   failed to complete the set, rolled every one back, and reported success with
   the board byte-identical. Three consecutive runs were read as *"these nets
   cannot reach on Top+Bottom"* before the strategy was suspected. Use
   **Speed first** for anything but a trivially routable group.
2. **A batch cannot be attributed.** "27 routed, 1 refused" arrives as a single
   `+189 lines`. Which net got what — and whether a net that was already whole
   quietly acquired a second parallel path — is not recoverable from it.
3. **Later nets rip up earlier ones**, because the lock that would stop them is
   applied at the end of the batch rather than after each net.

So: one net, verified against the live copper by `netconnect`, then **locked**,
then the next. The lock is the ratchet — routing the most critical net first
buys nothing if the least critical one may rip it up an hour later.

**But a bus is one unit, not N.** Routed singly, each net of a bus takes the
best path through the corridor they all share and starves the ones behind it.
The SIM bus joined **5 of 7** that way, leaving `SIM_DATA_M` and `SIM_RST_M`
walled out of U5's pin row; the same seven in one run joined **7 of 7**.
`routing-order.json` already says which nets are like this — its per-net
`method` field reads *"router pass, one bus at a time (clocked)"*. Read that
column, do not default to one-at-a-time.

A block with **zero internal nets** is an *interface* block (on stratos2-comms:
`lora`, `mcu_core`, `lvl_shift`). Every signal it owns leaves it, so there is
nothing to route "inside" it and all of its work is cross-block. Check with
`routeseq.py --list-blocks` before promising a block-first pass.

### Two routing objectives, and optimising one destroys the other

**Detour** (`routequality.py`) = routed length ÷ MST over the net's own pads.
Scale-free, so a 60 mm net and a 3 mm net compare directly. Over ~1.6× the
placement is the problem and no router will fix it — that is the trigger to go
back and move a part, which is the feedback loop stage E is supposed to have
and usually does not.

**Pin access** (`pinaccess.py`) = how far each *unrouted* pad can still escape
in the **outward** direction, and whether what stops it is a foreign pad
(placement is tight) or a foreign trace/via (**a route cut this pin off**).

These trade against each other and both must be measured. The owner's own
repair of the SIM/GSM pin rows *cost* 4.0 mm of copper while improving
`SIM_CLK_C` 2.60× → 1.86× — `routequality` alone would have scored it a
regression. Equally, chasing detour alone is how the pin rows got walled in to
begin with. Neither DRC nor `escapecheck` can see pin access: DRC is content
with a trace 0.25 mm off a foreign pad that still leaves it unroutable, and
`escapecheck` reads a placement snapshot and is blind to copper by design.

Measure the **outward** fan only. Taking the longest of 16 rays reported
"every pad has at least 1.00 mm of escape" minutes after the owner pointed at a
picture of walled-in pins: for a pad in a row the along-the-row ray is always
clear, so the maximum is meaningless.

And snapshot BEFORE the change (`--save` / `--compare`). The first before/after
on this board was reported against a five-runs-stale baseline and read as an
improvement the numbers did not support.

### The router deletes copper outside its own selection

With `Selected Nets` and `Existing tracks = Keep` both verified by read-back,
runs still removed **37 tracks and 5 vias** from nets nobody had selected. One
of them was C19's `+3V3` plane-drop stub, which stranded the main rail's feed
to U1.11 and was found hours later by an unrelated audit. Take a per-net census
before and after every run and name what else lost copper (`routeseq` does).

Related: **the progress indicator disappears minutes before the router stops.**
The board kept moving 872 → 813 → 809 → 807 lines after the indicator went. Wait
for no progress **and** unchanged counts over several polls, or every
measurement describes a board mid-flight.

### What the owner drew by hand lives in `hand_route_first`, and nowhere else

`hand_route_first` in `netclasses.json` is the **only** durable record of the
owner's hand routing, and a rip-up reads it to decide what to spare. On
2026-09-20 CANH/CANL were deleted — 59 tracks of the owner's own work — because
that list did not name them and their absence was read as evidence they were
router output. It was not evidence; the list only ever held what someone
remembered to write down.

Do not confuse it with `autorouter.ignoreNets`, which is a snapshot of what is
**complete** (so the router does not add a second path beside finished work).
That snapshot is also stale the moment anything is ripped up — it still listed
six nets as complete hours after their copper was deleted, which would have
made the sequential walk skip them. Re-derive `ignoreNets` from live
measurement after every rip-up; write `hand_route_first` the moment the owner
says they drew something.

### Delete every differential-pair declaration before autorouting

**A declared pair is routed by a separate path in the built-in router, and that
path does not credit existing copper.** There is no pair membership on a trace —
`groupId` is `0` on every trace in the document — so the pair declaration exists
only as two net *names* in the DRC rule table, and the router must re-derive from
raw geometry whether the copper on those nets already forms a routed pair. That
inference is unreliable: on 2026-08-25 two pairs that measured identically
(both complete, 90–100 % coupled, min gap 5.9843 mil on both, length-matched)
got opposite treatment — one re-routed, one untouched.

The separate path also ignores rules the normal one honours: it drew USB_DP/USB_DM
at **7.09 mil** against their bound 8 mil floor — the only segments in a 578-segment
run not using a declared tier — and, on an earlier run, put CANL across a GND pad
at 0 mil, a short as fabricated.

So: **delete the declarations before the run, recreate after if the board wants
them.** `pcb_Drc.deleteDifferentialPair(name)` works and is verified by read-back
plus a `DIFF_PAIR` scan of the document source. Ask before recreating — for
USB-FS, CAN and RS-485 the knowledge base says impedance control is *not* to be
enforced, so on those boards the declaration buys nothing and costs this.

**Hand-routing a pair is itself what re-arms the trap:** declaring the pair in
Design → Differential Pair Manager is how you enable Route → Differential Pair
Routing (Alt+D). So the pairs come back through normal, correct user work, which
is why `netrules --verify` now compares the live pair set against `diff_pairs`
and fails on any difference. A decision recorded only in config decays.

### Why the handoffs sit where they do

**1 → 2, the agent places and the human corrects.** A solver reaches a legal,
scoring placement far faster than a human, and is far worse at the things the
score does not contain. The human's pass is not cosmetic — on this board it
produced four checkable rules the solver did not have (`pcb-placement-pipeline.md`
§1.12), including a +0.254 mm standoff constant the optimiser could not have
reached because *a constraint cannot be expressed as a cost*.

**2 → 3, the agent measures the human's work rather than re-solving it.**
`learnplace.py` reads a hand placement back as measurements; `pcbplace.py`
skips locked parts by contract. **A human lock is a decision, not a hint.**
Re-running the placer over a hand-tuned board discards exactly the information
the human added.

**3 → 4, the agent names the nets, the human draws them.** The agent's job here
is the *list and the reasoning*, not the copper: which nets have a shape
requirement no rule can express, and what that shape is. See §2.1.

**4 → 5, verify before excluding.** A net goes into `ignoreNets` only once its
copper exists and checks clean. Excluding an undrawn net leaves it unrouted —
which is the right failure mode, but only because it is visible.

**6 → 7, pours and stitching are last.** Both depend on final copper.

### The two failure modes this ordering exists to prevent

- **Autoroute-first.** Then every intent net is already wrong and the fix is a
  rip-up that disturbs everything around it. Routing *around* existing intent
  copper is cheap; re-routing intent copper around an autoroute is not.
- **Agent-only placement.** Every gate can read green on a board a practitioner
  can see is wrong. That is not a gap to close by adding gates — it is why
  step 2 exists. The gates catch what is *illegal*; the human catches what is
  *unwise*, and step 3 is how the second turns into the first over time.

---

## 1. Placement philosophy (delta only)

The full pipeline lives in `auto-design-philosophy.md` Part 2; the algorithm
evidence in `auto-placement-research.md`. The one-paragraph philosophy:
**anchors → block floorplan → immovable datasheet templates → optimize only the
residual** — and never optimize wirelength alone (NS-Place: pure-HPWL placement
raised routed DRVs 79%; congestion/spacing terms are mandatory).

New since the July survey — a concrete **routability objective** is now
available locally: Freerouting ≥2.1 emits a per-job **score JSON** (completion
%, total trace length, via count) **[verified]**. That closes the
place → route → score loop the research doc wanted: run stage 6 headless on a
candidate placement, read the score, feed it back as the stage-4 cost term.
Cheap enough (seconds at this board scale) to score 3–5 placement candidates.

---

## 2. Wiring strategy — classify nets, then route in intent order

Structure-before-geometry applies to routing exactly as it does to schematics:
the LLM decides *which class* each net is; deterministic rules decide geometry.

| Net class | Strategy | Executor |
|---|---|---|
| Hot loop (Cin–FET–IC) | Not a trace problem — a *placement + pour* problem; loop area is the metric | stage 3 + `coppergen.py` |
| Kelvin sense | Tight pair from inside pad edges, zero shared segment with power path | `tracegen.py`, hand-planned |
| Crystal | Short symmetric pair over local plane; nothing switching near | `tracegen.py` |
| FB divider | At FB pin, short, away from SW | `tracegen.py` |
| Diff pairs (USB HS only — see interconnect SOP §1) | Impedance geometry from JLC calculator; coupled route | `tracegen.py` + diff-pair rule |
| Power feeds (VM, 24 V, rails) | Widths from §3; polygon where ≥2–3 A; return path routed as deliberately as the feed | `tracegen.py` / `coppergen.py` |
| Everything else | Autoroute | §6 |

**Order within stage 5:** kelvin → crystal → FB → diff pairs → power feeds.
Rationale: the earlier a net routes, the more freedom it gets; the intent nets
are precisely the ones that cannot absorb detours. **[practice]**

### 2.1 Hand-route first, autoroute the remainder — the standing order

**A width tier says how WIDE a net is. It cannot say what SHAPE it must be.**
That single sentence is why the intent nets come first, by hand, every time.
For a switch node the requirement is *loop area*; for an RF feed it is
*impedance*; for a crystal it is *stray capacitance*; for a kelvin sense it is
*which node it senses at*. None of those is expressible as a per-net rule, so
encoding intent in tiers alone means hoping the router happens to agree.
**[verified — user directive 2026-08-25, stratos2-avionics]**

The loop, in order:

```
0. Rank       -> routeorder.py --board <b> --write: EVERY net on one ladder,
                 most critical first (plane / shape / fine-pitch bus / rail /
                 bus / control / leftover), boards/<b>/routing-order.md.
                 USER DIRECTIVE 2026-09-18; --check gates stages D and E.
1. Classify   -> boards/<b>/netclasses.json `hand_route_first.nets`,
                 one entry per net, each carrying WHY (not just "critical")
                 (= the ladder's tier 1)
2. Hand-route each listed net
3. LOCK each one as it is finished
4. plancheck.py / routecheck.py — prove them clean against live copper
5. netrules.py --install --apply  — writes the list into the router's
                 ignoreNets, AND takes the pre-autoroute checkpoint
6. Autoroute the remainder, Existing tracks = Keep
7. Post-route: return-path walk, stitching vias, orphan-island audit
```

**NEVER let an autoroute run without a verified restore point.** It is the one
operation that can destroy every hand-routed net at once, and `isKeep` in the
document does not survive the dialog. `netrules.py --install` therefore takes
the checkpoint itself and **refuses to patch the ruleset if it cannot** — the
guarantee has to live in the code, because this exact step was written into
this file as a workflow and then omitted from it: the first version of §0.1 and
§2.1 had no checkpoint step at all, and the checkpoints that did get taken were
taken because a human asked each time.

Three properties make this work, and each was learned the hard way:

- **The list is data, not prose.** `hand_route_first.nets` feeds
  `ignoreNets` directly (`ignore_hand_routed: true`), so the declaration and
  the router's behaviour cannot drift apart. A list only a human reads decays —
  see the `placement_groups` precedent, where a declaration bound one solver and
  was invisible to every gate.
- **The failure mode is silent omission, and that is the good one.** A net on
  the list that has not been drawn yet gets skipped and stays unrouted, visible
  in the DRC report. That is strictly better than a wrong shape that passes
  every gate. **Check the list against the board before every run.**
- **Locking is separate from the config.** `isKeep:1` in the document does not
  survive the Auto Route dialog, which stamps its own UI state over that record
  every run. The dialog's **Existing tracks = Keep** is the real protection.
  In EasyEDA a via's lock is `create()`'s 9th argument, not a `modify()` — so
  locking an existing via means delete-and-recreate.

**What does NOT belong on the list**, and why the exclusions matter as much as
the inclusions: ground (carried by pours, not traces); a wide rail with many
pads whose only requirement is width, since the tier already delivers that and
the router necks automatically at fine-pitch pads; and dead single-pad nets,
whose "unrouted" report should be left visible rather than suppressed —
training the eye to ignore a category of error is how a real omission hides.

**Protecting intent nets from the autorouter:** the official EasyEDA
Freerouting extension **clears all UNLOCKED traces/vias each run** (known from
`auto-placement-research.md`) — so lock every deliberate trace in EasyEDA
before invoking it. In the headless DSN flow, exclude whole classes with
`-inc <netclass,...>` **[verified]**; pre-routed wiring present in the DSN is
kept and routed around **[unverified — confirm on first live DSN run]**.

Corner style: 45° vs 90° is EMI-irrelevant below RF (myth ledger); pick 45°
for autoroute compatibility and neckdown behavior, not physics.

---

## 3. Trace width selection — declaration → derivation → binding

The chain that makes width automatic instead of folklore:

1. **Declare current, not width**, in the design intent (per-net `amps`, or
   implied by interface type — a `Power` interface carries its current budget;
   §7.3). Voltage class (24/48 V) rides along for clearance.
2. **Derive width** from IPC-2221 (`pcb-design-rules.md` §2 formula + table;
   IPC-2152 relaxation only when copper-adjacent). Signal nets get the
   6–10 mil default — never the fab floor. Neckdown into fine pitch: ≤ pad
   width, <0.5 mm long, flare back (interconnect SOP §6).
3. **Bind as rules**: named rule items created once in the EasyEDA UI (API
   creation no-ops — memory `easyeda-drc-config-gated`), then
   `netclass.py apply` binds nets → items; `tracegen.py` plans carry the same
   width explicitly per trace.
4. **≥5 A never a trace** — pour/plane or external module (repo hard rule);
   via ampacity + count from interconnect SOP §6 (0.3 mm ≈ 1 A planning
   number, ≥2 vias on every power-net layer transition).

KiCad's built-in track-width calculator implements the same IPC-2221 formula
**[verified via docs references]** — our table is already the automation.

---

## 4. Layer strategy & cross-layer interconnect (delta only)

Stackup verdicts live in `sop-placement-routing.md` §8 (2-layer: bottom =
maximally continuous GND, short perpendicular bottom jogs only; 4-layer:
SIG–GND–GND–SIG with routed power). What this file adds:

- **Preferred-direction discipline (H on top / V on bottom) is ASIC-derived
  dogma at this board scale** — on a ≤100 mm board with a continuous plane,
  enforcing it on deliberate nets costs more than it buys. **Do** feed it to
  the autorouter (`--router.layers.preferred_direction_horizontal=true,false`
  **[verified]**) — it reduces same-layer crossing conflicts in the residual
  net soup; **don't** apply it to stage-5 intent nets. **[practice]**
- **Via budget per class:** ≤2 for USB/CAN/clock; every critical-signal via
  gets a GND return via within 0.5–1 mm (both planes must see the return
  current change layers); power transitions ≥2 vias always. On 2-layer, a
  signal via is also a *bottom-plane wound* — treat via count on 2-layer as a
  first-class cost (see §6 via_costs).
- **Escape/fanout:** QFN/TSSOP at 0.5 mm pitch escape fine on 2-layer with
  dog-bones (via in the dumbbell, not the pad); QFN thermal pad wants filled
  via-in-pad on ≥1.6 mm boards (`pcb-design-rules.md` §3). Fan out the
  decoupling and thermal vias in stage 3 (they are placement, per-cap /
  per-pad); do NOT rely on an autorouter fanout pass for them — Freerouting
  has one (`fanout_max_passes` default 20 **[verified]**) but its output is
  generic, not mounting-inductance-aware. **[practice]**
- Microvias/blind-buried: irrelevant at JLCPCB economy 4-layer; not offered in
  the standard stackup. Stub effects of through-vias: negligible below USB HS
  on 1.6 mm boards (interconnect SOP §0 math).

---

## 5. Ground pour creation — the algorithmic method

### 5.1 The reference fill pipeline (what a real zone filler does) [verified]

KiCad's `ZONE_FILLER::Fill()` — the open-source reference model, useful because
EasyEDA's filler is a black box with the same inputs — runs, in order:

1. **Knockout generation**: clearance polygons from every intersecting item
   (`buildCopperItemClearances`, `buildDifferentNetZoneClearances`).
2. **Thermal reliefs**: same-net pads knocked out (`knockoutThermalReliefs`),
   then spokes rebuilt (`buildThermalSpokes`) — **aims for 4 spokes, accepts
   fewer when geometry interferes**.
3. **Priority subtraction**: higher-priority overlapping zones become knockouts
   for lower (`subtractHigherPriorityZones`).
4. **Island removal**: connectivity-checked; modes NEVER / ALWAYS /
   BELOW_THRESHOLD (area limit).
5. **Deflate/reconnect/inflate cycle** intersected with the pre-deflate
   boundary — this is min-width enforcement: anything thinner than min width
   after deflation never comes back.
6. Optional hatch conversion.

Implications for us: EasyEDA takes the same *inputs* (ring, clearance, connect
style, priority) and rebuilds itself (`rebuildCopperRegion` after create —
memory `easyeda-pour-polygon-closed-ring`); since we can't see inside its
filler, our leverage is (a) correct inputs and (b) **post-fill checks** (§5.4).

### 5.2 Pour strategy per layer count [practice]

- **2-layer**: bottom = one maximally continuous GND pour, drawn LAST, over a
  layer kept deliberately empty of routing except short perpendicular jogs.
  Top: GND pour in the *gaps* only — it helps only if stitched into the bottom
  plane on a λ/20 grid; an unstitched top pour is antenna fragments. Power
  distribution on top as wide traces/small pours.
- **4-layer SIG–GND–GND–SIG**: the inner planes are the design; outer GND
  pours are *optional* — add them for thermal spreading and current capacity,
  not for EMC, and only where they fill as solid regions (a sliver-ridden
  outer pour is negative value). High-current rails: outer-layer pours
  (inner ampacity is ×2.6 penalized).
- **Pour priority when nets compete for one layer**: the *smaller, mandatory*
  copper wins priority — thermal/hot-loop/VM islands get higher priority, the
  GND pour lowest, so GND flows around them (mirrors the KiCad priority
  semantics; `coppergen.py` plans carry `priority` per pour).
- Never pour across the mains/isolation barrier; the barrier is enforced by
  net-class clearance since EasyEDA has no creepage DRC (repo hard rule).

### 5.3 Thermal relief vs solid connect — policy table [practice]

| Pad situation | Connect | Numbers |
|---|---|---|
| Reflow SMD passives/IC pins on plane net | Thermal relief | spoke ≥ min track (0.3–0.5 mm typical), 4 spokes preferred / ≥2 acceptable, gap ≈ clearance |
| Hand-soldered THT on plane | Thermal relief, mandatory | as above; solid THT-to-plane is unsolderable |
| High-current pads: FET tabs, shunts, VM, connector power pins | **Solid** | spokes are ampacity bottlenecks — a 0.4 mm spoke is a ~1 A fuse |
| QFN/DPAK exposed pad | **Solid** + via array | 0.2–0.3 mm drill, ~1 mm pitch, 3×3–5×5 (`pcb-design-rules.md` §3) |
| Vias in pour (stitching, returns) | Solid | reliefs on vias buy nothing and cost inductance |

Tension to resolve per-pad, not globally: reflow-ability wants reliefs,
current wants solid. Default relief, promote to solid on the §3 current rule —
this is a per-pad decision an automated pour plan must carry explicitly.

### 5.4 Pour hygiene — machine-checkable rules (the future `pourlint`)

Every one of these is computable from document-source geometry + netlist:

1. **Island rule**: every pour fragment either stitched to its net (≥1 via)
   or deleted — floating copper is worse than none (SOP §9). Island removal
   BELOW_THRESHOLD semantics: min island area ≈ 25–100 mm² if kept.
2. **Sliver/neck rule**: no pour region narrower than 2× min-width surviving;
   necks carrying current get the §3 width math applied to the *neck*.
3. **Accidental slot rule**: connector pin fields and via rows in a plane
   create slots; walk every critical net (clock/USB/CAN/FB) and verify its
   projection onto the reference plane crosses no void wider than ~2× the
   dielectric height. This is the return-path walk, made mechanical.
4. **Stitch coverage**: fragments/pour pairs on opposite layers stitched on a
   λ/20 grid of the GUIDED wavelength (FR4: ~7 mm at 1 GHz; free space gave
   the old, twice-too-coarse "~15 mm") (SOP §9); perimeter/edge fencing at the
   same pitch **[practice]**. An RF zone: rf-plan.json + `rfcheck.py` (fence
   room at placement, Inner1 continuity, fence gaps, stitch density, can ring).
5. **Edge clearance**: pour-to-outline ≥0.3 mm (JLC min 0.2 mm), ≥1 mm at
   mounting holes.
6. **Spoke count**: every relief-connected pad on a plane net has ≥2 spokes
   (KiCad DRC has an "incomplete thermal" check for exactly this — the
   pattern is worth porting).

### 5.5 Stitching-via generation (planned `stitchgen` = coppergen via_arrays + rules)

Grid candidate points at λ/20 pitch inside the pour intersection → reject
points violating clearance to any foreign item → drop points within 2 mm of an
existing same-net via (decoupling vias already stitch) → emit as `coppergen`
`vias[]`/`via_arrays` → **repour + re-run island check** (stitching changes
connectivity; a via that landed on a since-removed island is a false stitch).
Return-via placement is separate and *not* grid-based: one GND via within
0.5–1 mm of each critical-signal layer-transition via, placed with the signal
via in stage 5.

---

## 6. Autorouting — the local Freerouting recipe

### 6.1 Mechanics [verified against docs/command_line_arguments.md + docs/settings.md]

> **Stale for Freerouting ≥ 2.5 (2026-11-28).** Verified against the v2.6.0 docs: `-us`, `-hr`
> and random item order are removed (only global-optimal remains); `-mp/-mt/-oit/-inc` are
> deprecated (still accepted, with a warning); `-mt 0` → `--router.optimizer.enabled=false`;
> the `-oit` default is now 2.5 %; the score is V2 (0–1000); `fanout_max_passes` moved to
> `router.fanout.max_passes`. KiCad's DSN export drops `.kicad_dru` rules, min width, edge/hole
> clearance and zone parameters — which is why 2.6 accepts the KiCad project files directly.
> Everything below is correct for the pinned 2.4.1. Upgrade plan and what breaks:
> `knowledge/sota-gap-analysis-2026-11.md` §3a.

```
java -jar freerouting.jar -de board.dsn -do board.ses --gui.enabled=false \
     -mp 100 -mt <threads> [-inc CLASS_KELVIN,CLASS_USB] [-oit 0.1]
```

- `-de` DSN in / `-do` SES out / `-drc report.json` (KiCad JSON DRC schema).
- `-mp` max autorouter passes (settings default 100); `-mt` thread pool
  (0 disables the optimizer); `-oit` optimizer improvement threshold per pass
  (default 0.1%); `-dct` dialog timeout.
- `-us greedy|global|hybrid` board-update strategy (default greedy),
  `-hr m:n` hybrid ratio, `-is sequential|random|prioritized` item selection.
- Per-layer steering: `--router.layers.routable=…`,
  `--router.layers.preferred_direction_horizontal=true,false`.
- Settings (JSON/API): `via_costs` **50**, `plane_via_costs` **5**,
  preferred-direction trace cost **1.0** vs undesired **2.5**,
  `start_ripup_costs` **100**, `fanout_max_passes` **20**,
  `automatic_neckdown` **true**.
- ≥2.1 emits a **score** (completion %, trace length, via count) in the job
  JSON output — the placement-feedback signal (§1).
- Net classes, widths and clearances ride inside the DSN (EasyEDA Pro exports
  Specctra DSN natively), so stage-0 rules propagate into the autorouter for
  free; verify the class blocks on the first exported DSN. **[unverified]**

### 6.2 Steering recipe for this domain [practice]

1. Stage 5 first; lock those traces (extension flow wipes unlocked copper).
2. **2-layer boards: raise `via_costs`** (50 → 100+) — every via is a wound in
   the bottom plane; prefer top-layer detours.
3. 4-layer: default via costs; set preferred directions H/V on L1/L4.
4. Exclude intent classes with `-inc`.
5. After SES import: `pcb_Drc.check`, then §5.4 slot check — autorouters
   consider vias free of return-path cost; the slot rule catches what they broke.
6. Iterate placement, not router settings, when completion <100% or score is
   poor — a router fighting placement is the placement's fault.

### 6.3 Algorithm landscape (what NOT to build locally)

- **Freerouting** = maze/cost-based routing with rip-up (`start_ripup_costs`)
  + post-route via/length optimization passes **[verified knobs; internal
  algorithm labels [unverified]]**. Good enough for the residual soup.
- **tscircuit `capacity-autorouter`** (MIT, TypeScript, ~2.3k commits,
  active): full-pipeline capacity-mesh router — subdivides the board into
  cells with routing capacity (depth auto-computed from board dims), solves
  net flow through cells, then high-density cell solving, then trace
  optimization. Via-in-pad repair off by default (wants filled/capped vias).
  **[verified]** The credible open benchmark alternative; JS runtime makes it
  a sidecar, not a library, for us.
- Classic families, one-line verdicts **[textbook knowledge]**: Lee/maze BFS —
  optimal per-net, order-dependent, the primitive inside everything; A* with
  costs — same + heuristics, what you'd implement locally if ever needed;
  PathFinder negotiated congestion — the right *framework* for
  route-all-nets-fairly but FPGA-shaped, overkill here; push-and-shove (KiCad
  PNS) — interactive-use algorithm, not batch; channel/switchbox — obsolete
  for this board style; topological (TopoR) — proprietary, no open artifact
  worth porting. **Verdict: build no local router.** Freerouting +
  deliberate-first covers this domain; local effort goes to placement, pour
  hygiene, and verification instead.

---

## 7. Rules-as-code

### 7.1 Reference model: KiCad custom rules [verified]

`.kicad_dru`: s-expression rules, `(version 1)`; each rule = name +
condition expression + constraints with `min/opt/max`. Constraint vocabulary:
`clearance`, `track_width`, `via_diameter`, `annular_width`,
`courtyard_clearance`, `edge_clearance`, `hole_clearance`, `silk_clearance`,
`diff_pair_gap`, length/skew, etc. Conditions query object properties
(`A.NetClass`, `A.Layer`, `inDiffPair()`, area-intersection…). **Evaluation is
reverse-order, first-match-wins** — specific rules go last. This is the
cleanest open model of "design rules as data" and the shape any Python rule
engine here should copy (Altium's query-scope + priority system is the same
idea, commercial-grade).

### 7.2 EasyEDA reality → our minimal engine

EasyEDA Pro has no rule DSL; net-class creation and rule-item creation no-op
via API on V3.2.149 (UI-gated), while diff pairs and per-net rule *binding*
work (`netclass.py`, verified live). So rules-as-code here means:

- **Source of truth = plan JSON** (net intents §7.3 + the `pcb-design-rules.md`
  §7 template), version-controlled in `boards/<name>/`.
- **Binding** = one-time UI creation of named rule items + `netclass.py apply`.
- **Enforcement** = Python validators reading live geometry over the bridge
  (the §5.4 checks, width-vs-current audit, clearance-by-voltage audit,
  TVS-order walk) — the checks EasyEDA's DRC cannot express, run as a
  layout-lint the way `schlint.py` gates schematics. Minimal condition
  vocabulary needed: net / net-class / name-regex / layer / in-region;
  minimal constraints: clearance, width, via size/count, length, same-layer.

### 7.3 Interface-typed intent (the declaration layer) [verified model]

atopile's model — connections are typed interfaces (`I2C` carries scl/sda +
frequency + a requires-pulls trait; `SPI`, `UART`, `USB2_0`, `CAN`,
`DifferentialPair`…), connected with `~`, parameters solved by a constraint
solver — is the right *declaration* shape for design intent, matching how our
`blocks/` already declare ports. Extension for `blocks.py`/board plans:

```json
"interfaces": [
  {"type": "usb2_hs", "nets": {"dp": "USB_DP", "dm": "USB_DM"},
   "rules": {"z_diff": 90, "skew_mm": 0.5, "max_vias": 2, "esd_order": true}},
  {"type": "power", "nets": {"v": "+24V", "gnd": "GND"},
   "amps": 5, "volts": 24},
  {"type": "kelvin", "nets": {"p": "ISENSE_P", "n": "ISENSE_N"},
   "shunt": "R10"}
]
```

The compiler (future `intentc`) expands each type into: net-class entries
(stage 0), deliberate-routing obligations (stage 5 list), and lint checks
(stage 8) — one declaration, three consumers, mirroring how the schematic side
compiles plans instead of hand-drawing.

---

## 8. Packaging constraints — the input schema

What stage 1 consumes; everything here is an *anchor or keepout*, never an
optimization variable:

```json
{
  "outline": {"polygon_mm": [[0,0],[100,0],[100,70],[0,70]]},
  "mounting_holes": [{"at": [3.5,3.5], "drill": 3.2, "copper_keepout_mm": 1.0,
                      "part_keepout_mm": 4.0}],
  "edge_parts": [{"designator": "J1", "edge": "left", "at_mm": 35,
                  "protrudes": true}],
  "height_zones": [{"polygon_mm": [...], "max_mm": 4.0, "side": "TOP"}],
  "board": {"layers": 4, "copper_oz": 1, "thickness_mm": 1.6},
  "density": "IPC-7351-B"
}
```

Rules already established elsewhere that consume this: parts ≥2.5 mm body
from edge (JLC assembly), copper ≥0.3 mm from edge, connector blocks
hard-restricted to their edge in the floorplan (restriction, not penalty —
`auto-placement-research.md`), 5 mm panel rails / fiducials at export time.
Enclosure DXF import → outline is manual in EasyEDA today; the polygon in the
schema is the automation-facing contract either way.

---

## 9. Build-next delta (extends the roadmap in auto-placement-research.md)

1. **`placescore.py`** (already planned) — unblockable prerequisite for every
   loop above; add the Freerouting score JSON as an input.
2. **`pourlint`** — §5.4 checks 1/2/4/5 are pure geometry (document source +
   nets); check 3 (slot walk) needs per-net trace geometry, also available.
3. **`stitchgen`** — §5.5, emits coppergen plans; trivial once pourlint exists.
4. **DSN loop bring-up** — export DSN from EasyEDA, verify rules/classes
   arrive in the file, one full route→SES→import→DRC cycle on a scrap board;
   resolves both **[unverified]** flags in §6.
5. **`intentc`** — §7.3 compiler, after one board has hand-written all three
   consumer outputs so the target shape is proven.

## 10. PROPOSED (owner idea, 2026-09-22) — routing failure should escalate into placement, automatically

> Owner: *"After we have done the floorplan and we start the routing, in case some
> routings are not possible and cannot be routed, I want you to then iteratively
> change: the positions of the components, satellite components, footprints,
> location of the components... also, pads and pins, so that we might be able to
> escape."*
>
> **Scope clarified by the owner, same day:** *"I was talking about placement
> change, not changing the footprints of the pads."* So this is **placement +
> pin/pad ASSIGNMENT** — where a part sits, how it is turned, where its satellites
> go, and which pin/pad of the MCU a net lands on. **Footprint substitution and
> land-pattern geometry are explicitly OUT of scope** (§10.3 keeps the reasoning,
> because both will be proposed again by someone).

**The instinct is right and it is the standard answer everywhere: when routing
fails, fix the PLACEMENT, not the router.** This repo has the measurement that
proves it — mid-route on the reference board Top was **89 % consumed within 6 mm of
the QFN while the board was 74 % free overall**. It was never too dense, it was
*tangled*, and no router can untangle a placement.

### 10.1 Most of this is already built — the gap is that it is advisory, not automatic

| the owner's lever | what exists today | state |
|---|---|---|
| component positions | `pcbopt.py` (local improvement against the ROUTING objective: `HPWL + 8·crossings + 40·decap-excess + 2000·courtyard-overlap`), `pcbfloor.py` (rigid block moves), `placeloop_k.py` (bounded AI-in-the-loop: MAX_ITER 8, MAX_MINUTES 45, stall = 3) | **built** |
| satellite components | `decappull.py` (pull each decap to the pin it serves), `passalign.py`, `tidyrows_k.py`, `ringdesign_k.py` (datasheet distance per pin FUNCTION) | **built** |
| **pins** | `pinswap.py` ("which MCU pins to REASSIGN so the board becomes placeable — the placement→schematic feedback step"), `netmove.py` (one guarded command), **stage C** | **built, but see 10.3** |
| **footprints** | — | **not built, and mostly should not be (10.3)** |
| **pads** | — | **deliberately absent (10.3)** |

And the loop itself already exists as a **documented manual procedure** — §"The stage
E loop, as a procedure" is literally the owner's idea:

```
0. routequality --save before      1. routeseq --list-blocks
2. routeseq --block B              3. pinaccess / routequality --compare before
4. a net over 1.6x -> MOVE A PART; a pin cut off -> tracepush / hand fix
5. re-route, compare again         6. only then: the cross-block passes
```

with `routability.py` (width-aware placement gate, run BEFORE accepting a
placement), `escapecheck.py` (is there room to route OUT of each pin),
`fanout_k.py` (escape stubs before any router — the QFN escape ORDER is what
routers get wrong), `tracepush.py`, `gridroute.py` (clearance-exact last-resort
finisher for trapped pins), and `autolayout_k --candidates N` (route N placements,
keep the best) writing `route-feedback.json` back into the next placement.

**So the delta is not "build a feedback loop" — it is "make the existing one fire
automatically on a routing failure, in a defined order, with bounds."**

### 10.2 The escalation ladder — cheapest and least destructive first

The ORDER is the whole design. An unordered search over positions × footprints ×
pins is a combinatorial explosion against a route that costs minutes to evaluate.

| # | rung | tool | cost |
|---|---|---|---|
| 0 | re-run the router with a different net order / layer preference | `routeseq` | free, no design change |
| 1 | finish trapped pins directly | `gridroute` | no design change |
| 2 | push existing copper aside | `tracepush` | copper only |
| 3 | fan-out / escape stubs FIRST | `fanout_k` | copper only |
| 4 | nudge **satellites** inside their datasheet distance budget | `decappull`, bounded by `dsrules` | cheapest real move |
| 5 | **rotate** a part — often opens a whole side | `pcbplace` | cheap, position preserved |
| 6 | move a **whole block** rigidly | `pcbfloor` / `pcbcompose` | preserves intra-block geometry AND the designed look |
| 7 | move individual unlocked parts | `pcbopt` | **must keep `tidyscore` + `placereview` in the objective** |
| 8 | **pin swap**, priced in mm | `pinswap` -> `netmove` | schematic change; **needs the gate in 10.3**; user approves each |
| — | ~~footprint change~~ / ~~modify a PAD~~ | **OUT OF SCOPE** by owner clarification | see 10.3 for why, so it is not re-proposed |

Bounds, non-negotiable, and `placeloop_k.py` already implements exactly this
contract: max iterations, max wall-clock, stall detection, **never touch a locked
part**, and `--apply` refuses unless the last scorecard has **0 hard violations**.

### 10.3 What to be careful about (10.3a/b kept as a standing REFUSAL, not a plan)

**(a) PADS — OUT OF SCOPE, and here is why, so nobody re-proposes it.** A land pattern is the vendor's or IPC's, not a free variable
(memory `a-fetched-footprint-is-not-the-vendor-land-pattern`). Shrinking a pad to
open a channel degrades the solder joint — on a −40 °C flight board with thermal
cycling that is a real failure mode — and it is **invisible to every gate we have**,
because DRC checks clearance, not solderability. If an escape genuinely needs a
smaller pad, the honest answers are another layer, via-in-pad, a finer-pitch
stackup, or a different part.

**(b) FOOTPRINTS — OUT OF SCOPE.** An 0402→0603 changes the BOM
line, the courtyard, the thermal mass, and possibly a datasheet proximity rule. For
an IC a footprint change IS a different part — a stage-A decision, not a routing
escape.

**PINS: the missing gate is the blocker.** `pinswap.py`'s own docstring says it
*"does NOT know the per-peripheral GPIO tables"*, and memory
`no-gate-checks-peripheral-pin-capability` records that **nothing in this toolchain
verifies a GPIO can BE its assigned function**. An automated pin swap can therefore
put I²C on a pin with no I²C hardware and pass every gate, failing at first boot.
**Build the peripheral-capability table before automating rung 8** — it is the
highest-value prerequisite in this whole proposal, and it also closes an existing
known hole.

**PLACEMENT: two owner directives bind.** A human lock is a decision, not a hint
(`pcb-placement-pipeline` P3 / the co-pilot contract). And *"placement must look
professionally designed"* — an optimiser that moves parts purely to win routes has
already destroyed that once on this project ("randomly placed, no philosophy").
`tidyscore.py` and `placereview.py` exist to score it; the loop must carry them in
the objective, not just DRC and HPWL.

### 10.4 Prior art — this is a named, solved problem elsewhere

- **IC design solved it decades ago: routability-driven placement / place-and-route
  co-optimisation.** Global route → congestion map → re-place → repeat. Every
  commercial digital flow does this; the concept transfers directly.
- **Commercial PCB tools** do the placement and pin half, never the pad half:
  Altium (push-and-shove interactive router + Situs topological autorouter),
  Cadence Allegro (constraint-driven place/route with congestion analysis), Zuken
  CR-8000 (place/route co-design). **None of them auto-modifies a land pattern to
  win a route.** That is the industry answer to rung 10.
- **Pin swapping is standard practice** on FPGAs and MCUs — done at the schematic
  level, gated by a pin-capability table. Rung 8, with the gate 10.3 demands.
- **Freerouting** has rip-up-and-reroute optimisation but does not move parts, which
  is why `autolayout_k --candidates N` wraps it rather than waiting on it.
- The universal SOP, in every flow: **measure congestion BEFORE routing** (rat's-nest
  density / congestion map) — which is what `routability.py` and `escapecheck.py`
  already do here — and **when routing fails, change the placement, not the router.**

### 10.5 Build order proposed

1. ~~**Peripheral-capability table + gate**~~ — **DONE 2026-09-22.**
   `knowledge/mcu-pin-capability.json` (RP2350A, QFN-60) + `.claude/scripts/pincap.py`,
   wired into stage C (`--propose`) and the stage G gate list. Negative-tested: it
   catches a function a pin cannot host AND a bus split across two instances. Also
   closes `no-gate-checks-peripheral-pin-capability`, an open hole independent of
   this proposal.
2. **`escalate.py`** — the ladder as a driver. **Fully specified in §10.6**: inputs,
   the loop, the four accept conditions, bounds, the two hard stops, outputs, and
   the regression fixture to build FIRST.
3. **Port `placeloop_k`'s bounded contract to the EasyEDA side. Specified in §10.7**
   — the three things that side lacks (lab copy, rip-up, scriptable re-route) and
   the trap each one carries.
4. **Write `boards/<b>/pin-intent.json` at stage A on the next board. Schema in
   §10.8** — not at stage G, when changing an assignment is expensive.

**Try it on the next board from stage B, not retrofitted onto a routed one** — the
whole point is that it runs before copper is committed.

### 10.6 `escalate.py` — specified, so the next session builds rather than re-derives

**Inputs**

| what | where it already comes from |
|---|---|
| the failure | the router's leftovers. KiCad: `route-feedback.json` from `autolayout_k`. EasyEDA: open connections from `pcb_Drc.check` + `netconnect` (which pads of a net are not joined) |
| which pins have no escape | `escapecheck.py`, `pinaccess.py` |
| whether the placement caused it | `routequality.py --compare before` (detour ratio), `routability.py` (width-aware) |
| what may not move | `primitiveLock` on the live board; `placement-constraints.json` |
| the design intent to preserve | `tidyscore.py`, `placereview.py`, `pcbplan.json` `serves` / block membership |
| legal pin targets | **`pincap.py --propose FUNC`** (built 2026-09-22) |

**Loop**

```
snapshot -> lab copy                 # never the live board until --apply
while open_connections and within bounds:
    offender = worst open net / most-trapped pin
    rung     = lowest UNTRIED rung for this offender   # 10.2 order
    apply    on the LAB COPY
    re-route the affected region (not the whole board, if the router allows)
    score    -> accept or REVERT
```

**Accept only if all four hold** — this is the part that makes it safe:

1. open connections strictly **down**,
2. `placescore` hard violations **still 0**,
3. `tidyscore` / `placereview` **not regressed** beyond a stated tolerance,
4. no **locked** primitive touched.

Any failure reverts that rung and moves to the next. **Revert is always possible
because the input board was legal** — same argument `decappull.py` already relies
on for its repair pass.

**Bounds** — copy `placeloop_k.py`'s contract verbatim, it is already proven:
`MAX_ITER 8`, `MAX_MINUTES 45`, **stall = 3 iterations without improvement**, and
`--apply` **refuses** unless the last scorecard has 0 hard violations.

**Two hard stops, not bounds:**

- **Rung 8 (pin reassignment) STOPS and asks.** It is a *schematic* change:
  `pinswap` -> edit `plan.json` -> `schgen` -> `pcbupdate`/`importChanges` ->
  `ripup` the moved nets. It is also a stage-C decision the owner approves one at
  a time, priced in mm. `escalate` proposes, gated by `pincap --propose`; it never
  applies one.
- **Rungs 9/10 do not exist** (§10.3). If the ladder exhausts rung 7, the tool
  reports "no placement change I am allowed to make fixes this" and hands back.
  **That report is a success, not a failure** — it is the honest answer, and it is
  what tells the owner the problem is upstream.

**Outputs:** one scorecard per iteration (the `placeloop_k` shape, which the live
hub already renders via `livehub.note`), and `escalate-report.json` — every rung
tried, what it bought, what is left, and the rung-8 proposals with their `pincap`
verdicts.

**Regression fixture, and build it FIRST.** A green run on an already-routable
board proves nothing (`verify-a-new-rule-against-correct-work-not-just-the-defect`).
Take a board that routes cleanly, **deliberately walk a part into a trap** until a
net cannot route, and assert `escalate` recovers it and lands back at 0 open / 0
hard. Then run it on the correct board and assert it changes **nothing** — both
halves are the test.

### 10.7 Porting the bounded loop to EasyEDA

`placeloop_k.py` is KiCad-only today. What the EasyEDA side lacks:

- **a lab copy.** KiCad gets one by copying files. EasyEDA has no second document
  to scribble on, so use the **checkpoint API** (`POST /api/checkpoint`,
  `/api/checkpoint/restore`) as the transaction boundary, and remember
  `a-checkpoint-restore-leaves-pours-unfilled` — a restore writes the document,
  not the fill, so a **Rebuild All** (`copperrebuild.py`) must follow any restore
  before measuring copper.
- **a rip-up.** There is no rip-up script on this side yet; delete by primitive
  type **in a loop**, because `getAllPrimitiveId` is a snapshot
  (`easyeda-getallprimitiveid-is-a-snapshot`: one enumerate-then-delete left
  172/1843 traces).
- **a scriptable re-route.** `pcb_Document.autoRouting` does not exist on V3.2.149
  (the built-in router is UI-only), so an iteration either drives Freerouting via
  `dsngen.py`, or restricts itself to rungs whose success can be judged by
  `routecheck`/`gridroute` without a full router pass. **Prefer the latter first**
  — rungs 0-5 are all judgeable that way, and they are the cheap ones anyway.

### 10.8 `boards/<b>/pin-intent.json` — write one on the next board at stage A

```json
{"mcu": {"designator": "U1", "device": "RP2350", "package": "QFN-60"},
 "intent": {"STACK_SDA_M": "I2C.SDA", "LORA_MISO": "SPI.MISO", "VSENSE_4V0": "ADC"}}
```

**Omit the instance** — write `I2C.SDA`, not `I2C1.SDA`. `pincap` infers which
instance each pin gives and then checks that every net of one bus agrees, which is
the check that catches a dead bus. Only nets with a **peripheral role** belong
here; plain digital in/out (enables, resets, status, gate drives) is legal on any
GPIO and needs no entry. **A board with no file is UNCHECKED, and `pincap` says so
rather than exiting 0** — write it at stage A, when the assignment is being made,
not at stage G when it is expensive to change.

## Sources (this file's verification pass)

[Freerouting CLI args](https://github.com/freerouting/freerouting/blob/master/docs/command_line_arguments.md) ·
[Freerouting settings](https://github.com/freerouting/freerouting/blob/master/docs/settings.md) ·
[Freerouting releases (scoring)](https://github.com/freerouting/freerouting/releases) ·
[KiCad ZONE_FILLER walkthrough](https://deepwiki.com/KiCad/kicad-source-mirror/2.8-zone-filling-and-copper-pours) ·
[ZONE_FILLER class ref](https://docs.kicad.org/doxygen/classZONE__FILLER.html) ·
[tscircuit capacity-autorouter](https://github.com/tscircuit/capacity-autorouter) ·
[KiCad 9 PCB editor docs (custom rules)](https://docs.kicad.org/9.0/en/pcbnew/pcbnew.html) ·
[JLCPCB .kicad_dru example](https://gist.github.com/darkxst/f713268e5469645425eed40115fb8b49) ·
[atopile key concepts](https://deepwiki.com/atopile/atopile/1.2-key-concepts) ·
plus the sibling files' own source lists (Hartley/Ott/Bogatin, IPC-2152/2221/7351,
TI/ADI/ST/ROHM app notes, NS-Place, JLCPCB capabilities).

---

## Addendum 2026-08-19 — the oracle loop is LIVE (verified results)

The §6 place→route→score loop ran end to end on stratos2-avionics and
certified its placement at **100% completion, 0 violations, 71 vias, 27 s**
(Freerouting 2.3.0, Temurin JRE 25, both in `%LOCALAPPDATA%\freerouting`).
Facts the run established:

- **`pcb_ManufactureData.getDsnFile()` is a silent no-op on V3.2.149** —
  `dsngen.py` is the DSN path (one chunked pad scan + BOARD_OUTLINE lines,
  ~15 s; one origin-placed mega-image with absolute pad coordinates, no
  rotation/association math). `--planes "GND,+3V3,..."` models pour intent
  by omitting those nets from the network.
- **`pcb_PrimitivePad.rotation` is ABSOLUTE and in RADIANS** (pad[3] stays
  0). Degree math turned every rotated part's pads 90° in the model — 97
  phantom pad overlaps that exactly matched Freerouting's constant
  "violations" count, and every "unroutable" net had a pin trapped inside
  one. **Violations invariant across runs = your model, not the board.**
- Netless decoration pads stacked on real pads (Pico castellations,
  connector anchors) must inherit the host net or they wall in the pin.
- Specctra pin refs are `<placed-instance>-<pin>`; the wrong form parses
  fine and routes 0 items — grep the log for "netless" before trusting a run.
- Judge runs by **completion % + via count**, never the violation count
  (intra-image pad spacings pollute it). Iterate placement when completion
  <100%: the failure map (SES-vs-DSN connectivity diff) names the block to
  move — on stratos2 every failure but one was a model artifact; the one
  real defect was a hand-placed resistor against J1's TH wall.
- The 100% verdict is CONDITIONAL on pour intent: GND plane + power plane
  (4-layer SIG-GND-PWR-SIG) + 3V3_SENS local island. Bare 2-layer with
  routed rails completes ~88% on the same placement.
- **Keep-outs**: 5 mm hand-soldering apron around U1 (spec.md constraint) is
  enforced by the courtyard-aware shove pass; pcblayout/pcbfloor do not read
  keep-outs yet — re-verify the zone after any placement run.
- **pcbneat.py** aligns solver-placed passives into rows/columns (0.5 mm
  grid) with electrical-always-wins legality (courtyard/outline/keep-out
  checked per move; worst case is "no change") — Jones's precedence rule
  as code.

---

## Addendum 2026-08-21 — full layout run on stratos2-avionics: verified pour/DRC mechanics

The complete stage-0→8 run (4-layer SIG-GND-PWR-SIG, 94 parts, 64 nets) shipped
with **0 DRC rule violations and 0 connection errors**. Facts this run verified
live on V3.2.149, each learned the expensive way (details: observations 62–70):

- **Same-net pour tiles must NOT overlap** — in every overlapping same-net pair
  the overlapped pour never fills (0 fills, silently; priorities don't help).
  Bond tiles with `pcb_PrimitiveFill` rectangles laid across the junction, or
  fat traces between existing vias. Judge fill health by
  `getCopperRegion()` biggest-fragment AREA, never by create() succeeding.
- **`rebuildCopperRegion()` is doubly unreliable**: its return value can be
  another pour's fills, and for some pours it never rebuilds. Read with
  `getCopperRegion()`; rebuild with **Tools → Copper Manager → Rebuild All**
  (DOM-driven; ~15 s). Fill rings are 10-mil units; ring 1 = outer, rest = holes.
- **Connection-error rows refresh only through `check(_, userInterface=true, _)`**;
  the headless path serves stale rows. The ledger itself proved RIGHT about
  every persistent row — including that **pad↔via overlap is not credited
  without an explicit trace**: every via-in-pad needs a nominal pad-center→via
  trace or it reads disconnected.
- **Freerouting residual flow that works**: dsngen + injected `(wiring …
  (type protect))` for deliberate copper + keepout circles for fanout vias →
  headless route → parse SES (`resolution`-scaled) → tracegen redraw. Fanout
  STUBS need keepouts too, not just vias (5 collisions from skipping them).
- Square pour corners violate the radiused outline's clearance at board
  corners — chamfer edge-reaching pours (4.5 mm cuts cleared JLC's rule).
- Effective rule floors measured: pad-to-track ≈ 0.127 mm (no mask term —
  the router's own 0.13 mm pad entries pass), track/hole-to-via ≈ 0.152 mm,
  hole-to-hole ≈ 0.3 mm; masked test-pads behave ~0.2 mm bigger.
- `overwriteCurrentRuleConfiguration()` no-ops like the other config writers;
  `pcb_Drc.check(strict, ui, verbose)` works and is the DRC gate;
  `deleteDifferentialPair` works. Via `modify({x,y})` leaves a corrupt state —
  delete + recreate vias instead.

## Routing order learned on Stratos 2 comms (2026-09)

Stage E on `stratos2-comms-kicad` (139 parts, 85 nets, 4 layers, a 0.40 mm-pitch QFN-60) took
five router runs to reach 0 DRC errors / 315 of 339 connections, after which the owner re-seated
six blocks and every piece of copper came off again (spec §22, observations 48–53). §2.1's loop
survives intact; this is the ORDER inside it, each step with the run that taught it. Tool-agnostic
except where a fact is one router's; the EasyEDA-side carrier of each step is named.

1. **Strip every trace, via, pour, stub and locked leg before a re-placement.** The owner's
   re-seat on 2026-09-17 moved the MCU cluster 7 mm, the LoRa 8 mm and the CAN block across the
   board; the twelve locked critical legs, the power polygons and `route-score.json` all
   described the PREVIOUS placement, and no placement gate can see copper (memory
   `placement-gates-are-blind-to-existing-copper`: a part in a legal gap can sit on a routed
   trace). The board went back to stage B at 0 copper; the critical legs are regenerated only
   after the placement is signed off (spec §22.5). EasyEDA: no rip-up script yet — take a
   checkpoint (`POST /api/checkpoint`), then delete by primitive type in a LOOP
   (`getAllPrimitiveId` is a snapshot: one enumerate-then-delete left 172/1843 traces, memory
   `easyeda-getallprimitiveid-is-a-snapshot`).
2. **Fan-out stubs + dog-bone vias on every fine-pitch part BEFORE any router, cleared on real
   pad shapes, never below the board minimum width.** A router escapes a QFN in arrival order —
   the first traces off a side bend across the lanes of the pins between them and the middle
   pins stay open on an EMPTY board (kicad-semantics E9, n600 U1, three runs). The 0.40 mm
   QFN-60 escape is the scarcest resource on the board (§0.1): comms gave 41/51 straight stubs
   and left 10 inner pins to the hand (spec §21.3), and the ceiling is arithmetic — two 0.6/0.3
   vias need 0.752 mm against a 0.40 pitch, so about half the pins is the most any placement
   buys; measure against the BARE part before blaming the ring (pipeline §8.6). Three defects
   in one week: stubs at 0.18 mm on 0.20 mm pads → 91 `track_width` errors (obs 52); a dog-bone
   via 0.05 mm off its OWN pad — legal to DRC, a violation to the router, which then froze every
   net through the ring, +3V3 18 open (obs 51); a custom pad modelled as its 0.1 mm anchor, so a
   VBUS stub ran through the USB-C shell pad (obs 50). EasyEDA: no fan-out port yet —
   `tracegen.py` draws stubs + vias from a plan with `lock`, `routecheck.py` clears them against
   the live pads (via lock is `create()`'s 9th argument, §2.1).
3. **Power copper is DRAWN, not routed — terminals, bars, via arrays — and handed to the router
   as obstacles.** A router routes a net at ONE width and necks to the narrowest pin for the
   whole run (E10.1). On comms +4V0 (60 mil class, the 2.1 A / 577 µs GSM burst) and +5V went
   down as polygons from the tantalum bank to the SIM800C VBAT pads and the MIC29302 leads, with
   the terminals DECLARED (`polygon_terminals`) because the pad-area rule saw 1.28 mm² VBAT pads
   and would have left the one 60 mil net to the router (spec §22.1). Two export traps: a
   polygon handed over as a PLANE marks every pin of the net connected, so the thin branches
   were never routed — "0 unrouted" with +5V 9 / +4V0 4 open (obs 49); export it as protected
   WIRING of the net instead. And a same-net via beside its pad is a violation to the router
   even where DRC allows it (E10.3): export via arrays as keep-out discs. EasyEDA:
   `coppergen.py` (pours / fills / via arrays; §5 and the 2026-08-21 addendum's fill traps),
   `dsngen.py` injecting `(wiring … (type protect))` + keepout circles for the headless flow.
4. **Critical nets hand-routed and LOCKED before the first router pass.** The comms list, each
   entry carrying its reason in `netclasses.json` `hand_route_first`: GSM_ANT, GSM_ANT_FEED
   (50 Ω — width IS the impedance), +4V0, +5V (the burst loop, drawn as polygon), VREG_LX (loop
   area, zero vias), +1V1 (carries VREG_FB from COUT's output, never under LX), VREG_AVDD
   (CFILT's own GND path), XIN / XOUT / XTAL_X2 (one layer, zero vias), CAN_TERM_MID (a proper
   TEE at the midpoint), VSENSE_4V0 (high-Z tap kept off the burst copper). As drawn: crystal
   5.7 / 6.7 / 2.9 mm with zero vias, LX 4.8 mm, the +1V1 COUT leg 2.5 mm at 0.41 mm, the GSM
   feed 16.1 mm at 0.3556 mm keeping the 12 mil RF clearance from every foreign pad (spec
   §22.1). The failure: the DSN exporter put `hand_route_first` on its ignore list
   unconditionally, so the "critical" and "power" passes exported ZERO routable nets and the
   router reported "0 unrouted" for three runs while all of them stayed open (obs 48). **A pass
   that routes 0 nets and reports success is a broken pass** — the importer prints "N segments
   on M nets" and a zero fails the step. EasyEDA: `tracegen.py` + `plancheck.py` /
   `routecheck.py`, then `netrules.py --install` writes the list into `ignoreNets` and takes the
   checkpoint (§2.1).
5. **Then the classes, widest first**, each pass keeping the previous one's copper. The width a
   router uses is the class DEFAULT; it necks only at a pad. 24 mil on +3V3 / +1V1 could not
   thread the QFN decap ring — +3V3 18 open on three runs — until the tier went to 16 mil with
   the IR budget restated in the class note (spec §22.3; numbers in `pcb-design-rules.md` §7).
   EasyEDA: `netrules.py --install --apply` writes the tiers and the router's own config; the
   user runs the dialog per §0.2, one class selected at a time.
6. **What is left is the owner's hand work, named per net — never a count.** Comms after run 5:
   24 open — +3V3 ×4 at the QFN ring (the pins 11/20/54 side), GND ×3 (U1.47 PGND wants a stub
   into the exposed pad; U6.3; R15.2 — no via spot within 2 mm), QSPI_SCLK / SD2 / SD3 (inner-
   ring pins the fan-out refused), ten one-leg signals at the RP2350 escape, and USB_CC1 /
   USB_DM / +5V / +1V1 in the USB-C corner (spec §22.2). Two routers and a grid finisher all
   stopped on the same set: they ARE the escape, and the escape wants a human on the layer view.
   The 27 `track_dangling` warnings are the stubs of those legs, not defects.

Before the first run, stage D checks the three numbers that decided whether this board could
route at all (obs 52): tightest pitch vs class clearance, finest pad vs board-minimum width,
densest ring vs the DEFAULT width of every rail that crosses it.
