---
name: board-creation
description: >-
  Drive a PCB from idea to fabrication as a co-pilot, through the eight-stage
  build workflow with its state machine, per-stage gates and user handoffs. Use
  for "design a new board", "let's make a PCB for X", "start a new board",
  "what's next on this board", "where are we with this design", "is this board
  ready to fab", "review the board before fabrication", or any time work resumes
  on a half-built board and you need to know which stage it is in. Also use when
  a board reaches a stage boundary — placement done, routing done, about to
  export — because each boundary has gates that must pass and a handoff that
  belongs to the user, not the agent.
---

# Building a board, end to end

This skill is the **executable** half of `knowledge/board-creation-workflow.md`.
That file carries the reasoning and the evidence; this carries the procedure and
the stop points. Read the knowledge file when you need to know *why* — read this
to know *what to do next*.

## Start every session on a board with these two commands

```bash
python .claude/scripts/edacheck.py                              # is the chain alive
python .claude/scripts/boardstate.py status --board <b>         # where are we (offline, instant)
```

`edacheck` matters most for **board identity**: a healthy chain pointed at the
wrong document is the one error that costs another board's work, and nothing
else looks for it. `boardstate status` needs no bridge and answers the question
a new session cannot otherwise answer — *which of the eight stages is this board
actually in, and whose turn is it?*

If the board has no state file yet:

```bash
python .claude/scripts/boardstate.py init --board <b>                 # new board, stage A
python .claude/scripts/boardstate.py init --board <b> --set-stage E   # existing board mid-build
```

## The contract you are working under

```
  AGENT   proposes, measures, gates, and explains
   USER   decides, hand-places, hand-routes the critical, and approves
  AGENT   absorbs what the user did back into the plan AS A RULE
```

**You are a co-pilot, not an autopilot.** This is not modesty about the tooling.
On the board this workflow was learned from, five defects passed *every*
automated gate and were still wrong — a 0.054 mm body clash, four parts at the
right coordinates at the wrong angle, a 90°-rotated IMU whose axis map is
silkscreened and consumed by firmware, a GND pad shorting a heat-spreader Fill,
and passives the user called "randomly placed, no philosophy". A solver reaches
a *legal* state fast and is blind to whatever its score omits.

Three rules follow, and they are not negotiable:

1. **A human lock is a decision, not a hint.** Never re-solve over hand-tuned
   work. `pcbplace` skips locked parts by contract; do not work around it.
2. **When a placement metric and a domain rule disagree, the domain rule wins**
   and the metric becomes a constraint for the next stage.
3. **Absorb into the artifact, never into a chat message.** A directive that
   lives only in conversation is reverted by the next compile. Teach
   `plan.json` / `placement-intent.json` / `netclasses.json` / a knowledge file
   to *produce* the edit, then re-verify.

## Working a stage

```bash
python .claude/scripts/boardstate.py brief   --board <b>   # traps + gates for this stage
#   ... do the work ...
python .claude/scripts/boardstate.py gate    --board <b>   # run the gates
python .claude/scripts/boardstate.py advance --board <b>   # move on (refuses if not ready)
```

**Always `brief` before starting a stage.** Each stage's traps are things that
shipped a wrong board before they were written down; reading them costs seconds
and each one cost hours to learn.

`gate` activates the schematic or PCB document as each gate needs it and puts
the user's tab back afterwards — tab context governs the API (`sch_*` silently
returns `[]` on the PCB tab), so a gate run that left the wrong document active
would make the *next* tool read the wrong thing.

`advance` refuses in two situations, and both refusals are the point:

- **A blocking gate failed.** Fix it, or accept it knowingly with
  `--force "<reason>"` — the reason is written into `build-state.json` so an
  accepted failure stays visible instead of becoming folklore.
- **The stage has an unrecorded handoff.** Stages B, C, E, G and H each contain
  a decision that belongs to the user. Record it only once they have actually
  done it:

  ```bash
  python .claude/scripts/boardstate.py handoff --board <b> --note "user locked the QFN escapes"
  ```

