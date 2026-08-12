---
name: datasheet-database
description: >-
  Build or refresh a board's datasheet database — download every component's
  vendor datasheet, convert them all to markdown, and record source URL + sha256
  per document. Also builds the reference-circuits folder that says which figure
  or table each schematic block was derived from. Use for "download all the
  datasheets for this project", "where did this circuit come from", "make a
  datasheets folder", "convert the datasheets to markdown", "check nothing has
  changed since we designed against it", or before any review that needs the
  primary sources rather than the spec's word for them.
---

# Datasheet database

Two folders per board, built by one command and a read.

```
<hardware>/datasheets/          <- every BOM part's datasheet
    index.md                    tracked  ref -> part -> LCSC -> md -> sha256
    sources.json                tracked  URL + sha256 per document
    <slug>.md                   tracked  the datasheet, as markdown
    pdf/                        IGNORED  vendor originals (~50 MB)
    figures/<slug>/             IGNORED  auto-extracted images (~40 MB)

<hardware>/reference-circuits/  <- which figure each BLOCK came from
    README.md                   index, evidence tiers, defects found
    <block_name>/               ONE FOLDER PER BLOCK, named as in plan.json
        README.md               that block's reference + netlist evidence
        *.png                   its figures, living with it
        <slug>.pdf              the SOURCE datasheet (gitignored copy)
        sources.json            figure -> pdf + page + revision + sha256 + URL
```

**A figure without its source is not evidence.** A rendered page in a folder is
unverifiable on its own — a reviewer cannot tell which datasheet, which revision
or which page it came from, so they cannot check it. Every figure therefore ships
with the PDF it was rendered from, in the same folder, plus a `sources.json`
naming the page and pinning the revision by sha256. Populate and verify with:

```bash
python .claude/scripts/refcite.py --board <name>          # copy PDFs + write sources.json
python .claude/scripts/refcite.py --board <name> --check  # every figure traceable?
```

`--check` fails on a figure with no declared source, so a hand-dropped image
cannot quietly become an uncitable claim. Declare new figures in `refcite.py`'s
`FIGURES` map. Name figures `<slug>-<what-it-is>-p<page>.png` so the filename
carries its own origin.

**One folder per block, named exactly as in `plan.json`.** The 1:1 mapping is the
point — a block added to the plan has an obvious home and a mismatch is greppable.
Give **every** block a folder, including those with no vendor circuit: an empty
folder reads as an oversight, so write a README stating the tier and where the
reasoning actually lives. Figures live *with* their block rather than in a shared
pool, and a figure serving two blocks is **copied into both** — self-contained
beats clever. Keep the top-level README thin: navigation plus defects.

`<hardware>` is resolved automatically: if the board is a junction into a product
repo, the database lands beside `design/` (one per product); otherwise under
`boards/<name>/`. Override with `--out`.

## Build it

```bash
python .claude/scripts/dsdb.py build  --board <name>   # resolve, download, convert, index
python .claude/scripts/dsdb.py verify --board <name>   # re-hash what is on disk
python .claude/scripts/dsdb.py bom    --board <name>   # just list the BOM + target dir
```

`build` is **idempotent** — an existing PDF is not re-downloaded and an existing
`.md` is not re-converted, so re-running after adding parts only does the new work.
Budget ~10 s per datasheet for conversion; a 1300-page MCU datasheet takes ~5 min.

Then add to the product repo's `.gitignore`:

```gitignore
hardware/datasheets/pdf/
hardware/datasheets/figures/
```

## Why markdown is the tracked artifact

PDFs are ~50 MB per board and do not delta-compress — committing them bloats the
repo permanently, and Git LFS trades that for a quota. The converted markdown is
~4 MB, greps (`grep -r "VIH" hardware/datasheets/`), and **diffs when a vendor
changes a spec**. That last property is the whole point: it turns a silent vendor
edit into a reviewable change.

## Why sha256 is not ceremony

Vendors re-issue datasheets under the same URL without renaming the file. Every
citation in `reference-circuits/` is against a specific revision, so `verify`
printing `CHANGED` means **re-read that citation** — it is not a download error.

This has already bitten a real board: the Stratos-2 WS2812B series-diode rationale
came from an older datasheet revision and was wrong for the part actually fitted
(`spec.md` §4.3). The hash is what makes that discoverable instead of latent.

## Resolution: no MCP calls

LCSC code → URL comes from the jlcpcb-parts MCP's **local SQLite mirror** (~2 GB at
`%LOCALAPPDATA%\fastmcp\jlcpcb-mcp\components.sqlite`, `JLCPCB_DB` to override).
Keys are `C4153167`-style; the `datasheet` column holds the URL. A 40-part board
resolves in milliseconds.

If the mirror is absent, run any `jlcpcb-parts` MCP search once to trigger its
download. Do **not** resolve 40 parts with 40 `get_component_details` calls — that
is ~600 tokens each for one field.

`datasheet.py fetch C####` reads the same mirror (it used to resolve via
`wwwapi.lcsc.com`, which no longer exists as a domain — every call failed with a
DNS error; repaired 2026-08-07). Use it for a single part, `dsdb.py` for a board.

Codes the mirror lacks — consigned modules, JLC in-house parts — are listed under
"No datasheet resolved" in `index.md`. Add the URL by hand to `sources.json`;
**`dsdb.py` never overwrites a hand-written entry.** (Stratos-2 needed this for the
Pico 2 module; its JLC test point genuinely has no datasheet.)

