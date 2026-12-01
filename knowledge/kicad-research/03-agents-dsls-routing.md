# Research report 3 — KiCad AI agents, DSLs, placement/routing engines, benchmarks (2026-09-09)

**Bottom line:** As of 2026-09-09 there is no KiCad-world component that replaces the co-pilot's *structure-before-geometry* core (block plan → schematic compiler, overlap-free wire solver, placement gates); those are PORT. What KiCad *does* give you, and EasyEDA never did, is a headless, file-based substrate: `kicad-cli` (DRC/ERC JSON, SVG/PDF, Gerber/pos/BOM, 3D render), a stable S-expression file format three independent Rust/Python writers already target, Freerouting 2.4 with a real CLI and an MCP server, and one credible open-source KiCad router (KiCadRoutingTools) with a Windows binary. The two things still missing headless on Windows are Specctra **SES import** (GUI-only in KiCad 9/10) and any **schematic** API (IPC is PCB-only until at least KiCad 11, Feb 2027) — every serious agent tool (Konnect, Zener, KiCad-AI-Assistant) solves both by writing the files themselves. Evidence from 2026 benchmarks is unanimous: engine-grounded tool-in-the-loop beats freehand LLM by 10–30× on completion, and a compiled *relative-placement + pin-name* representation beats raw `.kicad_sch` emission 82% vs 32% valid.

## 1. MCP servers / agent integrations for KiCad

| Tool | Reads | Writes | GUI needed | KiCad | Maintenance | License |
|---|---|---|---|---|---|---|
| lamaalrajih/kicad-mcp — https://github.com/lamaalrajih/kicad-mcp | projects, sch netlist, BOM, DRC via kicad-cli, PCB thumbnail | nothing (analysis only) | no | 9.0+ | last commit 2025-10-17 | MIT |
| mixelpixx/KiCAD-MCP-Server | PCB via SWIG | PCB (place/route), symbols/footprints | yes | 9+ | ~~superseded by Konnect~~ still actively released: v2.9.0 2026-11-12 adds read-only + manufacturing modes and `audit_via_nets` (corrected 2026-11-28) | MIT |
| **mixelpixx/Konnect** — https://github.com/mixelpixx/Konnect | PCB via IPC; `.kicad_sch` via own S-expr engine | 226 tools / 21 toolsets; sch = direct file writes (atomic, UUID preserving); PCB = IPC real-time edits w/ undo | PCB tools need KiCad 10 running; sch tools do not | 10 | v0.11.1 2026-09-07; beta; Windows "most-tested" | **AGPL-3.0** |
| paul356/KiCad-AI-Assistant | sch + pcb (embedded chat panel) | sch symbols/wires/labels; PCB place/rotate, zones, rules, DRC; own PNS-style A* router | yes (action plugin) | 10.0 | v0.2.3 2026-09-08 | MIT |
| circuit-synth/mcp-kicad-sch-api | `.kicad_sch` | 15 tools (component/wire/label/junction) | no | claims 7/8 | kicad-sch-api v0.5.4 2025-11-11 | MIT |
| circuit-synth/circuit-synth | — | Python DSL → .kicad_pro/.kicad_sch/.kicad_pcb; Claude Code skills | no | 8+ | v0.12.1 2026-01-09 | MIT |
| rjwalters/kicad-tools | own S-expr parser | sch blocks, A* autorouter (C++), placement (force-directed, CMA-ES), pure-Python DRC w/ JLCPCB profiles + creepage; MCP tools | no | 8+ | v0.20.0 Aug 2026 | MIT |
| aklofas/kicad-happy | sch/pcb/Gerber → 11 review skills (EMC 44 rules, SPICE, BOM, LCSC/JLCPCB) | read-only | no | 5–10 | v2.2.1 2026-09-01; 1.2k★; 5,800-project corpus | MIT |
| **drandyhaas/KiCadRoutingTools** — https://github.com/drandyhaas/KiCadRoutingTools | own `kicad_parser.py` | own `kicad_writer.py`; Rust A* router; `place_optimize.py`; check_drc/connected/pads; 9 Claude Code skills | no (CLI) or PCM plugin | 9 & 10 | v0.22.0 2026-09-04; 401★ | MIT |
| Milind220/Ki-Stack | skills wrapping kicad-cli, kicad-python IPC, kiutils-rs | structural edits | mixed | | early | MIT |
| atopile MCP | `ato mcp start`: library inspect, find/install packages, build, `search_and_install_jlcpcb_part` | `.ato` only | no | | PyPI 0.15.8 2026-08-07 | MIT |
| **Zener / diodeinc/pcb** — https://github.com/diodeinc/pcb | | `pcb ai` skills; MCP `resolve_datasheet`; Anthropic partnership | no for build; KiCad 10 for layout | 10.x | v0.4.51 2026-09-05; Windows "experimental, use WSL2" | MIT |
| JITX | proprietary; Python front-end; exports KiCad + Altium | | | | closed | commercial |
| Flux.ai | browser ECAD + Copilot; exports KiCad | | | | SaaS | commercial |
| tscircuit | React/TSX → circuit JSON → `tsci build --kicad-project` | yes | no | | active | MIT |

