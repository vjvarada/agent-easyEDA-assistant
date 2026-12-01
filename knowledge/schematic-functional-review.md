# Schematic functional review — is it CORRECT, not merely COMPLETE?

**Read before answering "will this board work?", and as the first half of
board-creation stage G.** Companion to `circuit-support-rules.md` (which asks
whether every interface has its support parts) and `sop-schematic-style.md`
(which asks whether the drawing is readable). This file asks the third
question, which neither of those can: **is the circuit right.**

---

## 0. Why this exists — the gap that produced it

`circuitcheck.py` is a **blocking** gate in stage G. On stratos2 rev B it
reported, for weeks:

```
VERDICT: 0 error(s), 0 warning(s), 15 manual check(s) listed.
```

Exit code 0. Gate green. Stage G passable. **And the fifteen manual items had
never been worked.** Working them on 2026-08-27 took one session and found a
defect that would have produced a GNSS that silently never gets a fix on some
fraction of boards (§3.1).

The lesson is not "circuitcheck is wrong" — it is right, and it says `manual`
precisely because no automated gate can close those rows. The lesson is that
**a green exit code on a gate that prints a to-do list is not a pass**, and
nothing in the pipeline forced anyone to read the list.

> **The rule: stage G is not complete while any `[manual]` row is unworked.
> Each one is closed by a verbatim datasheet quote with a `file:line`
> citation, or explicitly deferred with a stated reason. "Looks fine" is not a
> resolution.**

---

## 1. The evidence contract

Every claim in a functional review carries its source. This is not ceremony —
it is what makes the review re-checkable when a vendor re-issues a datasheet
(`dsdb.py verify` prints `CHANGED`, and then every citation against that
document must be re-read).

| Claim shape | Acceptable evidence |
|---|---|
| "pin X is an output" | the pin table's own I/O column, quoted |
| "the default is push-pull" | the register's reset value **and** the bit's table row |
| "the address is 0x48" | the strap table row for the pin's actual net |
| "this margin is fine" | arithmetic shown, at the **spec corners** |
| "the tool handles it" | the tool's source, read — see §4.2 |

Grep the board's own `datasheets/*.md` (built by `dsdb.py`, hash-pinned in
`sources.json`). Do **not** restate a spec from memory: this repo has already
been burned by a pin table that reads like text and fails like a figure
(`a-pin-table-is-a-figure-in-disguise`).

---

## 2. The seven check classes

These are the classes that no gate in this repo covers. Each earned its place
by being either a real defect or a real near-miss on a board that had already
passed every automated check.

### 2.1 Peripheral pin capability
**APPLIES-WHEN:** any MCU with a function-select mux (RP2040/RP2350, STM32, …).

Nothing verifies that a GPIO can *be* the peripheral the schematic assigns to
it. *(Closed 2026-09-22: `pincap.py` checks it against
`knowledge/mcu-pin-capability.json` wherever a board has `pin-intent.json`;
the text below is the method it implements.)* Read the vendor's GPIO function table and check every assignment, then
check for **instance conflicts** (two peripherals both wanting SPI0).

Exemptions that must be stated, or the check fires on correct work:
- **chip selects are software GPIO** — any pin can be a CS
- **PIO/bit-banged peripherals reach any pin** (CAN via can2040, WS2812)

*stratos2: 26/26 valid against RP2350 Table 3. `SD_CS_N` even landed on GPIO13
= SPI1 CSn, the hardware CS position.*

### 2.2 Strap and mode pins, evaluated at the SPEC CORNERS
**APPLIES-WHEN:** any pin sampled once at power-up.

A typical-value check passes and ships an intermittent. Build the divider from
the datasheet **min/max**, not typ, and compare against V_IL / V_IH — and
remember the undefined band between them is a *failure*, not a pass.

**The MCU's own power-up pull state is a circuit element.** RP2350 Bank-0 pads
come out of reset *"Pulled low"* (§9.3) with R_PD 36–113 kΩ at 3.3 V. That is a
resistor to ground on every net the MCU touches, present before any code runs.
See memory `an-mcu-pin-reset-state-is-a-circuit-element`.

### 2.3 Shared-function pins
**APPLIES-WHEN:** always — read the pin table for a pin's *other* names.

A pin that looks like an ordinary output can also be a boot strap. Loading it
for its obvious function can defeat the hidden one.

### 2.4 Bus address collisions
**APPLIES-WHEN:** ≥2 devices on one I²C/SMBus segment.

Enumerate every device's address-strap **net**, not its part number — two parts
with different defaults collide only if their straps put them there, and two
parts with the same default are fine if one is strapped away. Resolve each from
its own strap table.

*stratos2: TMP117 and ADS1115 both default to 0x48; the board ties the
ADS1115's `ADDR` to VDD, giving 0x30 / 0x44 / 0x48 / 0x49 / 0x68. Deliberate
and correct — and invisible unless the straps are read.*

### 2.5 Direction and crossover
**APPLIES-WHEN:** UART, and any point-to-point link with named TX/RX.

