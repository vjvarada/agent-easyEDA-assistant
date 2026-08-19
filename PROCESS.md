# What the agent actually does

A walk through every process this repo runs, in the order they happen, with the
gate that guards each one and what that gate cannot see.

`AGENTS.md` explains how the repo is organised; `CLAUDE.md` is the operating
manual with the full tool tables. This file is the narrative in between — read it
to understand the shape of the work before reaching for either.

---

## 0. The shape of it

Three layers, and the separation is load-bearing:

| Layer | What it is | Where |
|---|---|---|
| **Directives** | domain knowledge and task loops the agent reads | `knowledge/`, `.claude/skills/` |
| **Orchestration** | the agent deciding what to do next | the session |
| **Execution** | deterministic scripts that touch the board | `.claude/scripts/` |

Anything that mutates a design is a **script**, never freehand API calls. That is
what makes a run reproducible, reviewable and revertible. The agent's job is to
choose the script, supply its input, and read its output — not to improvise
`eda.*` calls.

The whole thing is **runtime-bound**: the EasyEDA API only exists inside the
running desktop app, reached over a local bridge. There is no headless mode and
no CI path. Every verification below either runs offline against files, or runs
against the live application.

---

## 1. Session start

```
.claude/scripts/bootstrap.mjs      installs deps, starts the preview server on :3737
.claude/scripts/edacheck.py        walks the whole chain, read-only
```

`bootstrap` is idempotent and ~0.2 s when everything is present. It never exits
non-zero — a failed bootstrap reports and gets out of the way rather than blocking
the session.

`edacheck` is the one to run **before any session that will touch a board**. Every
link in the chain fails identically from a script's point of view ("the call
didn't work"), so it walks them in dependency order — bridge → gateway → windows →
active document → **board identity** → watcher → preview → symbol cache → fork
drift — skips whatever is downstream of a break, and prints the fix for the link
that actually broke.

The check that matters most is **board identity**. A healthy chain pointed at the
wrong document is the one error that costs another board's work, and nothing else
in the toolchain looks for it: the watcher will happily report board A "in sync"
while board B is the open sheet. The binding is pinned in tracked
`boards/<board>/board.json` and is *learned*, not derived — which is why it cannot
live in a deletable scratch directory.

---

## 2. Drawing a schematic

The pipeline is **plan → compile → review → generate → verify**, and it is
one-way: `schgen` **wipes the sheet** and redraws it.

```
plan.json                      block-level, coordinate-free — the human-authored source
  ↓  schlayout.py              compile to IR; every x/y from the symbol-metrics cache
ir.json
  ↓  schplan.py                validate BEFORE anything is wiped
  ↓  schcheck.py               offline solver regression, seconds, no bridge
  ↓  schpreview.py             render to SVG; review at :3737/plan?board=<b>
  ↓  schgen.py                 place → designators → wire → verify (destructive)
live sheet
  ↓  schlint.py                netlist verification against expected.json
  ↓  schreview.py              per-block crop + rasterise + score against drafting rules
```

**The plan carries no coordinates.** Blocks, templates and nets go in; geometry
comes out. A move you make by hand in EasyEDA is a *signal to the solver*, not a
coordinate to copy back — which is why absorbing a hand edit changes a `nudge` or
a block origin rather than pasting an x/y.

**Wire connectivity is name-driven.** A wire's `net` parameter is a global label,
so same-named wires merge without touching. Routing is therefore cosmetic — but
geometry still matters, because an endpoint landing on another net's wire, or a
collinear overlap, **merges the nets and destroys the absorbed one**. Crossings
are safe. `schcheck` asserts zero merges on every board in seconds.

### What each gate actually checks

