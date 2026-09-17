# PCB Manufacturing & Electrical Design Rules (JLCPCB / EasyEDA Pro)

Fab limits, current-carrying math, and a ready-to-apply DRC/net-class template for 3D-printer
control boards. Fab numbers target JLCPCB; ampacity derives from IPC-2221/2152.

## 1. JLCPCB fab capabilities

Authority: [JLCPCB PCB Capabilities](https://jlcpcb.com/capabilities/pcb-capabilities). "Recommended
(safe)" keeps you in the cheap standard process — use these in DRC, not the absolute minimums.

**Trace / space vs copper weight:**

| Copper | Min trace/space (capability) | Recommended (DRC) |
|---|---|---|
| 1 oz (35 µm) outer | 0.10 / 0.10 mm (4/4 mil) | 0.15 mm (6 mil) |
| 1 oz inner | 0.09 mm | 0.10 mm |
| 2 oz (70 µm) 2-layer | 0.16 / 0.16 mm | 0.20 mm |
| 2 oz multilayer | 0.15 / 0.15 mm | 0.20 mm |

Track width tolerance ±20%. Heavier copper forces wider min trace (etch undercut).

**Vias / holes:** min via drill 0.15 mm (economic 0.20 mm); min via pad 0.25 mm (0.30 mm+ rec.);
PTH annular ring ≥0.20 mm (rec. 0.25 mm); aspect ratio ≤10:1; hole position tol ±0.05 mm.

**Stack / copper / finish:** layers 1–32 (2/4/6 practical); thickness 0.4–2.0 mm (default **1.6 mm**);
outer copper 1/2/2.5/3.5/4.5 oz, inner 0.5/1/2 oz; finish HASL-LF / ENIG / OSP.
**1 oz = 35 µm, 2 oz = 70 µm, 3 oz = 105 µm.**

**Silkscreen:** min line 0.15 mm; min text height 1.0 mm; pad-to-silk ≥0.15 mm; mask dam 0.10 mm (1 oz).

**Controlled impedance:** 4-layer+, ±10%, free with a defined stackup. Standard 1.6 mm 4-layer =
**JLC04161H-7628 ("JLC7628"):** top 0.035 → prepreg 7628 **0.2104 mm** (Dk 4.4) → core 1.065 mm (Dk 4.6)
→ inner → prepreg 7628 → bottom. For 2.0 mm 4-layer JLC7628 is the *only* stackup. Use the
[JLCPCB impedance calculator](https://jlcpcb.com/pcb-impedance-calculator) with the exact stackup.

**Layer-count guidance:** **4-layer for any board with a 100 MHz+ MCU, USB, CAN, and multiple stepper
drivers** (solid ground plane + controlled impedance). 2-layer only for simple MOSFET/expansion boards.

## 2. Trace width vs current (IPC-2221)

Formula: **I = k·ΔT^0.44·A^0.725** (k = 0.048 external, 0.024 internal; ΔT °C rise; A in mil²).
Solve: A = (I/(k·ΔT^0.44))^(1/0.725), W_mil = A / T_cu (1 oz = 1.378 mil, 2 oz = 2.756 mil).
Internal width ≈ external × 2.6 for the same current.

**External-layer trace width required (derived, cross-checked vs published):**

| Current | 1 oz @10°C | 1 oz @20°C | 2 oz @10°C | 2 oz @20°C |
|---|---|---|---|---|
| 1 A | 0.30 mm | 0.20 mm | 0.15 mm | 0.10 mm |
| 3 A | 1.37 mm | 0.90 mm | 0.68 mm | 0.45 mm |
| 5 A | 2.77 mm | 1.82 mm | 1.38 mm | 0.91 mm |
| 10 A | 7.2 mm | 4.7 mm | 3.6 mm | 2.4 mm |
| 15 A | **12.6 mm** | 8.3 mm | **6.3 mm** | 4.1 mm |

**Consequence:** a **15 A bed rail needs 12.6 mm on 1 oz** — absurd as a track ⇒ **high-current rails
are copper pours/planes, or an external MOSFET module**, never traces. IPC-2221 is conservative (lone
trace, still air); **IPC-2152** (trace over/near a plane) permits ~30–50% narrower — use it when copper
is adjacent. Use IPC-2221 as the DRC floor. ([IPC-2152 vs 2221](https://resources.system-analysis.cadence.com/blog/ipc-2152-vs-ipc-2221-which-to-use-for-pcb-thermal-analysis), [calc](https://tracewidthcalculator.com/))

## 3. Thermal management

**Thermal vias under MOSFETs/drivers (QFN/DFN/DPAK):** drill 0.2–0.3 mm, pitch 0.5–1.0 mm, in a grid
under the thermal pad. QFN/DFN power parts → 9–25 vias (3×3 to 5×5); DPAK tab → 6–16 vias on ~1 mm pitch.
Tie to a large plane (≥10× pad area). Prefer **via-in-pad (filled)** for ≥1.6 mm boards / high power.
A 0.3 mm via ≈ 40–90 K/W; a 3×3 array ≈ 5–10 K/W into the plane. ([AtlasPCB](https://www.atlaspcb.com/blog/pcb-thermal-via-design/), [JLCPCB](https://jlcpcb.com/blog/thermal-vias-in-pcb-design-for-heat-management))
Keep on-board MOSFET steady loss < ~1–2 W without a heatsink.

## 4. High-current design (bed / VM rails)

- **≥ ~5 A → pour/plane, not a trace.** For 15–20 A bed on 2-layer: big top+bottom pours stitched with
  vias, or off-board MOSFET module (25–30 A). On 4-layer, dedicate an inner power plane (but inner
  ampacity is ×2.6 penalized — keep highest current on outer layers). Use **2 oz** for motor/heater boards.
- **Vias for high current:** one 0.3 mm PTH via ≈ 1.0–1.9 A (vias run hot; derate 20–30%). 10 A → 10–13×
  0.3 mm vias (add 50% margin — parallel vias don't share equally). 15–20 A → field of 20–30× 0.4–0.5 mm vias.
  ([via current](https://www.queenems.com/blog/pcb-via-current-capacity/))
- **Grounding:** solid ground plane preferred over star for mixed digital+motor. Where mixing, single-point
  tie between power/motor GND and quiet analog GND near the ADC reference.
- **Connectors (spec on schematic):** JST-XH 2.5 mm ~3 A/pin (fans, endstops); JST-VH ~10 A/pin (motor VM);
  5.08 mm screw 10–16 A (bed/PSU); XT30/XT60 15/30–60 A. Onboard bed connectors are often only ~15 A →
  for beds >15 A use XT60 or external MOSFET; derate to ~70%.

## 5. Creepage / clearance

IPC-2221 conductor spacing (peak V between conductors → min gap):

| Peak V | External uncoated | External coated |
|---|---|---|
| 0–30 V | 0.10 mm | 0.05 mm |
| 31–100 V | 0.60 mm | 0.13 mm |
| 101–300 V | 1.25 mm | 0.40 mm |
| 301–500 V | 2.50 mm | 0.80 mm |

**Mains AC bed via SSR:** 230 VAC → 325 V peak, 120 VAC → 170 V peak. Design mains for the 301–500 V row.
**Use ≥3.0–4.0 mm creepage** (well above IPC minimum) L-N and L-to-lowV; add a **milled isolation slot**
under the SSR/opto; **no copper pour, vias, or silkscreen across the barrier**. IPC-2221 is not a
safety-agency clearance — reinforced isolation (IEC 62368) wants ≥6.4 mm for 250 V working.
Low-voltage logic (3.3/5/24 V): use the *manufacturing* min (0.15 mm), not the tiny electrical min.
([IPC clearance table](https://www.smpspowersupply.com/ipc2221pcbclearance.html))

## 6. EMC / signal integrity

- **Solid uninterrupted ground plane** (4-layer) under signals — highest-leverage EMC decision. Don't slit under fast signals.
- **Analog ground** (thermistor/ADC) joined to main GND at **one point** near the ADC reference; keep thermistor traces off motor/switch-node copper (cause of jumpy temp reads). ([ADI AN-1119](https://www.analog.com/en/resources/app-notes/an-1119.html))
- **Buck layout:** minimize the switch-node hot loop (Cin → high FET → low FET → Cin); keep SW copper small; input ceramics closest to the IC; local ground pour with many vias. ([Rohm guide](https://fscdn.rohm.com/en/products/databook/applinote/ic/power/switching_regulator/step-down_dc-dc_converter_pcb_layout_emc_design_guide_an-e.pdf))
- **Stepper drivers:** 100 µF + 100 nF at each VMOT; VREF decouple 0.1 µF to analog GND; short wide motor-phase traces off analog GND.
- **MCU:** 100 nF per power pin at the pin + bulk; crystal guard-ring + ground vias, no traces under it.
- **Diff pairs:** USB 2.0 **90 Ω ±15%**, intra-pair skew <0.5 mm, no stubs; CAN **120 Ω**, tight consistent gap, length-matched, term only at the two bus ends. Route over continuous ground; use JLC controlled-impedance stackup.

## 7. EasyEDA Pro DRC & the net-class template

Rules live under **Design → Design Rule** and **Design → Net Class Manager**. Configurable: safe-spacing
(clearance matrix), track width (min/default/max), via size (OD/drill, blind/buried), plane/copper zone
(thermal relief, pad connect), solder/paste mask expansion, differential-pair & region rules, net/net-class
rules, wire length (informational). **EasyEDA Pro has NO creepage-voltage DRC and NO annular-ring DRC** —
enforce annular ring by via OD ≥ drill + 0.5 mm; enforce mains creepage via a high-voltage net-class or
Region rule with a large clearance. Programmatic: `pcb_Drc.createNetClass()`, `overwriteNetRules()`, `check()` (BETA).
([Design Rules](https://prodocs.easyeda.com/en/pcb/design-design-rule/), [Net Class Mgr](https://prodocs.easyeda.com/en/pcb/design-net-class-manager/index.html))

**Recommended net-class / DRC template (1 oz / 2-layer JLCPCB economic floor):**

| Net class | Clearance | Track (min/default) | Via (drill/dia) | Notes |
|---|---|---|---|---|
| Signal (default) | 0.15 mm | 0.15 / 0.20 mm | 0.3 / 0.45 mm | JLC economic safe |
| MCU / high-speed | 0.15 mm | 0.15 / 0.20 mm | 0.3 / 0.45 mm | keep short, over plane |
| USB (diff pair) | 0.15 mm | per impedance (~0.2 mm) | avoid | 90 Ω, skew <0.5 mm |
| CAN (diff pair) | 0.15 mm | per impedance | avoid | 120 Ω, term at ends |
| Analog / thermistor | 0.20 mm | 0.20 mm | 0.3 mm | isolate GND, off switch node |
| VM / motor (24 V, ~5 A) | 0.30 mm | 1.5 / 2.0 mm (2 oz) | ≥0.5 mm, paralleled | pour where possible |
| Bed / high-current (15–20 A) | 0.40 mm | pour only (~6 mm+) | via field 0.4–0.5 mm ×20+ | 2 oz or external MOSFET |
| Mains AC (SSR on-board) | **≥3.0 mm** | ≥1.0 mm | none across barrier | isolation slot, no pour in gap |

**Global DRC floor (1 oz / 2-layer):** clearance 0.15 mm, track 0.15 mm, via drill 0.3 / dia 0.45 mm,
annular 0.15 mm, silk ≥0.15 mm line / ≥1 mm text. **If ordering 2 oz, raise clearance/track to 0.20 mm.**

**Numbers measured on a 0.40 mm-pitch QFN-60 board (stratos2-comms, JLC 4-layer 1 oz, 2026-09-17;
spec §22.3, observations 51–52).** The template above is the 2-layer economic floor; a fine-pitch
part moves four of its rows, and each move below was forced by a counted failure:

| rule | value | why (measured) |
|---|---|---|
| Signal-class clearance wherever a 0.40 mm-pitch part's pins live (default, qspi, xtal, analog-sense, stack-bus, usb-fs) | **0.152 mm (5.9843 mil)** — the JLC track/pad floor | 8 mil (0.2032) is geometrically impossible between 0.20 mm pads on a 0.40 mm pitch: **262 errors** on run 1 (the avionics conclusion, re-learned). The 12–60 mil classes keep 8 mil on their full-width tracks; a pad-entry neck is judged at the floor |
| Rail tier for a supply that crosses a decap ring (+3V3, +1V1) | **16 mil** default, 8 mil neck-down min | a router routes at the class DEFAULT and necks only at a pad; 24 mil could not thread the ring (+3V3 18 open, three runs). 24 was there for IR drop — restate the budget in the class note when you drop it |
| RF 50 Ω class (GSM_ANT, GSM_ANT_FEED) | **14 mil width / 12 mil clearance, NO router tier** | width IS the impedance on the JLC 4-layer 1.6 mm stackup (the avionics value; confirm in the JLC calculator at order time); a tier would let the router neck it, and the hand route keeps the 12 mil from every foreign pad |
| Board minimum track, and every fan-out stub ≥ it | 8 mil (0.2032) | 0.18 mm stubs on 0.20 mm pads: **91** `track_width` errors |
| Thermal spokes on plane-net pads | **min resolved spokes 1**, only where every plane-net SMD pad also carries its own via | 23 `starved_thermal` errors were single-spoke 0402 GND pads a via already connected twice |

**Two traps in handing those numbers to a router:**

- **Give the router a clearance strictly ABOVE the DRC floor.** Equal numbers fail on rounding:
  run 2 produced 16 router violations at 0.151 against the 0.152 rule and the router stalled on
  every net near one (`dsngen_k.py`, the comment at its default-rule block). Comms keeps the
  router at 6.3 mil (0.160) over the 0.152 floor. Same family as the avionics finding (`netclasses.json`
  `_fr_clearance_why`) that 8 mil of router clearance makes every fine-pitch pad entry a violation and 4.5 mil produced
  464 pad-track violations: the router's clearance is ONE number set against JLC's TYPED matrix
  (track-track 4 mil, track-pad 6 mil), so it must clear the largest row that applies — and no
  more.
- **A same-net via beside its own pad is legal to DRC and a violation to the router.** A dog-bone
  via 0.05 mm off its pad's end froze every net through the QFN ring (obs 51); a via array inside
  a tab counts one violation per via (`kicad-semantics.md` E10.3). Keep via radius + clearance
  from the via's own pad, or export the via to the router as a keep-out disc. Whatever DRC allows
  and the router refuses must be moved or masked, never left as a via.

EasyEDA carriers: `netrules.py` (tiers + the router's own config record), `netclass.py` (classes /
per-net rules — `createNetClass` no-ops, memory `easyeda-netclass-create-noop`), `routecheck.py`
(a proposed route against live copper at the DRC matrix), `gridroute.py` (finishes at the true
matrix clearance where the router used the looser class one).

### Sources
[JLCPCB capabilities](https://jlcpcb.com/capabilities/pcb-capabilities) ·
[JLCPCB impedance](https://jlcpcb.com/impedance) ·
[trace-width guide](https://www.schemalyzer.com/en/blog/pcb-design/basics/pcb-trace-width-guide) ·
[IPC clearance](https://www.smpspowersupply.com/ipc2221pcbclearance.html) ·
[EasyEDA Pro DRC](https://prodocs.easyeda.com/en/pcb/design-check-drc/)
