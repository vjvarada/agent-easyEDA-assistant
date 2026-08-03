# EasyEDA Pro — Programmatic Design Generation: Tooling & API

What can and cannot be automated in EasyEDA Pro (JLCEDA Professional), verified against the local
`~/.claude/skills/easyeda-api/references/` (125 classes) and `prodocs.easyeda.com`. Reference URL
pattern: `https://prodocs.easyeda.com/en/api/reference/pro-api.<class_lowercase>.html`.

## What's automatable vs manual (summary)

| Capability | Status | How |
|---|---|---|
| Schematic components, wires, buses, net labels, net flags/ports | ✅ | `sch_PrimitiveComponent.create()`, `sch_PrimitiveWire.create()`, `sch_PrimitiveBus.create()`, `sch_PrimitiveAttribute.createNetLabel()`, `createNetFlag/createNetPort` |
| PCB footprints, traces, arcs, vias, pads, pours, fills, regions, silkscreen | ✅ | `pcb_PrimitiveComponent/Line/Arc/Via/Pad/Pour/Fill/Region/String.create()` |
| Board outline | ✅ (no dedicated call) | draw `pcb_PrimitiveLine/Arc` on `EPCB_LayerId.BOARD_OUTLINE` |
| Layer stack (count, type, custom, colors) | ✅ | `pcb_Layer.setTheNumberOfCopperLayers()`, `setPcbType()`, `addCustomLayer()`, `modifyLayer()` |
| Net classes, diff pairs, equal-length groups, pad-pair groups | ✅ | `pcb_Drc.createNetClass()`, `createDifferentialPair()`, `createEqualLengthNetGroup()`, `createPadPairGroup()` |
| Design rules (net/region/config) | ✅ | `pcb_Drc.overwriteNetRules()`, `overwriteRegionRules()`, `saveRuleConfiguration()`, `setAsDefaultRuleConfiguration()` |
| DRC check | ✅ BETA | `pcb_Drc.check(strict, userInterface, includeVerboseError)` |
| Native auto-routing | ✅ BETA | `pcb_Document.autoRouting({nets, ignoreNets, cornerStyle, optimization})` |
| Freerouting / external routing | ✅ | export DSN/JSON → route → `importAutoRouteSesFile()`/`importAutoRouteJsonFile()` |
| Schematic auto-layout / auto-wire | ✅ BETA | `sch_Document.autoLayout()`, `sch_Document.autoRouting()` |
| PCB auto-placement (native one call) | ❌ | only `getAutoLayoutJsonFile()` → external placer → `importAutoLayoutJsonFile()`, or place by coordinate |
| Netlist → schematic (one call) | ❌ | script it (search+place+wire); `eext-generate-schematic-from-netlist` does this; `sch_Netlist.setNetlist()` is BETA |
| Component search / LCSC parts | ✅ | `lib_Device.search()`, `searchByProperties()`, `getByLcscIds()` |
| Export Gerber/P&P/BOM/DSN/ODB++/DXF/PDF/STEP/Altium/PADS | ✅ | `pcb_ManufactureData.get*File()` |
| Place JLCPCB order | ✅ | `pcb_ManufactureData.placePcbOrder()`, `placeSmtComponentsOrder()` |
| KiCad export | ✅ (extension) | `eext-format-converter` → `.kicad_sym`/`.kicad_mod` |
| KiCad import | ❌ | community tools only (one-directional) |

**Bottom line:** the API builds schematics and PCBs primitive-by-primitive, sets the full layer
stack + design rules, and can natively auto-route (BETA). Genuine gaps: no one-shot netlist→schematic,
no native PCB auto-placement, no KiCad import, weak in-API stock/manufacturability filtering.

## Creation API by namespace

Namespaces: `SYS_*` (system/UI), `DMT_*` (document tree), `SCH_*` (schematic), `PCB_*` (PCB),
`PNL_*` (panel), `LIB_*` (library). Interfaces `I*`, enums `E*`, types `T*`. Global object: `eda`.

**Document/project (`DMT_*`):**
`dmt_Project.createProject(friendlyName, name?, teamUuid?, folderUuid?)`,
`dmt_Schematic.createSchematic(boardName?)` + `.createSchematicPage(schematicUuid)`,
`dmt_Pcb.createPcb(boardName?)`, `dmt_Board.createBoard(schematicUuid?, pcbUuid?)`,
`dmt_EditorControl.openDocument(uuid)`, `.zoomToAllPrimitives()`,
`dmt_SelectControl.getCurrentDocumentInfo()` (the correct "what's open" call).

