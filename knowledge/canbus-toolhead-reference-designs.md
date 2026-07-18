# CANbus Toolhead Boards — Reproduction-Grade Reference (STM32 & RP2040)

Enough to reproduce an EBB-class Klipper CANbus toolhead board — schematic **and** layout — in
EasyEDA Pro. Two canonical reference designs are broken out block-by-block with exact part numbers and
values, extracted from the vendors' published schematic PDFs (linked, not redistributed). Companion to
[klipper-canbus-toolhead.md](klipper-canbus-toolhead.md), which covers the concepts.

> **Openness reality (read first):** No vendor ships an *editable-source* CANbus toolhead for STM32G0B1
> or RP2040 — BTT/Mellow/Fysetc/LDO publish **schematic PDFs only** (often flattened raster), under **no
> license**, no gerbers, no CAD. The part values below are transcribed from those PDFs (facts, freely
> usable) so you can **redraw the design clean-room in EasyEDA Pro**. The only fully-editable *CAN*
> toolhead layout is **Huvud** (KiCad, GPL-3.0, but STM32F103/bxCAN). Treat this doc as the recipe; do not
> copy any vendor's copper.

## 1. Openness & licensing matrix

| Board | MCU | CAN | Published | Editable source? | License |
|---|---|---|---|---|---|
| **BTT EBB36/42 V1.1/1.2** | STM32G0B1CBT6 | ✅ FDCAN | schematic PDF + STEP | ❌ | none |
| **BTT EBB SB2209 (RP2040)** | RP2040 | ✅ can2040 | schematic PDF + STEP | ❌ | none |
| **BTT EBB SB2240** | STM32G0B1 | ✅ | PDF + TOP&BOT copper PDF + STEP | ❌ | none |
| **BTT EBB PRO R1** | STM32H723 | ✅ | schematic PDF | ❌ | none |
| **Mellow Fly-SHT42** | STM32F072C8 | ✅ | **native Altium** + PDF + STEP | ✅ (no LICENSE) | source-available |
| **Mellow Fly-SB2040 v2** | RP2040 | ✅ | schematic PDF + STEP | ❌ | none |
| **Fysetc SB_Combo_V2** | STM32F072CBT6 | ✅ | PDF + iBOM + STEP (**6-layer**) | ❌ (redraw) | **Apache-2.0** |
| **Fysetc SB CAN Toolhead** | STM32F072CBT6 | ✅ | PDF + STEP + DXF | ❌ | none |
| **LDO Nitehawk-SB / -36 / -SB V2** | RP2040 / G0B1 | ❌ **USB** | PDF + render + STEP + iBOM | ❌ | none |
| **Huvud (bondus/KlipperToolboard)** ⭐ | STM32F103 | ✅ bxCAN | **native KiCad** + BOM + pos | ✅ | **GPL-3.0** |
| **acha666 RP2040_ToolheadPCB_SB** ⭐ | RP2040 | ❌ USB | **native KiCad 4-layer** + gerbers | ✅ | **GPL-3.0** |
| **Voron/HartK Stealthburner PCB** | passive | passthrough | EasyEDA-JSON + gerbers | ✅ | **GPL-3.0** |

**Editable EasyEDA (OSHWLab) — directly cloneable into EasyEDA Pro:**

| Project | Type | License | URL |
|---|---|---|---|
| **CAN-36-2240** (dongduzhilang) ⭐ best EasyEDA CAN toolhead | N32G452 + TMC2240 SPI, ADXL345, CAN, 80W heater | **CC BY-NC-SA** (non-commercial) | oshwhub.com/dongduzhilang/can-36-2240 |
| **klipper_TOOLHEAD_USB** (joker1999) | STM32 + TMC2209 (USB) | CERN-OHL | oshwhub.com/joker1999/klipper_toolhead_usb |
| **DRIVE-GPIO_TO_CAN** (risen_c) | TJA1050 CAN adapter block | GPL-3.0 | oshwhub.com/risen_c/drive-gpio_to_can |
| **Voron SB Toolhead PCB — Production Files** | passive SB breakout | GPL-3.0 | github.com/VoronDesign/Voron-Hardware |

**Practical path:** redraw the BTT block recipe (below) in EasyEDA Pro; use CAN-36-2240 or klipper_TOOLHEAD_USB
as a floorplan/peripheral reference; graft a CAN-transceiver block. Note CC BY-NC-SA = non-commercial (learning only).
Scope corrections: **LDO Nitehawk boards are USB, not CAN** (no transceiver). "Fly-SB2209/2240" doesn't exist —
SB2209/SB2240 are BTT names; Mellow's RP2040 board is the Fly-SB2040.

