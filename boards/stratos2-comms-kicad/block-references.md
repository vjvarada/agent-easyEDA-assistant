# Block reference layouts — stratos2-comms-kicad

What each placement block is laid out FROM, read on 2026-09-15 from the reference boards and the
vendor datasheets, by eye (rendered pages and board crops in `.tmp/ref/`) and by measurement
(`.tmp/ref/rpi.snap.json`, `refplace_k learn`). The machine-readable half is
`block-templates.json`: `matched` = satellite slots measured off the fabricated avionics board,
`neighbours` = where a block's anchor sits relative to the RP2350, measured off Raspberry Pi's
own RP2350 minimal design, `rules` = what the datasheet says about each block's satellites.

Overlap is judged on each footprint's **F.CrtYd courtyard** (the composer's `part_box`, and
`placescore`), never on a bounding box or the silkscreen.

## RP2350 core — `mcu_core`, `mcu_flash`, `mcu_xtal`, `mcu_vreg`, `mcu_core_bulk_3v3`

Sources: **RPI-RP2350A-MINIMAL R4** (Raspberry Pi, MIT; `.tmp/ref/rpi-mcu-crop.png`) and the
fabricated **stratos2-avionics** board (same LCSC parts; `block-templates.json` `matched.mcu_core`).

Measured on the Pi board, RP2350 at the origin, KiCad y-down, chip at rot 0:

| part | what | dx | dy | notes |
|---|---|---|---|---|
| C8, C13, C15 | 0402 decoupling, W ring | −6.5 | −3.4 … +1.4 | 2.2–3.0 mm pad-to-pad from the QFN |
| C11, C14, C17 | 0402 decoupling, E ring | +6.5 … +7.1 | −3.0 … +0.4 | |
| C6, C7 | 1V1 caps, N | +2.0 | −4.6 / −5.6 | stacked under the inductor |
| L1 | VREG inductor | +2.0 | −7.2 | directly on VREG_LX, N-E |
| C12, R7, R8 | USB series R + cap, N | −2.1 … −0.1 | −7.4 | the USB corridor goes straight N |
| C18, C10, R2 | S ring | −1.8 … +0.8 | +6.1 … +6.9 | |
| C3, C4 | crystal load caps | −1.4 / +1.6 | +9.0 | between the ring and the crystal |
| X1 | crystal 3225 | 0.0 | +12.4 | S of the chip, centred on XIN/XOUT |
| U3 | QSPI flash SOIC-8 | −6.95 | −12.7 | N-W, at the QSPI corner (pins 53–60 are the N-W corner at rot 0) |
| C5 | bulk 0805 | +9.0 | −11.0 | N-E |

Avionics (`refplace_k show --anchor U1`): ring 5.8–6.2 mm from centre (pad gap 1.7–2.5 mm),
X1 at (−3.25, +6.5), L_VREG at (+3.25, −6.4), C_1V1 at (+1.6, −6.6). Same picture, tighter.

Rules applied: every decoupling cap on the side of its own pin at 2.2–3.0 mm pad-to-pad; the
flash on the QSPI corner; the crystal on XIN/XOUT with its load caps between; the inductor on
VREG_LX with the 1V1 caps under it; the USB series resistors on the N side in a straight corridor
to the connector.

## SIM800C — `gsm_mod`, `gsm_rf`, `gsm_sim`, `gsm_pwr`, `gsm_pwr_bulk_*`

Source: **SIM800C Hardware Design V1.05** (`datasheets/pdf/sim800c.pdf`).

- **VBAT** (§4.1, Fig. 6, p17): 100 µF low-ESR + 1–10 µF ceramic + 33 pF + 10 pF + a 5.1 V zener
  "as close as possible to the VBAT pins"; 2 A bursts. Fig. 7: the reference +5 V supply IS a
  MIC29302 with 330 µF + 100 nF on its output. So `gsm_pwr_bulk_4v0` belongs at the module's
  VBAT pins, and `gsm_pwr` (the MIC29302) between the +5 V entry and the module.
- **Antenna** (§4.13.1, Fig. 37, p36; §5.2.1, p39): RF test connector "as close as to the
  module's antenna pin"; matching R101/C101/C102 between them on a 50 Ω trace; RF trace as short
  as possible, never across the board, far from the SIM card and power ICs. So `gsm_rf` (J2 +
  C8, R3, C9, R4) sits at the module's ANT corner, on the board edge.
- **SIM card** (§4.8.2, p31; §5.2.3, p39): holder "near the module, as near as possible", far
  from the antenna; 100 nF on SIM_VDD close to the holder; 51 Ω series + 22 pF on RST/CLK/DATA;
  ESD (D4) at the holder. So `gsm_sim` is adjacent to the module on the side AWAY from the
  antenna corner, its nine satellites on its own pin side.
- **Layout** (§5.2.2): VBAT trace short and wide; GND pins 36/37 shortest to the source ground.

## MIC29302 — `gsm_pwr`

Source: **MIC29302A** (`mic29302awd-tr.pdf`, §4.1, p12): 10 µF output capacitor for stability
(electrolytic is fine), 0.1 µF input when fed from a high-impedance source; TO-263-5, tab = OUT.
Rules applied: input cap at IN (pin 2), output cap at OUT (pin 4 / tab), FB divider at pin 5,
all on the lead side; the tab wants copper (thermal), so nothing sits on the tab side but copper.

## SN65HVD230 — `can_xcvr`, `can_term`

Source: **SN65HVD230** (`sn65hvd230dr.pdf`, §13.1–13.2, Fig. 44, p33–34):

```
 TXD ─ R2 ─┐            ┌─ R7 ─┬─ C7 ─ GND      C8, C9 filter caps and the
        C1 │            │      │                TVS D1 AT THE CONNECTOR
 Vcc ─ C2 ─┤    U1      ├─ R8 ─┘
        C3 │ (logic W)  │ (bus E)  ──► J1
 RXD ─ R3 ─┘   Rs: R4/C4 top-right
```

Rules applied: bypass caps at the Vcc/GND pins on the logic side; series resistors on TXD/RXD
on the logic side; the split termination (`can_term`: R26, R27, C42, JP1, JP2) on the bus side
between the transceiver and the stack header; the TVS (D1) at the connector end.

## TXS0108E — `lvl_shift`

Source: `txs0108epwr.pdf` (land pattern p36; no layout example). Rules applied: one cap at
VCCA (pin 1 side) and one at VCCB (pin 20 side), the bulk cap beside either, the OE pull-down
at pin 8; the part sits between the two domains it joins (RP2350 UART ↔ SIM800C).

## Ra-01SH LoRa module — `lora`

Source: **Ra-01SH V1.1** (`ra-01sh.pdf`, p9 dimensions, p12–13 design guide): 16 × 17 mm
castellated module, IPEX antenna socket at one corner; "the antenna position must be far from
metal"; 3V3 supply via LDO, ESD on the 3.3 V input recommended, series 10–100 Ω on IO lines.
Rules applied: module on a board edge with the IPEX corner outboard, nothing under the antenna
corner; its decoupling (C33, C34) at the 3V3 pin, the reset pull-up (R14) at RST.

## Connectors and the rest

- **u.FL** (`u.fl-r-smt-1-80.pdf`): the vendor land pattern is the footprint; sits at the edge.
- **USB-C** (`usb_if`, locked by the user): ESD (U2) and the CC/series resistors at the
  connector, between it and the RP2350's USB pins (Pi board: R7/R8 on the chip's N side).
- **Buzzer** (`tmb12a05.pdf`): 12 mm can; driver Q1 + R16 + flyback D3 beside its pins.
- **Stack header, boot/reset, LED, bench regulator**: user-locked; their satellites lane on the
  pin side per the avionics templates (`matched.stack_if`, `matched.usb_if`).

## The blocks on the user's fixed parts -- `heartbeat_led`, `mcu_boot`, `usb_if`, `stack_if` (step 3a, 2026-09-15)

Source: **stratos2-avionics-kicad**, the fabricated board. Its frame is the comms frame shifted by
(-12.5, +27.5) mm, and J1, the USB-C, both buttons and the LED sit at the SAME positions on both
boards -- so the human's satellites round those parts are the answer for these blocks, not an
analogy. Measured with the snapshot (`.tmp/step3/`), read by eye on the render crops
(`.tmp/step3/avionics-top-N.png`, `-S.png`). World deltas, KiCad y-down, from the anchor's centre:

| anchor (rot) | human part | what | dx | dy | rot | comms part |
|---|---|---|---|---|---|---|
| J6 USB-C (180) | R_CC1 | CC1 pull-down, under the shell | +3.00 | +5.48 | -90 | R9 |
| | R_CC2 | CC2 pull-down, under the shell | -2.00 | +5.48 | -90 | R10 |
| | U13 | protection array, centred under the shell | +0.60 | +6.03 | 180 | U2 |
| U1 RP2350 (0) | R_USBP | D+ series R at the MCU's USB pins | -0.61 | -10.78 | -90 | R29 |
| | R_USBN | D- series R | +0.35 | -10.78 | -90 | R28 |
| LED1 WS2812 (-90) | C_5V | 0402 +5V cap, W column | -5.64 | -0.66 | 0 | C31 |
| | C_LDI | 0603 on the same W column | -5.59 | +0.86 | 0 | C32 |
| SW2 reset (0) | R_RST | pull-up hard against the button's free side | +4.47 | -1.35 | -90 | R20 |
| SW1 boot (0) | (none) | mirror of R_RST on SW1's free W side | -4.47 | -1.35 | -90 | R8 |
| J1 header (0) | R_PPS_STK, R_ARM | 0402s BELOW the header, between it and the edge | | +3.75 | 0 | (rule) |
| | D1, C_RTC1, R_RTCINT | above the header, 2.5 mm from the top row | | -4.3 .. -4.9 | 90/180 | (rule) |

