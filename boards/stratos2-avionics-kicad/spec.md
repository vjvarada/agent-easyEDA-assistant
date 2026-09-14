# Stratos 2 — Avionics Board build spec (working doc)

Distilled from `inputs/stratos-2/` (private repo cache, v1.4 docs, fetched 2026-08-01):
`avionics_sensing_ics.md` (IC selection) · `stack_bus_icd.md` (frozen pin map) ·
`hardware_gap_analysis.md` (G9/G11/G12/G13/G14/G18) · `prd_systems_engineering_plan.md`
§7/§13 · `diagrams/board_avionics.mmd`. **If this file and the source docs disagree,
the source docs win** — flag the conflict, don't silently pick.

Role: middle board of the 3-board stack (PDB → **Avionics** → Comms). Sensing +
EKF + time-sync master + SD datalog + CAN gateway for the Jetson. 100% JLC turnkey
except the Pico 2 module (hand-soldered, consigned).

## 1. BOM — core (all LCSC-verified live 2026-08-01, all Extended)

| Ref | Part | LCSC | Stock | Role / bus |
|---|---|---|---|---|
| U1 | Raspberry Pi **Pico 2** (RP2350) module | consigned; symbol/footprint **C41407547** ("Raspberry Pi Pico 2", user decision 2026-08-02: no wireless). 49-pin symbol **includes SWDIO/GND/SWCLK pads 41–43** | — | MCU, castellated, hand-soldered; CAN via PIO `can2040` |
| U2 | **BMI088** IMU | C194919 | 4.4k | accel+gyro, sensor SPI, 2 CS + ACC_INT |
| U3 | **MMC5983MA** mag | C404329 | 5.6k | I²C 0x30 |
| U4 | **MAX-M10S-00B** GNSS | C4153167 | 1.3k | UART0 + PPS; u.FL patch antenna; airborne <1g to 50 km |
| U5 | **MS5611-01BA03** baro (sole) | C15639 | 2.5k | sensor SPI (own CS); 10–1200 mbar = full 0–31 km envelope |
| ~~U6~~ | ~~**BMP581** baro (secondary)~~ | ~~C5362283~~ | — | **REMOVED 2026-08-02 (user decision)** — see §4.10 |
| U7 | **SHT31-DIS-B** RH/T | C80862 | 7.3k | I²C 0x44 |
| U8 | **TMP117** precision temp (optional/DNP-able) | C2803242 | 1.1k | I²C 0x48 |
| U9 | **ADS1115IDGSR** 16-bit 4-ch ADC | C37593 | 10.0k | I²C **0x49** (ADDR→VDD); 3× PT1000 probe channels + excitation sense, §4.11. ALERT/RDY open (polled) |
| R_EX1–5 | 10 kΩ **±0.1 % TCR25** 0805 | C2912585 | 4.2k | 3× excitation/ratio + 2× excitation-sense divider. *This is the measurement accuracy* |
| R_FA–R_FC | 100 Ω 0402 | C25076 | Basic | AIN anti-alias/ESD series — outside the measurement path (ADC draws nA) |
| U10 | **DS3231SN** RTC (±2 ppm TCXO) | C9866 | 2.4k | I²C 0x68; CR2032 backup. ⚠️ never sub DS3231MZ |
| U11 | **SN65HVD230DR** CAN xcvr | C12084 | 39k | 3.3 V single-supply; **R_RS = 0 Ω → High Speed mode** (§4.12) |
| D1 | **PESD1CAN** | C2687121 | 143k | CANH/CANL ESD at connector entry. Verified: SOT-23 **pin 3 = common/GND**, pins 1/2 = the two bus lines |
| LED1 | **WS2812B-B/T** | C2761795 | 396k | heartbeat RGB (G12); **VDD straight off +5 V** — the series diode is gone (§4.3) |
| C_DCB / L_B1 / L_B2 / C_RFB / D_RF | GNSS **bias-T + RF ESD** | C1567 / C113111 ×2 / C1525 / C233388 | 497k / 5.8k / — / 7.1k | 47 pF DC block, 2× 27 nH chokes + 100 nF midpoint, 0.5 pF ESD at RF_IN. Values are u-blox's own (§4.13) |
| J1 | **2×20 stack-through PC104** | C35165 | 4.1k | THT; frozen v1.5 pin map below |
| J2 | microSD push-push | C393941 | 205k | SPI1; **no card-detect switch** on this part |
| J3 | **JST-XH 4-pin right-angle (XH-4AW)** | C2908613 | 29k | payload umbilical → Jetson: 1=TX 2=RX 3=PPS 4=GND (§4.14, revised to 4-pin 2026-08-18) |
| J4/J7/J8 | **JST-XH 2-pin right-angle (XH-2AW)** ×3 | C33132 | 51k | PT1000 probes 1–3, 2-wire: **1=sense, 2=GND** (2 pins only — the old GH1.25 part carried 2 extra shell tabs to GND). Right-angle so the wires exit off the board edge instead of fouling the board above in the stack. 3 A / 250 V / −55…+105 °C. **Changed 2026-08-03 (user): externally wired probes.** J8 = spare channel, DNP OK |
| J5 | **u.FL** U.FL-R-SMT-1(80) | C88374 | 201k | GNSS antenna; glue-dot at assembly (G19) |
| ~~J6~~ | ~~SWD 1.27 mm 2×5 (ARM 10-pin)~~ | ~~C59983~~ | | **REMOVED (user decision 2026-08-19, decision 18)** — USB/BOOTSEL UF2 flashing only for this board. The Pico module's own SWD pads (41–43) remain on its land pattern as a bare-wire emergency fallback |
| BT1 | CR2032 holder BS-02-A1AJ006 | C964745 | 40k | shared: DS3231 VBAT **+ MAX-M10S V_BCKP** |
| — | 2× spare mag footprints | LIS3MDL C478483 / IST8310 C2683055 | | DNP alternates, NOT pin-compatible (own footprint + stubs) |
| — | CAN split term 2×60 Ω + 4.7 nF | 0603 class | | **fitted-but-DNP** (middle of stack, ICD §6) |

