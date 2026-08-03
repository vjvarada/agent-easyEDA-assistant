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
| J1 | **2×20 stack-through PC104** | C35165 | 4.1k | THT; frozen v1.4 pin map below |
| J2 | microSD push-push | C393941 | 205k | SPI1; **no card-detect switch** on this part |
| J3 | GH1.25 6-pin side-entry (JST-GH compat) | C47018637 | 1.6k | payload umbilical → Jetson (UART1 + PPS) |
| J4/J7/J8 | **JST-XH 2-pin right-angle (XH-2AW)** ×3 | C33132 | 51k | PT1000 probes 1–3, 2-wire: **1=sense, 2=GND** (2 pins only — the old GH1.25 part carried 2 extra shell tabs to GND). Right-angle so the wires exit off the board edge instead of fouling the board above in the stack. 3 A / 250 V / −55…+105 °C. **Changed 2026-08-03 (user): externally wired probes.** J8 = spare channel, DNP OK |
| J5 | **u.FL** U.FL-R-SMT-1(80) | C88374 | 201k | GNSS antenna; glue-dot at assembly (G19) |
| J6 | SWD 1.27 mm 2×5 (ARM 10-pin) | C59983 | 4.6k | **reinstated 2026-08-02**: the plain Pico 2 land pattern includes SWD pads 41–43, so the header IS copper-routable. 1=VTref(3V3) 2=SWDIO 3/5/9=GND 4=SWCLK 10=nRESET(SYS_RST_N). DNP OK (G11) |
| BT1 | CR2032 holder BS-02-A1AJ006 | C964745 | 40k | shared: DS3231 VBAT **+ MAX-M10S V_BCKP** |
| — | 2× spare mag footprints | LIS3MDL C478483 / IST8310 C2683055 | | DNP alternates, NOT pin-compatible (own footprint + stubs) |
| — | CAN split term 2×60 Ω + 4.7 nF | 0603 class | | **fitted-but-DNP** (middle of stack, ICD §6) |

Genuine JST SM06B-GHS-TB (C133065) is **0 stock** at LCSC → GH-compatible clone
baselined; swap back if stock returns at order gate. Passives (0402/0603 100nF/10µF/
10k/4.7k/33Ω/60.4Ω) resolve via jlcpcb-parts + `lib_Device` at plan time — prefer Basic.

## 2. Stack connector — the frozen contract (ICD v1.4 §5.3, do not re-derive)

40 pins: 1/2 VBAT (DNP) · 3/4,9/10,15/16,19/20,23/24,26,30,35/36 GND (14) ·
5–8 +5V · 11–14 +3V3 · 17/18 CANH_A/CANL_A · 21/22 CAN B (reserved, route to DNP
xcvr footprint if space) · **25 PPS (this board is the ONLY driver, 33 Ω at source)** ·
27 ARM_N (in; 10k pull-up to 3V3 **on this board** — the one net every board pulls up) ·
28 SYS_RST_N (open-drain wired-OR; pull-up on PDB only) · 29 PWR_FAIL_N (in; pull-up on
PDB) · 31/32 stack I²C (**test pads only** on this board, no MCU pins spent) ·
33/34 + 37–40 spares (**test pads only**, high-Z) · silkscreen: pin 1 both faces,
`STACK BUS v1.4`, body-frame axes beside U2/U3 (G14).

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
| GP9 | **SPARE** (was CS_RTD) → TP_GP9 | GP26 | CAN_RX ← U11 R (PIO can2040) |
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
      contact per IEC 61000-4-2. ⚠️ The EasyEDA symbol names its pins "1"/"2" with
      no A/K, so **pin 1 is assumed to be the cathode** (matches C2128 in the same
      library). Verify visually before fab; the node is DC-blocked, so a reversed
      part is benign in normal operation and only flips the clamp polarity.
    - **The same antenna is used for bench testing** — there is one RF path, no
      jumpers, no build variants.

- **G10**: GNSS antenna is a distributor buy (active, u.FL, 15–26 dB), not LCSC.
  It is **not on the JLC BOM** and must be ordered as a separate line item.
- **G20/WBS 1.7**: stack connector mated-height sample measurement gates *layout*, not schematic.
- CAN B: route 17/18-style pair from pins 21/22 to a DNP SN65HVD230 footprint only if
  board space allows — decide at placement.
- Q6 final call (UART vs native USB) is firmware-side; hardware covers both (§3 note).

## 6. Pipeline state

- [x] Spec + pin budget (this doc)
- [x] Block plan → `plan.json` (83 parts, 63 nets; **pin refs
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
