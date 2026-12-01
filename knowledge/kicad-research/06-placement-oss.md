# Research report 6 — open-source constraint-aware PCB placement, 2024–2026 (2026-09-09)

Sub-report of the "improve each step with OSS" pass, judged against our stack (coordinate-free block plan → `pcblayout` → `pcbfloor` → `pcbopt` SA → scorers: courtyard overlap, NS-Place margin, cut-line routability, via-space, escape ring, datasheet proximities).

**Bottom line:** only one candidate has a real comparative benchmark — **NVlabs/Cypress** (ISPD'25; 10 open Bookshelf boards, routability + routed length via Freerouting, against SA-PCB, NS-Place, NS-Place+, Quilter and human). Nothing is worth adopting *as a library* into the EasyEDA pipeline; **in the KiCad fork, KiCadRoutingTools' placement refiner becomes directly usable** because it reads/writes `.kicad_pcb`. Two things to take now: Cypress's benchmark suite as a regression set, and KiCadRoutingTools' router-in-the-loop micro-quench as an algorithm for `pcbopt.py`. NS-Place's code exists (`choltz95/pcb-placement`, 6-commit notebook) but Cypress's independent reproduction shows its legalised placements route badly (avg routability 0.58 vs SA-PCB 1.0) — keep the net-separation margin a *term*, never the objective.

**Update 2026-11-28:** the Cypress repo ships **20** benchmark directories, `benchmarks/small-1` … `small-20`, not the 10 stated here (the paper may evaluate a subset; format of the extra ten unchecked — https://github.com/NVlabs/Cypress/tree/main/benchmarks, verified). Read "small-1..10" below as "the first ten".

## Comparison (api.github.com, 2026-09-09)

| Project | Algorithm | Courtyard-legal | Rotation | Locked | Rigid groups | Keep-outs | Routability objective | I/O | Python/Windows | License / stars / push | Benchmark | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tscircuit/calculate-packing | greedy largest→smallest packing along the packed island's outline, 4 rotations | AABB + minGap | 0/90/180/270 | `isStatic` | no | obstacles, boundary polygon | none | circuit-json (TS) | no | MIT / 4 / 2026-08-30 | none | not worth it |
| OpenROAD SA-PCB | SA: HPWL + polygon overlap, Ben-Ameur auto-T, Timberwolf schedule | polygon overlap (soft) | 90/45/free | n/a | no | no | none | Bookshelf | no (Linux C++) | BSD-3 / 44 / **archived 2020** | Cypress baseline | lift the T schedule only |
| lukevassallo/rl_pcb | RL per-component agents | overlap penalty | ? | ? | no | no | none | `.kicad_pcb` via C++ | no (Ubuntu, CUDA) | MIT / 67 / 2024-06 | DATE'24 (not checked) | not worth it |
| ajokela/pyplacer | SA: HPWL + overlap·1000 + keepout + OOB + congestion probe + pad-exit | bbox | **disabled** | ? | no | soft | crude | KiCad 9 read/write, stdlib | yes | BSD-3 / 0 / 1 commit | 1 board self-reported | not worth it |
| JarrettR/FD-Autoplacer | force-directed | none | none | none | no | none | none | reads KiCad, no export | script | GPL-3 / 34 / 2024-12 | none; abandoned | not worth it |
| **drandyhaas/KiCadRoutingTools `place_optimize`** | **zero-temperature quench**: nudges ≤ `--max-displacement`, 90° on the part's own lattice, same-footprint swaps; cost = airwire length + crossing penalty + pin-count-scaled halo + edge margin (+ align/orient) | **yes** — courtyard + fab body, side-aware, real Edge.Cuts, pad/drill legality | 90° | yes | **yes** (blocks translate rigidly) | floorplan intent zones / keep-outs | crossings + **router-in-the-loop repair** (`place_route_loop.py`) | **KiCad 9 & 10 `.kicad_pcb`** | **yes**, abi3 wheels + Windows prebuilt | MIT / 401 / 2026-09-09 | anecdotal (coldfire: 3 failed nets → 0, 4.8× less router effort) | **use directly in the fork; port the loop into pcbopt** |
| rjwalters/kicad-tools | force-directed + GA + hybrid; CMA-ES/BO strategies | courtyard/pad conflict penalty | GA genotype | yes | functional groups | yes + HV creepage domains | proxy or route attempts; thermal | KiCad 8+ | yes | MIT / 56 / 2026-09-09 | none; issue #3804 scattered parts 120 mm off-board | port the creepage-domain idea only |
| NVlabs/Cypress | GPU analytical: LogSumExp WL (orientation-aware) + two-sided electrostatic density + smoothed net-crossing; Gumbel-Softmax orientation; Tetris+Abacus legalisation; MOTPE param search | halo spacing; row-based VLSI legaliser | N/E/S/W | yes | no | pre-routed traces as blockages | density + crossing proxy; Freerouting eval | Bookshelf | no (CUDA/Linux) | Apache-2.0 / 52 / 2026-03 | **Table 4: 10 boards, 5 baselines** | adopt the benchmark, not the placer |
| NS-Place (`choltz95/pcb-placement`) | SVM-style margin between net hulls; coordinate descent; MILP legalisation | MILP | ? | ? | no | no | margin | notebook | ? | MIT / 15 / 2023-10 | ASP-DAC'22 claims −79% DRVs; **Cypress repro: RB 0.58, two boards <18%** | keep as scorer term |
| atopile layout reuse | replicate-layout by module address (`.layouts.json` → "Pull Group") | n/a | copies | n/a | one KiCad group per module | n/a | n/a | KiCad | WSL recommended | MIT / 3,870 | n/a | port the *pattern* |
| KiCad built-in `ar_autoplacer.cpp` | greedy sequential on a 1 mm cost grid; cost = keep-out distance + Σ hypot(dx, 2·dy) to nearest same-net pad | courtyards subtracted | **none on master** | honours locks | no | edge | none | in-app | UI only; no IPC RPC; `RunAction` "not an API" | GPL-3 | none | not worth it |
| courtyard legaliser lib / Freerouting | none standalone; legality lives inside KRT `placement/legality.py`+`body.py` and kicad-tools `collision.py`/`fixer.py`/`slide_off.py` | — | — | — | — | — | — | — | — | — | — | Freerouting has no placement (issue #573) |

## Cypress benchmark (the only reproducible one)
- Boards `benchmarks/small-1..10` in the repo (41–476 parts; e.g. small-9: 476 comps, 2,212 pins, 1,513 nets) as Bookshelf `.aux .nodes .nets .pl .scl`; big-1..5 (5–6.6k parts) are commercial.
- Eval: Freerouting 1.9.0, 2 copper layers, routability = % routed pin pairs. Normalised to SA-PCB (HPWL / NC, RB / TL): SA-PCB 1.0/1.0, 1.0/1.0; NS-Place 0.38/0.54, **0.58**/0.21; NS-Place+ 0.64/3.42, 0.92/0.78; Quilter 0.22/0.75, 1.06/0.28; Human 0.13/0.72, 1.06/0.13; **Cypress 0.07/0.46, 1.06/0.10**. Runtime 200–350 s per small board on 4×V100 with 30 MOTPE iterations.

## KiCadRoutingTools placement workflow (worth copying whole in the fork)
`place_seed.py` (floorplan intent → legal seed: edge connectors on their declared edge, zones packed radially) → `place_optimize.py` (quench) → `place_portfolio.py` (K perturbed candidates ranked by pose distance, top ones probe-routed) → `place_route_loop.py` (route → read failure diagnostics → micro-quench parts on failed nets within a small displacement → re-route → accept only if routing improves; rejected round widens nudge 1.5×) → `placement_score.py`. Deterministic. Hard constraints: courtyard + fab-body overlap, side-aware, Edge.Cuts ring, locked refs, rigid blocks, pad-vs-NPTH legality, floorplan-intent zones. No net-separation term.

## Other 2025–2026 work
- PCBAgent (ASP-DAC 2025, Huawei/CUHK): RL + LLM feedback, NSLW metric, 17 private industrial tasks; **no code**.
- OmniLayout (2607.03261): LLM benchmark, 1,681 layouts; PCB-Bench (ICLR 2026): LLM QA; PCBWorld (2607.05915): routing-only environment — none is a placer.
- Quilter / Flux / DeepPCB: closed.

## Recommendations
1. **Cypress — adopt the benchmark.** Bookshelf → snapshot importer (trivial format), run `pcbfloor → pcbopt` on small-1..10, route with `dsngen` → Freerouting, compare against Table 4. The only way to get a number for our stack that means anything outside stratos2.
2. **KiCadRoutingTools — port two algorithms into `pcbopt.py`**: (a) the router-failure-driven micro-quench loop (we already have the Freerouting oracle); (b) the pin-count-scaled halo as an in-search surrogate for the escape-ring gate. [KiCad fork: also run its `place_route_loop` directly as a second opinion on `.kicad_pcb`.]
3. **NS-Place — keep as a scorer term; never the objective.**
4. **SA-PCB — lift Ben-Ameur initial temperature + Timberwolf schedule** if `pcbopt` moves to true annealing.
5. calculate-packing, pyplacer, FD-Autoplacer, RL_PCB, KiCad autoplacer — not worth it.
6. kicad-tools — port the **voltage-domain / creepage feasibility** hard term as a `placement-intent` separation with a voltage map. [KiCad fork: creepage is also a native `.kicad_dru` constraint since 9.0.]
7. **atopile — port the pattern**: add a *placement fragment* to `blocks/` (relative positions + rotations of a solved block keyed by port/part ids) so a solved rigid block is reused across boards; `pcbfloor` already treats blocks as rigid bodies.
8. **PCBWorld — borrow its 8 engine-checked metrics** as the definition of routed quality.

Not checked: RL_PCB paper numbers, atopile's KiCad version requirement, Cypress's YAML-IR translators, DeepPCB plugin repo, Flux claims.

Sources: https://github.com/tscircuit/calculate-packing · https://github.com/The-OpenROAD-Project/SA-PCB · https://github.com/lukevassallo/rl_pcb · https://github.com/ajokela/pyplacer · https://github.com/JarrettR/FD-Autoplacer · https://github.com/drandyhaas/KiCadRoutingTools (py_placer/placement/README.md, quench.py) · https://github.com/rjwalters/kicad-tools (issue #3804) · https://github.com/NVlabs/Cypress · https://www.csl.cornell.edu/~zhiruz/pdfs/cypress-ispd2025.pdf · https://github.com/limbo018/DREAMPlace · https://arxiv.org/abs/2210.14259 · https://github.com/choltz95/pcb-placement · https://www.cse.cuhk.edu.hk/~byu/papers/C247-ASPDAC2025-PCBAgent.pdf · https://arxiv.org/abs/2607.03261 · https://github.com/digailab/PCB-Bench · https://github.com/LGAI-Research/PCBWorld · https://github.com/atopile/atopile/tree/main/src/atopile/kicad_plugin · https://raw.githubusercontent.com/KiCad/kicad-source-mirror/master/pcbnew/autorouter/ar_autoplacer.cpp · https://github.com/freerouting/freerouting/issues/573