**Schematic (`SCH_*`):**
- `sch_PrimitiveComponent.create(component:{libraryUuid,uuid}|ILIB_DeviceItem, x, y, subPartName?, rotation?, mirror?, addIntoBom?, addIntoPcb?)`
- `sch_PrimitiveComponent.createNetFlag(identification:'Power'|'Ground'|'AnalogGround'|'ProtectGround', net, x, y)`, `.createNetPort(direction:'IN'|'OUT'|'BI', net, x, y)`, `.createShortCircuitFlag()`
- `sch_PrimitiveWire.create(line:number[], net?, color?, lineWidth?, lineType?)`, `sch_PrimitiveBus.create(busName, line)`, `sch_PrimitiveAttribute.createNetLabel(x, y, net)`
- Symbol primitives: `sch_PrimitivePin/Arc/Circle/Rectangle/Polygon/Text.create()`
- `sch_Document.autoLayout()` / `autoRouting()` (BETA), `.importChanges()`, `.save()`

**PCB (`PCB_*`)** — every primitive class exposes `create()` returning the created `IPCB_*`:
- `pcb_PrimitiveComponent.create(component, layer, x, y, rotation?, primitiveLock?)` — place footprint
- `pcb_PrimitiveLine.create(net, layer:TPCB_LayersOfLine, startX, startY, endX, endY, lineWidth?, primitiveLock?)` — trace or outline segment
- `pcb_PrimitiveVia.create(net, x, y, holeDiameter, diameter, viaType?, ...)`
- `pcb_PrimitivePad.create(layer, padNumber, x, y, rotation?, pad?, net?, hole?)`
- `pcb_PrimitivePour.create(net, layer:TPCB_LayersOfCopper, complexPolygon, pourFillMethod?, pourName?, pourPriority?)` — copper pour
- `pcb_PrimitiveFill.create()`, `pcb_PrimitiveRegion.create(layer, complexPolygon, ruleType?, regionName?)` (keep-out/rule region), `pcb_PrimitiveString.create(layer, x, y, text, fontFamily, fontSize)` (silkscreen)
- Polygon helpers: `pcb_MathPolygon.createPolygon()`, `.createComplexPolygon()`
- `pcb_Document.autoRouting()` (BETA), `.clearRouting()`, `.importAutoRouteSesFile()`, `.importAutoRouteJsonFile()`, `.importAutoLayoutJsonFile()`, `.startCalculatingRatline()`, `.zoomToBoardOutline()`, `.save()`
- **Board outline:** no `createBoardOutline()` — draw lines/arcs on `EPCB_LayerId.BOARD_OUTLINE`.

**Layers (`PCB_Layer`):** `getAllLayers()`, `addCustomLayer()`, `modifyLayer(layer,{name,type,color,transparency})`,
`setTheNumberOfCopperLayers(n)`, `setPcbType()`, `setLayerVisible/Invisible()`, `lockLayer()`.
Layer identity via `EPCB_LayerId` enum (TOP, BOTTOM, inner, silkscreen, solder/paste mask, BOARD_OUTLINE, RATLINE…) — **always the enum**.

**Nets / rules / DRC (`PCB_Drc`):** `createNetClass(name, nets, color)`, `createDifferentialPair(name, posNet, negNet)`,
`createEqualLengthNetGroup()`, `createPadPairGroup()`, `addNetToNetClass()`; rules
`getNetRules()`/`overwriteNetRules()`, `getRegionRules()`/`overwriteRegionRules()`,
`saveRuleConfiguration()`, `setAsDefaultRuleConfiguration()`; `check()` (BETA).
`PCB_Net` is mostly read-only — you form nets by setting the `net` field on created primitives.

## Component sourcing (LCSC / JLCPCB)