Rules taken from it: a header's two pin rows are two EDGES -- a satellite goes outward on the row
its own pin is in, 2.5 mm pad-to-pad, long axis along the normal; the USB chain is connector ->
protection array (under the shell) -> series pair (at the MCU) -> MCU; the USB series pair and
the CC pull-downs never cross the connector; the LED's caps sit in one column on its free side;
a button's pull-up sits on the side away from its neighbour. `block-templates.json` `matched`
carries these as slots (a slot with `rel` is in another anchor's frame); `anchorplace_k.py`
applies them.

## The MCU master block, composed in the gallery (step 3b-i, 2026-09-15)

The schematic plan's group `mcu` is one circuit (USER DIRECTIVE 2026-09-13); the PCB composes it
as one master block whose sub-blocks interleave as the Pi board does. Sub-block satellites,
measured off **RPI-RP2350A-MINIMAL R4** (chip at the origin, rot 0, y-down) and mapped by NET:

| Pi part | function | dx | dy | rot | comms part | sub-block |
|---|---|---|---|---|---|---|
| L1 | VREG inductor on LX | +2.00 | -7.20 | 0 | L1 | mcu_vreg |
| C7 | 1V1 output cap, between chip and inductor | +2.00 | -5.55 | 0 | C1 | mcu_vreg |
| C6 | 3V3 cap under it, same column | +2.00 | -4.61 | 0 | C50 | mcu_vreg |
| C9 | VREG_AVDD cap | +4.20 | -5.05 | -90 | C11 | mcu_vreg |
| R3 | 3V3 -> VREG_AVDD series R | +4.20 | -6.90 | -90 | R7 | mcu_vreg |
| X1 | crystal, centred on XIN/XOUT | 0.00 | +12.40 | 0 | Y1 | mcu_xtal |
| C3 | XIN load cap, between ring and crystal | -1.40 | +9.00 | 180 | C53 | mcu_xtal |
| C4 | X2 load cap | +1.58 | +9.00 | 0 | C54 | mcu_xtal |
| R2 | XOUT series R | -0.40 | +6.90 | -90 | R32 | mcu_xtal |
| U3 | QSPI flash at the N-W corner | -6.95 | -12.72 | 0 | U8 | mcu_flash |
| C5 | 3V3 bulk, N-E | +9.03 | -11.00 | 0 | C4 | mcu_core_bulk_3v3 |

The Pi's ring sits at 6.5-7.1 mm from the chip centre. Our fan-out (`fanout_k`: 2.0 mm alternate
stub + 0.35 tip + 0.3 via radius + 0.152 clearance) needs **2.8 mm from the pad tip to the nearest
satellite copper**, so every side's satellite field is pushed outward rigidly by what its innermost
part lacks; the number is printed per side. Exit channels come from the netlist: pins whose net
leaves the master, per side (W 11, E 8, S 6, N 0 on comms), each channel `n x (trace + clearance)`
wide along the pins' span, kept free of sub-block parts; a part that serves a pin inside the span
(the crystal on S) is exempt and reported.

## The MCU master block, designed to the datasheet (step 3b-ii, 2026-09-15)

Every distance below is measured PAD CENTRE TO PAD CENTRE between the satellite's pad and the MCU
pin's pad **on the net they share** -- what `dsrules.py` compares against
`knowledge/component-layout-rules.json`. The ring rules live in `block-templates.json`
`rules.ring`, keyed by the pin's FUNCTION (the schematic symbol's pin name, not its net).

| rule | pins | part | measured | max |
|---|---|---|---|---|
| RP2350-DVDD-NEAR | 6, 39 (the two DVDD nearest VREG_LX: 6.23, 3.54 mm) | C13, C14 100nF | 1.82, 1.81 | 2.0 |
| RP2350-DVDD-FAR + VOUT-SECOND-BULK | 23 (furthest, 7.42 mm, bottom edge) | C15 4.7uF | 2.21 | 3.0 |
| RP2350-VREGVIN-CIN | 49 | C50 4.7uF | 1.81 | 2.0 |
| RP2350-ADCAVDD-DECAP | 44 | C23 100nF | 1.82 | 2.0 |
| RP2350-USBOTP-DECAP | 53 | C10 100nF | 1.81 | 2.0 |
| RP2350-QSPI-HF-CURRENT | 54 | C35 100nF (+ C2 10uF outboard) | 1.81 | 2.2 |
| IOVDD decoupling | 1, 11, 20, 30, 38, 45 | C18, C19, C20, C21, C22, C36 | 2.01-2.41 | 2.5 |

**Three defects this pass found and fixed**, all inside the same two nets, so no connectivity changed:

1. **The DVDD caps were the wrong way round.** The 4.7 uF sat on pin 39, the DVDD pin NEAREST the
   regulator, and a 100 nF on pin 23, the furthest -- the exact inverse of RP2350-DVDD-FAR and
   -DVDD-NEAR. Swapped.
2. **CIN was a 100 nF.** RP2350-VREGVIN-CIN wants >= 4.7 uF at VREG_VIN; the 4.7 uF (C50) was an
   unplaced part of `mcu_vreg`. It now serves pin 49 and the 100 nF moved to QSPI_IOVDD.
3. **The crystal could not be routed at all.** `xtalcheck` found no single-layer path from the XIN
   pin to the crystal. The 4-pad crystal's signal pads are DIAGONAL and its own pad-to-pad gap is
   0.500 mm against the 0.507 mm a 0.203 mm track with 0.152 clearance needs -- so no leg may pass
   BETWEEN its pads, and at rot 0 a GND pad stood between the chip and the XIN pad. At **rot 270**
   the XIN pad is the NW corner, straight down from pin 21. The load caps and the series resistor
   also had to be TURNED so the pad carrying the signal faces the crystal: routed from the wrong
   pad, each trace crossed its own part's GND pad. All four legs now route on the top layer
   (6.08 + 2.15 + 1.88 + 2.67 mm, 0 blocked).

**Second row**, pulled in to our ring (the reference boards assume a 6.5 mm ring; ours is 6.9-7.4):
flash directly N of the QSPI pins (bus 3.3 mm, its 100 nF at pin 8 and the CS pull-up in the empty
NW diagonal), inductor N on VREG_LX (4.35 mm) with COUT against its output pad (2.10 mm), the AVDD
33R + CFILT east of them in the same row, the 3V3 bulk outboard on the NE diagonal.

**The tension to know about.** The north edge carries the whole regulator (pins 46-50), both USB
pins, USB_OTP, QSPI_IOVDD and the entire QSPI bus. The parts those pins want -- CIN 0603, COUT
0603, an 0806 inductor, the AVDD R+C, two 100 nF, the USB series pair, the flash and its two
parts -- do not all fit within one 7 mm edge at their ideal distances. The order of yielding used
here: datasheet decoupling first, then the switching node (VREG_LX has datasheet rules and the
AVDD filter has none, so the filter moved out of the ring), then bulk, which went outboard.

## MCU master block -- escape review, 2026-09-15

The question the user asked: does the block follow the datasheet *and* leave enough room round
the MCU for wires to reach another layer? Two separate answers, and the second needed a control
before it meant anything.

**Datasheet: 8 rules checked, 0 failing.** DVDD-NEAR 1.81/1.82 mm (100 nF, max 2.0), DVDD-FAR
2.21 (4.7 uF, max 3.0), VREGVIN-CIN 1.81 (max 2.0), COUT 2.10 (max 2.5), USBOTP 1.81, ADCAVDD
1.82, no backside buck part. Three of those read **FAIL** before this pass and the board was not
the reason: `dsrules` resolved part values out of `plan.json`, which keys parts by PLAN ID
(`C_DV1`), while the board carries DESIGNATORS (`C13`) -- so every value check on a KiCad board
had been printing `?` and failing. It now reads `annotation.json` first.

**Escape: 29 of U1's 51 netted pins can reach another layer; a BARE U1 on an empty board gets 34.**
So the entire satellite ring costs 5 layer changes and the other 17 are the package. That control
is the only reason the number means anything -- 29/51 read as alarming until the bare chip was
measured. The ceiling is arithmetic: two 0.6/0.3 mm vias need 0.752 mm of lateral room and the
pins are 0.40 mm apart, so a two-row stagger at 0.80 mm is all the room there is, and about half
the pins is the most any placement can buy.

Of the 22 pins with no layer change, **11 do not need one** -- a rail pin reaching its own decap,
the QSPI bus reaching a flash 3 mm away, XIN reaching its crystal (already proved routable on the
top layer). Of the rest, only **one travelling net is blocked by a satellite**: pin 5
(STACK_SCL_M) behind C13, the DVDD 100 nF. Every other blocked escape is the fan-out's own stubs
and vias competing with each other at 0.40 mm pitch. The ring is not in the way.

The top-layer alternative is sized and clear: W 11 nets need 3.9 mm of a 5.8 mm channel, S 6 need
2.1 of 5.4, E 8 need 2.8 of 5.4.

**One move was tried and rejected.** Sliding C35 (QSPI_IOVDD 100 nF) 0.8 mm east buys two dog-bone
sites (29 -> 31, and 18 -> 20 on travelling nets) and *shortens* its own datasheet distance to
1.76 mm. But the overlap pass then has to shove C10 out of its way, which puts the USB_OTP decap
**2.46 mm from the pin it serves against a 2.0 mm maximum**. A domain rule beats a placement
metric, so it was reverted. Reproduce the measurement with:

    python .claude/scripts/fanout_k.py --board _lab-<b> --via --staged --detail U1

### Second pass: what was actually too far (2026-09-15)

The review above said the ring was fine and stopped there. Pushed to look harder, and one of the
three things that "looked far" was a real defect. Measured against the fabricated reference
(`.tmp/ref/rpi.snap.json`, RPI-RP2350A-MINIMAL R4), pad-to-pad on the shared net:

| | ours | Pi reference | verdict |
|---|---|---|---|
| XIN -> crystal | 5.46 mm | **9.80 mm** | ours is 44 % tighter |
| ring decaps | 1.81-2.41 mm | 1.17-2.63 mm | comparable, ours tighter on average |
| CFILT -> VREG_AVDD pin 46 | **8.25 mm** | **2.50 mm** | ours 3.3x worse -- a real defect |

**The crystal is not the problem.** It is closer than the vendor's own board and has 0.1 mm of
travel before it hits C15; a joint sweep that spent C15's remaining DVDD-FAR budget (2.21 -> 2.63
of a 3.0 max) bought the crystal 0.38 mm. Refused: that is a datasheet-ruled bulk cap paying for
7 % on a net that is already better than the reference.

**The AVDD filter was.** The block record had reasoned that "the AVDD filter has no datasheet
rules, so it moved out of the ring" -- but RP2350-VREG-AVDD-RC and -CFILT-SEPARATE-GND both exist;
they are MANUAL severity because `dsrules` cannot check them automatically, which is not the same
as absent. C11 is the cap on VREG_AVDD (+3V3 -> R7 -> pin 46, C11 pin-to-GND), so it is the part
whose distance matters, and it sat 8.25 mm out. **Moved to 5.10 mm with nothing else displaced**
(R7 follows at 1.70 mm on VREG_AVDD); 8 datasheet rules still pass, the escape is unchanged at
29/51, and the overlap pass moved nothing.