## Series datasheets dedupe on CONTENT, not URL

Many codes share one *series* datasheet (an 0402 resistor family, an MLCC range).
Do not assume the URL identifies the document: the mirror stores the
`jlcpcb.com/api/file/downloadByFileSystemAccessId/<id>` form and **that id is
per-LCSC-code even when the PDF is byte-identical**. URL-keyed dedup silently
misses them.

Measured on `n600-fan-controller`: one 7.6 MB Samsung MLCC datasheet arrived under
three slugs and four UNI-ROYAL resistor codes pulled the same file four times —
61 MB and ~4 minutes of wasted conversion. `dsdb.py` now dedupes on sha256 after
download and before conversion (61 MB → 32 MB, 18 documents → 12).

If you ever resolve datasheets by hand, hash before you convert.

## Then build reference-circuits

The datasheet folder answers *what part*. This one answers **what circuit, and from
where** — and it is written by reading, not by restating the spec.

Tag every block with an evidence tier. This is the part that makes the folder
worth having:

| Tier | Meaning |
|---|---|
| **VERIFIED** | primary source read, board netlist checked against it, quoted verbatim |
| **CITED** | spec names a source; datasheet archived but not re-read |
| **DERIVED** | no vendor circuit — the reasoning is the reference |
| **CONTRACT** | fixed by an internal ICD |

DERIVED is not weaker than VERIFIED. It means changing it needs an argument rather
than a datasheet lookup.

Workflow:

1. Read `plan.json` for the **authoritative block list** — that is what "all the
   blocks" means, and it is the folder-name source.
2. Read `spec.md` §4 (or equivalent) for the claimed sources.
3. **Verify by grepping the markdown you just built**, e.g.
   `grep -iE "VIH|3\.7|5\.3" hardware/datasheets/ws2812b.md`. This is why the
   database exists — a claim is confirmed or refuted in one command.
4. **Find the circuit by the document's own headings, not by your keywords.**
   Grep captions first (`typical application|connection diagram|schematic
   diagram`), then — always — list the section headings
   (`grep -nE "^#{1,3} " <slug>.md`) before concluding a datasheet has no
   reference circuit. Vendors name the same thing differently: Raspberry Pi calls
   it *"Powering Pico 2"*, Bosch *"Connection diagram SPI"*, Maxim *"Typical
   Operating Circuit"*. A caption regex reported "none" for the Pico 2 and the
   circuit was there in §5.5.
5. Render the page and **look at it**:
   `python .claude/scripts/datasheet.py render <slug> --page N`, then Read the PNG.
   Never reconstruct a schematic figure from extracted text. The extracted-image
   filename `<slug>.pdf-<page>-<n>.png` gives you the page number for free.
6. Copy the figures a decision cites into **that block's folder**, named for what
   they are (`ublox-UBX-15030289-fig26-active-antenna-biasT-p21.png`). Tracked —
   a cited figure must not depend on a rebuild to exist.
7. Prove topology from the live netlist, not the drawing:
   `GNSS_VBIAS = [C_RFB.1, L_B1.2, L_B2.1]` is evidence; "we followed Figure 26"
   is not. Dump every IC's pin→net map once and compare against each figure.
8. **Validate the result mechanically** — walk every markdown link in every block
   README and assert it resolves, and that no figure is left unreferenced. Cheap,
   and it catches a move that silently orphaned a figure.

Expect this pass to find defects; that is its value, not the folder. On Stratos-2
it found three, including a fab-reaching one — comparing SN65HVD230 Figure 29
("120 Ω at each end only") against the board is what exposed that `dnp` never
reaches the IR. `schcheck.py` now asserts that class of drop automatically.

## Traps

- **A vendor figure often contains more than you want.** Stratos-2's RF front end
  takes only the bias-T out of u-blox Figure 26 — the dual-antenna switch and
  supervision circuit in that figure are deliberately absent. Record what was
  *dropped*, or the next reader files a bug.
- **Cite the revision.** "Figure 26" without `UBX-15030289 R03` is not a citation;
  figure numbers move between revisions.
- **Empty markdown is expected for mechanical drawings.** Connector and holder
  datasheets are image-only, so conversion yields a near-empty `.md`. `index.md`
  marks these ⚠ drawing-only; the content is in `figures/<slug>/`.
- **Don't run `web:build` or anything that empties a watched directory while the
  preview server is live** — unrelated, but the same class of mistake: a build
  product deleted under a running consumer.

## What good output looks like

From the Stratos-2 build (39 codes → 32 documents), each of these was confirmed
verbatim against the primary source, and every one matched the spec:

- SN65HVD230: *"high-speed mode … selected by connecting pin 8 to ground"*; 10 k–100 kΩ = slope control
- WS2812B: `VDD +3.7~+5.3 V`, `VIH 2.7 V` — both absolute, not VDD-relative
- MMC5983MA pin 4: *"Tie to VDDIO for I²C Interface"*; pin 10: *"Connect a 10uF capacitor"*
- ADS1115: *"Analog input voltage to GND: −0.3 to VDD + 0.3 V"*
- BMI088: *"PS = 'GND' selects SPI"*

The reading also surfaced something the spec did **not** have: the BMI088
accelerometer always powers up in I²C mode regardless of PS, and needs a rising
edge on CSB1 to enter SPI. Hardware-correct board, silent sensor without that init
step. Expect the verification pass to find things like this — that is its value,
not the folder itself.
