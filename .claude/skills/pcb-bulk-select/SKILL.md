---
name: pcb-bulk-select
description: >-
  Select or bulk-edit EasyEDA Pro PCB component attributes (designators, part names,
  footprint labels) by regex, key, or layer. Use when the user wants to select many
  PCB objects at once, restyle silkscreen text, shrink/hide reference designators,
  fix silkscreen line width for fab, or asks "can you select all the resistors and
  capacitors" / "change the font for all the Rs and Cs" / "the silkscreen names are
  crowding the board". Works on both EasyEDA Pro v2 and v3 — it auto-detects that
  pcb_PrimitiveAttribute.getAllPrimitiveId() hangs on v2 and falls back to decoding
  the document source.
compatibility: Requires the easyeda-api bridge on localhost:49620 and a PCB document open
---

# Bulk-select and restyle PCB attributes

Every PCB component carries attributes — `Designator`, `Name`, `Footprint`,
`Device`. The visible ones are what gets plotted on silkscreen. There is no way
in the EasyEDA UI to select "every resistor and capacitor designator", so this
does it over the API.

```bash
S=.claude/skills/pcb-bulk-select/scripts

python $S/pcb_attr.py                                  # dry run, all designators
python $S/pcb_attr.py --match '^[RC]\d+$'              # just R/C
python $S/pcb_attr.py --match '^[RC]\d+$' --select     # select them in the editor
python $S/pcb_attr.py --match '^[RC]\d+$' --set fontSize=20 --set lineWidth=6
python $S/pcb_attr.py --key Name --set valueVisible=false   # hide part names

# everything that will print broken at the fab, regardless of designator
python $S/pcb_attr.py --key ALL --where 'lineWidth<6' --select
```

Nothing is written without `--select` or `--set`; the default is a dry run that
prints the match count, the layer breakdown, and the current style histogram.

| Flag | Effect |
|---|---|
| `--key K` | attribute key to filter (`Designator` default, or `ALL`) |
| `--match RX` | regex the attribute **value** must match |
| `--where EXPR` | field test, repeatable: `'lineWidth<6'`, `'fontSize>=45'`, `'layer==4'` |
| `--layer N` | restrict to a layer (3 = top silk, 4 = bottom silk) |
| `--include-hidden` | also match attributes that aren't drawn |
| `--select` | select the matches in the editor |
| `--set K=V` | write a property; repeatable |
| `--no-save` | skip `pcb_Document.save()` after a `--set` |

`--set` batches 25 at a time, re-reads the board afterwards, reports
`VERIFY off-target`, then saves. Values coerce automatically:
`fontSize=20` → number, `valueVisible=false` → boolean, `fontFamily=default` → string.

## Two rules to state when restyling silkscreen

1. **Line width ≥ 6 mil.** JLCPCB's silkscreen minimum is 0.15 mm = 5.9 mil.
   Anything thinner prints broken or gets dropped. EAGLE imports land at 3 mil,
   so this is nearly always wrong after a migration — the script warns about it.
2. **`--match '^[RC]\d+$'` is deliberately anchored.** It hits `R12` / `C7` and
   spares `C_FAN`, `CANBUS`, `BOOT`, `D1`. A loose `^[RC]` would eat connector
   labels the user wants to keep readable.

Sizes are **mil** (`mil = mm × 39.3700787`).

## Selection caveats

`pcb_SelectControl.doSelectPrimitives` is **BETA**. It replaces the selection
(the script calls `clearSelected()` first) and **the selection is dropped the
moment the user clicks the canvas** — so tell them to re-run rather than
assuming it persisted. Confirm with
`pcb_SelectControl.getAllSelectedPrimitives_PrimitiveId()`; the script already
prints selected-vs-expected.

Selecting the **Designator attribute** is what exposes font/height/width in the
properties panel. Selecting the parent *component* does not.

## Why the fallback exists

On **v2.2.47.7**, `pcb_PrimitiveAttribute.getAllPrimitiveId()` never returns —
it eats the bridge's 30 s timeout. Same for `pcb_PrimitiveString`. On **v3**
both work. The script probes the API for `--probe-timeout` seconds (12 by
default) and silently switches to `sys_FileManager.getDocumentSource()` if it
stalls, so the same command works on either version. It prints which route it
took.

`modify()` **works fine on v2** once you hold an ID — only *enumeration* is
broken. That's the whole trick.

### v2 `ATTR` record layout

Positional JSON arrays, one per line. Verified against a real 2.2.47.7 document:

