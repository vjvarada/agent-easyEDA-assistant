# Klipper CANbus Toolhead Boards (EBB36/42 class)

The small board on the hotend carriage running a Klipper MCU node, talking to the host over CAN on the
umbilical. Reference designs: BTT **EBB36/42**, Mellow **Fly-SB2040**/**SHT-36/42**, Cartographer.

> To actually **build** one, see [canbus-toolhead-reference-designs.md](canbus-toolhead-reference-designs.md)
> — reproduction-grade block-by-block schematics (STM32G0B1 + RP2040), open-source matrix, stackup, floorplan,
> and the manufacture/flashing workflow. This file covers the concepts behind those designs.

## 1. CAN fundamentals

**Klipper uses classic CAN 2.0B** (not CAN-FD framing) at a single fixed bitrate, even on FD-capable MCUs
(their FDCAN peripheral runs classic CAN — the benefit is deeper mailboxes/higher usable rate vs old bxCAN).
**Bitrate:** 250k / 500k / 1M supported; **1 Mbit** recommended for short toolhead umbilicals, **500k** for
long/marginal cabling. Every node and the host `can0` must match. Host config needs `txqueuelen 128`
(default 10 drops frames → `Timer too close`). ([Klipper CANBUS](https://www.klipper3d.org/CANBUS.html))

**Topology & termination:** linear bus (daisy-chain, **not star**); **exactly two 120 Ω terminators, one at
each physical end** → parallel = ~60 Ω (power off, measure H-to-L, expect ≈60 Ω). In the common 2-node
topology (USB-CAN adapter ↔ single toolhead), the toolhead *is* one end → needs its 120 Ω; boards expose a
**switchable `120R` jumper** so mid-bus nodes (e.g. after adding Cartographer) can remove it. Wrong count
(0/1 → ~120 Ω/open; 3/4 → ~30–40 Ω) is the #1 CAN failure. ([troubleshooting](https://www.klipper3d.org/CANBUS_Troubleshooting.html))

## 2. CAN transceivers

MCU FDCAN/bxCAN gives logic TXD/RXD → transceiver converts to differential CAN-H/L. On a 3.3 V toolhead MCU
use a **3.3 V-supplied** transceiver (no level shift).

| Part | Supply | FD-rated | Notes |
|---|---|---|---|
| **SN65HVD230/231/232** | 3.3 V | to 1 Mbps (classic) | cheap "3.3V CAN" chip; RS pin = mode/slope (10 k–100 k = 15→2 V/µs); marginal at 1 Mbit FDCAN edges, fine at 500k |
| **TCAN332/334** | 3.3 V | **CAN-FD** | correct modern 3.3 V FD part; ±58 V bus-fault, 12 kV IEC ESD; 334 adds standby+bus-wake |
| **TCAN1051** | 5 V (VIO 3–5.5 V) | FD | 5 V drive robustness with 3.3 V MCU via VIO |
| **MCP2542FD** | 5 V | FD to 8 Mbps | Microchip ecosystem |

EBB36/42 is STM32G0B1 FDCAN at up to 1 Mbit, 3.3 V → a 3.3 V FD-class transceiver (TCAN33x family). **For your
own design: TCAN332 (no standby) or TCAN334 (want bus-wake).** ([TCAN332](https://www.ti.com/lit/gpn/TCAN332))

**Application circuit:** 100 nF at VCC + 4.7 µF bulk; D(TXD)←MCU_TX, R(RXD)→MCU_RX at 3.3 V. **Split
termination** (recommended): two 60 Ω in series with the center bypassed to GND via a common-mode cap
(~4.7 nF) — filters common-mode noise; sits behind the `120R` jumper. Tie STB/RS low for normal mode.
Optional common-mode choke + TVS on long/noisy harnesses.

## 3. MCU choices

- **STM32G0B1CBT6** (M0+ 64 MHz, dual FDCAN, 128 KB) — current standard: **EBB36/42 v1.1/v1.2**, U2C v3, many Manta.
- **STM32G431CB** (M4 170 MHz, single FDCAN, FPU) — more compute; some CANable 2.0 adapters.
- **STM32F072C8T6** (M0 48 MHz, classic bxCAN, no FD) — previous gen: EBB v1.0, SHT-36 v1, U2C v1.x.
- **RP2040** — **no CAN controller.** Uses **`can2040`** (Kevin O'Connor's PIO software CAN 2.0B, ≤1 Mbit) →
  needs only a transceiver. This is the **Fly-SB2040** approach. (Alt: external MCP2515+transceiver over SPI, rarely used now.)
- **STM32F042** — Cartographer v3 probe MCU (CAN or USB selectable).

Klipper CAN supported on stm32, SAME5x, rp2040; board must carry a transceiver.

## 4. USB-CAN bridge (host end) & bootloader

Three ways the host (Pi/SBC) reaches the bus:
1. **Dedicated adapter (gs_usb/candleLight):** appears as native SocketCAN `can0`. **CANable/CANable 2.0**
   (G431, FD), CANtact, Waveshare (older 8 MHz MCP2515 units are flaky). ([candleLight](https://github.com/candle-usb/candleLight_fw))
2. **BTT U2C:** v1.x = STM32F072 (stock candleLight), v3 = STM32G0B1 (BTT firmware); bus adapter only,
   selectable termination by the USB-C port. ([U2C](https://github.com/bigtreetech/U2C))
3. **USB-to-CAN bridge mode:** a Klipper-flashed MCU (mainboard or a G0B1 toolhead) built with `CANBUS (on USBx)`
   is simultaneously a node **and** the gateway; needs ≥1 other real node; 1 Mbit recommended.

Node discovery: `~/klipper/scripts/canbus_query.py can0` → `canbus_uuid=…` into `[mcu] canbus_uuid:`.
**Bootloader: Katapult** (`Arksine/katapult`, formerly CanBoot) — flash once via DFU/SWD, build Klipper with a
matching offset (often 8 KiB), then reflash **over CAN** with `flashtool.py -i can0 -u <uuid>` (no unplugging). ([katapult](https://github.com/Arksine/katapult))

## 5. What a complete EBB36 carries

BTT EBB36 CAN v1.2 ([docs](https://github.com/bigtreetech/docs/blob/master/docs/EBB%2036%20CAN.md)):
- MCU STM32G0B1CBT6 + CAN transceiver + `120R` jumper; USB-C with ESD.
- **Onboard extruder driver: TMC2209** (UART).
- **Accelerometer: ADXL345** (SPI) for input-shaping resonance measurement.
- **Hotend heater MOSFET: 5 A max.** Two fan outputs **1 A each (1.5 A peak)**.
- **Thermistor TH0:** 100 kΩ NTC or PT1000 selectable; optional **MAX31865** for PT100/PT1000.
- **Probe/endstop:** BLTouch (5 V servo+signal), inductive/PINDA, general endstop; probe port supplies 5 V.
- Extras: RGB/NeoPixel, I²C header, filament-runout. Input **DC 12–24 V, 6 A**; logic 3.3 V.

Peers: **Mellow Fly-SB2040** (RP2040 + can2040 + TMC2209 + ADXL345, Stealthburner form factor);
**SHT-36/42 v2** (STM32 + TMC2209 + ADXL345, optional MAX31865 / AS5047D encoder).
Probes as CAN spurs: **Cartographer v3** (STM32F042, eddy + ADXL345), **Beacon** (eddy scanner).

## 6. Power (over the CAN cable)

Toolhead powered from **main 24 V over the umbilical** — the same 4-wire cable as CAN: **24 V, GND, CAN-H, CAN-L.**
Onboard: **24 V → 5 V buck** (MPS-class 2–3 A; feeds 5 V fans/BLTouch/probe/NeoPixel) → **5 V → 3.3 V LDO**
(often **AMS1117-3.3**; MCU/transceiver/TMC2209 logic/ADXL345).
**Budget (BTT EBB):** input 12–24 V 6 A; heater MOSFET 5 A; fans 1 A each; total heater+driver+fans **< 9 A**;
a **24 V/4 A fuse** is common. **Watch 24 V sag** — thin/long power pair browns out the transceiver/MCU when
all heaters fire (a classic "works cold, drops when hot" CAN fault).

## 7. Cabling & pitfalls

- 4-wire umbilical: power/GND **≥20 AWG** (heater current + drop), CAN pair **22–24 AWG**. **CAN-H/L must be a
  twisted pair**; shield the bundle on noisy machines, **ground shield at ONE end (host side).**
- **Connectors:** **Molex Micro-Fit 3.0** common at the toolhead (EBB uses a 2×2 for 24 V+GND+CAN); JST-XH at a
  distribution board; JST-PH 2.0 for signal spurs (Cartographer CAN = 4-pin JST-PH).
- **Pitfalls:** (1) termination count → measure ~60 Ω; middle nodes remove `120R`. (2) Old 8 MHz MCP2515 adapters
  drop frames — prefer gs_usb/candleLight. (3) Don't power over USB (VUSB jumper) *and* 24 V; **remove 24 V before
  DFU** (BOOT pulls the heater pin high). (4) All nodes share the umbilical GND — missing/undersized ground shifts
  the transceiver common-mode range. (5) Bitrate mismatch → silent no-comms; forgetting `txqueuelen 128` → dropouts under motion.

## Sources
[Klipper CANBUS](https://www.klipper3d.org/CANBUS.html) · [troubleshooting](https://www.klipper3d.org/CANBUS_Troubleshooting.html) ·
[BTT EBB](https://github.com/bigtreetech/EBB) / [wiki](https://global.bttwiki.com/EBB%20Series.html) ·
[U2C](https://github.com/bigtreetech/U2C) · [Fly-SB2040](https://github.com/Mellow-3D/Fly-SB2040) ·
[Katapult](https://github.com/Arksine/katapult) · [can2040](https://github.com/KevinOConnor/can2040) ·
[candleLight](https://github.com/candle-usb/candleLight_fw) · [Cartographer](https://docs.cartographer3d.com/) ·
transceivers [SN65HVD230](https://www.ti.com/lit/ds/symlink/sn65hvd230.pdf) / [TCAN332/334](https://www.ti.com/lit/gpn/TCAN332) ·
[Voron CAN wiring](https://github.com/viesturz/Voron2Toolbox/blob/main/canbus_wiring.md).

**Open item:** the exact CAN-transceiver silkscreen part on EBB36/42 v1.x isn't in any published BTT BOM —
the board's constraints (3.3 V, G0B1 FDCAN, ≤1 Mbit) pin it to a 3.3 V CAN-FD-class transceiver; TCAN332/334
is the clean first-source choice for a clone/derivative.
