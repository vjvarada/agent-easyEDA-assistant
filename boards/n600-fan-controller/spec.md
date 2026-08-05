# N600 BLDC Fan Controller — Design Specification

**System:** 150 W, 12 V automotive (9–16 V operating) 3-phase sensorless BLDC fan controller
**Fixed part:** Allegro **A89307KETSR-J** — LCSC **C3681173** (Extended part, QFN-28 5×5 EP,
symbol + footprint + 3D model present in the EasyEDA system library)
**Datasheet:** `datasheets/a89307.pdf` (A89307-DS Rev. 3, 2024-07-10) — every number below is cited to a page.
**Status:** design basis, pre-schematic. Open questions in §10 must be closed before layout.

---

## 1. What the fixed part actually is

The A89307 is a **controller + gate driver with NO integrated FETs** (confirmed by the LCSC
attribute `Integrated FETs=No` and datasheet p1). It runs **code-free sensorless FOC** — there is
no firmware, but there *is* a 64-word EEPROM that **must be programmed over I²C before the board
will spin any motor** (p31). Key device facts driving this design:

| Property | Value | Source |
|---|---|---|
| Supply range | 5.5–50 V operating, 5.5–48 V driving | p5 |
| VBB overvoltage (stops driving) | 18 V typ | p6 |
| VBB UVLO | 4.75 V rising, 300 mV hyst | p6 |
| High-side drive | charge pump, **VCP regulated to VBB + 6.8 V** | p13 |
| Gate drive output | V_GH 6.9 V, V_GL 7.3 V typ | p5 |
| Gate drive current (4 levels) | source 6.6 / 13 / 26.5 / **53.7** mA typ | p5 |
| Dead time | 400 ns typ (code 9, programmable) | p5 |
| Motor PWM frequency | 24.4 kHz typ | p5 |
| Current sense | **single shunt** SENP/SENN, gain 14.5, **ΔV < 65 mV**, Kelvin required | p9 |
| Current limit | 1.3 × programmed rated phase-current peak | p9 |
| VREG | 2.8 V, ext. load ≤ 10 mA, cap 0.22–4.7 µF X8R | p9, p33 |
| SPD pin | **abs max 6 V**; V_IH 2–5.5 V; V_IL ≤ 0.8 V; ±5 µA | **p2**, p6 |
| FG pin | open-drain, **abs max 6 V**, also **I²C SDA** | p2, p9 |
| SPD pin doubles as | **I²C SCL** | p7 |
| Package thermal | R_θJA 40 °C/W (2-sided, 1 in² Cu) | p2 |

---

## 2. Two requirement conflicts found — both must be designed around

### 2.1 The 10 V PWM requirement exceeds the SPD pin's absolute maximum

Requirement §4 asks for a PWM pin that "must support a 10V logic level". The A89307's
absolute maximum rating for **SPD, BRAKE and DIR is −0.3 to 6 V** (p2), with the valid logic-high
window only **2 to 5.5 V** (p6).

**A direct connection from a 10 V PWM line to SPD destroys the IC.** This is not a margin
question — 10 V is 1.7× the absolute maximum.

→ **Resolution:** the 10 V interface lives on the *connector* side; an attenuator + clamp sits
between it and SPD. See §5.

### 2.2 FG cannot share the 10 V interface level

Requirement §5 puts FG on the control connector alongside the 10 V PWM. FG's absolute maximum
output rating is also **6 V** (p2). It cannot be pulled up to the same 10 V rail, and exposing it
raw to a vehicle harness risks the IC.

→ **Resolution:** buffer FG with a small N-FET so the connector sees a robust 40 V-rated
open-drain tach output. See §6.

### 2.3 A note on VREG

Requirement §5 lists VREG as an "interface signal", but §6's connector list correctly does **not**
include it. VREG is the A89307's internal **2.8 V** logic rail (not a 5 V/3.3 V system supply) and
its LDO is **explicitly not protected by the IC's thermal shutdown** (p9). This design keeps VREG
entirely on-board. If it must ever leave the board, it needs a series current-limiting resistor —
a harness short at the 127 mA max current limit would put ~2 W into the QFN and destroy it.

