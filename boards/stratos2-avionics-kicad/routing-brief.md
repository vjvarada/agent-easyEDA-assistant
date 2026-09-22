# Stratos-2 Avionics rev B — routing brief

Everything that must be true before the built-in EasyEDA autorouter runs, and
what to check after. Numbers here were **measured on this board** on 2026-08-22,
not taken from a style guide. Machine-readable source of truth is
`netclasses.json`; apply it with:

```bash
python .claude/scripts/netrules.py --board stratos2-avionics --install --apply
python .claude/scripts/netrules.py --board stratos2-avionics --verify
```

---

## 1. The controlling measurement: pad-entry ceiling

For every pad, the widest trace that can enter it is

```
ceiling = 2 × (distance from pad centre to nearest foreign pad − track-pad clearance)
```

with track-pad = 6.0 mil from this board's DRC matrix. A net's ceiling is the
minimum over its pads. **It is a function of PITCH, not pad size:**

| Part class | Pitch | Pad | Ceiling |
|---|---|---|---|
| U1 RP2350 QFN-60 | 0.40 mm | 7.9 mil | **11.60 mil** |
| U2/U3 LGA-16, U7/U9 | 0.50 mm | 9.8 mil | ~17.6 mil |
| 0402/0603, TH, connectors | — | ≥19.7 mil | ≥24 mil |

Distribution across 89 nets: **44 nets ≤12 mil**, 4 at 12–16, 6 at 16–24,
35 at ≥24.

Consequence worth remembering: **12 mil cannot enter the RP2350's pads** — it
misses by 0.2 mil. That is why signals touching U1 are 10 mil and not 12, and it
is geometry, not preference.

Per-net ceilings are stored in `netclasses.json → net_entry_ceiling_mil`.

## 2. Width tiers

Assigned **per net** from its own ceiling, never per class — +5V and +3V3 are
both `pwr-main` but measure 34.46 and 11.56 mil, so a class-level width drags
the loose net down to the tight one's limit.

| Tier | min | default | max | Nets | Why |
|---|---|---|---|---|---|
| `sig10` | 8 | **10** | 30 | 36 | signals touching U1 — 10 mil is the widest that clears |
| `sig12` | 8 | **12** | 30 | 33 | signals clear of fine pitch — wider is free |
| `pwr16` | 8 | **16** | 60 | 6 | sub-rails ≤100 mA (1.24 A capacity, ≥12× margin) |
| `pwr20` | 8 | **20** | 60 | 2 | +3V3, +1V1 — **requires the neck at U1** |
| `pwr24` | 12 | **24** | 80 | 3 | +5V, VBUS_USB, BENCH_3V3 — no neck needed anywhere |

Ampacity never binds on this board: 1.0 A total, and 12 mil already carries
1.01 A at 10 °C rise on 1 oz outer copper. The wide tiers buy IR-drop margin and
robustness, not capacity.

**`min < default` is the neck-down mechanism.** It makes a narrowed pad entry
DRC-legal so a fat trunk can taper into a fine-pitch pin. It does **not** make
the router taper — the router lays one width per net. See §6.

## 3. Layer policy — all four layers route (USER DECISION 2026-08-23)

```
L1 Top     signals, intent routes, stitched GND pour
L2 Inner1  mixed: signals + GND pour
L3 Inner2  mixed: signals + GND pour
L4 Bottom  signal overflow, power trunks, stitched GND pour
```

`layers:[1,2,15,16]` in the router config record is **correct and intended.**
`ignoreNets:[]` likewise: route everything, exclude nothing. Both are the user's
2026-08-23 decision, recorded with its reasoning in `netclasses.json`
→ `autorouter._doc` and `hand_route_first._doc`, which are the authority here.

Two consequences follow and are **ACCEPTED, not defects**:

- A Top/Bottom trace crossing an inner-layer trace has no solid return directly
  beneath it there, so return current detours around the slot. A real but modest
  penalty at this board's edge rates.
- GND continuity in the inner layers is **fragmented by routing**, which makes
  the post-route stitching-via pass and the orphan-island audit **more**
  important than on a solid-plane board, not less.

