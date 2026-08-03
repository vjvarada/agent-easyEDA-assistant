# SOP — Interconnect sizing, differential pairs & high-speed rules (2–4 layer boards)

Evidence-backed rules for what interconnect discipline is REAL vs cargo cult on
3D-printer-class electronics (MCU + drivers + USB/CAN/RS-485, ≤50 MHz digital).
Every rule carries an **APPLIES WHEN** — over-constraining slow nets wastes the
routing freedom the actual hard problems (24 V current paths, kelvin sense)
need. Complements `sop-placement-routing.md` (methodology) and
`pcb-design-rules.md` (fab limits/ampacity). Sources at bottom; SLLA270 and
SPRABT8A numbers were extracted from the PDFs, not paraphrased from blogs.

Conventions: FR-4 microstrip ≈ 150 ps/in (~6 in/ns). "JLC7628" = JLCPCB
4-layer 1.6 mm JLC04161H-7628 stackup.

## 0. The one table that decides everything — edge rate → critical length

Bogatin: interconnect is *transparent* if length(in) < rise-time(ns); needs
controlled-Z + termination if length(in) > 2 × rise-time(ns). **Edge rate, not
clock frequency, is the variable.**

| Edge (10–90%) | Typical of | Transparent below | Terminate above |
|---|---|---|---|
| 20 ns | Slew-limited GPIO; CAN (≥50 ns) | 500 mm | never on-board |
| 10 ns | I2C, slow SPI, UART | 250 mm | 500 mm |
| 4 ns | USB FS min edge, typical MCU pin | 100 mm | 200 mm |
| 2 ns | Fast GPIO / 25–50 MHz SPI | 50 mm | 100 mm |
| 1 ns | High-slew outputs, RMII | 25 mm | 50 mm |
| 500 ps | USB HS | 12 mm | 25 mm — 90 Ω control genuinely required |

**Meta-verdict for this domain:** only USB HS (480 Mbps) earns true
controlled-impedance treatment. USB FS, CAN, RS-485, ≤10 MHz SPI need
*topology* discipline (stub limits, termination placement, return paths, ESD
order) but NOT impedance control or length tuning. Slowing MCU GPIO slew
(STM32 OSPEEDR low) legitimately relaxes everything — the cheapest SI fix.

## 1. Differential pairs — real vs cargo cult

| Interface | Impedance control? | Numbers |
|---|---|---|
| USB HS (480 M) | **YES, 90 Ω ±15%** | JLC7628 L1/L2-GND: **w=0.21 mm, gap=0.127 mm** (re-run jlcpcb.com/pcb-impedance-calculator for 3313/1080). Intra-pair skew ≤150 mil (TI: ≤100 mil). ≤2 vias/side, equal both members. |
| USB FS (12 M) | **NO** — cargo cult if trace <150 mm | Route as a side-by-side pair, keep <150 mm, done. Skew ≤1–5 mm is politeness, not compliance. Short stubs (<10 mm) harmless. |
| CAN / CAN-FD | **NO on-board** — the 120 Ω lives in the **cable + terminators** | PCB run is a stub: limit = ⅓ critical length; ISO 11898 @1 Mbps allows 0.3 m, so a 50 mm PCB stub is 6× under. CAN-FD 5 M: keep <100 mm, still no impedance control. CANH/CANL length matching is cosmetic (µs timing budget). |
| RS-485 | ~120 Ω *if free*, non-critical ≤1 Mbps | Same stub math as CAN. Node drop <30 cm at 10 Mbps. |

- **2-layer 1.6 mm + USB HS: don't.** 90 Ω needs ~0.9 mm traces / impractical;
  JLCPCB offers no 2-layer impedance control. Go 4-layer, or accept risk with
  coplanar GND pour + <30 mm run. USB FS on 2-layer: no action needed.
- Pair keep-away: pair-internal 3W; **5× width to any other signal** (USB HS,
  and any pair parallel >10 mm to stepper outputs / SW nodes).
- Never cross plane splits with a HS pair; if unavoidable cross perpendicular
  with a stitching via/cap within ~5 mm. For CAN/RS-485/FS it's an EMC
  nicety, not functional.

## 2. USB port topology (order is law)

**Connector → ESD array → CM choke (if any) → series/AC elements → MCU.**
ESD clamp *closer to the connector than the choke* (TI SPRABT8A, ST AN4879).

- TVS within ≤10 mm of connector pins (ideal ~1 mm), **flow-through** routing
  (pad in-line, never a T-stub). Line capacitance ≤5 pF for HS; FS tolerates
  20–50 pF.
- No stubs on D+/D− at HS — including test points and unstuffed footprints.
- CM choke: 90 Ω @100 MHz common-mode (Murata DLW21SN900 / Würth 744233900).
  **HS only, and only if EMC demands** — a CMC on FS is usually cargo cult.
- Shield (device side, pick one): (a) direct to GND (metal chassis /
  self-powered); (b) RC 330 Ω ‖ 100 nF (Microchip) or 1 MΩ ‖ 4.7 nF (Atmel);
  (c) ferrite bead. Never floating. Reserve the footprint, 0 Ω default.
- Device-side VBUS capacitance 1–10 µF max (inrush limit). Crystal: HS needs
  ±500 ppm; FS ±0.25% suffices.

## 3. CAN topology

- **120 Ω ×2 at cable ends only** (~60 Ω measured). Board that *may* be an
  end: **split termination 2×60 Ω + 4.7 nF to GND** (better EMC, SLLA270
  §4.5.2) behind a jumper/solder bridge — end-ness is installation-dependent.