---

## 3. Electrical sizing

### 3.1 Currents

Assuming 150 W at the DC bus and ~96 % inverter efficiency (≈144 W to the motor), with SVPWM
(V_ph,pk = V_dc/√3) and cos φ ≈ 0.95:

| Quantity | @ 12 V nominal | @ 9 V worst case |
|---|---|---|
| DC bus average | 12.5 A | 16.7 A |
| Phase current peak | **14.6 A** | **19.4 A** |
| Phase current RMS | 10.3 A | 13.8 A |
| Programmed rated (phase pk) | 15 A | — |
| Current limit (1.3 × rated) | 19.5 A | — |

### 3.2 Shunt — 3 mΩ

The shunt amp saturates above 65 mV (p9), so size against the *current limit*, not the rated
current:

- R = 60 mV / 19.5 A = 3.08 mΩ → **3 mΩ**
- at rated 15 A pk → 45 mV ✓ · at limit 19.5 A → 58.5 mV ✓ (< 65 mV)
- dissipation: bus RMS ≈ 14 A → 0.59 W; 9 V corner ≈ 17 A → 0.87 W
- → **3 W 2512, 1 %**, e.g. `HoJLR2512-3W-3mR-1%` (C2903488). A 2 W part (C500615) works at
  12 V but is marginal at the 9 V corner.
- **Kelvin sense connection is mandatory** (p9). Route SENP/SENN as a tight differential pair from
  the shunt's own sense geometry, not from the power pads.

### 3.3 Power MOSFETs — select on Q_gd and on R_DS(on) *at 7 V*, not on the headline R_DS(on)

Two A89307-specific facts drive this choice, and both are easy to get wrong:

1. **The gate drive is deliberately weak** — 53.7 mA typ at its strongest of four levels (p5) — to
   control slew rate for EMI and acoustic noise. The V_DS transition time is therefore
   `Q_gd / 53.7 mA`, and it must stay well inside the **400 ns dead time** (p5) or the
   complementary FET starts turning on before this one is off: shoot-through on a 12 V bus with no
   series impedance.
2. **The gate is driven to ~7 V, not 10 V** (V_GH 6.9 V, V_GL 7.3 V typ; V_GH min 6.75 V — p5).
   The headline "R_DS(on) @ 10 V" on every product page is therefore *not* the number that applies.
   Vishay specifies these parts at 7.5 V and 6 V — use those.

Verified from the manufacturers' datasheets (`datasheets/sir626dp.pdf`, `datasheets/sir870adp.pdf`):

| Candidate | LCSC | V_DS | R_DS(on) @10 V | **@7.5 V** | **@6 V** | Q_g | **Q_gd** | Q_gs |
|---|---|---|---|---|---|---|---|---|
| **SiR626DP-T1-RE3** | **C467944** | **60 V** | 1.7 mΩ | **2.0 mΩ** | **2.6 mΩ** | 68 nC | **8.2 nC** | 21 nC |
| SiR870ADP-T1-GE3 | C506607 | 100 V | 6.6 mΩ | 7.0 mΩ | — | 53.5 nC | 10.6 nC | 10 nC |
| NCEP40T13GU | C191993 | 40 V | 2.3 mΩ | — | — | 70 nC | not published | — |
| NCEP40T15GU | C216778 | 40 V | 1.35 mΩ | — | — | 115 nC | not published | — |
| AON6414AL | C2840568 | 30 V | 8 mΩ | — | — | 24 nC | not published | — |

Loss budget at 12 V for the two parts with published Q_gd (conduction uses the conservative **6 V**
R_DS(on) spec × 1.4 for 125 °C; switching uses `E = ½·V_bus·I_ph·t`, two transitions per cycle,
three phases, 24.4 kHz):

| | **SiR626DP** | SiR870ADP |
|---|---|---|
| R_DS(on) hot | 3.6 mΩ | 9.8 mΩ |
| Conduction 3·I²·R | **1.16 W** | 3.12 W |
| Transition time Q_gd/53.7 mA | **153 ns** | 197 ns |
| Switching loss | **1.96 W** | 2.53 W |
| **Total** | **3.1 W** | **5.7 W** |
| Dead-time margin (400 ns) | 2.6× | 2.0× |