> ### Superseded — do not re-apply
>
> This section previously mandated SIG-GND-GND-SIG with Inner1/Inner2 as solid
> GND, "sacred, never routed", and told the reader to force `layers:[1,2]`. That
> was true until 2026-08-23 and is now **wrong**. It stayed here after the
> decision changed, and on 2026-08-25 it did exactly what a stale directive does:
> it was read as current and the live config was reported to the user as a defect
> needing correction — reverting their decision. A compiled directive does not
> merely forget an override, it reverts it. Change the artifact *and* the
> rationale, or the next reader undoes the decision again.
>
> The historical evidence, kept because it is still the argument *for* the old
> policy should the trade ever be revisited: in the unrestricted 2026-08-22 run
> Top carried 58,167 mil and Bottom only 14,360 — Bottom was 80 % empty while the
> router spread into the planes simply because they were offered, and **0 nets
> existed only on an inner layer**. Every excursion was a detour, not a necessity.
> The countervailing concern is that a MAX-M10S working near −130 dBm shares this
> board with a ~133 MHz QSPI flash, and plane integrity is the primary defence
> against desensitising your own receiver. The user weighed both and chose
> completion; the mitigation is the stitching/island pass above.

## 4. Hand-route first, then autoroute the remainder

**The workflow, USER DIRECTIVE 2026-08-25** — this supersedes the 2026-08-23
"route everything with the autorouter" position, which is retired, not paused:

```
1. Hand-route every net in `hand_route_first`   (29 nets)
2. LOCK each one as it is finished
3. routecheck.py / plancheck.py — prove them clean
4. netrules.py --install --apply                 (writes them into ignoreNets
                                                  AND takes the CHECKPOINT)
5. Verify the checkpoint against the live document
6. Auto Route, Existing tracks = Keep            (60 remaining nets)
7. Post-route checks (§9)
```

### Steps 4–5: the checkpoint is mandatory

Autoroute can rip up or delete every hand-routed net in one run, and the
dialog's `Existing tracks = Keep` is a single checkbox between you and losing
all of it. So `netrules.py --install` takes the restore point itself and
**exits rather than patching the ruleset if the preview server is down** — a
ruleset installed with no checkpoint is an autoroute you cannot undo.

**Settle the board first, then verify the checkpoint rather than trusting the
returned id.** Poll the document hash until it stops moving, take the
checkpoint, then diff its LINE/VIA/COMPONENT records against the live document.
A checkpoint taken mid-edit captures a board that no longer exists — three
taken on 2026-08-25 each caught a different state because routing was still in
progress.

```bash
# restore
curl -s -X POST http://localhost:3737/api/checkpoint/restore \
  -H "Content-Type: application/json" -d '{"id":"<id>"}'
```

### Why a width tier is not enough

A tier says how **wide** a net is. It cannot say what **shape** it must be, and
for these 29 nets the shape *is* the requirement — loop area, impedance, stray
capacitance, which node feeds which. No per-net rule can express *"feed
`VREG_FB` from the output of `COUT` and never route it under `LX`"*. Encoding
intent in tiers alone means hoping the router happens to agree.

### The failure mode to accept

A net in `hand_route_first` that has **not been drawn yet** is skipped by the
router and stays unrouted. That is intended — a silent omission you can see in
the DRC report beats a wrong shape that passes every gate. **Check the list
against the board before every run.**

### Locking

`isKeep:1` in the document is necessary but not sufficient — the Auto Route
dialog stamps its own state over that record on every run, so **Existing tracks
= Keep** must be set in the dialog itself. The 9 BENCH_3V3 thermal vias under
U14 were destroyed by an `isKeep:0` run on 2026-08-23. A via's lock is
`create()`'s 9th argument, not a `modify()` — locking one means delete and
recreate.

### The 29 nets

Full per-net reasoning lives in `netclasses.json` → `hand_route_first.nets`,
which is the machine-readable authority; this is the index.

