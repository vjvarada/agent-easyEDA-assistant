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

## Part 7 — Build order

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