**Selected: 6 × SiR626DP-T1-RE3 (C467944)** — PowerPAK SO-8, 60 V, 100 A.
It wins on *both* axes: lower R_DS(on) at the actual 7 V gate drive **and** lower Q_gd. Its higher
*total* Qg (68 nC) sits mostly in Q_gs (21 nC), which lengthens turn-on delay (~390 ns) but not the
lossy V_DS transition and not the shoot-through risk — turn-off is what threatens dead time, and
the driver sinks harder than it sources (98.4 mA typ at level 3, p5).
Per-FET dissipation ≈ 0.52 W at 12 V (≈0.85 W at the 9 V corner).
Set `DRIVE_GATE_SLEW` to **level 3**; reduce only if conducted-emissions testing demands it.

**Why 60 V:** 12 V automotive switching-node ringing plus load-dump residue. 30 V is too tight,
40 V is the usual minimum, and here 60 V costs nothing — the SiR626DP is *lower* loss than the
40 V parts considered.

> ⚠️ The two NCE parts and the AON part do not publish Q_gd on their LCSC entries. They are listed
> for comparison only; the 115 nC total-Qg part in particular should not be adopted without
> measuring or obtaining Q_gd, since at a plausible Q_gd of ~25 nC its 465 ns transition would
> exceed the 400 ns dead time.

### 3.4 Total board loss

| Item | @ 12 V | @ 9 V |
|---|---|---|
| 6 × SiR626DP (conduction + switching) | 3.1 W | 4.0 W |
| Shunt (3 mΩ) | 0.6 W | 0.9 W |
| Reverse-polarity P-FET (2 ∥, 3.4 mΩ) | 0.5 W | 1.0 W |
| A89307 (I_BB ≈ 10 mA + 70 mW gate charge) | 0.2 W | 0.2 W |
| **Total** | **≈ 4.4 W** | **≈ 6.1 W** |

At ~3 % of rated power this still needs a real thermal path — see §8.

---

## 4. Input stage — protection, EMI, soft-start

Ordering along the input, front to back:

```
CONN VBAT ─ FUSE ─ CM CHOKE ─ [X-cap] ─ P-FET REVERSE/SOFT-START ─ TVS ─ BULK+MLCC ─ VBB rail
CONN GND  ────────  (2nd winding)  ──────────────────────────────────────────────── GND pour
```

**TVS order rule** (repo SOP): the TVS goes **after** the reverse-polarity FET. A unidirectional
TVS placed before it would forward-conduct on a reversed battery and short the input — defeating
the very protection it sits next to.

- **Fuse:** 20–25 A automotive blade or a 20 A SMD fuse, ahead of everything.
- **Common-mode choke:** 2-line, ≥ 20 A DC saturation, 10–100 µH/winding. Requirement §1 asks
  specifically for common-mode suppression. At this current this is a wound toroid — expect a
  through-hole part; LCSC's SMD CM choke range does not reach 20 A. **Selection deferred to §10.**
- **TVS:** SMCJ18A class — 18 V standoff (above the 16 V max operating), clamps ≈ 29 V at 1500 W,
  safely below both the 40 V FETs and the IC's 50 V abs max.
- **Bulk:** 470 µF/35 V low-ESR electrolytic + 4–6 × 10 µF/50 V X7R 1210 + 100 nF, the MLCCs placed
  to minimise the bridge hot-loop area.

**Reverse polarity + soft-start: back-to-back P-FETs, not a single P-FET.**

A single P-FET cannot do both jobs, and the reason is its body diode. For a P-channel device the
body diode's anode is the **drain**, so the two possible orientations are mutually exclusive:

| Orientation | Reverse polarity | Inrush / soft-start |
|---|---|---|
| Drain to battery | ✅ body diode blocks in reverse | ❌ body diode conducts on plug-in — the bulk cap charges through it at hundreds of amps before the gate RC does anything |
| Source to battery | ❌ body diode conducts in reverse — a dead short through the board | ✅ body diode blocks, so the gate RC genuinely controls the ramp |

