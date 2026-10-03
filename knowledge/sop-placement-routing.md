# SOP — Component placement & routing methodology (human best practice, distilled)

Evidence-backed practice for 2–4 layer boards (MCU + SMPS + motor drivers +
sensors, 20–200 parts, ≤50 MHz digital + USB/CAN). Complements
`pcb-design-rules.md` (fab limits, ampacity, creepage) — this file is the
*methodology*: what to place first, how close, which routing rules are real
and which are myths. Sources: Rick Hartley, Henry Ott, Bogatin, IPC-2152/7351,
TI/ADI/ST/NXP/ROHM app notes, JLCPCB assembly rules. Full citation list at
bottom; myth ledger at the end is normative — do NOT enforce those rules.

## 0. The physics everything derives from

- Signal energy travels in the **dielectric field between trace and plane**,
  not in the copper. All discipline reduces to: keep every signal's field
  contained over an unbroken ground one thin dielectric away. (Hartley)
- Above ~100 kHz return current follows the **path of least inductance** —
  directly under the trace. Any split/slot/void under a trace forces a detour
  → bigger loop → EMI, crosstalk, ground bounce. (Hartley; Ott)
- **Critical length**: transmission-line effects matter when length(inch) >
  ~2 × rise-time(ns). At 2–5 ns edges that is 10–30 cm — so on these boards
  only USB, CAN-over-cable, and clocks need transmission-line care; everything
  else is loop-area discipline. (Bogatin)

## 1. Placement order (SOP)

1. **Mechanically constrained parts first, then LOCK**: connectors, mounting
   holes, switches, LEDs — enclosure-dictated, on edges.
2. **Floorplan by function** before placing anything: power entry / SMPS /
   MCU+digital / analog front-end / motor power / connector-ESD zones. Signals
   must not cross unrelated zones.
3. **Main ICs** oriented so I/O faces its zone/connector.
4. **Satellites WITH their IC**, not later: crystal, decoupling, bootstrap
   caps.
5. **Power-stage clusters as a unit** (input cap + FETs + inductor + output
   cap) before general fill.
6. Remaining passives; then route.

DFA numbers: ≥0.5 mm part-to-part (0.8 mm dense), 1.0–1.5 mm for rework
access, body ≥2.5 mm from board edge (JLCPCB), IPC-7351 courtyards touching =
designed minimum. Panelization: 5 mm rails, 1 mm fiducials, 2 mm tooling
holes.

## 2. Decoupling (numbers)

- One ~100 nF X5R/X7R per power pin, **≤1–2 mm from the pin** (each mm of thin
  trace ≈ 0.7–1 nH).
- **Vias dominate**: 0.3 mm via ≈ 0.3–0.5 nH — put cap vias directly at the
  pads, never at the end of a stub. Metric is *mounting inductance*, not
  distance; far-side-of-board through pad vias beats same-side 5 mm away.
- Order on the net: pin → cap → plane (current must cross the cap terminals).
- **Value-ladder myth**: one value per pin is fine for ≤50 MHz MCUs; parallel
  values >1 decade apart cause anti-resonance. One 1–10 µF bulk per IC/rail
  region. ALWAYS honor datasheet-special networks (VDDA, VREF+, VCAP).
- Analog rail: ferrite bead + 1 µF ‖ 10 nF into VDDA.

## 3. Buck converter cluster

- **Hot loop first**: input ceramic → HS FET → LS FET → input-cap GND is the
  di/dt loop; input ceramic is the closest part of all, same layer as IC, GND
  terminal adjacent to PGND. Loop AREA is the EMI metric.
- **SW node**: wide enough for current, minimum *area*; nothing sensitive
  under or parallel to it.
- Inductor at SW pin, **dot/start-of-winding terminal to SW** (outer windings
  self-shield at Vout potential). Never route FB under any inductor.
- **FB divider at the FB pin** (not at Vout); FB route short, away from SW.
- All power GNDs (Cin, Cout, PGND) cluster tight under the device with
  multiple vias — local cluster, not a separate ground.

## 4. Crystal

- Close to MCU, short straight symmetric tracks; load-cap grounds to a local
  clean plane connection; solid plane directly beneath; no switching signals
  under/parallel.
- Guard ring OK but **must tie to the main plane with many vias** — the
  floating/split "crystal ground island" is an outdated misreading of ST
  AN2867.

## 5. Analog partitioning

- **Never split the plane** — partition by *placement*: analog region over the
  same continuous plane, digital/switching traffic physically elsewhere so
  return currents don't flow under analog parts. (MT-031, Ott, Hartley agree.)