Genuine JST SM06B-GHS-TB (C133065) is **0 stock** at LCSC → GH-compatible clone
baselined; swap back if stock returns at order gate. Passives (0402/0603 100nF/10µF/
10k/4.7k/33Ω/60.4Ω) resolve via jlcpcb-parts + `lib_Device` at plan time — prefer Basic.

## 2. Stack connector — the frozen contract (ICD v1.5 §5.3, do not re-derive)

40 pins: 1/2 VBAT (DNP) · 3/4,9/10,15/16,19/20,23/24,26,30,35/36 GND (14) ·
5–8 +5V · 11–14 +3V3 · 17/18 CANH_A/CANL_A · **21/22 CANH_A2/CANL_A2 — redundant
contact bond of CAN A (ICD v1.5, decision 21; was the CAN B reserve)** · **25 PPS (this board is the ONLY driver, 33 Ω at source)** ·
27 ARM_N (in; 10k pull-up to 3V3 **on this board** — the one net every board pulls up) ·
28 SYS_RST_N (open-drain wired-OR; pull-up on PDB only) · 29 PWR_FAIL_N (in; pull-up on
PDB) · 31/32 stack I²C + 33/34 + 37–40 spares (**no-connects on this board** —
decision 19 removed even the test pads; the pins stay reserved in the ICD, other
boards may use them) · silkscreen: pin 1 both faces,
`STACK BUS v1.5`, body-frame axes beside U2/U3 (G14).

Electrical rules that bind this schematic: 3.3 V only on signal pins; 33 Ω series at
the source of any driven single-ended line (= PPS here); no pull-ups duplicated except
ARM_N; tolerate rails rising in any order; PESD1CAN at connector entry.

## 3. Pico 2 pin allocation (closes PRD open question Q8 — 26/26 GPIO, it fits)

| GPIO | Function | GPIO | Function |
|---|---|---|---|
| GP0 | UART0 TX → GNSS RXD | GP14 | CS_BARO1 (MS5611) |
| GP1 | UART0 RX ← GNSS TXD | GP15 | GNSS_PPS in (also fans to stack/umbilical, §4) |
| GP2 | I2C1 SDA (U3,U7,U8,U10) | GP16 | BMI088 ACC_INT1 in |
| GP3 | I2C1 SCL | GP17 | PWR_FAIL_N in (stack 29) — flush+close SD log |
| GP4 | SPI0 MISO (sensor SPI) | GP18 | RST_ASSERT out → N-FET → SYS_RST_N (stack 28) |
| GP5 | CS_ACC (BMI088) | GP19 | WS2812B data |
| GP6 | SPI0 SCK | GP20 | UART1 TX → umbilical (Jetson) |
| GP7 | SPI0 MOSI | GP21 | UART1 RX ← umbilical |
| GP8 | CS_GYR (BMI088) | GP22 | ARM_N in (stack 27) |
| GP9 | CAM1_TRIG (PIO; probe at J9, TP removed dec. 19) | GP26 | CAN_RX ← U11 R (PIO can2040) |
| GP10 | SPI1 SCK (microSD) | GP27 | CAN_TX → U11 D |
| GP11 | SPI1 MOSI | GP28 | DS3231 INT/SQW in |
| GP12 | SPI1 MISO | RUN | ← SYS_RST_N net directly (global reset resets us too) |
| GP13 | CS_SD | | |