The requirement asks for both, so the circuit needs **two P-FETs in series, common-source**, gates
tied together and driven relative to the shared source node:

```
VBAT_F ──┤D  Q7,Q8  S├──┬──┤S  Q9,Q10  D├── VBB
              G        │        G
              └────────┴────────┘  = PGATE
                       │
        R4 100k (S→G) ─┤  D3 15 V Zener (G↔S)
        C15 1 µF (S→G)─┤
        R5 10k ────────┴── GND
```

- On plug-in Q7/Q8's body diode conducts and charges the common-source node, but **Q9/Q10's body
  diode is reverse-biased and blocks** — so nothing reaches the bulk capacitance until the gates
  are driven. The RC then controls the whole ramp.
- In reverse, Q7/Q8's body diode is reverse-biased and V_GS cannot go negative. Blocked.
- **4 × IPD90P04P4L-04 (C7429006)**, −40 V, 6.8 mΩ @ −10 V, TO-252 — two in parallel per stage.
  Two series stages of 3.4 mΩ = **6.8 mΩ total** → 1.06 W at 12.5 A, 1.9 W at the 16.7 A corner,
  spread over four DPAKs (0.27–0.48 W each).
- τ ≈ (100 kΩ ∥ 10 kΩ) × 1 µF ≈ **9 ms** ramp.
- Inrush energy = ½CV² = ½ × 530 µF × 12² = **38 mJ** over ~9 ms ≈ 1 W per FET — well inside SOA.
- The **15 V Zener is required**: steady-state V_GS reaches −14.5 V at a 16 V input, and transients
  push past the ±20 V V_GS limit without it.

The cost of doing this correctly is two extra DPAKs and ~0.5 W. A single FET would have satisfied
the requirement on paper and failed one half of it in practice.

---

## 5. PWM / SPD interface — the level-shift network

Meets requirement §4 (10 V logic, 10 mA source capability) **and** keeps SPD inside its 6 V
absolute maximum.

```
VBAT ──[ R1 1k ]──┬── PWM_IO ──► control connector pin
                  │
                 [D1] 10 V Zener, 500 mW
                  │
                 GND
                              PWM_IO ──[ R2 10k ]──┬── SPD (pin 24)
                                                   ├─[ R3 5k1 ]─ GND
                                                   ├─[ C1 100pF ]─ GND
                                                   └─[ D2 5V1 Zener ]─ GND
```

The 10 V rail is **generated by clamping, not regulating** — deliberately. A series regulator
cannot make 10 V from a 9 V battery, and a shunt regulator cannot hold 10 V across a 9–16 V input
while sourcing 10 mA. Clamping VBAT with a Zener gives 10 V wherever the battery allows it and
degrades gracefully below that:

| Condition | PWM_IO node | SPD | Check |
|---|---|---|---|
| VBAT 12 V, line released | 10.0 V (clamped) | **3.38 V** | V_IH 2–5.5 V ✓ |
| VBAT 16 V, line released | 10.0 V (clamped) | **3.38 V** | ✓ |
| VBAT 9 V, line released | 8.44 V (Zener off) | **2.85 V** | ✓ still ≥ 2 V |
| External open-drain pulls low | ≈0.3 V | **0.10 V** | V_IL ≤ 0.8 V ✓ |
| Source current when pulled low | 12 mA @12 V, 9 mA @9 V, 16 mA @16 V | — | ≥10 mA at nominal ✓ |
| Zener dissipation @16 V | 6 mA × 10 V = 60 mW | — | 500 mW part ✓ |

- R1 = 1 kΩ sets the 10 mA sourcing spec directly (10 V / 1 kΩ).
- C1 = 100 pF against R_th = 10k ∥ 5k1 = 3.38 kΩ → τ = 338 ns, so the network passes the full
  **80 Hz – 100 kHz** SPD input range (p7) undistorted.
- D2 is belt-and-braces: it caps SPD at 5.1 V even if R3 opens.
- Add ESD protection and an optional 100 Ω series resistor at the connector pin.

**PWMIN_RANGE** must be set in EEPROM to match: `0` above 2.8 kHz, `1` below (p7).

