---
name: pcb-part-swap
description: Change a component on a live EasyEDA Pro board without losing a single net. Covers Device Standardisation (same LCSC code, vendor's curated symbol + footprint), true substitution for a different part, rebuilding a big IC's schematic I/O when the official symbol is regrouped by function, repairing the short circuit caused by dragging a symbol that has stub wiring, and proving the result against evidence recorded before the change. Use when swapping a connector or IC for a JLCPCB-available equivalent, when an imported footprint is wrong, when a dragged symbol has tangled its wires, or whenever the user says "replace this part" / "clean up this schematic" / "are you sure the nets are still right".
---

# Changing a part without losing a net

Everything here was learned by getting it wrong on a real board first. The
failures are named, because each one looked like success at the time.

---

## 1. Decide which job this is — the cheap one is usually right

| | **Standardise** | **Substitute** | **Leave alone** |
|---|---|---|---|
| LCSC code | **same** | different | — |
| what changes | symbol + footprint → vendor's curated ones | the part itself | nothing |
| tool | `standardize.py`, `stdswap.py` | `partswap.py` | — |
| use when | board was imported (EAGLE, Ultra Librarian) | you want cheaper / Basic / in-stock | the incumbent is fine |

On an imported board most "this footprint looks wrong" problems are a
**library-quality** issue, not a sourcing one. Measured here: standardising the
tact switches moved pads **2 mil**; substituting a cheaper Basic switch would
have moved them **0.43 mm** and needed the traces redone.

**Always preflight before promising anything:**

```bash
python standardize.py survey             # which parts are on non-native footprints (cached)
python standardize.py preflight U1       # pad shift, pad-count change, wires that will dangle
```

`preflight` is what separates a drop-in from a rebuild. It reports the worst pad
displacement, whether the pad **count** changes (which silently drops
connections — `M1` on this board goes 9 pads → 5), and how many wired pins the
new symbol would leave dangling.

Judge the footprint on **geometry, not name**. The RP2040's official pads are
0.851 × 0.201 mm against the import's 0.709 × 0.178 — but the *inner edge moves
0.0018 mm* and the pad simply grows a longer toe outward. Every fanout trace
still lands. A 0.073 mm centre shift sounds alarming and was harmless; check
which edge moved.

---

## 2. Runbooks

Set `PARTSWAP_DIR` once; all tools read `docs.json` from it for the schematic
and PCB uuids (`partswap.py docs`, run once per document).

### A. Small part, symbol barely changes

```bash
python standardize.py snapshot                 # BEFORE -- the only record of what DS blanks
#   ... Tools -> Device Standardization in EasyEDA ...
python standardize.py repair --wires --apply
```

Device Standardisation reliably breaks exactly three things, and `repair` fixes
all three: **designator blanked** to `SW?`/`R?` on *both* documents, **schematic
`uniqueId` blanked** (so the documents unpair), and **wires dangling** where the
new symbol is a different width. It does *not* break PCB uniqueId, PCB pad nets,
or pad attachment.

`repair` matches the schematic **by position**, so it misses a part whose symbol
moved (a new symbol can sit 15 units off the old origin). It also needs a
snapshot taken beforehand. When either is untrue — and always when the user
replaced the device **by hand** — use `reid.py` instead:

```bash
python reid.py            # report
python reid.py --apply    # designator + uniqueId back from the PCB side
```

It needs no snapshot, because device replacement never touches the PCB: the
footprint still holds the right designator *and* the right uniqueId, so an
unpaired footprint and a blanked symbol carrying the same LCSC code are the two
halves of one part. It refuses whenever that code is not unique on both sides.

**The `?` is not a fallback and the letter is not always right.** Every LCSC
device stores `Designator` as an unnumbered template, and replacement copies it
verbatim instead of carrying the board's designator across. The letter is
whatever the vendor typed — measured on this board:

| LCSC | part | device declares |
|---|---|---|
| C25804 | 10k 0603 | `R?` |
| C148386 | WSD3066DN33 MOSFET | `Q?` |
| C2827693 | USBLC6-2P6 | `D?` |
| **C261937** | **TLC-FSMD050 fuse** | **`U?`** |
| **C5563735** | **MBR0520L Schottky** | **`U?`** |

So a fuse becoming `U?` is the vendor's data, not a lost prefix — never infer
the designator from the new device, and **never run Design → Annotate to fix
it** (it honours the wrong prefix and hands out a number that collides with a
real `U`). `Name` arrives as the literal template `={Manufacturer Part}` for the
same reason; that one is cosmetic.

Run `reid.py` **before Update PCB from Schematic**. While a symbol is unpaired
that sync reads the footprint as deleted and the blanked symbol as a new part.

### B. Big IC — the official symbol is regrouped by function

Small parts survive a rigid move. A large IC does not. The RP2040's EAGLE symbol
was a numeric ladder (left 1–28, right 57–29); the official one groups power
top, GPIO right, QSPI left, GND bottom. **Only 20 of 57 pins stayed on the same
side**, so no translation reconnects anything — all 50 wired pins dangle.

```bash
python iocapture.py U1                   # BEFORE -- the only record of the connections
python stdswap.py  plan  U1              # collisions, duplicate ports, nets lost
python stdswap.py  apply U1
python stdverify.py U1                   # non-zero if anything is wrong
python provenets.py U1                   # the real proof -- see §3
```

`stdswap` replaces the symbol and the footprint (restoring designator /
`uniqueId` / `supplierId`), then gives every connected pin a short outward stub
ending in a **netport**. Connection is by name, so the result is readable rather
than a hairball: 51 ports, 41 nets in, 41 nets out.

Two things it does that are easy to forget by hand:

- **`fit_origin`** — the official symbol was 400 units tall against the old
  one's 280, so keeping the old centre drove it through a row of decoupling
  caps. It spirals outward for a clear origin and refuses to apply into an
  occupied area or where two ports would share a coordinate.
- **orphan sweep** — a label stranded by a degenerate wire never shows up in a
  wire-endpoint scan and would survive *inside* the new symbol.

`FORCE_NET` in `stdswap.py` carries pins the schematic has **lost** but the PCB
still has. Here `{"19": "GND"}` — TESTEN. Every entry needs a datasheet reason;
never guess one. (See `eagle-import-degenerate-wires` in memory: the EAGLE
import had collapsed that wire to zero length, leaving the pin floating in the
schematic while the PCB still had GND. A later *Update PCB from Schematic*
would have bricked the chip.)

### C. After someone drags a symbol — **this shorts nets**

Dragging a symbol with stub-and-port wiring rubber-bands the stubs: they
stretch, merge into single multi-vertex wires, and cross. Crossings that share a
vertex connect. On this board, dragging U1 turned 51 stubs into **6 wires with
522 vertices** and shorted 21 nets together on the right-hand side alone —
including `+3.3V` to `+1.1V`.

```bash
python iorebuild.py U1                   # report
python iorebuild.py U1 --apply           # tear out the tangle, redraw at the new position
```

The pin→net truth comes from the capture on disk, **not** the live sheet — the
live sheet is the thing that is wrong. Any *other* component caught in the
tangle is reconnected from its **PCB pad net**, which schematic damage cannot
reach. Two caught pins on the same net get a direct wire, not two ports (a port
would land on the neighbour's pin).

So: **moving a symbol is a two-step operation.** Move it, then `iorebuild`.

### D. Tidy up

```bash
python importaudit.py                    # defects that only bite on the next sync
python orphanlabels.py --apply           # delete flags/ports that connect to nothing
```

**Run `importaudit.py` before and after every sync on an imported board.** An
imported schematic can disagree with a correct PCB indefinitely, because the
importer wrote the pad nets directly and never had to justify them from the
drawing. *Update PCB from Schematic* then overwrites the good board with the
bad schematic. It has caught, on this project:

* `SUPPLY65` — a GND-BAR symbol that rendered as a ground symbol but was bound
  to no net. C38.2/C39.2 hung off it, and a sync turned their ground into an
  auto-named private net `$2N27`. It was **one blank label among 173**.
* `U1.19` TESTEN — pad had GND, schematic had nothing.
* `M1` / `X1` — ganged pin numbers (`P$5*5`) that match no pad.

Its strongest check is *"pad has a net the schematic pin does not reach"* —
that is the one that predicts damage from the next sync. `auto-named nets on
the PCB` (`$2N…`) is the after-the-fact tell that a label has already gone.

**Do not use "wires with duplicate vertices" as a damage signal.** 88 of 218
wires here have them and the board is fine — EasyEDA repeats a vertex at every
branch point, and a wire drawn by hand in the UI does it too. Only a wire whose
points are *all* identical (zero length) is junk.

A `+3.3V` flag attached to nothing is worse than no symbol — it implies a rail
that isn't there. `orphanlabels` deletes only labels with zero wire vertices and
zero coincident pins.

Do **not** reach for `sch_Document.autoRouting()` / `autoLayout()` (both BETA).
`autoLayout`'s documented default is "applied to **all** components" and
`autoRouting`'s is "all **unrouted** nets" — on a port-connected sheet there is
almost nothing legitimate to route, and it will happily manufacture the exact
tangle §C exists to repair. The genuine tidy-up tools are in the **Layout** menu:
Align, Distribute, Level. They move things without touching connectivity.

### E. True substitution (different part)

```bash
python partswap.py capture USB
python partswap.py inspect C2765186
python partswap.py plan USB C2765186 --datasheet <url>
python partswap.py apply USB --confirm
#  >>> Design -> Update PCB from Schematic <<<
python partswap.py verify USB
```

**Map by pin FUNCTION, never by pad number or position.** The same Type-C
receptacle is pads `1..12` in one library and `A1B12`/`A6`/`B7` in another;
number-based mapping silently crosses D+ and D−, and a plain netlist diff still
reports "no nets lost". This is also how we caught the old USB symbol having
CC1↔SBU2 transposed.

`apply` refuses unless every gate passes (`--force` overrides, consciously):
no net may vanish; `D+`/`D-`, `VBUS`/`GND`, `CC1`/`CC2` may not share a net; a
single-pin function may not split across nets; zero function mismatches in the
schematic alignment; every symbol pin must match a real footprint pad; and
`--datasheet` is mandatory so a human has read the real pinout.

---

## 3. Verification doctrine — the part that matters most

Two verification failures happened here, in **opposite directions**, from the
same root cause: trusting a reading without asking whether the reading is sound.

- **False pass.** The first verifier read pad nets straight after writing them —
  echoing its own writes. It reported success while the schematic was broken.
  *The user found it by clicking the board.*
- **False fail.** `provenets.py` got an empty wire list back and reported all 51
  RP2040 nets disconnected — a page of red about a board that was fine. With
  zero wires, every pin trivially "reaches no net".

Hence three rules:

1. **Never verify against your own writes.** Prove against evidence recorded
   *before* the change and not derived from it. `board_snapshot.json`'s PCB pad
   nets are ideal — captured on the pre-swap footprint. Agreement between the
   live schematic and the live PCB proves little once `importChanges()` has
   copied one into the other.
2. **Guard on input plausibility before interpreting.** Empty wires/ports/pins
   on a board known to have hundreds is a *read failure*: round-trip, retry
   once, then **refuse to emit a verdict**.
3. **Declare intended differences up front** (an `INTENDED`/`FORCE_NET` table
   with a reason), so they read as corrections rather than surfacing as
   mismatches.

`provenets.py` implements this — four sources per pin, two of them independent:

```
A  ORIGINAL PCB pad nets    (pre-swap, from the EAGLE import)  INDEPENDENT
B  ORIGINAL schematic nets  (pre-swap capture)                 INDEPENDENT
C  CURRENT schematic        (live, walked from wire geometry + port nets)
D  CURRENT PCB pad nets     (live)
```

A pin is proven when all four agree **and it reaches exactly one net** (which is
what rules out shorts). Final result on U1: 50 proven, 1 corrected, 6 unused —
57 total. Then diff the whole board's pad nets against the snapshot as a
catch-all for collateral damage (it keys on `designator.pad`, so duplicate
designators collapse — say so rather than overclaiming).

**The pad-attachment guard** (in `stdverify.py`) recomputes every pad's expected
position from the library footprint and flags any pad >1 mil out. This is what
catches "one pad moves independently of the component" — the symptom of writing
to pad primitives.

---

## 4. Verified API facts — the traps, with their symptoms

| Call | Reality |
|---|---|
| `pcb_PrimitivePad.modify({net})` | **Never use.** Writes and reads back fine, but leaves the pad half-detached from its footprint — individually draggable in the editor. Connectivity must come from the schematic. |
| `sch_/pcb_PrimitiveComponent.modify()` | No `component`/`symbol`/`footprint` field — a swap is delete + create. `uniqueId` is not a *create* arg but **is** a `modify()` field, and it is the schematic↔PCB link. |
| schematic `modify()` | Pass `supplierId` explicitly or it is silently replaced with `subPartName`. |
| `modify()` on a netflag/netport | Throws *"only allowed when the component type is a device"*. **Labels cannot be moved** — only deleted and recreated. |
| `createNetPort(dir, net, x, y, rot, mirror)` | **Works**, all four rotations; the port's pin always lands exactly on the port coordinate. The only usable label API. It also leaves a real **net-label attribute** on the wire — so the pennant is redundant and can be deleted afterwards with no loss of connectivity (measured: M1 kept all five pad nets). Prefer deleting them; a port means *"leaves this sheet"* and is misleading for a local connection. |
| `createNetFlag(ident, net, ...)` | **Hangs the bridge**, even with `netFlagComponentUuid_*` already populated. First arg is an enum (`'Power'|'Ground'|...`), not the net name. |
| `create()` from a project-library symbol uuid | **Hangs the bridge.** |
| `createNetLabel` | Returns null (permission-gated). |
| `pcb_Document.importChanges()` | **Is** Design → Update PCB from Schematic, works headlessly, returns true — but pad nets **read empty until you round-trip the document**. Do not conclude it no-opped. |
| `importChanges()` — the harder limit | **It only UPDATES pads on components the PCB already has. It never ADDS one.** A footprint made by `pcb_PrimitiveComponent.create()` stayed netless through three calls + a `sch_Document.save()` + round-trips, with pads correctly numbered and uniqueIds matching. Deleting it so the sync would add it fresh added *nothing* (still `true`, 138 → 137 components). **A true substitution cannot be finished headlessly** — do the schematic by API, then have the user run **Design → Update PCB to Schematic** in the UI, and re-seat afterwards. |
| `getAllPinsByPrimitiveId` — pad numbers | The field is **`padNumber`**, not `pinNumber`. `pinNumber` reads `undefined` on *every* part, working ones included, so a check keyed on it reports a fleet-wide failure that isn't real. |
| designators containing `$` | `modify({designator:'U$4'})` is **silently rejected** — no error, and the write is a no-op that leaves the previous value. EAGLE imports are full of `U$1`/`U$4`. Rename to a real designator (`FL1`) on **both** documents; you cannot preserve the original. |
| `sch_PrimitiveWire.create()` | **Fails for everything after a large batch of deletions**, including into empty space with a fresh net. Round-trip the document to restore it. Conversely, `create([px,py, x2,y2], '+NET')` with the **first vertex on a pin** names the net *and the pin follows it* — the reliable way to (re)connect + name a stub. |
| `sch_PrimitiveWire.modify({net})` | **No-op for the `net` field.** Returns a wire object (looks like success), but the wire's `net` reads back **unchanged** — you cannot rename a wire's net this way. Delete the stub and `create()` it with the net arg instead (row above). Verified reconnecting a power input (J1.1) that a rename had stranded on an orphan `$2N…` auto-net back onto `+24V`: a lone `$2N…` net carrying one pad *is* that stranding — the sync then makes the PCB pad match, so re-seat with **Update PCB from Schematic** afterwards. |
| `sch_PrimitiveWire.get()` | Vertices are `.line`, **not `.points`**. Reading the wrong name gives every wire a silent skip, so a connectivity scan reports zero wires touching anything — indistinguishable from real damage. Count what you *read*, not what `getAllPrimitiveId` returned. |
| `getAllPrimitiveId()` | Can transiently return **nothing**. See §3 rule 2. |
| `getAllPinsByPrimitiveId` | Reports pad `hole` **10× too small**; exposes no pad size. Geometry is `pad: [shape, w, h, r]` **in the pad's own frame**, turned into the board frame by `rotation` — conflating the two silently drops every rotated pad from a comparison. Use `pcb_PrimitivePad.get()` for hole/plating. |
| `sch_Net.getAllNets()` | Returns empty; pin `net` fields read `(none)` even when wired. Derive connectivity from wire vertices. |
| `sch_*` vs `pcb_*` | HTTP-500 while the wrong document is active — including confusing errors like *"failed to get all component primitive IDs"*. `ensure_doc()` between phases; note `stdverify` leaves you on the PCB. |
| `sch_Document.save()` / `pcb_Document.save()` | Both work. **Take a checkpoint before any large teardown** — with the preview server running: `POST localhost:3737/api/checkpoint {"note":"pre-swap"}`; one-call rollback via `POST /api/checkpoint/restore {"id":"…"}` (verified `sys_FileManager.setDocumentSource` round-trip; refuses a doc-uuid mismatch). This is the undo the Undo row below cannot give you. |
| Undo | **Per-document, and not the inverse of a swap.** It once reverted only the identity `modify()` — blanking designator and uniqueId — while leaving the delete+create. Always re-measure after an undo. |

---

## 5. What none of this can check

`verify` proves electrical connectivity, not **mechanical fit**. A connector's
opening must line up with the board edge, and old and new footprints put the pad
row at different distances from the body — so aligning the *pads* does not put
the *opening* in the right place. Board outline is not reliably readable via the
API. **Ask the user to eyeball the connector against the board edge** and offer
to apply a delta they give you.

It also does not repair a footprint's pad geometry (that lives in the library),
and it cannot see the canvas — port arrow direction and label crowding need a
human glance.