- AGND/DGND pins tie together at the chip, shortest path to the one plane.
- Thermistor/ADC: RC filter with the **capacitor at the ADC pin** (S/H charge
  reservoir), series R < 1 kΩ (gain error), divider pull-up from the filtered
  analog rail.

## 6. Connector / ESD edge zone

- **Order on the trace is law: connector pad → TVS → series element → IC.**
  TVS in the through-path (never a stub), <10 mm from the connector, GND
  return via on the shortest path.
- Dirty transient current is shunted in the edge zone before entering the
  interior; protected and unprotected segments never run parallel.
- USB shield (bus-powered plastic enclosure): direct GND, or 1 MΩ ‖ 4.7 nF —
  no consensus; reserve the footprint with 0 Ω default.
- CAN: transceiver adjacent to connector, ~120 Ω pair, minimal stubs; split
  termination (2×60 Ω + cap) cuts emissions; exactly two terminators, ends
  only.

## 7. Thermal / high current

- First cut: ~1 A per 10 mil (1 oz external, 10 °C rise); prefer IPC-2152
  charts; internal needs 20–30 % more.
- Thermal vias under exposed pads: 0.2–0.3 mm drill, ~1–1.2 mm pitch, 4–9 per
  QFN; paste 50–80 % windowpane.
- Anything dissipating ≳1–2 W: widest polygon the net allows + stitched equal
  polygon below.
- Motor drivers: 100 nF at each VM pin + ≥10 µF bulk per driver minimizing the
  H-bridge loop; gate traces <15 mm. TMC2209-class sense-resistor ground =
  short fat dedicated path (mΩ = current error); TMC5160-class: kelvin-route
  the differential sense pins to the resistor pads.

## 8. Routing discipline

- **Rule zero: every signal keeps an unbroken reference plane under its whole
  run.** Review return paths, not trace paths.
- 2-layer: bottom = maximally continuous ground; short perpendicular bottom
  jogs only. Below ~10 MHz a ≤0.5" ground grid is an acceptable fallback.
- **4-layer verdict: SIG–GND–GND–SIG with routed power rails.** SIG–GND–PWR–SIG
  only if bottom signals never cross power splits.
- Vias: ≤2 per critical signal (USB/CAN/clock); with GND–GND core put a
  **ground via within 0.5–1 mm of every critical-signal via** (return must
  change planes too).
- Never route over splits/slots; watch for accidental slots from connector pin
  fields and via rows — check pours after routing.
- 3W spacing: **selective** — clock/crystal/FB/analog vs switching aggressors;
  1.5–2W is fine for generic logic over a close plane.
- Diff pairs: route coupled, symmetric vias, cross unavoidable splits at one
  point together.
- High-current paths: polygons, out of the analog zone, and the RETURN path
  routed just as deliberately as the feed.

## 9. Grounding (modern verdict)

- **One continuous plane wins.** Star grounds and split analog islands are
  legacy for ≤50 MHz mixed-signal; separation comes from placement, not cuts.
- Legitimate exceptions: mains/safety creepage barriers, true galvanic
  isolation — *barriers*, crossed only by isolators.
- Stitching: λ/20 grid of the GUIDED wavelength, not free space (FR4 εr 4.4:
  ~7 mm at 1 GHz, ~8 mm at 868 MHz; the old "~15 mm covers to ~1 GHz" used free
  space and was twice too coarse); every pour fragment stitched or deleted —
  floating copper is worse than none. An RF ZONE is stitched to its vendor
  board's density and sized to the PA's harmonics, not the carrier
  (boards/<b>/rf-plan.json, `rfcheck.py`: TI CC1101-CC1190EM, 90 % of vias
  within 2.4 mm of the next).

## 10. Pre-fab review checklist (run before EVERY export)

1. Schematic↔PCB sync clean; 100 % routed; no orphan nets.
2. DRC against the fab's real numbers (JLCPCB 5/5 mil, 0.3 mm via, annular
   ≥3 mil, copper-to-edge ≥0.2 mm) — configured before layout, verified after.
3. **Return-path walk** of every clock/USB/CAN/FB net; pour check for slots
   and floating islands.
4. Decoupling audit: cap per pin, pad-adjacent vias, datasheet networks.
5. Power audit: widths vs current, thermal vias, bulk caps, polarity parts
   oriented.
6. Protection audit: TVS order on every connector line; exactly two CAN
   terminators; pulldown on every heater/fan gate.
7. Mechanical: holes vs enclosure, connector orientation, tall parts vs lid,
   courtyard overlaps = 0.
8. Silkscreen: nothing on pads, ≥25 mil text, polarity + pin-1 marks, rev.
9. Outline single closed contour; fiducials for SMT.
10. Fresh-eyes: 3D view + 1:1 print + **inspect the Gerbers, not the CAD**.