**Why it cannot reach 2.50 mm.** Lifting one part at a time and re-asking how close C11 could get:
without L1 it reaches 2.45, without C36 2.72, without C35 4.42; every other part is irrelevant.
The inductor is the blocker, and it is 2.5 mm east of its own template slot -- the ring placed CIN
at pin 49 first, L1 legalised east of it, COUT followed, and the AVDD filter fell off the end of
that cascade. Re-composing the whole chain radially as the Pi has it (42 legal inductor poses with
the LX loop no worse than today) gives CFILT 4.62 mm but costs COUT 2.10 -> 2.40 mm: 0.48 mm
bought for 0.30 mm of a tighter-ruled part, so it was not taken. Getting to the reference's
2.50 mm needs something large off the north edge -- the flash or the USB pair -- which is a
block-level decision, not a nudge.

## MCU master moved onto the board, top-right quadrant (2026-09-15)

Snapshot first: `outputs/stratos2-comms-kicad/2026-09-15-mcu-into-board/SNAPSHOT-before-mcu-move.json`
is all 135 part poses as a re-appliable `pcbplace_k` plan, and `.kicad_pcb` beside it is the whole
board file. To go back: `pcbplace_k --board _lab-<b> <that json> --apply`.

**The move.** 28 parts (the `mcu` group less the boot buttons, which the user has locked) moved as
a RIGID body -- translation plus a 180 deg rotation about the block centre, nothing moved inside
it -- so the datasheet ring, the routable crystal and the escape all survive by construction.
Block now spans x 143.1..169.4, y 109.5..136.0; the boot buttons end at y 107.20, so it sits
2.3 mm under them. After: **8 datasheet rules pass, 0 fail**; escape 27 of 51 pins (29 while
staged -- two lost to the board edge); `tidyrows` 0 nudges, `overlapfix` 0 moves and only the two
pre-existing locked flags (D6xJ4, SW1xSW2).

**Two scoring traps, both hit on the way.** The first wirelength model ranked poses against every
net partner -- but 112 of 135 parts are still staged in the gallery 120 mm east, so it was turning
the block to face a car park, and "USB_DM 146 mm" in the net table is what gave it away. Only
parts already inside the outline may vote. The second: "just underneath the boot buttons" is an
instruction, not a cost term, and a 30-net HPWL gradient outbid a 2 mm/mm preference and parked
the block 9 mm lower. The height is found first and fixed; wirelength only chooses among poses
within 1 mm of it.

**Rotation barely matters here and the numbers say so.** All four orientations fall within 11 % on
every measure tried (HPWL, pin-to-destination, distance-to-open-board), because the RP2350's exits
are spread over three sides -- W 11 nets, S 6, E 8 -- so the block has no "back" to hide against an
edge. Rot 180 won the only metric with real destinations and was kept.

**Open choice for the user.** The block sits 5.6 mm clear of the east board edge because routing
pulled it west, not because it must. Pushing it east until it is 1.09 mm from the edge is legal and
costs 81 mm of routing (1750 -> 1832 mm over the ten nets with placed partners, +4.7 %).

### The block was seated backwards, and why the metric could not see it (2026-09-15)

The user: "the USB can come from the top and connect to the top of the board. Doesn't that make
sense?" It does, and the block was turned 180 deg: **USB pins now face NORTH toward J4 (pin 51 to
J4 23.07 mm, was 29.46), the oscillator is at the bottom, the flash and regulator across the top.**
8 datasheet rules still pass, the escape IMPROVED to 29 of 51 (was 27), tidyrows 0 nudges,
overlapfix 0 moves.

**Why the search chose the wrong one.** Its rotation score counted only nets whose partner was
already on the board -- a correction made earlier the same day, after an even worse version scored
against parts staged 120 mm east. But USB_DM and USB_DP reach J4 through **R28/R29, series
resistors still in the gallery**, so neither had a placed partner and the pair contributed
**exactly zero** to the score. The one net that most determines which way a USB-equipped MCU faces
was invisible to the thing choosing the orientation, and the remaining ten nets -- mostly heading
to the stack connector at the far end of the board -- are nearly orientation-blind, which is why
all four rotations came out within 11 % and read as "rotation barely matters here".

A net's destination is the FIXED part at its end, and the walk there goes through parts that are
not placed yet. `placereview` section 5 now prints, per locked connector, the nets tied to it and
how far their far ends sit -- J4's row reads `USB_DN_R R28 171.0 mm away`, which is exactly the
fact that was missing. It prints the fact and not a verdict: an aggregate "should this block be
turned?" score was written first and cut, because it called the MCU wrongly-facing purely on 36
pins being nearer the stack connector.

The deeper error was mine rather than the tool's. The structural argument -- a connector is fixed,
so the pins that serve it should face it -- was available without any measurement, and earlier in
the same session I had reached for it, tested it against an aggregate, and deferred to the
aggregate when the two disagreed. A domain rule beats a placement metric, and that is most true
exactly when the metric cannot see the thing the rule is about.

### Compacting the block: 696 -> 640 mm2, and what stops it there (2026-09-15)

Asked to shrink the MCU block's footprint while keeping escape room. The bounding box is set by
exactly four parts -- C54 (south), U8 (north), C16 (west), C3 (east) -- and none of them is held
by a datasheet distance, so the ring itself was never the thing to attack.

An area-minimising pass with each part's own rule as its constraint reached **580 mm2** and **broke
the oscillator**: `xtalcheck` went from 0 blocked to 1, XIN with no single-layer path to Y1. The
area objective was checking the fan-out escape (still 29/51) and knew nothing about the crystal's
own route. Routability is a constraint, not a term, so the crystal went back.

Every inward move of the crystal group was then handed to `xtalcheck` before being allowed to
count: **all five candidates that would have shrunk the block blocked XIN**. The crystal is
already at its tightest routable position, and it sets the block's height.

Final: **24.16 x 26.48 = 640 mm2, down from 26.28 x 26.48 = 696 (-8 %)**, the whole gain from C16
(the flash decap) coming in off the west edge to sit beside U8. Escape unchanged at 29 of 51,
8 datasheet rules pass, crystal 0 blocked, overlapfix 0 moves. With the crystal frozen a second
compaction pass found nothing further: 640 mm2 is the floor for this arrangement.

To go below it something structural has to change, not a nudge: the flash to the back side (the
QSPI bus then needs vias, and RP2350-QSPI-HF-CURRENT wants that loop short), a smaller crystal
package than 3.2 x 2.5, or accepting XIN on two layers so the crystal may come in -- which is the
one thing the datasheet's own layout section argues hardest against.

## Pico 2 parts adopted, 2026-09-15 — block 640 -> 551 mm2

User decisions after the parts study: the Pico 2's own flash, and 0402 for the 4.7/10 uF except CIN.

| | was | now | why |
|---|---|---|---|
| U8 flash | C5355146 SOIC-8, land 32.10 mm2 | **C32246052** W25Q32RVXHJQ XSON 2x3, land **6.92 mm2** | the Pico 2's own part, and -40/+105 C |
| C1 C11 C15 | C19666 0603 | **C2932473** 0402 6.3 V | 1.98 -> 0.72 mm2 each |
| C2 | C19702 0603 10 uF | **C15525** 0402 | |
| **C50** | C19666 0603 16 V | **unchanged** | CIN at VREG_VIN: a 0402 6.3 V 4.7 uF derates to ~2-2.5 uF at 3.3 V, under RP2350-VREGVIN-CIN |

The datasheet corrected one of my own numbers: Winbond's suffixes are **XH = XSON 2x3** and
**UU = USON 4x3**, so the cheaper C2999380 I had offered is 4x3, not 2x3. The chosen part is the
genuinely small one.

**The exposed pad is a dispositioned no-connect.** The Winbond pin table (XSON 2x3, p6) defines
pins 1-8 only -- the pad has no function -- and the Pico 2 leaves its PAD lead unwired (Fig 11,
read by eye). Recorded in `plan.json` `nc_pins` with `_nc_audit`, not silenced.

Result: sheet netlist **84 nets MATCH, ERC 0 errors**; block **22.33 x 24.67 = 551 mm2** (from 640,
and 696 before any of this); escape **30 of 51** U1 pins, UP from 29, and the flash now fans out
too (7 of 7 pins with a via); 8 datasheet rules pass; crystal 0 blocked; overlapfix 0 moves.

### Taking the arrangement further from the Pico 2 (2026-09-15) — what worked and what did not

**Read off the Pico 2's own component drawing** (datasheet Fig 12, zoomed):

1. Its decaps sit **radially** — long axis pointing at the package — on every side. **We already do
   this: 13 of 13 ring satellites audited radial.** Nothing to change.
2. It uses **45-degree placement** (C10, C14) where a decap has to squeeze past escape lanes at a
   corner. We have never used it. It was offered to the optimiser below and **never chosen** — at
   0402 nothing needed the diagonal.
3. It stacks two-part columns tight (C19/C20, C12/C7, R10/R1, R12/R13), which the ring already does.

**The full ring re-tighten was tried and REJECTED on its numbers.** Pulling all 12 satellites to
their datasheet targets (DVDD-FAR 2.46 -> 1.70, DVDD-NEAR 1.81 -> 1.71, USB_OTP 1.80 -> 1.65)
cost **3 dog-bone via sites (30 -> 27 of 51) and 18 mm2 (551 -> 569)**. Every rule already passed
at the looser distances, so that is margin we do not need bought with routing we do. Reverted.

**What was kept**: the two satellites that serve the FLASH, not the RP2350, and therefore cannot
spend U1's escape ring -- **C16 2.42 -> 1.51 mm** from U8.8 and **R11 6.16 -> 1.67 mm** from U8.1.

**A measurement bug worth recording**: the first run of the tightener read C50 at 6.36 mm where
`dsrules` measures 1.81. It selected the host pad by NET, and U1 has six +3V3 pins -- so it
measured to an arbitrary one. The host pad must be chosen by PIN NUMBER and then transformed by
the host's pose. Same family as the `serves` bug in dsrules earlier today.

Final: **551 mm2, escape 30 of 51 (flash 6 of 7, USB-C 6 of 8), 8 datasheet rules pass, crystal
0 blocked, overlapfix 0 moves.**

## MCU raised, buzzer and LoRa placed (2026-09-15)

| | | |
|---|---|---|
| MCU master | y 111.29..135.96 -> **107.79..132.46** | 3.5 mm up; **0.59 mm** under the boot buttons |
| buzzer | staged -> **x 157.6..173.9, y 133.2..152.2** | bottom-right of the MCU box, as asked |
| LoRa | staged -> **x 136.0..157.0, y 133.0..153.0** | below the MCU box, **west of the buzzer** |