| Net(s) | Why it cannot be autorouted |
|---|---|
| `GNSS_RF`, `GNSS_ANT` | 1.575 GHz, 50 Ω microstrip. **Width IS the impedance** (`rf50` pins min=def=max=14 mil) — never widen "for safety". Ground keep-out at the feed, stitch both flanks, 45° miters or curves. 7.24 mm total chain. |
| `GNSS_VBIAS`, `GNSS_VCC_RF` | Bias-T. `L_B1`→`L_B2` must stay **in series in order** with the RF tap between `L_B2` and the u.FL; reorder the topology and the bias path becomes an RF path. |
| `VREG_LX` | Buck switch node. The metric is **loop area, not length** — a length-minimising router makes it worse. Zero vias. Plus the copper cutout under the inductor. |
| `+1V1` | Carries `U1.50` = `VREG_FB`. Datasheet: feed from `COUT`'s output, never route under `LX`. **A pin's role is not its net** — the router sees an ordinary rail. |
| `VREG_AVDD` | Filtered analog supply for the ADC. `CFILT` needs its **own** GND path, not shared with the `CIN`/`COUT` high-current return. |
| `XIN`, `XOUT`, `XTAL_X2` | Crystal — stray capacitance, not bends (§5). Zero vias, one layer. A previous run put `XTAL_X2` through Inner1. |
| `VEXC_SNS`, `TEMP1/2/3_SNS` | Ratiometric sensing. The sense line must sense **at** the excitation node and share no segment with the excitation current, or its own IR drop reads as temperature. A length-optimising router merges exactly this. |
| `CAN_TERM_MID` | Split termination must be a proper **tee** at the electrical midpoint. Connectivity can be satisfied while the topology is destroyed. |
| `CANH`, `CANL` | Diff pair DP4. PCB run is a stub (120 Ω is in the cable) — under ⅓ critical length. **Ripped up south of U11 on 2026-08-26 — see §4b.** |
| `CAN_T1`, `CAN_T2` | The 1.34 mm link from each solder jumper to the terminator resistor it selects. Short, but it IS the termination stub: every mm is added to the tap. Straight down the column, one layer, no vias. |
| `USB_DP/DM`, `_R`, `_J` | Diff pairs DP1–DP3. Full Speed: topology discipline, not impedance. ESD flow-through, never a T-stub. `_R` is the 14.4 mm haul that matters. |
| `QSPI_SCLK`, `SD0`–`SD3`, `SS` | 133 MHz flash beside a MAX-M10S at −130 dBm; harmonics reach GPS L1. Every layer-change via needs a GND stitch within 0.5–1 mm. |

### §4b. Outstanding: the CAN termination re-route (2026-08-26)

The terminator became **jumper-selected** — `R_T1`/`R_T2`/`C_T` are now
POPULATED, and two normally-open solder jumpers (`JP_T1`, `JP_T2`,
`SparkFun-Retired_SOLDERJUMPER_NO`, fp `SJ_2S-NO`) sit in series between the bus
and each resistor. Closing termination is now an iron, not a rework station.

**Why copper had to go, and it is not symmetric between the two nets.** On CANH,
`R_T1.1` was a **through node** — the bus ran U11 → R_T1 → D1 → J1 straight
through the resistor pad. Taking the resistor out of `CANH` therefore broke the
bus itself, so everything south of R_T1 went. On CANL, `R_T2.1` was a genuine
**stub** off a junction at (0.559, −20.574), so only the stub and D1's approach
went. 22 traces and 2 vias total; the U11 feeds and the intra-J1 bond runs were
kept because nothing about them changed.

`D1` moved from y = −23.774 to **−27.0**. Its ESD job anchors to the CONNECTOR,
not the transceiver (`sop-placement-routing:interface-chain-anchors`,
`:esd-ratio`): at 9.38 mm from J1 against 10.0 mm from U11 the ratio was
**1.07**, and the rule wants d(IC,TVS)/d(TVS,conn) ≫ 1. It is now **2.6**, and
the move also freed the band the jumpers needed.

What still has to be routed (nothing here is autoroutable — it is DP4 plus a
termination tap):

| From | To | Note |
|---|---|---|
| CANH feed end (5.639, −20.269) | `JP_T1.2` (4.674, −22.650) | the U11 feed was kept and stops here |
| `JP_T1.1` (4.674, −21.750) | `R_T1.1` (4.674, −20.413) | 1.337 mm, straight, same column |
| CANH | `D1.1` (1.895, −28.0) → `J1.21` | D1 moved; the old inner-layer detour is gone |
| CANL feed end (0.559, −20.574) | `JP_T2.2` (1.706, −22.650) | |
| `JP_T2.1` (1.706, −21.750) | `R_T2.1` (1.706, −20.438) | 1.337 mm, straight, same column |
| CANL | `D1.2` (3.795, −28.0) → `J1.22` | |