Notes: gyro INT unwired (polled at EKF rate) — the one sacrifice; mag INT unwired.
The single baro sits on **SPI**, not I²C, so a stuck I²C bus (a hung slave holding
SDA low takes out mag + RH/T + TMP117 + RTC at once) cannot take the altimeter with
it. I²C addresses all distinct: 0x30/0x44/0x48/**0x49**/0x68.
Jetson USB option (Q6): the Pico 2 module's own micro-USB connector serves native-USB
mode with zero board copper — umbilical UART is the baseline; nothing to provision.

## 4. Design decisions made here (flag to user, revisit at review)

1. **PPS fan-out — BUFFERED (changed 2026-08-02, flag upstream)**: MAX-M10S
   **TIMEPULSE is internally tied to SAFEBOOT_N via 1 kΩ** (datasheet §3.1 note 15) —
   anything holding the line low at GNSS power-up bricks the receiver into safeboot.
   Off-board PPS (stack pin 25, umbilical) therefore goes through a 74LVC2G34 dual
   buffer (C7394039), one gate per destination, 33 Ω series after each gate. Raw
   TIMEPULSE stays on-board only (MCU GP15 is high-Z at boot — safe). **This is an
   architecture fix the source repo should adopt** (any board driving stack PPS low
   at power-on = mission-level GNSS loss); flagged for stack_bus_icd/PRD update.
2. **Power domains**: Pico VSYS ← stack +5V. Everything else (sensors, CAN xcvr,
   pull-ups) ← stack +3V3 with local ferrite + bulk per zone; Pico's 3V3_OUT feeds
   nothing. Both are 3.3 V CMOS — compatible; avoids loading the module regulator.
3. **WS2812B runs straight off +5 V — the series diode was REMOVED 2026-08-03.**
   The old rationale ("VDD = 5 V − Vf so 3.3 V data meets VIH = 0.7·VDD") came
   from an older datasheet revision. The **V5 datasheet for the actual LCSC part
   (C2761795) gives VIH = 2.7 V min as an absolute number**, which 3.3 V clears
   at VDD = 5 V, and **VDD = +3.7…+5.3 V** — the diode put VDD ≈ 4.0 V, within
   0.3 V of the floor on a 5 %-low rail. D2 (1N4148WS, C2128) was also at **zero
   stock**. LED1 VDD → +5 V, C_LED 100 nF + **C_LEDB 10 µF** for the ~60 mA burst.
4. **CR2032 shared** between DS3231 VBAT and MAX-M10S V_BCKP (~1.5 µA total draw;
   hot-start GNSS + RTC holdover from one cell).
5. **SYS_RST_N** wired to Pico RUN; board asserts via GP18 + 2N7002/AO3400 —
   asserting resets this board too (intended semantics).
6. **MS5611 on SPI** (not I²C) — keeps the altimeter alive through an I²C bus hang;
   see §3 note. This was already the right call with two baros and is now load-bearing.
7. GNSS RF: 50 Ω microstrip U4→J5 per u-blox MAX-M10 reference; ground keep-out at
   the feed. RESET_N/SAFEBOOT_N left open — datasheet Table 13 confirms internal
   pull-ups (RESET_N 7–13 kΩ, SAFEBOOT_N 6–72 kΩ plus a 1 kΩ series). See §4.13
   for the antenna decision, which changed the RF front end.
8. **Datasheet-verified strappings** (renders in `datasheets/renders/`, 2026-08-01):
   BMI088 SPI mode = PS+NC+GNDA+GNDIO→GND, INT2/3/4 float (DNC per datasheet);
   MMC5983MA I²C mode = SPI_CS→VDDIO (not floated!), CAP pin gets dedicated 10 µF;
   MAX-M10S: V_IO is a separate supply pin →3V3_GNSS, VIO_SEL **open** = 3.3 V,
   SAFEBOOT_N open (internally shares TIMEPULSE via 1 k);
   ADS1115 (renders p3, 2026-08-02): analog input range is **GND..VDD MAX**, which
   is why the excitation is sensed through R_EX3/R_EX4 at ~1.65 V rather than
   tapping 3V3_SENS at the rail; symbol pin names verified against the datasheet
   (1=ADDR 2=ALERT/RDY 3=GND 4..7=AIN0..3 8=VDD 9=SDA 10=SCL).
