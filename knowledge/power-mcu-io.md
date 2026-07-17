# Power, MCU Support, Protection & I/O — 3D-Printer Control Boards

Reference circuits with verified part numbers from shipping boards (BTT Octopus/SKR, Duet 3) and IC datasheets.

## 0. System voltage

- **12 V** legacy (high bed current); **24 V** mainstream (halves heater current, standard for TMC);
  **48 V (≤60 V)** high-speed CoreXY — **motor rail only**, via TMC5160-class drivers, with a **separate 24 V
  input** for logic/heaters (see BTT Octopus Pro, Fysetc Spider). ([Voron 48V](https://makerme.blog/posts/voron-on-48v/))

## 1. Input / power entry

**Reverse-polarity protection (P-FET, most common):** P-channel FET in series with +rail, source to input,
gate to GND through a resistor. Correct polarity → VGS negative → ON with only I²·R_DS(on) loss.
- Gate resistor 10 kΩ (100–330 Ω only for fast fault turn-off).
- **Gate-source Zener MANDATORY at 24 V/48 V** — standard VGS(max) is ±20 V but VGS reaches −24/−48 V and
  destroys the gate. Clamp with e.g. **BZT52C15** (15 V) gate-to-source, 10 k in series.
- FET: V_DS ≥ 1.5× rail; 24 V (need ≥40 V) e.g. Vishay **SUP90P06-09L** (60 V, ~9 mΩ). 12 A at 9 mΩ ≈ 1.3 W.
- **Modern low-loss:** ideal-diode controller + N-FET (~20 mV drop) — **TI LM74700-Q1** (3.2–65 V) for 24/48 V,
  **LM5050-1** (±100 V) for HV motor rails. ([P-FET RPP](https://components101.com/articles/design-guide-pmos-mosfet-for-reverse-voltage-polarity-protection))

**Input TVS:** unidirectional, input-to-GND after fuse before bulk cap. **Littelfuse SMBJ** (600 W) /
**SMCJ** (1500 W). V_RWM ≥ max operating V, V_CL < downstream abs-max. 24 V rail → **SMBJ30A/33A** (not
SMBJ24A — its standoff sits at the rail); 48 V → SMBJ58A. ([SMBJ DS](https://www.littelfuse.com/products/tvs-diodes/surface-mount/smbj))

**Bulk input cap:** 10–22 µF per amp; typical **470–1000 µF low-ESR aluminum** (≥1.5× rail: 35 V for 24 V,
63 V for 48 V) + 10–22 µF X7R ceramic. **Avoid tantalum at input (fails short).**

**Fusing:** blade fuses preferred over PTC on high-current. RAMPS reference: 11 A (bed) + 5 A (logic/motors).
`I_fuse ≈ 1.25–1.5× steady load`; fuse the bed separately.

## 2. DC-DC rails (24 V → 5 V → 3.3 V)

| Buck IC | V_in | I_out | f_sw | Notes |
|---|---|---|---|---|
| MP1584EN | 4.5–28 V | 3 A | 1.5 MHz | "mini-360", non-sync; **28 V max is close to 24 V peaks — TVS-clamp <28 V** |
| MP2315 | 4.5–24 V | 3 A | 0.5–2 MHz | synchronous ~95%, tiny 1–4.7 µH |
| TPS5450 | 5.5–36 V | **5 A** | 500 kHz | 36 V headroom + 5 A → best for a board feeding an SBC |
| LM2596 | 4.5–40 V | 3 A | 150 kHz | legacy, bulky 33 µH — avoid new designs |

For 48 V-derived logic use a HV buck (TPS54160 60 V, LM5164 100 V) — **never feed 48 V into MP1584.**
Inductor: `L = Vout·(Vin−Vout)/(Vin·f_sw·ΔI_L)`, ΔI_L ≈ 0.3·I_out (MP1584 5 V/3 A → 10 µH ≥3 A sat).
Cin 10 µF/35 V X7R + 100 nF at IC; Cout 22 µF ceramic.

**5 V → 3.3 V LDO:** AMS1117-3.3 works but **dropout ~1.1 V and heats badly** — better: **AP2112K-3.3**
(600 mA LDO), **XC6206** (~0.2 V dropout, 200 mA). **High-current 3.3 V → use a second buck, not an LDO.**

**Current budget (24 V board):** 5 V @ 3–5 A (a Raspberry Pi/CM4 fed from the board dominates → use TPS5450-class),
3.3 V @ ~0.5–1 A (MCU 0.1–0.2 A, TMC logic ~0.05 A each).

## 3. Heater / bed / fan MOSFET drivers

All **low-side N-channel**. Verified parts on **BTT Octopus V1.1**: bed = **Infineon IPD036N04L** (40 V, 90 A,
logic-level R_DS(on) 4.9 mΩ@4.5 V, Q_g 59 nC); hotend = **HY1904C2** (40 V, 65 A); fan = **LC3400A** (SOT-23).
Classic through-hole: **IRLB8743** (30 V logic-level, ~3.2 mΩ — best general), **IRLZ44N**, **IRF3708**.
**DO NOT use IRFZ44N — not logic-level** (stays linear at 3.3/5 V gate, overheats). ([Tom's 3D](https://toms3d.org/2016/01/11/guide-properly-picking-and-using-mosfets/))

**Gate network:** series gate R ~22–100 Ω (tames ringing); **10 kΩ gate-source pulldown** (holds OFF during
MCU reset — critical so heaters don't glitch on). Check R_DS(on) **at 3.3/4.5 V**, not 10 V.
**High-freq fan PWM (20–25 kHz):** MCU pin can't slew the gate C_iss fast → add a gate-driver/BJT buffer, or
keep fan PWM low-freq. **Freewheeling Schottky** across inductive fan loads (SS34 40 V/3 A).
**Bed:** up to ~15 A → large pour + thermal via array under the tab; offload >15 A to an external MOSFET module.
**AC bed via SSR** (e.g. Crydom D2425): switch Live through SSR; **SSRs fail closed → a bonded thermal fuse
(~200 °C) in series with the heater + a safety relay are mandatory.** ([RepRap bed MOSFET](https://reprap.org/wiki/Heated_Bed_MOSFET_Power_Expansion_Module))

## 4. MCU support circuits

**STM32F103** (72 MHz, SKR): 100 nF per VDD pin + 4.7–10 µF bulk; VDDA via **ferrite + 1 µF∥10 nF**; NRST 100 nF;
BOOT0 10 k pulldown (+ jumper to VDD for DFU), BOOT1→GND; **HSE 8 MHz + ~22 pF caps**; **USB needs external
1.5 kΩ D+ pull-up to 3.3 V** (F103 has none).
**STM32F407/F429** (168/180 MHz, Octopus/Spider): **VCAP 2.2 µF (ESR<2 Ω) per pin** — core won't run without it;
VDDA ferrite + 100 nF + 1 µF; HSE 8 (or 25) MHz; **USB has embedded pull-up (no external 1.5 k).**
**STM32H723** (550 MHz, Manta M8P): VCAP 2.2 µF (ESR<100 mΩ) or internal SMPS (2.2 µH + 220 pF + 10 µF);
**HSE 25 MHz**; embedded USB pull-up; Klipper build @ 0x08020000 (128 KiB bootloader).
**RP2040** (SKR Pico): 3V3 = external LDO (RPi Pico uses NCP1117; low-power AP2112K/XC6206); core 1.1 V internal
LDO (1 µF on VREG_VIN/VOUT); **0.1 µF per IOVDD/DVDD pin**; ADC_AVDD via ferrite + cap; **crystal 12 MHz** (USB PLL);
flash = **Winbond W25Q** (bootrom-optimized); **USB 27 Ω series on D+/D−**; every cap loops to the **center GND pad** via vias under it.

**USB ESD:** **USBLC6-2SC6** at the connector. **Pull-up:** 1.5 kΩ→3.3 V on D+ only for MCUs without embedded
pull-up (F103 yes; F4/F7/H7 no — ST AN4879). **Crystal caps:** `C1=C2 = 2·(C_L − C_stray)`, C_stray ≈ 3–5 pF
(C_L 18 pF → ~22 pF; C_L 10 pF → ~15 pF).

## 5. Sensor / I/O front-ends

- **Thermistor:** 100 kΩ NTC (β3950) + **4.7 kΩ pull-up** to Vref (3.3 V STM32/RP2040; 5 V AVR), NTC to GND.
  `R_ntc = R_pull·ADC/(ADC_full − ADC)` (Marlin sensor "11", R_pull = 4700). RC filter: series R + **10–100 nF**
  to GND (τ ≪ ADC sample interval). 100 kΩ chosen for negligible self-heating. ([RepRap Thermistor](https://reprap.org/wiki/Thermistor))
- **Endstops:** 4.7–10 kΩ pull-up (internal ~40 k ok); **1 kΩ series + 100 nF** debounce, or 100 nF across the
  switch (Marlin recommends). Opto endstops need 5 V.
- **Inductive probe (NPN, 6–36 V):** open-collector swings to its supply → **must level-shift to 3.3 V**
  (divider or opto). Never feed raw 12/24 V into a 3.3 V pin.
- **BLTouch:** 5 V servo signal + open-drain sensor output (needs pull-up). 3.3 V-logic boards (V1/V2): cut the
  5 V trace **or add 240 Ω between Probe GND and Probe IN**; V3.0+ auto-detects. ([Klipper BLTouch](https://www.klipper3d.org/BLTouch.html))
- **Filament runout:** treat like an endstop.

## 6. Grounding & decoupling

1. **Separate ground domains** — high-current return (bed/hotend/motors/fans) as its own region, joined to
   logic/analog GND at a **single star point near power input**. Heater/motor pulse current through MCU GND corrupts ADC.
2. **Dedicated analog ground (VSSA)** for thermistor/ADC, isolated via ferrite + 1 µF/100 nF.
3. **100 nF per power pin at the pin** + 4.7–10 µF bulk; RP2040 caps loop to center pad via vias.
4. **Small switching loops** (buck hot-loop, heater FET drain) on a solid ground plane.
5. **Star power distribution** — bed and 5 V-SBC feed get their own returns to the star point.

## Open-source schematics to mine for exact values
[BTT Octopus V1.1](https://github.com/bigtreetech/BIGTREETECH-OCTOPUS-V1.0) (`Hardware/…SCH.pdf`) ·
[Octopus Pro (24/48 V)](https://github.com/bigtreetech/BIGTREETECH-OCTOPUS-Pro) ·
[SKR Pro V1.2](https://github.com/bigtreetech/BIGTREETECH-SKR-PRO-V1.1) ·
[Manta M8P](https://deepwiki.com/bigtreetech/Manta-M8P) ·
[Duet 3 6HC](https://github.com/Duet3D/Duet3-Mainboard-6HC) ·
[RAMPS 1.4](https://reprap.org/wiki/RAMPS_1.4) (fusing/MOSFET conventions).
