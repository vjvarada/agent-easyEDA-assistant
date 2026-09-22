# Stratos 2 — Comms / LoRa Board build spec (working doc)

Distilled 2026-09-13 from the product repo
(`Constellation-Aerospace/Stratos-2-hab-avionics-stack`, docs v1.4/v1.5):
`stack_bus_icd.md` v1.5 (frozen pin map) · `power_comms_ics.md` v1.3 (IC selection) ·
`prd_systems_engineering_plan.md` §5/§7/§9/§13 (FR-9/10/12/18, IF-5/IF-11) ·
`hardware_gap_analysis.md` (G5/G6/G11/G12/G16/G18/G19) ·
`diagrams/board_comms_lora.mmd`. **If this file and the source docs disagree, the
source docs win** — flag the conflict, do not silently pick.

Role: **top** board of the 3-board stack (PDB → Avionics → **Comms**). CAN↔RF
gateway: telemetry framing + mandatory LoRa downlink, best-effort uplink dispatch
onto CAN, LoRa recovery beacon, GSM landing beacon, on-board telemetry log.
**Bus end** → CAN split termination is FITTED here (not DNP).

> **Status: STAGE A COMPLETE 2026-09-13.** Schematic drawn and verified — 120 parts,
> netlist == plan on all 80 nets, ERC 0 errors (§10). Component review against primary
> datasheets done (§9); 36 rules added to `knowledge/component-layout-rules.json`.
> Both module footprints measured against their vendor land patterns and corrected.
> **Next: stage B placement — and that starts with the USER**, per
> [[pcb-placement-user-constraints-first]]: place and lock the fixed parts first.

---

## 1. Mechanical — INHERITED, not re-derived

Copied byte-for-byte from the flight Avionics board so the stack mates. Measured
2026-09-13 from `boards/stratos2-avionics-kicad/stratos2-avionics-kicad-easyeda-replica.kicad_pcb`
(the 1:1 import of the live EasyEDA board), cross-checked against
`hardware/design/stratos2-avionics/placement-constraints.json`.