3.8 mm of lift was legal but left 0.29 mm to the buttons -- no room for silkscreen -- so 3.5 mm.
All gates unchanged by the move: 8 datasheet rules pass, escape 30 of 51, overlapfix 0 moves.

**Two deviations from the request, both geometric and both for the user to rule on.**

1. **The LoRa is beside the buzzer, not below it.** Directly below the buzzer there is 13.8 mm
   before the LOCKED stack header J1 (y 166.5), and the Ra-01SH is **19.2 mm** tall. Nothing
   rotates out of that. Stacking them needs 38 mm of height in a 33.5 mm band.
2. **The LoRa's antenna is now inland.** `pcbplan` records `edge: W` for this block, because the
   Ra-01SH carries an on-module u.FL and antenna connectors belong on a board edge; the note says
   W was chosen only because S is the locked header, N the locked USB/buttons/LED and E the
   SIM/GSM u.FL and CAN termination. Where it now sits, the nearest board edge is **18 mm** away,
   so the pigtail would cross the board. This is an RF decision, not a placement one.

Still free if either needs re-siting: **x 110..134, y 133..172** (~24 x 39 mm, bottom-left) and
**x 102..145, y 110..132** (~43 x 22 mm, left).

## Buzzer into the wedge, LoRa to the bottom, u.FL added, USB pair placed (2026-09-15)

**A second u.FL on the Ra-01SH ANT pad** -- `J_LORAANT` = **C88374**, the same U.FL-R-SMT-1 the GSM
antenna already uses, so it is one BOM line. Pin 1 was a no-connect; it is now net `LORA_ANT` and
U2.1 came out of `nc_pins`. Sheet: 132 parts, **85 nets MATCH, ERC 0**. Board designator **J5**.
The cost, from our own RA01SH-ANT-DUAL-PORT: pin 1 and the module's IPEX are the SAME RF node, so
with both present one is an unmated stub -- the module's internal one is a few mm against a ~45 mm
quarter-wave in FR4, which is why taking the port we control is the right way round. NOT added:
the pi network (C-L-C) + ESD land the manufacturer's p12 application circuit shows for feeding
pin 1; the board already runs exactly that pattern on the GSM antenna and it is the obvious
follow-up.

**The 3 mm left shift was offered, tried and dropped.** It was only ever for buzzer room, and the
buzzer does not need it: the block's right edge steps BACK with height (C3 169.4 / C21 160.0 /
R32 158.9 / Y1 157.1), leaving a **14-17 mm wedge** east of R32 and C21 that the 12 mm buzzer fits
into as it stands. Shifting left narrows the U2-to-MCU corridor from 6 mm to 3 mm -- and that
corridor is where the USB series pair has to live, which is why R28/R29 had no legal pose until
the shift was removed.

| | where | note |
|---|---|---|
| BZ1 | x 162.0..174.0, y 120.0..132.0 | the wedge east of R32/C21, MCU unmoved |
| Q1 / D3 / R16 | round BZ1 | Q1 above, D3 below, R16 against the MCU side |
| LoRa U4 | x 102.0..123.0, y 146.3..166.2 | bottom of the board, hard against the WEST edge |
| J5 u.FL | x 101.2..107.1, y 141.7..145.9 | **4.34 mm** from the ANT pad, on the west edge |
| R28 / R29 | (139.20,114.25) / (140.85,114.25) | side by side, runs 19.63 / 19.69 mm, **0.06 mm mismatch** |

The LoRa landing bottom-LEFT rather than under the buzzer is what "as low as it legally goes"
produced, and it happens to solve the antenna problem flagged the day before: the module and its
u.FL are now on the west edge, which is exactly the `edge: W` the pcbplan note asked for.

**The buzzer was already the right part** and the choice is on record from 2026-09-13: TMB12A05
(C96093), chosen as the RECOVERY device. >= 95 dB at 10 cm against the MLT-8530's 80 dB -- and that
80 dB is quoted at 5 Vo-p, above the 8530's own 4.5 V maximum. **-40 to +85 C** where every other
LCSC candidate stopped at -20 C, and recovery is the cold case. ACTIVE (built-in drive), so DC on
= tone and firmware just holds the GPIO. **30 mA at 5 V** against the 8530's 206 mA DC. Driven
from +5V at its rated voltage through Q1 (AO3400A) with D3 (SS54) as the flyback the magnetic
element needs, and a 4.7k gate pulldown so it is off during MCU reset.

Gates after: 8 datasheet rules pass, escape 30 of 51, overlapfix 0 moves.

## 2026-09-15 -- LoRa to the RIGHT, u.FL on the east rim, satellites brought to their pins

User: *"keep the LORA module to the right with the UFL connector towards the edge of the board so
that I can easily connect the antenna. Orient the LORA module appropriately so that it can be
properly connected to the MCU. Try to place it as close to the MCU as possible."*

**Orientation is one decision, not two.** The Ra-01SH's ANT pad is the top of the column OPPOSITE
its SPI column, so "antenna east" and "signals west" are the same choice -- and U1's six LoRa pins
leave the RP2350 on **its own west edge** (x=152.10, y 117.5..120; BUSY at 153.68,121.50). So the
turn the brief forces is the turn the netlist wants. All four were measured, best pose each:

| rot | ANT faces | signals face | SPI over 7 nets | RF run ANT->u.FL |
|---|---|---|---|---|
| 0 | NW | E | 166.1 mm | 27.19 mm |
| 90 | NE | S | 188.2 mm | 8.96 mm |
| **180** | **SE** | **W** | **168.8 mm** | **9.56 mm** |
| 270 | SW | N | 136.4 mm | 28.56 mm |

rot 270 has the shortest SPI and is unusable: its ANT corner points away from every edge, so the
antenna feed becomes a 28 mm unshielded run.

**"To the right" is a constraint, not a term.** Ranked against wirelength it loses every time --
the unconstrained search parks the module on the MCU's *west* flank (SPI 106 mm) and even the
first "east" run drifted back to an east margin of 11.9 mm. Gated instead (module east of the
midline, east margin <= 7 mm, u.FL courtyard <= 2.5 mm from the rim), the frontier shows the
choice is not linear:

| east margin | SPI | gap to MCU | RF |
|---|---|---|---|
| 11.9 mm | 168.2 mm | 0.00 | 8.06 mm |
| **6.9 mm** | **185.2 mm** | **0.71 mm** | **4.61 mm** |
| 3.9 mm | 188.5 mm | 0.71 | 4.40 mm |
| 1.9 mm | 208.3 mm | 3.21 | 4.40 mm |

Past ~6.4 mm the buzzer and D3 (x 164..172, y 132.2..135.3) push the module 2.5 mm lower and SPI
jumps 189 -> 207 mm, so the pick is the last pose that still tucks under the MCU.

| | where | note |
|---|---|---|
| LoRa U4 | x 147.1..168.1, y 133.2..153.1, rot 180 | directly under the MCU block (147.09..169.41), **0.71 mm** below it |
| ANT pad | (166.00, 151.25) | SE corner of the module |
| J5 u.FL | x 168.5..172.8, y 148.3..154.1, rot 90 | **4.61 mm** RF run, **2.25 mm** from the east rim |
| C33 100nF | (169.00,146.75) rot 90 | **3.00 mm** to U4.3 (+3V3) |
| C34 10uF | (169.25,143.75) rot 270 | 4.29 mm to U4.3 |
| R14 | (170.50,146.75) rot 90 | 4.62 mm to U4.4 (LORA_NRESET) |

The 6.9 mm east margin is not slack: it is the strip that holds the u.FL and the supply decaps,
which is why `placereview` reads `NOT lora U4 wants E, 9.0 mm from it` -- the block reaches the
rim through J5, not through the module body.

**The satellites had never been composed.** placereview found C33 **19.2 mm** from U4.3 and R14
**18.3 mm** from U4.4, and the rotation did not cause it: at the block's original pose the pair
sat on the module's east face while pins 3 and 4 were on its west column, so they were 19 mm away
there too. Moving the block is only what made it visible. RA01SH-SUPPLY-DECAP asks for 10 uF +
100 nF on the 3V3 pad (peak Tx 140 mA at 22 dBm); C33 now takes the near slot at 3.00 mm.
`placereview`'s remaining `lora 1/3 strayed, worst 12.3 mm` is R14 measured from the *anchor
centre* of a 19 mm-wide module -- its pad-to-pad distance to the pin it serves is 4.62 mm.

`pcbplan.json` `lora.edge` W -> **E** on both boards. Note the consequence: `gsm_sim` (the SIM
socket mouth) also wants the E edge, and the LoRa's u.FL now holds y 148..154 of it.

Gates after: **8 datasheet rules pass / 0 fail**, escape unchanged (U1 41 fanned / 30 vias,
U8 7/6, J4 8/6), tidyrows 0 nudged, overlapfix 0 moved (the two pre-existing locked flags only).

## 2026-09-16 -- CAN into the band between the LoRa and the stack connector

User: *"we should have just enough space underneath the LORA connector and between the stack
connector to put the rest of the CAN circuitry."*  The band is **47.0 x 11.6 mm** (x 126..173,
y 154.6..166.2) -- south of the LoRa (module bottom 153.12, u.FL bottom 154.13), north of J1
(top 166.53).  The whole CAN group is 91.7 mm2 of courtyard, so it fits with room to spare.

**The block has two ends and they pull apart.**  Its BUS end belongs at J1 -- CANH lands on
J1.17/21 (x 133.69 / 138.77, y 170.52) and CANL on J1.18/22 (same x, y 167.98), the middle-LEFT
of the header, *not* under the LoRa -- and HVD230-PROTECTION-AT-CONNECTOR is `error` severity:
"placed as close to the bus connector as possible".  Its LOGIC end belongs at U1: CAN_TX/CAN_RX
land on U1.41/40 at (159.25, 116.72/117.12), the RP2350's EAST edge.  So it is composed as a
CHAIN across the band in signal-path order, which is the other `error` rule
(HVD230-PROTECTION-IN-SIGNAL-PATH -- do not hang protection off a stub the transient must detour
into):

    J1 bus pins -> D1 (ESD) -> JP1/JP2 -> R26/R27 + C42 (split termination) -> U9 -> up to U1