## Myth ledger — do NOT enforce

| Claimed rule | Verdict |
|---|---|
| 45° mandatory / 90° corners harmful | Myth below RF (~20 fF effect) |
| Smallest-cap-closest 3-decade ladders | Legacy; mounting inductance rules; decade spreads cause anti-resonance |
| Split AGND/DGND planes | Legacy; single plane + placement partitioning |
| Crystal on isolated ground island | Misreading of AN2867; guard ties to main plane |
| 20H power-plane pullback | No measurable benefit ≤4 layers |
| Blanket 3W spacing | Aggressor/victim pairs only |
| Star grounding on digital boards | Pre-plane era; plane + discipline wins >100 kHz |

Sources: Hartley (Altium grounding talks, Fedevel interviews), Ott *EMC
Engineering* + techtips, Bogatin critical-length (Polar), ADI MT-031/RAQ-164 /
Analog Dialogue, ST AN2867 Rev 24, TI SLVA773/SSZTAL0/SLVA959, ROHM buck
layout app note, NXP AH1014, Toshiba TVS chapters, SiLabs AN0046, STM32
AN4879, TMC5160A datasheet, IPC-2152/7351 summaries, JLCPCB assembly &
panelization docs, Signal Integrity Journal (3-cap myth, split planes), NWES
corner-myth, Altium/Sierra checklists, Sachs (embeddedrelated ADC/thermistor).

---

## Addendum 2026-08-19 — sourced placement rules (online research pass)

Verified against primary app notes (TI/NXP/ST/ADI/IPC/Jones); each rule carries
its source. These extend, and in two places refine, the sections above.

### Flow ordering — refinements
- **ESD is a RATIO, not a radius** (TI SLVA680A): place the TVS as close to
  the connector as rules allow, AND the protected IC *much farther from the
  TVS than the TVS is from the connector* ("near the middle of the PCB").
  Score `d(IC,TVS)/d(TVS,conn)` — a tight connector+TVS+IC cluster violates
  the rule even though every pairwise distance looks "good".
- **Connector→TVS corridor is a keep-out** (SLVA680A §2.2): no unprotected
  traces or third-party parts between the connector pads and the TVS — the
  ESD edge couples into anything there. Also: no via between connector and
  TVS if avoidable; TVS ground stitches with an immediately-adjacent via.
- **Per-element anchors in interface chains** (NXP AH1014/AH1021): in
  connector→ESD→choke→transceiver, ESD anchors to the CONNECTOR, the
  common-mode choke anchors to the TRANSCEIVER bus pins. CANH/CANL PCB run
  ≤10 cm, symmetric. USB order: ESD (≤~1 mm of shell) → choke → series R →
  PHY as close to the connector as possible (stub <200 mil, TI SPRAAR7A).
- **Proximity budget scales with edge rate, not protocol name**
  (TI SLLA272D): stub ≤ t_rise·v/10 — RS-485 at 500 ns tolerates ~38 ft, so
  "transceiver near connector" is a hard rule only for fast edges (USB HS)
  and a soft one for CAN (10 cm) / slow RS-485. Read the edge rate before
  spending placement freedom on it.
- **Class-level repulsion is documented, not folklore** (TI SPRAAR7A):
  switching regulators keep away from diff pairs, crystals, and PHYs — a
  pairwise keep-AWAY with no attraction counterpart. Scorers that only have
  attraction + clearance cannot express it.

### Ground/plane era — what drives placement
- **GND is a via/pour problem, not a placement problem** (ADI Porley; every
  major tool documents hiding the GND ratsnest during placement). Exclude
  GND and plane-fed rails from placement net cost; assert per-pin
  via-reachability to the pour instead. (Implemented: `classify_planes` +
  `plane_nets` in the blocks file; placescore excludes GND.)
- **Decap quality = mounting inductance, not xy distance** (LearnEMC/ADI):
  the real metrics are pad-to-via distance (<0.5 mm), via-pair spacing
  (~10 mil), and mounting face nearest the plane pair. A 5 mm cap with
  via-in-pad beats a 1 mm cap with a long trace to its via. The ≤3 mm gate
  is necessary, not sufficient.
- **Bulk caps are a separate placement class** (ADI): ceramic HF decaps "as
  close as physically possible"; electrolytic/bulk 10–100 µF get a ≤1 inch
  (25.4 mm) budget. Do not spend prime pin-adjacent space on bulk parts —
  and do not flag a bulk cap at 10 mm as a decoupling violation.
  *(placescore backlog: split the 3 mm DOMAIN gate into HF vs bulk tiers.)*