Prove direction from the pin table's I/O column. A net *named* `GNSS_TXD` tells
you nothing about which end drives it. For links that leave the board, the
crossover is an **ICD** item — say so rather than passing it.

### 2.6 Shared-bus tristate discipline
**APPLIES-WHEN:** ≥2 slaves share a MISO/SDO.

Every slave must release the bus when deselected. Where the datasheet only
*asserts* shared-bus operation without giving a high-Z leakage number, record
that the guarantee is an assertion, not a specification.

### 2.7a THE BOOT / START-UP / FIRMWARE CONTRACT — for EVERY component
**USER DIRECTIVE 2026-08-27. APPLIES-WHEN: always, to every active part.**

> *"During initial schematic development and each review step, verify
> data-sheet requirements, not only for component placement but also for
> boot-up, startup, and firmware behavior."*

Placement rules ask *where* a part goes. This asks **what has to be true for the
part to come alive, and what software must do before it works.** Both are
datasheet questions; only the first has ever had tooling here. For each active
component, answer all five:

| | Question | Example of getting it wrong |
|---|---|---|
| **B1** | What state must its pins be in **at power-up**? | a mode/strap pin sampled once (§2.2, §2.3) |
| **B2** | What does it do **before firmware runs**, and is that safe? | outputs high-Z, so an MCU input floats (§2.7) |
| **B3** | Does it need a **power-up delay or sequence**? | supply ordering, `tVSL` before the first command |
| **B4** | Is there a **non-volatile / factory-default** setting the board assumes? | see below — this is the sneaky one |
| **B5** | What must **firmware** do that the schematic silently depends on? | protocol select, enable, calibration load |

**B4 is the one that hides.** A part can be wired perfectly for the mode you
intend and ship in a *different* mode, because the mode lives in non-volatile
config, not in copper. On stratos2 the W25Q32JV boot flash has `/WP` and
`/HOLD` wired as IO2/IO3 for quad mode — but *"When QE=0 (**factory default**),
the pin is /HOLD"* <sub>(w25q32jvsniq p13)</sub>, and QE is a **non-volatile**
bit <sub>(p9)</sub>. That is only safe because *"the RP2350 bootrom performs a
simple best-effort XIP setup during flash scanning"* <sub>(rp2350.md:19497)</sub>
— it boots single-lane, so QE=0 is fine, and **setting QE is a firmware step for
quad-speed XIP, not a boot requirement.** Wire it the same way on a host without
that bootrom and the board never boots.

**Coverage is part of the check.** You cannot verify a datasheet requirement for
a part whose datasheet you do not have. Before starting, list every active part
(`U*`, `X*`, `Q*`, `D*`, `SW*`, `LED*`, `BT*`) and confirm each has an entry in
the board's `datasheets/` DB. On stratos2 **eight active parts had none —
including the QSPI boot flash, the crystal, both buttons and the LDO** — so the
most boot-critical component on the board had never been read. Run
`dsdb.py build` and re-check before concluding anything.

### 2.7 Floating inputs vs. MCU errata
**APPLIES-WHEN:** any MCU input that can float (absent connector, uninserted
card, peripheral that powers up high-Z).

> **Stepping matters (corrected 2026-09-30, stratos2-comms-v2 independent review).** RP2350-E9 is **fixed
> from stepping A3**: *"[Fix][RP2350-E9]: … The pad circuit is modified to eliminate the erroneous leakage
> path through the input buffer"* (rp2350.md:60126), and **A4 is the production version** (rp2350.md:488).
> The rule below is therefore mandatory only for A2 silicon. On A3/A4 it is still good practice, because
> it defines the pin on every stepping at no cost, but it is not a defect gate. What remains on every
> stepping is the **watchdog-reset case**: pads keep their last driven state until firmware re-initialises
> them, so a pin that disables its own driver must be re-driven first thing after boot. That is a firmware
> obligation, and no resistor fixes it. Read `CHIP_ID.REVISION` on delivered parts before invoking E9.

Check the silicon errata for input-leakage behaviour. RP2350: a Bank-0 input
sitting between V_IL and V_IH sources **~120 µA** and self-holds near 2.2 V; the
internal pull-down cannot overcome it, the pull-up can. That is both a logic
risk and a power cost — material on a battery or balloon payload.

**The actionable form: any EXTERNAL pull-down on a net reaching an RP2350 GPIO
must be <= 8.2 kOhm.** Holding the pad under V_IL (0.3 x 3.3 = 0.99 V) against
120 uA needs R <= 8.25 k, so the usual 10 k is already too weak and 100 k is
twelve times too weak. Check it on every FET gate pull-down, every "reads 0 when
the peripheral is unpowered" pull-down, and every enable held low by default.

The worst case is not a wrong logic level, it is a LATCH. On Stratos 2 comms
`RST_ASSERT` drove Q3 -> `SYS_RST_N` -> **RUN**, so asserting the stack reset
reset the MCU, which released GP18 to an input, which self-held near 2.2 V
through a 100 k pull-down, which kept Q3 on: the board would have sat in reset
until someone cycled the power, which is precisely what a commanded reset exists
to avoid. **Trace every pin that can reset, power down or otherwise disable its
own driver**, and size its pull-down for the self-hold current, not for leakage.

