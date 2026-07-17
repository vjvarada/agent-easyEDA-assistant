# Stepper Motor Drivers for 3D-Printer Boards

Driver ICs, current-set math, wiring, layout, and multi-driver architecture. Values from
Trinamic/ADI datasheets and the Watterott SilentStepStick reference (the module BTT/FYSETC/MKS clone).

## Comparison

| Driver | IF | RSENSE (module) | I_RMS silicon | I_RMS practical (cooled) | VM range | FETs |
|---|---|---|---|---|---|---|
| A4988 | pins | 0.05/0.068/0.1 Ω | 2 A pk/coil | ~1.0–1.4 A | 8–35 V | integrated |
| DRV8825 | pins | 0.1 Ω | 2.5 A pk/coil | ~1.5–2.2 A | 8.2–45 V | integrated |
| TMC2208 | UART | 0.11 Ω | 1.77 A | ~1.2 A | 4.75–29 V | integrated |
| TMC2209 | UART+addr | 0.11 Ω | 1.77 A | ~1.4 A (BTT 2 A pk w/ air) | 4.75–29 V | integrated |
| TMC2226 | UART+addr | 0.15 Ω | ~2 A | ~2 A (better θJA) | 4.75–29 V | integrated |
| TMC2130 | SPI | 0.11 Ω | 1.77 A | ~1.2 A | 5.5–46 V | integrated |
| TMC2240 | SPI/UART | none (internal ICS) | ~2.1 A (3.0 pk) | ~2 A | 4.5–36 V | integrated |
| TMC5160/5161 | SPI | 0.075 Ω (module) | external-FET | 3.1 A/4.4 pk (BTT); 4.4 RMS/6.3 pk (Duet) | 8–60 V | **external** |

## Current-set math