Freerouting ships an MCP + A2A server (v2.3.0, 2026-08-07).

## 2. Code-first DSLs and `.kicad_sch` writers

- **atopile 0.15.8**: `ato build` updates `.kicad_pcb` (footprints + nets), BOM, fab. **No `.kicad_sch` generation** (SKILL.md: "no schematic or layout generation"). Layout reuse via KiCad groups. Python ≥3.14.
- **Zener 0.4.51**: Starlark `.zen` → `pcb build` → `pcb layout` (KiCad 10). **Does generate schematics** (`pcb-kicad-sch` crate; deterministic placement with minimal verified edits; "wired staircases"; placement metadata persisted in trailing comment blocks). `Layout()` reusable blocks + layout sync. JLCPCB strict BOM matching, bundled PDK. `pcb route --engine freerouting`, GND stitch-via automation, DFM, Gerber. Closest to our pipeline. Windows experimental.
- **SKiDL 2.3.0 (2026-07-28)**: `generate_schematic()` → editable KiCad 6–10 schematics; union-find pin overlap, bus detection, Liang-Barsky wire-vs-body avoidance. Maintainer: "still need a lot of manual cleanup".
- **circuit-synth / kicad-sch-api**: explicit mm coordinates; `add_wire_between_pins`, `auto_route_pins()` Manhattan; byte-for-byte preservation; claims KiCad 7/8. Output is labels-first, largely unwired.
- **tscircuit kicad-converter** (MIT): circuit JSON ↔ `.kicad_pcb`, parses/serialises `.kicad_sch`. Autorouters: capacity-autorouter (MIT).
- Plain writers: kicad-skip 0.2.5 (LGPL, last commit 2024-04); kiutils 1.4.8 (GPLv3, 2024-02-02, "KiCad 6+", stale). Konnect's Rust S-expr (AGPL) and KiCadRoutingTools `kicad_writer.py` (MIT) are the actively maintained writers.
- **SchGen (Microsoft, arXiv 2605.30345, 2026-05-28, Apache-2.0)**: "Code-L1" (relative placement + pin-name wiring compiled to `.kicad_sch`) = **82.0% valid / 60.5% functional** vs **32.45% / 3.0%** for raw s-expression emission. Exactly the plan→compiler split.

## 3. Placement + routing engines

- **Freerouting 2.4.1 (2026-09-03, Java 25)**: `java -jar freerouting.jar --gui.enabled=false -de b.dsn -do b.ses -mp 20 -mt 8 -inc GND,VCC`; `-dr` rules; `-drc` KiCad-JSON DRC report; `--router.layers.routable`, `--router.via_costs`, `--api_server.enabled`. KiCad plugin is SWIG-based; issue #787 plans IPC migration + KiCad 11 headless.
- **DSN out / SES in (the gap)**: kicad-cli 10.0 has no Specctra export/import. `pcbnew.ExportSpecctraDSN()` works from kipython in 9/10; SWIG removed in 11. `ImportSpecctraSES` needs a pcbnew window; GitLab #14339 closed 2026-08-01 with no milestone. Routes: (a) SES→`.kicad_pcb` file writer (Konnect, Zener do this); (b) SES → IPC `Board.create_items()` (kicad-python 0.8.0, 2026-08-30: create/update/remove items, Track/ArcTrack/Via/FootprintInstance/Zone, `refill_zones()`, commits; **no DRC in API**, no PNS). IPC needs GUI in 9/10; **KiCad 11 adds `kicad-cli api-server`** (headless) + API plotting. KiCad 11 milestone Feb 2027.
- **Other routers**: KiCadRoutingTools v0.22.0 headless `route.py in.kicad_pcb out.kicad_pcb`, Rust A*, diff pairs, length matching, BGA fanout, Windows prebuilt; PCBWorld Clean-Pass 0.74 vs Freerouting 0.80. DeepPCB plugin (cloud, credits, SWIG). Quilter (cloud). OrthoRoute (GPU, 0.02 on ordinary boards).
- **Placement**: pcbnew Autoplace GUI-only. pyplacer (SA, KiCad 9 byte-offset rewrite, no rotation, BSD-3), KiCadRoutingTools `place_optimize.py`, rjwalters force/CMA-ES, NeurPCB (RL), RL_PCB. None implements NS-Place margin, courtyard bodies, datasheet proximity, lock contract.
- Verified headless on Windows: Freerouting CLI, kicad-cli, KiCadRoutingTools, pyplacer, Fabrication-Toolkit CLI, kipython SWIG export. Not Windows: PCBWorld.

## 4. Rendering for LLM review

- `kicad-cli sch export` (10.0): bom, python-bom, dxf, hpgl, netlist, pdf, postscript, svg — **no png**; rasterise SVG with PyMuPDF.
- `kicad-cli pcb export svg --layers ... --mode-single|--mode-multi`; `kicad-cli pcb render --side ... --preset basic|high|user --width --height` (ray-traced PNG/JPG); `pcb drc --format json`; `sch erc --format json`; `jobset run`.
- Offline renderers: KiCanvas (TS/WebGL, MIT, alpha); Konnect render_schematic_png. No maintained pure-Python renderer — keep our schpreview/schlive SVG.