---

## 6. FG / tach output

FG is open-drain, abs max 6 V, and doubles as I²C SDA (p9).

```
VREG(2.8V) ──[10k]──┬── FG (pin 27) ──[1k]── gate ┌ BSS138 (C3015220)
                    └── I²C SDA tap               └ drain ── FG_OUT ──► connector (+ESD)
                                                    source ── GND
```

- The BSS138 gives the connector a 50 V-rated open-drain tach output, isolating the IC's 6 V pin
  from the harness. Pull-up provided by the ECU (automotive norm), or fitted on-board to the
  10 V rail via a DNP resistor.
- **The buffer inverts the tach signal.** Harmless for a frequency/speed output; noted so it is not
  later mistaken for a fault.
- BSS138 V_GS(th) is 0.8–1.5 V, so the 2.8 V VREG-level drive turns it on hard. ✓

---

## 7. Remaining IC support circuitry

| Net | Component | Value | Source |
|---|---|---|---|
| CP1–CP2 | ceramic, 50 V X7R | 0.22 µF | p33 (0.1/0.2/0.47 range) |
| VBB–VCP | ceramic, 50 V X7R | 0.22 µF | p33 |
| VREG–GND | ceramic, **X8R or better** | 1 µF | p9, p33 (0.22–4.7 µF) |
| VBB pin bypass | 100 nF + 1 µF, 50 V X7R | tight to pin 17 | p33 |
| DIR (pin 25) | 1 kΩ to GND or VREG, DNP alternate | fixed direction | p6 |
| BRAKE (pin 22) | 1 kΩ to inactive level, DNP alternate | — | p6 |
| FAULT (pin 26) | 10 kΩ to VREG + test point | open-drain | p9 |
| LSS (pin 7) | to low-side FET sources, **Kelvin** | — | p1 |
| PAD | tied to GND pour + thermal via array | — | p2 |

**Use 1 kΩ, not 10 kΩ, on DIR/BRAKE**: their input current is 50 µA typ (p6), which across 10 kΩ
develops 0.5 V of offset — enough to eat the logic threshold margin. 1 kΩ gives 50 mV.

No Y5V anywhere; X7R/X7S preferred throughout (p33).

---

## 8. Layout and thermal requirements

- **Stackup:** 4-layer, **2 oz outer copper**. Inner layers: solid GND and a VBB plane.
- **The 12.5–17 A bus must be a copper pour, never a trace** (repo hard rule — 15 A needs ~12.6 mm
  on 1 oz). Same for the three phase outputs at ~10–14 A RMS.
- **Hot loop:** bulk MLCCs → high-side drain → low-side source → shunt → back. Keep this loop area
  minimal; it is the dominant conducted-EMI source.
- **Kelvin sensing** for SENP/SENN off the shunt, and for LSS.
- **IC thermal pad:** GND pour + thermal via array (R_θJA 40 °C/W assumes 1 in² of copper, p2).
- **FET thermal:** ≈0.75–1.2 W each. PowerPAK SO-8 drain pads on large pours with via arrays to an
  inner plane; requirement §3 asks for a heatsink path, so provide mounting-hole clearance and a
  flat backside pour if a chassis heatsink is intended.
- Gate traces short and matched-ish; the 53.7 mA drive is easily disturbed by long inductive gate
  runs.
- Analog: SENP/SENN and VREG referenced to a quiet ground region, single-point tied to the power
  ground at the shunt.

---

## 9. EEPROM programming