- Component order (NXP/TI convention): **transceiver → CM choke (51–100 µH,
  e.g. TDK ZJYS81RS-2PL51) → split termination → TVS → connector.** Choke at
  the transceiver bus pins; termination on the cable side of the choke; ESD
  nearest the connector. SLLA271 caveat: chokes can generate overvoltage
  transients on open-circuit faults — fit for >1 m unshielded umbilicals in a
  PWM-noisy frame (toolhead cables: usually yes), skip otherwise.
- CAN TVS must be 24 V-tolerant working voltage on 24 V systems
  (PESD1CAN-class / NUP2105).
- Slope control raises stub tolerance (SN65HVD230, 10 kΩ on Rs → 160 ns
  transition → 5.3 m stub limit).

## 4. RS-485

- 120 Ω at the two cable ends; **omit entirely when electrically short**
  (one-way delay < 1/10 bit time — at 115.2 kbps that's ~100 m, so a
  terminated 1 m 2-node link is cargo cult).
- Failsafe bias: 560 Ω up on A / 560 Ω down on B (5 V, both terminators
  fitted), ONE set per bus at the master; 1.1 kΩ if single-terminated. Modern
  transceivers with internal failsafe (THVD14xx) need none — check first.

## 5. SPI / fast single-ended

- SPI has **no impedance spec** — 50 Ω routing of a 4 MHz TMC bus is cargo
  cult; a continuous GND return under SCK is not.
- **Series source termination 22–33 Ω at the driver pin** when trace exceeds
  critical length, clock ≥25–50 MHz, or overshoot/double-clocking appears. On
  printer boards it's optional — but a 22–33 Ω footprint on SCK is cheap
  insurance.
- Practical runs (2 ns edges): transparent <50 mm; termination advisable
  >100 mm; 10 MHz ≈ 500 mm / 25 MHz ≈ 200 mm / 50 MHz ≈ 100 mm max with
  source termination + solid return.

## 6. Trace & via sizing beyond ampacity

- Signal traces 6–10 mil preferred even where 3.5 mil is legal (yield/cost);
  never design at the fab floor.
- External 1 oz, 10 °C rise: **1 A→0.27 mm, 2 A→0.5 mm, 5 A→1.3 mm**
  (W(mil)≈10.5×I^1.378); internal ~2× wider.
- Neckdown into fine pitch: ≤ pad width, narrow segment <0.5 mm, flare back.
  Teardrops 1.5–2× trace width — mainly for <8 mil traces and drilled pads.
  No acute-angle junctions (acid traps).
- **Via ampacity: 0.3 mm drill ≈ 1 A planning number** (10 °C rise). 10 A ⇒
  10–13× 0.3 mm or 5–7× 0.5 mm, symmetric array, derate ~25% when packed.
  Power-net layer transitions: minimum 2 vias, always.

## 7. PDN reality check

- Target impedance Zt = (Vrail × 5%) / (0.5 × Imax): a 3.3 V/0.5 A MCU rail
  needs 660 mΩ — trivially met. **Printer boards do not need PDN sculpting;
  don't add 12-value cap ladders** (see myth ledger in
  sop-placement-routing.md).
- Per rail: 100 nF X7R per VDD pin (≤2 mm, via straight to plane) + 1–10 µF
  per IC + 10–47 µF bulk per regulator. Mind DC-bias derating (0402 100 nF
  @3.3 V loses 30–40%).
- Stepper drivers: **≥100 µF low-ESR bulk per driver at VM** + 100 nF ceramic.
- >2–3 A or any VM rail → polygon pour. **Star routing of high-current VM is
  harmful** (adds L) — one solid pour + local bulk per driver; star/kelvin is
  for *sense and analog*, not power.

## 8. ADC front-ends & shunts

- STM32 (AN2834): source impedance ≤10 kΩ with a long sample time (max
  cycles allows ~50 kΩ; min cycles only 100s of Ω). RP2040: source well below
  100 kΩ safe; its ENOB quirks are silicon, not layout. The 4.7 kΩ thermistor
  pull-up qualifies on both.
- **RC at the ADC pin**: 100 Ω–1 kΩ + 100 nF (cap ≥1000× sample cap = charge
  reservoir); cap ground to quiet analog ground, single-point tie.
- **Shunts: kelvin always.** 4-terminal part when <5 mΩ; 2-terminal: sense
  traces leave from *inside* pad edges, tight diff pair, zero shared segment
  with the power path. Multiple shunts into one amp/mux: series R ≥100×
  Rshunt in sense lines to kill circulating loops.

## 9. Voltage clearance (functional, not safety)

- Net-class rules: **24 V nets ≥0.3 mm to signals; 48 V ≥0.6 mm**
  (IPC-2221 external uncoated: 31–100 V → 0.6 mm; internal 0.05–0.1 mm).
- Mains/SSR: ≥3–4 mm creepage + isolation slot via net-class clearance
  (EasyEDA Pro has no creepage DRC) — repo hard rule.

Sources: TI SLLA270/SLLA271/SLLA272/SSZTAK0/SDAA115/SPRABT8A · Intel HS USB
PDG · ST AN4879/AN2834 · Nexperia AN10753 · Microchip AN1876 · ON AND8169 ·
Renesas AN1986 · CiA 601 · Bogatin rules of thumb (EDN) + Polar critical
length · Bogatin/Sandler/Smith PDN target-impedance paper · JLCPCB impedance
calculator/stackups · Sierra IPC-2152 + via calculator · IPC-2221 clearance
table · TMC2209 + RP2040 datasheets · Practical EE SPI · Altium SPI-impedance ·
Würth WE-CNSW.