| part | at | measured |
|---|---|---|
| D1 (ESD) | (133.50,164.35) rot 180 | **5.29 / 2.74 mm** to J1's CANH / CANL -- at the connector |
| JP1 / JP2 | (136.75,165.10) / (136.75,162.85) | 3.76 / 3.08 mm to D1 |
| R26 / R27 | (139.75,165.10) / (136.75,159.85) | 1.80 mm each to their jumper |
| C42 (split tap) | (139.75,162.35) | 3.23 / 3.85 mm to R26 / R27 |
| U9 | (147.12,158.60) rot 180 | TX 40.6 / RX 41.3 mm to U1; CANH 16.9 / CANL 14.5 mm to J1 |
| C12 | (143.12,155.60) rot 90 | **3.37 mm** to U9.3 (+3V3) |
| R19 | (151.12,161.60) rot 90 | **2.10 mm** to U9.8 (Rs) |

U9 takes **rot 180** so its logic row (pins 1-4) faces NORTH at the MCU and its bus row (5-8)
faces SOUTH at the header; at rot 0 the SOIC has that backwards.  It sits at x 147.12, the LoRa's
own west edge -- the bus weight pulls it as far toward J1 as "under the LoRa" allows.

Block **20.18 x 11.76 mm**, courtyard 91.7 mm2.  **U9 alone is 47.1 mm2 -- 51 % of it**, and its
7.60 mm height is 65 % of the band.  That is what prompted the transceiver question below.

**A snapshot pad is an absolute world coordinate at the pose the part was READ at.**  The first
composer measured already-moved parts against their raw snapshot pads and reported 139 mm for a
6 mm hop; every distance above comes from `wpad()`, which transforms the pad by the pose actually
chosen.  Same defect class as the C50 mis-read on 2026-09-15.

Gates after: 8 datasheet rules pass / 0 fail, tidyrows 1 nudged (C42 0.25 mm onto the R26 row),
overlapfix 0 moved (the two pre-existing locked flags only).

## 2026-09-16 -- the CAN block taken from the avionics board, not composed

User: *"see the previous avionics board that I designed and take inspiration from there, how I
have placed the components for the CANBUS."*

It turned out not to need inspiration -- it needed a **translation**.  `J1` is the same
`HDR-TH_40P-P2.54-V-F-R2-C20-S2.54-2` on both boards, its CAN pins sit at the same 5.080 mm pair
pitch and 2.540 mm row gap, the board interior is north of the header on both, and **all eight
parts use the same footprint**.  So the whole group moves by one vector, **(-12.500, +27.499) mm**,
and lands in exactly the relationship to the connector that the fabricated board has.

### The pattern: a bus block is a SPINE, not a cluster

The differential pair leaves the connector in a straight lane and every tap straddles it
symmetrically at one y.  Nothing sits in the pair's path, so the pair never detours -- which is
what HVD230-PROTECTION-IN-SIGNAL-PATH asks for, and what makes the pair trivially routable.

```
   J1 CAN pins           x 133.69 / 138.77
     |  3.6 mm
   D1                    ESD, centred on the pair
     |  4.37 mm
   JP2 . JP1             jumpers, 2.294 mm apart across the pair, one y
     |  2.83 mm
   R27  C42  R26         termination 3.221 mm apart, split cap BETWEEN them on the SAME row
     |  3.30 mm
   U9                    bus row south, logic row north      R19 (Rs) off to the side
     |
   U1 CAN_TX / CAN_RX
```

Measured on the comms board after the transfer: **every bus tap sits within x 139.21..141.50 --
a 2.29 mm lane**.  C12 2.05 mm to U9.3, R19 2.04 mm to U9.8.

| part | at | rot | drift from the human slot |
|---|---|---|---|
| D1 | (140.315,164.306) | 180 | 0.06 mm |
| JP2 / JP1 | (139.206,159.999) / (141.500,159.999) | 270 | 0.00 mm |
| R27 / C42 / R26 | (138.672,157.184) / (140.563,157.198) / (142.453,157.159) | 90 / 270 / 90 | 0.28 / 0.16 / 0.28 mm |
| U9 | (140.832,151.264) | 180 | 0.00 mm |
| R19 | (145.203,153.999) | 0 | 0.66 mm |
| C12 | (140.118,146.199) | 270 | 3.50 mm, and 2.05 mm to the pin vs the human's 3.24 |

### Make ROOM for the pattern; do not evict the part that defines it

The verbatim transfer lands three courtyard overlaps and **they are the human's own packing**: on
the fabricated board `R_T1` x `C_T` overlap by 0.24 mm, `R_RS` x `U11` by 0.46 mm, `C_CAN` x `U11`
by 0.12 mm.  A hand placement lets small-passive courtyards touch; our gate does not.
`overlapfix_k` resolved it by moving the part that *can* move -- and sent **C42 3.76 mm away**,
destroying the one feature that makes a split termination a split termination.  The fix was to
widen the row by 0.28 mm each way and leave the cap on the midpoint: `C42` centre x 140.563 vs row
midpoint 140.563, all three on y 157.16..157.20.

`D1` also grazes: the human's own board leaves **0.194 mm** to J1's courtyard where the gate wants
0.200 -- a 0.006 mm graze, a defect in neither. It took a 0.06 mm nudge.

### What the harness had wrong, and now has right

* `neighbours.can_term` put the termination **13 mm EAST of the transceiver**, sourced from
  *SN65HVD230 Fig.44* -- which is a schematic, not a placement.  That is what scattered the row in
  the first attempt.  Replaced with the measured relation: **on the spine, 5.9 mm toward the
  connector**.
* `matched.can_term` did not exist.  Added, with all five slots in the **transceiver's** frame,
  because what makes the termination work is where it sits between connector and transceiver, not
  where R27 lands.
* `matched.can_xcvr.placed.C12` had matched **C_X1 at 9.019 mm** -- a different cap entirely.  The
  real decap is **C_CAN at 3.240 mm**.
* `matched.can_xcvr.placed.D1` had fallen back to `rule@U9.7` because the human slot is 13.1 mm
  out and `_reach_mm` is 14.0 -- it only just qualified, and the human position was lost.  Now
  recorded with `role: spine:bus-entry` and measured to the **nearest** J1 pad of each net
  (CANH 7.578 / CANL 4.653 mm; J1 carries the bus on two pin pairs).
* `pcbplan.json` `can_term.edge` was `W`.  Removed: the termination is not on an edge.
* `placereview.py` now reads those `role: spine:*` marks and exempts them from the satellite and
  cohesion counts, printing them on their own line.  Without it the **fabricated board fails its
  own pattern** -- D1 at 13.1 mm read as the worst stray on the board.

Gates after: **8 datasheet rules pass / 0 fail**, tidyrows 0 nudged, overlapfix **0 moved**
(the two pre-existing locked flags only), all 9 parts at the planned pose to 0.000 mm.

## 2026-09-16 -- the pocket below the LoRa: everything except power and GSM

User: *"in the space in the lower right, below the LORA chip, fit all the other components other
than the power and the GSM modules. Put the test points toward the edge of the board."*

15 parts, **127.0 mm2** of courtyard, into a pocket of ~367 mm2 (x 146.6..174.0, y 154.9..166.3,
below the LoRa and J5, above J1, east of the CAN spine). All 15 placed; **0 non-GSM, non-power
parts remain staged**. Board occupancy 1526 mm2 of 5625 (27.1 %).

| block | parts | result |
|---|---|---|
| `lvl_shift` | U7 + C47/C48 (VCCA) + C49 (VCCB) + R15 (OE) | C47 **2.03 mm** and C48 3.33 mm to U7.2; C49 **1.96 mm** to U7.19; R15 **2.16 mm** to U7.10 |
| `arm_kill` | Q4 / Q5 / Q6 / R6 | Q5 **10.5 mm** to U4.4 on LORA_NRESET; Q4 21.6 mm to R33 on ARM_MCU; R6 2.8 mm to Q4, Q6 2.1 mm to Q5 |
| `test_points` | TP4 TP3 TP2 TP6 TP1 TP5 | one column on the **east rim**, x 172.60, **1.90 mm** from the edge, pitch 1.90 mm |

**The test points are ordered by descending rail voltage with GND last** -- TP4 +5V, TP3 +4V0,
TP2 +3V3, TP6 VDD_EXT, TP1 +1V1, TP5 GND -- so a probe walks the stack in order.

**The rim is 10 mm long, not 19.** The first attempt pitched them 3.0 mm and put three of them
inside mounting hole **H4**'s keep-out: H4 at (170,170) r 3.2 reaches y 165.40 and spans
x 165.4..174.6, i.e. the WHOLE rim in x -- there is no dodging it sideways. Usable rim is
J5's bottom (154.13) to 165.40, so the column is pitched 1.90 mm to fit the 10 mm that exists.
TP5 ends **0.20 mm** clear of the keep-out, which is the gate's minimum exactly. The same
keep-out is why the corner south-east of J1 is dead space rather than more pocket.

**A pin map that looked like a board-killer, checked before placing.** The JLC symbol for
TXS0108EPWR puts **A1 on pad 1 and VCCA on pad 2** (and B1 on 20, VCCB on 19), which reads as an
off-by-one that would have put a rail on a signal pin. TI's own Table 4-1, PW column, rendered
and read by eye from `datasheets/c17206.pdf`, says exactly that: TI interleaves them. The symbol
is right, the board is right, and VCCA = VDD_EXT (2.8 V) <= VCCB = +3V3 holds
(TXS0108E-VCCA-LE-VCCB, severity error).

**TXS0108E-SHORT-TRACES does not bind here.** The rule says the round-trip reflection delay must
be under the ~30 ns one-shot; at v = c/sqrt(3) = 173 mm/ns that is **~2.6 m** of FR4, against a
75 mm board. Worth stating because the rule reads alarming and would otherwise have vetoed
putting the shifter in the pocket at all.

**Open, for the user:** U7 is **38.6-42.8 mm** from the MCU pads it serves (U1.2/3/35), and its
A-side goes to the GSM module, which will land in the west. That is electrically fine by the
number above, but it is a long haul on both sides and costs routing channel. If the GSM ends up
far west, the shifter is the one part here worth moving between the two.

Gates after: **8 datasheet rules pass / 0 fail**, tidyrows 0 nudged, overlapfix **0 moved** (the
two pre-existing locked flags only), 15/15 at the planned pose.

### 2026-09-16 -- correction to the entry above: the level shifter is GSM, and C7 is not power

User: *"why did you put the level shifter there? I thought that was part of the GSM module. I
only asked you to put everything other than the GSM module and the power circuit."*  *"And the
capacitor C7 seems to be kept stray. Where should that be?"*

