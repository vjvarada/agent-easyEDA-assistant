# Fabrication release and the JLCPCB order

Read this when a board has passed stage G and is about to become files someone will order, and again
before the owner fills in the JLCPCB form. Everything here was learned on stratos2-comms-v2
(releases A2 → A3 → A4 → A4.1, 2026-10-05..09), where the board was right and the paperwork
around it was where the defects kept appearing: a library-device name in the CPL, a power-cap
rule written as an inequality on a register byte, an order form defaulting to a stackup that
makes the 50 Ω line 34 Ω, and an LED that cannot take a normal bake.

**The agent never places the order.** `placePcbOrder` / `placeSmtComponentsOrder` spend money and
need the owner's explicit confirmation per order. The agent's job ends at: release folder
verified, ORDER-SPEC written, the form's settings checked against it field by field.

## 1. What a release IS

A release is a folder in the product repo, `hardware/fab/<board>/export-YYYY-MM-DD-HHMMSS/`
(or `export-<date>-<rev>/` for a paperwork-only revision), holding:

| file | from |
|---|---|
| `Gerber_*.zip` | `mfgexport.py` (Gerber + Excellon) |
| `<board>_bom.csv` | `mfgexport.py` |
| `<board>_cpl.csv` | `mfgexport.py` with its guarded corrections (§3) |
| `README.md` | written by hand from `fabrelease.py manifest` + the gate results |

The README states, in this order: what the release is and what it supersedes; the SHA-256 of all
three files (`fabrelease.py manifest DIR` prints the table); what changed against its predecessor,
**measured on the files** (`fabrelease.py compare OLD NEW`, which runs `gbrdiff`); the gates run on
the saved board (after Rebuild All, save, close, reopen) with their results; the order-form
choices in summary (the full table lives in `ORDER-SPEC.md`); not-fitted parts; bring-up notes.

**A released folder is immutable once anyone has reviewed or ordered from it.** A fix — even one
cell of a CSV — is a NEW folder, and the old README gets a one-line banner under its title and is
otherwise left as released:

```bash
python .claude/scripts/fabrelease.py supersede <old dir> <new dir> --reason "A4.1 corrects U12's CPL Device cell."
```

Why: the independent reviewer of stratos2-comms-v2 asked that A4 not be "silently replaced", and
the reason generalises — the only way to answer "which files did we order / review?" later is a
hash in a README nobody edited. Editing a released README also loses the record of what the
earlier statement was (A4's "PATABLE ≤ 0x54" line had to be superseded, not corrected, for the
response to the reviewer to make sense).

A paperwork-only revision is legitimate: A4.1 copied A4's Gerber zip and BOM byte-for-byte and
changed two bytes of the CPL. `fabrelease.py compare` proves exactly that; say so in the README.

## 2. Before anyone orders: four checks on the FILES

| check | command | why it exists |
|---|---|---|
| the live board is still the release | `mfgexport.py --out <scratch> --no-archive` then `gbrdiff.py <release zip> <scratch zip>` | an EasyEDA hang moved C98 10 mil and a via off its pad, invisible to edacheck (observation 94). A primitive "-1 +1" on a pour is re-serialisation; `gbrdiff` measures the copper XOR and says COPPER IDENTICAL when it is 0 |
| the files pass fab DFM | `fabdfm.py <zip> <bom> <cpl> [<copper.json>]` | DRC judges the document; the fab receives the Gerbers. Drill sizes and via count (they set the order form's "min via" field), min trace, distinct-piece gaps, copper to edge, rings, silk strokes < 6 mil |
| the package is internally consistent | `fabrelease.py check DIR [--forbid TEXT]` | BOM ↔ CPL designators, LCSC code on every line, CPL Device vs BOM part, zip CRC; `--forbid` proves a corrected string is gone |
| which parts need baking | `mslcheck.py --bom <bom> --datasheets <board>/datasheets` | §6 |

Order from the committed release folder, never from a fresh export: a fresh export does not carry
the paperwork corrections (§3) unless the same flags are passed again.

## 3. Export-time corrections (in the CSV, never in-app)

`mfgexport.py` corrects two known export defects, both GUARDED (`RAW=NEW` / `OLD=NEW`: it aborts if
the exported value is not the one you validated, so a moved part or renamed device re-opens the
question instead of being silently "corrected"):

- `--rot DES:RAW=NEW` — EAGLE-imported IC footprints export the CPL Rotation off by a fixed
  per-footprint delta (knowledge/eagle-migration.md §5).
- `--cpl-device DES:OLD=NEW` — the CPL **Device** column is the name of the *library device* the
  part was drawn from, not the part bought. U12 on stratos2-comms-v2 was drawn from a project-local
  device named `B39871B4316P810` (same footprint as the B4377) while its Manufacturer Part, Comment,
  supplier part and BOM row all said B4377 / C5446802. Every export now compares Device against the
  BOM's Manufacturer Part (ignoring EasyEDA's `_C<lcsc>` suffix) and prints the exact flag to pass.