**TMC2208/09/26/2130 (analog VREF mode):**
`I_RMS = (V_VREF/2.5) · (V_fs/(R_SENSE+20mΩ)) · (1/√2)`, V_fs = 325 mV (TMC2130/22xx high-sense = 180 mV).
Don't omit the +20 mΩ. With 0.11 Ω at VREF = 2.5 V → **1.77 A RMS (~2.5 A pk)**. Community shorthand:
**I_RMS ≈ 0.71·VREF, VREF ≈ 1.41·I_RMS** (measure VREF **with VM powered**; factory pot ~1.2 V ≈ 0.9 A).
**UART mode:** set by `IRUN`/`IHOLD` registers — Klipper `run_current` + `sense_resistor: 0.110` (2226 → 0.150).
([TMC2209 DS](https://www.analog.com/media/en/technical-documentation/data-sheets/TMC2209_datasheet_rev1.09.pdf), [circuitist](https://www.circuitist.com/how-to-set-driver-current-a4988-drv8825-tmc2208-tmc2209/))

**TMC5160/5161/2160 (external FET, GLOBALSCALER):**
`I_RMS = (GLOBALSCALER/256)·((CS+1)/32)·(V_fs/R_SENSE)·(1/√2)`, V_fs = 0.325 V. Keep CS = 31, adjust
GLOBALSCALER 128–255. 0.075 Ω → BTT module 3.1 A RMS/4.4 pk. Current sense is **differential/Kelvin** →
trace resistance cancels. ([TMC5160A DS](https://www.analog.com/media/en/technical-documentation/data-sheets/tmc5160a_datasheet_rev1.17.pdf))

**TMC2240:** integrated current sensing (ICS) — no RSENSE; set via SPI/UART `run_current`. 36 V / 3.0 A max.

**A4988:** `Imax = VREF/(8·RSENSE)` — RSENSE varies by clone (Pololu 0.05 → 2.5·VREF; clone 0.1 → 1.25·VREF;
green 0.2). **The #1 clone gotcha.** **DRV8825:** `Imax = VREF/(5·RSENSE)`; 0.1 Ω → VREF = Imax/2.

## Application circuit — TMC2208/09/26 (SilentStepStick reference)

| Node | Value |
|---|---|
| VS decouple (ceramic at pin) | 100 nF X7R |
| VS bulk (near driver) | ≥47–100 µF (100 µF/A guideline) |
| Charge-pump flying cap CPO↔CPI | 22 nF / 50 V |
| VCP ↔ VS | 100 nF |
| 5VOUT ↔ GND | 2.2 µF |
| VCC_IO | 100 nF |
| RSENSE (BRA/BRB → GND) | 0.11 Ω, 1%, 0.5–1 W |
| VREF ↔ GND | 100 nF + divider/pot |

**TMC2130** (SPI): same topology, 0.11 Ω, VM 5.5–46 V. **TMC5160** (SPI, external FET): 8× N-MOSFET
(e.g. onsemi FDMC8030 40 V, ~10 V gate drive), 100 nF + ≥100 µF/A at bridge, 22 nF charge pump, 2.2 µF
5VOUT, 0.075 Ω Kelvin sense; place driver **close to FETs** with short gate traces.
**A4988/DRV8825:** VMOT bulk ≥100 µF directly at board is critical (missing it + wire inductance → LC spikes kill the IC).

## Wiring modes

**UART (TMC2208/09/26):** single-wire PDN_UART, 1 kΩ series per driver on a shared MCU line.
**TMC2209 address:** MS1=bit0, MS2=bit1 → 4 drivers per UART bus. SPREAD/MS3: GND=StealthChop, VIO=SpreadCycle.
**DIAG** → MCU endstop pin for sensorless homing (StallGuard4). **INDEX** = 1 pulse/4 full-steps. EN low = enabled.

Klipper sensorless (TMC2209): `diag_pin: ^PC0`, `driver_SGTHRS: 255` (255 = most sensitive). TMC2130/5160
use `driver_SGT` (−64…+63) with SG_STOP. ([Klipper TMC](https://www.klipper3d.org/TMC_Drivers.html))

**SPI (TMC2130/2240/5160):** CS (per driver), SCK, MOSI, MISO; 40-bit datagrams. SilentStepSticks need
3 solder bridges moved for SPI.

## Integrated vs external FET

**Integrated** (22xx/2130/2240/A4988/DRV8825): simplest, cheapest, heat trapped in one package → ceiling
~1.4–2 A RMS. Use for typical NEMA17 X/Y/Z/E. **External FET** (TMC5160/5161/2160): power moves to 8 board
MOSFETs you size freely → 3.1–6.3 A peak at up to 48 V. Use for NEMA23/large NEMA17, high-V fast CoreXY, Z arrays.
**Rule: ≤~1.7 A RMS → integrated; >2 A RMS or >36 V → external-FET 5160-class.**

## PCB layout (heat + sense dominate)

- **Thermal:** solder the QFN thermal pad to a copper pour with **9–25 filled vias Ø0.3–0.33 mm, no thermal
  relief**; >0.8 A → 4-layer with ≥5 vias to an inner GND plane. TMC drivers need a fan above ~1.2 A RMS.
- **Sense:** **Kelvin (4-wire)** connection at the resistor pads, not along the current path. TMC5160's
  differential sense inputs Kelvin-cancel trace resistance — route BRA_S/BRB_S as a tight pair. Place RSENSE
  at the BR/GND pins; return to the power-GND star, not logic GND.
- **Motor traces:** size for **peak coil current** (~2–2.5 A) — ~1.5 mm on 1 oz / ~0.9 mm on 2 oz at 10°C.
  Keep chopped coil traces (M1A/B, M2A/B) short, wide, away from VREF/sense/SPI/UART.
- Charge-pump caps hug their pins (tiny pump loop); external-FET driver adjacent to FETs (short gate loop).

## Multi-driver mainboard (BTT Octopus V1.1 pattern)

MCU STM32F446ZET6 (180 MHz); **8 driver sockets / 9 stepper outputs**; **three isolated power inputs**
(logic, motor VM = 24 V only, bed), common GND; per-socket jumpers for UART-vs-SPI + per-driver DIAG jumper;
MCU fans out STEP/DIR/EN per socket; UART = shared 1-wire bus (MS1/MS2 addresses); SPI = shared SCK/MOSI/MISO
+ per-socket CS. SKR/Manta/MKS share the removable-StepStick socket pattern. **Duet 3 6HC:** integrated 6×
TMC5160/2160 external-FET, ≤48 V, 4.4 A RMS/6.3 pk, differential sense.
**Rail choice:** 24 V mainstream; **48 V (≤60 V)** motor-rail-only for high-speed CoreXY (separate HV input for A/B drivers, 24 V for logic/heaters).

## Connectors & protection

- **JST-XH 2.5 mm 4-pin** = de-facto stepper standard: 3 A/contact, AWG 22–28, order A1,A2,B1,B2 (swap within a coil pair reverses direction). >3 A → screw terminals.
- **Dominant failure: hot-plugging a motor** — inductive flyback exceeds FET V_DS and kills the driver instantly. **Never plug/unplug motors with power on.**
- Defenses: **VM bulk 100 µF/A at every bridge**, **TVS across VM** (SMBJ for 24/48 V), reverse-polarity P-FET/eFuse at input, inline fuse. TMC OCP/OTP/UVLO do **not** save the part from out-of-spec inductive over-voltage — hence the external TVS + bulk cap.

### Sources
Datasheets: [TMC2209](https://www.analog.com/media/en/technical-documentation/data-sheets/TMC2209_datasheet_rev1.09.pdf) ·
[TMC5160A](https://www.analog.com/media/en/technical-documentation/data-sheets/tmc5160a_datasheet_rev1.17.pdf) ·
[TMC2240](https://www.analog.com/media/en/technical-documentation/data-sheets/tmc2240_datasheet.pdf) ·
[A4988](https://www.allegromicro.com/~/media/files/datasheets/a4988-datasheet.pdf).
Modules: [Watterott TMC2209](https://learn.watterott.com/silentstepstick/pinconfig/tmc2209/) ·
[SilentStepStick TMC5160 sch](https://github.com/watterott/SilentStepStick/blob/master/hardware/SilentStepStick-TMC5160_v14.sch).
Boards: [BTT Octopus](https://global.bttwiki.com/Octopus.html) ·
[Duet 3 6HC](https://docs.duet3d.com/Duet3D_hardware/Duet_3_family/Duet_3_Mainboard_6HC_Hardware_Overview) ·
[Klipper TMC](https://www.klipper3d.org/TMC_Drivers.html) · [MPS layout](https://www.monolithicpower.com/learning/resources/motor-driver-pcb-layout-guidelines-part-1).