Both corrections stand, and the plan already said so -- I classified by BLOCK NAME and never read
the schematic GROUP the block belongs to.

**`lvl_shift` is in group `gsm`.** `plan.json` puts it there, and the circuit agrees: U7's VCCA is
**VDD_EXT, which is U5 pin 40** -- the GSM module's own regulated output. The shifter cannot power
up without the GSM, so it has no meaning apart from it. U7/C47/C48/C49/R15 returned to the exact
gallery poses journal entry 316 recorded them leaving, to be placed WITH the GSM. The 38.6-42.8 mm
haul to the MCU that I flagged as "worth revisiting" was the symptom; the cause was placing a part
away from the only block it belongs to.

**`stack_bulk` (C7) is in group `stack`, not power** -- and `plan.json` says what it is for in as
many words: *"the local 5 V bulk that keeps the GSM burst off the stack contacts."* It belongs at
the connector entry, so it is now at **(122.25, 165.50) rot 180**, directly above J1's +5V pins
(J1.5-8 at x 118.45 / 120.99): **+5V pad 2.62 mm** to the nearest J1 +5V pin, **GND pad 2.63 mm**
to the nearest J1 GND pin, its courtyard 0.41 mm clear of the header body. That is the physical
minimum here -- the header's two through-hole rows and its courtyard set the floor, not the search.

**The lesson for the harness:** a block's `group` is the authority on what a block IS, and
`pcbplan.json` carries it on every block (`"group": "gsm"` / `"group": "stack"`). Filtering a
"place everything except X" instruction on block NAMES silently mis-files exactly the two cases
where the name and the function disagree.

Now staged: **50 parts, 36 in group `gsm`** (gsm_mod, gsm_pwr, gsm_rf, gsm_sim, lvl_shift) and 14
in the ungrouped power/bulk blocks (bench_pwr, bench_pwr_bulk_5v, gsm_pwr_bulk_4v0/5v/5v_b).
Nothing outside those two categories is left.

Gates after: 8 datasheet rules pass / 0 fail, tidyrows 0 nudged, overlapfix 0 moved.

### 2026-09-16 -- arm_kill arranged as a row, not four cost minima

User: *"can you arrange those components properly on the lower right?"*

Fair. What was there: Q4 rot 0, Q5 rot 270, Q6 rot 0, R6 rot 180, on four different y values. Each
was individually the cheapest pose for its own nets, and together they read as scatter -- the
"randomly placed, no philosophy" failure the board-creation skill names. **Tidiness is a
constraint, not a cost term**: the search now only ranks arrangements that already share one
rotation, one y and one pitch.

The circuit is an inverter driving two followers off one shared node:

    ARM_MCU (U1.34, R33.2) -> Q4 -> ARM_N_INV -+-> Q5 -> LORA_NRESET (U4.4, R14.2)
                                     R6 biases +-> Q6 -> LDO_EN (U6, still staged)

| | x | y | rot | |
|---|---|---|---|---|
| Q6 | 150.400 | 155.600 | 0 | LDO_EN leaves WEST, toward the GSM |
| Q4 | 154.400 | 155.600 | 0 | the input stage, in the middle |
| Q5 | 158.400 | 155.600 | 0 | LORA_NRESET leaves EAST, 12.3 mm to U4.4 |
| R6 | 153.650 | 158.600 | 0 | +3.00 mm under Q4, on the shared node |

**Pitch exactly 4.000 mm, one y (155.600), one rotation (0).** The west-to-east order was not
imposed -- the search chose `Q6 Q4 Q5` from all six permutations, and it happens to be signal
order: the output that goes west sits west, the output that goes east sits east, the input in the
middle. The shared ARM_N_INV node spans 7.90 mm, the row's own width.

The row sits at the TOP of the pocket, 0.68 mm under the LoRa. That is deliberate twice over: Q5's
net wants to be near U4.4 to the north-east, and it leaves y 158..166 above J1 clear, which is
where forty header pins have to escape.

Test points unchanged and already exact: **one x (172.600), pitch exactly 1.900 mm**, descending
rail voltage with GND last -- TP4 +5V, TP3 +4V0, TP2 +3V3, TP6 VDD_EXT, TP1 +1V1, TP5 GND.

**Two defects found in `tidyscore.py` while measuring this:**
* It **crashed** (`ZeroDivisionError`) on any board where a spine block names parts that have no
  measurable box. Guarded: a station with no centroid is not a station.
* Run without the KiCad cache it reported `fill 0 mm2 of 5625 mm2 (0 %)` and `rows 0/0 (100 %)`
  for a board with 132 components -- a clean-looking score that is entirely false, and nothing in
  the output said the cache was wrong. It now refuses and names the cache it looked in. This is
  [[a-gate-must-print-what-it-cannot-see]] again: the failure mode of a measurement tool is to
  measure nothing and report it as a number.

With the right cache: **rows 63 % | orientation 64 % | twins 0.0 mm | fill 49 % | isolated 0**.

Gates after: 8 datasheet rules pass / 0 fail, tidyrows 0 nudged, overlapfix 0 moved.

## 2026-09-16 -- optimisation pass over the parts already inside the outline

User: *"whatever is already placed within the outline of the board, that is what I want to
check."*  Snapshot first:
`outputs/stratos2-comms-kicad/2026-09-16-placement-optimisation/SNAPSHOT-2026-09-16-all-blocks-placed.*`
(board, measured snapshot, and a pcbplace plan that replays it).

**The finding is that the placed set is essentially at its floor.** 82 parts audited three ways --
satellite distance against the pad `pcbplan` ASSIGNS them, package against duty, and block bbox
against the courtyard inside it. Of 18 satellites over 3 mm, only ONE had real slack.

**Every other "violation" is a floor, and each was measured rather than argued:**

| | flagged | floor | why |
|---|---|---|---|
| Q1 -> BZ1.2 | 9.33 mm | **7.25 mm** | BZ1.2 sits at the CENTRE of a 12 mm round through-hole body; the nearest legal spot outside that courtyard is 6 mm away, and taking it grows the block **260 -> 333 mm2** |
| D3 -> BZ1.2 | 7.86 mm | **7.75 mm** | same body; gain 0.11 mm |
| U2 -> J4.A4B9 | 5.07 | 3.81 | J4 locked |
| C43 -> J4.B4A9 | 3.86 | 2.39 | J4 locked |
| R33 -> J1.27 | 6.18 | 5.21 | J1 locked |
| R20, SW1 | 7.6 | - | both bounded by the user-locked buttons |
| D1 9.44, Q5 8.00, R26 3.78 | | | **by design** -- spine length and row width, already exempted |

**The one real gain: C31 7.92 -> 5.34 mm** to D6.1 (+5V on the WS2812). Still not under 3 mm
because D6 is locked and J4 blocks the east side, but 2.58 mm for nothing.

### The C2 detour, and what it taught

C2 measured 5.07 mm from its assigned U1.54 with a floor of 2.55, so it looked like the second
real gain. Taking it **cost U1 one dog-bone via: 30 -> 29 of 51** at 0.40 mm pitch, where about
half the pins is the arithmetic ceiling. Reverted, and the via came back.

The move bought nothing, and the reason is a **defect in the plan data, not the placement**:
`pcbplan` assigned **two** caps to U1.54 -- C35 and C2 -- while every other +3V3 pin has exactly
one. C35 is the **100 nF** and sits 1.66 mm away; **C2 is 10 uF, the rail bulk**. A bulk cap has
no business being assigned to an individual pin: it made `placereview` flag a correctly placed
part for ever, and acting on the flag cost an escape. `serves` dropped from C2 on both boards,
replaced with `_role: bulk` and the reason.

All ten +3V3 pins are served by their own 100 nF at 1.66-2.41 mm; the ring was already right.

### Package against duty

Only one placed part is oversized for its job: **D3 is an SS54 in SMA (DO-214AC, 24.89 mm2), a
5 A diode used as the flyback for a 30 mA buzzer** -- 160x oversized. `1N5819W` in SOD-123
(C963381, 1M in stock, $0.006) would save **20.4 mm2**. Left as a BOM decision for the user.

The passives above 0402 all have reasons: C32/C34/C4 are 10 uF (0603 is already small for that),
C50 is 0603 for DC-bias headroom by the user's own decision, and C42 (4.7 nF) / R26 / R27 (60.4R)
sit on the CAN common-mode node, which sees bus transients -- the bigger body is the point.

### Block density is escape corridor, not slack

`mcu_core` reads 45 % dense, `can_xcvr` 37 %, `mcu_vreg` 38 %. That space is the fan-out corridor
and the bus spine's length. Compacting it is what cost the via above, in miniature.

Gates after: **8 datasheet rules pass / 0 fail, escape back to 30 of 51 (U8 7/6, J4 8/6)**,
tidyrows 0 nudged, overlapfix 0 moved.

## 2026-09-16 -- CAN block turned 90 deg CW and moved under the LoRa

User: *"turn it 90 deg to the right and put it underneath the LORA... keep the relative
arrangement of the IC, the capacitors and the jumpers the same if possible."*  Snapshot first:
`outputs/.../2026-09-16-placement-optimisation/SNAPSHOT-before-can-rotate.*` -- revert with
`pcbplace_k.py SNAPSHOT-before-can-rotate.place.json --board _lab-stratos2-comms-kicad --apply`.

**Done as a RIGID body rotation about the group's own centroid.** Verified: over all 36 pairwise
centre distances inside the block the **worst change is 0.000000 mm**, and every member took
exactly +90.0 deg. The split cap is still on the R27..R26 axis, 0.001 mm off their midpoint, with
the same 0.014 mm cross-axis offset it had before. The bus lane is still **2.29 mm** wide.

Turning +90 (clockwise, y-down) sends the spine direction from NORTH to EAST, so the bus enters at
the block's WEST end -- the end nearest J1. Turning the other way would have put the bus entry
35 mm from the connector.

### The measurement that decided it, and the one that nearly hid the answer

Total free area barely moves: west of x=147, **2753 -> 2835 mm2, +82 mm2**, and west of x=137 it is
**unchanged at 2263 mm2** -- because the block was never west of 137 to begin with. On that number
the move looks pointless.

The number that matters for a big rigid part is the largest CONTIGUOUS empty rectangle:

| | west of x=137 | west of x=147 |
|---|---|---|
| before | 1836 mm2 (36.0 x 51.0) | **1862 mm2 (36.5 x 51.0)** |
| after | 1836 mm2 (36.0 x 51.0) | **2110 mm2 (43.5 x 48.5)** |