Why not fix the source: renaming the library device is a shared/project-library edit (owner-gated by
plan-guard), and re-syncing a device can re-sync its footprint — U12's pads had been resized to the
vendor land by a footprint source write. That trades a column the assembler does not use for
identification (JLC identifies by the BOM LCSC code and places from Designator, Mid X/Y, Layer,
Rotation) against copper. Record the deviation in the release README with the check that proves it
(`grep <old name> *_cpl.csv` returns nothing).

## 4. ORDER-SPEC.md — one per board, every choice with its reason

`hardware/fab/<board>/ORDER-SPEC.md` applies to every order of that board whatever the export folder.
Each row is `field | choose | why`, so a later order does not "simplify" a choice away. It names the
release folder to upload from and carries the paste-ready remarks. Template rows that recur:

- **Stackup / impedance**: the named stackup (e.g. JLC04161H-7628), the controlled structure
  (trace/gap/reference layer), tolerance, test report, and "do not modify RF copper; out of
  45–55 Ω → hold and ask". A default stackup changed a 47–49 Ω CPWG to ~34 Ω on paper.
- **Via covering** decided by the board, not by price: a via inside a pad's mask opening cannot
  be tented — Epoxy Filled & Capped (observation 88).
- **Surface finish**: ENIG for 0.4–0.5 mm-pitch QFNs, small SAW pads, RF copper.
- **Stencil thickness** from the IPC-7525 area ratio of the smallest apertures (0.10 mm gave
  0.81–0.83 where 0.12 mm gave 0.68–0.69 against the 0.66 limit).
- **Assembly**: placement-preview check list with each part's pin-1 coordinate; remarks (do not trim
  stacking-header leads, polarity dots, no V-cut on an edge a connector overhangs); low-stock parts
  (§7); not-fitted list; fiducials.

## 5. The JLCPCB form, field by field (checked against the owner's screenshots 2026-10-09)

The form's defaults are wrong for a controlled-impedance, via-in-pad board in **five** places.
Check every screenshot the owner sends against ORDER-SPEC, and ask for the pages not yet seen.

**PCB page**

