# EAGLE → EasyEDA Pro: import defects found on real boards

Verified on **TD Toolboard V2** (RP2040 CANbus toolhead, 2-layer) migrating
`TD Toolboard V2.brd/.sch` into **EasyEDA Pro v2.2.47.7**. Every item below was
confirmed against the EAGLE source, not inferred from EasyEDA's UI.

Run these checks on **every** EAGLE migration. Two of the three are silent — the
import reports success and the board looks right on screen.

---

## 1. One symbol pin → many pads is dropped (SILENT, safety-critical)

EAGLE `<connect>` may map a single symbol pin to several pads:

```xml
<connect gate="G$1" pin="D"    pad="P$5 P$6 P$7 P$8 P$9"/>
<connect gate="G$1" pin="SHLD" pad="13 14 15 16 18 19 20 21 24 25 ..."/>
```

EasyEDA's device model binds pins to pads **1:1**. Every pad after the first
arrives with **no net**. Copper still routes to it, so the board *looks* fine.

**Found on TD Toolboard V2 — 28 pads across 3 parts:**

| Ref | Part | Pin | Pads | Net lost |
|---|---|---|---|---|
| M1 | WSD3066DN33 | `D` | P$5–P$9 (5) | `HE0_PWR` |
| M1 | WSD3066DN33 | `S` | P$1–P$3 (3) | `GND` |
| USB | USB-C KH-TYPE-C-16P | `SHLD` | 18 pads | `GND` |
| X1 | crystal 3225 | `GND` | P$2, P$4 | `GND` |

M1 is a **heater MOSFET**: all five paralleled drain pads and all three source
pads lost their nets. Fabricated as-is, the heater output has no copper
connection. This survived a previous full migration undetected because that
review verified pad *counts* and never checked net *binding*.

**Detect** — diff live pad→net against the `.brd` `<signal>/<contactref>` list.
**Repair** — `pcb_PrimitivePad.modify(id, {net})`; pad IDs are
`<componentPrimitiveId><padPrimitiveId>` concatenated (a bare local `ie2` will
not resolve). Script: `scratchpad/fix_pad_nets.py`.

**⚠ Not durable.** The schematic cannot express the mapping, so
**Import Changes from Schematic reverts all of it**. Re-run the repair and
re-diff after any schematic sync, until the device pin-map is fixed in the
library (Tools → Device Manager).

**Find every at-risk part before importing:**

```python
# one symbol pin -> multiple pads
re.finditer(r'<connect gate="[^"]*" pin="([^"]+)" pad="([^"]+)"', device_body)
# flag any whose pad attribute splits into more than one token
```

---

## 2. Straight board-outline segments are dropped; arcs survive

EAGLE layer 20 (Dimension) mixes plain wires and curved wires (`curve="-90"`).
On TD Toolboard V2 the import kept **all 6 corner arcs** and dropped **all 6
straight segments** — leaving an open profile that would export gerbers with no
usable board shape.

**Detect — do NOT trust layer-filtered enumeration (see §3).** Pull unfiltered
and bucket client-side, then verify closure by *vertex degree*: every endpoint
must be shared by exactly two segments.

**Repair** — recreate only the missing straights with
`pcb_PrimitiveLine.create('', 11, x1, y1, x2, y2, w)`.

**Two traps:**
- **Honour `curve`.** A curved EAGLE wire drawn as a straight line turns a
  rounded corner into a chamfer. Parse the `curve` attribute; skip those the
  import already brought in as arcs.
- **Check what's already there first.** Arcs may exist while straights don't.

The EAGLE→EasyEDA transform is a pure unit conversion, `mil = mm × 39.3700787`,
no offset and no Y-flip. Validate it against placed component coordinates before
using it — on this board it fit all 138 components to 0.0000 mil.

---

## 3. Layer-filtered enumeration returns 0 (v2.2.47.7)

`getAllPrimitiveId(layer)` returns an empty array **regardless of content**, for
`pcb_PrimitiveLine`, `pcb_PrimitiveArc` and others. The unfiltered call is
correct.

This is actively dangerous: it reports "nothing on this layer", which reads as a
finding. It caused a false "the board has no outline" conclusion here, and
nearly a duplicate outline drawn over existing arcs.

**Always** enumerate unfiltered and filter on `obj.layer` yourself.

---

## 4. Rule configuration imports empty

A freshly imported project has `getCurrentRuleConfigurationName() === ""` — no
rules active — which produces hundreds of spurious violations. On this board a
mis-derived via rule (`viaInnerdiameterMin` set to the *outer* minimum,
0.5 mm vs the correct 0.3 mm) failed all 293 vias.

