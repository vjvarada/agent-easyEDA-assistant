# Fracktal Works — house PCB rules

**What this is:** the company's own manufacturing-robustness standard, as
recorded by the sibling toolkit [Bhushanv2695/EDA-Agent](https://github.com/Bhushanv2695/EDA-Agent)
(`rules/House/Fracktal/PCB_Rules.md`), derived from **SMCMS-B1 R10 (Raptor+
baseboard)** and applied to Falke V1. DRC sources: LionCircuits Eagle DRU
(Raptor+) and JLCPCB (Falke V1).

**Status: ADOPTED AS THE HOUSE DEFAULT, NOT INDEPENDENTLY VERIFIED HERE.**
Numbers below are transcribed from that repo, not measured from a board by this
agent. They are house *policy* (deliberately conservative), so they do not need
physical verification the way an API behaviour does — but see § Conflicts before
enforcing any of them as a gate.

Precedence: fab limits (`pcb-design-rules.md`) are physics and always bind;
these house rules sit **above** the fab minimum and below a board-specific
`boards/<board>/` rule. A board may go tighter than house with a recorded
reason; it may never go below the fab limit.

---

## Standard stackup (6-layer)

| # | Layer | Role |
|---|---|---|
| 1 | TOP | signal + components |
| 2 | L2GND | ground plane |
| 3 | L3IN1 | internal signal |
| 4 | L4IN2 | internal signal |
| 5 | L5GND1 | ground plane |
| 6 | BOTTOM | signal + components |

Board 1.6 mm; outer copper 1 oz (35 µm); inner 0.5 oz (JLCPCB multilayer
default). Signal-carrying outer layers are sandwiched by two ground planes —
keep L2 continuous under every high-speed trace on L1.

## Trace / clearance / via defaults

| Parameter | House | JLCPCB min | Headroom |
|---|---|---|---|
| Signal / GND / 24 V trace | **24 mil (0.61 mm)** | 3.5 mil | 6.8x |
| Test-point stubs | 16 mil (0.41 mm) | — | — |
| Heater H+/H− | **100 mil (2.54 mm) + 3 parallel vias** | — | — |
| Clearance (wire–wire, wire–pad) | **8 mil (0.20 mm)** | 3.5 mil | 2.2x |
| Copper → board edge | **30 mil (0.76 mm)** | 0.30 mm | 2.5x |
| Thermal isolation gap | 10 mil (0.25 mm) | — | — |
| Via drill / OD | **0.20 / 0.40 mm** | 0.15 mm | 1.3x |
| Min drill (any) | **0.35 mm** (LionCircuits DRU) | 0.15 mm | 2.3x |
| Annular ring | 25% of drill, min 10 mil, max 20 mil | — | — |
| Soldermask expansion / min bridge | 4 mil (0.10 mm) | — | — |

Via aspect ratio at 1.6 mm / 0.20 mm drill = 8.0:1, inside JLCPCB's 10:1.

**APPLIES WHEN — the 24 mil default.** 24 mil is a *baseboard* default: a
6-layer SoM carrier with room to spare, chosen for rework accessibility and
manufacturing margin. It is not reachable on fine-pitch escape routing (0.5 mm
BGA/QFN breakout, 0402 fields) and must not be enforced blanket-style there —
that is the over-constraint failure mode `sop-placement-routing.md` warns about.
Use it as the **default net-class width**, and let escape/fanout segments drop to
the board's fine-pitch class with the fab minimum as the floor. Record the
exception in the board's net-class table rather than silently widening the rule.

## Signal integrity (house)

- MIPI CSI pairs: intra-pair length matched, ±0.1 mm skew budget.
- PCIe pairs: intra-pair length matched.
- USB 3.x pairs: length matched, 90 Ω differential (JLCPCB 6-layer stackup).
- Decoupling on L1/L6 as close as possible to the IC power pin, **dedicated via
  per cap** — consistent with `sop-placement-routing.md`'s mounting-inductance
  numbers; the SOP has the quantitative version, use it.

## Process discipline

- **Run DRC to completion with zero violations before releasing Gerbers.** On
  the Raptor+ R10 tape-out (Aug 2023) DRC status was "out of date" at release —
  that is the defect this rule exists to prevent.

## Reference: Raptor+ SMCMS-B1 R10 drill table

Kept as a realistic order-of-magnitude for a 6-layer carrier: ~570 components,
~1,937 plated holes, 10 NPTH. T01 = 0.200 mm x 1,807 (signal vias) dominates;
T07 = 1.02 mm x 18 (connector PTH); T09–T13 = 2.3–4.2 mm x 11 (mounting).

---

## Conflicts with this repo's existing knowledge — resolve before enforcing

1. **"GND polygon fills: keep orphans; do not remove."** This contradicts
   `pcb-layout-methodology.md` §pour-hygiene and `sop-placement-routing.md` §9,
   which require every pour fragment to be either stitched to its net (≥1 via)
   or deleted, because floating copper is worse than none. The house line most
   likely encodes the Eagle DRU's *Orphans: On* setting from the Raptor+ flow.
   **Do not adopt it as a pour rule here.** Keep the stitch-or-delete gate
   *(2026-11-28: no such gate exists yet for GND pours — `pourlint` is unbuilt,
   `planecheck` covers power nets only, `stitchvias.py` has never run — so the
   house practice is currently unopposed; `knowledge/sota-gap-analysis-2026-11.md`
   §6 H1, backlog §8)*;
   if a Fracktal board genuinely needs orphans kept, that is a per-board
   exception with a recorded reason, not a house default.
2. **24 mil as a universal signal width** — scoped above; enforce as a default,
   never as a floor on escape routing.
3. **Min drill 0.35 mm (LionCircuits) vs via drill 0.20 mm (house)** are two
   different fabs' limits sitting in one table. 0.20 mm vias are JLCPCB-legal;
   0.35 mm is the LionCircuits floor. **Which one binds is set by the board's
   chosen fab** — state the fab in the board spec and take that fab's floor.

## Board-type constraint sets we do NOT have

The sibling toolkit also carries per-SoM quick references —
**Jetson Orin, Raspberry Pi CM4, Qualcomm RB3 Gen2** — covering mechanical
keep-outs, power rails, signal levels, impedance targets, AC coupling, mandatory
control signals and power sequencing, with a UUID→board-type lookup table. This
repo's pre-loaded depth is 3D-printer control electronics and the Stratos-2
avionics stack; it has **no SoM carrier-board knowledge**. If a carrier board
comes up, read those files rather than deriving the constraints again.