| Gate | Catches | Blind to |
|---|---|---|
| `schplan` | structure, ≥2-pin nets, pins that exist | anything electrical |
| `schcheck` | shorts, marker collisions, unnamed nets, dropped plan flags | whether the circuit is *right* |
| `schlint` | the netlist equals the expected map; geometry lint | whether the expected map is right |
| `schreview` | drafting quality — rail direction, flow, duplicate markers | connectivity |
| `circuitcheck` | **design intent** — is the support circuitry complete? | whether the sheet *is* that design (that is `schlint`'s job) |

`circuitcheck` is the newest of these and the one worth understanding, because of
where it came from. Until 2026-08-13 the first four gates were all there was, and
none of them checked whether a circuit was *complete*: a reference sweep against
the vendor datasheets found an open-drain output with no pull-up anywhere on the
board, mismatched source impedance on ratiometrically-compared ADC channels, a
supply with no ORing element, and an interrupt terminating on its own pull-up.
Every one was found by a human reading a datasheet against a netlist — work that
does not scale and does not repeat itself on the next board.

Those findings became **rules with stable IDs** rather than one-off fixes:
`DRV-OD-PULLUP`, `ADC-RC`, `I2C-PU-PRESENT/-RAIL/-VALUE`, `I2C-ADDR-UNIQUE`,
`CAN-TERM-120`, `CAN-RS-MODE`, `ESD-RF`, `ESD-CONN-GND`, `CLK-XTAL-CAPS` and
~60 more, specified in `knowledge/circuit-support-rules.md` with APPLIES-WHEN
qualifiers and a **myth ledger** — rules deliberately *not* enforced, so the
checker does not fire on correct work.

```
python .claude/scripts/circuitcheck.py --board <b> [--all] [--json]
```

It judges the **design**; `schlint expected.json` proves the sheet *is* that
design. Run both — they answer different questions.

---

## 3. Co-editing: EasyEDA is the source of truth

The generator is one-way, so hand edits made in the app are destroyed by the next
regenerate unless they are absorbed first.

```
schwatch.py status        free, reads local state only — run in ANY session touching a board
schwatch.py once          one-shot re-sync from the live sheet
schwatch.py watch         daemon: polls a content hash, syncs only when it moves and settles
      ↓
live.json + changes.json + live-preview.svg + edits.jsonl
      ↓
schlayout.py --absorb     read the hand-packed sheet back INTO the plan
      ↓ must report       exact: N/N parts reproduce the live sheet
schwatch.py rebaseline    promote live → baseline; the step that clears "N local edits"
```

Two rules keep this honest:

- **Absorb before regenerating.** `schgen` runs `schsync guard` itself and refuses
  to wipe unless `--force`.
- **Never re-baseline a sheet the plan cannot reproduce.** Re-baselining silently
  forgets edits that a later regenerate then reverts, which is why the panel's
  *Absorb into plan* button runs the absorb last and gates on `exact: N/N`.

The watcher costs one bridge call per poll (hashes computed in-app, ~40 bytes on
the wire) and only pays for a full sync when the hash moves *and then holds still*.

---

## 4. Provenance: datasheets and reference circuits

Added 2026-08-12. Answers two questions a reviewer will always ask — *what is this
part* and *where did this circuit come from*.

```
dsdb.py build --board <b>       BOM → resolve → download → markdown → index
refcite.py --board <b>          copy the source PDF beside each figure + record page/revision/sha256
schdatasheet.py --apply         write the vendor URL into each component's Datasheet property
```

**Markdown is the tracked artifact, not the PDF.** ~4 MB that greps and — the
point — *diffs when a vendor changes a spec*, against ~50 MB of PDFs that do not
delta-compress. `pdf/` and `figures/` are gitignored build products, restored
byte-identically from the URL + sha256 in `sources.json`.

**Hashes are not bookkeeping.** Vendors re-issue datasheets under the same URL.
Every citation is against a specific revision, so `verify` printing `CHANGED` means
*re-read that citation*. This board was already bitten once: the WS2812B
series-diode rationale came from an older revision and was wrong for the part
actually fitted.

`reference-circuits/` holds **one folder per block**, named exactly as in
`plan.json`, each with the figure, the PDF it was rendered from, and page +
revision + sha256. Blocks with no vendor circuit get a folder too, stating why —
an empty folder reads as an oversight.

Two claims are kept deliberately separate, because conflating them produced a
wrong verdict once already:

- **differs from the figure** — a literal comparison of two drawings
- **electrically sound** — whether the block is correct

A block can differ from its figure and still be right. On Stratos-2, ten of twelve
do.

---

## 5. PCB

Placement is its own coordinate-free pipeline, mirroring the schematic one:

```
outlinegen.py   board outline + mounting holes, drawn LOCKED
pcblayout.py    block plan → intra-block placement (chains, faces, rotation search)
pcbplace.py     apply — and SKIP anything locked
pcbfloor.py     arrange solved blocks as RIGID bodies (translate + 0/90/180/270)
pcbplace.py     apply again
placescore.py   HARD gates (courtyard, containment, edge, locked) vs COST ranks
```

**The lock contract is the safety rule here.** A locked part is a *human*
placement: `pcbplace` skips it even when a plan asks, so a stale solver output can
never undo hand work. `pcbfloor` pins whole blocks containing a locked part and
treats locked loose parts as keep-outs.

Then routing and manufacture:

```
netclass.py     net classes, diff pairs, per-net rules
tracegen.py     deliberate traces for the nets that need intent (power, kelvin, hot loops)
coppergen.py    pours, fills, thermal-via arrays — component-anchored, rotation-aware
pcb_Drc.check   BETA
mfgexport.py    Gerber + BOM + CPL in one command, auto-archived to outputs/
```

Autoroute the rest; route with intent only what the SOPs say to. **Never rank a
placement by HPWL alone** — net-separation margin is the metric that predicts
DRVs. Verified traps live in the tool table in `CLAUDE.md`: closed-ring polygon
sources, `createNetClass` silently no-opping on V3.2.149, `pcb_PrimitiveArc.create`
returning a valid object then silently reverting, the guarded CPL rotation fix.

Full methodology: `knowledge/pcb-placement-pipeline.md`.

---

## 6. Verification, in the order it runs

1. `schcheck` — offline, seconds, every board. Run after **any** edit to
   schgen/schlayout/schpreview.
2. `circuitcheck` — is the design complete? Run for any schematic review and after
   adding or removing an interface.
3. `schlint` — live netlist vs expected map.
4. `schreview` — is the drawing *good*, not just legal.
5. `refcite --check` — every figure traces to a declared source document.
6. `dsdb verify` — every datasheet still hashes to the recorded revision.
7. `placescore` — placement HARD gates and COST ranks, before routing.
8. `pcb_Drc.check` — fabrication rules.

Gates are only worth having if they fire. Two in this repo were verified to fire
by deliberately disabling the rule they guard; the plan-flag assertion was tested
in both directions — it fires on the real drop and stays silent when the flag is
carried. **A check that fires on the good case teaches people to skip it**, which
is why that matters.

---

## 7. The self-annealing loop

When something breaks:

```
fix it → update the script → re-verify against the live app
       → update the directive (SOP / skill / CLAUDE.md)
       → store the lesson
```

Lessons land in two places by kind:

- **verified live-app facts** → memory files (outside the repo)
- **skill-process gaps** → `skill-observations/log.md`, with the generalisable
  form promoted to `skill-observations/cross-cutting-principles.md`

### The loop, worked through once

The clearest example this repo has is the one that produced `circuitcheck.py`:

1. A reference sweep compared every block against its vendor datasheet and found
   six things — three defects, three worth changing.
2. The **class** of miss was identified: no gate checked design intent.
3. The findings became a **rulebook** (`knowledge/circuit-support-rules.md`) and
   an **enforcer** (`circuitcheck.py`), not six one-off edits.
4. `dnp` — a flag `plan.json` accepted and nothing read — was closed end to end:
   `schlayout` emits it into the IR, `schgen` passes `addIntoBom=false` at create
   and read-back-settles it.
5. The lessons landed in `skill-observations/` and the generalisable forms in the
   principles file.

The finding that started it was a CAN terminator that would have been fabricated
onto a mid-stack bus. It is now rule `CAN-TERM-120`, and it fires on every board.

The principles file is read as a mandatory checklist during any skill creation.
It currently carries seven, ordered by when they bite, each pointing at the
observation it came from:

| | |
|---|---|
| P1 | a negative search result is evidence about the search |
| P2 | localise a failure before designing around it |
| P3 | a locator is not a content identity |
| P4 | evidence must travel with what a reader needs to falsify it |
| P5 | a flag nothing reads is worse than no flag |
| P6 | read the system before extending it |
| P7 | a long-lived process is a snapshot of the code that started it |

---

## 8. Safety gates — non-negotiable

- `placePcbOrder()` / `placeSmtComponentsOrder()` **spend real money**. Explicit
  per-order confirmation, every time, even inside pre-approved automation.
- **Checkpoint before any mutation run** (`POST :3737/api/checkpoint`); restore is
  one call and refuses a document-uuid mismatch without `force:true`.
- Never mutate a shared or public library.
- Never hand-drive `eda.sch_*` for from-scratch drawing — use the pipeline.
- `schgen` refuses to wipe over unabsorbed edits unless `--force`.

---

## 9. Artifact classes

| Location | Class | Rule |
|---|---|---|
| `boards/<b>/` | design source | committed; a junction when the board lives in a product repo |
| `knowledge/`, `.claude/` | source of truth | committed; improvements land here via annealing |
| `outputs/<project>/<dated-run>/` | deliverables | gitignored by default; `git add -f` to version a fab record |
| `.tmp/` | intermediates | deletable at any time, never committed, always regenerable |
| `datasheets/`, `inputs/` | reference cache | gitignored, regenerable by re-fetch |

The rule that matters every session: **deliverables to `outputs/`, intermediates to
`.tmp/`, never the repo root.**

One caveat learned the hard way: "regenerable" is a claim to check per *file*, not
per directory. The moment a scratch directory holds one value that cannot be
recomputed — a learned board binding, say — the whole directory's delete-me-freely
promise is false, and the failure is silent because the deletion succeeds and the
damage surfaces later somewhere else.
