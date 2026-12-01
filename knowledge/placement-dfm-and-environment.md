# Placement: DFM, thermal, magnetic and Z-height

The placement pipeline (`knowledge/pcb-placement-pipeline.md`) is strong on
**geometry** — courtyards, wirelength, crossings, channel/via space — and had
**no check at all** for the four classes below. Each was found by auditing
stratos2-avionics on 2026-08-23 against professional practice, and each is
listed with what the board actually measured, so the rule is calibrated
against real work rather than asserted.

None of these are caught by DRC. DRC checks copper. These are about the
*physical part*, the *heat*, the *field* and the *third dimension*.

---

## 1. Courtyard excess is per component FAMILY, not one number [verified]

IPC-7351B defines courtyard excess by **density level**:

| Level | Name | Excess | Use |
|---|---|---|---|
| A | Most (M) | **0.50 mm** | low-density, maximum land protrusion |
| B | Nominal (N) | **0.25 mm** | the general default |
| C | Least (L) | **0.10 mm** | high-density, portable |

Our flat `margin=0.25` in `pcbmetrics.outline_local()` is therefore **exactly
Level B**, which is the right default and not an arbitrary choice. Record that
so nobody "fixes" it.

**The exception that matters: grid arrays.** BGA / LGA / CGA — and in practice
QFN/DFN/WSON, which are reworked the same way — carry a *larger* courtyard
whose purpose is **rework equipment access**, not assembly clearance. IPC sizes
it by lead size, up to ~2 mm; 0.5 mm is considered acceptable if the part will
never be reworked.

**And the conflict this creates, which is the actually useful finding.** On
stratos2 every grid-array part's nearest neighbour is **its own decoupling
capacitor**:

| Part | Package | Nearest | Gap beyond the 0.25 mm courtyard |
|---|---|---|---|
| U3 (MMC5983MA) | LGA-16 | `C_MAG2` | 0.013 mm |
| U8 | WSON-6 | `C_ENV` | 0.130 mm |
| U1 (RP2350) | QFN-60 | `C_DV2` | 0.134 mm |
| U7 | DFN-8 | `C_ZS1` | 0.143 mm |
| U2 (BMI088) | LGA-16 | `C_IMU1` | 0.231 mm |

A rework courtyard would demand those caps move away, and **decoupling
outranks rework access** — same tie-break as the crystal in pipeline §1.3.
So this is **not a defect**; it is a property to state: *hot-air rework of
U1/U2/U3/U7/U8 will also reflow the adjacent decoupling cap.* Normal on a dense
board, and the customer should know it rather than discover it.

Rule: **never raise the global courtyard margin to chase rework access.** At
0.5 mm globally stratos2 reports 130 overlaps / 69 mm² — Level A is for
low-density boards, and applying it here would be a meaningless alarm.

---

## 2. Thermal placement — dissipators vs temperature-sensitive parts [partly covered: `placescore` INTENT reads `boards/<b>/placement-intent.json` keep-aways, only where a board writes one]

Nothing in the pipeline knows which parts make heat or which parts care.

**Measured on stratos2:** `U14` is an **AMS1117-3.3**, a *linear* LDO in
SOT-223. Dropping 5 V → 3.3 V it dissipates `1.7 V × I` — ~0.26 W at 150 mA,
~0.5 W at 300 mA — into a package whose θJA on modest copper is tens of °C/W.
It sits:

- **3.97 mm from U2 (BMI088 IMU)**
- **6.26 mm from U5 (MS5611 barometer)**

Why each matters, specifically:

- **Barometer (MS5611).** Its pressure output is temperature-compensated from
  its *own* die sensor, so a *uniform* offset is largely corrected. What is not
  corrected is a **gradient across the die** and **thermal transients** — and
  on a high-altitude balloon the derived quantity is altitude, so a small
  pressure error is a large altitude error. Barometers want thermal isolation
  and still air, not proximity to a linear regulator.
- **IMU (BMI088).** Gyro bias and accelerometer offset drift with temperature;
  a gradient across the package is worse than a uniform rise because the
  factory calibration assumes uniformity.

**Rules to apply:**
- A **linear** regulator is a heater by definition — its dissipation is
  `(Vin − Vout) × I`, all of it. Prefer a buck upstream if the drop is large,
  and treat the LDO as a thermal keep-out source.
- Keep dissipators **≥10 mm** from precision temperature-sensitive sensors
  where the board allows, and **do not bridge them with an unbroken copper
  pour** — plane copper is the main heat path on a 4-layer board, so a thermal
  relief slot or a pour split between them is worth more than distance.
- Put the sensor and the heater on **opposite sides of the thermal centroid**,
  not merely far apart in X.

**RESOLVED on stratos2 2026-08-23.** U14 moved to the +5V power-entry corner
at (-19.25, 30.00): clearance to the precision cluster (U2 IMU / U5 barometer /
U8) went **3.47 -> 24.4 mm** for **+0.62 mm** of net length, because +5V's
cluster (`C_5V`, `C_LED`, `LED1`, `TP_5V`) was already at the top edge. Its
input/output caps and the OR diode followed (`C_LDI` 3.0 mm, `C_LDO` 2.6 mm,
`D_BENCH` 3.4 mm from the matching pin).

