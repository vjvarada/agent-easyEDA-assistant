# Research report 5 — open-source PCB routing engines usable from a headless Windows pipeline (2026-09-09)

Sub-report of the "improve each step with OSS" pass. Written against the EasyEDA pipeline; for the KiCad fork the KiCadRoutingTools verdict upgrades from "port the algorithms" to "usable directly" because it reads/writes `.kicad_pcb`.

**Update 2026-09-10 (report 08):** KiCad itself ships a single-layer batch finisher, Route → "Attempt Finish Selected (Autoroute)" (Shift+F), verified 13 → 3 unrouted on the 555 board with 0 clearance errors; GUI-bound, no vias. It takes the residual-finisher role ahead of KiCadRoutingTools.

**Update 2026-11-28 (`knowledge/sota-gap-analysis-2026-11.md` §3, verified at the sources):**
- **Freerouting 2.5.0 (2026-10-05) and 2.6.0 (2026-11-25)** supersede the 2.4.x verdict below. On the maintainer's own corpora: clean boards 30.9 % → 75.0 % (2.4.1 → 2.5.0, 1,157 boards) and 63.5 % → 90.0 % (2.5.0 → 2.6.0, 1,142 boards *with planes kept*); a full run takes ~2.1× as long. 2.6 adds two-level priority net classes, `.kicad_pro`/`.kicad_pcb`/`.kicad_dru` input, BGA escape, `item_order_seed`, a Java-free Windows CLI, diff-pair recognition from net names. `-mp/-mt/-oit/-inc` are deprecated, `-us`/`-hr`/random removed; silent changes (stop after 10 non-improving passes, `-oit` meaning, `-mt` caps every stage, score 0–1000). Passing our `.kicad_dru` would make it STRICTER (every clearance rule is `A.Width`-conditional, which it cannot evaluate) — pass `.kicad_pro` + `.kicad_pcb`, test the DRU separately. We still pin 2.4.1.
- **PCBWorld licence (row below says "NC"):** the environment and benchmark code are **BSD-3**; the engine is GPLv3 in a separate repo; only the trained checkpoints are EXAONE non-commercial.
- **Freerouting's PCBWorld baseline (row below: CP 0.80 / D3-B 0.78)** is unreconciled: PCBRouteAgent's copy of PCBWorld Table 22 (@1) gives 0.750 / 0.640, and D3-A 0.80 is @5 in PCBWorld v1.2.2. Cite each number with its protocol and paper version.
- **KiCadRoutingTools v0.24.2** added a reference-plane gap checker (traces crossing voids in their reference) — the slot rule our planned `pourlint` never built — and a voltage-drop checker.

**Bottom line:** the only two open-source routers worth touching are **Freerouting 2.4.x** (keep as the DSN/SES oracle, turn on its new SMD-fanout pre-pass) and **KiCadRoutingTools** (MIT, Rust A*, reads/writes `.kicad_pcb` directly, Windows binaries). Everything else is a research artefact (PCBWorld, Linux-only, NC licence), a niche tool with ~1% clean-pass on normal boards (OrthoRoute), a TypeScript pipeline with no published completion numbers (tscircuit), closed (DeepPCB), or dead against KiCad 9/10 (kiutils, kicad-skip, SWIG via-stitching plugins). KiCad's PNS router is not scriptable through IPC in 9/10.

## Comparison (GitHub API 2026-09-09)