- `lib_Device.getByLcscIds(['C####'])` — fetch a device by LCSC C-number with symbol+footprint bound (single + batch). Cleanest way to pull a **manufacturable** part in.
- `lib_Device.search(key, ...)` / `searchByProperties(properties, ...)` — parametric search of EasyEDA's LCSC-backed library.
- **Prefer JLCPCB Basic parts:** Basic parts are on the P&P feeders → **$0 feeder fee**; Extended parts cost **$3/line** (Economic PCBA) or **$1.50** (Standard). Minimize Extended lines. ([JLCPCB assembly FAQ](https://jlcpcb.com/help/article/pcb-assembly-faqs), [Basic parts](https://jlcpcb.com/parts/basic_parts))
- No rich in-API stock/price/tier fields — join against external data for stock-aware selection (§ community tools).
- Order from API: `pcb_ManufactureData.placePcbOrder()`, `placeSmtComponentsOrder()`.

## Autorouting — four options

1. **Native API (BETA):** `pcb_Document.autoRouting({nets, ignoreNets, cornerStyle:EPCB_AutoRoutingCornerStyle.DEGREE_45, optimization:EPCB_AutoRoutingOptimization.COMPLETION})` → `{routedNets, totalNets}`. No args = all unrouted nets. Directly callable from the gateway. ([guide](https://prodocs.easyeda.com/en/pcb/route-auto-routing/))
2. **Freerouting extension** (`eext-freerouting-intergration`): needs Freerouting v2.2.3+ and EasyEDA Pro V3.2+; headless REST on port 37864. Export DSN/JSON → route → import SES/JSON. **Clears all unlocked traces each run** — lock manual routing first.
3. **Built-in headless router** (`easyeda-pcb-router`): Freerouting-without-GUI over WebSocket on 127.0.0.1:3579 (Java 8) — the backend behind the editor's Auto Router button.
4. **KiRouting** (`eext-kirouting-integration`): Rust A* router bridge on localhost:8765.

DSN export = `pcb_ManufactureData.getDsnFile(fileName)`; SES import = `pcb_Document.importAutoRouteSesFile(file)`.

## `easyeda` GitHub org — extensions useful for generation/automation

**Core / bridge:** `pro-api-sdk` (scaffold), `easyeda-api-skill` (this skill), `eext-run-api-gateway`
(the WS gateway you run), `eext-easyeda-api-agent` (in-editor LLM agent), `eext-extension-demo`
(best CRUD learning template), `@jlceda/pro-api-types` (TS types, ships in pro-api-sdk).

**Design generation/manipulation:** `eext-generate-schematic-from-netlist` (netlist→schematic workflow),
`eext-batch-place-components` (CSV `name,x,y` → place), `eext-generate-silkscreen`, `eext-coil-creator`
(parametric PCB coils), `eext-image-contour-to-pcb` (image→board outline/art), `eext-pcb-heater-trace-generator`,
`eext-pad-fanout`, `eext-diff-pair-assistant`, `eext-balance-copper`, `eext-update-components-attributes`.

**AI library building:** `eext-ai-library-builder` (datasheet PDF→symbol+footprint),
`eext-ai-symbol-builder` (chip image→symbol), `eext-datasheet-helper`, `eext-ai-device-standardization`.

**Simulation:** `eext-simulation-with-ngspice` / `-ltspice` / `-simulide`, `easyeda-simulation-engine`, `circuitjs1-easyeda`.

**BOM/manufacturing:** `eext-interactive-bom`, `eext-interactive-html-bom`, `eext-bom-compare`,
`eext-jlc-order-dfm-checker`, `eext-pcb-price-calculator`.

**Import/export:** `eext-format-converter` (imports Xpedition/Cadstar/Fabmaster/P-CAD/Allegro/gEDA/TinyCAD;
exports KiCad + Xpedition), `eext-export-gencad`, `eext-export-design-archive`, `eext-gerber-viewer`.

**Format specs:** `easyeda-pro-file-format`, `easyeda-pro-netlist-format` (for generating `.enet`/`.json` netlists).

## Community / third-party tools

**EasyEDA/LCSC → KiCad converters** (pull by C-number, no API key; output symbol+footprint+3D):
[`uPesy/easyeda2kicad.py`](https://github.com/uPesy/easyeda2kicad.py) (de-facto standard),
[`TousstNicolas/JLC2KiCad_lib`](https://github.com/TousstNicolas/JLC2KiCad_lib),
[`Bouni/kicad-jlcpcb-tools`](https://github.com/Bouni/kicad-jlcpcb-tools).

**JLCPCB parts data:** [`yaqwsx/jlcparts`](https://github.com/yaqwsx/jlcparts) — the SQLite parts DB (stock/price/attributes) most stock-aware tools build on.

**MCP servers for EasyEDA Pro** (same bridge pattern as the gateway you run):
[`rayfalling/easyeda-mcp`](https://github.com/rayfalling/easyeda-mcp), [`Spectoda/easyeda-mcp`](https://github.com/Spectoda/easyeda-mcp),
`oaslananka/easyeda-mcp-pro`, `cheewee2000/easyeda-mcp`, `VLab-Software/easyeda_mcp` (forks document real bugs:
silent BOM wipes, dead copper to SMD pads, netlist export hangs — treat "autonomous end-to-end" claims skeptically).

**MCP servers for JLCPCB/LCSC part search:** [`Eyalm321/jlcpcb-mcp`](https://github.com/Eyalm321/jlcpcb-mcp)
(npx, ~50 MB, lighter fallback), `peterb154/jlcpcb-search-mcp`, `Averyy/pcbparts-mcp` (JLCPCB+Mouser+DigiKey, HTTP transport / off-machine hosted option).

### JLCPCB parts MCP — wired into this repo (`jlcpcb-parts`)

**Server:** [`peterb154/jlcpcb-search-mcp`](https://github.com/peterb154/jlcpcb-search-mcp) v1.2.1 (FastMCP, stdio, no API key).
Configured in **both** `.mcp.json` (Claude Code) and `.vscode/mcp.json` (Copilot) as `jlcpcb-parts`, launched with
`uvx --from jlcpcb-search-mcp jlcpcb-mcp` (needs Python ≥3.12 + `uv`; both present). Repo-scoped → prompts for approval on next session start (not live in the session that added it).

Data model: local **jlcparts** SQLite mirror (~1.8 GB, auto-downloads to `%LOCALAPPDATA%\fastmcp\jlcpcb-mcp\components.sqlite`
on first search) for parametric lookup **+ live LCSC `wmsc.lcsc.com`** for real-time stock/price. Two stock pools exist —
**LCSC retail** vs **JLCPCB assembly** (a Basic part can read ~0 retail yet be plentiful for assembly); read availability with that in mind.

Four tools:
- `search_components({query, category, package, basic_only, min_stock, max_results, resistance, capacitance, voltage_rating, …})` — keyword **+ parametric** search with live stock & price; `basic_only:true` restricts to feeder-free Basic parts.
- `get_component_details({lcsc:'C####'})` — full detail for one part (stock, price tiers, MPN, datasheet) → **BOM enrichment**.
- `database_status()` / `refresh_database()` — check / update the local mirror.

BOM round-trip: `search_components`/`get_component_details` → C-number + stock + Basic-vs-Extended → `lib_Device.getByLcscIds(['C####'])` → `sch_PrimitiveComponent.modify(pid, {supplier, supplierId, manufacturer, manufacturerId})`.
Fallback if `uvx` won't spawn on this host: `npx -y jlcpcb-mcp` (Eyalm321, no Python, 50 MB) — same intent, newer/less proven.

**Verified behavior & caveats (tested 2026-07-18, DB built to `%LOCALAPPDATA%\fastmcp\jlcpcb-mcp\components.sqlite` ≈1.9 GB):**
- `query` is a **literal full-text match on MPN/description**, not semantic — "resistor" / "10k" return nothing; search by an **MPN fragment** ("RC0402", "STM32G0B1") or go straight to `get_component_details({lcsc:'C####'})`. `resistance`/`package`/etc. **narrow** a matching `query`, they don't stand alone.
- **Stock + pricing are live and real** (seen 0 → 15.2 M, varies per part). But a part can read **0 stock while plentiful for assembly** — the lookup hits the **LCSC retail pool**, not the **JLCPCB assembly pool** (e.g. C25804 10k 0603 reads 0 here).
- **Basic/Extended is UNRELIABLE** — the jlcparts dump under-populates the flag, so known-Basic parts (C25804, C25744) report **"Extended"** and `basic_only:true` over-filters (drops real Basic parts). **Do not trust it for the fee decision** — confirm Basic/Extended at the JLC SMT order step or [jlcpcb.com/parts/basic_parts](https://jlcpcb.com/parts/basic_parts).
- **`manufacturer` and `package` fields return `None`** — the MPN (in the result title) and datasheet carry that data; derive from there for BOM fields.
- **Net:** excellent for **live stock/price + specs/datasheet enrichment by LCSC C-number**; treat **Basic/Extended and any stock=0 as advisory** and verify at order time. For an authoritative Basic-vs-Extended + assembly-stock read, the JLC SMT order confirmation is still the ground truth.

### Relinking a board to JLCPCB parts (verified end-to-end on v3.x, 2026-07-20)

**`lib_Device.getByLcscIds(['C####'])` is the authoritative Basic/Extended source.** It returns
`otherProperty['JLCPCB Part Class']` = `"Basic Part"` / `"Extended Part"`, read from JLCPCB's own system
library (`libraryUuid 0819f05c4eef4c71ace90d822a990e87`), plus `footprintUuid`, `model3DUuid`, MPN and
manufacturer. This is the fix for the unreliable-flag problem above — the MCP *and* the SQLite `basic`
column (0 for all 586,036 rows) are both wrong; this is not. Batch ~20 codes per call.

Working pipeline: **SQLite for stock + specs → `getByLcscIds` for Part Class → `modify()` on both documents.**

🔴 **`sch_PrimitiveComponent.modify()` overwrites `supplierId` with `subPartName` unless you pass
`supplierId` explicitly.** A partial edit (e.g. `{manufacturerId}` only) silently replaces every LCSC code
with the EAGLE gate name (`G$1`, `A`, `-2`). `modify()` returns success and reports 100% applied — the
corruption is only visible on re-read. Passing `supplierId:""` does not clear it either; it re-derives from
`subPartName`, so **an LCSC code cannot be cleared on the schematic through the API** (it can on the PCB).
`pcb_PrimitiveComponent.modify()` is unaffected. Always snapshot the component table before a bulk
schematic write, and cross-check schematic vs PCB by designator afterwards.

**Both documents must be written.** `Device Standardization` and the project BOM read the **schematic**;
`pcb_ManufactureData.getBomFile()` reads the **PCB**. Editing one leaves the project inconsistent, and a
`Design → Update PCB from Schematic` then overwrites the other side. Switch tabs with
`dmt_EditorControl.openDocument(uuid)` — `pcb_*` throws HTTP 500 while the schematic is active and vice
versa — and save each with its own `pcb_Document.save()` / `sch_Document.save()`.

**`getBomFile()` returns an XLSX zip, not CSV.** `await f.text()` yields binary garbage (and appeared to
hang on v2). Read it with `await f.arrayBuffer()` → base64 → unzip → parse `xl/sharedStrings.xml` +
`xl/worksheets/sheet1.xml`. Components with `addIntoBom:false` are correctly absent from the export, so
EAGLE gate-name junk on test points and fiducials never reaches the BOM.

**Expected Basic-conversion yield is low.** JLCPCB's Basic library is ~600 parts. On a 138-part board with
33 Extended codes, only 2 had a spec-compatible Basic equivalent — E96 resistor values (4.12k, 13.3k,
27.4R, 105k), 35 V 0603 MLCCs, precision thin-film and every IC/connector have none. Never auto-swap
without checking voltage rating and dielectric: the highest-stock Basic 10 µF 0603 is **10 V** where the
incumbent was **35 V**.

**No device-swap API exists.** `modify()` on both `sch_` and `pcb_PrimitiveComponent` accepts only metadata
(`supplierId`, `manufacturerId`, `name`, `otherProperty`, position) — there is **no `component`, `symbol` or
`footprint` field**. Relinking a part number keeps the existing footprint; replacing the actual symbol or
footprint with JLC's is UI-only (`Device Standardization` → Replace), since `delete()` + `create()` would
drop every wire on the symbol. `lib_Footprint.get()` returns metadata without source and 500s on the system
library, so there is no read path for a system footprint either. `lib_Footprint.search()` *does* work on v3
(it returned `[]` on v2).

## Honest limitations

1. **No one-shot netlist→schematic** — script search→create→wire (`sch_Netlist.setNetlist()` is BETA; placement is crude).
2. **No native PCB auto-placement** — only export→external→`importAutoLayoutJsonFile()`, or coordinate placement.
3. **autoRouting / DRC / autoLayout / setNetlist are BETA** — usable, may change, quality trails dedicated tools.
4. **Board outline is manual geometry** — no parametric "50×30 rounded-rect board" call.
5. **`PCB_Net` mostly read-only** — nets form by assigning the `net` field; net *classes/rules* are fully writable.
6. **No KiCad/EAGLE import via API** (Altium *library* + DISA only; broader imports need `eext-format-converter`, which doesn't import KiCad).
7. **Weak in-API manufacturability filtering** — no live stock/price/basic-extended; join external data.
8. **Everything permission-gated** — calls can silently fail by license/edition/document state; silkscreen text and auto-route need V3+/V3.2+.
9. **Runtime-bound, not headless** — executes only inside the live editor via the gateway; no server-side generation.

### Sources
API reference: https://prodocs.easyeda.com/en/api/ · auto-routing: https://prodocs.easyeda.com/en/pcb/route-auto-routing/ ·
types pkg: https://www.npmjs.com/package/@jlceda/pro-api-types · JLCPCB assembly: https://jlcpcb.com/help/article/pcb-assembly-faqs
