# Migrating EAGLE Projects to EasyEDA Pro

How to bring Autodesk/CadSoft EAGLE projects (`.sch`/`.brd`/`.lbr`) into EasyEDA Pro with library,
netlist, BOM/LCSC, and rule fidelity. Researched against prodocs.easyeda.com + the local API reference,
and validated live against this install.

> **Environment finding (validated live, 2026-07):** EAGLE import uses EasyEDA's **server-side converter**.
> On this **Half-Offline desktop build**, a scripted import via `importProjectByProjectFile` **stalled at 67%**
> and never completed (the converter step needs the online service; the same service family had the 591 outage).
> **Do migrations with the app fully online / signed in.** The `sys_FileSystem` read APIs and project-listing-by-team
> also hang in offline mode. Net: use the **UI import path** (works in this build's online moments), treat the API
> import as BETA/unreliable here, and confirm connectivity first.

## 1. The import mechanism

**UI (reliable path):** **File → Import → EAGLE** (or Start Page → Quick Start → Import Other → Import EAGLE).
Accepts `.sch`, `.brd`, and `.lbr`. A standalone **Format Converter desktop app**
(`easyeda-pro-format-converter`) does bulk/batch conversion to `.epro`.

**API (BETA, scriptable but currently unreliable offline):**
`eda.sys_FileManager.importProjectByProjectFile(projectFile: File, fileType, props, saveTo, librariesImportSetting)`
- `fileType`: `'EAGLE'` (also `'KiCad'`, `'Allegro'`, `'OrCAD'`, `'PADS'`, `'LTspice'`, EasyEDA/JLCEDA variants). *(This corrects an earlier note — KiCad import **is** API-accessible here.)*
- `props.importOption`: `'ExtractLibraries'` | `'ImportDocument'` | `'ImportDocumentExtractLibraries'`; `schematicObjectStyle`: `'custom'` (keep source style) | `'system'`; `associateFootprint` / `associate3DModel` / `importFootprintNotesLayer`.
- `saveTo`: `{operation:'New Project', newProjectOwnerTeamUuid, newProjectName, …}` or `{operation:'Existing Project', existingProjectUuid}`.
- `librariesImportSetting`: `{ownerTeamUuid, deviceClassification, symbolClassification, footprintClassification, createDeviceForSingleSymbol, updateExistingLibrariesWithTheSameName}`.
- **Live caveat:** in offline desktop mode the "team" UUIDs are local folder paths that the project APIs reject, and the converter step stalls. Retry only when fully online.

**Not the path:** `eext-format-converter` does **not** handle EAGLE (it does Xpedition/Cadstar/P-CAD/Allegro/gEDA/TinyCAD). `SYS_FormatConversion` only converts Altium/DISA *libraries*.

## 2. Version constraints & pre-processing

- **EAGLE 6.0+ only** (v6 = XML format). Pre-6.0 binaries are rejected. Autodesk EAGLE 9.x works.
- **Pre-process:** open in EAGLE → **Save As v7.x+**; **Fusion (Electronics)** → File → Export → "EAGLE 9.X compatible" `.sch/.brd/.lbr`.
- Strip embedded board images if import runs out of memory; fix any garbled/encoding text in the XML.
- **Zip the matched `.sch` + `.brd` (same revision) together** — importing the schematic alone orphans the PCB (footprints unbind, RefDes drift).

## 3. Disciplined import workflow (preserve interconnections)

1. **Libraries first.** Import `.lbr` with **"Import File and Extract Libs"** so symbols resolve before the schematic. Device binding (symbol↔footprint↔params) is reconstructed — but only where **symbol pin count == footprint pad count**.
2. **Then schematic, then PCB** (or the zipped pair). Re-establish the link if separate: schematic right-click → *Set as New Board*; PCB → *Set as existing board*.
3. **Design → Import Changes from Schematic** (`Alt+I`, enable *"Also update wire nets"*). It first checks duplicate labels / missing footprints. **Should be near a no-op** — anything it wants to add = a spot the import didn't line up.
4. **Re-pour copper** (pours are rebuilt and *will* differ), remap restriction/milling layers, re-bind mismatched footprints, replace imported net labels with native ones, strip non-physical primitives from the PCB.
5. **Verify nets:** **Netlist Compare** (Start Page, v2.2+, exports an xlsx diff — export a netlist from EAGLE and from EasyEDA and diff), plus **cross-probe** the critical nets (power/ground/high-speed).
6. **Run DRC** (Design → Check DRC) and clear any unexpected ratlines/unrouted nets.
7. **Rebuild DRC/ERC rules & net classes** (they don't transfer — §6).

## 4. Transfers vs breaks

| Element | Transfers | Cleanup |
|---|---|---|
| Symbols, wires, nets | Mostly | verify; pin==pad required for binding |
| Net labels / buses | Partial | replace labels with native; re-check buses/hierarchy |
| Board outline, traces, vias, pads | Yes | verify units/net assignment |
| **Copper pours** | Rebuilt — **will differ** | re-pour, re-check |
| Layer mapping | Partial | restriction/milling layers need manual recreation |
| Footprints | Yes | re-bind where pad≠pin |
| **DRC/ERC rules, net classes** | **No** | rebuild (§6) |
| **3D models** | **No** | re-attach in EasyEDA |

## 5. BOM: relink to LCSC/JLCPCB, check availability, enrich

Imported parts arrive as **generic local-library devices** — `supplier`/`supplierId` (LCSC C-number) and often `manufacturer`/`manufacturerId` (MPN) empty. The four fields that matter:
`supplier=LCSC`, `supplierId=C####`, `manufacturer`, `manufacturerId=MPN`.

**Relink (UI):** Schematic → left panel **Device Standardization** — color status **red** (generic) / **yellow** (partial) / **green** (LCSC-linked). Per red device: **Use Recommended Device** (auto-match) or **Assign LCSC Part** (pick, with a side-by-side param/footprint compare) → **Replace**. Work to all-green.
Bulk-fill identical parts: right-click → **Find Similar Objects** → set the four fields at once.
**Then Design → Update Components from Library** to resync footprints/params.

**Relink (API):** `lib_Device.search(mpn)` / `getByLcscIds(['C####'], undefined, true)` → `sch_PrimitiveComponent.modify(pid, {supplier, supplierId, manufacturer, manufacturerId, addIntoBom:true})`, or delete+`create(dev, x, y, …)` for a full swap.

**Availability / stock — the gap:** EasyEDA has **no native live-stock column**; its status only means "linked/assemblable." Real stock + Basic-vs-Extended come from:
- the **JLCPCB SMT order step** (auto-confirms every BOM line, flags unsourceable, shows Basic/Extended), or
- external data for *automated* checks: **jlcparts** DB ([yaqwsx/jlcparts](https://github.com/yaqwsx/jlcparts), [CDFER/jlcpcb-parts-database](https://github.com/CDFER/jlcpcb-parts-database)), a **JLCPCB parts MCP** ([peterb154/jlcpcb-search-mcp](https://github.com/peterb154/jlcpcb-search-mcp), `@jlcpcb/mcp`, [Averyy/pcbparts-mcp](https://github.com/Averyy/pcbparts-mcp)), or the official application-gated [JLCPCB Components API](https://api.jlcpcb.com/).
- **Now wired in** (`jlcpcb-parts` MCP = [peterb154/jlcpcb-search-mcp](https://github.com/peterb154/jlcpcb-search-mcp), in `.mcp.json` + `.vscode/mcp.json`): automates **live stock/price + spec/datasheet enrichment** per C-number. Use `search_components` (by **MPN fragment**, not words like "resistor") to find a match for a red/generic part, `get_component_details({lcsc:'C####'})` to enrich. Round-trip: MCP → C-number+stock → `lib_Device.getByLcscIds()` → `sch_PrimitiveComponent.modify()`. **Caveat:** its Basic/Extended flag and stock=0 are **unreliable** (retail vs assembly pool; flag under-populated) — treat as advisory and confirm Basic/Extended at the JLC SMT order step. Setup + full caveats in [easyeda-pro-automation.md](easyeda-pro-automation.md#jlcpcb-parts-mcp--wired-into-this-repo-jlcpcb-parts).

**Export (Gerber + BOM + CPL):** use **`.claude/scripts/mfgexport.py`** — it wraps `getGerberFile()` (no args = the
JLCPCB 4-layer set), `getBomFile('bom','csv')` and `getPickAndPlaceFile('cpl','csv')`, pulling bytes over the bridge
(CSV via `await f.text()`, the Gerber zip via `arrayBuffer()`→chunked `btoa`→base64). Then Export → Order Parts (LCSC) /
`placeSmtComponentsOrder()` (interactive-only; **spends money — confirm per order**).

> **CPL rotation offset — the EAGLE-footprint gotcha (validated on TD Toolboard V2).** An EAGLE footprint's datum
> orientation differs from JLCPCB's expected library orientation, so the exported CPL **`Rotation` is wrong for ICs still
> on EAGLE footprints** — off by a **fixed per-footprint delta** (here a uniform **+270° mod 360**: U2 `SOIC_128JVSIQ_WIN-L`
> 0→270, U5 `ADXL345_LGA14` 0→270, U6 `DBV5-L` 180→90, U7 `QFN28…EPAD` 270→180). Parts on native/JLC footprints
> (the SOIC-8 transceiver, all passives, screw terminals) are **correct — leave them.** A 4-pad **crystal** (`CRYSTAL_3225`)
> exports rot=0 and can't be confidently keyed — eyeball it in the JLCPCB placement preview. **Fix at the CPL stage, never
> by rotating the part in-app** (the in-app rotation drives copper + 3D). `mfgexport.py --rot "DES:RAW=NEW,…"` applies the
> correction and **aborts if any raw rotation isn't what you validated** (a part moved → re-derive the offset first). The
> `Rotation` column is index 11 in the TAB-separated, quote-wrapped 18-column CPL.

## 6. ERC/DRC rules — don't transfer; rebuild as a reusable config

**EAGLE `.dru`/ERC do NOT import** — geometry/nets only. But EasyEDA Pro rules are **named, reusable "rule configurations"** (JSON), savable and set-as-default for new boards, fully scriptable via `pcb_Drc`:

```js
const cfg = await eda.pcb_Drc.getCurrentRuleConfiguration(); // read → serialize to rules/*.json in repo
await eda.pcb_Drc.saveRuleConfiguration(cfg, 'Fracktal-Std', true);
await eda.pcb_Drc.setAsDefaultRuleConfiguration('Fracktal-Std'); // every new board
await eda.pcb_Drc.overwriteCurrentRuleConfiguration(cfg); // this board
await eda.pcb_Drc.createNetClass('PWR', ['24V', '5V', '3V3', 'GND']);
await eda.pcb_Drc.overwriteNetRules(netRules);
await eda.pcb_Drc.check(true, true, true);
```
Other methods: `getAllRuleConfigurations`, `overwriteRegionRules`, `overwriteNetByNetRules`, `createDifferentialPair`. All **BETA**.
**Gaps (no equivalent):** no annular-ring DRC (enforce via via OD ≥ drill + 2×restring and correct footprints), no same-net clearance, no creepage/voltage DRC (use a high-V net-class clearance).

### Your `LionCircuits.dru` → EasyEDA Pro rule config

| EAGLE rule | Your value | EasyEDA Pro |
|---|---|---|
| Clearance wire/pad/via/smd (different signals) | 8 mil | Safe Spacing **0.20 mm** |
| Via-via same layer | 6 mil | 0.15 mm |
| Copper → board edge (`mdCopperDimension`) | 30 mil | Board-outline clearance **0.76 mm** |
| Drill → drill (`mdDrill`) | 10 mil | Hole-to-hole **0.25 mm** |
| Min track (`msWidth`) | 8 mil | Track min **0.20 mm** |
| Min via drill (`msDrill`) | 0.35 mm | Via min ID **0.35 mm** |
| Via restring (`rvViaOuter`/`rlMinViaOuter`) | 25%, ≥8 mil | via min OD ≥ drill + 0.41 mm (≈**0.76 mm** OD @0.35 drill) |
| Pad restring (`rvPadTop`/`rlMinPadTop`) | 25%, ≥10 mil | footprint pad ≥ drill + 0.51 mm (no DRC — build into footprints) |
| Thermal isolate (`slThermalIsolate`) | 10 mil | Plane spoke gap **0.25 mm** |
| Solder stop (`mvStopFrame`) | 1.0 | Solder-mask expansion ≈ **0.05 mm** |

Note: LionCircuits is *more* conservative than JLCPCB's floor (JLC allows 0.127 mm / 6 mil). Keeping 0.20 mm is safe on either fab. Build this once as `Fracktal-Std`, set as default → every migrated board inherits it.

## 7. Your inventory (located on disk)

~**40 boards, 41 schematics, 65 libraries** across `Documents\Github`: **Fracktal-Electronics**, **Julia-Electronics**,
**Julia-Pro-Electronics**, **TwinDragon600-Electronics** (incl. CAN toolboards), **Volterra-Electronics**,
**MDS-01-De-Humidifier**. Custom library: **`FracktalWorks_Eagle_Library.lbr`** (+ vendor/SparkFun sets) in
`Constellation-Aerospace\FWEagleLibrary`. Design rules: `default.dru`, `LionCircuits.dru`.

**Suggested migration order:** (1) import **`FracktalWorks_Eagle_Library.lbr`** first → your parts become reusable
EasyEDA devices; (2) build the `Fracktal-Std` rule config from §6; (3) migrate one small board end-to-end
(e.g. Encoder Filament Sensor) to validate the pipeline; (4) then batch the rest, verifying each with
Import-Changes-from-Schematic + Netlist Compare.

## Sources
[Import EAGLE](https://prodocs.easyeda.com/en/import-export/import-eagle/index.html) ·
[Format Converter](https://prodocs.easyeda.com/en/import-export/easyeda-pro-format-converter/) ·
[Import Changes](https://prodocs.easyeda.com/en/pcb/design-import-changes-from-schematic/) ·
[Device Standardization](https://prodocs.easyeda.com/en/schematic/side-panel-left-device-standardization/) ·
[Design Rules](https://prodocs.easyeda.com/en/pcb/design-design-rule/) ·
[Net Class Manager](https://prodocs.easyeda.com/en/pcb/design-net-class-manager/index.html) ·
jlcparts https://github.com/yaqwsx/jlcparts · JLCPCB parts MCP https://github.com/peterb154/jlcpcb-search-mcp ·
local API ref: `SYS_FileManager.md`, `LIB_Device.md`, `PCB_Drc.md`, `SCH_ManufactureData.md`.