| field | default | set | note |
|---|---|---|---|
| Layers / size / thickness | auto from Gerber | check: layers, mm, **1.6 mm** | the impedance stackup is a thickness-specific build |
| PCB colour | Green | **Green** for ≤ 0.4 mm pitch | finest mask dam (0.10 mm vs 0.13 mm) |
| Material | FR4 TG135 | whatever JLC forces | 0.2 mm vias auto-select **FR4 TG155** + 4-wire Kelvin test: accept |
| Surface finish | HASL | **ENIG** (1 U" gold is fine) | |
| Outer / inner copper | 1 / 0.5 oz | per ORDER-SPEC | |
| **Specify Stackup** | **No** | **Yes → the named stackup** | "No" = JLC picks, and the RF line impedance is whatever results |
| **Impedance Control** | **No requirement** | **±10 %** | without it no control and no report; then paste the impedance remark |
| **Via Covering** | **Plugged** | **Epoxy Filled & Capped** | forces Via Plating Method = Horizontal Electroless Copper Plating: accept |
| **Min via hole/diameter** | **0.3/(0.4/0.45)** | the option that covers the smallest via in `fabdfm` (0.20 mm drill / 0.41 mm pad → **0.2/(0.3/0.35)**) | a larger option than the board's vias gets the files flagged |
| **Confirm Production File** | **No** | **Yes** | check the CAM file shows the stackup and the filled vias before production |
| Outline tolerance, mark, gold fingers, castellation, press-fit, edge plating, blind slots, UL, backdrill | regular / No | leave unless the design needs them | |

**PCBA page**

| field | set | note |
|---|---|---|
| PCBA type | Standard | Economic does not take these options |
| Side | Top (per CPL) | |
| Edge rails / fiducials | Added by JLCPCB is fine, **but say which edges** | on a SQUARE board "the shorter sides" is undefined; an edge a connector body overhangs (J4 USB-C, 0.36 mm) must get no rail / V-cut — put "rails on E/W only" in the remark |
| **Confirm Parts Placement** | **Yes** | the owner reviews JLC's placement before soldering: the preview check list in ORDER-SPEC (symmetric footprints, polarity dots, pin-1 marks too thin to print) |
| Parts selection | By Customer | BOM carries every LCSC code |

**Advanced options**

| field | set | note |
|---|---|---|
| **Bake Components** | **Yes when `mslcheck` lists MSL ≥ 4** | its remark names the part AND its datasheet's bake limit (§6) |
| Board cleaning | No when any part forbids solvent/ultrasonic cleaning (WS2812B does) | |
| Conformal coating | No on RF boards | detunes the matching, fills the u.FL |
| Solder paste | High temp (SAC305) | |
| Depanel / photo confirmation / function test | owner's choice | |
| **Assembly remark** | **Yes — and paste it** | defaults to No: without it none of ORDER-SPEC's remarks reach JLC |

## 6. Moisture sensitivity and baking

`mslcheck.py` reads each BOM part's MSL from its own datasheet (dsdb database: `sources.json`,
`*.md`, else `pdf/*.pdf`) and prints the evidence sentence, the J-STD-020 floor life, and any bake
temperature/time the datasheet states. MSL ≥ 4 → bake; 2a/3 → the assembler's normal dry-pack
handling; UNKNOWN is a gap to check by hand, not a pass.

The bake remark must carry **the part's own limit**, not "bake": WS2812B is MSL 5a (24 h floor life)
and Worldsemi specifies 70–75 °C for ≥ 12 h — a standard 125 °C IC bake damages its plastic package.
Remark used on stratos2-comms-v2:

> Bake D6 only (WS2812B-B/T, LCSC C2761795), MSL 5a. Low-temperature bake per the Worldsemi
> datasheet: 70–75 °C for at least 12 hours, then reflow within 24 hours of removal from dry storage.
> Do not bake above 75 °C. Other parts: standard JLC MSL handling.

## 7. A part JLC barely stocks

`jlcsearch.py "<kw>" "<kw>" --filter "<regex>"` searches JLC's live catalogue (stock, Basic/Extended,
price) across many keywords. Two questions, in order:

1. **Is there an equivalent in stock?** A candidate from a description match is only a candidate:
   check passband / value, package, pinout in its datasheet. On stratos2-comms-v2 nothing in stock
   covered 865–868 MHz — the stocked SAWs were 869 MHz / 2 MHz wide or a 600 kHz passband — and
   every in-band alternative needed a new footprint. Substituting would have been a redesign.
2. **Otherwise source the same part**: Global Sourcing pre-order, or consign. Order for the build
   quantity **plus attrition** (5 in stock does not cover 5 boards); 15–20 for a 3–5 board run of a
   small extended part.

## 8. Handing the release to a reviewer

Push the commit, then give links pinned to the commit hash
(`.../blob/<sha>/path`), not to `main`: the reviewer's next message will cite a file, and a link that
moves with `main` makes that citation ambiguous. Review and response practice:
knowledge/design-review-and-response.md.