9. **Pico 2, not Pico 2W** (C41407547, user decision 2026-08-02) — no wireless needed.
   The 49-pin symbol carries the SWDIO/GND/SWCLK pads (41–43), which is what justified
   reinstating the J6 SWD header.
10. **Single barometer — BMP581 (U6) removed (user decision 2026-08-02, flag upstream)**:
    the source PRD v1.3 specifies MS5611 primary + BMP581 "dissimilar secondary".
    We now carry the MS5611 only. Rationale for which one survives: MS5611 is
    10–1200 mbar = the **full 0–31 km envelope**, whereas the BMP581 is 300–1250 mbar
    and out of spec above ~9 km — it was never a full-flight redundant altimeter,
    only a low-altitude/recovery cross-check. GNSS (MAX-M10S, valid to 50 km) remains
    altitude truth per source R8.
    **Accepted consequences:** (a) no pressure-altitude redundancy — a silently biased
    baro is now undetectable from pressure alone, so firmware must cross-check baro
    altitude against GNSS and flag divergence; (b) no second opinion during descent
    and landing detection, where the BMP581's lower noise and higher ODR would have
    helped. Deviation from the source repo — raise it upstream with the PPS-buffer item.
11. **External temperature — 3× PT1000 channels on an ADS1115, MAX31865/PT100 removed
    (user decision 2026-08-02, flag upstream)**: the source PRD specifies one PT100 on
    a MAX31865 (FR-8). We now carry **three** external probe channels instead of one probe (ch1/ch2 populated per the user's two-sensor ask; ch3 = every spare ADC input brought out, DNP-able).
    - **Why PT1000, not PT100 and not an NTC.** A 10 kΩ NTC is ~4.9 MΩ at −70 °C: the
      divider pins within 3 mV of the rail at ~2.7 °C per ADC count. PT1000 spans
      723 Ω (−70 °C) → 1155 Ω (+40 °C), and lead resistance reads as 0.26 °C/Ω instead
      of PT100's 2.6 °C/Ω — which is what makes a **2-wire, 2-pin** probe honest and
      lets the 4-pin Kelvin connector go away.
    - **Why an I²C ADC and not the Pico's.** All three ADC-capable GPIOs (GP26/27/28)
      were already allocated and the budget is 26/26. The ADS1115 costs **zero GPIO**,
      keeps the RTC interrupt, frees GP9 as a declared spare, and gives 16-bit with a
      PGA instead of the RP2350 SAR (~9–10 effective bits in practice).
    - **Ratiometric topology.** 3V3_SENS → R_EX(10 k) → node → probe → GND, per channel;
      AIN2 reads the excitation through R_EX3/R_EX4. Firmware computes
      `Rpt = R_EX · V(node)/(Vexc − V(node))`, so supply drift and the ADC reference
      both cancel. One PGA range (±2.048 V) covers every node ⇒ no gain-match error.
      ≈0.06 °C per LSB.
    - **Self-heating is the real error, and it gets worse with altitude.** 10 kΩ
      excitation puts only **0.09 mW** into the element; at 1 kΩ it would be 2.7 mW,
      which at 30 km (air ~1.5 % of sea-level density, convection collapsed) becomes
      degrees of undetectable warm bias. The resolution given up is worth it.
    - **Residual error budget**: R_EX 0.1 % ⇒ ~0.26 °C; TCR25 over an 80 °C board swing
      ⇒ ~0.26 °C, correctable in firmware since TMP117/SHT31 measure that same board.
      (TCR5 part C2912582 exists but had 361 in stock at 7× the price — rejected on
      supply risk, not performance.)
    - **Accepted consequences**: no 4-wire Kelvin sensing, no gated bias current, and
      no MAX31865 fault register. Open/short probe is still detectable by range check
      (valid window ≈0.22–0.34 V; open reads 0 V, short reads the rail) — firmware must
      implement it, since the hardware no longer flags it.

12. **CAN at maximum bitrate (user decision 2026-08-03)** — `R_RS` changed from
    10 kΩ to **0 Ω (C60485)**. SN65HVD230 datasheet Table 2: a *strong* pull-down
    on RS selects **High Speed Mode**; 10 k–100 kΩ selects **Slope Control**, which
    the datasheet notes trades bus length against edge rate. The 10 kΩ originally
    fitted would have capped the usable rate. The footprint is retained so slope
    control can be restored if EMI testing demands it. Consequence: **no MCU
    standby control of the transceiver** — RS is hard-wired.
13. **GNSS antenna: ACTIVE via u.FL, single path, bias-T POPULATED (user decision
    2026-08-03).** This reverses the "passive patch" assumption the RF section was
    originally drawn under. u-blox *GNSS antennas* app note UBX-15030289 §p7:
    *"the use of an active antenna is always advisable if the RF cable length
    between the receiver and antenna exceeds about 10 cm"*, and a passive antenna
    *"must be connected with a … strip line of maximum 10 cm"*. This board sits
    mid-stack and the antenna mounts remotely, so passive was never viable and an
    on-board patch is impossible (a PCB above and below it).
    - Circuit is u-blox's own (same note, Fig 26): **C_DCB 47 pF** DC block in the
      RF path, **L_B1 + L_B2 27 nH** chokes forming the bias feed from **VCC_RF**
      with **C_RFB 100 nF** at the midpoint, **D_RF** ESD shunt at RF_IN.
      *"It is recommended to power the LNA through VCC_RF."*
    - Budget from MAX-M10S datasheet Table 12: `VCC_RF` = VCC − 0.1 V, `ICC_RF`
      **max 50 mA** (an active antenna draws 3–20 mA), and `Ext_gain` at RF_IN
      **max 30 dB in default low-gain mode** (10–40 dB in bypass mode).
    - **Antenna selection rule: LNA gain 15–26 dB.** The app note: 15 dB suffices
      even for 5 m of cable, no need to exceed 26 dB, and above 35 dB on a short
      cable an overload condition can occur. A 28 dB part (e.g. Taoglas
      AGGP.25F.07.0060A, u.FL, front-end SAW) still fits under the 30 dB default
      ceiling — a SAW filter is worth having with a comms transmitter on the board
      above. **Do not fit the 33 dB hobby-market units without switching the module
      to bypass mode.**
    - `D_RF` = onsemi **ESD9R3.3ST5G**, ultra-low capacitance **0.5 pF**, 8 kV
      contact per IEC 61000-4-2. **✅ POLARITY RESOLVED 2026-08-03 — no change
      needed.** The old caveat (symbol pins named "1"/"2" with no A/K, pin 1
      *assumed* cathode) is confirmed correct on all three axes:
      - **Datasheet** (ESD9R3.3S/D rev 2, p1 + p4): unidirectional single-diode
        symbol, **SOD-923 CASE 514AB STYLE 1 — "PIN 1. CATHODE (POLARITY BAND),
        2. ANODE"**. (STYLE 2 "NO POLARITY" is the bidirectional variant and does
        not apply.)
      - **EasyEDA symbol** (LCSC C233388, footprint
        `SOD-923_L0.8-W0.6-LS1.0-RD`): drawn with the Zener cathode bar on the
        **left = pin 1**, triangle pointing into it. Symbol agrees with the
        datasheet.
      - **Netlist**: `D_RF.1 → GNSS_RF`, `D_RF.2 → GND` ⇒ cathode to the
        protected line, anode to ground — the standard unidirectional clamp.
        Positive transients avalanche at the 3.3 V standoff; negative ones
        conduct forward.

      Note the clamp *must* stay on the module side of `C_DCB`: that node is at
      0 V DC, whereas `GNSS_ANT` carries the ~3.2 V antenna bias, which a 3.3 V
      standoff part would sit right at the edge of. u-blox's Fig 26 placement at
      RF_IN is therefore electrically required here, not just canonical.
    - **The same antenna is used for bench testing** — there is one RF path, no
      jumpers, no build variants.
