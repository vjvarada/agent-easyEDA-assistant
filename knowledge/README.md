# Knowledge Base — EasyEDA Pro PCB Design Co-pilot

Curated, source-cited reference for designing professional PCBs in EasyEDA Pro, with deep
coverage of **3D-printer control electronics**. Compiled from primary sources (IC datasheets,
JLCPCB capability pages, IPC standards, open-source hardware, EasyEDA Pro API docs).

`CLAUDE.md` at the repo root is the operating manual; these files are the domain detail.

## Contents

| File | Scope |
|---|---|
| [easyeda-pro-automation.md](easyeda-pro-automation.md) | The EasyEDA Pro Extension API creation surface (schematic, PCB, layers, rules, DRC), autorouting options, LCSC/JLCPCB sourcing, import/export, the `easyeda` GitHub org extensions, community tools/MCP servers, and honest limits of what's automatable. |
| [eagle-migration.md](eagle-migration.md) | Migrating EAGLE (`.sch`/`.brd`/`.lbr`) projects to EasyEDA Pro: the import mechanism (UI + `importProjectByProjectFile` API) and version constraints, the disciplined libraries→schematic→PCB workflow that preserves nets, transfers-vs-breaks, BOM relink via Device Standardization + LCSC/JLCPCB availability, ERC/DRC non-transfer + rebuilding rules as a reusable config (incl. the LionCircuits.dru → EasyEDA mapping). Notes the live finding that import stalls offline. |
| [pcb-design-rules.md](pcb-design-rules.md) | JLCPCB fab capabilities, IPC-2221/2152 trace-width-vs-current tables, thermal vias, high-current PDN, creepage/clearance, EMC, and a ready-to-apply **DRC / net-class rule template** for printer boards. |
| [stepper-drivers.md](stepper-drivers.md) | TMC2208/2209/2226/2130/2240/5160 and A4988/DRV8825 — application circuits, RSENSE/current-set math, UART/SPI wiring, sensorless homing, PCB layout, multi-driver board architecture, protection. |
| [power-mcu-io.md](power-mcu-io.md) | Power entry & reverse-polarity protection, TVS/fusing, buck rails (24→5→3.3 V), heater/bed/fan MOSFET drivers, STM32F1/F4/H7 + RP2040 support circuits, thermistor/endstop/probe front-ends, grounding. |
| [klipper-canbus-toolhead.md](klipper-canbus-toolhead.md) | Klipper CANbus toolhead boards (EBB36/42 class): CAN fundamentals & termination, transceivers, MCUs, USB-CAN bridges, Katapult, full toolhead peripheral set, power-over-CAN, cabling pitfalls. |
| [canbus-toolhead-reference-designs.md](canbus-toolhead-reference-designs.md) | **Reproduction-grade** reference for building an EBB-class board: two canonical schematics broken out block-by-block (BTT EBB36 for STM32G0B1, BTT SB2209 for RP2040) with exact parts/values + pin maps, the open-source/licensing matrix (incl. editable EasyEDA/OSHWLab designs), form factors, 4-layer stackup, floorplan, and the JLCPCB manufacture + Katapult/Klipper flashing workflow. |

## How to use these

Before designing or reviewing a board section, read the relevant file — it has the concrete
part numbers, component values, formulas, and design-rule numbers, each with a source URL so
claims can be re-verified. When a value here disagrees with a current datasheet or the live
JLCPCB capability page, trust the primary source and update the file.

**Verification note:** every non-obvious number carries a citation. Datasheets and JLCPCB specs
change — treat the cited URL as the authority, not this snapshot.