**U5 (21.10 wide) and J3 (14.42 wide) side by side need ~37 mm of width.** At 36.5 mm they do not
fit; at **43.5 mm** they do, with 8 mm to spare. That is the whole value of the move, and it is
invisible in the free-area total.

### What it costs

The pair's run from J1 to D1 goes **7.58 / 4.65 mm -> 14.59 / 14.19 mm**, and the pair now leaves
the header diagonally instead of straight up. Acceptable: at CAN's 500 kbps-1 Mbps, 15 mm of pair
is electrically nothing, and the part of the avionics pattern that carries the weight -- a straight
lane with symmetric taps -- is **unchanged**, because the lane is still 2.29 mm and the taps moved
rigidly with it. What changed is only the approach from the connector.

Gates after: **8 datasheet rules pass / 0 fail, escape 30 of 51 unchanged** (U8 7/6, J4 8/6),
tidyrows 0 nudged, overlapfix 0 moved.

### 2026-09-16 -- correction: the 90 deg turn was NOT rigid, and how that got past me

The entry above claimed the rotated CAN block was rigid to **0.000000 mm**. That claim was false,
and the way it was verified is why.

**I checked the member CENTRE distances -- which I had computed myself as a rotation about the
centroid.** Of course they were preserved: verifying the thing you computed is tautological. The
quantity that matters is where the PADS ended up, and they had not moved rigidly at all.

**The convention:** in this frame a footprint's `rot` field delta of **+90 turns its pads by -90**.
Fitted across all nine parts, 0.000 mm. So adding +90 to `rot` while rotating the centres by +90
sent the two in OPPOSITE directions -- a 180 deg mismatch inside every part.

It survived every gate because `pcbcompose.part_box` applies the correct transform, so the
COURTYARDS were right throughout: overlapfix 0, placescore unchanged, DRC unchanged. Only the
electrical geometry was wrong:

| | before the turn | after the bad turn | after the fix |
|---|---|---|---|
| R19 -> U9.8 (Rs) | 2.04 mm | **8.57 mm** | **2.04 mm** |
| C12 -> U9.3 (VCC) | 2.89 mm | **7.37 mm** | **2.89 mm** |
| D1 -> U9.7 (CANH) | 9.44 mm | **16.66 mm** | **9.44 mm** |
| C42 -> R27.2 | 1.89 mm | 1.89 mm | 1.89 mm |

C42 -> R27.2 was unchanged throughout, which is exactly why a single spot-check would have missed
it: that pair happens to be symmetric about the turn.

**The correct rigid turn of theta:** rotate the centres by +theta about the centroid and change
the `rot` field by **-theta**. Redone that way and verified at PAD level over every pad of every
member: **worst error 0.000000 mm**, and all four distances above restored exactly.

**What caught it** was re-running the audit that reads pad positions straight out of the re-read
snapshot, where they are absolute and need no transform of mine. That is the only measurement in
this loop that does not depend on the thing being checked.

The block's position and the space it buys are unchanged -- x 147.09..168.21, y 157.75..166.29,
the contiguous rectangle west of x=147 still 43.5 x 48.5 mm. Only the nine `rot` values differ.

### Anything else left to optimise: no

* **R6** is 4.60 mm from the arm_kill node against a floor of **4.47 mm** -- 0.13 mm available.
  It is worse than the 3.00 mm it had before the CAN block moved under it; that is the price of
  packing the pocket, and the band between the LoRa (153.12) and the block (157.75) is 4.6 mm.
* Every other satellite is at a floor already recorded: the buzzer pair against a 12 mm round
  body, U2/C43/R33/R20/SW1 against locked parts, D1/Q5/R26 by spine and row design.
* `placescore` hard profile is **identical to before the rotation**: 21 courtyard proximities at
  Level B of which only 3 are real at Level C (D6/J4 and SW1/SW2 locked, R9/U2 at 0.042 mm),
  50 staged parts outside, 0 mounting-hole clashes.
* `tidyscore`: rows 61 %, orientation 63 %, twins 0.0 mm, **isolated 0**.
* All 317 placed pads clear the 30 mil copper-to-edge rule.

Gates: 8 datasheet rules pass / 0 fail, escape 30 of 51, tidyrows 0 nudged, overlapfix 0 moved.

## Bench power into the north-west corner (2026-09-16)

USER BRIEF: top-left corner, next to the heartbeat LED, left of and below it; as compact as
possible while leaving room for the heat-dissipation pour.