```
["ATTR", id, ?, parentId, layer, x, y, key, value,
         keyVis, valueVis, fontFamily, fontSize, ?, ?, ?, lineWidth, rotation, ...]
    0     1   2     3       4    5  6   7     8
          9      10        11         12    13 14 15    16         17
```

Free-standing silkscreen text is a **separate** `STRING` record, *not* covered
by this script — sweep it too when auditing line widths:

```
["STRING", id, ?, layer, x, y, text, fontFamily, fontSize, ?, ?, ?, lineWidth, rotation, ...]
     0      1  2    3    4  5    6        7          8     9 10 11     12         13
```

Indices 2, 13, 14, 15 are unidentified — never write them. **v3's format is
completely different** (`{header}||{body}|` with named JSON keys), which is why
the fallback is v2-only and v3 goes through the API instead.

## Companion: `pcb_layers.py` — see what actually gets fabricated

After an EAGLE import the canvas lies to you. The importer leaves Document,
Assembly, Mechanical, 3D-shell and ~18 EAGLE custom layers (`tOrigins`,
`tKeepout`, `Measures`, `Reference`, ...) switched **on**, so objects that will
never reach a film are drawn on top of the real board.

```bash
python $S/pcb_layers.py --list        # layer table + primitive counts per layer
python $S/pcb_layers.py --only 3,11   # top silk + outline = exactly what prints
python $S/pcb_layers.py --fab-view    # every manufactured layer, nothing else
python $S/pcb_layers.py --restore     # undo
```

The first visibility change snapshots current state to `.layer_state.json`
(gitignored), so `--restore` always works. `layerStatus`: `0` off, `1` visible,
`2` system.

**Isolating a layer is also the only way to answer "is this text on silk?"** —
footprint-internal graphics are *not* in the PCB document (see below), so no
amount of source parsing will tell you. Hide everything else and look.

## Footprint graphics are NOT in the PCB document

The PCB doc stores only a footprint **uuid reference** per component. Outlines,
pin-1 marks and any text baked into the footprint live in the library. So:

* `getDocumentSource()` on the PCB will **not** show them.
* `pcb_PrimitivePad.modify()` on shape appears to work and then doesn't persist —
  the geometry belongs to the library footprint.
* `lib_Footprint.get(uuid, libraryUuid)` (positional args, *not* an object)
  returns `undefined` on v2; `search()` returns metadata only, no source.
  There is no verified read path for footprint source — use
  `openInEditor(footprintUuid, libraryUuid)` (switches the user's tab, so ask
  first) or `getRenderImage({footprintUuid, libraryUuid})`.

**The `FONT` records are a back door.** The document caches a vector glyph run
per distinct rendered string — *including strings that live inside footprints*.
Dumping `["FONT", <text>, ...]` gives you the complete set of text drawn
anywhere in the document, which is how you find imported junk like `>Name`,
`>Value`, `Default Padstyle: r18_71` or `0.276in/7.01mm` that never appears in
any `ATTR`/`STRING` record. It does **not** tell you the layer.

## Companion: `jlc_find.py` — do NOT trust the jlcpcb-parts MCP for selection

Measured 2026-07-20 against the very database the MCP wraps:

| MCP claim | Reality (same SQLite) |
|---|---|
| `C25744` stock **0** | **1,256,270** |
| `C307331` stock **0** | **9,493,037** |
| 8 of 10 "out of stock" parts | false alarms |
| search `"1k resistor 0402"` | returned 1.18k, 1.2k, 1.3k, 1.96k — **no 1k part** |
| Basic/Extended | reads "Extended" for everything |

Auto-applying its search results would put wrong resistor values on a board with
nothing to catch it. Query the table directly instead:

```bash
python $S/jlc_find.py --value 4.7k --package 0402 --tol 1 --min-stock 200000
python $S/jlc_find.py --value 100nF --package 0402 --extra C0G
python $S/jlc_find.py --code C25543          # identify a known code
```

Value matching is anchored on the description's own value token, so `1k` never
matches `1.2k`. The MCP's `get_component_details` is still fine for
datasheet/pricing of a **known** code — just verify stock here.

**The `basic` column is all zero** (0 of 586,036 rows) — unusable, same bug as
the MCP. Basic-vs-Extended must be confirmed on `jlcpcb.com/partdetail/<code>`;
never quote assembly cost from either source.

## Related

- `knowledge/eagle-import-defects.md` — why migrated boards need this
- `knowledge/ui-automation-workflow.md` — CDP route when even `modify()` is unavailable
- `~/.claude/skills/easyeda-api/references/classes/PCB_SelectControl.md`