Deliberate trade recorded: the new spot is **3.2 mm from the GNSS module U4**,
whose TCXO is also temperature-sensitive. Accepted because U14 dissipates real
power ONLY on USB/bench power — the stack feeds +3V3 directly on 4 pins of J1
and D_BENCH (SS54, ~0.4 V) never conducts against an AMS1117's 3.3 V output. So
U14 is hot exactly when the barometer is being calibrated, and cold in flight
when GNSS accuracy matters. Requiring 5 mm from U4 as well cost +19.94 mm
instead of +0.62 mm and was rejected.

**The thermal path, and why it is top+bottom.** The AMS1117's SOT-223 tab is
**Vout** (pad 4 = BENCH_3V3), not ground. The stackup is SIG-GND-GND-SIG, so
both inner layers are GND planes and the tab **cannot** be via'd into them
without shorting the regulator. Instead: a BENCH_3V3 spreader on TOP, 9 thermal
vias, a matching spreader on BOTTOM — 5.5 x 5.5 mm each, 60.5 mm² total. Those
sandwich the inner GND planes and couple through ~0.1 mm of prepreg, a real
vertical path with no electrical connection. Vias sit in the spreader copper
**beside** the tab, not in it: vias in a SOT-223 tab wick solder and can void
the joint, and that joint is both the thermal path and the electrical output.

**Pour priority is not settable over the bridge, so a spreader must be a FILL.**
As pours the two spreaders filled 5 and 1 fragments and were useless, because
the four GND pours sit at priority 1 and `pcb_PrimitivePour.modify(
{pourPriority})` is **clamped** — asking for 0 reads back 2 and repeated calls
never move it. A `Fill` is unconditional copper that the GND pour clears around
regardless of priority. A fill has **no auto-clearance**, so prove the rectangle
first: this one was checked against all 508 pads, nearest foreign pad 2.119 mm
against a 0.152 mm requirement. Plan:
`boards/stratos2-avionics/copper/u14-thermal.json`.

⚠️ **Still open on stratos2:** the actual bench current draw was never measured,
so the dissipation figure is an estimate (0.26–0.5 W over 150–300 mA). The
spreader is sized for the upper end. If the board turns out to draw materially
more on USB, re-check the junction rise rather than assuming the spreader
covers it.

---

## 3. Magnetic placement — the magnetometer [gap: no check exists]

`U3` is an **MMC5983MA** 3-axis magnetometer. It measures the field it sits in,
so *any* current loop nearby is an error source, and any ferrous or magnetised
object is a permanent offset.

**Measured on stratos2:** U3 → `J1` (40-pin stack header, carries **all**
inter-board supply current) **8.28 mm**; → `BT1` (CR2032 holder, **steel**
retaining clip) 12.82 mm; → schottkys ≥19 mm; inductors >20 mm.

**Rules:**
- Distance from **current loops** matters more than distance from components:
  field falls as 1/r from a wire, and a *loop* is what a return path makes.
  Keep supply trunks and their returns tightly coupled near the magnetometer so
  the loop area is ~0.
- **Ferrous parts are a DC offset**: steel battery clips, shielding cans, steel
  connector shells, ferrite beads/inductors. A fixed offset can be calibrated
  out; a *current-dependent* one cannot.
- 8.28 mm from a stack header carrying board supply current is **tight**. It is
  acceptable only if the header's supply and return pins are adjacent so the
  loop area is small — worth confirming against the pin map.

---

## 4. Z-height on a stacked board [gap: no check exists — everything is 2D]

stratos2 is one board in a **stack** joined by a 40-pin 2.54 mm header. Every
gate in the pipeline is two-dimensional, so **nothing checks that a tall part
clears the board above**, and nothing checks the mated stack pitch against the
tallest component.

There is a cheap data source already in reach: the device record's
`3D Model Title` encodes the height — e.g. `C0603_L1.6-W0.8-H0.8` → 0.8 mm —
readable in bulk via `lib_Device.getByLcscIds` (one batched call, no MCP), and
`lib_3DModel` carries the real model. This is the natural next tool.

Rules to apply once measured:
- Budget = **mated stack height − board thickness − opposite-side component
  height − margin**. Both sides count.
- The usual offenders: electrolytics, the coin-cell holder, TH connectors,
  crystals, shield cans, and anything on the **bottom** side under a mating
  board.
- Mechanical parts (`BT1`, `J*`) also need **mating and cable-bend clearance**,
  which is a bigger envelope than the part body.

---

## 5. Fiducials [gap: this board has NONE]

stratos2 has **zero fiducials** — no `FID*` designator, no fiducial footprint.

Fiducials are the SMT machine's optical reference. Without them the placer
works off board edges and tooling holes, which is coarser. It matters in
proportion to the **finest pitch on the board**, and this board has a
**0.40 mm pitch QFN-60** plus two 0.50 mm LGA-16s.

Standard practice:
- **3 global fiducials**, asymmetric (an L, never a symmetric triangle) so the
  machine can detect a flipped/rotated panel; as far apart as possible.