14. **Umbilical connector J3 = XH-6AW (user decision 2026-08-18; was GH1.25 6P
    C47018637).** Rationale: procurement — XH is ubiquitous and the board already
    carries the same family (XH-2AW probes/cam triggers, C33132), so it adds no
    new connector system. Right-angle for the same reason as the probes (wires
    exit off the board edge under the stack). Pinout unchanged:
    1=3V3_SENSE 2=TX 3=RX 4=PPS 5=GND 6=GND. XH is non-latching where GH latched
    — strain-relieve the umbilical harness at integration.
    **REVISED 2026-08-18 (same day): J3 = XH-4AW (C2908613), 4-pin** — user
    decision: 3V3_SENSE dropped (Jetson infers avionics-alive from UART
    traffic; R_SENSE deleted) and the duplicate ground dropped (one return
    suffices for 115200 UART + the buffered, 33 Ω-damped 1 Hz PPS on a short
    harness). Pinout now: **1=TX 2=RX 3=PPS 4=GND**.
15. **Umbilical UART gets series 33 Ω (R_UTX/R_URX, 2026-08-18 support-circuit
    review).** `JET_UART_TX/RX` were the only harness lines leaving the board
    bare; every other J3 line already had a series element (33 Ω PPS, 1 kΩ
    sense). Same part as R_PPS (C25105). Net split: `JET_UART_TX/RX` stay the
    MCU-side names (GPIO map unchanged); connector side is `JET_TX_UMB` /
    `JET_RX_UMB` — mirrors the PPS_UMB_BUF → PPS_UMB pattern.