## 5. Benchmarks

- **HWE-Bench (2603.18102)**: best model 77.7% static / 67.9% sim / **8.15% overall**; failures: pin multiplexing, homogeneous pin contexts.
- **PCBWorld (2607.05915, rev 2026-09-03)**: Clean-Pass tool-using GPT-5.4 agent 0.65, PPO 0.86, **Freerouting 0.80**, KiCadRoutingTools 0.74, OrthoRoute 0.02, open-loop plan-and-execute 0.19, engine-free LLM 0.02.
- **SchGen (2605.30345)**: compiled 82.0/60.5 vs raw 32.45/3.0.
- **PCBSchemaGen (2602.00510)**: LLM code synthesis + deterministic 5-layer verifier + Thompson sampling: 81.3%.
- PCB-Bench (ICLR 2026), OmniLayout/OmniRouting: LMMs weak at geometry.

Takeaway: freehand geometry 2–8%; engine-grounded loops + deterministic verifiers are what work.

## 6. Plugin distribution

- PCM package: zip w/ `metadata.json` (`runtime: ipc|swig`), `plugins/`, `resources/icon.png`.
- IPC plugin: `${KICAD_DOCUMENTS_HOME}/<ver>/plugins/<id>/plugin.json` (`runtime.type: python|exec`, `actions[]`, scopes `["pcb"]`) + `requirements.txt`; KiCad builds a venv, passes `KICAD_API_SOCKET`/`KICAD_API_TOKEN`. 9–10: GUI + PCB editor only; 11: headless + plotting.
- Konnect and KiCadRoutingTools ship both as PCM zip and standalone CLI. For a ~60-script toolkit: standalone scripts + kicad-cli + file writers need no plugin; an optional IPC action gives an in-editor button.

## Adopt vs build

| Co-pilot capability | KiCad-world replacement | Verdict |
|---|---|---|
| Block plan → schematic layout compiler | Zener (whole toolchain, not a library), SKiDL decisions.py, SchGen as evidence | PORT ours; thin `.kicad_sch` writer |
| Overlap-free wire solver | kicad-sch-api auto_route (basic), SKiDL | PORT; KiCad wires connect only at endpoints/junctions; collinear-overlap trap is KiCad-native too |
| Schematic lint / netlist verify | `kicad-cli sch export netlist` + `sch erc --format json`; kicad-happy | ADOPT kicad-cli oracle; PORT tier-2 geometric lint |
| Footprint metrics / bodies | parse `.kicad_mod` (pads, F.CrtYd, F.Fab); kiutils stale | PORT, simpler (KiCad ships courtyards) |
| Placement solvers | pyplacer, KiCadRoutingTools place_optimize, rjwalters, NeurPCB | PORT ours |
| Placement scorers | Konnect 5 scoring tools (AGPL); nothing with NS-Place/escape | PORT |
| Net-class width tiers | `.kicad_pro` net_settings + `.kicad_dru`; kicad-cli drc reads them | ADOPT format, port tier logic |
| DSN export | SWIG ExportSpecctraDSN (9/10 only); Konnect/Zener Rust | PORT dsngen |
| Freerouting + SES back | Freerouting 2.4.1 CLI/MCP adopt; SES→board BUILD (file writer or IPC create_items) | ADOPT / BUILD |
| Deliberate traces + clearance check | IPC create_items or file writes; KiCadRoutingTools A* for residual; kicad-cli drc verdict | ADOPT KRT + kicad-cli DRC; port plancheck |
| Pours / fills / stitching | zones native; IPC refill_zones(); Zener stitch-via | PORT generation; refill via IPC or GUI (headless fill needs KiCad 11) |
| DRC | `kicad-cli pcb drc --format json` + `sch erc` | ADOPT |
| BOM / CPL / Gerber | kicad-cli export gerbers/drill/pos, sch export bom; Fabrication-Toolkit / kicad-jlcpcb-tools (SWIG) | ADOPT kicad-cli; keep rotation-guard CSV pass; avoid SWIG plugins |
| Datasheet DB | nothing KiCad-specific | KEEP |
| 3D render / preview | kicad-cli pcb render, export glb/step; KiCanvas; sch svg + PyMuPDF | ADOPT |
| Live bridge / preview panel | IPC (kicad-python 0.8.0) for PCB; file-watch for sch; KiCad 11 api-server headless | REPLACE bridge with kipy + file watcher |

Other sources: https://docs.kicad.org/kicad-python-main/board.html, https://www.kicad.org/blog/2026/03/Version-10.0.0-Released/ (10.0.0 released 2026-03-20), https://github.com/bennymeg/Fabrication-Toolkit, https://github.com/bouni/kicad-jlcpcb-tools, https://github.com/theacodes/kicanvas, https://github.com/microsoft/SchGen, https://github.com/tscircuit/kicad-converter.