- **1.0 mm bare copper dot**, **2.0 mm solder-mask opening**, no silkscreen
  inside; keep ≥5 mm from the board edge and clear of other copper.
- **Local fiducial pairs** diagonally across a fine-pitch part, for the finest
  parts only.
- Add them to **both sides** if both sides are populated.

**Caveat before enforcing:** JLCPCB's process generally does not *require*
board fiducials (they use panel-rail fiducials they add themselves), so this is
a "should", not a "must", for JLC assembly. Confirm with the fab before
spending board area. For any other assembler, treat it as required.
*(2026-11-28, verified at https://jlcpcb.com/capabilities/pcb-assembly-capabilities:
it depends on the assembly TIER — fiducials are "Necessary" for **Standard** and
"Not necessary" for **Economic**, ≥3.35 mm from the edge including keep-out. Any
bottom-side part, part below 0402, IC pitch <0.4 mm or BGA pitch <0.5 mm forces
Standard (rule DFA-FAB-TIER). Whether to make them mandatory is an open owner
decision: `knowledge/sota-gap-analysis-2026-11.md` §6 D2.)*

---

## 6. Mounting holes are INVISIBLE to the placement gates [fixed 2026-08-23]

`outlinegen.py --holes-in-corners` draws mounting holes as **standalone NPTH
pads**, not components. `placescore.courtyards()` walks `snap["components"]`
only, so **nothing checked clearance to a screw hole** — a part placed straight
over an M3 hole passed every gate, including "0 courtyard overlaps".

Caught while relocating stratos2's LDO: a candidate position that scored well
on thermal clearance *and* net cost sat on the (-32.5, -32.5) hole. The search
was using the same component-only obstacle set as the gates, so it inherited
the blind spot.

**The keep-out is the screw HEAD, not the barrel.** A part clear of a 3.2 mm
hole can still be crushed by an M3 head or fouled by a standoff. `placescore`
now captures `mounting_holes_mm` (netless pads with a hole ≥ 2.0 mm) and gates
on `hole/2 + SCREW_HEAD_MM` (1.4 mm). Verified both ways: 0 clashes on the real
board, and it fires with `gap 0.0 mm, needs 3.0 mm` when a part is moved onto a
hole — while `courtyard overlaps` still reads 0, which is exactly the blind
spot.

Generalises: **any obstacle class created outside the component list needs an
explicit gate.** Board cut-outs, slots, keep-out regions and card-edge fingers
are the same shape of problem.

---

## 7. Fiducials on this board [DONE 2026-08-23]

Three added at **(-28.5, 32.5)**, **(28.5, 32.5)**, **(-28.5, -32.5)** — a
57 x 65 x 86 mm scalene triangle, so all three sides differ and the machine can
resolve board orientation from them (three corners of a *rectangle* is scalene;
three corners of a square would not be).

Each is a **netless 1.0 mm bare-copper dot with a 2.0 mm solder-mask opening**,
top side only (all 132 components are on layer 1), and **LOCKED** — a fiducial
that moves is worse than no fiducial. 5.0 mm from the board edge, clear of the
corner mounting holes.

Two API facts, both verified against the document source rather than a getter:

- **`EPCB_PrimitivePadType.MARK_POINT = 2` cannot be set over the bridge.**
  Passing it to `create()` and calling `modify({padType: 2})` both report
  success; the document keeps `"padType":"NORMAL"`. Optically irrelevant — the
  camera sees a bare-copper circle in a mask opening either way — but the pads
  are not tagged as fiducials in EasyEDA. Set it in the UI if that matters.
- **`getState_SolderMaskAndPasteMaskExpansion()` returns the value / 10.** It
  read `1.9685` for a pad the document records as `"topSolderExpansion":19.685`
  (mil = 0.5 mm, giving the intended 2.0 mm opening). The getter is wrong; the
  document source is right. Do not "correct" the expansion based on the getter.

---

## What to build next (ranked by value)

1. **Per-family courtyard excess** in `pcbmetrics.outline_local()` — a family
   table (chip/gullwing 0.25, grid-array 0.5 rework) instead of one scalar,
   reported as a *review* finding, never auto-enforced (see §1).
2. **Z-height extraction + stack budget check** — the data is already reachable
   (§4); this is the largest true blind spot, because a Z collision is not
   recoverable after fabrication.
3. **A `placement-intent.json` per board** naming heat sources, sensitive
   parts, magnetic sources and their required separations — so §2 and §3 become
   gates rather than prose. Domain intent cannot be inferred from a netlist.

## Sources

- [Placement Courtyard Excess — PCB Libraries Forum](https://www.pcblibraries.com/forum/placement-courtyard-excess_topic3372.html)
- [IPC-7351: Complete Guide to SMD Land Pattern Design — PCBSync](https://pcbsync.com/ipc-7351/)
- [The IPC-7351 Standard in PCB Footprints and Land Patterns — Altium](https://resources.altium.com/p/pcb-land-pattern-design-ipc-7351-standard)
- Part identities read from the JLCPCB SQLite mirror; geometry measured live
  from the stratos2-avionics board 2026-08-23.