16. **Bench power over Pico USB: D_BENCH (SS54, C22452) from Pico `3V3(OUT)`
    into +3V3 (user decisions 2026-08-18).** Requirement: USB alone must power
    the whole board during bench testing — **including CAN** — and USB is NOT
    connected in production. +3V3 is stack-generated, so USB-alone would
    otherwise leave every sensor dead (the Pico's regulator fed nothing by
    design — decision 2). Path: USB → VBUS diode → VSYS → Pico regulator →
    3V3(OUT) → D_BENCH → +3V3.
    - **Diode class is the whole design.** SS54 is a 5 A part loafing at
      ~0.2 A, so Vf ≈ 0.20–0.25 V → bench rail ≈ 3.05–3.1 V, INSIDE the
      SN65HVD230's 3.0–3.6 V spec with margin (a 1 A B5819W landed at/under
      the 3.0 V floor — CAN out of recommended range). **Deliberately NOT an
      ideal-diode IC** (LM66100 class, ~2 mV drop): with a ~0 mV threshold,
      the Pico's regulator would take over the *entire stack 3V3 rail* in
      production whenever the PDB rail reads a few mV below the Pico's own
      setpoint — a hidden overload path. The Schottky's forward drop IS the
      engagement threshold. Accepted residual: worst-case tolerance stack
      (Pico reg high, PDB low) can trickle ~10–50 mA through D_BENCH in
      production — self-limiting (Vf rises with current), harmless, noted.
    - Budget: external 3V3 draw on bench ≈ 150–300 mA peak (GNSS acquisition +
      SD write + CAN TX) vs the module regulator's ~300 mA external
      recommendation — fine for bench, watch if loads grow.
    - In production the stack 3V3 reverse-biases D_BENCH: Pico regulator
      unloaded, decision 2 preserved. VSYS stays hard-tied to +5V — no series
      Schottky — so the heartbeat LED (+5V) also lives on bench USB.
    - **Ops rule: do not plug USB while the board is in a powered stack**
      (back-feeds +5V through the module's VBUS diode; tolerated — both
      ≈5 V — but the USB port may hit current limit). Designator is D_BENCH
      because D2 was already used and removed (decision 3).
    - **Bench CAN recipe (two boards, no PDB):** stack the boards — J1
      passes GND, CANH (17), CANL (18) through; power each board from its own
      USB. The shared rails diode-OR safely by construction: both modules'
      VBUS diodes feed the common +5V, both D_BENCH diodes feed the common
      +3V3 — no source ever sees reverse current. Flight boards keep their
      split termination DNP (ICD 6); the bench bus instead gets a **terminator
      plug: 120 Ω across pins 17/18 pushed into the top board's J1 female
      header**. One plug suffices for a short stack bus at 1 Mbit/s; add a
      second at the other end if error frames appear. A single USB feeding a
      two-board stack usually boots both (shared +5V), but exceeds the USB2
      500 mA default under full load — use one cable per board.

17. **Test points = EasyEDA's native Place→Test Point part (user decision
    2026-08-19; supersedes the same-day C5157243 BD2.0 → C5157266 BD1.5
    progression).** All TPs (12 then; 3 after decision 19) are the
    system-library device **Test-Point**
    (no LCSC id — plan.json carries the `SYS:<uuid>@<lib>` pseudo-id;
    schlayout/schgen/schplan resolve it via `lib_Device.get`), footprint
    **Test-Point-0.5mm**: a bare 0.5 mm pad, multimeter probing only. Still
    dnp/`addIntoBom=false` — the copper is the deliverable, nothing is bought
    or assembled, and the part never appears on the BOM/CPL. In-app the menu
    entry is an interactive mode that snaps onto a wire and inherits its net;
    what it places is this ordinary component, so the pipeline places it like
    any other part (strip block + stub + net port, nets unchanged).

18. **J6 SWD header REMOVED (user decision 2026-08-19; reverses decision 9's
    reinstatement).** Flashing/debug is USB BOOTSEL UF2 only. Accepted
    trade-off, stated at the time of the decision: a firmware update or
    USB-bricking crash on an assembled stack now requires pulling the board
    to reach the Pico's BOOTSEL button and USB port (the ops rule forbids
    USB on a powered stack). Emergency fallback: the Pico module's own
    SWD pads 41–43 are still physically present on its land pattern for
    bare-wire probing. Nets SWDIO/SWCLK deleted (U1.41/U1.43 now
    intentionally unconnected); SYS_RST_N keeps J1.28/U1.30/Q1.3.