## 2. Canonical STM32G0B1 reference — BTT EBB36 v1.2 (block-by-block)

Source: [EBB36 CAN V1.2-SCH.pdf](https://github.com/bigtreetech/EBB/blob/master/EBB%20CAN%20V1.1%20and%20V1.2%20(STM32G0B1)/EBB36%20CAN%20V1.1%20and%20V1.2/Hardware/BIGTREETECH%20EBB36%20CAN%20V1.2-SCH.pdf).
This is a complete, working FDCAN toolhead BOM.

**MCU (STM32G0B1CBT6, LQFP48):** 3× 0.1 µF + 10 µF bulk on `3V3_MCU`. VDDA: ferrite **120 Ω @ 2 A** from
3.3 V, 10 Ω series into VREF+. NRST: 0.1 µF + button. **BOOT0 = PA14** (shared SWCLK): 10 kΩ pulldown + button
— ⚠️ BOOT-high can assert the heater path, **remove 24 V before DFU**. **HSE = 8 MHz crystal, 15 pF load caps**
(PF0/PF1). SWD: SWDIO=PA13, SWCLK=PA14 (test pads only).

**FDCAN + transceiver:** **SN65HVD1050DR** (5 V, classic CAN). **PB1 = FDCAN2_TX → TXD**, **PB0 = FDCAN2_RX ← RXD**
(menuconfig "CAN on PB0/PB1"). 0.1 µF decoupling; **common-mode choke** on CANH/CANL; **120 Ω + jumper JP1**
termination (single, no split); combined power+CAN 1×4 connector; **SS24** reverse-protect on DC_IN.

**USB:** Type-C; PA11=D−, PA12=D+; **22 Ω series**; **USBLC6-2P6** ESD; VBUS 0.5 A fuse + Schottky ORing; VBUS/5V jumper for flashing.

**TMC2209 (extruder):** UART=PA15; STEP=PD0, DIR=PD1, EN=PD2. **RSENSE = 0.11 Ω**. Bulk 100 µF, 0.1 µF VS/VCC_IO,
4.7 µF 5VOUT, **22 nF charge-pump**. VS=24 V, VCC_IO=3.3 V, address 0.

**Heater/fans:** hotend **Q1 = WSD3066DN33** (dual N, 30 V) driven from **PB13 via SN74LVC1G17 Schmitt buffer** (3.3→5 V gate),
20 Ω series + 20 kΩ pulldown; 5 A screw terminal. Fans **Q2/Q3 = ES3400** from PA0/PA1 (TIM2), 20 Ω + 20 kΩ + **5819WS freewheel Schottky**; 24 V.

**Sensors/IO:** thermistor PA3 (4.7 kΩ pull-up, 0.1 µF, BAT54S clamp; PT1000 jumper option). **ADXL345** software SPI2:
SCLK=PB10, MISO=PB2, MOSI=PB11, CS=PB12. **MAX31865** SPI1: SCK=PA5, CS=PA4, MISO=PA6, MOSI=PA7 (430 Ω PT100 / 4.3 kΩ PT1000 ref).
Endstops PB6/PB5/PB7 (10 kΩ + 1 kΩ + 22 nF). Probe sense=PB8, BLTouch servo=PB9 (**5 V probe port**). NeoPixel=PD3 (via buffer). I²C=PB3/PB4.

**Power:** **24→5 V buck U4 = LN5016**, 15 µH, FB 52.3 kΩ/10 kΩ → 5 V, 1 A output fuse. **5→3.3 V LDO = ME6211C33M5** (SOT23-5, 500 mA).

**Full pin map (= Klipper `board_pins`):**

| Pin | Function | Pin | Function |
|---|---|---|---|
| PF0/PF1 | 8 MHz crystal | PB13 | HE0 heater (buffered) |
| PF2 | NRST | PA11/PA12 | USB D−/D+ |
| PA0/PA1 | FAN1/FAN2 (TIM2) | PA13/PA14 | SWDIO / BOOT0+SWCLK |
| PA3 | thermistor ADC | PA15 | TMC2209 UART |
| PA4–PA7 | MAX31865 SPI1 | PD0/PD1/PD2 | E STEP/DIR/EN |
| **PB0/PB1** | **FDCAN2 RX/TX** | PD3 | NeoPixel (buffered) |
| PB2/PB10/PB11/PB12 | ADXL345 SPI2 | PB3/PB4 | I²C SCL/SDA |
| PB5/PB6/PB7 | Endstop 2/1/3 | PB8/PB9 | Probe / BLTouch servo |

## 3. Canonical RP2040 reference — BTT EBB SB2209 (block-by-block)

Source: BTT EBB repo, `EBB SB2209 CAN (RP2040)/Hardware/…V1.0-SCH.pdf`. RP2040 has **no CAN controller** —
uses **can2040** (PIO software CAN 2.0B, [KevinOConnor/can2040](https://github.com/KevinOConnor/can2040)) + a transceiver.

**RP2040 core (QFN-56):** center pad → inner GND via array. **3V3 LDO = ME6211C33M5** (Vin 5 V; 4.7 µF in/out).
Core 1.1 V internal LDO: VREG_VIN from 3.3 V, decouple 1.1 V with 0.1 µF + 1 µF. **0.1 µF on every IOVDD (1,10,22,33,42,49)
and DVDD (23,50) pin.** ADC: 3.3 V → **120 Ω ferrite** → ADC_AVDD + 2.2 µF; ADC_VREF via 0 Ω + 2.2 µF + 0.1 µF.
**Crystal = 12 MHz, 10 pF (or 15 pF) load, 1 MΩ feedback, 220 Ω series on XOUT.** RUN: 10 kΩ pull-up + button + 0.1 µF
(optional SGM803 reset supervisor is a good upgrade).

**QSPI flash:** **W25Q16** (16 Mbit; GD25Q16/W25Q16JV interchangeable). BOOTSEL button on CS → USB mass-storage bootloader.
Select the **W25Q080** profile in menuconfig regardless of the exact chip.

**CAN via can2040 (the critical block):** **SN65HVD1050DR** (5 V transceiver). **★ Level-shift:** a **74LVC2G17 dual
Schmitt buffer powered at 3.3 V** sits between the RP2040 and the 5 V transceiver so its 5 V RXD does **not** over-drive
the non-5V-tolerant RP2040 GPIO. Series 59 Ω, filter 4.7 nF. **CAN_RX = GPIO4, CAN_TX = GPIO5** (de-facto standard).
**120 Ω jumper JP3** + common-mode choke.
→ *Design lesson:* the Fly-SB2040 v2 drives GPIO4 **directly** from a 5 V transceiver (SIT1040TK) with no buffer — a real
weakness. **For a clean clone: buffer RXD like BTT, OR use a native-3.3 V transceiver (SN65HVD230 / TCAN332/334 / MCP2542FD)
supplied from 3.3 V and skip the level shifter** (simplest and recommended).

**USB:** USB-C; CC 5.1 kΩ; **27 Ω series** on D+/D−; **USBLC6-2P6** ESD; VBUS 0.5 A fuse + Schottky.

**TMC2209:** RSENSE **0.11 Ω**; STEP=gpio18, DIR=gpio19, EN=gpio17, UART=gpio20; bulk 100 µF, 4.7 µF, **22 nF charge-pump**;
`run_current 0.65A`. (SB2240 variant swaps in TMC2240 SPI.)

**Heater/fans/sensors:** heater **WSD3066DN33 via SN74LVC1G17** from **gpio7**; fans **ES3400** on gpio13/gpio14 + **5819WS freewheel**,
4-wire PWM=gpio15/tach=gpio12, rail jumper 5/12/24 V. Thermistor gpio27 (+gpio28), 4.7 kΩ + 2.2 µF. **ADXL345** SPI: CS=gpio1,
SCLK=gpio2, MOSI=gpio0, MISO=gpio3 (`axes_map: z,-y,x`). MAX31865: MOSI=gpio8, CS=gpio9, SCK=gpio10, MISO=gpio11. BLTouch=^gpio21,
servo=gpio22; probe via EL357C opto → gpio6. NeoPixel=gpio16 (via buffer + 100 Ω).

**Power:** input **XT30 (2+2)** = 24 V + CAN-H/CAN-L; reverse **DSS34** + 4 A fuse. **24→5 V buck LN5016**, 10 µH, FB 52.3 kΩ/10 kΩ;
optional **24→12 V LN5016** for the fan rail; **ME6211C33M5** → 3.3 V. (Alt well-documented buck: TPS54331DR, 6.8 µH.)

## 4. Shared building blocks (common to both — your core BOM)

Both BTT designs, and most clones, reuse the same parts — a stable, JLCPCB-sourceable recipe:

| Function | Part | Notes |
|---|---|---|
| CAN transceiver (5 V) | SN65HVD1050 / SIT1040 | needs 3.3 V level-shift buffer to RP2040 |
| CAN transceiver (3.3 V, cleaner) | **SN65HVD230 / TCAN332 / TCAN334 / MCP2542FD** | no level shift — preferred for new designs |
| 3.3 V LDO | ME6211C33M5 (SOT23-5, 500 mA) | XC6206 alternative |
| 24→5 V buck | LN5016 | TPS54331DR / MP2315 alternatives |
| Extruder driver | TMC2209 (QFN-28-EP), RSENSE 0.11 Ω | or TMC2240 (SPI) |
| Heater FET | WSD3066DN33 / AON7524 | logic-level N-ch, via Schmitt buffer |
| Fan FET | ES3400 / AO3400A + 5819WS freewheel | |
| Gate buffer | SN74LVC1G17 / 74LVC2G17 (3.3→5 V) | |
| Accelerometer | ADXL345 (LGA-14) | input shaping |
| RTD amp (optional) | MAX31865 (430 Ω/4.3 kΩ ref) | PT100/PT1000 |
| USB ESD | USBLC6-2P6 (USBLC6-2SC6) | |
| Crystal | 8 MHz (STM32) / 12 MHz (RP2040) | |
| QSPI flash (RP2040) | W25Q16 | W25Q080 menuconfig profile |

## 5. Mechanical / form factor

| Form factor | Board size | Mount | Holes |
|---|---|---|---|
| **EBB36** | ~37 mm wide (~51×37 incl. connectors) | rear of NEMA14/17 | V1.1/1.2: **31×31 mm** M3×4 |
| **EBB42** | **40×40 mm** | rear of NEMA17 | **31×31 mm** M3×4 (NEMA17 rear pattern) |
| **SHT-36/42** | fits 36/42 mm motor back | motor rear | motor pattern (6-layer boards) |
| **SB (Stealthburner)** | fits printed SB body (~triangular) | **into Voron SB parts + heat-sets**, not the motor | Voron M3 boss pattern |

**Moving-toolhead constraints:** **1.6 mm board** standard (rigidity for connector retention + rigid accelerometer
coupling; thinner flexes and corrupts input-shaping data). Center clearance for the motor shaft/boss on motor-mounted boards;
annular keep-out around M3 holes; harness-exit connectors on the drag-chain edge; heater/thermistor/probe/RGB on the
hotend-facing edge; USB on an accessible edge for one-time DFU.

## 6. Stackup & layer count

**2-layer** only for a loose board (Huvud-class). A **dense integrated board (MCU + USB + CAN + TMC2209 + MOSFETs + ADXL345)
→ 4-layer**; the tightest commercial boards (Mellow SHT, Fysetc SB_Combo) go **6-layer**. The open **acha666 RP2040 SB is 4-layer**
— the baseline to copy.

**JLCPCB default 4-layer `JLC04161H-7628` (1.6 mm):**

| Layer | Copper | Role |
|---|---|---|
| L1 Top | 1 oz | signal + all components |
| L2 | 0.5 oz | **solid GND plane** |
| L3 | 0.5 oz | power (24/5/3.3 V pours) or 2nd GND |
| L4 Bottom | 1 oz | signal |

Route **USB D+/D− and CAN-H/L pairs on L1 directly over the L2 ground plane**; keep TMC STEP/DIR/UART short on L1;
24 V heater/fan power as an L3 pour; stitch grounds with vias. Consider **2 oz outer** if heater current runs in outer pours.

## 7. Floorplan pattern (from open layouts: Huvud, acha666, BTT SB2240 copper PDFs)

- **Perimeter = connectors**, grouped by destination edge: **main power + CAN on one edge beside the transceiver**;
  heater/fan/thermistor/probe/endstop/RGB on the hotend edge; stepper connector by the driver; **USB at an accessible edge**.
- **MCU + crystal cluster central**, decoupling hugging power pins, crystal away from switching nodes. RP2040: **QSPI flash tight
  to the MCU**, short length-matched SD0–SD3/SCLK.
- **CAN transceiver adjacent to its connector**, short H/L stubs, **120 Ω termination jumper** right there.
- **TMC2209 QFN-28-EP** by the stepper connector; **exposed-pad thermal-via array** to the GND pour; sense resistors + decoupling at the chip.
- **Heater/fan MOSFETs by the power connector** on a **thick 24 V pour with via stitching**; **flyback Schottky (SOD-323) across each fan**.
- **ADXL345 over a stiff region / near a mounting screw** — rigidly frame-coupled, away from board flex and the hot end, so it measures true toolhead resonance.

Study directly: [Huvud KiCad](https://github.com/bondus/KlipperToolboard/tree/master/PCB/Huvud) ·
[acha666 KiCad 4-layer](https://github.com/acha666/RP2040_ToolheadPCB_SB) · BTT SB2240 `…TOP&BOT.pdf`.

## 8. Thermal & current (toolhead-specific)

- **Hotend heater:** 40–60 W @ 24 V = **1.7–2.5 A**; BTT rates output **5 A max** (board input 6–9 A). Logic-level N-FET
  (check R_DS(on) at VGS 3.3–4.5 V), copper pour + thermal vias under the pad.
- **Heater copper (1 oz, ext, 10 °C):** 2 A ≈ 0.76 mm, 3 A ≈ 1.27 mm — but use a **pour, not a trace**; consider 2 oz outer.
- **Fans:** ~1–1.5 A each; AO3400-class + **mandatory flyback Schottky**; rail-select 5/24 V.
- **Connectors:** **Micro-Fit 3.0 = 5 A/pin** (derate in the hot toolhead environment; parallel pins for heater if near limit).
  SB boards use **XT30 (2+2)** for 24 V+GND+CAN (XT30 handles ~15–30 A).

## 9. Manufacturing (JLCPCB) + first bring-up

**Fab/assembly:** order **4-layer JLC04161H-7628** for a dense board. Economic SMT ≫ cheaper than Standard; **each unique
*extended* part adds ~$3 feeder fee** — RP2040, STM32G0B1, and TMC2209-LA (QFN-28-EP) are all **extended**, so minimize unique
extended types. Put **all SMT on top** (single-sided) to avoid a second reflow charge. For the **TMC2209 exposed pad, use
tented/plugged via-in-pad** so paste doesn't wick and starve the joint. JLC handles 0.5 mm-pitch QFN/QFP routinely.

**Flashing (Katapult → Klipper):**
1. **Enter bootloader.** STM32: hold BOOT + tap RST — ⚠️ **remove 24 V first** (BOOT shares the heater path). RP2040: hold BOOTSEL → USB drive.
2. **Flash Katapult.** `menuconfig`: STM32 → **STM32G0B1**, **CAN on PB0/PB1**, **8 KiB offset**, **1 Mbit**; then
   `dfu-util -a 0 -s 0x08000000:mass-erase:force -D katapult.bin`. RP2040 → drag `katapult.uf2` onto the RPI-RP2 drive.
3. **Find UUID.** Bring up `can0` at bitrate 1000000, then `~/klipper/scripts/canbus_query.py can0` → `canbus_uuid=…`.
4. **Flash Klipper over CAN.** `menuconfig` (same MCU, **8 KiB bootloader** / RP2040 **16 KiB**, **CAN 1 M**), `make`, then
   `~/katapult/scripts/flash_can.py -i can0 -f ~/klipper/out/klipper.bin -u <uuid>`.
5. **Configure.** Re-query → `Application: Klipper`; put `canbus_uuid: <uuid>` in `[mcu]`.
6. **Termination:** enable the board's 120 Ω jumper **only if it's a physical bus end** (measure ~60 Ω across the bus, power off).
   Optionally build Klipper "USB-to-CAN bridge" so one board is both adapter and node.
- **Bitrate:** 1 Mbit is the Klipper standard; must match the host `can0`; set `txqueuelen 128`.

## Sources
BTT EBB (schematic PDFs): https://github.com/bigtreetech/EBB ·
Huvud (open KiCad CAN): https://github.com/bondus/KlipperToolboard ·
acha666 (open KiCad 4-layer): https://github.com/acha666/RP2040_ToolheadPCB_SB ·
Fysetc SB_Combo_V2 (Apache-2.0): https://github.com/FYSETC/SB_Combo_V2 ·
Mellow CAN toolboards: https://github.com/Mellow-3D/Klipper-CAN-Toolboards ·
can2040: https://github.com/KevinOConnor/can2040 · Katapult: https://github.com/Arksine/katapult ·
Klipper CANBUS: https://www.klipper3d.org/CANBUS.html · JLC 4-layer stackup: https://jlcpcb.com/blog/multilayer-pcb-stackup ·
Dr. Klipper G0B1 flash guide: https://drklipper.de/doku.php?id=klipper_faq:flash_guide:stm32g0b1:btt_ebb36_ebb42_can ·
EasyEDA CAN toolhead (OSHWLab): https://oshwhub.com/dongduzhilang/can-36-2240