---

## 3. Worked examples — stratos2 rev B, 2026-08-27

### 3.1 The defect (the one that mattered)
MAX-M10S `TIMEPULSE` is shared with `SAFEBOOT_N`
<sub>(max-m10s.md:302, 322)</sub>: *"The receiver enters safeboot mode if this
pin is low at start up. The SAFEBOOT_N pin is internally connected to TIMEPULSE
pin through a 1 kΩ series resistor."* Internal pull-up 6 / 17 / **72** kΩ
<sub>(max-m10s.md:425)</sub>. The only other DC path on the net was
`U1.GPIO15`, **pulled low at power-up**.

| R_pu | R_pd | V(SAFEBOOT_N) | verdict |
|---|---|---|---|
| 17k typ | 75k typ | 2.70 V | high — fine |
| **72k max** | **36k min** | **1.12 V** | **undefined band** |

V_IL 0.63 / V_IH 2.24 V. Typical silicon boots normally; the datasheet-legal
corner does not guarantee it. Fixed with one 10 kΩ pull-up (every corner then
≥ 2.66 V), which also removes the pin from §2.7.

**Three classes had to combine to see it:** shared-function pin (§2.3) +
MCU reset state (§2.2) + corner arithmetic. Any one alone reads as fine.

### 3.2 The false alarms — and they outnumbered the real finding
- **CPL vs BOM.** The raw `getPickAndPlaceFile()` carries placements with no BOM
  line, which JLCPCB rejects. Reported as a defect — **it was not**:
  `mfgexport.py:172-195` already reconciles and drops them, deliberately, with
  the rejection message named in a comment. See §4.2.
- **"Missing CAN jumpers."** A diff of the local mirror against the live PCB
  showed parts missing from the schematic. The mirror was **five days stale**.
  See §4.1.
- **"No SW nets on the PCB."** Produced by reading `component.pads`, which is
  always empty — pads are a top-level collection in `/api/raw`.

### 3.3 What "already correct" looked like
12 of 13 checks passed, several *because* of a deliberate choice that would read
as arbitrary without the datasheet: the ADS1115 strap (§2.4), both PS pins at
GND, the MMC5983MA's `SPI_CS` tied to VDDIO to select I²C, `R_RS` = 0 Ω for CAN
high-speed mode. **A reviewer who cannot tell a deliberate choice from an
accident will "fix" the board.**

---

## 4. The traps that cost the most time

### 4.1 Check a mirror's timestamp before diffing it
`live.json` only advances when `schwatch` runs. Diffing a stale mirror against
the live document invents defects in both directions. When the question is
about the live document, **read the live document** — the cheap probe is a
substring count against `getDocumentSource(<uuid>)`, which works on a
non-active document and needs no tab switch.

### 4.2 Read the repair layer before reporting a defect
Before calling raw tool output a defect, check whether the repo's own wrapper
already fixes it. Generalises `evaluate-a-tool-by-reading-its-repair-layer`:
the code a tool uses to work around a known problem is the precise statement of
what that problem is — and of whether you still have it.

### 4.3 A null return is not evidence
`sys_Tool.netlistComparison` returned `null` in both documented argument forms.
Null is a **failed call**, never a clean comparison. Fall back to a check that
shares no code with the thing you doubt — here, comparing the schematic's PADS
netlist against the PCB's pad-net map directly (91 nets, 0 differences).

### 4.4 Read the failures before believing them
Several gates threshold-graze on correct work. Every dense pair on this board
fails IPC Level B (0.25 mm) and clears Level C (0.10 mm) — a **density class**,
not a fab limit. Quote the level, never the bare number.

### 4.5 Say what the review did NOT cover
No simulation, no hardware, no bring-up. Sensor performance and firmware are out
of scope. A green review that does not state its scope reads as a broader
guarantee than it is.

---

## 5. The loop

```
circuitcheck --board <b>          # the MANUAL list IS the work list
  -> for each [manual] row:
       identify the instance and its actual nets/straps (plan.json)
       grep the board's datasheets/*.md for the governing table
       resolve: quote + file:line, or defer with a reason
  -> run §2.1-2.7 (no gate covers these)
  -> re-run circuitcheck; the manual list should now be a checklist with
     answers, not questions
```

Record the outcome where the next session will find it: an artifact for the
human, and a memory for the agent. A review whose conclusions live only in
scrollback has to be redone.

---

## Related

- `circuit-support-rules.md` — the completeness contract; its MANUAL rows feed this
- `board-creation-workflow.md` §4b / stage G — where this runs
- `datasheet-reading.md` — how to extract a number you can trust
- `.claude/scripts/circuitcheck.py`, `schlint.py`, `ncflag.py`, `dsrules.py`
- memories: `an-mcu-pin-reset-state-is-a-circuit-element`,
  `a-pin-role-is-not-its-net`, `a-rail-name-is-not-its-voltage`,
  `no-gate-checks-peripheral-pin-capability`,
  `check-the-spec-before-believing-the-failure`