19. **Stack-spare test points REMOVED (user decision 2026-08-19).** The eight
    TPs on the unused stack lines — TP_SDA/TP_SCL (J1.31/32 stack I²C) and
    TP_SP1–SP6 (J1.33/34, 37–40 spares) — connected to nothing but the
    connector pin itself (no MCU pins spent, per the ICD), so they and their
    STK_* nets are deleted. J1.31–34/37–40 are now plain no-connects on this
    board; the pins remain reserved bus lines in ICD v1.4 for other stack
    boards. **TP_GP9 removed too (user, same day — user had already deleted it
    on the PCB):** the camera-trigger chain is checkable at J9 (CAM1_TRIG_N),
    and the MCU-side probe (which would distinguish firmware-didn't-fire from
    FET-stage-broken) was judged not worth a pad — R_CTG's pad is probeable in
    a pinch. Three TPs remain: TP_5V, TP_3V3, TP_GND. Trade-off: stack I²C is
    no longer probeable from this board — probe it on whichever future board
    actually drives it. Part/net count: 103→94 parts, 72→64 nets.

20. **Single schematic sheet — net-class closure rule (user decision
    2026-08-19; reverses the same-week 4-page split).** "Other than power/GND,
    all nets of a net class stay on the same sheet; only subsystems with
    disjoint net classes may take their own sheet." Every signal class on this
    board (SPI0, SD/SPI1, I2C1, GNSS UART, umbilical UART, CAN, PPS, camera
    triggers, WS2812) hubs on U1, so the closure pulls the entire design onto
    ONE sheet — accepted explicitly ("if this means only one or two sheets,
    so be it"). The readability laws that motivated the pages (BLOCK_PAD 150,
    FRAME-GAP ≥60, wire-through-body gate, ports-over-convoluted-wires) stay
    in force on the merged canvas.

21. **Redundant CAN A pins on the stack (user decision 2026-08-20, ICD v1.4 → v1.5).**
    J1.21/22 (formerly the CAN B reserve) are bonded to CANH/CANL at the
    connector — a redundant contact pair for the one bus every board depends
    on, since stacking connectors fail by contact (fretting/oxide), not
    copper. Same node: one transceiver, PESD1CAN and split termination
    unchanged. Power was already redundant (4×+5V, 4×+3V3, 2×VBAT, 14×GND).
    Implemented here as surgical stubs + ports at J1 pins 21/22 (no redraw,
    no importChanges — pad nets bound by document-source PAD_NET surgery,
    read-back verified). **PDB and Comms must add the same bond (ICD v1.5)
    for the redundancy to actually exist**; until then the stack works on
    17/18 alone. Silkscreen version string becomes `STACK BUS v1.5`.
    Routing oracle re-run: 117/118, 0 violations (the 1 open is the
    GNSS_VCC_RF bias feed, a deliberate-route RF net).

22. **CAN termination becomes JUMPER-SELECTED (user decision 2026-08-26;
    supersedes the fitted-but-DNP state of decision-era §6).** `R_T1`/`R_T2`
    (2×60.4 Ω) and `C_T` (4.7 nF) are now **populated on every board**, and two
    normally-open solder jumpers — `JP_T1` in the CANH leg, `JP_T2` in the CANL
    leg — sit in series between the bus and each resistor. Both ship **open**,
    so the electrical state is unchanged from DNP: Avionics is a mid-stack node
    (ICD §6) and a third terminator on the bus would drag 120 Ω ‖ 120 Ω ‖ 120 Ω
    to 40 Ω, against the SN65HVD230's 60 Ω minimum load. What changes is the
    cost of being wrong: enabling termination was a rework-station job (place
    three 0603s that were never fitted) and is now an iron and a blob of solder
    on each jumper. Bridge **both** or neither — one closed leg leaves a
    60.4 Ω + 4.7 nF stub hanging asymmetrically off one side of the pair.

    Part: `SparkFun-Retired_SOLDERJUMPER_NO` (`fracktal_library`), footprint
    `SJ_2S-NO` — two 0.635 × 1.270 mm pads on 0.900 mm pitch, **0.265 mm gap**,
    bare copper. `addIntoBom=false` on both documents, so it never reaches the
    BOM or the CPL — the same treatment as the test points (decision 17). New
    nets `CAN_T1`/`CAN_T2` carry each jumper to its resistor.

    `D1` (PESD1CAN) moved with it, from y = −23.774 to **−27.0**: the ESD part
    anchors to the CONNECTOR, and its d(IC,TVS)/d(TVS,conn) ratio was **1.07**
    where the rule wants ≫ 1. Now **2.6**. CAN copper south of U11 was ripped
    up for a re-route — see `routing-brief.md` §4b.