| Project | Algorithm | `.kicad_pcb` I/O | Headless Windows | License / stars / last release | Independent numbers (PCBWorld D3-A = 99 real boards) | Limitation |
|---|---|---|---|---|---|---|
| **Freerouting** | shape-based maze, rip-up/reroute, optimizer, `BatchFanout` SMD pre-pass (2.3) | no: DSN in / SES out; plugin is SWIG | yes, `--gui.enabled=false`; Java 25 from 2.3.0 | GPL-3.0 / 1,964 / v2.4.1 2026-09-03 | **CP 0.80, Rout 0.91, 7.1 s**; D3-B CP 0.78 | routes at class clearance, not the DRC matrix; JSON/API mode misses edge rules; plugin dies at KiCad 11 (#787) |
| **KiCadRoutingTools** (drandyhaas) | grid A* (Rust), octilinear, auto-vias, rip-up N+1 with quick probes, diff pairs (pose A* + Dubins), trombone length matching, power neck-down + tapers, Voronoi plane layers, GND return vias | **yes, directly, KiCad 9 & 10** (own parser/writer) | yes, prebuilt x86_64 | MIT / 401 / v0.22.0 2026-09-04 (created 2025-12-13) | CP 0.74, Rout 0.94, **0.65 s**; D3-B CP 0.20 | no push-and-shove, no blind/buried, no region rules; degrades on medium boards |
| rjwalters/kicad-tools | A* grid / octilinear lattice / CDT navmesh, optional C++ | yes, KiCad 8+ | documented, native ext must be built | MIT / 56 / v0.20.0 | none published | serialization defects on its own tracker (#4518) |
| tscircuit capacity-autorouter | 13-stage: capacity mesh, hyper-parameter A*, Unravel port-swap, high-density solvers, 45° simplify | no (SimpleRouteJson) | yes, Node/bun; no Python client | MIT / 82 / npm 0.0.894 | none published; ships a DRC-failure dataset | axis-aligned rect obstacles; not reliably DRC-clean |
| OrthoRoute | PathFinder negotiated congestion on GPU | via KiCad 9 IPC plugin | GPU yes; KiCad side needs GUI | MIT / 404 | **CP 0.01–0.02**, negative potential gain | built for one 8,192-net backplane |
| DeepPCB | RL, cloud | plugin (SWIG) | cloud | proprietary | vendor claims only | no independent numbers |
| PCBWorld | gym over KiCad 9.0.8 PNS (headless, patched) | yes | **no** (Linux/macOS) | NC licence; arXiv 2607.05915 | PPO 0.86–0.94; GPT-5.4 agent 0.65 | benchmark only |
| KiCad PNS via IPC | — | — | GUI required in 9/10 | — | — | no router/DRC method in kicad-python |
| kicad-cli 10 | — | — | yes | — | — | no route verb; `pcb drc --refill-zones --save-board` is the headless fill |
| pcbnew SWIG 9/10 | — | in-process | ships, but `ZONE_FILLER.Fill()` access-violates on 10.0.3/Win11 (GitLab #24643) | removed in 11 | — | one release cycle left |
| FLUTE / RSMT | LUT RSMT | n/a | no Python binding; flute3 archived 2020 | BSD-3 | — | `steinerpy` (ILP, HiGHS) OK for ≤10-pin offline |
| via stitching plugins | grid fill w/ collision | SWIG action plugins | GUI | GPL-3.0 (jsreynaud 293★) | — | "places no vias" on 9.0.7 (#90 open); dead at 11 |
| teardrops | native in KiCad ≥ 8 | file format | — | — | — | not scriptable headless except by writing the file |
| kiutils | file lib | yes | yes | GPL-3.0 / last push 2024-07 | — | #113: round-trip **corrupts KiCad 8 files** — do not use |
| kicad-skip | s-expr tree | yes | yes | LGPL / 2024-05 | — | unmaintained; no semantic model of new tokens |

## Freerouting details worth acting on
- v2.4.1 (2026-09-03); v2.4.0 PCBench in-repo (1,157 DSN fixtures, tiers A–D, telemetry); v2.3.0 (2026-08-07) SMD fanout pre-pass with multi-layer escalation + micro-neck-down, MCP + A2A server, `--router.copperToEdgeClearanceUm`, optimizer on by default; v2.2.3 fixed >2-layer routing failures.
- Flags: `-de in.dsn -do out.ses --gui.enabled=false -mp N -mt N -oit 0.1 -inc GND,VCC --router.via_costs=… --router.layers.routable=… --router.fanout.enabled=true -drc report.json` (KiCad-JSON DRC report).
- No direct KiCad path; own DSN writer stays required; SES→board must be written by us.

## KiCadRoutingTools mechanics worth adopting or porting
- Progressive rip-up (1 blocker, then 2… re-analysed after each failure, triggered early by quick probes).
- Neck-down = retry at min width near pads (default 2.5 mm) with stepped tapers (0.5 mm / 4 steps) — the behaviour our `min<default` Track tier only *permits*.
- Diff pairs as a centreline in (x, y, θ, layer) with Dubins heuristic, then P/N offsets with mitred corners; inter- then intra-pair trombone matching.
- GND return-via placement at every layer change; Voronoi multi-net plane layers with resistance/current report.
- Its parser/writer is the healthiest KiCad 9/10 `.kicad_pcb` writer found.

## Recommendations (EasyEDA framing; KiCad-fork deltas in brackets)
| Candidate | Decision | Why |
|---|---|---|
| Freerouting | keep; upgrade to 2.4.1 (Java 25); add `--router.fanout.enabled=true`, `--router.copperToEdgeClearanceUm`, `-drc report.json` | fanout pre-pass targets the 0.4 mm-QFN escape problem that left 16 stratos2 nets to gridroute; CP 0.80 is the best rule-based number available |
| KiCadRoutingTools | port the algorithms into gridroute [KiCad fork: **use directly** as the residual finisher on `.kicad_pcb`; verify its clearance model against the DRC matrix first] | second only to Freerouting on real boards, 10× faster, MIT |
| rjwalters/kicad-tools | keep ours | no numbers; serialization bugs |
| tscircuit capacity-autorouter | trial as a second oracle only | no CP numbers; Unravel's port-swap idea is relevant to "tangled, not dense" |
| OrthoRoute | skip | CP 0.01–0.02 |
| PCBWorld | adopt its metric definitions (Clean-Pass / Routability / Potential gain / DRV / vias / time) in `routing-brief.md`; skip the engine | Linux-only, NC |
| KiCad PNS via IPC | keep ours | not exposed |
| FLUTE | keep MST; ctypes port only if a global topology stage is added | no binding |
| via stitching / zones / teardrops | keep stitchvias.py + coppergen.py | plugins are SWIG and broken |
| `.kicad_pcb` libraries | KRT's writer or own; never kiutils | #113 corruption |

Not checked: tscircuit dashboard numbers, PCBWorld appendix K.6 settings, DreamerV3+Freerouting code, KRT forum thread, kicad-tools PyPI version, Freerouting score formula.

Sources: https://github.com/freerouting/freerouting (releases, docs/command_line_arguments.md, docs/benchmarks.md, integrations/KiCad/README.md, issue #787) · https://github.com/drandyhaas/KiCadRoutingTools (README, docs/differential-pairs.md, docs/power-nets.md) · https://github.com/rjwalters/kicad-tools · https://github.com/tscircuit/tscircuit-autorouter · https://blog.autorouting.com/p/the-unravel-algorithm-untwisting · https://github.com/bbenchoff/OrthoRoute · https://arxiv.org/html/2607.05915 · https://github.com/LGAI-Research/PCBWorld · https://docs.kicad.org/kicad-python-main/board.html · https://docs.kicad.org/10.0/en/cli/cli.html · https://gitlab.com/kicad/code/kicad/-/work_items/24643 · https://github.com/mvnmgrx/kiutils/issues/113 · https://github.com/jsreynaud/kicad-action-scripts/issues/90 · https://github.com/The-OpenROAD-Project-Attic/flute3 · https://pypi.org/project/steinerpy/