Order on the trace is law (`sop-placement-routing:tvs-order-law`): **J1 → D1 →
U11 is the through-path**, and the termination taps off it. D1 must not become a
T-stub hanging off a run that goes elsewhere first.

The jumper-to-resistor gap is **0.57 mm** copper-to-copper, deliberately wider
than `trace_min` (0.507 mm), so a trace can still pass between a resistor and
its jumper if the escape needs it.

**Not in the list, and deliberately so:**

| Net | Why the router can have it |
|---|---|
| `GND` | Carried by the four pours, not by traces. The tier only sizes last-mile stubs the pour cannot reach. |
| `+3V3` | 44 pads. `pwr20` gives it 20 mil with an 8 mil neck the router applies itself at the QFN (verified: 8 / 17.7 / 19.1 / 20 mil on one net). Hand-routing 44 pads buys nothing a tier does not already give. |
| `SWCLK`, `SWDIO` | Single-pad dead nets — SWD removed by design. They report unrouted every run; that noise is **not** suppressed, because training the eye to ignore it hides real omissions. |
| everything else (57 nets) | Ordinary signals at 8 mil. Nothing about their shape is load-bearing. |

## 5. Crystal — what actually matters

**Curves are not the issue.** At 12 MHz the wavelength in FR4 is ~14 m and the
longest crystal trace is 10.5 mm — λ/1400. There is no transmission line, so
there is nothing to reflect. The "90° corners cause reflections" belief is a
myth: a right-angle bend is a small *capacitive* discontinuity that becomes
measurable only at tens-of-picoseconds edges. The real historical reason for
avoiding sharp corners was **acid traps** in etching, a manufacturing concern
with acute angles.

What does matter is **stray capacitance**, because it shifts frequency and eats
startup margin:

1. Shortest possible XIN/XOUT.
2. **Zero vias** — a via adds ~0.3–0.5 pF plus a stub.
3. One layer, no layer hopping.
4. Load caps tight to the crystal, short return to the MCU ground pin.
5. Ground guard ring around the crystal, stitched to the plane.
6. Keep-out on the layer beneath — no signals under the crystal.

Current state (all three defects to fix on the re-route):

| Net | Now | Problem |
|---|---|---|
| XIN | 10.50 mm, 11 segments, Top + **via to Bottom** | too long, has a via, hops layer |
| XOUT | 4.04 mm, 4 segments, all Top | **already good** |
| XTAL_X2 | 6.51 mm, 10 segments, Top + **Inner1** | routes through the ground plane |

Crystal sits 7.5 mm from VREG_LX with a plane between — acceptable separation.

## 6. Differential pairs — declare every segment

A series element (ESD array, series R, CM choke) **splits a pair into separate
nets**, and a pair declaration binds *net names*. One declaration therefore
covers only one segment of the chain.

USB here is three segments per side:

```
USB-C ─[ESD]─ USB_DP_J ─[?]─ USB_DP_R ─── 29 mm ─── [series R] ─ USB_DP ─ MCU
               5–7 mm                                             6–9 mm
```

Declared: `USB_J`, `USB_R`, `USB`, `CAN`. **`USB_R` is the one that matters** —
the 29 mm haul. Declaring only `USB_DP/USB_DM` pairs the short MCU stub and lets
the long run free-run, which is what happened on the first pass.

Neither USB nor CAN needs impedance control: USB here is **Full Speed** (12 Mbps,
4 ns edges, transparent below 100 mm) and CAN is 1 Mbps with the 120 Ω in the
cable. Pairing is topology discipline only. Measured total USB path skew is
2.18 mm — irrelevant at FS, where tolerance is centimetres.

### The declarations must be OFF for the autoroute — superseded 2026-08-23, re-confirmed 2026-08-25

**`diff_pairs` is empty by decision and the live board must carry zero pair
declarations whenever the built-in router runs.** The section above is the
*schematic-intent* view — which segments would pair up if pairing mattered. It
does not survive contact with the router, twice over:

- **2026-08-23** — declared pairs produced *every* rule violation on the board:
  USB_DP/USB_DM routed at 7.09 mil against their bound 8 mil floor (176 segments),
  and CANL crossed J1 pad 20 (GND) at 0 mil on Inner1 — a short as fabricated,
  11 DRC errors. The other 81 nets, with no pair declared, had zero violations.