| Item | Value | Source |
|---|---|---|
| Outline | **75.00 × 75.00 mm**, corner radius **5.08 mm** (0.2"), board centre = origin | replica Edge.Cuts: x 112.5125→187.4875, y 72.5125→147.4875 about centre (150, 110) |
| Mounting | **4 × NPTH Ø3.2 mm at (±32.5, ±32.5)** from board centre — M3 clearance, corner standoffs | replica pads at (117.5/182.5, 77.5/142.5) |
| Stack connector **J1** | **2×20 2.54 mm PC104 stack-through**, centre **(0.000, −31.750)** relative to board centre, **rotation 0**, top layer, pin 1 corner identical to Avionics | replica J1 at (149.999, 141.7515) |
| Layers / thickness | **4-layer**, 1.6 mm — same as Avionics | avionics `.kicad_pcb` (F/In1/In2/B) |
| Board-to-board pitch | ~12–13 mm, **measure before layout freeze** (ICD §2.3 / gap G20) | ICD |

**Consequences that bind layout**

- J1 is 31.75 mm off centre in −Y. That offset *is* the anti-mis-stack key
  (ICD §2.1) — do not "centre" it.
- Comms is the **top** board, so its top face has unlimited height. **All tall
  parts (bulk electrolytics, the GSM module, the buzzer) go on TOP.** The bottom
  face must stay inside the ~12–13 mm pitch minus the Avionics board's tallest
  part.
- Antenna connectors (LoRa, GSM) belong on the **board edge**, clear of the
  standoffs, with u.FL glue-dots at assembly (G19).
- Silkscreen: **pin 1 marked on both faces**, connector outline, and the literal
  string **`STACK BUS v1.5`** beside J1 (ICD §8).

> ⚠️ **Finding to flag upstream — BLOCKED, needs the user's go-ahead.** The rebuilt
> `stratos2-avionics-kicad.kicad_pcb` has **no mounting holes**; only the EasyEDA
> replica does (4 × Ø3.2 mm at the same ±32.5 positions). A stack built from the
> rebuild has nothing to bolt through. `outlinegen_k` refuses to add holes to a
> board that already has an outline — it needs `--clear --apply` first, and that
> clear-and-redraw of a shared board file was declined by the permission layer on
> 2026-09-13. The redraw geometry is known exactly
> (`--rect 74.975x74.975 --at 112.5125,72.5125 --radius 5.08`, holes at
> 4.9875/69.9875 ±), the working tree on that board is clean so git is the
> checkpoint, and the outline can be diffed back byte-for-byte afterwards.
> **Awaiting approval.**

---

## 2. Stack connector — the frozen contract (ICD v1.5 §5.3, do not re-derive)

40 pins: 1/2 VBAT (**DNP**) · 3/4, 9/10, 15/16, 19/20, 23/24, 26, 30, 35/36 GND (14) ·
5–8 +5 V · 11–14 +3V3 · 17/18 CANH_A/CANL_A · **21/22 CANH_A2/CANL_A2 — redundant
contact bond of CAN A (v1.5): this board ties 21→17 and 22→18 at its own connector** ·
25 PPS (**in** — Avionics is the only driver) · 27 ARM_N (**in**; 10 k pull-up to
3V3 **on this board** — the one net every board pulls up) · 28 SYS_RST_N
(open-drain wired-OR; **no pull-up here**, PDB owns it) · 29 PWR_FAIL_N (**in**;
pull-up on PDB) · 31/32 stack I²C (**no pull-ups here**, PDB owns them) ·
33/34 + 37–40 spares.

**Spares disposition:** follow the Avionics deviation (ICD §5.4, avionics
decision 19) — pins 33/34 and 37–40 are **plain no-connects** on this board. No
MCU pins are spent on them; the lines stay reserved bus capability and high-Z is
satisfied trivially.

Electrical rules that bind this schematic:

- **3.3 V only on every signal pin. The RP2350 is not 5 V-tolerant.** Hard rule.
- 33 Ω series at the source of every *driven* single-ended line. This board
  drives **none** of them (PPS is an input here, SYS_RST_N is open-drain) — so no
  series resistors are required on the stack side.
- Pull-ups: **ARM_N only.** Do not duplicate SYS_RST_N / PWR_FAIL_N / I²C.
- PESD1CAN across CANH/CANL at this board's connector entry.
- Rails may rise in **any order**; PWR_FAIL_N may assert at any time including
  during startup.
- **CAN split termination FITTED** (this board is a physical bus end):
  2 × 60.4 Ω + 4.7 nF to GND at the connector.

---

## 3. BOM — core (JLCPCB stock verified live 2026-09-13 via jlcpcb-parts MCP)

| Ref | Part | LCSC | Stock 2026-09-13 | ~$ @100 | Role |
|---|---|---|---|---|---|
| U1 | **RP2350A** discrete MCU (+ flash/xtal/vreg/USB chain, §4) | **C42411118** | **8,899** | 1.16 | MCU. **Not** a Pico 2 module — matches the Avionics rebuild. CAN via PIO `can2040` |
| U2 | **Ra-01SH** LoRa (SX1262) — **D2 CLOSED** | **C2764087** | **2,344** | 2.97 | 865–867 MHz downlink + uplink. 22 dBm / −140 dBm, IPEX on module, SPI |
| U3 | **SIM800C** GSM (SMT LCC) — **D3 CLOSED** | **C2981431** | **963** | 7.03 @10 | landing recovery beacon, quad-band 850/900/1800/1900 |
| U4 | **MIC29302AWD-TR** 3 A adj LDO, TO-252-5 | **C627907** | **2,649** | 1.44 | 5 V → **3.98 V** GSM rail. **2.5 W** burst; TAB needs ≥ 100 mm² 2 oz-equivalent copper (§9.2) |
| R_ADJ1/2 | **220 Ω / 100 Ω** 1 % 0603 (v1 draft said 274/124; corrected §12.1 N1) — LDO feedback divider | resolve at plan time | — | — | **Must draw ≥10 mA** (draws 12.4 mA) — it is the regulator's minimum load (§9.1). Not a normal high-value divider |
| U5 | **TXS0108EPWR** 8-bit level shifter | **C17206** | **34,035** | 0.23 | GSM UART, V_CCA = SIM800C `VDD_EXT` 2.8 V, V_CCB = 3V3. **Needs a pull-down on OE: 4.7 k** (§9.3; <= 8.2 k per the RP2350 pad erratum) |
| U7 | **SN65HVD230DR** CAN transceiver | **C12084** | **57,863** | 0.41 | 3.3 V single-supply; R_RS = 0 Ω → High Speed |
| U6 | **W25Q32RVXHJQ** 4 MB QSPI flash, USON-8 2x3 | **C32246052** | 3,304 (2026-09-16) | — | Same size as Pico 2 → firmware flash map unchanged |
| D1 | **PESD1CAN** | **C2687121** | **91,560** | 0.03 | CANH/CANL ESD at connector entry. SOT-23 **pin 3 = common/GND** |
| J1 | **2×20 stack-through PC104** | **C35165** | **8,755** | 0.64 | THT; frozen v1.5 map §2. **Same part on all three boards** |
| J3 | **u.FL** U.FL-R-SMT-1(80) | **C88374** | **83,600** | 0.07 | GSM antenna (SIM800C has no on-module connector) |
| ~~J4~~ | ~~u.FL for LoRa~~ | — | — | — | **NOT FITTED** — datasheet-confirmed (§8.1): Ra-01SH carries its own IPEX; pin 1 ANT stays NC |
| J5 | **SMN-305-ARP7** nano-SIM holder, flip-top, card-detect | **C720512** | **71,540** | 0.15 | SIM800C card socket. Flip-top clamps the card (descent shock); see §6.9 |
| LED1 | **WS2812B-B/T** | **C2761795** | **151,350** | 0.07 | heartbeat RGB (G12); VDD straight off +5 V (per avionics decision 3) |
| BZ1 | **TMB12A05** magnetic buzzer, **active** (built-in drive) | **C96093** | **172,470** | 0.10 @2.5k | Audible recovery (G6). **≥95 dB @ 10 cm**, **−40…+85 °C**, 2.4 kHz, ≤30 mA at its rated **5 V**. THT φ12.0 × 9.5 mm, 7.6 mm pitch, TOP side. Replaced the MLT-8530 (min **80 dB**, −20 °C) 2026-09-13 |
| Q1–Q5 | **AO3400A** N-FET ×5 | **C20917** | **465,500** | 0.06 | buzzer (low-side, +5 V load), GSM PWRKEY, SYS_RST_N assert, **ARM inverter + ARM RF-kill** (D4) |
| C_VB_A/B | GSM VBAT bulk — **100 µF low-ESR + 10 µF** per datasheet Fig. 9 (§8.2) | C2904875 (1000 µF) as the conservative option | **12,370** | 0.07 | Holds VBAT drop ≤ 350 mV at the 2 A burst. **TOP side** |
| C_5VB | ≥ 470 µF local 5 V bulk at J1 entry | TBD at plan time | — | — | **Mandatory** (§6.2): keeps the 2 A GSM pulse off the stack connector |
| — | SIM sub-circuit: 3 × 51 Ω, 3 × 22 pF, 100 nF, 4.7 k, ESD array ≤ 50 pF | per datasheet Fig. 31 (§8.2) | — | — | Reproduce exactly — not optional hardening |
| — | CAN split term 2 × 60.4 Ω + 4.7 nF | 0603 class | Basic | — | **FITTED** (bus end) |
| JP_T1/T2 | **Normally-open solder jumper** ×2, SJ_2S-NO | bare copper, **DNP** | — | — | In series with each termination leg — same part as Avionics. **Ship BRIDGED** here (this board is the bus end); Avionics ships its pair open |

Passives (0402/0603 100 nF / 10 µF / 10 k / 4.7 k / 33 Ω / 60.4 Ω) resolve at
plan time via `jlcpcb-parts` + the KiCad lib fetch — **prefer Basic**.

### Availability findings that changed since the v1.3 doc (2026-07-23 → 2026-09-13)

| Part | Then | Now | So what |
|---|---|---|---|
| **SIM800C** C2981431 | 0–1 pc, "discontinued/NRND" | **963 pcs, $7.03** | The GSM beacon can be an **on-board SMT module** instead of a consigned hand-soldered breakout. This is the single biggest BOM improvement available. |
| **Ra-01SH** C2764087 | not evaluated | **2,344 pcs, $2.97 @100** | SX1262 (not SX1276): **22 dBm** Tx, **−140 dBm** sens, on-module IPEX, 4.2 mA Rx. Cheaper, more sensitive and more efficient than every RFM95W path — and orderable. |
| **Ra-01H** C503593 | 1,640 pcs | **418 pcs** | Eroding. Was only ever a bench spare. |
| **RFM95W** C7279189 / C22371063 | out of stock | **absent from the catalogue entirely** | Confirmed: the flight LoRa part is a distributor buy, not a JLC line item. |
| **RAK3172-8-SM-NI** C5452091 | not evaluated | **484 pcs, $7.67** | The PRD's "RAK WisDuo" option is orderable. But it is an **AT-command module with its own STM32WLE5** — it changes the firmware architecture, not just the part. |
| **MIC29302AWD** C627907 | 3,300 | **2,649** | Slow erosion, still fine. Single-source — buy at the CDR gate. |
| **C35165** stack header | 5,300 | **8,755** | Healthy. Buy ≥ 6 samples in the Wk-1 order for the G20 stack-height measurement. |

Everything else on the list has ≥ 30 k stock. **All parts are JLCPCB Extended**
(feeder fee ≈ $3/part type) — expected for this class; the passives should be
resolved to Basic where possible. *Basic/Extended from the MCP is indicative;
confirm at order time.*

---

## 4. MCU + pin allocation — 24/30 GPIO used, 6 spare

**The MCU is a discrete RP2350A (C42411118), not a Pico 2 module.** The mission
already made this change: `hardware/design/stratos2-avionics/plan.json` and the
KiCad rebuild both carry `U1 = C42411118` with the full support chain
(`mcu_core` / `mcu_flash` / `mcu_xtal` / `mcu_boot` / `mcu_vreg` / `usb_if` /
`bench_pwr`). Only the *prose* in the avionics `spec.md` still says "Pico 2
module" — it is stale. **The Comms board copies that subsystem verbatim**, part
numbers and all, so the two boards share libraries, footprints and firmware
pinout, and neither needs a consigned hand-soldered module.

Copied blocks and their parts (all LCSC-verified on the avionics board):

| Block | Parts |
|---|---|
| `mcu_core` | U1 **C42411118** + 9 × 100 nF + 10 µF + 2 × 100 nF + 4.7 µF |
| `mcu_flash` | U6 **C32246052** W25Q32RVXHJQ USON-8 (the Pico 2 part; same 4 MB → firmware flash map unchanged) + 100 nF |
| `mcu_xtal` | X1 **C20625731** ABM8 12 MHz + 2 × 15 pF C0G + 1 k on XOUT only |
| `mcu_boot` | SW1/SW2 **C318884** + 2 × 1 k (BOOTSEL on QSPI_SS, RESET on SYS_RST_N) |
| `mcu_vreg` | L_VREG **C42411119** (orientation-marked AOTA) + 3 × 4.7 µF + 33 Ω |
| `usb_if` | J6 **C165948** USB-C + 2 × 5.1 k CC + U13 **C7519** USBLC6 + 2 × 27 Ω |
| `bench_pwr` | 2 × **C22452** SS54 + U14 **C6186** AMS1117-3.3 + bulk |

Gain over the module: **30 GPIO (GPIO0–29) instead of 26**, and no consigned part.
Costs: ~25 extra passives, all Basic-class.

### Pin map

| GPIO | pin | Function | GPIO | pin | Function |
|---|---|---|---|---|---|
| GP0 | 2 | GSM UART TX → shifter B2 | GP15 | 19 | **PPS in** (stack 25) |
| GP1 | 3 | GSM UART RX ← shifter B1 | GP16 | 27 | GSM_PWRKEY → Q2 |
| GP2 | 4 | STACK_SDA (stack 31) | GP17 | 28 | **PWR_FAIL_N in** (stack 29) |
| GP3 | 5 | STACK_SCL (stack 32) | GP18 | 29 | RST_ASSERT → Q3 → **SYS_RST_N** (28) |
| GP4 | 7 | SPI0 MISO ← LoRa 13 | GP19 | 31 | WS2812B data |
| GP5 | 8 | LORA_NSS → LoRa 15 | GP20 | 32 | GSM_PWR_EN → LDO enable |
| GP6 | 9 | SPI0 SCK → LoRa 12 | GP21 | 33 | BUZZER → Q1 |
| GP7 | 10 | SPI0 MOSI → LoRa 14 | GP22 | 34 | **ARM_N in** (stack 27) |
| GP8 | 12 | LORA_NRESET → LoRa 4 | GP23 | 35 | LVL_OE → TXS0108E OE |
| GP9 | 13 | LORA_BUSY ← LoRa 10 (BUSY/DIO1 swapped 2026-09-16, §21) | GP24 | 36 | spare |
| GP10 | 14 | **GSM_STATUS** ← SIM800C 42 (§14.1; was SD_SCK) | GP25 | 37 | spare |
| GP11 | 15 | **spare** (was SD_MOSI) | GP26 | 40 | **CAN_RX** ← U7 R *(same as Avionics)* |
| GP12 | 16 | **spare** (was SD_MISO) | GP27 | 41 | **CAN_TX** → U7 D *(same as Avionics)* |
| GP13 | 17 | **spare** (was SD_CS_N) | GP28 | 42 | ADC2 — 4V0 rail sense |
| GP14 | 18 | LORA_DIO1 (IRQ) ← LoRa 6 (swapped 2026-09-16, §21) | GP29 | 43 | spare |
| | 24/25 | SWCLK/SWDIO — **no-connect** (mission decision: USB/BOOTSEL only) | RUN | 26 | ← SYS_RST_N via R_RST |

Notes:

- **CAN sits on the same two GPIO as the Avionics board** (GP26 RX / GP27 TX), so
  the `can2040` PIO configuration is identical across the stack.
- **No microSD on this board** (user decision 2026-09-13). Logging is the Avionics
  board's job and only its job: **FR-11** (*"The **Avionics board** shall log all
  telemetry to an onboard SD-card datalogger"*), **IF-10**, and ICD §5.3 on
  PWR_FAIL_N (*"Avionics uses it to flush + close the SD log … Comms uses it to send
  a last-gasp frame"*). A card here appeared only in a stale v1.2 partitioning-table
  cell, the Comms architecture diagram and the word "logging" in `wbs.md`; the Comms
  component table in `power_comms_ics.md` never had a socket. **Removing it frees the
  whole SPI1 bus (GP10–GP13)** and retires the hazard the split-bus rule existed to
  manage — a hung card can no longer exist to block the downlink.
- **TXEN/RXEN cost nothing** — §8.1: the Ra-01SH drives its own RF switch from
  SX1262 DIO2 internally. Both pads are no-connects.
- **SIM card detect costs nothing** — §8.2: the holder's presence contact drives
  the SIM800C's own `SIM_DET` pin, not an MCU pin.
- `LVL_OE` on GP23 keeps the TXS0108E disabled until the GSM rail is up and
  `VDD_EXT` is valid, which is the datasheet's sequencing requirement.
- **RP2350 GPIOs power up pulled LOW**, so every FET gate driven from a GPIO
  (Q1 buzzer, Q2 PWRKEY, Q3 reset-assert) is off at reset, and `GSM_PWR_EN` low
  means the GSM rail starts off — both correct by construction.

---

## 5. Blocking decisions — CLOSED 2026-09-13 (user)

| | Decision | Chosen | Consequence |
|---|---|---|---|
| **D1** | EDA toolchain | **KiCad** (branch `kicad`) | Files-first chain, offline gates, no bridge. Board dir: `boards/stratos2-comms-kicad/`. |
| **D2** | LoRa radio | **Ra-01SH (SX1262), C2764087** | +2 dB Tx, +3 dB sensitivity, 1/3 the Rx current, half the price of RFM95W, and JLC turnkey. **IPEX on module → no board u.FL for LoRa.** Pin budget unchanged (7 GPIO). |
| **D3** | GSM beacon | **SIM800C on-board SMT, C2981431** | JLC assembles it. U4 (MIC29302 4.0 V) and U5 (TXS0108E) are used exactly as `power_comms_ics.md` specified. Adds J5 SIM holder + J3 u.FL + a pi matching network. |
| **D4** | ARM_N inhibit | **Hardware RF kill + firmware** | Q4/Q5 (AO3400A) + 2 × 10 k: an N-FET inverter makes `/ARM`, which holds Ra-01SH `NRESET` low **and** forces MIC29302 `EN` low. A safed stack has no powered transmitter even with a hung MCU. |
| **D4b** | Level shifter | **TXS0108E kept** | Spec'd part, $0.23; spare channels are free bring-up headroom. |

### REG-2 — CLOSED by the user, 2026-09-13

> **User decision:** *"just choose whatever would work from JLCPCB. At this
> moment, I do not care about the CE mark as long as the Ra-01SH."*

So the **Ra-01SH (C2764087) is the flight LoRa part**, selected on availability
and engineering merit, and the pre-certified-module argument in PRD REG-2 is
**not** a constraint on this board. The band itself is unaffected: 865–867 MHz
stays licence-exempt in India under the WPC Exemption Rules 2021 (≤ 1 W Tx /
4 W ERP / 200 kHz), which is a *band* permission, not a *module* permission.

**Flag upstream:** `prd_systems_engineering_plan.md` REG-2 and
`power_comms_ics.md` §3 both still assert the inherited-ETA strategy and name
RFM95W / RAK WisDuo. Those documents now disagree with the built board and should
record this decision.

Escalation candidates for the source docs (all discovered here, none decided here):

1. `power_comms_ics.md` §2 should record **SIM800C is back in stock** — it was
   written off as NRND and the whole "consigned breakout" plan follows from that.
2. `stack_bus_icd.md` should note that **local bulk ahead of each board's
   regulators is mandatory**, not optional (§6.2 below).
3. `hardware_gap_analysis.md` **G4** should say the ARM_N inhibit is a *hardware*
   requirement; as written it is satisfiable in firmware alone, which defeats an
   RBF pin.
4. The **avionics KiCad rebuild has no mounting holes** (§1).

---

## 6. Design decisions already made here (flag at review)

1. **Power domains** — Pico VSYS ← stack **+5 V**; LoRa, CAN transceiver, level
   shifter B-side, microSD and all pull-ups ← stack **+3V3**; Pico's `3V3_OUT`
   feeds nothing. Same rule as Avionics decision 2 (avoids loading the module
   regulator).
2. **Local 5 V bank ahead of the LDO — RESTATED 2026-09-13, see §15.** The GSM burst
   is 2.1 A at 12.5 % duty. The old wording ("without local bulk that pulse is drawn
   through the stack connector") was **backwards**: a 470 µF electrolytic is 0.68 Ω
   of ESR, a *higher* impedance path than the connector, and the pulse averages only
   66 mA per +5V contact against the ICD's 2 A — 30× margin, so there is no connector
   problem to solve. The bank's real job is to **cover the PDB buck's loop-response
   window** and keep the high-frequency edge current in a small loop next to the
   radios. That needs **low ESR and ~45 µF**, not millifarads: fitted as
   **3 × 22 µF 25 V X7R 1210 at the LDO input** (C_LDOI3/4/5, ~49.5 µF effective
   after DC-bias derating). C_5VB's 470 µF stays as slow bulk. The rail itself is a
   **PDB** responsibility — §15.5 carries the ICD requirement that states it.
3. **GSM VBAT bulk = 100 µF TANTALUM (ESR ≈ 0.7 Ω) + 10 µF**, at the module
   pins, on the **TOP** face (Comms is the top board; height is free there and
   nowhere else in the stack). **Revised 2026-09-13** from "≥ 1000 µF" — both
   datasheets specify ESR, not capacitance, and a low-ESR ceramic bank would
   destabilise the LDO. See §9.2.
4. **MIC29302 thermal**: P_D = I × (1.05·V_IN − V_OUT) = **2.5 W** at the 2 A
   burst — not 2 W; ground current adds 5 % (G5). TAB pour ≥ 100 mm² of 2 oz
   copper equivalent + thermal vias, sized per `spreadergen.py` at stage F.
5. **WS2812B VDD straight off +5 V**, no series diode — carrying over Avionics
   decision 3 (V5 datasheet gives V_IH = 2.7 V absolute, which 3.3 V clears).
6. **No SWD header.** Following Avionics decision 18 (user, 2026-08-23: *"I
   don't need any SWD debug access in any case. I will be using it via USB
   only."*): USB/BOOTSEL UF2 flashing only. **Note the fallback this decision
   was originally written against does not exist here** — Avionics inherited a
   Pico module's own SWD pads 41–43, whereas U1 on this board is a discrete
   RP2350A in QFN-60 and `SWCLK`/`SWDIO` (pins 24/25) are hard `nc_pins`. So a
   board that will not enumerate over USB has **no recovery path at all**. The
   decision stands until the owner revisits it; the cost of revisiting is two
   0.5 mm test pads and zero BOM lines. (G11
   is satisfied by test pads + the module pads, not a 2×5 connector.)
7. **CAN split termination FITTED and jumper-selected**, 2 × 60.4 Ω + 4.7 nF behind
   **JP_T1/JP_T2 normally-open solder jumpers** (user 2026-09-13, matching Avionics).
   ICD §6: *"Fit the parts on all three boards but DNP on Avionics, so any board can
   become an end if the stack order ever changes."* The jumpers make that reversible
   with an iron rather than a rework station. **Polarity differs by board and it
   matters: Avionics ships OPEN (mid-stack), Comms ships BRIDGED (bus end).** An
   unbridged pair here leaves the bus terminated at one end only — caught by the
   standard bring-up check, ~60 Ω across CANH/CANL (120 Ω means a jumper is open).
   This is a **stage-H silkscreen item** and an assembly-note item, not just a plan entry.
8. **Recovery buzzer sized for the job, not for the footprint** (2026-09-13). The
   MLT-8530 was **min 80 dB at 10 cm** — and that figure is quoted at *5 Vo-p, above
   its own 4.5 V maximum*, so driven correctly from +3V3 it was quieter still, and it
   was rated **−20 °C** on a vehicle that lands cold. **TMB12A05**: **≥95 dB at 10 cm**
   at its rated 5 V, **−40…+85 °C**, ≤30 mA. Of every LCSC buzzer examined it was the
   only one rated below −20 °C, and it is also the loudest and the best stocked
   (172 k). **+15 dB is ~5.6× the sound pressure — it multiplies the radius at which a
   searcher hears it by the same factor**, which is the whole point of G6.
   It is **active** (internal oscillator), so firmware holds GP21 high and that is the
   whole driver — no 2.7 kHz PWM, and none of the 8530's failure mode where a DC-on
   level sinks 206 mA through a 16 Ω coil and cooks it. Polarity verified from the
   symbol **pin names**, not pin order: BZ1.1 = "+" → **+5V**, BZ1.2 → Q1 drain,
   D_BZ SS54 anode (pin 1 = A) on the drain and cathode (pin 2 = K) on +5V.
   **Open mechanical item — the acoustics, not the part.** The payload cabin is
   sealed and insulated (§6.9), and a buzzer sealed inside a foam box loses far more
   than the 15 dB just bought. The φ2 mm sound hole in the TMB12A05's top face needs
   an **acoustic path out of the cabin** — a small vented port over the buzzer, meshed
   or membraned against water ingress. Without one the part choice is wasted. This is
   an enclosure task, not a PCB task, and it is **not yet in any document**.
9. **v1.5 CAN redundancy bond**: 21→17 and 22→18 tied at J1 on this board. One
   transceiver, one termination scheme, no second PESD1CAN.
10. **SIM holder = flip-top, not push-pull.** C720512 (SMN-305-ARP7) clamps the
   card under a hinged metal cover and carries a card-detect switch; a push-pull
   detent can eject under descent shock. Its rating is −30…+80 °C (drawing note 3.7; §6.10 said −25…+85 °C, which overstates the top end) against the
   board's −40 °C parts — **accepted** because the cabin is insulated to
   ~10–15 °C (PRD risks R1/R2 retired). If the thermal case tightens, the
   −40 °C alternate is C266889 (SMN-304, push-pull, no card detect). Glue the
   cover at assembly, same rule as the u.FLs (G19).
11. **GSM RF path**: SIM800C's RF pad → 50 Ω controlled-impedance trace → pi
   matching network (3 placeholders, populate after a VNA sweep) → J3 u.FL.
   Keep it short, on the board edge, over an unbroken ground plane.
12. **ARM_N hardware kill (D4) topology**: `ARM_N` → gate of Q4 (drain = `/ARM`,
   10 k pull-up to +3V3, source GND). ARM_N high (armed) ⇒ Q4 on ⇒ `/ARM` low
   ⇒ nothing inhibited. RBF jumper in (ARM_N low) ⇒ Q4 off ⇒ `/ARM` high ⇒
   Q5 pulls Ra-01SH `NRESET` low **and** pulls MIC29302 `EN` low. Both radios
   are unpowered/held in reset with no firmware involvement.

---

## 7. Pipeline state

- [x] Requirements + mechanical constraints extracted (this file)
- [x] JLCPCB availability swept for every core part (2026-09-13)
- [x] **D1–D4 answered by the user** (2026-09-13: KiCad / Ra-01SH / SIM800C on-board / hardware ARM kill)
- [x] REG-2 — closed by the user 2026-09-13 (Ra-01SH stands; CE pedigree not a gate)
- [x] Component review against primary datasheets (§9); 34 rules → `knowledge/component-layout-rules.json`
- [ ] Confirm on a Wk-1 **sample** that the Ra-01SH carries its IPEX connector (§9.5), alongside the G20 stack-height measurement
- [x] Ra-01SH footprint checked against the manufacturer land pattern and **corrected** — 55 % → 99 % pad coverage (§9.5)
- [x] SIM800C footprint measured against the vendor land pattern — deviates, **not changed, needs your call** (§9.9)
- [x] SIM800C **keep-out area** found (1.05 × 4.95 mm) — absent from the JLC footprint, must become a coppergen keep-out at stage F (§9.10)
- [ ] Measure the MIC29302 / TXS0108E / SIM-holder footprints (standard packages, lower risk)
- [x] `plan.json` — 22 blocks, 120 parts, 80 nets, 63 dispositioned no-connects
- [x] `kicadlib fetch` → `schlayout` → `schgen_k` — **netlist == plan (80/80), ERC 0 errors** (§10)
- [x] SIM800C footprint corrected to the vendor land pattern (§9.9)
- [ ] SIM800C keep-out geometry — **BLOCKS stage F**, needs the vendor DXF or a sample (§9.10)
- [ ] avionics mounting holes — awaiting approval for the clear-and-redraw (§1)
- [>] **stage B (placement)** — USER places and locks the fixed parts first

*Stage A · 2026-09-13 · Constellation Aerospace.*

---

## 8. Datasheet-verified circuit facts (read from the PDFs, not from the spec fields)

Sources cached in `datasheets/`: `ra-01sh.pdf` (Ai-Thinker Ra-01SH V1.1, 15 pp) and
`sim800c.pdf` (SIM800C_Hardware_Design_V1.05, 53 pp). Figures were **rendered and
read visually** (`datasheet.py render`), not reconstructed from extracted text.

### 8.1 Ra-01SH — two corrections to what the catalogue says

| Claim | Source | Verdict |
|---|---|---|
| "Antenna Type: IPEX interface" | JLC/LCSC spec field | **Incomplete.** p9 photo + dimension drawing: the module has an **on-module IPEX connector** (top-left corner, 1 × 1.5 mm from the edge) **and** a castellated **ANT pad on pin 1**. Both are the same RF node. |
| TXEN (5) / RXEN (11) need host GPIO | inferred from pin names ("射频控制端口" = RF control port, p10) | **False — they are already driven.** The module's internal schematic (p11) wires **DIO2 → R8 (0 Ω) → TX_EN**, with Q1 inverting it to RX_EN/CTRL. The note on the figure reads *"DIO2 = 1, CTRL = 0, RFC to RF1 Tx Mode / DIO2 = 0, CTRL = 1, RFC to RF2 Rx Mode"*. |

**Consequences, both of which change the design:**

- **No board u.FL for LoRa.** Use the module's own IPEX; leave **pin 1 (ANT) a
  no-connect** and keep board copper off it. Feeding via pin 1 instead would leave
  the module's unmated IPEX as an RF stub on the same node. Place the module near
  the board edge and adhesive-anchor the coax right at the module (G19) — the
  module-mounted IPEX is the mechanically weaker end of that cable.
- **TXEN and RXEN are no-connects.** Firmware calls the SX1262
  `SetDIO2AsRfSwitchCtrl` and the RF switch follows. **This frees 2 GPIO** that an
  earlier draft of §4 had spent on them.
- DIO3 (pin 8) is free — the module uses a plain crystal (Y1, p11), **not a TCXO**,
  so DIO3 is not the TCXO supply. No-connect.
- Radio nets: NSS 15, SCK 12, MOSI 14, MISO 13, RESET 4, BUSY 10, DIO1 6 (IRQ),
  3.3V 3, GND 2/9/16.

### 8.2 SIM800C — the numbers that bind the power design

From §4.1 / Figures 8–10 (p18) and §4.8 / Figures 31–32 (p30–31):

- **VBAT = pins 34, 35; GND = 36, 37. VDD_EXT = 2.8 V** in normal operation — this
  is the level-shifter's `VCCA` source, confirming the TXS0108E arrangement.
- **Burst is 2 A for 577 µs every 4.615 ms.** Datasheet bypass is
  **C_A = 100 µF tantalum (ESR 0.7 Ω) + C_B = 1–10 µF**, which holds the VBAT drop
  to **≤ 350 mV**. The v1.3 doc's "≥ 1000 µF" is conservative, not wrong — but the
  ESR number is the one that actually matters, so specify a low-ESR part.
- **VBAT must never fall below 3.0 V** or the module shuts down. Against a 4.0 V
  rail and a 350 mV drop that is 650 mV of margin — which is exactly why the local
  5 V bulk (§6.2) is mandatory, not optional: without it the 2 A pulse is pulled
  through the stack connector.
- **VBAT traces ≥ 60 mil (1.52 mm).** Total source impedance to the VBAT pins
  < 150 mΩ. LDO and bulk caps as close to the module as the layout allows.
- **SIM interface** (Table 15): SIM_VDD 18, SIM_DATA 15, SIM_CLK 16, SIM_RST 17,
  SIM_DET 14. Powered from the module's own internal regulator.
- **SIM reference circuit (Figure 31, 8-pin holder)** — reproduce exactly:
  - **51 Ω series** in SIM_RST, SIM_CLK, SIM_DATA (ESD hardening)
  - **22 pF to GND** on each of those three, module side (RF ingress)
  - **100 nF on SIM_VDD**, close to the holder
  - **4.7 k from VDD_EXT to SIM_DET**, with the holder's presence switch pulling it
  - **ESD array, parasitic C ≤ 50 pF** (datasheet names ESDA6V1-5W6)
  - **SIM_DET comes from the holder, not from an MCU pin** — our J5 (C720512) has
    the `SW` presence contact, so card detection costs zero GPIO and is read with
    `AT+CSDT` / `AT+CPIN`.
- **SIM layout rules**: holder far from the GSM antenna, SIM traces away from RF /
  VBAT / high-speed lines, as short as possible, holder GND straight to main ground.

### 8.3 Items from this section — now closed

- MIC29302 `V_ref` **confirmed 1.240 V** (§4.4 Eq. 4-1). But the divider is NOT
  22.1 k / 10 k: the same datasheet's §4.3 forces it to carry the regulator's
  10 mA minimum load, so it is **220 Ω / 100 Ω** (as built; 274/124 was the draft value, see §12.1 N1). See §9.1.
- SIM800C GSM antenna interface **read** (§4.9, Figures 37–38): pi network with
  R101 = 0 Ω series and C101/C102 shunts unpopulated, a bidirectional TVS, 50 Ω
  controlled impedance, connector as close to pin 32 as possible. See §9.6.
- SIM800C `NETLIGHT` (41) / `STATUS` (42): **not wired.** Network and boot state
  are polled with `AT+CREG?` / `AT+CPIN`, and §9.7 makes the boot timing a firmware
  contract instead. That is what buys the spare GPIO.

## 9. Component review — what the datasheets changed (2026-09-13)

Every part on the BOM was read at the primary source, not at the catalogue. The
reusable half of this now lives in `knowledge/component-layout-rules.json`
(**34 new rules across 5 components, every one carrying a verbatim quote**);
this section is the board-specific consequence. Rule ids below are that file's.

### 9.1 Corrections to what an earlier draft of this spec said

| Was | Is | Rule |
|---|---|---|
| GSM LDO feedback divider ≈ 22.1 k / 10 k | **220 Ω / 100 Ω (E96 1 %; draft said 274/124, corrected §12.1 N1)** | `MIC29302-MIN-LOAD-DIVIDER` |
| LDO output bulk "≥ 1000 µF", type unspecified | **Tantalum or aluminium electrolytic — never an all-ceramic/polymer bank** | `MIC29302-COUT-NEEDS-ESR` |
| LDO dissipation 2 W | **2.5 W** (ground current adds 5 % of I_OUT) | `MIC29302-PD-EQUATION` |
| LDO dropout ≈ 450 mV | **560 mV typical at full load** | `MIC29302-DROPOUT` |
| LoRa TXEN/RXEN cost 2 GPIO | **0 GPIO** — DIO2 drives them inside the module | `RA01SH-DIO2-DRIVES-RFSWITCH` |
| Board u.FL needed for LoRa | **Not needed** — module carries its own IPEX | `RA01SH-ANT-DUAL-PORT` |
| SIM card detect costs an MCU pin | **0 GPIO** — holder `SW` → SIM800C `SIM_DET` | `SIM800C-SIM-SUPPORT` |

**The divider is the one that would have shipped wrong.** A 22.1 k / 10 k divider
is textbook-correct for almost any modern LDO and draws 124 µA. The MIC29302A
needs **10 mA of minimum load or its output rises**, and the datasheet explicitly
says to size the feedback divider to carry it. The SIM800C sleeps at about 1 mA,
so nothing else on that rail guarantees the load. 220 Ω / 100 Ω draws 12.4 mA and
sets V_OUT = 1.240 × (1 + 220/100) = **3.968 V** (worst case 3.81–4.14 V with V_ref 1.215–1.267 and ±2 % resistors, inside the SIM800C 3.4–4.4 V window).

### 9.2 The GSM power chain, sized against both datasheets

The LDO and the module happen to constrain the same capacitor from opposite
directions, and they agree:

- MIC29302A: *"extremely low-ESR capacitors may contribute to instability …
  Tantalum capacitors are recommended"*
- SIM800C: *"C_A = 100 µF tantalum capacitor (ESR = 0.7 Ω)"*, which is what holds
  the burst droop to 350 mV.

⇒ **One 100 µF tantalum (ESR ≈ 0.7 Ω) + one 10 µF at the VBAT pins satisfies
both.** A low-ESR ceramic bank of the same capacitance satisfies neither.

Headroom, worked against the real dropout:

| Condition | 5 V rail | Available after 560 mV dropout | vs 3.98 V target |
|---|---|---|---|
| Nominal | 5.00 V | 4.44 V | **+460 mV** ✓ |
| 5 % low | 4.75 V | 4.19 V | **+210 mV** ✓ |
| Rail sags to | **4.54 V** | 3.98 V | **0 — regulation lost below this** |
| SIM800C shutdown | rail at 3.56 V | 3.00 V | the module's own floor |

So the failure mode between 4.54 V and 3.56 V is *loss of regulation*, not
shutdown — the 4 V rail simply tracks the 5 V rail down. That is a wide margin,
**but it is only wide because of the local bulk**: without it the 2 A / 577 µs
pulse is drawn through the stack connector and the PDB's buck (§6.2).

Other bindings: **VBAT copper ≥ 60 mil (1.52 mm)** and source impedance
< 150 mΩ (`SIM800C-VBAT-TRACE-60MIL`); LDO **TAB needs ≥ 100 mm² of 2 oz copper**
for the datasheet θ_JA — on JLCPCB's 1 oz outer layer that means more area plus
thermal vias into an inner plane (`MIC29302-COPPER-AREA`).

### 9.3 Level shifter — the pull-down that is not optional

`TXS0108E-OE-PULLDOWN`: OE must sit on a **pull-down to GND** and must not be
raised until both V_CCA (2.8 V from `VDD_EXT`) and V_CCB (3V3) are stable. An MCU
GPIO alone does **not** satisfy this — an RP2350 pin is high-Z until firmware
configures it, so OE would float through reset. Add **R_OE = 4.7 k to GND** (not 10 k: <= 8.2 k per the RP2350 pad erratum, owner 2026-09-14) with
GP23 driving it high later.

`TXS0108E-NO-EXTERNAL-PULLS`: no external pull-ups or pull-downs on the A/B
lines. The internal smart pull-up is 4 kΩ while driving high, and an external
pull-down divides against it: V_OH = V_CC × R_PD/(R_PD + 4 kΩ).

`TXS0108E-SHORT-TRACES`: the one-shot holds ~30 ns, so the round-trip reflection
delay on a shifted line must be shorter than that — a **placement** constraint,
not a routing one. Keep U5 physically between the MCU and the GSM module.

### 9.4 CAN — filling a gap in the knowledge base

`knowledge/component-layout-rules.json` previously recorded *"SN65HVD230: No
layout prose extracted"*. Section 13.1 is now fetched and quoted; seven rules
added. The two that bind placement here:

- **Protection at the connector**, i.e. D1 (PESD1CAN) hard against J1, so
  transients never enter the board.
- **Protection components ordered ALONG the signal path** — J1 → PESD1CAN →
  split termination → U7 in a line. Do not hang the TVS off a stub.
- Plus: **two vias minimum** on the VCC/GND of every bypass cap and protection
  device.

**Decision — Vref (pin 5) is left FLOATING on this board.** TI permits tying it
to the split-termination centre tap, but this stack has *two* terminated ends
(PDB and Comms) and two Vref outputs each driving their own tap would put two
V_CC/2 sources on one common-mode node. The transceivers already bias the bus.
Recorded rather than defaulted: `HVD230-VREF-PIN5`.

### 9.5 LoRa — the antenna port decision

`RA01SH-ANT-DUAL-PORT`: the module carries **both** an on-module IPEX and a
castellated ANT pad on pin 1, on the same RF node. Feeding pin 1 leaves the
unmated IPEX as a stub.

**Decision: use the module's IPEX. Pin 1 stays a no-connect, with a DNP pi +
u.FL footprint on the board as a hedge.** The footprint costs board area and zero
BOM; if a sample turns out not to carry the connector, populate the pi (0 Ω
series, shunts DNP) and the u.FL without a respin. **Confirm on a real sample in
the Wk-1 order** — the same gate as the G20 stack-height measurement.

Also binding: **10 µF + 100 nF at pin 3** (`RA01SH-SUPPLY-DECAP`, 140 mA Tx peak)
and antenna away from metal.

#### Footprint — checked, and it did not comply. Fixed.

`RA01SH-FOOTPRINT-NO-INSET` says PCB pads may extend outward but **must never be
inset** relative to the module's pads. Measured against the manufacturer's land
pattern (§6.2, p12: 16.0625 × 17.0 mm body, pads 2.2620 × 1.0000, pitch 2.0,
**pad centres 13.8284 apart** → each pad spans |x| = 5.7832…8.0452):

| | inner edge \|x\| | outer edge \|x\| | coverage of the module pad |
|---|---|---|---|
| Manufacturer | 5.7832 | 8.0452 | — |
| **JLC as fetched** (2.4 × 1.2 at ±8.0) | **6.8000** | 9.2000 | **55 %** |
| **Corrected** (3.4 × 1.2 at ±7.5) | **5.8000** | 9.2000 | **99 %** |

As fetched, the land sat **1.086 mm outboard** of the manufacturer's and left the
inner **1.02 mm of every module pad with no copper under it**. It would have
soldered — a castellated module with a large external fillet usually does — but it
is not the land the vendor specifies, and the deviation is invisible once the
module is on the board.

The fix keeps the outer edge (so the external fillet and the courtyard are
untouched) and extends each pad **inward** by 1.0 mm. It strictly *adds* copper;
nothing moved outward. Original kept beside it as
`WIRELM-SMD_RA-01SH.kicad_mod.jlc-original` for audit.

### 9.6 Support-circuit completeness (the parts that are not optional)

Reproduced from the vendors' own reference circuits, not invented:

| Block | Required parts | Source |
|---|---|---|
| SIM card | 3 × 51 Ω series (RST/CLK/DATA) · 3 × 22 pF to GND · 100 nF on SIM_VDD at the holder · 4.7 k VDD_EXT→SIM_DET · ESD array with C_par ≤ 50 pF | SIM800C §4.8.2 Fig. 31 |
| GSM antenna | pi footprint: R101 = 0 Ω series, C101/C102 shunts **DNP** · bidirectional TVS at the antenna side · 50 Ω controlled impedance throughout · connector as close to pin 32 as possible | SIM800C §4.9 Fig. 37–38 |
| GSM power-on | N-FET pulling PWRKEY low. **No external pull-up** — internally pulled to 3 V | SIM800C §4.2.1 |
| LDO input | 0.1 µF IN→GND (the rail arrives through a stacking connector = high AC impedance) | MIC29302A §4.1 |
| Level shifter | 4.7 k pull-down on OE · 100 nF at V_CCA and V_CCB | TXS0108E §8.3, §8.4.1 |
| LoRa | 10 µF + 100 nF at pin 3 | Ra-01SH p11 |
| CAN | PESD1CAN at J1 · split term 2 × 60.4 Ω + 4.7 nF (**fitted**, bus end) · R_RS = 0 Ω to GND | SN65HVD230 §13.1 |

### 9.7 Firmware contract (hardware-imposed, not a preference)

`SIM800C-BOOT-TIMING` — the GSM bring-up sequence is a *timing* spec:

1. Enable the 4 V rail; **VBAT stable for > 1.5 s** before anything else.
2. Pull PWRKEY below 0.7 V for **> 1 s**, then release.
3. `VDD_EXT` (2.8 V) appears **> 55 ms** later.
4. Only now raise `LVL_OE` (GP23) — V_CCA is the thing that was missing.
5. `STATUS` asserts **> 3 s** in. **The serial port is undefined until then** —
   do not send AT commands before it.

`RA01SH-DIO2-DRIVES-RFSWITCH` — firmware must call the SX1262
`SetDIO2AsRfSwitchCtrl`, or the RF switch never changes state and the radio
appears dead on transmit with no hardware fault to find.

`GP28-ADC-ONLY` — `VSENSE_4V0` presents a 5 kΩ Thevenin at ~2.0 V, which is
inside the RP2350's undefined logic band (V_IL 0.99 V / V_IH 2.31 V). Firmware
must call `adc_gpio_init(28)` (input-enable clear, both pulls off) **before any
conversion**. Leave the digital input buffer enabled and RP2350-E9 applies
(`rp2350a.pdf` p1351: the pad sources *"typically around 120 μA"* and holds
itself near 2.2 V) — 120 µA into 5 kΩ is **+0.6 V of error** on the rail
reading, which is a wrong answer rather than an obvious failure.

`SIM800C-CARD-DETECT-IS-OFF-BY-DEFAULT` — J5's card-detect switch is wired
(switch common on `SIM_DET`, the other blade on GND: closed WITH card, per the
SMN-305-ARP7 drawing), but the SIM800C ignores it until firmware issues
**`AT+CSDT`**, and the same command sets the expected polarity. Card presence
reads as "no card" until then, with nothing in hardware to show for it.

### 9.8 Parts still to review at this depth

Not yet read at primary source for this board, because they are carried over
unchanged from the Avionics board where they were already reviewed: RP2350A (16
rules already in the knowledge file), W25Q32RVXHJQ (USON-8, since 2026-09-16), ABM8 12 MHz crystal,
AOTA-B201610S3R3 inductor, USB-C + USBLC6, AMS1117-3.3, WS2812B, microSD socket,
PESD1CAN, AO3400A, C35165 stack header. The MLT-8530 buzzer and the SMN-305-ARP7
SIM holder have no layout-critical content beyond what §6.9 records.

### 9.9 The SIM800C footprint — measured, deviated, and CORRECTED to the vendor land on 2026-09-16 (§21; the table below is the pre-correction measurement)

Same check as §9.5, on the other module. Manufacturer land pattern is
SIM800C_Hardware_Design_V1.05 Figure 4 (p16):

| | Manufacturer Fig. 4 | JLC `GSM-SMD_42P-L17.6-W15.7-P1.10-TL` | |
|---|---|---|---|
| Pad count | 42 | 42 | ✓ |
| Pitch | 1.10 mm | 1.10 mm | ✓ |
| Module area (silk) | 15.70 × 17.60 | 15.85 × 17.75 | ✓ |
| Pad size | **0.80 × 1.60** | **0.616 × 1.933** | ✗ 23 % narrower |
| Overall pad extent | **18.70 × 20.60** | **16.20 × 18.10** | ✗ 0.59 mm inboard all round |
| External solder fillet | ~1.5 mm | **~0.83 mm** | ✗ 45 % less |
| Overlap with the vendor pad | — | **63 %** | |

The vendor puts the land almost **entirely outside** the module body — its pad
inner edge sits 0.10 mm inside the 15.70 mm module area, so nearly all the solder
is an inspectable external fillet. JLC's land straddles the edge instead: more
copper under the body, 45 % less fillet outside it.

It will solder. But **external fillet length is what survives vibration and
descent shock**, and this is a 2 A RF module on a payload whose design case is
chute-opening shock (G19).

**I have NOT changed it.** The Ra-01SH fix only added copper inward, under the
body, exactly to the vendor's line — risk-free. Matching Figure 4 here means
moving 42 pads *outward* **and** widening them from 0.616 to 0.80, which cuts
pad-to-pad clearance from 0.484 mm to 0.30 mm. That is a real DFM trade, so it is
yours to call, not mine.

If you want it, the geometry is already worked out — a one-command change:

- side columns: extend the outer edge to \|x\| = 9.35 (span 6.824 → 9.35, length
  2.526, centre 8.087)
- top/bottom rows: extend the outer edge to \|y\| = 10.30 (span 7.775 → 10.30,
  length 2.525, centre 9.0375)
- pad width 0.616 → 0.80 on all 42 (vendor value; leaves the vendor's own 0.30 mm gap)

### 9.10 A keep-out nobody would have caught

Figure 4 also declares a **KEEP-OUT AREA under the SIM800C: a 2.15 × 4.95 mm rectangle whose outer edge is 1.05 mm inboard of the right-hand pad column's centreline (pad centre at 18.70/2 − 0.80 = 8.55 from the module axis, so x 5.35..7.50; y −7.93..−2.98, spanning pins 30–33 beside GSM_ANT).** No board copper
there. (The first reading, "1.05 × 4.95, 2.15 from the centreline", mis-read the dimension chain; the coppergen zone applied on 2026-09-16 was 1.0 mm too far inboard until the board-verifier re-read the figure — §21.)


**The fetched JLC footprint declares no keep-out at all**, so a ground pour will
flood straight through it and no gate in this toolchain will say a word. Recorded
as `SIM800C-KEEPOUT-AREA` and it must become a `coppergen` keep-out at stage F,
re-verified after every repour.

### 9.11 The general lesson, recorded in the knowledge base

Two module footprints checked against their datasheets in one sitting; **both
deviated** — Ra-01SH at 55 % pad coverage, SIM800C at 63 % with half the specified
fillet. Neither is broken; neither is the vendor's drawing; nothing in the
toolchain compares them. Logged in `knowledge/component-layout-rules.json`
`_gaps._fetched_footprints_are_not_vendor_land_patterns`:

> **Measure every MODULE footprint against its datasheet land-pattern figure
> before placement.** The deviation is invisible once the part is on the board.

Still unmeasured on this board: MIC29302 (TO-252-5), TXS0108E (TSSOP-20) and the
SIM holder. Those are industry-standard packages where the library pattern is far
more likely to be right, so they are lower priority than the two modules were —
but they are not yet checked, and this section does not claim they are.

---

## 10. Stage A — schematic drawn and verified (2026-09-13)

**`stratos2-comms-kicad.kicad_sch`: 120 parts, 628 wires, 142 labels, 98 junctions.
Netlist == plan on all 80 nets. ERC 0 errors.**

Chain: `plan.json` → `schlayout` (self-check PASS) → `schgen_k` (draws, then proves
the drawn sheet against the IR with `kicad-cli`).

Before the first draw, a standalone check confirmed **every pin of all 120 parts is
either on a net or in `nc_pins`** — nothing floating by omission. It caught two
missing GND pins on the PWRKEY driver.

### 10.1 Three defects the gates caught — all real, all fixed

| # | What | How it was found | Fix |
|---|---|---|---|
| 1 | A GND wire ran **through D1 pin 1 (CANH)** | schgen_k's pin-crossing check refused to write the sheet | Moved D1 (PESD1CAN) from `stack_if` into `can_xcvr`. Its PCB placement rule is unchanged — `HVD230-PROTECTION-AT-CONNECTOR` still puts it at J1 on the board |
| 2 | **+5V and GND shorted** | netlist-vs-plan diff: GND came back empty, +5V had every pin | The 470 µF electrolytic **C335982 has VERTICAL pins**, unlike every other cap on the board, so the passive-row solver drew its two stubs collinear and they merged. Swapped to **C2858856** (RVT470UF10V67RV0159, 48 k stock, horizontal pins) |
| 3 | 2 ERC errors, `pin_not_driven` on the USB ESD array | `kicad-cli` ERC | The JLC symbol declares **all six USBLC6 pins as `input`**; they are passive on a bidirectional TVS. Corrected in this board's library |

Defect 2 is the one worth remembering. It was invisible in the plan, invisible in
the IR, and produced a **schematic that looked fine** — a 470 µF cap between two
rails. Only the netlist comparison caught it. *A vertically-pinned two-pin symbol
in a horizontal passive row overlaps its own stubs.* A scan of the whole library
found **exactly one** such part; it is now out of the design.

Defect 3 also affects the Avionics board — it carries the same unmodified symbol,
so its ERC has the same two false errors. **Flag upstream.**

### 10.2 Gate results

| Gate | Result |
|---|---|
| IR / plan validity (`schplan` self-check) | **PASS** |
| sheet in sync with what was written | **ok** — 0 un-absorbed edits |
| ERC (`kicad-cli`) | **ok** — 0 errors, 204 warnings |
| library parts validated (pins vs pads, courtyard, 3D) | **ok** — 22 parts, 0 errors, 23 warnings |
| interface support-circuit completeness | **2 errors — accepted, see below** |
| "IR/plan validity + solver regression" | **FAIL — mis-scoped**, wants a `.kicad_pcb` (a stage-B artifact) |

**The 204 ERC warnings are library pin-type noise**: 201 are "Pins of type
Unspecified and Power input are connected" — JLC symbols declare most pins
`unspecified`, so every power-symbol connection warns. 3 are 0.1 mm solver stubs.
Neither affects connectivity; the netlist matches exactly.

**The 2 circuitcheck errors are correct by design.** `I2C-PU-PRESENT` on
`STACK_SDA`/`STACK_SCL`: there are no pull-ups on this board because
`stack_bus_icd.md` v1.5 §6 says *"4.7 k pull-ups on the PDB only — no other board
fits them"* and *"Duplicating them on the other boards over-loads the nets."*
Fitting them here would violate the ICD. Recorded in `build-state.json` via
`boardstate advance --force`, not silently waived.

### 10.3 The gate found three genuine gaps — added

- **C_VBUS 4.7 µF** on `VBUS_USB` — there was no bulk at the USB connector.
- **C_VCCA2 10 µF** on `VDD_EXT` — the level shifter's V_CCA reference had only
  100 nF.
- **TP_1V1 and TP_VDDEXT** — those two rails had no test point. All rails now do.

### 10.4 Manual checks, dispositioned

| Check | Disposition |
|---|---|
| ~~`SD-ESD`: microSD lines have no ESD array~~ | **Moot** — the microSD was removed 2026-09-13 (§4). |
| `DRV-OD-PULLUP`: `PWR_FAIL_N`, `SYS_RST_N` have no on-board pull-up | **Correct.** ICD §6 gives both to the PDB. |
| `SYS-ICD-LEDGER`: the ICD must name the owner for the 8 stack signals | **Satisfied** — `stack_bus_icd.md` v1.5 §6 names every one. |
| `LED-WS2812-VIH` | **Resolved** by Avionics decision 3: the V5 datasheet gives V_IH = 2.7 V as an absolute, which 3.3 V clears at V_DD = 5 V. |
| `USB-*` rules | 27 Ω series ✓, USBLC6 ESD ✓, CC pulldowns 2 × 5.1 k ✓, VBUS cap ✓ (added, §10.3). |
| `RF-DCBLOCK` info on J3 | Expected — passive antenna, no bias tee. |

### 10.5 Verified by eye, not by inference

Polarised parts cannot be trusted to a pin number, so the drawn sheet was
rendered and looked at:

- **C_VB_A1/A2** (100 µF tantalum): the symbol's **+** plate goes to **+4V0**, the
  plain plate to GND. Correct.
- **C_5VB** (470 µF electrolytic): the **+** plate goes to **+5V**, the curved
  (negative) plate to GND. Correct.
- **U4 TAB** (pin 6) → GND. Correct.

### 10.6 Known cosmetic issue

On the rendered sheet, **reference designators and value strings overlap** on
rotated passives (`C_5VB` prints over `RVT470UF10V67RV0159`). It does not affect
netlist, ERC or fabrication, but it makes a human review harder. The Avionics
sheet has the same trait, so it is a generator-wide presentation issue rather
than something about this board.

Also: the sheet's `paper` is tagged **A3 while the content spans 756 × 2576 mm**,
so a straight `kicad-cli` PDF/SVG export clips to a nearly empty A3 frame. The
Avionics sheet is the same (785 × 2901 mm on A3). eeschema's canvas is unbounded
so this is invisible in normal use — but to export the whole sheet the paper must
be re-tagged first (see the deliverables in §11).

---

## 11. How to look at it

**The live panel is the answer: `http://localhost:3838`.** Added 2026-09-13
(`.claude/scripts/kicadpreview.py`) — schematic and board in one page, rebuilt
whenever the files change, so you can watch the board while the agent works.
Bootstrap starts it, and VS Code opens it in Simple Browser at folder-open.

| Want | Do this |
|---|---|
| **Watch it change, live** | `http://localhost:3838` — Schematic / Board tabs, scroll to zoom, drag to pan, Fit button. Restart it with `python .claude/scripts/kicadpreview.py` |
| **A frozen copy to scroll/zoom** | open `outputs/stratos2-comms/2026-09-13/stratos2-comms-schematic.pdf` |
| Same thing in a browser tab | `outputs/stratos2-comms/2026-09-13/stratos2-comms-schematic.svg` |
| Board dashboard (build state, ERC, BOM, gates) | `outputs/stratos2-comms/2026-09-13/board-status.html` — or regenerate live with `python .claude/scripts/kicadstatus.py --board stratos2-comms-kicad` |
| **Edit it** | open `boards/stratos2-comms-kicad/stratos2-comms-kicad.kicad_sch` in eeschema. Edits are detected by `schwatch_k --board stratos2-comms-kicad status` and folded back into the plan with `schlayout --absorb` — do not regenerate over them |

The PDF/SVG were produced from a throwaway copy with the paper re-tagged to
800 × 2700 mm (§10.6); the board's own sheet is untouched. The live panel does the
same re-tag automatically, measuring the extent per board.

---

## 12. Full design review (2026-09-13)

Independent sweep by the read-only `board-verifier` against every part's datasheet,
plus `circuitcheck` / `bomcheck_k` / `fpvalidate_k` / `schcheck`. **118 parts, 76 nets,
netlist == plan, ERC 0 errors, bomcheck 0 blocking.**

### 12.1 Fixed in this pass

| # | Defect | Why it was wrong | Fix |
|---|---|---|---|
| **B1** | **The GSM antenna feed was DC-shorted to ground.** `R_ANTESD` is a **0 Ohm jumper** from `GSM_ANT_FEED` to GND and shipped **populated** | The block note *said* "R_ANTESD is a DNP 0402 LAND ONLY" -- but **no part carried `dnp`**, so the BOM ordered it. The PA would have driven a dead short and the landing beacon would not transmit | `dnp: true`; confirmed gone from `bomcheck_k` |
| **B2** | Both pi-network shunts populated at 22 pF | SIM800C Fig. 37/38: *"Normally R101 is 0 ohm, **C101 and C102 are not mounted**."* 22 pF is about 8 Ohm at 900 MHz -- twice, on a 50 Ohm feed | `dnp: true` on `C_ANT1`, `C_ANT2` |
| **M1** | `LDO_EN` floated | MIC29302 pin 1: *"EN Enable (Input) ... **Do not float.**"* It was held low only by the RP2350's internal pad pull-down -- another chip's reset state, not a circuit element. With +5 V up and +3V3 down, Q6's gate floats too and the 4 V rail could come up uncommanded | **R_ENPD** 10k, `LDO_EN` to GND |
| **M4** | No pull-up or DNF land on flash `/CS` | RP2350 guide 3.1 makes R1 DNF *"as we have found that **with this particular flash device** the external pull-up is unnecessary. However, **if a different flash is used, it may become important**."* The guide qualified **W25Q128JVS**; this board fits **W25Q32JVSNIQ**. The old note wrongly lumped R1 in with the R9/R10 secondary-flash straps -- R1 is the `/CS` pull-up, a separate question | **R_CSPU** 10k, `QSPI_SS` to +3V3 |
| **N5** | 6 test points were orderable BOM lines | A `SYS:` pseudo-LCSC is a bare pad | `dnp: true` -- `bomcheck_k` 1 blocking to **0** |

**B1/B2 are the same class of defect `schcheck` calls `PLAN FLAG DROPPED`** (the mid-stack
CAN terminator): an intent recorded in prose that no machine reads. Prose is not a flag.

**The reviewer's proposed fix for B1 was rejected after checking the numbers.** It called for
"the bidirectional TVS the rule requires". This is a **transmit** antenna: SIM800C is
GSM850/900 **Class 4 = 2 W = 33 dBm = 14.1 V peak** into 50 Ohm (DCS/PCS Class 1 = 1 W =
10.0 V peak). The ESD9R3.3ST5G used on the avionics **GNSS** path stands off 3.3 V and breaks
down at 4.8 V -- it would clamp every transmit burst and destroy itself. Anything fitted in that
land must stand off **> 15 V and stay under ~1 pF**. The u.FL is inside the sealed payload, so
the land stays empty **by decision, now recorded, not by omission**.

### 12.2 Open -- each needs a decision, none blocks stage B

| # | Finding | The decision |
|---|---|---|
| **M2** | `+3V3` is **2.88-2.97 V on the USB bench path** (3.3 V minus SS54 Vf, worse at -40 C); SN65HVD230 8.3 wants **3.0 V min** | Accept "CAN unqualified on USB-only power", or change the ORing element. **Identical to the avionics rev-B defect** (memory `a-rail-name-is-not-its-voltage`) -- `bench_pwr` was copied from that board |
| ~~**M3**~~ **CLOSED, see section 15** | `C_5VB` **470 uF** vs spec 6.2's stated intent ("keep the 2 A GSM pulse off the stack connector"). If the cap must supply the whole burst, about 2.3 mF is needed | The reviewer's figure assumes the PDB supplies only the 12.5%-duty average, which is pessimistic -- a buck responds in ~50-100 us, over which 470 uF drops only ~0.39 V. **Either restate 6.2 as "covers the PDB's transient response" or resize.** It is a footprint decision, so settle before placement |
| **M5** | `RST_ASSERT` self-terminates: GP18 to Q3 to `SYS_RST_N` low to **RUN low to MCU resets to GP18 releases** | Runt pulse of undefined width. Needs the ICD's minimum `SYS_RST_N` width, which this spec does not carry |
| **M6** | SIM800C **STATUS (42) unwired** | The datasheet's own boot diagram uses STATUS to mark the serial port valid; polling `AT` cannot start until it is. **GP10-GP13 are now free** (microSD removed), so this costs one net |
| **N9** | `C_5VB` is an **aluminium electrolytic on a -40 C mission**, and its job is a 577 us pulse | Same standard applied to the buzzer in section 8. Re-select for -40 C ESR or record the exemption |
| N2/N3/N4/N8 | 2x100 uF on VBAT where the datasheet says one; AMS1117 ceramic-only output cap (datasheet asks for 22 uF tantalum); SIM800C VRTC open; no series/clamp on stack receiver pins | Lower severity; listed for the record |

### 12.3 Documentation corrected

N1 the LDO divider is **220 Ohm / 100 Ohm, 3.968 V, 12.4 mA** (not the 274/124 that sections 3
and 9.1 stated -- the board was right, the document wrong); N6 the flash is **W25Q32JVSNIQ**,
not SSIQ; N7 RUN is **directly on** `SYS_RST_N`, `R_RST` is the button's series resistor.

### 12.4 Verified clean

RP2350 supply census complete against all 16 recorded rules (6x IOVDD, 3x DVDD, QSPI_IOVDD,
USB_OTP_VDD, ADC_AVDD, VREG_VIN/AVDD RC, VREG_LX inductor, FB, PGND, EP); crystal is the
reference circuit exactly; QSPI map correct on all six lines; USB (27 Ohm, USBLC6 pass-through,
2x 5.1k CC, VBUS cap); TXS0108E (V_CCA <= V_CCB, OE pull-down, no external pulls, channel
pairing correct); **SIM interface is Figure 31 reproduced exactly**; SIM800C unused-pin census
matches the datasheet's own *"keep open"* remarks; Ra-01SH, CAN and the ARM kill; every FET gate
pulled down; all four voltage domains enumerated and correct.

---

## 13. Block groups -- one circuit, one rigid tile

**User directive 2026-09-13: MCU core, VREG, flash, xtal and boot are ONE block, and the
placement must know it.** `plan.json` now carries a first-class `groups` declaration:

| group | blocks | why they are one circuit |
|---|---|---|
| **mcu** | `mcu_core, mcu_vreg, mcu_xtal, mcu_flash, mcu_boot` | the core LDO's 1V1 feeds 4 MCU pins, the crystal loop must stay inside its own block, QSPI is a 6-net bus at 60+ MHz, BOOTSEL/RUN are pin-adjacent -- all degrade with distance |
| **gsm** | `gsm_pwr, gsm_mod, gsm_sim, gsm_rf, lvl_shift` | 100 uF VBAT bulk **at** the module (2 A / 577 us, under 150 mOhm), SIM lines short with their 22 pF at the holder, RF on a short 50 Ohm run, TXS0108E one-shot ~30 ns |
| **stack** | `stack_if, stack_bulk, can_xcvr, can_term` | everything that belongs **at J1**: local 5 V bulk, transceiver, ESD at connector entry, jumpered bus-end termination |

**Read by both solvers, which is the whole point.** A declaration only one tool reads decays into
a comment -- the `placement_groups` precedent. So:

- **`schlayout`** keeps members contiguous, gives each group its own shelf band, and emits one
  outer titled frame. *A group that straddles pages is a hard error; a group naming a missing
  block is a hard error; a block in two groups is a hard error.*
- **`pcbplan_k`** carries `group` into the placement plan (verified: all 14 blocks tagged).
- **`pcbcompose.fuse_groups`** merges same-group blocks into **one rigid `Tile`**, keeping each
  member block's own solved geometry and shelf-packing the clusters into a square-ish body.
  **Rigidity is structural, not a penalty the optimiser can trade away** -- there is no longer a
  separate tile to move. A **locked** member vetoes fusion and says so rather than moving it.

Sheet shape, measured on the drawn sheet each time: **781 x 2420 mm (aspect 0.32) to
1454 x 1573 (aspect 0.92)**, 35% shorter. Area does not improve (1.9 to 2.3 m2) -- the content
is what it is, so the win is shape, not size.

**Known remaining drawing defects** (pre-existing, measured identical before and after this
change -- 9 in both): `schcheck` reports 9 `WIRE-THROUGH-BODY` -- wires routed across a symbol
body (`USB_DP_J` x2 across J6, `SIM_CLK_C`/`SIM_DET` across J5, `LVL_OE` across U5,
`LORA_NRESET` across U2, `BENCH_3V3` across C_LDI and U14, `USB_DP_R` across U13). Fixing them
means teaching the wire router to route around bodies. **Not done.** Shelf packing also leaves
each group band as tall as its tallest member, which is why the MCU band has a large empty
region beside MCU CORE; a 2-D packer would close it.

---

## 14. Review round 2 -- the rest of the findings closed (2026-09-13)

**121 parts, 78 nets, netlist == plan, ERC 0 errors, bomcheck 0 blocking,
fpvalidate 0 errors, `schcheck` SOLVER REGRESSION PASS (0 drawing defects, was 9).**

### 14.1 Fixed

| # | Finding | Fix |
|---|---|---|
| **M5** | `RST_ASSERT` self-terminated: GP18 high -> Q3 on -> `SYS_RST_N` low -> **RUN low -> the RP2350 resets -> GP18 releases**. The pulse width was this chip's reset propagation, which is not a specified quantity | **C_RSTP 100 nF** on the gate. Once the GPIO goes high-Z the gate decays through R_Q3G (100k) to the AO3400A's ~1.4 V V_GS(th) in `100k x 100nF x ln(3.3/1.4)` = **8.6 ms**, so the stack sees a defined pulse. If the ICD ever states a minimum width, size C_RSTP from `t = 100k * C * 0.858` |
| **M6** | SIM800C **STATUS (42) unwired** -- the datasheet's own boot indicator (*VBAT >1.5 s -> PWRKEY >1 s -> VDD_EXT +55 ms -> **STATUS +3 s** -> "Serial Port: Undefind -> Active"*). Polling `AT` cannot start before it | **GSM_STATUS -> GP10** (freed by the microSD removal) + **R_STAT 100 k pull-down** so "module unpowered" reads as a solid 0 rather than a float. STATUS is a VDD_EXT (2.8 V) output; RP2350 V_IH = 0.7 x 3.3 = **2.31 V**, so it is a valid high |
| **N4** | SIM800C **VRTC (28) open** | **C_VRTC 4.7 uF**, the value the datasheet recommends. `GSM_PWR_EN` cycles the 4 V rail, so without it the module's RTC restarted every power cycle |
| **9x** | **`WIRE-THROUGH-BODY`** -- wires drawn across symbol bodies | See 14.3 |

### 14.2 Closed as NON-findings -- the reviewer was wrong, with the evidence

Each of these was reported as a defect and each dissolved on reading the source:

- **N9 "aluminium electrolytic on a -40 C mission"**: `C_5VB` = **C2858856, rated -55 C to +105 C**. The reviewer inferred the rating from the technology instead of reading the part.
- **N2 "two 100 uF tantalums where the datasheet specifies one"**: MIC29302A section 4.1 carries **no ESR-vs-capacitance stability plot** -- only *"This capacitor need not be an expensive low-ESR type; aluminum electrolytics are adequate. In fact, extremely low-ESR capacitors may contribute to instability. **Tantalum capacitors are recommended for systems where fast load transient response is important.**"* Two tantalums in parallel is ~0.35 Ohm, which is not "extremely low ESR" (that phrase targets ceramics at milliohms), and the SIM800C's 2 A burst is exactly the fast transient the sentence describes. **Keep both.**
- **N3 "AMS1117 needs a 22 uF tantalum"**: the quote is conditional and the reviewer stopped one sentence early. Full text: *"The value of 22uF tantalum covers all cases of bypassing the adjustment terminal. **Without bypassing the adjustment terminal smaller capacitors can be used with equally good results.**"* U14 is the **fixed** AMS1117-3.3 with no ADJ bypass, so the 10 uF stands.
- **M2 "bench rail 2.88-2.97 V, below the CAN transceiver's 3.0 V"**: the claim rests on Vf = 0.33 V at 0.2 A. **Read off the SS54 datasheet Fig. 3** (Typical Forward Characteristic, SS52~SS55 curve): at 0.2 A, **Vf = 0.22-0.25 V** -> bench rail **3.05-3.08 V, inside spec** -- which is what avionics decision 16 already computed. The -40 C adder does not apply either: USB-only operation happens on a bench, at room temperature. **Accepted, matching the avionics disposition**, including its reasoning for *not* using an ideal-diode IC (with a ~0 mV threshold this regulator would take over the whole stack 3V3 rail in production whenever the PDB rail read a few mV low -- the Schottky's forward drop IS the engagement threshold). Residual: worst-case AMS1117 tolerance could put the bench rail near 3.0 V; bench-only, and noted.

**`circuitcheck` now WARNs `ESD-RF: J3 no ESD protection on the RF path`. That warning is
correct and is the disposition in section 12.1** -- before the fix the gate saw a populated
part on that net and **false-passed**, because the populated part was the 0 Ohm short.

### 14.3 The drawing defects, fixed at the source

`schcheck` reported 9 `WIRE-THROUGH-BODY`. The cause was in the router, not the plan:

```
BOX_COST = 300   # crossing a symbol body: ugly, avoid if at all possible
```

**Crossing a body was a COST, and a cost cannot express "never"** -- with enough length
saving the router simply out-voted it. Set to the reject threshold (`MERGE_COST`), so a
candidate that crosses a body is dropped and the edge stays **label-connected** instead,
which is the standing directive: *a wire needing contortions becomes net ports; readability
outranks wiring.* Measured across every board:

| board | before | after |
|---|---|---|
| stratos2-comms-kicad | 9 | **0** |
| stratos2-avionics-kicad | 13 | **6** (its own pre-existing marker overlaps, untouched) |
| EasyEDA family (2 boards) | PASS | **PASS** |

Cost: **6 MST edges are now label-connected instead of routed** (was 1). That is the trade
the directive asks for.

The last comms defect was not a routed edge but a **block template** error: `bench_pwr` was a
`power-chain`, which lays parts L->R **in plan order**, and the shunt capacitors sat *in* the
trunk -- so the `BENCH_3V3` wire had to cross a capacitor body to get from U14 to D_BENCH.
Rebuilt as a **`series-pass`** block with the real current path declared,
`flow: [VBUS_USB, +5V, BENCH_3V3, +3V3]`: the conduction path draws on one line and every
shunt part drops to a row underneath. **0 defects.**

Sheet: **1595 x 1526 mm, aspect 1.04** (from 781 x 2420, aspect 0.32).

---

## 15. M3 closed -- the 5 V transient was an ESR problem, not a capacitance problem

**Section 6.2 was wrong, and the question it left open ("does C_5VB need to be 2.3 mF?")
was the wrong question.** Closed 2026-09-13 by finding the data rather than declaring it
missing.

### 15.1 The spec that "did not exist"

The PDB's 5 V rail is a **TI TPS54331DR** (`power_comms_ics.md:19` -- *"28 V / 3 A adjustable
buck... Supersedes the TPS5430 baseline"*), 570 kHz. It was in the product repo the whole time.

### 15.2 What C_5VB's own datasheet says

| | |
|---|---|
| tan-delta @ 120 Hz, 25 C | **24 %** -> ESR = 0.24 / (2*pi*120*470uF) = **0.68 Ohm** |
| Ripple current rating | **290 mA RMS** @120Hz, 105 C (**348 mA** with the >=10 kHz x1.20 factor) |
| Operating temperature | **-55 to +105 C** (so finding N9 was wrong -- see 14.2) |
| Impedance @ 100 kHz | **not specified** ("/" in the table) |

**The electrolytic cannot do the job section 6.2 gave it, and would be destroyed trying:**

- sourcing the 2.1 A burst through 0.68 Ohm costs **1.42 V** against a **460 mV** budget;
- it would carry `2.1 x sqrt(0.125)` = **0.74 A RMS**, which is **2.1x its 348 mA rating** --
  a self-heating / lifetime failure, not a marginal one.

It is a **higher**-impedance path than the stack connector, so the old sentence *"keeps the
2 A GSM pulse off the stack connector"* had the physics backwards.

### 15.3 And the requirement was never needed

The burst is 2.1 A at **12.5 % duty** = 0.26 A average, over **four** +5V contacts (J1.5-8)
= **66 mA per contact**, against the ICD's **2 A continuous per contact**: a **30x margin**.
There was no connector problem to solve. The pulse may flow through the connector, and does.

### 15.4 What the local bank must actually do

Hold the rail up for the **PDB buck's loop-response window** -- which needs LOW ESR and only
tens of microfarads, not millifarads:

```
ΔV = ΔI / (2*pi*fc*C),  fc = 25 kHz (conservative for a 570 kHz TPS54331)
C >= 2.1 A / (2*pi * 25e3 * 0.3 V) = 44.6 uF EFFECTIVE
ESR <= 0.3 V / 2.1 A = 143 mOhm
```

**Fitted: 3 x CS3225X7R226K250NRL (C2918511), 22 uF 25 V X7R 1210, at the LDO input** where
the burst is actually drawn -- `C_LDOI3/4/5`. X7R is -55..+125 C, and a 25 V part on a 5 V
rail keeps DC-bias derating mild (~75 % retained), so three give **~49.5 uF effective**
against the 44.6 uF needed, at an ESR of **~2 mV** at 2.1 A versus the electrolytic's 1.42 V.
81 k in stock, $0.09 @1k.

**C_5VB stays as slow bulk** and is no longer the transient element; with the ceramics taking
the edge its RMS ripple falls far below its rating.

### 15.5 The one thing that is genuinely another board's to state

Section 6.2 is restated as: *the local bank covers the PDB buck's loop-response window and
keeps the high-frequency edge current in a small local loop next to the radios.* The rail
itself is a **PDB** responsibility, and that belongs in the ICD as a stated requirement
rather than an assumption here:

> **Proposed ICD addition** -- the PDB shall hold +5 V at the stack connector within
> **460 mV** of nominal under a **2.1 A / 577 us / 12.5 % duty** load step, which is the
> SIM800C transmit burst reflected through the MIC29302 (an LDO: input current = output
> current). 460 mV is the headroom between 5.0 V and the MIC29302's
> `V_OUT + V_dropout = 3.97 + 0.56 = 4.53 V`.

That is the honest close: not a guess at another board's transient response, but the
requirement it has to meet, written down where its designer will see it.

---

## 16. Review round 3 -- the sheet READS, and two defects that would have killed the board (2026-09-13)

**124 parts, 78 nets, netlist == plan, ERC 0 errors, 0 text overlaps, 0 loose/off-grid wire
endpoints, `schcheck` ok, bomcheck 0 blocking, fpvalidate 0 errors.**

### 16.1 Two electrical defects -- both introduced by earlier review rounds' own fixes

| # | Defect | Evidence | Fix |
|---|---|---|---|
| **F1** | **The GSM rail could never be commanded on.** `R_EN_S` 10k and `R_ENPD` 10k form a divider on `LDO_EN`, so GP20 high gives **1.65 V** | MIC29302A (`datasheets/c627907.pdf`) p4 `V_ENABLE`: **Low (OFF) max 0.8 V / High (ON) min 2.4 V**; p11 *"EN Enable (Input): Active-high TTL/CMOS-compatible control input. Do not float."* | **`R_EN_S` 10k -> 1k**. 3.3 x 10/11 - 75 uA x 909 R = **2.93 V**, +0.53 V over the 2.4 V minimum. `R_ENPD` stays 10k, so M1's "do not float" hold is unchanged; Q6's ARM kill now sinks 3.3 mA, trivial for an AO3400A |
| **F2** | **`RST_ASSERT` could deadlock the stack in reset.** GP18 high -> Q3 on -> `SYS_RST_N` low -> **RUN low -> the RP2350 resets -> GP18 becomes an input** -- and then the pad self-holds | `knowledge/schematic-functional-review.md` section 2.7: an RP2350 Bank-0 input sitting between V_IL and V_IH **sources ~120 uA and self-holds near 2.2 V; the internal pull-down cannot overcome it**. `R_Q3G` 100k sinks only 22 uA there, so Q3 stays on, RUN stays low, and only a power cycle recovers -- which is exactly what a commanded `SYS_RST_N` exists to avoid | **`R_Q3G` 100k -> 4.7k.** 120 uA x 4.7k = **0.56 V**, under the AO3400A's 0.65 V V_GS(th) minimum. Holding below V_IL (0.99 V) against 120 uA needs **R <= 8.25 k**, so 4.7k has margin. Reset pulse becomes 4.7k x 100 nF x 0.858 = **0.40 ms**; `C_RSTP` keeps its 0402 |

F1 is the sharper lesson. **M1 was a correct finding with a fix that was never checked against the
part it was fixing**: adding `R_ENPD` turned a series resistor into a divider, and nothing
downstream could see it -- ERC, the netlist-vs-plan diff, circuitcheck and bomcheck all pass,
because the defect is a resistor *ratio*. Only reading the enable threshold catches it.

### 16.2 The same erratum, swept across the board

F2's threshold is a board-wide rule, not one net's problem: **every pull-down on a net that
reaches an RP2350 GPIO must be <= 8.2 k.** Applied:

| part | was | now | why |
|---|---|---|---|
| `R_OE` | 10k | **4.7k** | TXS0108E OE is referenced to V_CCA (2.8 V); at 10k the pad can hold OE near 1.2 V -- indeterminate during exactly the window `TXS0108E-OE-PULLDOWN` exists to protect |
| `R_Q1G` | 100k | **4.7k** | buzzer gate could latch on across an MCU reset |
| `R_Q2G` | 100k | **4.7k** | GSM PWRKEY gate likewise -- held past the SIM800C's >1 s threshold it would toggle the module's power state |

Both replacement values were **already on this board's BOM** (1k = C11702, 4.7k = C25900), so the
sweep adds no line, no footprint and no new part to qualify.

### 16.3 One finding rejected, with the evidence

**`R_STAT` 100k was reported as failing the same rule. It does not matter here.** The argument was
that an unpowered SIM800C leaves `GSM_STATUS` floating into the pad's self-hold band at ~2.2 V,
against the 2.31 V V_IH -- true as far as it goes. But SIM800C hardware design v1.05 section 4.11
states the pin *"output is high when module is powered on, and output is low when module is
powered off"*, so whenever VBAT is present STATUS is actively driven either way. The only
ambiguous case is VBAT absent -- and **`GSM_PWR_EN` is what removes VBAT**, so firmware already
knows. Left at 100k, which also avoids loading pin 42 with 596 uA on a part whose datasheet states
no drive current for it.

### 16.4 The drawing defects, and the four measurement bugs underneath them

The sheet was reported clean and was not. Each of these was a gate reading incomplete inputs as a
result -- the same shape as the property-rotation bug in round 2.

| What the reader saw | What the gate said | Root cause |
|---|---|---|
| 12 stray 2.54 mm wire stubs pointing at nothing | ERC *warning*, never surfaced | A promoted crossing-wire tail exists only to carry a port. Tails were drawn unconditionally but ports emitted one-per-group, so every tail whose group was already named kept its wire and lost its port. Promotion now decides per END: an end with no marker keeps its tail and takes the name; an end that HAD a marker loses both, and the surviving tail carries its name **as the same kind of marker**, so a rail still ends in a power symbol. A wire with markers at *both* ends is no longer promoted at all |
| `SIM_RST_C` / `USB_CC2` printed through resistor bodies | "0 overlaps" | `label_on_symbol()` built its own `items()` call, so a mover was compared against **its own twin** and every candidate position collided. Label-on-symbol relief had never once moved anything. It now takes the caller's list, and a label can also **flip its box to the other side of its anchor** -- free, since `justify` sets the side and the anchor never moves |
| `GND` printed straight through `C_VCCB` | "0 overlaps" | All 1798 properties carry `(justify left)` and were modelled as **centred**, so every property box sat half a text-length from its text. 93 real overlaps were invisible. Property boxes now follow justify, flipped by the symbol's rotation (KiCad never draws text upside down) |
| `U13` across pin 5's number, on every IC | nothing to say | No check existed for a property on a symbol. `prop_on_symbol()` added, filtered by **`pin_numbers hide`** -- which is what makes it safe: without that filter the same geometry flags 124 items, ~120 of them correct drawings (a passive's Reference hard against its plates reads perfectly) |
| `+3V3` printed over its own arrow, 69 times | not an obstacle, by design | A power symbol IS its glyph and its pin is at the origin, so the generic `(+2.54, +1.27)` property offset lands inside the arrow as soon as the symbol is rotated. The name is now placed **beyond the measured glyph**, centred on the stub |

Two more, found while fixing those: the tidy verdict was **stated in three places** and had drifted
(the generator printed "0 left" where the CLI said 1, and vice versa) -- now one `clashes_split()`;
and `_relieve_props` wrote the **effective** rotation back into a property's **stored**
symbol-relative rotation, which would re-orient text on any rotated symbol, of which this sheet
has 262.

Also: a junction spur was rounded to the nearest IR unit instead of the drawing **grid**, leaving
one connection point at 0.6 of a grid step -- a point no hand-drawn wire in eeschema can land on.

**Harness: `kicadtest.py` is now 36 steps, ALL PASS in ~53 s**, with five new ones covering
exactly the above -- a property's box vs justify and symbol rotation, the one-definition rule for
the overlap verdict, a power symbol's name vs its own glyph, and a generated sheet leaving no
loose or off-grid wire endpoint (both ERC *warnings*, which the "ERC 0 errors" step passes over).

`schannotate_k --apply` now **re-tidies before it saves**: it replaces the very text the generator
laid out (`CL05B104KO5NNNC` becomes `100nF`), so a sheet tidied before annotation is tidied for
text that is no longer on it.

### 16.5 Still open -- none blocks stage B

- **N8** (carried from section 12.2): J1.25/27/29/31/32 run straight to U1 with no series resistor
  or clamp. Section 2's 33 R rule is a *source*-side rule and does not answer it.
- **F6** `R_LORARST` 10k vs the RP2350's reset-state internal pull-down (36-113 k): worst corner
  2.58 V, which clears a 0.7 x V_DD threshold by 270 mV but fails an 0.8 x V_DD one. **The SX1262
  NRESET V_IH is not in any datasheet in this repo.** Bounded consequence: the radio stays in reset
  until firmware drives GP8.
- **F7** `VSENSE_4V0` has no filter cap -- a 5 kOhm Thevenin source into a SAR sampling capacitor,
  on the one rail carrying the 2 A / 577 us GSM burst. Divider itself is correct (4.0 -> 2.0 V).
- **M2's closing evidence is not reproducible from this repo** -- section 14.2 cites SS54 Fig. 3,
  and the SS54 datasheet (C22452) is not in `datasheets/`. The disposition may well be right; the
  citation cannot be checked here.
- **The per-board datasheet DB was never built.** `boards/stratos2-comms-kicad/datasheets/` does
  not exist. Nine active parts have no primary source cached, including **the RP2350A datasheet
  proper** -- F2 and the section 16.2 sweep rest on an erratum recorded only in
  `knowledge/schematic-functional-review.md`. Run `dsdb.py build --board stratos2-comms-kicad`.
- **J5 card-detect topology unverified** -- `SIM_DET` reaches J5.8 (`SW`) and shell pins 9/10/11
  are GND, which *implies* the presence switch closes to the shell. The SMN-305-ARP7 datasheet is
  absent; if the switch's common terminal is a separate unwired pin, card detect never works.
- **189 ERC `pin_to_pin` warnings** are library metadata, not connectivity: every one has an
  `Unspecified` pin on at least one side, because JLC symbols declare pins that way. The cost is
  real though -- **KiCad's pin-type checking is effectively disabled on this board**, so a genuine
  output-vs-output conflict would not be reported. The netlist-vs-plan diff is what actually
  guards connectivity here.

### 16.6 Before stage B

`netclasses.json` and the `.kicad_dru` **do not exist for this board**, and
[[netclass-widths-precede-placement]] says widths are decided before placement, not after --
`routability.py` is a width-aware placement gate and cannot run without them. The avionics board's
`netclasses.json` + `routing-brief.md` are the model to copy. That, and the user's own
place-and-lock pass on the fixed parts, are what stage B is waiting on.

---

## 17. Designators, and five defects found by looking at two crops (2026-09-13)

**124 parts, 78 nets, netlist == plan, ERC 0 errors, 2 text overlaps, 0 redundant labels,
0 identity mismatches. `kicadtest.py` 40 steps, ALL PASS.**

### 17.1 The board is now numbered -- R1 / C1 / U1

`plan.json` carries `"designators": "numbered"`. **This board is not fabricated, so the choice is
free here**; the avionics board stays `semantic` because its silkscreen already reads `C_IO1` and
`R_PPS_PU`, and renumbering would put the model out of step with hardware in hand.

Nothing is lost by the change. Every symbol and footprint carries its plan id in the **`Plan ID`**
field, and `annotation.json` is the permanent `plan id -> designator` map, so a cross-board
reference still resolves both ways. Silk text drops from a 5.0-character average to 2.7.

Changing style needs `schannotate_k --renumber`, because a designator once assigned is otherwise
permanent. That flag **refuses outright once a `.kicad_pcb` exists**: a reference is the key used
by `placement-constraints.json`, the lock list, the silkscreen, the CPL and any fabricated
hardware. Choose the style before the board exists.

### 17.2 Five defects, none of which any gate could see

| # | Defect | Why nothing caught it |
|---|---|---|
| **A** | **`--style numbered` had never renumbered anything.** In KiCad 8+ a symbol's reference lives in its `(instances ...)` block; the `Reference` property is display text. 112 of 124 symbols said `C18` in the property and `C_IO1` in the instance, and the sheet rendered, netlisted and exported as `C_IO1` | The default style is `semantic`, where the two are equal by construction, so the bug was invisible on every board until this one |
| **B** | **The SIM holder's part number was written onto the u.FL antenna connector.** `apply_to_sheet` matched a plan id to "the symbol whose Reference equals the designator we are about to assign" -- and mid-renumber that is a DIFFERENT part | The netlist is by pin and did not change; ERC passed; the BOM quantity stayed right. Only the part number printed beside the symbol was wrong |
| **C** | **Q1-Q6 were valued `23N`, J2 `6GHz`.** `VAL_RE` allowed whitespace before the SI prefix with IGNORECASE, so the **N of "N-MOSFET"** parsed as nano out of `SOT-23 N-MOSFET`; and any numeric mirror attribute was accepted for any part, so a connector's RF rating became its value | A value is free text. Nothing validates it |
| **D** | **Seven labels were redundant** -- their pair was already wire-connected, so the sheet grew two identical chevron boxes ~10 mm apart on one net (the two `SIM_DET` boxes on the SIM socket's own junction) | A duplicate name is electrically free. The netlist is identical with or without it |
| **E** | **Every port's text overflowed its box.** `kicadsch.label()` wrote `justify left bottom`; `bottom` puts the baseline on the anchor while KiCad centres the chevron BOX on it, so the glyphs ride up and the box's top edge cuts through them | The overlap audit models a label as a text box, and the text box was right. The BOX around it was not modelled at all |

**A and B are the same lesson as §16's F1**: a fix applied to the thing you can see rather than
the thing the tool reads. The repair for both is to stop inferring identity -- **schgen_k now
resolves the designator before it draws** (so the reference is right in the property and the
instance from the start) and **stamps `Plan ID` on every symbol as it creates it**, so nothing
downstream has to guess which part is which. `pcbgen_k` speaks designators for the same reason:
the netlist keys, the no-connect list, the symbol uuid path and schematic parity all use them.

### 17.3 The drawing measurements that were wrong

- **A shaped label's box is taller than its text** -- ~2.54 mm against the 1.59 mm glyph height.
  Modelling only the glyphs let two ports stack 2.54 mm apart with their boxes touching and the
  audit call it clear: **38 pairs**, exactly what a reader sees as two hexagons sharing an edge.
- **A label could not slide far enough to escape one.** `MAX_STEPS` was 8 (10.2 mm) and a port's
  box is ~13 mm long, so clearing a neighbour on the next stub means sliding PAST it. At 14 steps
  (17.8 mm) the 38 fall to 2; at 20 there is no further gain, so the limit was the reach, not the
  geometry. The 2 that remain are reported as boxed in, not hidden.
- **A property on a symbol BODY is always wrong**, whatever the symbol -- `C_SIM_C` and `22pF`
  printed straight across their own capacitor's plates, and those plates are 4.06 mm long on
  these JLC symbols. The **pin**-line half of that check still applies only to symbols that DRAW
  their pin numbers, because a passive's Reference hard against its pin stub reads perfectly:
  applying the pin rule to everything flags 124 items of which ~120 are correct drawings.

### 17.4 Harness

**40 steps, ALL PASS in ~55 s.** New this round: a symbol's reference agrees with its instances
block; a symbol carries its plan id and a renumber cannot cross-claim another part's symbol; no
two plan ids resolve to one designator; a port's text is centred in its own box. `schgen_k` also
refuses to draw at all if two parts resolve to the same reference -- KiCad would netlist them as
one component and the BOM would lose the other.

### 17.5 Known and left

- **2 label-on-label pairs** (`PWR_FAIL_N`/`GSM_PK_GATE`, `USB_DN_J`/`USB_DP_J`) are boxed in and
  reported rather than moved.
- **A Reference or Value may still sit across its own net's wire** (`C38` does). It is legible,
  it is common in hand-drawn schematics, and widening the rule to catch it would move a great
  deal of text that currently reads correctly. Not done deliberately.
- Everything in §16.5 is unchanged.

---

## 18. The box drawn through the circuit (2026-09-13)

A crop of the stack header showed a `CANL` port with three GND wires drawn through it and a blue
block-frame rule cutting across eight more. **Neither was a class of defect anything checked.**
Both are now audited, both are relieved, and the sheet's text overlaps fall **13 -> 1**.

### 18.1 What was wrong

| # | Defect | Why nothing caught it |
|---|---|---|
| **A** | **A label's BOX was never checked against WIRES.** 11 of the 149 labels had a foreign net's wire drawn through them; `CANL` and `CANH` sat inside the stack header's fan of eight GND wires collecting to their rail | A wire crossing a BOX is not a wire crossing a NET. KiCad does not connect two wires that merely cross, so the netlist matched, ERC passed, and the text-vs-text and symbol-body audits had nothing to say |
| **B** | **A block frame does not contain what gets drawn in it.** `schlayout` sizes a block from its PARTS; the stubs, net names and collector rails are drawn afterwards and run past the edge -- the stack header's GND rail sits 6.35 mm outside `STACK IF` | The frame was drawn from the plan's bbox and never compared with the drawing |
| **C** | **`promote_crossings` negated the label direction at one end of every promoted tail.** That end's name printed back along the wire it names, and on into whatever lay beyond | Same net, so no connectivity check could object -- and the tidy pass had to spend a move undoing it, which twice it could not |
| **D** | **A label sitting on a wire's SPAN was not connected to it in the tidy pass's model.** Only wire ENDPOINTS and same-name anchors were unioned | It made a caption its own one-point net, so every wire of its OWN net read as foreign: `BUZZ_GATE` was moved to escape a wire that was its own |

### 18.2 What the relief pass could not do, and can now

- **A crossing was vetoed, not priced.** Refusing every crossing is what left `CANL` sitting *on*
  three wires: the only exit from a fan of rails is across it, and KiCad does not connect two
  wires that cross. Crossings are now counted and the cheapest candidate wins.
- **The bond test had to be rebuilt around that.** A run passing through another wire's ENDPOINT
  passes the sign test for a clean X while being, electrically, a T -- KiCad bonds there. Endpoint
  contact is now tested *before* the crossing test and refused outright, and the run is measured
  from the end that does NOT move, because a label escaping a fan slides past its own fixed end.
- **The reach was 17.8 mm.** Twice now the limit has been reach rather than geometry. 28 steps
  clears the fans; 36 gains nothing; it costs 132 mm on a sheet holding 10 433 mm of wire, and the
  ranking takes the shortest slide, so it is a ceiling for the trapped, not a length anything grows to.
- **A name that is not at a free end can now move at all.** Sliding ALONG a wire it already sits on
  edits no wire whatsoever, so connectivity cannot change; it is the only move available to the
  router's captions, and the fallback for any label no stub will rescue.

### 18.3 State

**124 parts, 78 nets, netlist == plan, ERC 0 errors, 1 text overlap, 0 wires cut by a frame line.**
`kicadtest.py` is 43 steps, ALL PASS in 46 s. The tidy pass's own `--apply` proved the netlist unchanged across all
139 nets with `kicad-cli`, which shares no code with it.

### 18.4 The second miss, and what it changed structurally

The same blue line was pointed at a second time. The frame refit was correct and had run -- as a
step of `schgen_k`, **last within schgen_k**. `schannotate_k --apply` then re-tidied the sheet,
slid that `CANL` port a further 6 mm, and saved. **A rule enforced by one writer is not enforced.**

So the rule moved to where the mutation happens and the verdict was made to cover it:

- `schtidy_k.clashes_split()` is THE verdict, and it now owns **five** classes -- text x text,
  text on a symbol, a name on a foreign wire, a name on its own stub, and a **frame line through
  any of them**. Each class that was missing had the same symptom: the sheet reported clean while
  a reader could point at the defect.
- `schtidy_k.fit_frames()` is the repair, called from `relieve()`. Every writer -- schgen_k,
  schannotate_k, the CLI -- reaches the tidy pass through `relieve()`, so anything that can move
  text refits the frames it moved text out of. `schgen_k` keeps no copy.
- The regression asserts the invariant **on the sheet the last writer leaves behind**, by running
  `schannotate_k --apply` and checking `frame_clashes` afterwards -- reproducing the chain, not
  one tool. A second step reads `clashes_split`'s source and fails if any class is missing from
  it, and a third fails if `schgen_k` grows its own copy of the frame rule back.

### 18.5 Known and left

- **`USB_DN_J` / `USB_DP_J`** are on adjacent 2.54 mm pins and their boxes are 2.54 mm tall, so the
  two touch. Both are legible and distinctly named; every escape needs one to slide past the other
  through the wire it is attached to. Reported as boxed in, not hidden.
- Everything in §16.5 and §17.5 is unchanged.

---

## 19. Pre-placement review (2026-09-14)

**131 parts, 84 nets, netlist == plan, ERC 0 errors, BOM still 44 lines / ~$215.65 per 10.**
Two independent passes: this one, and the read-only `board-verifier` agent running stage G with
no shared code path. Four changes applied, one **finding retracted**, one process defect fixed.

### 19.1 The retraction, and why it matters more than the findings

Both passes reported that J1 pins 21/22 were tied to `CANH`/`CANL` "against the frozen ICD", and
an ICD revision was put to the owner as the fix. **The owner approved it. It would have been
wrong.** ICD **v1.5** (2026-08-20, product repo) had already renamed those pins `CANH_A2`/
`CANL_A2` and *requires* the bond: *"every board ties 21→17 and 22→18 at its own connector, so a
fretted/open contact on either pair cannot drop a board off the bus."* The boards are correct.

The copy at `inputs/stratos-2/stack_bus_icd.md` was three weeks stale at v1.4. The same stale copy
produced a second false finding — SPARE1–6 not broken out to test pads — which v1.5 §5.4 explicitly
permits (avionics decision 19). Three of the fifteen copied input documents had drifted.

A *missing* spec makes you go and look. A *stale* spec answers confidently, with section numbers,
and argues for undoing correct work. This board's own `plan.json` said "Frozen ICD v1.5 pin map";
both reviewers trusted the file on disk over the artifact's own provenance.

**Fixed structurally:** all three stale copies re-synced from the product repo, and
`kicadcheck.py` — which runs first in every session — now diffs every `inputs/*/**.md` against the
same-named file in whatever repo the junctioned boards resolve into, reporting
`input docs  N of M STALE`. Verified by planting a drift and watching it FAIL, then clear.

### 19.2 Changes applied

| # | Change | Evidence | Cost |
|---|---|---|---|
| **N8** | **33 Ω series at the connector entry on all six stack-facing receivers** — `PPS_IN`, `PWR_FAIL_N`, `STACK_SDA`, `STACK_SCL`, `ARM_N`, and the one §16.5 missed: `SYS_RST_N`, which lands directly on **RUN** | U1 is not 5 V tolerant; 33 Ω is the ICD's own series value and is free on a DC/≤400 kHz net | 6 × C2906868, **already on the BOM** (R_AVDD) |
| **F6** | `R_LORARST` **10 k → 4.7 k** | `ra-01sh.pdf` p7 prints `VIL 0.2 / VIH 0.8 / VOL 0.1 / VOH 0.9` in "V" — but a 0.1 V absolute V_OL max is not a real spec; these are the SX126x `×VDD` figures with the multiplier lost. Read that way V_IH = 2.64 V and 10 k's worst corner (2.58 V) **fails**. 4.7 k → 2.92 V | C25900, **already on the BOM** |
| **F7** | **`C_VS` 100 nF across `R_VS2`** | *Not* SAR settling — `rp2350a.pdf` p1065: *"the effective impedance… is over 100 kΩ. DC measurements have no need to buffer."* The real reason is content: `VSENSE_4V0` taps the rail carrying the 2.1 A / 577 µs GSM burst, so an unfiltered divider samples dips at random phase | C1525, **already on the BOM** |
| **B-class** | `JP_T1`/`JP_T2` **"ship BRIDGED"** moved out of prose into `_note` fields on both parts and on the `can_term` block, with the stage-H silk legend and the ~60 Ω bring-up measurement named | ICD v1.5 §6: split termination at PDB and Comms only. The jumpers are normally-OPEN, so the default is wrong for this board and the failure is silent — intermittent CAN error frames at rate, not a dead link | none |

Net effect on the BOM: **zero new lines.** 44 before, 44 after; ~$215.58 → ~$215.65 per 10 boards.
Designators held: every existing part kept its reference (`U1`, `J1`, `R14`, `R30`, `C38`); the new
parts took `R33`–`R38` and `C55`.

### 19.3 Findings recorded, not actioned

- **`GP28-ADC-ONLY` and `SIM800C-CARD-DETECT-IS-OFF-BY-DEFAULT`** added to §9.7. The first is not
  hygiene: `VSENSE_4V0` sits at ~2.0 V in the RP2350's undefined logic band, and with the digital
  buffer left enabled RP2350-E9 sources ~120 µA into 5 kΩ = **+0.6 V of error** — a wrong rail
  reading, not a visible failure. The second: `AT+CSDT` both enables card detect and sets its
  polarity; the hardware is wired and idle until firmware issues it.
- **No SWD, and now no fallback either.** The decision stands (owner, 2026-08-23). §6.6 justified
  it with *"the Pico module's own SWD pads 41–43"* — this board is a discrete RP2350A in QFN-60
  with `SWCLK`/`SWDIO` as hard `nc_pins`, so that fallback does not exist and a board that will
  not enumerate over USB has **no recovery path**. §6.6 now says so; revisiting costs two 0.5 mm
  pads and zero BOM lines.
- **J5 card detect: RESOLVED.** `smn-305-arp7.pdf` p1 — the blade closes S/W to C5 **with** a card;
  `J5.5` is on GND and `J5.8` on `SIM_DET`, reproducing SIM800C Fig. 31.
- **M2 (SS54 citation): RESOLVED.** `ss54.pdf` Fig. 3 gives V_f ≈ **0.20–0.22 V at 0.2 A**, and
  AMS1117-3.3 min output is 3.251 V at 25 °C → bench rail **≈ 3.05 V, in spec** for the
  SN65HVD230's 3.0 V minimum. An earlier estimate of 2.95 V in this session used an *assumed*
  0.35 V diode drop and was wrong in the pessimistic direction.
- **Documentation drift corrected**: §4's heading said "29/30 GPIO used, 1 spare" (actually
  **24/30, 6 spare**); GP10 still read "spare" after §14.1 gave it `GSM_STATUS`; the SIM holder was
  recorded at −25…+85 °C against the drawing's **−30…+80 °C**, wrong in the non-conservative
  direction at the top end.
- **`circuitcheck` errors went 2 → 0, and this is not an improvement.** Splitting the I²C nets for
  N8 left the bus-side pair with no ICs on it, so the gate reclassifies it
  `I2C-STUB-BUS … pull-up rules N/A`. The pull-ups are still correctly absent (PDB owns them) and
  nothing about the design changed. A gate that goes quiet for a new reason is worth more scrutiny
  than one that stays loud.

### 19.4 Still open

- **`netclasses.json` and `.kicad_dru` do not exist** — the real stage-B prerequisite. Widths
  precede placement; `routability.py` cannot run without them.
- **2 text overlaps**, both boxed in and reported: `USB_DN_J`/`USB_DP_J` (adjacent 2.54 mm pins,
  2.54 mm boxes) and `ARM_N` against a wire in the now-denser stack block.
- **193 ERC `pin_to_pin` warnings**, all `Unspecified↔Unspecified`: KiCad's pin-type checking is
  effectively disabled on this board. Substituted by an independent pin-coverage audit — 0 gaps.
- **Three footprints never measured against their vendor drawings**: MIC29302 (TO-252-5),
  TXS0108E (TSSOP-20), SMN-305-ARP7. All three datasheets are now in the board DB, so the check is
  finally possible offline. Both module footprints that *were* checked deviated.
- **The datasheet DB is PDF-only** — 30 documents covering every real BOM code, but the markdown
  pass needs `PDF2MD_HOME`, so nothing is greppable yet.
- SIM800C footprint / §9.10 keep-out — unchanged, still the owner's call, still blocking stage F.

---

## 20. Net classes, the DRU, and interop with Avionics (2026-09-14)

### 20.1 The defect this stage uncovered — 24 pads on the wrong net

Authoring `netclasses.json` requires a `.kicad_pcb` (net names come from the board), so `pcbgen_k`
ran. It reported **315 parity issues**, which should be zero on a board just built from the sheet.

`pcbgen_k` built its "IR net → the name KiCad gives it" map by looking pins up as
**`<plan id>.PIN`** in a netlist that `kicad-cli` keys as **`REF.PIN`**. Where plan id equals the
reference — every board before this one — the two are identical. This board is
`designators: numbered`, so plan `U3` is the SIM800C while the *sheet's* `U3` is a different part:

| should be | was built as |
|---|---|
| `+4V0` (the 2.1 A GSM rail) | `LORA_NRESET` |
| `GSM_ANT_FEED` | `SIM_VDD` |
| `VDD_EXT` | `GSM_RXD_2V8` |
| `GSM_TXD_2V8` | `GND` |

**24 pads on the wrong net, and four nets that never reached the board.** Nothing upstream could
see it: the netlist-vs-plan check proves the *sheet*, and `drc --schematic-parity` — the only gate
that compares board to sheet — reported it as warnings among 300 others, 61 of which were the
cosmetic `unconnected-` naming of no-connect pads that `pcbgen_k` deliberately left netless
against its own comment.

**I first read the top of that list and called all 85 conflicts benign. They were not; the first
eight examples happened to be no-connect pins.**

Fixed: the translation is now a named function (`pcbgen_k.live_netnames`) so it can be tested with
plan ids and references that *disagree* — a test that only runs the case where two things are
equal cannot tell you which one the code used. No-connect pads carry their `unconnected-(...)` net
so parity has nothing cosmetic to hide behind. `kicadtest.py` gained both the unit test and an
end-to-end audit that every pad carries the net the schematic gives its `REF.PIN`; **45 steps, ALL
PASS**. Recorded as E12.15.

After the fix: **489 pads match the schematic, 0 wrong, 0 parity issues.**

### 20.2 Net classes

`netclasses.json` authored from this board's own numbers — **14 classes covering all 84 nets, 0
left on Default**. `netrules_k --apply` wrote `.kicad_pro` net classes and a 14-rule `.kicad_dru`;
`--verify` re-read both and ran DRC against a sentinel: **OK**.

| class | width | nets | the reason, not the convention |
|---|---|---|---|
| `pwr-gsm` | **60 mil** | `+4V0` | `SIM800C-VBAT-TRACE-60MIL`: ≥ 60 mil and < 150 mΩ source impedance. NOT a thermal width — RMS is only ~0.74 A — but an impedance one: the rail may not sag past the SIM800C's 350 mV budget during the 577 µs pulse |
| `pwr-bank` | **40 mil** | `+5V` | Two currents on one net: the stack feed averages 66 mA per contact, but bulk-bank → U4 carries the full 2.1 A burst. Sized for the segment that matters |
| `pwr-main` | 24 mil | `+3V3`, `BENCH_3V3`, `VBUS_USB` | IPC wants ~8 mil at 0.5 A; 24 mil is for IR drop. On the USB path the whole 3V3 budget is 3.251 V − 0.22 V ≈ **3.05 V** against the SN65HVD230's 3.0 V minimum — there is no drop to spend |
| `pwr-core` | 24 mil | `+1V1`, `VREG_LX` | Loop AREA is the metric, not width. Both hand-routed |
| `can` | 12 mil | CANH/L + the three termination nodes | The run is a STUB; the 120 Ω lives in the split termination at the bus ends. The termination nodes are in this class because their TOPOLOGY is the requirement |
| `usb-fs` | 10 mil | 6 | Full Speed: topology, not impedance |
| `rf-50` | 14 mil, 12 mil clr | `GSM_ANT`, `GSM_ANT_FEED` | Width IS the impedance — **no router tier**, so no tier can neck it down. Confirm in the JLC calculator at order time |
| `stack-bus` | 10 mil | the 6 inter-board receivers | Not about width: a class so the ICD's one-driver-per-net and ground-flanking discipline is visible to the router and to a human |

`diff_pairs` is deliberately **empty**: the only candidates are USB FS and CAN, neither of which
needs impedance control, and a declared pair invites a router to re-route it by a path that does
not credit existing copper.

One more guard came out of this: `netrules_k` now **refuses** a `netclasses.json` that disagrees
with itself — `clearance.track_track_mil` and `drc_matrix_mm.track_track` are one quantity read by
different gates, and on avionics they drifted apart for two days.

### 20.3 Interop with Avionics — verified, not assumed

Checked against **both** the KiCad rebuild and the **fabricated** EasyEDA board in the product repo.

- **All 40 pins agree** across comms, avionics and ICD v1.5 — including pins 21/22 as
  `CANH_A2`/`CANL_A2`, the redundant contact bond v1.5 requires.
- **Same transceiver on both boards**: `SN65HVD230DR` (C12084), 3.3 V, `Rs = 0 Ω` → high-speed
  mode, `PESD1CAN` at each connector entry. *(An earlier claim in this session that the two boards
  used different transceivers was wrong — it mistook avionics' `C80862`, an SHT31 humidity sensor
  at U7, for its CAN transceiver, which is U11.)*
- **Exactly two terminators.** Both boards carry 60.4 Ω ×2 + 4.7 nF behind normally-open jumpers.
  Avionics ships them **open** (`dnp: true`, middle of the stack, ICD §6); comms ships **bridged**
  (top of stack = bus end) — now recorded in `plan.json` rather than prose. Assembled, that is
  PDB + Comms terminated, ~60 Ω across CANH/CANL.
- **One driver per net, confirmed on both sides.** Avionics drives `PPS_STACK` through a 33 Ω
  source resistor (`R_PPS_STK`, the same C2906868 comms now uses) and comms only receives.
  `PWR_FAIL_N` is read-only on both. `SYS_RST_N` is open-drain on both — avionics through a 2N7002,
  comms through an AO3400A — and neither board can drive it high. `ARM_N` carries its 10 k pull-up
  on both, the ICD's deliberate exception.
- **I²C has no peer on avionics.** Comms uses pins 31/32; avionics does not participate (legal
  under ICD §5.3). Comms↔Avionics traffic is therefore **CAN only**, and the stack I²C is useful
  only if the PDB implements it with its 4.7 k pull-ups.
- **Asymmetry worth knowing:** the fabricated avionics board lands `SYS_RST_N` directly on its RUN
  pin with no series resistor. Comms now has 33 Ω there. Comms is the better-protected of the two;
  nothing to do on this board.

### 20.4 State and what is next

`.kicad_pcb` (131 footprints, 4 layers, seed block rows), `.kicad_pro` net classes and
`.kicad_dru` all exist; 489 pads correct; parity 0; `netrules_k --verify` OK.

The seed placement is **not a placement** — `placescore` reports 5 hard violations and the outline
is still the 105×200 mm seed rather than the 75×75 mm the stack requires. Next is
`outlinegen_k`, then the handoff that is **not mine to cross**: the user places and locks J1 and
the mounting holes (frozen by `placement-constraints.json`, inherited from the flight board so the
stack mates), after which `autolayout_k --place-only` composes the rest.

### 20.5 The one text overlap that cannot be moved

`ARM_N` at (203.2, 911.9): its box's top edge is collinear with a GND fan wire 1.27 mm above the
anchor. A shaped label's box is 2.54 mm tall, so any label on a stub with a neighbour 1.27 mm away
touches it, whichever way it points; sliding along the stub cannot help because the box would have
to clear x = 207.01 (the rail) and R33's pad is at 210.8. Moving the six series resistors to J1's
other side was tried on 2026-09-14 and made the sheet **worse** (3 overlaps against 2), so they
stay on the right. Relieving this needs the wire solver to give that stub more vertical room; it is
reported, not hidden, and the detector is deliberately left strict -- tuning a gate until it goes
quiet is the failure mode this file has spent three rounds removing.

### 20.6 The three unmeasured footprints — measured (2026-09-14)

§9.11 listed three footprints never checked against their vendor drawings. All three datasheets
are now local, so the check was possible offline. Read **visually** from the drawings, not from the
text layer.

| part | vendor land | JLC footprint | verdict |
|---|---|---|---|
| **SMN-305-ARP7** SIM holder | contacts 0.90 x 1.20 at 1.27 pitch, span 6.35; mounting pads 1.30 x 1.80 at +/-5.85; rows 4.10 and 8.80 apart | identical on every dimension | **exact match, no change.** The drawing's `S/W` pad is the one `J5.8` uses for `SIM_DET`, and its "WITH CARD: S/W-C5 closed" box confirms the detect polarity |
| **TXS0108EPWR** TSSOP-20 | TI PW0020A: pad **0.45 x 1.5**, pitch 0.65, rows **5.8** c-c | pad **0.364 x 1.742**, rows **5.742** | **deviates and left alone.** Pads are 19% narrower and 16% longer -- only 6% less area, a reshape rather than a shrink. Widening to TI's 0.45 would cut the pad gap from 0.286 mm to 0.20 mm on a 0.65 mm pitch part that JLC assembles on its own line with its own library. Measured, quantified, deliberately not changed |
| **MIC29302AWD-TR** TO-252-5 | Microchip TO252-5LD-PL-1 (p16): tab **7.10 x 5.85**, leads 0.76 x 2.00 at 1.27, overall 10.7 | tab **6.10 x 5.559**, leads 0.700 x 2.264, overall 10.78 | **FIXED.** The tab land was **18% short of the vendor area** on the one part that dissipates 2.5 W in burst and whose theta_JA depends on tab copper. Enlarged to 7.10 x 5.85 = **41.5 mm2, +23%**; it fits the existing courtyard (x -7.68..4.77, y +/-4.38) and leaves 1.92 mm to the lead pads |

Note on verifying the fix: the first read-back looked at designator `U4` and found a 3.4 x 1.2 tab,
i.e. "the change did not land". It had -- the MIC29302 is **U6** on this `numbered` board, and `U4`
is a different part. That is E12.11/E12.15 again, this time while checking my own work.

### 20.7 Outline and holes

`outlinegen_k`: **75 x 75 mm, corner radius 5.08, four M3 (3.2 mm NPTH) at +/-32.5 from centre** --
the inherited mechanical constraint measured from the flight board, so the stack mates. Ring
closed, `DRC invalid_outline: 0`.

The seed placement still scores **76 hard violations**: every part is in a block row spilling
outside the 75 x 75 outline. That is expected and is not a placement -- it is the state stage B
hands to the user.

### 20.8 Live panel performance (2026-09-14)

Panning felt heavy on this board. The cause was **not** the rasteriser.

`Viewer.apply()` ran on every `pointermove` -- a 1 kHz mouse gives ~8 per frame -- and did three
things each time: set the transform (cheap, composited), call `drawViewport()`, which calls
`getBoundingClientRect()` and so forces a **synchronous layout flush** of a pane holding 45,441 SVG
paths, and then `JSON.stringify` + `sessionStorage.setItem`, which is **synchronous I/O**. Layout
thrash plus sync storage, eight times a frame, on the largest layout tree in the page.

Now: the transform stays immediate (it is what the eye follows), the minimap viewport is redrawn at
most once per frame via `requestAnimationFrame` and skipped entirely when the minimap is hidden,
and the view memory is written 200 ms after the gesture stops.

Second, the served SVG carried weight only the SERVER ever needed. `kicad-cli` strokes every glyph
as paths **and** emits an invisible `<text>` with the same string; `build_index` harvests those into
`index.json`, after which they are unreachable -- the drawing is displayed in an `<img>`, whose SVG
DOM no script can touch. `slim_svg()` drops them and rounds 4-decimal coordinates (10 nm on a sheet
whose finest feature is 0.1 mm) to 2:

    3.20 MB -> 2.60 MB (-19%), 2,379 elements removed, index still built from the original

**What was NOT done:** 45,441 `<path>` elements remain -- that is the drawing itself, and shrinking
it means changing how it is rendered (a PNG pyramid or tiles, with the SVG kept only for deep zoom).
That is a larger change and was not attempted.

## 21. The mechanical frame is INHERITED, not designed (stage B)

Set 2026-09-14 on the user's instruction: *"take the same dimensions, hole positions, and the
position of the stack and the USB, just like it is on the Stratos avionics board, so that the
comms board stacks on top of the avionics board."*

Nothing in this section is a choice made on this board. Every number was **measured off
`stratos2-avionics-kicad-easyeda-replica.kicad_pcb`** -- the 1:1 import of the EasyEDA board that
was actually manufactured -- and is recorded in `placement-constraints.json`, which
`pcbplace_k --constraints --apply` replays. The replica is used rather than the KiCad rebuild
because the rebuild has already been caught disagreeing with the fabricated article: **it has no
mounting holes at all** (§21.3).

### 21.1 What was inherited

| feature | avionics (fabricated) | comms | |
|---|---|---|---|
| outline | 74.975 x 74.975, r 5.08 | 75.000 x 75.000, r 5.08 | see §21.2 |
| mounting holes | 4 x NPTH 3.2 at (+-32.5, +-32.5) | identical | already correct before this pass |
| stack connector J1 | (-0.001, +31.751) rot 0 | identical | placed + LOCKED |
| USB-C | J6 (0.000, -32.766) rot 180 | J4 identical | placed + LOCKED |

All positions are millimetres from the **outline centre**, which is the only frame the two boards
share -- each board sits at a different absolute place on its own sheet. KiCad is y-DOWN;
`placement-constraints.json` states these y-UP, and `pcbplace_k --constraints` owns that flip so
it is never done by hand (a mirrored J1 mates with nothing and looks perfect in every render).

### 21.2 The 25 um outline difference is deliberate

The avionics outline measures 74.975 mm, an artifact of the EasyEDA export/import round trip;
its own `placement-constraints.json` declares the design intent as 75 x 75. Comms keeps the
nominal **75.000**. This cannot affect mating: the holes and both connectors are positioned from
the board CENTRE, so a 25 um difference in overall size moves each edge by 12.5 um against a
JLCPCB routing tolerance of +-200 um.

### 21.3 Verified, and the two things that are not

`tmp/stack_mate.py`-style check (re-reads both files, re-derives each centre from its own
Edge.Cuts, shares no code with the placer): outline, all four holes, J1 position and rotation, USB
position and rotation -- **6/6 match**; J1, J4 and H1-H4 all carry `(locked yes)`.

J1's pad field is **bit-identical about the part origin** on both boards, pad 1 included, so the
same origin and rotation puts pin 1 over pin 1. Of the 40 stack pins, 11 carry different net
names; none is a conflict -- pin 25 is the same PPS wire named locally at each end
(`PPS_STACK` driver -> `PPS_IN` receiver) and 31/32 are the optional stack I2C that ICD v1.5 S8
says no board is required to join.

The USB-C footprints are **not** byte-identical (jlc 18 pads vs EasyEDA 16), so the fit was
re-measured rather than assumed: the silkscreen body overhangs the board edge by **0.360 mm here
against 0.373 mm on the flight board** -- the same relationship to within 13 um. The courtyards
differ (comms +0.924 inside the edge, replica -0.623 outside), but a courtyard is a keep-out
annotation, not the connector.

**Open, both owned by the user:**

1. **The avionics KiCad rebuild has no mounting holes.** Only the replica does. A stack built
   from the rebuilt board has nothing to bolt corner standoffs through; it must be fixed there
   before that board is ever fabricated. Recorded in `placement-constraints.json`
   -> `upstream_findings`.
2. **Board-to-board pitch is still calculated, not measured** (~12-13 mm; gap G20 / ICD S2.3).
   This pass gives it a second consumer: the two USB-C ports are now vertically in line, so a
   plug's overmould seating in the LOWER board has to clear the board above it. Settle it with
   the dry stack of real C35165 samples that was already required before layout freeze.


---

## 21. Pre-routing verification — schematic and placement against the datasheets (2026-09-16)

Owner ask: be certain the schematic and the placement follow every datasheet before routing starts.
Two independent passes: the agent's own (every net checked pin-by-pin against the library symbols,
every divider/RC computed, every RP2350 pin function checked against the GPIO table, dsrules /
placescore / placereview / servescheck / xtalcheck / fanout / DRC / ERC / parity), and the
read-only `board-verifier` agent re-reading the PDFs (page cited per claim). Verdicts agree.

### 21.1 Schematic: correct against every datasheet read — no electrical change

RP2350A supplies and decoupling (rp2350a p1328/1332, hwdesign p10), VREG (hwdesign p9), USON-8
flash pinout (w25q32 p6), crystal (hwdesign p14, abm8 p1), USB 27 R + USBLC6 + CC 5.1 k, RUN/BOOT,
Ra-01SH pins (p10–11) with SPI0 in the RP2350's fixed RX/CSn/SCK/TX order, SIM800C Fig 6 VBAT set,
PWRKEY/STATUS/VRTC/UART (p14, p19, p24), SIM Fig 31, antenna Fig 37, TXS0108E direction and OE
(p4/p6), SN65HVD230 (p5/p20/p27), MIC29302 (p11–13: 3.968 V, 12.4 mA min load, EN 2.93 V),
AMS1117, WS2812B V5 (p2: V_IH 2.7 V at 5 V — closes LED-WS2812-VIH), TMB12A05, AO3400A, the
J1 contract (§2), diode polarity (SS54 1 = A, BZT52 1 = K). Rails in both source modes and every
absolute maximum checked; cross-domain levels all inside spec. Boot/timing contract unchanged (§9.7).

### 21.2 Placement: real defects found, all placement, all fixed

| # | Found by | Was | Now |
|---|---|---|---|
| 1 | verifier, Fig 4 re-read | SIM800C keep-out zone at x 4.35..6.50 (pad centre taken as 7.55) — 1.0 mm too far inboard, leaving the strip beside pins 30–33 unprotected | x 5.35..7.50, y −7.95..−2.45 (covers both vertical readings), re-applied on both boards |
| 2 | verifier + new servescheck rule | C37/R18 (reset RC) 31–33 mm from Q3.1; `pcbplan` had them serving J1.3/J1.4 (GND), so servescheck passed them | at Q3.1: 3.6 / 4.1 mm |
| 3 | verifier | R28/R29 (USB 27 R) 15–17 mm from U1.51/52, at the connector end | 7.7 / 8.5 mm — the floor: the ring north of pins 51/52 is the three datasheet-mandated decaps |
| 4 | new servescheck rule | R17 (PWRKEY gate pull-down) 15.5 mm from Q2.1, "serving" U5.8 (GND); C55 (VSENSE filter) 13.3 mm from the divider, "serving" U6.6 (GND); SW1 "serving" SW2.4; R31 "serving" U6.3 | R17 1.75 mm from Q2.1; C55 6.4 mm from R31.1 (floor beside the divider); SW1 → R8.2, R31 → R30.2 |

`servescheck` now refuses a `serves` entry that targets a plane-net pin: a satellite's own GND pad
is always near some GND pin, so such an entry passes anything.

### 21.3 Still open — none blocks routing

- **LORA_NRESET drive contention — CLOSED (owner decision, 2026-09-16): R39, 1 kΩ 0402 (C11702)
  in series from GP8.** GP8 drove the node push-pull while Q5 holds it low whenever the stack is
  safed; a firmware that kept GP8 high while safed shorted the pad through Q5. Nets: `LORA_NRESET_MCU`
  (U1.12 — R39.1) and `LORA_NRESET` (R39.2, LoRa 4, R14 pull-up, Q5 drain); pad current ≤ 3.3 mA; Q5
  still wins the node. Seated in the LoRa flank column with C34/C33/R14 (4.85 mm from U4.4, 3.4 mm
  from the edge, clear of the IPEX lane). Chain re-run on both boards: 85/85 nets, ERC 0, parity 0,
  `netrules_k --verify OK`, 139 parts, 0 pose diffs.
- L1 polarity dot: the AOTA footprint carries no pin-1 mark; confirm at CPL that the dot lands on
  the +1V1 (C1) side, as on the fabricated avionics board.
- D1 (PESD1CAN) 13.8–17.6 mm from the J1 CAN pins; the GSM 50 Ω trace must detour round C45;
  R16 14.7 mm from Q1 (DC). JP1/JP2 ship open until bridged at stage H (bring-up: ~60 Ω).
- Bench-only: +3V3 ≈ 2.95–3.05 V (SN65HVD230 3.0 V min); +5V ≈ 4.65 V so the GSM burst cannot
  be exercised from USB power alone.
- Stage E/F rows from dsrules (MIC29302 tab copper ≥ 100 mm² at 2 oz vs JLC 1 oz, VBAT 60 mil,
  RP2350 LX cut-out, HVD230 two vias), the QFN-60 escape (41/51 straight stubs, 10 inner pins by
  hand: QSPI SD2/SD3/SCLK, USB pair, supply pads), silk (stage H), SRV05-4 pinout (image-only PDF).

State: tracked board == lab board (139 parts, 0 pose diffs); DRC 0 errors other than the 351
unrouted connections; parity 0; ERC 0; 85/85 nets; dsrules 12/12; overlapfix 0/0/0.

---

## 22. Stage E — first routing (2026-09-17)

Owner ask: "try your best effort at routing the board now." Five `autolayout_k --route-only` runs on the
lab copy; the result copied onto the tracked board. **State: 0 DRC errors, parity 0, 315 of 339
connections routed (24 open), the twelve hand-route-first legs drawn by hand and LOCKED.**

### 22.1 What is on the board

- **Power copper drawn, not routed** (`powerpoly_k`): +4V0 as a 1.5 mm-class pour from the tantalums to
  the SIM800C VBAT pads 34/35 and the MIC29302 OUT lead; +5V from the bank to the MIC29302 IN lead, J1
  and C6. Terminals are now DECLARED (`polygon_terminals` in netclasses.json): the VBAT pads are 1.28 mm²
  each and the pad-area rule would have left the one 60 mil net to the router.
- **Locked hand routes** (`.tmp/probe/critical-routes.json`, gridroute A* on F.Cu with vias blocked):
  crystal XIN/XOUT/XTAL_X2 one layer, zero vias (5.7 / 6.7 / 2.9 mm); VREG_LX 4.8 mm zero vias; +1V1
  COUT leg 2.5 mm at 0.41 mm; GSM_ANT and GSM_ANT_FEED at 0.3556 mm on F.Cu with the rf-50 12 mil
  clearance kept from every foreign pad, the feed detouring NORTH of C45 and down its west side (16.1 mm).
- Fan-out stubs and dog-bone vias on the RP2350, USON-8 and USB-C; Freerouting class by class widest
  first; GND pours on all four layers; ground vias; stitching.

### 22.2 Open — 24 connections, for pcbnew

| net | open | where |
|---|---|---|
| +3V3 | 4 | RP2350 ring (pins 11/20/54 side) — the 16 mil rail through the decap ring |
| GND | 3 | U1.47 VREG_PGND, U6.3 (MIC29302 GND lead), R15.2 — no via spot within 2 mm; U1.47 wants a stub into the exposed pad |
| QSPI_SCLK, QSPI_SD2, QSPI_SD3 | 3 | the flash bus, inner-ring pins the fan-out refused |
| CAN_TX, CAN_RX, ARM_MCU, LORA_MISO, STACK_SCL_M, PPS_MCU, GSM_PK_GATE, GSM_RX_3V3, RST_ASSERT, GSM_PWR_EN | 10 | one leg each at the RP2350 escape |
| USB_CC1, USB_DM, +5V, +1V1 | 4 | USB-C corner; the +1V1 DVDD leg; the +5V branch to BZ1 |

Freerouting's second pass, gridroute and KiCad's finisher (Shift+F) all stopped on these; they are
the RP2350 escape and want a human on the layer view. 27 `track_dangling` warnings are the stubs of
those open legs.

### 22.3 Rule changes made to route at all (netclasses.json, both boards)

1. `default / qspi / xtal / analog-sense / stack-bus / usb-fs` clearance 8 → **5.9843 mil (0.152)**:
   the 0.40 mm-pitch QFN makes 8 mil geometrically impossible (262 errors on run 1) — the avionics
   conclusion, re-learned.
2. `pwr-main / pwr-core` width 24 → **16 mil**: Freerouting routes at the class DEFAULT width and
   necks only at pads; 0.61 mm could not thread the decap ring (+3V3 18 open on three runs). IR budget
   stated in the class note.
3. `min_resolved_spokes: 1` → a `thermal_spokes` DRU rule: every plane pad also has its via, and 23
   `starved_thermal` errors were single-spoke 0402 GND pads.
4. `fr_clearance_mil` 6.3 now actually reaches the DSN, so the router keeps 0.160 against KiCad's 0.152.

### 22.4 Tool defects found and fixed on the way (skill-observations 48–53)

dsngen dropped every hand-route-first net from every pass (the critical and power passes routed
NOTHING for three runs while reporting "0 unrouted"); pours exported as Specctra planes connect every
pin so the thin branches were never routed; custom pads were their 0.1 mm anchor to every gate (USB-C
shell); fanout's dog-bone via 0.05 mm off its own pad was a Freerouting violation that froze the QFN
ring; sesimport re-imported obstacle-pad wiring as 12 phantom nets; fanout stubs below the board minimum
width. Open: plancheck's outline is the EasyEDA frame (`--no-plancheck`, DRC judges).

### 22.5 Owner re-seat after the first routing (2026-09-17) — routing REMOVED, back to stage B

The owner reviewed the routed 3D views and re-seated six things; every trace, via, pour, fanout stub
and the twelve locked critical legs were stripped first (`ripup_k --zones --auto-locked`, then the
90 tracegen-locked segments), so the board is at stage B again with 0 copper. Moves, in board mm:

| what | move | why (owner) |
|---|---|---|
| MCU cluster (U1 + 13 decaps, L1 regulator group, Y1 group, U8 flash group, C3/C4, R28/R29) | +3.0 mm south | a 3.6 mm channel between the locked boot/reset switches and the flash/MCU, so signals from the top edge route in without crossing the boot pins |
| LoRa U4 + C33/C34/R14/R39 | +3.0 mm south | makes room for the MCU and puts the ARM row under the module |
| Buzzer BZ1, Q1, R16, D3 | +2.5 mm south | follows the LoRa; D3 keeps 0.86 mm to the module |
| ARM Q6/Q4/R6/Q5 | 2x2 under the LoRa at (162..166, 159.6/163.6) | ARM_N_INV node within 4 mm, Q5 nearest the NRESET side |
| CAN U9 (rot 180), C12, R19, R26/R27/C42, JP1/JP2, D1 | mid-board over J1 pins 17/18 and 21/22 (x 131..149, y 154..166) | CANH/CANL enter J1 at x 133.7/138.8; the transceiver's TX/RX face the MCU |
| GSM power satellites (C44/C45/C46/R1/R2/C27, C26/R12/R13/R31/C28/C55, C29/C30) | 0.4–1.4 mm outward from U6 | gaps of 0.5–0.8 mm instead of 0.2–0.3 for routing |

Gates after: overlapfix 0, tidyrows 0, dsrules 0 failing, placescore courtyard grazes 26 → 22
(all clear at the 0.10 mm class; the same 0402 pairs as before), HPWL 2268 → 2227 mm, crossings
445 → 431, servescheck FAR list unchanged apart from the ARM ring (now close). The 2026-09-17-routing
artefacts (`route-score.json`, `route-feedback.json`, `powerpoly.plan.json`, `critical-routes.json`)
describe the PREVIOUS placement; the critical legs must be regenerated from `critroute.py` after the
owner signs off this placement. Placement export: `placement-2026-09-17b.place.json`.

**Second pass, same day (owner corrections).** The CAN block is a vertical SPINE going UP from J1,
as on the avionics board, in the lane between the SIM800C's satellites (x ≤ 140.4) and the LoRa
(x ≥ 150.9): slots from `block-templates.json` `can`/`can_term` with the transceiver frame turned
180 because the connector is south here — U9 (144.5, 147.0) rot 180, C12/R19 at their pins, the
termination row R27 | C42 | R26 at y 153.4 (spread to 2.4 mm pitch: these are 1206/0805, not the
avionics' 0402), the jumpers under their own resistor at y 156.9, D1 at y 160.3 above the Q3 group.
ARM flattened to ONE row above J1's east end (Q6 155.5, Q4 159.5, R6 163.0, Q5 166.5 at y 164.3,
0.38 mm to the header courtyard), the LoRa a further 5 mm south (U4 y 152.25, bottom 161.1, 1.3 mm
over the ARM row), the buzzer a further 2 mm (Q1 stays: it would touch the buzzer courtyard). The
test-point column moved 0.8 mm east (x 173.4, pad edge 1.1 mm from the board edge) because R14
followed the LoRa onto TP3; a column south of the satellites overlapped H4's screw-head courtyard.
Gates: overlapfix 0, hole clash 0, dsrules 0 failing, DRC 0 errors beyond the 351 unconnected;
courtyard grazes 21; HPWL 2252 mm (2268 before the day), crossings 449 (445) — the LoRa is now
10 mm further from the MCU, and the flat ARM row spans 11 mm on the ARM_N_INV node (servescheck
FAR, by the owner's choice).

**Third pass (owner): MCU cluster a further 4 mm south (U1 at y 124.9, 7.6 mm clear channel under
the locked boot/reset switches; crystal group bottom 139.5, 4.2 mm over the LoRa), buzzer block a
further 2.8 mm with Q1 this time (D3 0.56 mm over the module). overlapfix 0, hole clash 0, dsrules 0
failing, DRC 0 errors beyond the 351 unconnected; HPWL 2170 mm (2268 at the start of the day),
crossings 440 (445).**

**Fourth pass (owner): the six test points as a 2x3 grid in the free corner NE of the MCU block
(x 166.5/169.0/171.5, y 111.5/114.0; between the H2 keep-out and the regulator caps), rails in
descending voltage on the top row (+5V, +4V0, +3V3), +1V1, VDD_EXT and GND below, GND at the outer
corner. Frees the east edge beside the LoRa. overlapfix 0, hole clash 0; HPWL 2132 mm,
crossings 418.**