Select a preset in **Design → Design Rule** before reading any DRC output.
The write APIs (`overwriteCurrentRuleConfiguration`, `saveRuleConfiguration`)
time out in desktop mode — it must be the UI.

---

## 5. Other APIs broken on v2.2.47.7

Route around these; they fail rather than return wrong data, except where noted.

| API | Behaviour |
|---|---|
| `pcb_PrimitiveString` — **every method** | hangs, incl. `modify()` on a known-good ID |
| `pcb_PrimitiveAttribute` — **every method** | hangs, incl. scoped to one `parentPrimitiveId` and `modify()` by ID |
| `pcb_Primitive.getPrimitiveTypeByPrimitiveId` | returns `undefined` for every ID, including primitives created seconds earlier |

**All PCB text is unscriptable on v2.2.47.7.** Silkscreen font/size/line-width
standardisation must be done in the UI. The app stays fully responsive while
these calls hang, so it is these classes specifically, not load.

`pcb_SelectControl.getAllSelectedPrimitives_PrimitiveId()` **does** work and
returns live selection IDs (`<parentId><localId>`) — but there is no working
write path to use them with, so it does not rescue this.
Note `getAllSelectedPrimitives()` (objects) returns `0`; only the ID variant works.
| `getAllPrimitiveId(layer)` | **returns 0 silently** — see §3 |
| `sch_Drc.check()` | returns `false` for all argument combinations |
| `sch_PrimitiveComponent.get()` | `获取器件信息失败` |
| `sch_PrimitivePin.getAllPrimitiveId()` | `TypeError: t.forEach is not a function` |
| `overwriteCurrentRuleConfiguration` | times out, no effect |
| enum globals (`EPCB_LayerId`) | not exposed in the gateway sandbox — declare numerics locally |
| `sys_FileManager.setDocumentSource` | returns `false` **even for the app's own unmodified `getDocumentSource()` output** |

### The document-source route: read-only in practice

`sys_FileManager.getDocumentSource()` **works** and is extremely useful — it returns
the whole PCB as line-delimited compact JSON (~2.6 MB for a 138-part board), which
is the only reliable way to inspect text objects when the primitive APIs hang:

```
["ATTR", id,_,parent, layer, x, y, key, value,_, visible, font, size, lineWidth, ...]
                        4          7    8       10       11    12    13
["STRING", id,_, layer, x, y, text, font, size, lineWidth, ...]
                   3            6     7     8      9
["COMPONENT", id,_, layer, x, y, rotation, {props}]
                      3    4  5     6
```

Serialise with `json.dumps(rec, separators=(",", ":"), ensure_ascii=False)` — the
file uses compact separators and literal non-ASCII (`°C`). Verify a byte-exact
round-trip of every record before attempting any write.

**But `setDocumentSource()` rejects everything**, including a byte-identical
round-trip of the app's own output. Treat the source API as **read-only**:
excellent for diagnosis, useless for editing. All silkscreen text edits on
v2.2.47.7 must go through the UI.

### Write paths that DO work on v2.2.47.7

`pcb_PrimitiveLine.create/delete/modify`, `pcb_PrimitivePad.modify`,
`pcb_PrimitiveComponent.modify`, `pcb_Document.save`.

---

## 6. Accepted-by-design DRC violations (TD Toolboard V2)

EasyEDA has no persistent per-error waiver. The DRC panel's visibility toggle is
**canvas view-state only** — `pcb_Drc.check()` recomputes from geometry and
resets it, so the count never drops. Record acceptances here instead.

| Count | Violation | Why accepted |
|---|---|---|
| 8 | `Board Outline to TH Pad` — USB shield | Layer-46 milling deliberately relieves the ground pad to clear the wider USB-C pad. Verified in the EAGLE package. |
| 8 | `Board Outline to SMD Pad` — USB shield | Same relief. |
| 4 | `Line to Track` — SJ1/SJ3 | `SJ_2S-TRACE` is a normally-**closed** jumper; the "Line" is its own layer-1 shorting trace. |
| 4 | `Line to SMD Pad` — SJ1/SJ3 | Same. |

**24 accepted. Expect DRC to report these permanently.** The ship criterion is
*"24 accepted + N real"*, never zero. Anything beyond these 24 is unreviewed.

To silence them instead, zero the matching cell in Design Rule → Spacing → Safe
Spacing — but note those cells are **global**, so this also disables the check
that catches genuinely off-board copper.