- **2026-08-25** — the four declarations were back (declaring a pair is how you
  arm Alt+D to hand-route one) and a user run laid a **complete second path**
  beside already-correct USB_DP/USB_DM copper, deleting nothing: 9 segments at
  **7.09 mil again**, the only segments in a 578-segment run not on a declared
  tier. CANH/CANL, which measure **0 % coupled**, got 51 surplus segments.

And it cannot be tuned away: `groupId` is `0` on all 520 traces, so nothing marks
a trace as pair copper. The router re-infers pairing from geometry each run, and
gets it inconsistent — DP1 and DP2 measured identically (complete, 90–100 %
coupled, min gap 5.9843 mil both, length-matched) and only DP1 was re-routed.

Since neither interface needs impedance control, **the declarations buy nothing
here and cost a short.** Keep them in `diff_pairs_retired`; recreate live only
for a hand-routing session, and delete again before autorouting.
`netrules.py --verify` fails if the live set and `diff_pairs` disagree.

## 7. Pre-route checklist

1. Delete previous machine routing (keep locked human work).
2. `netrules.py --install --apply`, then `--verify` — must exit 0.
3. Confirm the layer set and that all 29 `hand_route_first` nets are in `ignoreNets`.
4. Hand-route + **lock**: VREG_LX, GNSS_RF/GNSS_ANT, XIN/XOUT/XTAL_X2.
5. Decide the +3V3 / +1V1 neck — see §8.
6. Checkpoint (`POST :3737/api/checkpoint`) — **verify its `-<docUuid8>` suffix
   matches `board.json` `pcbUuid` (`8c2df986`)**; reading the UI over the bridge
   can leave the schematic active and silently checkpoint the wrong document.
7. **Delete every differential-pair declaration** (§6) and confirm 0 remain.
8. **Brief the user on the dialog** — it, not the document record, governs the run:
   `Routing Nets = Selected Nets` · `Existing tracks/vias = Keep` ·
   `Ignore net` = the 29 hand-routed nets · layer set per §3.

## 8. Open question: does the router neck automatically?

`pwr20` asks for 20 mil on +3V3 and +1V1, whose ceiling at U1 is ~11.6 mil.
Either the router necks to `min` on its own, or it leaves those pins unrouted.
**This has not been tested.** It is the single highest-value unknown, because if
the router necks, no escape-stub work is needed at all.

Test: run with the current config and inspect the +3V3/+1V1 pins at U1.

- Necks → done, and `pwr24` becomes viable for +3V3 too.
- Leaves them → pre-route ~14 escape stubs at 8 mil from the U1 power pins out
  to open field, lock, re-run. The router then starts from the stub end and uses
  20 mil in the open. That is the taper, by construction.

## 9. Post-route checklist

1. Completeness: every net routed; compare against the 89-net list.
2. `pcb_Drc.check(false, true, true)` — triage all violations.
3. Four GND pours (`coppergen.py`) — pass `fill_method: solid` and
   `preserve_silos: false` explicitly, or `rebuildCopperRegion` throws and the
   pour never fills. *(This step used to read "confirm zero copper on
   Inner1/Inner2 before pouring". Under §3 as it now stands there WILL be
   signal copper there and the pours fill around it — that is the intended
   state, not a failure.)*
4. Stitching vias, tight around critical-signal vias (ground via within
   0.5–1 mm of every critical-signal via).
5. **Orphan-island audit** on Inner1/Inner2 — mandatory, not optional. Routing
   fragments the inner-layer ground, so this is what proves a return path still
   exists. On a solid-plane board it was a formality; here it is the check.
6. `silkname.py` designator pass.
7. `mfgexport.py`.

## 10. Standing flags

- **PPS_STACK / PPS_STK_BUF sit 0.704 mm from the board edge** on `R_PPS_STK`
  (y ≈ −36.5 mm), against a 30 mil (0.762 mm) house rule. Above fab minimum, so
  it will build — but it is the one item outside the standard.
- `TP_SWCLK` / `TP_SWDIO` still exist in the schematic, so "Update PCB from
  Schematic" would resurrect the removed test points.
- An unused `pwr15` Track tier remains in the document from an earlier pass.
  Harmless; no net references it.

---