### Neatness — with its documented precedence
- Line parts up: ICs same direction, resistors in columns, polarized parts
  one way, connectors on edges (Jones, PCB Design Tutorial). Same
  orientation aids pick-and-place, AOI, and rework (IPC-CM-770E §8.1.2).
- **Precedence is explicit: "Electrical parameters should always take
  precedence over nicely lined up components" (Jones).** Alignment is a
  low-weight cost tier that must never outbid an electrical term.
  (Implemented: `pcbneat.py` only moves a part if courtyard/outline/keep-out
  stay legal — worst case is "no change".)
- **Identical repeated blocks get identical layouts** (Jones's "sore thumb"
  rule): solve one instance, replicate the geometry (the temp_ch1/2/3
  pattern). A per-instance re-solve that lands differently is a defect.
- Named anti-pattern (Jones): uniform even spreading of parts with traces
  crisscrossing everywhere — compact functional blocks with deliberate
  inter-block gaps is the documented good pattern (corroborates block-based
  placement + NS-Place margin objective over raw HPWL; no source found that
  advocates wirelength-minimal placement).

### Placement order — protection is anchor-tier
- Canonical sequence (Sierra/Altium): fixed mechanical + connectors →
  **ESD/protection at their connectors** → power entry conditioning → main
  ICs (large ICs central for thermals, ADI) → per-IC satellites → the rest.
  Protection places SECOND, with the connectors — pin connector+protection
  as one rigid edge assembly before arranging blocks, rather than letting a
  TVS ride as an interior block member.

## Addendum 2026-09-17 — owner placement corrections on Stratos 2 comms (spec §22.5)

After the first routed 3D views the owner re-seated six things by hand in four passes; HPWL went
2268 → 2132 mm and crossings 445 → 418 with 0 courtyard overlaps and 0 dsrules failures at every
pass. Each move is a rule the gates could not produce — they had scored the starting placement
PASS. Method: `pcb-placement-pipeline.md` §8.6–8.7. EasyEDA carriers: read the human placement
back with `learnplace.py`, apply with `pcbplace.py`, re-gate with placescore / servescheck /
placereview / dsrules (the overlap and row-tidy passes are being ported).

- **A bus block is a vertical SPINE up from the connector, in pin order: ESD → jumpers → split
  termination (the cap between its two resistors, on their row) → transceiver, TX/RX facing the
  MCU.** Comms CAN: U9 turned 180 because the connector is south, C12/R19 at its pins, the row
  R27 | C42 | R26 at 2.4 mm pitch (1206/0805 — the avionics slots were 0402 and had to be
  spread), each jumper directly under its own resistor, D1 nearest J1's CANH/CANL pins (x 133.7 /
  138.8), the whole spine in the lane between the SIM800C satellites and the LoRa. §6 above says
  "transceiver adjacent to connector"; the spine is what adjacent means for a pair. Memory
  `a-bus-block-is-a-spine-not-a-cluster` holds the avionics measurement (every tap inside a
  2.29 mm lane) and the failure (a datasheet connection figure read as a placement).
- **The MCU cluster keeps a clear CHANNEL under the locked boot/reset switches**, so the signals
  from the top edge come in without crossing the boot pins: 3.6 mm was the first ask, 7.6 mm the
  final. The whole cluster (U1 + 13 decaps, the regulator, crystal and flash groups, the USB
  series Rs) moved as ONE group, twice.
- **A module sits directly above the row that serves it.** The ARM chain (Q6, Q4, R6, Q5) is ONE
  row above the header's east end, 0.38 mm to its courtyard, Q5 nearest the NRESET side, and the
  LoRa it resets sits 1.3 mm over that row. The row spans 11 mm on ARM_N_INV and servescheck
  reports it FAR — the owner's choice; the report stays, it is not tuned away.
- **Test points as a 2×3 grid in free corner space, rails in descending voltage on the top row**
  (+5V, +4V0, +3V3), +1V1 / VDD_EXT / GND below, GND at the outer corner, 2.5 mm pitch. An earlier pass
  had them as a column along the east edge (pad edge 1.1 mm from the edge); a column south of the
  satellites overlapped the M3 screw-head courtyard — **the screw head is a keep-out the hole's
  own pad does not show.**
- **Power-section satellites at 0.5–0.8 mm gaps, not 0.2–0.3.** Fourteen GSM regulator and bulk
  parts moved 0.4–1.4 mm outward from U6 so a trace can pass between them. §1's 0.5 mm is a
  rework number; this one is a routing number, and a tighter gap is only a defect where the
  rat's nest crosses it (pipeline §1.3).
- **A protection block moves WITH the part it protects**: Q1/R16/D3 followed the buzzer (D3 kept
  0.56–0.86 mm to the LoRa module), and Q1 stayed on the pass where it would have touched the
  buzzer's courtyard.
