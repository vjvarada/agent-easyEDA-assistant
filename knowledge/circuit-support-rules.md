# Circuit Support-System Rules — the per-interface completeness contract

**What this is.** Every serious interface or subsystem drags a set of support
components behind it — terminators, pull-ups, decoupling, ESD, protection FETs.
A schematic that wires the data pins and forgets the support set is *netlist-
correct and field-broken*. This file is the comprehensive rulebook: for each
interface class, what MUST surround it, with values, severity, and how it is
verified. It is the directive layer for **`.claude/scripts/circuitcheck.py`**,
which enforces every rule marked `CHECK:auto` against a board's `plan.json`
netlist and prints a work list; rules marked `CHECK:manual` are the reviewer's
checklist (the checker still lists the instances so nothing is silently
skipped). Layout-stage rules live in the SOPs, not here.

**Rule discipline** (same as the SOPs): every rule carries APPLIES-WHEN — a
rule fired outside its scope is a myth, and a checker that cries wolf on
correct work gets ignored (calibrated against stratos2-avionics, a sheet built
to these rules, before first use). Severity: **ERROR** = will malfunction or
fail in the field; **WARN** = industry practice, deviation needs a written
reason; **INFO** = worth an eyeball, silence is acceptable.

**DNP semantics**: a `dnp:true` part satisfies "footprint exists" but is
electrically ABSENT — a DNP pull-up is a missing pull-up. The one rule that
*wants* fitted-but-DNP is CAN termination on a non-terminal node.

Cross-references: `sop-interconnect-highspeed.md` (edge-rate/termination
qualifiers), `power-mcu-io.md` (protection circuits in depth),
`klipper-canbus-toolhead.md` (CAN), `pcb-design-rules.md` (fab/DRC),
`sop-placement-routing.md` (the layout myth ledger this file's myth guards
align with).

---