**The board does not spin any motor until the EEPROM is programmed** (p9: "The motor's rated
current at rated speed and normal load must be programmed to the EEPROM for proper operation").

- Interface: **I²C only** — SCL = SPD (pin 24), SDA = FG (pin 27). No external programming voltage
  is required; the high-voltage write pulse is generated internally via the `EN` bit of register
  191 (p31).
- Sequence: enable access by writing `0x000001` to register 196, then erase-then-write each address
  via registers 191/192/193. ~30 ms per address (15 ms erase + 15 ms write). 1000 write cycles max (p6).
- **Timing constraint:** the first I²C command must arrive **within 9.8 ms of power-up** while FG is
  still held high (p9). The programmer must therefore control board power.
- **Provide a 4-pad programming header** tapped at the IC pins (VBAT, GND, SCL@SPD, SDA@FG), on the
  IC side of the level-shift network. The programmer drives SCL push-pull into R3's 5.1 kΩ load
  (0.66 mA — trivial).
### 9.1 The EEPROM image — TODO, ready to fill in

Motor parameters are deferred (§10.3), so this is the register list that must be populated once the
motor is known. EEPROM address *N* is read back at I²C register *N*; the volatile shadow used for
bench tuning is at *N + 64* (p22–25), so a value can be trialled live before it is burned.

| EEPROM addr | Shadow | Field | Bits | Comes from |
|---|---|---|---|---|
| 8 | 72 | `RATED_SPEED` | 10:0 | motor rated rpm **and pole-pair count** |
| 8 | 72 | `CLOCK_PWM` | 12:11 | **0 = PWM mode** for this board |
| 8 | 72 | `ACCELERATE_RANGE` | 13 | startup tuning |
| 8 | 72 | `DIRECTION` | 14 | fan rotation sense |
| 8 | 72 | `PWMIN_RANGE` | 15 | **0 if PWM > 2.8 kHz, 1 if below** — §10.4 |
| 9 | 73 | `ACCELERATION` | 7:0 | startup tuning |
| 9 | 73 | `I_LIMIT_SLOPE_1` | 17:8 | quiet-startup current slope |
| 10 | 74 | `RATED_CURRENT` | 10:0 | motor rated current — **sets the 1.3× limit; must agree with the 3 mΩ shunt (§3.2)** |
| 10 | 74 | `SPD_MODE` | 11 | **0 = digital (PWM)** |
| 10 | 74 | `STARTUP_CURRENT` | 15:13 | initial startup current limit |
| 11 | 75 | `MAX_CURR_START` | 6 | startup current setting |
| 11 | 75 | `FG_STANDB_EN` | 0 | FG output while in standby |
| 12 | 76 | `PWM_OUTPUT_FREQUENCY` | 15:5 | motor PWM (24.4 kHz default) |
| 12 | 76 | `PID_P` | 4:0 | position-observer loop gain |

Also required but held in other addresses: motor **phase resistance**, `DRIVE_GATE_SLEW`
(set **level 3** per §3.3), `VDS_THRESHOLD_SEL` and the dead-time code.

Write sequence per address (p31): enable with `0x000001` → reg 196, then `eeADDRESS` → 192,
`eeDATAin` → 193 (0 when erasing), and `ER|EN` then `WR|EN` → 191. `EN` self-clears within 15 ms.
**Erase before every write**, ~30 ms per address, **1000 write cycles maximum** (p6).

- Values needed from the motor: rated voltage, rated current, rated speed, phase resistance,
  **pole-pair count**, and the startup profile. See §10.

---

## 10. Decisions taken, and what is still open

### Closed (user, 2026-08-05)

1. **Power entry is a separate inlet.** J1 = 2-pin power (battery + / GND), carrying the full
   12.5–17 A. J3 = 4-pin signal connector where **VBB is a sense/reference line only**, joined by
   GND, PWM/SPD and FG. This resolves the §5/§6 ambiguity in favour of the "supply *sense*" reading
   and keeps motor current out of the signal housing.
2. **Manufacturing: JLCPCB SMT + hand-fit magnetics.** Everything SMD is LCSC-stocked and
   machine-placeable; the common-mode choke and the three connectors are through-hole, fitted
   afterwards. This keeps the full CM filter that requirement §1 asks for.
3. **Motor parameters deferred.** The board is designed to the 150 W envelope of §3.1 (15 A rated
   phase peak, 19.5 A limit). The EEPROM image is a documented TODO — see §9.

### Still open

4. **PWM input frequency** from the vehicle/ECU — sets `PWMIN_RANGE` (0 above 2.8 kHz, 1 below) and
   confirms the 100 pF filter. The hardware covers the full 80 Hz–100 kHz range either way, so this
   does not block layout.
5. **Form factor** — board outline, mounting holes, connector positions, and whether a chassis
   heatsink mates to the board. Needed before PCB placement, not before the schematic.
6. **Load-dump requirement** — centralised (clamped, ~35 V) load dump is assumed. If unclamped
   ISO 7637-2 pulse 5 must be survived, the TVS needs re-rating. The 60 V FETs already carry
   margin the 40 V alternatives would not have.
7. **Common-mode choke part number.** The requirement is a 2-line CM choke, ≥20 A DC saturation,
   10–100 µH per winding, automotive temperature range. LCSC has no SMD part at this current, and
   its only through-hole CM choke (`C9900012272`, 10 mH) is a mains-filter part, not a DC bus
   choke. **The schematic uses that footprint as a 4-terminal placeholder** so the topology is
   right; the real part must be selected and re-measured (`schlayout --measure`) before PCB layout.

---

## 11. Preliminary BOM (LCSC / JLCPCB)

All part numbers below were resolved against the live EasyEDA/LCSC library
(`lib_Device.getByLcscIds`) — symbol, footprint and 3D model exist for every one.

| Ref | Part | LCSC | Class | Note |
|---|---|---|---|---|
| U1 | A89307KETSR-J | C3681173 | Extended | Fixed by requirement, QFN-28 5×5 EP |
| Q1–Q6 | SiR626DP-T1-RE3 | C467944 | Extended | 60 V, 2.6 mΩ @6 V, Q_gd 8.2 nC |
| Q7–Q8 | IPD90P04P4L-04-VB | C7429006 | Extended | −40 V, 6.8 mΩ, reverse polarity + soft-start, 2 ∥ |
| Q9 | BSS138 | C3015220 | Extended | FG buffer, 50 V |
| RS1 | 3 mΩ 3 W 2512 1 % | C2903488 | Extended | Kelvin sense |
| C1–C2 | 220 nF 50 V X7R 0805 | C5378 | — | CP1–CP2 and VBB–VCP |
| C3 | 1 µF 50 V X7R 0603 | C15849 | **Basic** | VREG (X8R preferred if available) |
| C4–C9 | 10 µF 50 V X7R 1210 | C138687 | Extended | bus MLCC bank, hot loop |
| C10 | 470 µF 35 V | C5263872 | Extended | bulk, SMD can |
| C11+ | 100 nF 50 V X7R 0603 | C14663 | Basic | bypass |
| C12 | 100 pF C0G 0603 | C14858 | — | SPD filter |
| D1 | BZT52C10 (10 V Zener) | C707140 | — | PWM rail clamp |
| D2 | BZT52C5V1 (5.1 V Zener) | C435879 | — | SPD clamp |
| D3 | BZT52C15 (15 V Zener) | C213127 | — | P-FET V_GS clamp |
| D4 | SMCJ18A | C140800 | — | TVS, **after** the reverse FET |
| R (0603 1 %) | 1 k / 5.1 k / 10 k / 100 k / 100 R | C21190 / C23186 / C25804 / C25803 / C22775 | Basic | — |
| J1 | KF128L-5.08-2P | C474940 | — | power inlet, TH |
| J2 | KF128L-5.08-3P | C474941 | — | motor U/V/W, TH |
| J3 | XH-4A-2.54 | C9900009905 | — | signal: VBB sense/GND/PWM/FG, TH |
| L1 | CM choke ≥20 A | **placeholder C9900012272** | — | **must be replaced — §10.7** |

Only L1 is unresolved, and deliberately so.

---

## 12. Next steps in this repo's pipeline

1. Close §10 questions.
2. Measure symbol metrics for the new LCSC ids: `schlayout.py --measure`.
3. Author `plan.json` (block-level, coordinate-free) — blocks: input-protection, cm-filter,
   softstart, controller-core, chargepump, gate-drive, power-stage ×3, shunt-sense, pwm-interface,
   fg-buffer, connectors.
4. `schlayout.py` → `schplan.py` → `schpreview.py` (review offline) → `schgen.py` → `schlint.py`.
5. PCB per `knowledge/pcb-layout-methodology.md`: netclass → pcbplace → tracegen → coppergen →
   mfgexport.
