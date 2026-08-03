---
name: datasheet-layout
description: >-
  Mine IC datasheets (PDFs) for layout, thermal, pad and routing guidance and
  recreate it as real copper on the live PCB — pours, thermal-via arrays,
  placement clusters, deliberate traces, diff pairs. Use when designing around
  a specific IC ("how should the TMC2209 be laid out?"), when a datasheet has a
  layout-example figure to reproduce, when adding heat-sinking/thermal vias, or
  for any "read the datasheet and do what it says" task.
---

# Datasheet-driven layout

The best placement/routing/thermal guidance usually lives in the IC's own
datasheet — often as a *figure*. This skill's loop: **fetch → locate → look →
encode → apply → verify**, using four scripts in `.claude/scripts/`.

**Read the right way per artifact — figures by eye, numbers and curves by
extraction.** Full methodology + the verified text-layer traps (detached minus
signs, vanishing micro prefixes, borderless tables):
`knowledge/datasheet-reading.md`. Read it before trusting any number you did
not extract mechanically.

```bash
S=.claude/scripts

# 1. FETCH — datasheet URL comes from the jlcpcb-parts MCP
#    (search_components/get_component_details both return a Datasheet link),
#    or datasheet.py resolves an LCSC code itself via wwwapi.lcsc.com.
python $S/datasheet.py fetch C2150710 --name tmc2209   # or fetch <url> --name x

# 2. LOCATE the layout-relevant pages (ranked by hit density)
python $S/datasheet.py find tmc2209 --layout
python $S/datasheet.py toc tmc2209        # if the PDF has bookmarks

# 3. LOOK at the figures — never reconstruct a diagram from text.
#    `figures` finds each figure's bbox + caption and crops it, so a dense
#    detail fills the image instead of being 1/6th of a page.
python $S/datasheet.py figures tmc2209 --pages 77-79 --render --dpi 300
python $S/datasheet.py render  tmc2209 --page 77-79 --dpi 150   # whole page
# then Read the PNGs in datasheets/renders/ (Read views images natively).
# NOTE (this machine): Read cannot render PDF pages directly (no poppler) —
# the render-to-PNG path above IS the visual path.

# 3b. Do NOT transcribe numbers off those images. Pull them from the text
#     layer, where they are exact:
python $S/datasheet.py tables tmc2209 --pages 65 --grep "thermal|junction"
python $S/datasheet.py curve  tmc2209 --page 76        # digitize a chart

# 4. ENCODE what the figure says as plan JSONs (mm, component-anchored)
#    and 5. APPLY over the bridge (each: dry-run default, --apply mutates,
#    auto-checkpoint via the preview server, restore = one POST):
python $S/coppergen.py plan.json --apply   # pours/fills/vias/thermal arrays
python $S/pcbplace.py plan.json --apply    # move/rotate components (+ --dump)
python $S/tracegen.py plan.json --apply    # deliberate traces for named nets
python $S/netclass.py apply plan.json      # diff pairs + net-rule bindings

# 6. VERIFY visually + electrically
curl -s -X POST localhost:3737/api/refresh
# GET localhost:3737/api/png?zoomComp=U5&net=GND  → Read the PNG
# then pcb_Drc.check / schlint as appropriate
```

## What each plan captures from a datasheet

| Datasheet artifact | Plan | Example (TMC2209 §21, verified live) |
|---|---|---|
| Exposed-pad thermal via figure | coppergen `via_arrays` | 3×3, 1.0 mm pitch, 0.3/0.6 mm, net GND, anchored on the IC |
| "solid GND plane spreading heat" | coppergen `pours` | 8×8 mm GND pour on BOTTOM under the driver |
| "place cap X close to pin Y" | pcbplace `relative_to` offsets | input ceramic 1.8 mm off the VS face |
| Hot-loop / kelvin routing figure | tracegen `traces` | sense-resistor returns, VM feed at SOP width |
| Diff-pair / bus requirements | netclass `diff_pairs` + `net_rules` | CAN_P/CAN_N pair |

Anchored coordinates are in the component's frame (rotation applied,
mirrored + layer-flipped automatically for bottom-side parts), so a plan
written from a datasheet figure is reusable across boards — consider
promoting a proven plan into `knowledge/blocks/` provenance notes.

## Verified traps (cost real debugging time — do not rediscover)

- **Pour/fill polygon sources must be explicitly closed rings**:
  `[x0, y0, "L", x1, y1, ..., x0, y0]` — repeat the start point. An open ring
  makes `pcb_PrimitivePour.create` throw 无法创建覆铜边框 ("cannot create
  pour"). Build with `pcb_MathPolygon.createComplexPolygon`; floats are fine.
- **`createNetClass` / `createEqualLengthNetGroup` silently no-op** on
  desktop V3.2.149 (return undefined, create nothing) — UI-gated like the
  DRC config. `createDifferentialPair` and `overwriteNetRules` DO work.
  netclass.py detects the no-op and prints the Net Class Manager fallback.
- **Net-rule bindings reference NAMED rule items** that must already exist in
  the rule configuration (created in the UI, Design → Design Rule...);
  netclass.py warns when a binding doesn't read back.
- `pcb_PrimitivePour.create` needs `rebuildCopperRegion()` afterward or the
  pour outline exists unfilled. coppergen does this.
- Datasheet PDFs from LCSC download fine with a plain UA; content that does
  not start `%PDF` means a bot-wall page — get the URL from the MCP instead.
- **A unit prefix read off the text layer can be a 1000x lie.** A Symbol-font
  µ is dropped by extraction, leaving `Integral Nonlinearity ( V)` for what is
  really µV (ADS1115 p7, verified). `datasheet.py` warns but deliberately does
  not guess. Confirm any suspicious unit against the rendered page.
- **A minus sign is frequently its own text run**, so an axis reading
  `-60…+60` extracts as `60…60`. Handled inside `curve`; if you ever parse tick
  labels yourself, reattach the orphan glyph or your calibration inverts.
- Rotation sense of anchored plans: verified at rot 0; for a rotated/mirrored
  anchor always eyeball the preview PNG before trusting a large batch.

## Safety

Every mutating script dry-runs by default, refuses to `--apply` without a
checkpoint unless `--no-checkpoint`, and prints the restore path. Restore:
`POST localhost:3737/api/checkpoint/restore {"id":"..."}`. tracegen's `net`
param must match the pads it lands on — a wrong net IS a short; run DRC after.