## 1. Power & decoupling (PWR-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| PWR-DECAP-IC | every IC power-pin group | ≥1 local 100 nF-class (10n–470n) X7R cap on that rail, same block as the IC | ERROR | auto (block-scoped) |
| PWR-BULK-RAIL | every power rail with consumers | ≥1 bulk cap ≥4.7 µF somewhere on the rail | WARN | auto |
| PWR-EN-DEFINED | any regulator/IC EN, PS, mode strap | tied high/low or driven — never floating | ERROR | manual (datasheet pins) |
| PWR-INPUT-RPP | external user-connectable supply input (battery, barrel, screw terminal) | reverse-polarity protection: series Schottky (low current) or high-side P-FET; **P-FET at ≥20 V input needs gate-source Zener** (VGS(max) ±20 V) | ERROR | manual |
| PWR-INPUT-TVS | same | TVS above operating V, below downstream abs-max | WARN | manual |
| PWR-INPUT-FUSE | same | fuse/polyfuse on the board or documented upstream | WARN | manual |
| PWR-BACKFEED | two supplies can meet on one rail (USB + external, module VBUS diode + stack rail) | diode-OR / P-FET ideal diode so neither back-drives the other; a bare RP Pico VSYS tied to a system 5 V rail back-feeds that rail from USB via the module's internal diode. If the requirement is the OPPOSITE — "USB alone must power the board in test" — the fix is a Schottky FROM the module's regulator OUTPUT into the system 3V3 rail (reverse-biased in production, ~VDD−0.3 V on bench; check every load's min-V at that level), plus a written ops rule for USB-while-stacked (stratos2 decision 16) | WARN | manual |
| PWR-COIN-NOCHARGE | primary lithium coin cell (CR2032) present | NO charging path: no passive/diode bridging any rail to the coin net (UL1642); ICs on it must be charge-free (DS3231 VBAT ok; beware "trickle charge" RTCs) | ERROR | auto (bridge detection) |
| PWR-ANALOG-SEP | precision analog zone shares a digital rail | ferrite bead or RC into a named analog rail + its own bulk/HF caps | INFO | auto (rail exists → pass) |
| PWR-LDO-CAPS | discrete LDO | input + output caps per datasheet incl. stability chemistry/ESR | ERROR | manual |
| PWR-BUCK-SET | discrete buck | input cap hard against VIN/GND (hot loop), bootstrap cap, FB divider values, catch diode/sync rating, inductor Isat > Ipk | ERROR | manual |
| PWR-OUT-PIN | IC pins that SOURCE power (VCC_RF, VREG, 3V3_OUT) | decouple per datasheet only — do not demand a standard decap; never treat as a supply input | INFO | auto (name list) |

## 2. I²C (I2C-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| I2C-PU-PRESENT | every I²C bus with ≥1 real device | exactly ONE populated pull-up per line (SDA and SCL each); zero = dead bus; >1 pair = combined R too strong | ERROR (0) / WARN (>1) | auto |
| I2C-PU-VALUE | same | 1 k–10 k; 2.2 k–4.7 k typical at 3.3 V / ≤400 kHz; go low (1–2.2 k) for heavy bus capacitance, high (10 k) only for light single-device buses | WARN outside 1k–10k | auto |
| I2C-PU-RAIL | same | pull-up rail = IO rail of the LOWEST-voltage device on the bus. Same nominal voltage but different net (e.g. behind a ferrite) is acceptable — note the back-power path | ERROR (V mismatch) / INFO (net mismatch) | auto |
| I2C-ADDR-UNIQUE | ≥2 devices on one bus | all 7-bit addresses distinct incl. strap pins | ERROR | manual (checker lists devices) |
| I2C-LEVEL | devices on different IO voltages share a bus | level shifter (BSS138 pair or IC) | ERROR | auto (V compare) |
| I2C-STUB-BUS | bus nets exist but carry no IC (pass-through/test) | pull-up rules N/A; termination lives at the real bus ends | — | auto (classified, skipped) |

Myth guard: pull-ups are per-BUS, not per-device; do not add a pair next to
every sensor.

## 3. SPI (SPI-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| SPI-CS-DEFINED | every slave CS | defined inactive level before host GPIO init: external pull-up, or verified internal pull-up (BMI088 CSB has one; MS5611 does not), or slave provably harmless when floated | ERROR (SD/flash) / INFO (sensors — verify internal) | auto presence, manual verdict |
| SPI-MISO-SHARE | >1 slave shares MISO | all slaves tristate MISO when deselected (CS discipline); a non-tristating device needs a buffer | INFO | auto (lists sharers) |
| SPI-SERIES-TERM | trace > critical length for the edge rate (see sop-interconnect-highspeed table) | 22–33 Ω source termination at the DRIVER pin | INFO | manual (layout-coupled) |

Myth guard: no blanket series resistors on short on-board SPI; no impedance
control for SPI at hobby clock rates.

## 4. CAN (CAN-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| CAN-XCVR | CANH/CANL nets exist | driven by a transceiver, never MCU pins | ERROR | auto |
| CAN-TERM-120 | every CAN bus | **exactly two 120 Ω terminations, one at each PHYSICAL end** (bus reads ~60 Ω). Node design rule: carry the termination FOOTPRINT (split preferred: 2×59–62 Ω + 4.7 nF to GND for EMC); populate ONLY if this node is a bus end. Mid-bus node ⇒ fitted-but-DNP is the CORRECT state | ERROR (no footprint) / MANUAL (populate decision = topology) | auto footprint+DNP status |
| CAN-ESD | bus leaves the board | CAN-rated TVS (PESD1CAN class) at the connector entry | WARN | auto |
| CAN-RS-MODE | transceiver has RS/S/STB/SILENT pin | explicitly tied: 0 Ω/strong pull-down = high-speed, 10 k–100 k = slope control, never floating | ERROR | auto |
| CAN-VIO | 5 V transceiver with 3.3 V MCU | TXD/RXD level compatibility (MCP2551-class needs divider on RXD; 3.3 V parts like SN65HVD230/MCP2562FD avoid it) | ERROR | manual |
| CAN-CMC | known EMC failure only | common-mode choke — NOT a default; can ring/transient. Myth guard: absence is not a finding | — | — |

## 5. UART / RS-485 (UART-*, RS485-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| UART-OFFBOARD | TX/RX leave the board on a harness | series 22–100 Ω per line (damping + first-line ESD) and/or ESD array at the connector | WARN | auto |
| UART-CROSS | any UART link | TX→RX crossover correct (name both nets from ONE side's perspective and document it) | ERROR | manual (checker lists pairs) |
| RS485-TERM | RS-485 bus | 120 Ω at both physical ends only (topology, not impedance-controlled routing — see SOP) | ERROR | auto (when xcvr present) |
| RS485-BIAS | RS-485 bus | fail-safe bias at ONE point: ~560–680 Ω A→VCC, B→GND (unless every xcvr is true fail-safe) | ERROR | auto |
| RS485-DIR | half-duplex DE/RE | pulled to RECEIVE at boot | ERROR | auto (gate-style) |
| RS485-PROT | bus leaves enclosure | TVS + GND reference wire in the cable | WARN | manual |

## 6. USB (USB-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| USB-SERIES-R | controller datasheet requires external termination (RP2040/RP2350 discrete: 27 Ω±1 % each line; many MCUs integrate it) | per-datasheet series R at the PHY pins. Myth guard: do NOT blanket-add 22 Ω when termination is integrated | ERROR | auto (when D+/D− present) → manual value |
| USB-ESD | connector is user-pluggable | ESD array; ultra-low-cap (<1 pF) mandatory for HS480, any TVS array fine for FS | ERROR (HS) / WARN (FS) | auto |
| USB-CC-PD | USB-C device port | 5.1 k Rd on EACH CC pin (else no power from C-to-C cables). A deliberate A-to-C-only waiver must be written down (TD Toolboard precedent) | WARN | auto |
| USB-VBUS-CAP | device port | VBUS decoupling ≤10 µF at the connector (inrush spec) + 100 nF | WARN | auto |
| USB-VBUS-PROT | host/OTG port sourcing VBUS | current limit / power switch + TVS | ERROR | manual |
| USB-DIFF-90 | HS480 only | 90 Ω differential routing; FS on short runs is topology-only (SOP) | layout | — |

## 7. Off-board & ESD (ESD-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| ESD-CONN-GND | every connector | ≥1 GND return pin (RF shield counts) | ERROR | auto |
| ESD-OFFBOARD | every signal on a harness connector (leaves the board/enclosure) | at least one of: series R/FB, RC, TVS between connector and silicon. Board-to-board (stack) and debug headers exempt — note system-level owner instead | WARN | auto |
| ESD-HUMAN | user-touchable connectors (USB, SD slot, buttons, exposed headers) | dedicated ESD array or documented enclosure mitigation | WARN | auto (flags human-class) |
| ESD-RF | antenna/RF connectors, **RECEIVE-only** | ultra-low-cap shunt ESD (≤0.5–0.9 pF) at the RF pin per the radio's app note; never a generic TVS (capacitance detunes) | WARN | auto |
| ESD-RF-TX | antenna port on a **TRANSMIT** radio | the clamp must **stand off above the PA's peak RF voltage**, not just the DC rail: V_peak = √(2·P·50 Ω), so GSM Class 4 (2 W / 33 dBm) = **14.1 V peak** and DCS Class 1 (1 W) = 10.0 V. A receive-grade 3.3 V part (ESD9R3.3ST5G: 4.8 V breakdown) conducts on **every burst** and destroys itself. Need >15 V standoff AND <1 pF — that is the polymer-suppressor class (PGB1 family), **0603 and larger only**. If no qualified part exists, leaving the land EMPTY is the correct answer, recorded as a decision | WARN | manual |
| ESD-GPIO-EDGE | plain GPIO to the outside world | series 100 Ω minimum; open-drain FET stage when the far side is a different voltage domain (camera XVS pattern) | WARN | covered by ESD-OFFBOARD |

## 8. Discrete drive: FETs, open-drain, straps (DRV-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| DRV-GATE-DEFINED | every FET gate driven by an MCU/logic pin | pull to the OFF state (N-FET low-side: 10 k–100 k to GND; P-FET high-side: to source) so the load is off while the GPIO floats at reset/boot | ERROR | auto |
| DRV-GATE-SERIES | large gate charge (power FETs on PWM) | series gate R sized for driver current; signal FETs (2N7002) exempt | INFO | manual |
| DRV-FLYBACK | inductive load (relay, solenoid, motor winding) | flyback diode or TVS across the load | ERROR | manual |
| DRV-OD-PULLUP | open-drain net (interrupts, resets, fault lines) | exactly one pull-up somewhere on the net — may be internal (verify) or on another board (document WHERE) | WARN | auto (lists candidates) |
| DRV-STRAP | MCU boot straps (BOOT0/IO0/BOOTSEL...) | defined per datasheet; modules that handle it on-module exempt | ERROR | manual |
| DRV-RESET | reset nets with multiple potential drivers | all drivers open-drain/open-collector (a push-pull driver on a shared reset fights the others) | ERROR | manual |

## 9. Analog / ADC (ADC-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| ADC-RC | every used ADC input | series R + shunt C (anti-alias + charge-kickback reservoir); keep the R OUT of the measurement path for ratiometric sensing | WARN | auto |
| ADC-RANGE | input node can exceed the ADC range | divider/clamp so worst case fits (ADS1115: AIN ≤ VDD regardless of PGA) | ERROR | manual (plan _verified) |
| ADC-RATIO | RTD/bridge sensing | excitation and reference from the same source so drift cancels; matched-tempco resistors | INFO | manual |
| THERM-STD | 3D-printer thermistor input | 100 k NTC + 4.7 k pull-up to clean rail + RC, quiet-ground referenced | ERROR | auto (domain boards) |
| SENSE-KELVIN | current shunts | kelvin connection (layout stage) | layout | — |

## 10. Clocks & timing (CLK-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| CLK-XTAL-CAPS | discrete crystal | two load caps ≈ 2·CL − C_stray (typ 10–22 pF); modules/integrated-resonator ICs (Pico, DS3231SN) exempt | ERROR | auto (when crystal part present) |
| CLK-XTAL-DRIVE | datasheet asks | series drive-limit R | WARN | manual |
| CLK-PPS-FANOUT | a timing pin doubles as a strap (MAX-M10S TIMEPULSE↔SAFEBOOT_N) | buffer before any off-board load can hold it at power-up | ERROR | manual (stratos2 precedent) |

## 11. LEDs & indicators (LED-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| LED-SERIES-R | every plain LED | series resistor sized for If | ERROR | auto |
| LED-WS2812 | addressable LED | 100 nF per LED + bulk for the burst (~60 mA/LED) + first-LED DIN series R 33–500 Ω (harness/hot-plug protection; short on-board runs INFO) | WARN/INFO | auto |
| LED-WS2812-VIH | data driven from a lower rail than LED VDD | VIH from the ACTUAL part revision's datasheet, not the folklore 0.7·VDD (WS2812B-B/T V5: VIH = 2.7 V abs — 3.3 V drive on 5 V VDD is in spec; older revisions are not) | ERROR if violated | manual |

## 12. Storage & cards (SD-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| SD-PULLUPS | microSD in SPI mode | pull-ups 10 k–100 k on CS/DAT3 (deselect before host boots), DAT1, DAT2 (unused pins must not float — current draw + bus errors) | ERROR (CS) / WARN (DAT1/2) | auto |
| SD-DECAP | any SD/microSD slot | 100 nF + ≥10 µF at the socket VDD (card inrush) | ERROR | auto |
| SD-CMD-PU | 4-bit SD mode | CMD pull-up 10 k–100 k | ERROR | auto (SD-mode nets) |
| SD-ESD | card slot user-accessible in the field | ESD consideration on card lines (array or enclosure argument) | WARN | auto (human-class flag) |

## 13. RF / GNSS (RF-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| RF-DCBLOCK | antenna bias (active antenna) present | series DC block (tens of pF C0G) between bias node and receiver RF input | ERROR | auto (bias detected) |
| RF-BIAS-T | active antenna | choke(s) (~27 nH class) + bypass at midpoint, fed from the radio's antenna-supply pin (u-blox: VCC_RF, ≤50 mA, ext gain ≤30 dB default mode) | ERROR | auto (structure) |
| RF-ANT-ACTIVE | RF cable > ~10 cm (u-blox app note) | active antenna, bias POPULATED (not DNP) | ERROR | manual |
| RF-ESD | see ESD-RF | | | |
| RF-50R | RF trace | 50 Ω microstrip + ground keep-out at feed. **The keep-out is COPLANAR — the feed's OWN layer only.** The reference plane underneath must stay SOLID, unbroken copper: clearing it turns a 50 Ω microstrip into a >100 Ω line with no return path. "Keep-out on all layers" is the correct answer for an INDUCTOR (eddy currents) and the destructive one for a feed line | layout | — |
| RF-ANT-ONBOARD | the radiator itself is ON the PCB (trace/chip antenna) | **then** clear ground on EVERY layer under and beside it — the opposite of RF-50R, because there is no transmission line to reference. An off-board antenna on u.FL/SMA has no radiator on the board and this rule does not apply | layout | manual |
| RF-KEEPOUT-SCOPE | judging clearance around an RF feed | A keep-out excludes **pours, fills and (with NO_WIRES) tracks — never PADS.** So "make the keep-out bigger" cannot fix a clearance number set by a component's ground pad. **Rank the copper near a feed by OWNERSHIP first:** a pi-network shunt's ground (C/R to GND), or the module's own ground flank either side of the RF pin, is *supposed* to be tight — a shunt with a long ground stops being a shunt. Only copper that belongs to no part of the RF chain is a candidate defect. Verified on stratos2-comms: the four closest objects at 0.21–0.31 mm were all RF-chain grounds; the nearest incidental copper was a GND via at 0.512 mm | layout | manual |
| RF-Z-TOLERANCE | a computed trace impedance is off 50 Ω on an UNCONTROLLED stackup | **Put a number on it before re-routing.** Γ=(Z−Z₀)/(Z+Z₀); worst case over electrical length is the λ/4 transformer, Z_in = Z²/Z_L. A **54 Ω** line in 50 Ω is VSWR 1.08 / 0.006 dB, worst case VSWR 1.17 / 0.026 dB — against a real whip antenna's **VSWR 1.5–2.5**, which is why modules spec < 2:1 at the port. And ±4 Ω is **inside the ε_r spread** of an uncontrolled FR-4 stackup (the same geometry computes 52–57 Ω over a realistic range), so the deviation is not resolvable on paper. **The fix is the pi network and a VNA sweep at bring-up, not a wider trace** | layout | manual |
## 14. System/board-level (SYS-*)

| ID | APPLIES-WHEN | Requirement | Sev | CHECK |
|---|---|---|---|---|
| SYS-TP | any board going to bring-up | test points on every rail + GND + key buses | INFO | auto |
| SYS-DNP-LAND | any DNP / "fit if needed" land kept as a future option | the land's FOOTPRINT must fit a real, orderable part of the class it reserves, and the intended part class must be named in the land's own `_why`. A 0402 land reserving a part that only exists in 0603 is not an option, it is a comment — verified 2026-09-22 on `R_ANTESD`. Also: a reserved land must carry `dnp: true`, or the BOM orders it (stratos2-comms defect B1 shipped a 0 Ω short across a 2 W PA) | WARN | manual |
| SYS-ICD-LEDGER | multi-board stack/bus signals | every shared net's pull-up/termination/driver OWNER written in the ICD; a net "pulled up on some other board" with no ledger entry is a latent float | WARN | manual (checker lists inter-board nets) |
| SYS-MAINS | AC anywhere on the board | ≥3–4 mm creepage + slot, SSR/opto isolation; EasyEDA has no creepage DRC — net-class clearance enforces it | ERROR | manual |
| SYS-HEATER | heater/fan MOSFET (printer domain) | gate pulldown (DRV-GATE-DEFINED) + flyback for inductive + trace/pour ampacity (15 A bed ≠ trace) | ERROR | manual + layout |
| SYS-STEPPER | stepper driver | VM bulk cap + TVS per driver; NEVER hot-plug motors (doc note on silk/docs) | ERROR | manual |

---

## Myth ledger (do NOT enforce — firing these erodes trust in the checker)

1. **22 Ω on every USB pair** — only when the PHY datasheet asks; integrated
   termination is common.
2. **Common-mode chokes on CAN by default** — EMC fix, not a checklist item.
3. **Impedance control for USB-FS / CAN / RS-485** — topology rules only (SOP).
4. **I²C pull-ups per device** — one pair per bus.
5. **0.7·VDD VIH folklore on WS2812** — read the actual revision's datasheet.
6. **External pull-up on every SPI CS** — verified internal pull-ups count
   (BMI088); demand evidence, not a resistor.
7. **Series diode/level shifter for 3.3 V→5 V logic** — check the receiver's
   real VIH first.
8. **ESD array on board-to-board keyed connectors** — system-level concern;
   the stack/backplane owner handles it (but see SYS-ICD-LEDGER).
9. **A cap on every net that looks noisy** — caps on comms lines (CAN, USB,
   UART) outside a datasheet-specified filter break edges; don't add them.

## How a review runs (the executable loop)

1. `python .claude/scripts/circuitcheck.py --board <name>` — evaluates every
   CHECK:auto rule against `plan.json` (netlist + parts + DNP + the JLCPCB
   SQLite mirror for part identity). Exit 0 clean / 1 ERROR-level findings /
   2 WARN-level only.
2. The MANUAL sections of its report are the reviewer's per-instance
   checklist — each names the nets/parts so the datasheet lookup is targeted.
3. `python .claude/scripts/schlint.py expected.json` (live) — proves the drawn
   sheet matches the plan the review ran against. circuitcheck judges the
   DESIGN; schlint proves the SHEET is that design.
4. Findings feed plan.json edits (new support parts = plan parts + nets), then
   the normal schlayout → schgen chain.