**Do not record a handoff on the user's behalf to unblock yourself.** The whole
failure mode this workflow exists to prevent is an agent optimising straight
through a decision that was not its to make.

## The eight stages, and what you actually do

| | stage | you | the user |
|---|---|---|---|
| **A** | Schematic v1 | author a coordinate-free `plan.json`, run the compiler chain | — |
| **B** | Placement | solve, floorplan, score, present | **fine-tunes by hand and locks** |
| **C** | Feedback | propose pin moves, **priced in mm** | approves each one |
| **D** | Widths + rules | measure per-net width ceilings, install, verify, **write the routing ladder** (`routeorder.py --write`) | — |
| **E** | Routing | walk the ladder: tier 1 by hand, then **one router pass per tier**, brief the dialog each time, finish leftovers | **hand-routes tier 1 (the dense part's critical nets) first, locks** |
| **F** | Copper | pours → verify fill → stitch → orphan audit | — |
| **G** | Pre-fab review | run every gate, **drive every `dsrules` row class to zero**, re-derive the value rules from the PDFs, triage every finding | accepts or defers each |
| **H** | Silkscreen ×2 → **lock** → ship | designators, then **connector legends**, then the lock pass | places legends, confirms the order |

Two stages are where the time actually goes, and both are commonly skipped:

**Stage C exists because a pin assignment made before placement is a guess.**
Once the parts are down it is a measurable question — so re-open it, and price
every proposal in millimetres. `netmove.py` makes this surgical; `schgen` would
wipe the sheet for a two-character change. **Measure before committing**: a full
MCU remap once bought only 9 % of wirelength and was correctly rejected.

**Pass P (power) runs inside stage E, between tier 1 and tier 2.** Every power
net is a poured region on one inner layer with a locked via at each rail pin --
`power-budget.json` -> `regioncheck` -> `powervias --apply` -> `coppergen --apply`
-> Copper Manager **Rebuild All** -> `planecheck`. Power is never given to the
router. Two things that look like details and are not: regions must not overlap
(pour priority does not work -- an island created after a rail poured nothing),
and the **pad-to-plane hop is part of the power budget** — a 0.3 mm barrel is
about a 20 mil trace (~0.9 A), so a 2 A terminal on one via is a 0.9 A
connection behind a 5 A pad, and nothing else reports it. Size every drop from
the budget (`powervias --budget --top-up`, margin 1.25) and re-measure. A terminal
needing 2+ vias gets a **tab** (`padfield`): full pad width to the pad's EDGE,
45 degree taper outside it, chamfered corners, never wider than the pad and never
laid across another pad. `planecheck` judges all of that on the live board. Rate heating on RMS
and IR drop on the peak.

**Stage E exists because routing resource is not uniform and is consumed
irreversibly.** Mid-route on the reference board, Top was **89 % consumed within
6 mm of the QFN while the board was 74 % free overall** — it was never too
dense, it was *tangled*. The escape ring of the finest-pitch part is the
scarcest resource on the board. Hand-route it first, lock it, then autoroute.

## Things that will bite you, by stage

`boardstate.py brief` prints these per stage. The three that recur most:

- **Before any autoroute — delete every differential-pair declaration.** A
  declared pair is routed by a separate path that does not credit existing
  copper. And the Auto Route *dialog* rewrites the document's router record from
  its own widgets every run, so the handoff is a **briefing, not a config push**.
- **Exclusion and locking are not substitutes.** A lock stops the router
  *deleting* copper; it does not stop it *adding* copper. Do both.
- **Verify writes by read-back, never by return value.** `modify`, `create` and
  `setDocumentSource` all report success and then revert.

## Ending a board

Stage G is mandatory and **a board is not finished when DRC is clean** — DRC
cannot see a datasheet proximity, an incomplete interface, a matched pair that
came apart, or a rail too narrow for its load.

Report every finding with its severity *and* whether it blocks fabrication, and
**read the failures before believing them** — several gates threshold-graze on
correct work, and reporting a graze as a defect is how a review gets ignored.

**Three things stage G is not, and each cost a defect on stratos2-comms:**

1. **It is not a gate run.** `dsrules` prints five row classes and closes only
   one of them by itself. **FIGURE** rows must be *rendered and looked at* (a
   keep-out came back mirrored in Y after two careful text re-readings),
   **MANUAL** rows are worked one by one, **GAP** rows mean the rule database has
   nothing and you must go write the rule.
2. **It is not only about the board.** Every gate compares the board to the
   rules; **nothing compares the rules to the datasheets.** Re-derive every rule
   that sets a value. Two defects were found this way, both in the rule file —
   and one was in a *shared* file, in the permissive direction, so it would have
   made wrong boards pass on **every** project using that part.
3. **It does not end when the gates are green.** It ends when every accepted
   deviation carries a **number**, ranked in two separate columns —
   manufacturing risk and functional risk — and the closing question has been
   asked out loud. Record **rejected** proposals with their numbers too, or the
   next reviewer raises them again.

Also review your OWN fix batch before starting the next one (user directive): an
agent's edits are unreviewed changes like any other, and a write is not evidence
— only a later read that measures the property you actually claimed.

**"Will it work first time?" is an adversarial review of the RELEASED files**
(five parallel areas, each finding re-measured before it drives a change), and an
independent reviewer's findings are answered by saying exactly what is
established — "implemented", "mitigation", "documents corrected", "pending
<bench test>" — never "fixed" for what a bench test owns. Method:
`knowledge/design-review-and-response.md`.

**Shipping is a release, not an export** (`knowledge/fab-release-and-order.md`):

```bash
S=.claude/scripts
python $S/mfgexport.py --name <b> --out <release dir> [--rot ...] [--cpl-device DES:OLD=NEW]
python $S/fabrelease.py manifest <release dir>          # hash table for the README
python $S/fabrelease.py compare  <previous> <release dir>   # what changed, measured
python $S/fabrelease.py check    <release dir>          # BOM<->CPL, LCSC, CPL Device vs part
python $S/fabdfm.py <zip> <bom> <cpl>                   # DFM on the files the fab receives
python $S/mslcheck.py --bom <bom> --datasheets <board>/datasheets   # the bake remark
python $S/gbrdiff.py <release zip> <fresh scratch zip>  # before upload / after any hang
```

A released folder is immutable once reviewed or ordered — a fix is a new folder
and `fabrelease.py supersede` banners the old one. Then check the owner's JLC
form screenshots against `ORDER-SPEC.md` field by field: stackup, impedance
control, via covering, min via size and confirm-production-file all default
wrong for an RF / via-in-pad board, and Confirm Parts Placement and the Assembly
remark both default to No.

Then stop. `placePcbOrder()` and `placeSmtComponentsOrder()` **spend real money
and need explicit per-order confirmation every time**, even if the user
pre-approved the surrounding automation.

## Where the detail lives

| need | read |
|---|---|
| why any of this is true | `knowledge/board-creation-workflow.md` |
| the human/agent loop, pre-autoroute briefing, 10-stage layout machine | `knowledge/pcb-layout-methodology.md` |
| the placement run order | `knowledge/pcb-placement-pipeline.md` (Part 8) |
| drawing the schematic | skill `schematic-generation` |
| a rule's exact numbers and which gate enforces it | `rules.py can termination`, `rules.py --manual` |

## KiCad boards (branch `kicad`) -- same eight stages, files-first tools

A board whose directory holds `<b>.kicad_pcb` / `<b>.kicad_sch` is a KiCad board. `boardstate.py`
selects the KiCad stage table (`boardstate_kicad.py`) automatically: same ids, owners and handoffs,
but every chain writes files and every gate is offline (`kicad-cli` judges; no bridge, no live
document). Start each session with:

```bash
python .claude/scripts/kicadcheck.py --board <b>        # the edacheck of the fork: env, libs, caches, sync, parity
python .claude/scripts/boardstate.py status --board <b>
```

The chains, stage by stage (all under `.claude/scripts/`):

| Stage | KiCad chain |
|---|---|
| A schematic | `kicadlib --from-plan fetch/metrics/tables` -> `AGENT_CACHE_DIR=cache-kicad schlayout plan.json -o ir.json` -> `schgen_k` (netlist == plan, ERC 0; refuses over un-absorbed edits) |
| B placement | `pcbgen_k --layers N` -> `outlinegen_k` -> `pcbplan_k --write` -> USER places + locks the fixed parts (connectors, mounting) -> **reference-first, three steps** (`knowledge/pcb-placement-pipeline.md` §8.6, the user's method): (1) GATHER `boards/<b>/block-references.md` + `block-templates.json` (vendor figure per block read by eye from a rendered page, a real board with the same part measured with `kicadsnap`); (2) STAGE `stageblocks_k --board <b>` (every block a rigid group OUTSIDE the outline on a lab copy, `overlapfix_k` after the write, render `--blocks`) and the USER judges the gallery; (3a) ANCHORED `anchorplace_k --board <b>`: only the blocks on the USER's fixed parts, their satellites composed round those anchors from the human reference (nothing else moves onto the board until the user says which block next); (3b) PLACE the rest as directed: `floorplan.json` + `placeloop_k` (bounded, one scorecard per iteration) or by hand -- `autolayout_k --place-only --apply` runs rip-up, pcblayout, pcbcompose, pcbplace_k, **overlapfix_k**, placescore/routability/placereview; F.CrtYd is the courtyard, so the gate agrees with KiCad DRC) -> USER fine-tunes -> `learnplace`. Every step notes the hub (`livehub`). |
| C feedback | `kicadrun pinswap.py` -> edit `plan.json` -> `schgen_k` -> `pcbupdate_k --apply` (never re-places) -> `ripup_k --nets <changed>` |
| D widths | `netclasses.json` -> `netrules_k --apply` -> `--verify` |
| E routing | `autolayout_k --board <b> --route-only --apply` = `powerpoly_k` (power/thermal polygons per high-current net) + `coppergen_k --gnd-pours` -> Freerouting class by class, widest first, first class imported LOCKED, polygon/plane nets as obstacles -> polygon nets the fill missed -> `gridroute` for trapped pins -> stitch, silk, DRC -> `route-score.json` + `route-feedback.json`. `--candidates N` routes N placements and keeps the best. Only the leftovers it reports are hand work (`tracegen_k --lock`, `kicadroute`). |
| F copper | `coppergen_k --gnd-pours --apply --refill` (+ plan JSON) -> `stitchvias_k --apply` |
| G review | every gate (`boardstate gate --stage G`) + `fpvalidate_k`, `bomcheck_k`, the reviewer's sweep |
| H silk + ship | `silkname_k --apply` -> legends by hand -> `mfgexport_k` (DRC-gated Gerber/BOM/CPL) |

Co-editing: `schwatch_k --board <b> status|once|watch` detects eeschema saves; `schsync_k changes`
classifies them (plan / solver / derived); `schlayout --absorb boards/<b>/live.json` folds them
into the plan (verified exact 47/47 on n600); `schwatch_k rebaseline` clears the banner.
Every coordinate contract is in `knowledge/kicad-semantics.md` (E1-E9) -- read it before touching
rotation, mirror, clearance or zone semantics.

Regression for the engine itself: `placetest.py` (fixture n600, baseline in `.claude/scripts/fixtures/`).
Pin moves after placement (stage C) are one command on KiCad: `netmove_k --board <b> --move "NET:U1.9->U1.25" --apply`
(plan -> IR -> sheet -> board -> ripup, guarded). A glanceable status page: `kicadstatus.py --board <b>`
-> `.tmp/<b>-status.html` (Simple Browser); there is no preview server for KiCad boards -- pcbnew and
eeschema are the human's view and git is the checkpoint.