- **G10**: GNSS antenna is a distributor buy (active, u.FL, 15–26 dB), not LCSC.
  It is **not on the JLC BOM** and must be ordered as a separate line item.
- **G20/WBS 1.7**: stack connector mated-height sample measurement gates *layout*, not schematic.
- **Layout constraint (user 2026-08-19): 5 mm keep-out around U1's courtyard for
  all solver-placed parts** — the Pico is soldered on separately, so the iron
  needs clear access around the module. Human-locked parts are exempt. Encoded
  in the placement blocks file (`keepouts`) and enforced by the courtyard-aware
  shove pass; pcblayout/pcbfloor do not read it yet, so re-verify the zone after
  any placement run (scan: unlocked courtyards vs U1 box + 5 mm).
- ~~CAN B: route 17/18-style pair from pins 21/22 to a DNP SN65HVD230 footprint only if
  board space allows — decide at placement.~~ **Superseded by decision 21** — 21/22 now
  bond to CAN A as the redundant pair; the CAN B option is spent.
- **Routing oracle verdict (2026-08-19, Freerouting 2.3.0 via dsngen.py):** the
  frozen placement routes **100% (118/118 connections, 0 violations, 71 vias,
  27 s)** — CONDITIONAL on the pour/plane intent it was scored under: GND
  plane, +3V3/+5V on a power plane (⇒ **4-layer SIG-GND-PWR-SIG — stackup
  needs the user's sign-off**), and 3V3_SENS as a local pour island under the
  sensor field. On bare 2-layer with rails routed as traces the same placement
  completes ~88% — the plane decision is load-bearing, not cosmetic.
- Q6 final call (UART vs native USB) is firmware-side; hardware covers both (§3 note).

## 6. Pipeline state

- [x] Spec + pin budget (this doc)
- [x] Block plan → `plan.json` (83 parts, 63 nets at first freeze; 105 parts,
  75 nets after the 2026-08-18 support-circuit review — decisions 14–16; **pin refs
  are datasheet NAMES**,
  cross-check numbers in the plan `_comment`; validated: no dup/conflict/orphan)
- [x] Datasheet verification of the four risky pinouts (renders kept in `datasheets/renders/`)
- [ ] `schlayout.py --measure` symbol metrics for the new LCSC ids (needs EasyEDA live);
  dump pin name↔number per device and resolve plan refs names→numbers (aliases like
  `SDA/SPI_SDI` expected; duplicate names like MAX-M10S 3×GND expand to all pins)
- [ ] `schplan.py --live` → `schgen.py` → `schlint.py --geom --generated`
- [ ] Placement/routing per `sop-placement-routing.md` (mag keep-out from CAN/power
  traces, baro venting clear of pour, GNSS RF rules, SD near edge, R_EX1-4 close together and away from the bucks so they share one temperature)
- [ ] `mfgexport.py --name Stratos2-Avionics` (no EAGLE rotation preset needed — all
  native footprints)

---

## KiCad schematic re-derived and proved against the fabricated board (2026-09-14)

The KiCad sheet is generated from `plan.json`, so on its own it is only as good as the plan. It is
now **proved** against the article that was actually fabricated: `replicaparity_k.py` compares the
sheet's netlist with the pad nets of `stratos2-avionics-kicad-easyeda-replica.kicad_pcb`, the 1:1
import of the live EasyEDA board, by PARTITION (which pins share a net) rather than by net name --
the two tools name nets differently and always will.

    455 pins compared - 89 nets identical - 0 groupings on either side only - 0 stray pins

Regenerated with the current toolchain at the same time, which brought the readability work done
on the comms board to this sheet: **106 text overlaps -> 5**, 5 redundant labels removed, 12
crossing wires promoted to named tails, frames refitted to their own drawing. Netlist still equals
the plan on all 89 nets.

**Two ERC errors are PRE-EXISTING, not introduced** (verified by running ERC on the previous sheet:
identical): `U13` (USBLC6-2SC6) pins 1 and 3 are declared `Input` in the library symbol and sit on
`USB_DN_J`/`USB_DP_J` with no pin KiCad considers an Output. An ESD array's I/O pins are passive by
nature; the fix is the symbol's electrical type, and this repo does not mutate shared libraries.
Note also that `kicadcheck` reported "ERC 0 at the last schgen_k" for this board -- a *recorded*
value that did not match a fresh run.

Two `frame x wire` overlaps remain: wires that leave their block by more than `FRAME_GROW`, which
`fit_frames` reports rather than swallowing.
