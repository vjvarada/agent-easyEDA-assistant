# Agent EasyEDA Assistant — PCB Design Co-pilot

This repo turns Claude Code into a professional PCB-design co-pilot that drives a
**locally installed EasyEDA Pro** desktop app and carries domain expertise for
**3D-printer control electronics** (stepper drivers, Klipper CANbus toolhead boards,
power distribution, MCU circuits). It is also an EasyEDA Pro extension scaffold.

General-purpose PCB design works too; the deep, pre-loaded expertise is 3D-printer boards.

---

## How I control EasyEDA Pro (the live path)

```
Claude Code ──HTTP──► Bridge Server (localhost:49620) ──WebSocket──► Run API Gateway (extension) ──► EasyEDA Pro
```

- Execute API code in the running app:
  `curl -s -X POST http://localhost:49620/execute -H "Content-Type: application/json" -d '{"code":"return await eda.dmt_SelectControl.getCurrentDocumentInfo();"}'`
- Health / connection: `curl -s http://localhost:49620/health` → expect `"edaConnected":true`.
- The bridge is `node scripts/bridge-server.mjs` in `~/.claude/skills/easyeda-api`. If it dies,
  restart it, then in EasyEDA click **API Gateway → Reconnect** (its port scan only runs at startup).
- The gateway extension needs **Extensions Manager → Config → "Allow interactive with external" + "Show at header menu"** checked. So does any extension whose menu should appear.
- The MCP tools `import_plugin` / `dev_plugin` / `get_console_logs` build/import/debug `.eext` extensions (separate from the live `/execute` path).

## Hard rules when writing `eda.*` code

1. **Never guess an API.** Check `~/.claude/skills/easyeda-api/references/` (125 classes, verified) or
   `prodocs.easyeda.com/en/api/reference/pro-api.<class_lowercase>.html`. No matching doc ⇒ it does not exist.
2. `console.log` is **forbidden** in extension code; only `console.warn` / `console.error`.
3. Every `eda.*` call is **permission-gated** — a doc-correct call can still return null/error due to
   license (Std vs Pro), edition, or document state. Handle nulls; don't assume a bug.
4. Wrap `eda.*` calls in try/catch; verify return **interfaces** (`get()` vs `getAll()` return different types).
5. Use **enums**, never numeric IDs (`EPCB_LayerId.TOP`, not a number). Document types: SCH=1, PCB=3, FOOTPRINT=4.
6. `autoRouting`, `pcb_Drc.check`, `sch_Document.autoLayout/autoRouting`, `sch_Netlist.setNetlist` are **BETA** — usable but may change; for serious routing prefer the Freerouting extension.
7. The API is **runtime-bound** — it only runs inside the live app via the gateway. No headless/CI generation.

## Design workflow (what's automatable — see knowledge/easyeda-pro-automation.md)

1. `dmt_Project.createProject` → `dmt_Schematic.createSchematic` → `dmt_Pcb.createPcb` → `dmt_Board.createBoard`.
2. Source parts by LCSC part number: `lib_Device.getByLcscIds(['C####'])` — prefer **JLCPCB Basic parts**
   (no feeder fee). Parametric search: `lib_Device.search()` / `searchByProperties()`.
   For **live stock / price / Basic-vs-Extended and BOM enrichment**, use the `jlcpcb-parts` MCP
   (`search_components`, `get_component_details`) — EasyEDA has no native live-stock field. See
   knowledge/easyeda-pro-automation.md § "JLCPCB parts MCP". Needs approval on first session start.
3. Schematic: `sch_PrimitiveComponent.create(dev, x, y, ..., addIntoBom, addIntoPcb)`,
   `sch_PrimitiveWire.create()`, `sch_PrimitiveAttribute.createNetLabel()`, `createNetFlag/createNetPort`.
4. PCB: `pcb_PrimitiveComponent.create()` (place footprint), `pcb_PrimitiveLine.create(net, layer, x1,y1,x2,y2,w)`
   (trace), `pcb_PrimitivePour.create()` (copper), board outline = draw lines on `EPCB_LayerId.BOARD_OUTLINE`.
5. Layers: `pcb_Layer.setTheNumberOfCopperLayers(n)`. Rules: `pcb_Drc.createNetClass()`,
   `createDifferentialPair()`, `overwriteNetRules()`. **Apply the net-class template in
   knowledge/pcb-design-rules.md.**
6. Route: `pcb_Document.autoRouting()` (BETA) or Freerouting extension. Check: `pcb_Drc.check()` (BETA).
7. Manufacture: `pcb_ManufactureData.getGerberFile/getBomFile/getPickAndPlaceFile()`, `placePcbOrder()`.

**Gaps to work around:** no one-shot netlist→schematic (script it), no native PCB auto-placement
(place by coordinate), no KiCad import via API.

## Knowledge base (`knowledge/`) — consult before designing

| File | Use for |
|---|---|
| `easyeda-pro-automation.md` | API creation surface, org extensions, autorouting, sourcing, import/export, limits |
| `eagle-migration.md` | Migrating EAGLE `.sch`/`.brd`/`.lbr` → EasyEDA Pro: import mechanism, netlist-preserving workflow, BOM/LCSC relink + availability, ERC/DRC rebuild + LionCircuits.dru mapping |
| `pcb-design-rules.md` | JLCPCB fab limits, IPC trace-width-vs-current, thermal vias, creepage, **DRC/net-class template** |
| `stepper-drivers.md` | TMC2209/5160/2240 circuits, RSENSE/current math, layout, board architecture |
| `power-mcu-io.md` | Input protection, buck rails, heater/bed/fan MOSFETs, STM32/RP2040 support, sensor front-ends |
| `klipper-canbus-toolhead.md` | CAN transceivers, MCUs, EBB36/42 peripherals, power-over-CAN, termination |
| `canbus-toolhead-reference-designs.md` | **Reproduction-grade** — block-by-block STM32G0B1 + RP2040 reference schematics with exact parts/pin maps, open-source/EasyEDA-source matrix, form factors, 4-layer stackup, floorplan, JLCPCB + Katapult/Klipper flashing |

## Non-negotiable design safety facts (do not violate)

- A **15 A heated-bed rail cannot be a trace** (needs ~12.6 mm on 1 oz) — use a copper pour or an external MOSFET module.
- **Never hot-plug a stepper motor** (kills the driver); every driver needs VM bulk cap + TVS.
- CAN bus: **exactly two 120 Ω terminators**, one at each physical end (measure ~60 Ω).
- Reverse-polarity P-FET at 24 V/48 V **requires a gate-source Zener** (VGS(max) is ±20 V).
- Heater/fan gate needs a **10 kΩ pulldown** so it stays off during MCU reset.
- Mains (AC bed via SSR): ≥3–4 mm creepage + isolation slot; EasyEDA Pro has **no creepage DRC** — enforce via net-class clearance.
- Thermistor = 100 kΩ NTC + 4.7 kΩ pull-up + RC filter, referenced to a **quiet analog ground** (single-point tie).

## Repo layout

- `src/index.ts`, `extension.json`, `locales/`, `iframe/` — the EasyEDA Pro extension (SDK scaffold).
- Build: `npm run build` → `build/dist/agent-easyeda-assistant_v*.eext`. Lint API usage:
  `node ~/.claude/skills/extension-dev-skill/scripts/lint-eda-api.js src/`.
- `knowledge/` and this file are dev-only (in `.edaignore`, not packaged into the `.eext`).