## Autoroute-everything configuration (2026-08-23)

Supersedes the hand-route-first plan earlier in this brief. The board is routed
**entirely by EasyEDA's built-in autorouter**; all routing intent is carried by
the rules, not by pre-drawn copper. `hand_route_first.nets` is empty and
`ignoreNets` is `[]`.

| Rule | Value | Where it lives |
|---|---|---|
| Track tiers | 7 (`sig10` `sig12` `pwr16` `pwr20` `pwr24` `xtal8` `rf50`) | `['RULE','TRACK',<name>]` |
| Nets bound | **89 / 89** | one `RULE_SELECTOR` per net |
| Track-track clearance | **5.9843 mil** (was 4.0157) | `['RULE','SAFE','copperThickness1oz']` cell `[0][0]` |
| Diff pair | 8 / 10 / 30 mil, gap 5.9843, skew tol 100 mil | `['RULE','DIFFER_ENTAIL','differentialPair']` |
| Router | `layers:[1,2]`, `ignoreNets:[]`, `viaQuantity:LESS`, `L45`, `COMPLETION_FIRST` | `['RULE','AUTO_ROUTER','Common']` |

All of it is written by `netrules.py --install --apply` from `netclasses.json`.

### Why 5.9843 mil is the clearance ceiling — geometry, not preference

Measured over all 504 pads: the **tightest foreign-pad pitch is 15.73 mil**
(0.4 mm). Two traces escaping adjacent pads need `pitch >= width + clearance`.
At the 8 mil floor:

| clearance | needs | verdict |
|---|---|---|
| 4.0157 mil (as shipped) | 12.02 | OK but lets 10 mil traces skip the neck |
| **5.9843 mil** | **13.98** | **OK, 1.75 mil margin — and forces the neck** |
| 7.874 mil (house 8 mil rule) | 15.87 | **BLOCKED** |

So the house-rule 8 mil clearance is physically impossible on this board. That
is the fine-pitch-escape conflict flagged in `house-rules-fracktal.md`, and it
resolves in favour of the geometry. 5.9843 also makes the matrix uniform —
every other object pair was already at 0.152 mm.

### Two intent tiers that are NOT about safety margin

- **`xtal8` = 8/8/12 mil** (XIN, XOUT, XTAL_X2). The one place on the board
  where wider is *worse*: stray C shifts the oscillator and eats startup
  margin. `max` is capped so the router cannot fatten it in open field.
- **`rf50` = 14/14/14 mil** (GNSS_RF, GNSS_ANT). Width **is** the impedance
  (~50 Ω over the 0.2104 mm L1→L2 prepreg), so min=def=max pins it — the router
  may neither neck it at a pad nor widen it "for safety". Legal everywhere on
  those nets: their measured entry ceilings are 34.46 and 32.84 mil.

### Expected non-findings — do not "fix" these

- **`SWCLK` / `SWDIO` report unrouted, every run.** Single-pad nets: one U1 pin
  and nowhere to go. The board has **no SWD by design** — programmed over USB
  BOOTSEL only (user confirmed 2026-08-23). *Hazard:* `TP_SWCLK`/`TP_SWDIO`
  still exist in the schematic, so **Design → Update PCB from Schematic would
  resurrect the removed test points**.
- **`J2`, `J3` outside the outline; `J4`, `J7`, `J8`, `J9`, `J10` at 0.096 mm
  edge clearance.** Locked edge connectors, meant to reach the edge.

### The dialog still overrides the document

`['RULE','AUTO_ROUTER','Common']` is **stamped over by the Auto Route dialog's
UI state on every run**, so what the document says is necessary but never
sufficient — the dialog's own checkboxes win.

Under the current all-four-layer policy (§3) the layer checkboxes are no longer
the thing to guard. **The setting that matters is `Existing tracks = Keep`**: it
is the only thing standing between a run and the hand-routed copper, because
`isKeep:1` in the document does not survive the dialog. An `isKeep:0` run on
2026-08-23 destroyed the 9 BENCH_3V3 thermal vias under U14.

*(Historical, under the superseded two-layer policy: leaving `All Layers`,
`Inner1` and `Inner2` checked is what put 438 signal segments into the two
ground planes on the 2026-08-22 run. Kept for the record — under §3 as it now
stands, inner-layer routing is intended.)*