**The thermal number came first, because it sizes the reserve.** `ams1117-3.3.pdf` p.5 Table 1
(read as a figure -- rendered and looked at, since a table's text layer reorders columns), for a
1/16" FR-4 board in 1 oz copper with the tab on TOP-side copper:

| top-side Cu | back-side Cu | theta_JA |
|---|---|---|
| 100 mm2 | 2500 mm2 | 80 C/W |
| 225 mm2 | 2500 mm2 | 65 C/W |
| 1000 mm2 | 2500 mm2 | 55 C/W |
| 2500 mm2 | 2500 mm2 | 55 C/W |

So **225 mm2 is the knee and past 1000 mm2 buys nothing**. This board is SIG-GND-GND-SIG with a
solid In1 GND plane (`netclasses.json`), which already satisfies the 2500 mm2 back-side column; the
datasheet is explicit that the spreader "does not need to be electrically connected to the tab",
so the dominant path is **tab -> thermal vias -> In1**, and the top-side pour is the second-order
term. Target 225 mm2, and do not buy more with area the GSM group needs.

**The mounting-hole keep-out pays for the pour.** The hole at (105,105) carries a 1.4 mm screw-head
keep-out that no PART may enter but COPPER may. Seating U3 at rot 0 -- tab WEST, pins EAST -- aims
the heat straight into board area that was already dead. Measured after the write: **324.5 mm2 of
reachable top-side BENCH_3V3 inside y <= 115.5**, i.e. theta_JA ~64 C/W. At 250 mA the junction
sits 20.7 C over ambient.

**Two parts were decided by their nets, not by the search:**

- **D5 (VBUS_USB -> +5V)** belongs at J4, not in the corner: `VBUS_USB` has exactly one source on
  this board and it is the USB-C connector. The pocket under the heartbeat LED is both the nearest
  legal seat (4.96 mm to J4's VBUS pad) and inside the brief.
- **D2 (BENCH_3V3 -> +3V3)** is the block's EXIT. Every placed +3V3 consumer is east or south, so
  D2 sits on the east flank; its cathode is 20.4 mm from C16 at the MCU, routable at the pwr-main
  24 mil width with no detour.

**It cost the GSM group nothing.** The block occupies y 102.65..115.04 -- entirely inside the
northern strip, above the 44.0 x 49.0 mm free rectangle that the 1127 mm2 GSM group has to fit
into. That rectangle is byte-identical before and after: x 101.0..145.0, y 115.5..164.5.

**3.30 mm is a floor, not slack.** The SOT-223 courtyard reaches 2.08 mm past its own pin row, so
with the 0.20 mm inter-courtyard gap and an 0603's 1.55 mm half-length the nearest an 0603 pad can
physically sit to a SOT-223 pin is ~3.06 mm. C25 is at 3.30.

Seven parts, as built: D5 (128.50,110.00) rot 0; C52 (114.97,104.20) rot 180; C24 (118.47,104.20)
rot 90; C5 (121.47,107.20) rot 90; U3 (115.50,110.00) rot 0; C25 (122.47,110.00) rot 0;
D2 (124.97,113.50) rot 180.

### Two findings this raised, neither introduced by the move

- **`routability.py` cannot run on this board.** It reads `cfg["router_tiers"]["tiers"]` and a
  `net_tier` map; `stratos2-comms-kicad/netclasses.json` carries a FLAT `router_tiers` dict plus a
  `classes` list, so the standing width gate raises `KeyError('tiers')` and has never gated this
  board. The bench block's own seven legs were checked by hand instead (real pad rectangles, not
  courtyards) and all route on F.Cu at class width.
- **C25 is a 10 uF 0603 X5R 10 V where the datasheet asks for 22 uF tantalum**, and the output cap
  is part of the AMS1117's frequency compensation, not just filtering. At 3.3 V DC bias that part
  is nearer 5-6 uF. A BOM question, not a placement one -- flagged for the owner.

`AMS1117` is now a rule set in `knowledge/component-layout-rules.json` (7 rules, `pin_map` recording
that the SOT-223 tab is a SECOND VOUT and not a ground tab), so `dsrules` matches U3 and measures
the output-cap distance instead of this living only in a chat message.

## The flash turned 180 degrees (2026-09-16)

USER: "does it make sense for the flash chip to be rotated 180 so that the routing will be easier?
the rat's nest lines are entangling in between."

Measured, and yes. The six QSPI signals all land on ONE edge of the RP2350 -- its north edge, pins
55..60, which run **west to east as the pin number falls**: SS(60) 152.88, SD1(59) 153.27,
SD2(58) 153.68, SD0(57) 154.08, SCLK(56) 154.48, SD3(55) 154.88. So the bus is an ordered bundle at
both ends and whether it tangles is decided purely by whether U8's two pad columns match that order.

At rot 90 they were **exactly inverted**: SD3 (the easternmost target) sat on U8's WEST column and
SS (the westernmost target) on its EAST column. **12 of the 15 segment pairs crossed.**

| pose | crossings | QSPI total | gap to U1 | C16 | R11 |
|---|---|---|---|---|---|
| as built (149.18,109.12) rot 90 | **12** | 43.09 mm | 3.20 mm | 1.51 | 1.67 |
| A turn in place, rot 270 | 3 | 42.33 mm | 3.20 mm | 1.50 | 1.75 |
| **B turn + slide 1.5 mm east (150.68,109.12) rot 270** | **3** | **37.03 mm** | **3.20 mm** | **1.50** | **1.75** |
| C turn + slide against U1 (151.68,112.12) rot 270 | 3 | 19.10 mm | **0.20 mm** | 1.50 | 1.50 |

**3 crossings is the FLOOR**, not a settling point: swept +/-8 mm at 0.25 mm over all four
rotations, no legal pose reaches 2. It is structural -- a two-column package feeding a single-row
edge forces the far column's three signals across the near column's fan.

**B was taken.** C is 18 mm shorter but spends U1's fan-out gap (3.20 -> 0.20 mm) on a QFN-60 at
0.40 mm pitch that already refuses 7 of its pins; escape room is the scarcer resource here and the
trade was left to the owner. Note U8 is itself fine-pitch (8 SMD pads at 0.50 mm), so
`pcbcompose.FINE_CORRIDOR` would want 2.8 mm between them -- as built it is 3.20 mm, so the
constraint used was "no worse than today", not the nominal corridor.

Verified after the write from the RE-READ snapshot: 3 crossings, 37.03 mm. Escape unchanged
(U1 44 fanned / 7 refused, U8 7, J4 8) and stub segments 105 -> 102. placescore hard profile
identical; tidyrows 0 nudged; overlapfix 0 moved; tidyscore rows 60 % -> 63 %.

## The LoRa antenna port, and a revision split found while checking it (2026-09-16)

USER: the datasheet's application circuit shows C1-L1-C2 between the module and the antenna; ours
has none. Is the LoRa schematic right?

**It is right, for the port we use.** §6.1 (p12) draws that C-L-C for an antenna fed from **pin 1,
the castellated pad**, and it prints **no values** for C1, L1 or C2 -- the tell that it is a
placeholder for a match the designer tunes to their own antenna, not a fixed network. We take the
module's **IPEX** instead, which sits AFTER the module's own two-section match and harmonic filter
(p11: RF switch RFC -> C11 -> L5 -> RF_OUT, with C12/C13 shunt). RF_OUT is already 50 ohm, so is the
u.FL, the pigtail and the antenna; inserting an untuned C-L-C into a matched chain makes it worse.
With the IPEX feed **no RF touches this PCB at all** -- no controlled impedance, no match to tune,
nothing to get wrong. That is the lowest-risk topology for a long link.

**The IPEX is FITTED on LCSC C2764087.** Established four ways, because the owner asked to be sure:
the vendor parameter table (p6 Table 1, 天线形式) lists `IPEX 座子`; the JLCPCB/LCSC parametric
attribute reads `Antenna Type: IPEX interface`; the p9 photo shows the connector on the front face;
and in the internal schematic U3 IPEX is drawn **populated** while R1 immediately beside it is marked
`NC/10K` -- that drawing distinguishes fitted from unfitted. `J_LORAANT` is therefore removed from
`plan.json`. The module's pin-1 pad stays on the PCB as a bare-wire fallback at zero cost.

**Copper-stage requirement:** U4 pin 1 is a LIVE RF NODE even though the netlist calls it
`unconnected-(U4-ANT-Pad1)`. The pour must be kept back from it; a plane brought to normal clearance
would shunt the module's RF output.

### What the datasheet sweep added

- **p6 Table 1: supply current "greater than 200 mA"** -- not the 140 mA the feature list quotes.
  The +3V3 rail feeding U4 must source >200 mA. The bench AMS1117 path was sized at 250-350 mA, so
  it holds, but the number belongs in the rail budget.
- **p8: SPI Fsck max 10 MHz**, NSS hold 100 ns. A firmware ceiling, not a layout one.
- **p7 carries the WRONG operating frequency: `410~525 MHz`** in the digital-port table. That is the
  Ra-01S (SX1268) table pasted in. Together with the `SX1268/X` symbol on p11 and the `Ra-01S`
  silkscreen in the p9 photo, this V1.1 document is substantially a find-and-replace of the Ra-01S
  one. Treat its detail numbers with suspicion -- which is exactly what the earlier R14 decision did.
- **Decoupling:** C33 (100 nF) is 3.00 mm from the 3V3 pad and that is a **FLOOR** -- the module's
  own courtyard reaches 2.09 mm past its pad row, so nothing smaller is reachable from that side.
  C34 (10 uF) is at 5.31 mm and is improvable to 3.72 mm.

### The revision split (the real finding)

Checking the antenna exposed that **`boards/_lab-stratos2-comms-kicad` is a REVISION AHEAD of the
tracked board**, not a copy of it. A session on 2026-09-15 23:15 edited `plan.json` and regenerated
the lab schematic and lab board, and never propagated to the tracked pair:

| | tracked (2026-09-14) | lab (2026-09-15) |
|---|---|---|
| U8 flash | `W25Q32JVSNIQ` C5355146, **SOP-8** 4.9 x 3.9 mm | `W25Q32RVXHJQ_TR` C32246052, **USON-8-EP** 3.0 x 2.0 mm |
| C1, C11, C15 | C19666, 0603 | C2932473, **0402** |
| C2 | C19702, 0603 | C15525, **0402** |
| J5 | absent | u.FL on the LoRa ANT pad (now removed from the plan) |

**Every placement decision made on 2026-09-16 -- bench power, the CAN turn, the flash rotation --
was measured on the LAB revision.** The flash rotation in particular is only meaningful for the
USON-8: the SOP-8 on the tracked board has a different pad geometry entirely, so that analysis does
not transfer. Reconciling the two is an owner decision and is NOT done here.


## 2026-09-16 (later): the GSM and LoRa schematics audited against their datasheets

**Audit sources:** SIM800C_Hardware_Design_V1.05 (Fig 6 VBAT input p17, Fig 7 LDO p17, Fig 31 SIM p31,
Fig 37 antenna p36, Fig 4 footprint p16), Ra-01SH V1.1 (p9 dimensions, p13 power notes), TXS0108E, and the
Adafruit FONA 800 (`.tmp/ref/fona`, EAGLE, CC-BY-SA) parsed to a per-pin netlist and compared pin by pin.

| block | verdict |
|---|---|
| gsm_sim | matches Fig 31 exactly: 51R series, 22 pF on the MODULE side (the figure's junctions are between module and resistor), 100 nF at the holder, 4.7k VDD_EXT->SIM_DET, ESD array with SIM_VDD on its rail pin |
| gsm_rf | matches Fig 37: R101 0R fitted, C101/C102 lands DNP, D101 omitted by decision (14 V peak at 33 dBm; the recommended Murata LXES parts are the only ones that would survive there) |
| gsm_pwr | Fig 7 topology with a 220/100 divider for the 10 mA minimum load; 3 x 22 uF + 10 uF + 100 nF at the input; 2 x 100 uF tantalum + 10 uF at the output which are ALSO the module's CA/CB |
| gsm_mod | **three parts missing against Fig 6**: 33 pF + 10 pF RF-suppression shunts and a 5.1 V / 500 mW Zener at the VBAT pins. The FONA fits the same set (C5/C6/D1). Added as C57 (C1562), C56 (C32949), D7 (BZT52C5V1 C2903912, Table 6's MMSZ5231BT1G equivalent) |
| lvl_shift | direction verified: module TXD -> A1 -> B1 -> MCU RX; MCU TX -> B2 -> A2 -> module RXD; OE pull-down; VCCA = VDD_EXT (50 mA max, loads ~1 mA) |
| lora | pins 2-4, 6, 9-10, 12-16 as the datasheet; TXEN/RXEN/DIO2/DIO3 open by design; 100 nF + 10 uF on pin 3; NRESET open-drain node with 4.7k; p13 suggests an ESD device on the 3V3 input only where it meets an external connector -- not here |

**Placed:** U6 (MIC29302) moved 2.0 mm south (it sat 0.68 mm under the VBAT row); the three Fig 6 parts
at 1.75 / 2.20 / 3.6 mm from pin 35 and C17 (100 nF) at 3.0; the tantalums at 6.1 / 8.5 (floor set by the
regulator under the pins -- ESR-limited burst, 6 nH of trace is nothing). `SIM800C-VBAT-BYPASS` max 6.5 mm
with that reasoning. C27..C30 (LDO input bulk) and C6 (470 uF at the J1 entry) finally carry `serves`.

**LoRa:** BUSY/DIO1 swapped on the MCU (GPIO9/GPIO14): 10 -> 7 bundle crossings, nothing moved. Module
+2.0 mm east; its pin-1 corner (the on-module IPEX, 1.0/1.5 mm in per p9) faces the east edge with a clear
coax lane (y 149.8..153.1); C33 100 nF at 2.75, C34 10 uF at 3.9 (north slot; the south slot is the lane),
R14 at 4.3; flank inside the 2.5 mm body-to-edge SOP, hence `edge_gap_mm 7.5`.

**Footprint defect found and fixed:** U5's pads had a double rotation from the 2026-09-13 land correction
(35 KiCad `shorting_items`, invisible to every placement gate). 42 rotations removed in both libraries, U5
rebuilt; `fpvalidate_k` now checks a footprint's own pads.

**Keep-out:** SIMCom Fig 4 resolved at 300 dpi (2.15 x 4.95, x 4.35..6.50 / y -7.43..-2.48 in U5's frame)
and drawn as a TOP rule area by `coppergen_k --keepouts` (`copper-sim800c-keepout.json`).

**Flash:** the tracked board carried the SOP-8 W25Q32JVSNIQ while the plan said USON-8 W25Q32RVXHJQ; both
boards now regenerated from one plan (parity 0), so the lab/tracked divergence in the table above is closed.

## 2026-09-16 (evening) -- pre-routing verification, corrections

Two independent passes (agent + read-only board-verifier) over the schematic and the placement
against the datasheets; verdicts agree that the schematic needs no electrical change. Placement
corrections, all applied to both boards and exported to `placement-2026-09-16.place.json`:

| item | was | now | source |
|---|---|---|---|
| SIM800C keep-out zone | x 4.35..6.50 (pad centreline mis-read as 7.55) | x 5.35..7.50, y -7.95..-2.45 in U5's frame | Fig 4 p16 re-read: datum is the pad column centreline at 8.55 = 18.70/2 - 0.80 |
| C37 / R18 (reset RC) | 31 / 33 mm from Q3.1, `serves` on J1 GND pins | 3.6 / 4.1 mm from Q3.1 | plan.json: C_RSTP serves Q3.1 |
| R28 / R29 (USB 27 R) | 15 / 17 mm from U1.51/52 | 7.7 / 8.5 mm (floor: the N-side decaps) | RP2350 hwdesign p16 "close to the chip" |
| R17 (Q2 gate pull-down) | 15.5 mm from Q2.1 | 1.75 mm | its own function |
| C55 (VSENSE filter) | 13.3 mm from the divider | 6.4 mm from R31.1 (floor) | plan note "filter across R_VS2" |
| SW1, R31 `serves` | SW2.4 / U6.3 (GND pins) | R8.2 / R30.2 | bookkeeping |

The GSM / LoRa audit block above stands. Owner decision 2026-09-16: R39 (1 k, C11702) added in series from GP8 to the NRESET node, net split
`LORA_NRESET_MCU` / `LORA_NRESET`; seated in the flank column with C34/C33/R14 (4.85 mm from U4.4,
3.4 mm from the edge, outside the IPEX lane). Still open for the owner: the L1 dot side at CPL.
