# Research report 1 — KiCad automation surface (state as of 2026-09-09)

Sources are primary (GitLab source tree, dev-docs, docs.kicad.org, PyPI, forum posts by KiCad devs). Every version claim was checked against the tag or proto file, not a blog.

**BLUF.** Stable is **KiCad 10.0.6 (2026-08-29)**; master is 10.99 → **11.0, expected ~Feb 2027**. The IPC API in 10.x is **PCB-editor-only, GUI-only, no DRC run, no plot/export, no netlist import**; on master it gains `kicad-cli api-server` (headless), job/export commands, design-rule get/set, netlist import, and a **schematic API with create/update for symbols, wires, labels, sheets** — none of which ships in a release or in PyPI `kicad-python`. SWIG `pcbnew` still works in 10.x and **was deleted from master on 2026-03-22**. For a co-pilot targeting today's stable, the durable foundation is **direct s-expression authoring + `kicad-cli` verification**, with IPC used opportunistically for live PCB edits; the file layer stays the source of truth.

## 1. Current versions

| Fact | Evidence |
|---|---|
| 10.0.0 released 2026-03-20 (design variants, graphical DRC rule editor, hop-overs, jumpers, design blocks, time-domain tuning, Allegro/PADS/gEDA importers, 3D PDF export) | https://www.kicad.org/blog/2026/03/Version-10.0.0-Released/ |
| **10.0.6 released 2026-08-29** | https://www.kicad.org/blog/2026/08/KiCad-10.0.6-Release/ |
| Point-release cadence: 10.0.1 (04-15), 10.0.2 (05-09), 10.0.3 (05-15), 10.0.4 (06-21), 10.0.5 (07-22), 10.0.6 (08-29) | https://www.kicad.org/blog/ |
| 9.0.9 (2026-04-24) was the last 9.x | https://www.kicad.org/blog/2026/04/KiCad-9.0.9-Release/ |
| master = KiCad 11 dev; "expected around February, 2027" (Wayne Stambaugh, 2026-01-27) | https://forum.kicad.info/t/post-v10-new-features-and-development-news/66611 |

## 2. IPC API (protobuf/NNG) and `kicad-python` (kipy)

- **kicad-python 0.8.0, 2026-08-30** (0.7.1 04-17, 0.6.0 03-15). Python ≥3.9, KiCad ≥9.0. "It is not possible to use kicad-python to manipulate KiCad design files without KiCad running." — https://pypi.org/project/kicad-python/
- The 0.8.0 tag has **no `schematic.py`, no `server.py`, no `headless` argument**. `main` adds `schematic.py`, `server.py`, `board_jobs.py`, `board_rules.py`, and `KiCad(headless=True, kicad_cli_path=…, file_path=…)` — 11-only; "the releases on PyPI will continue to be stable-only" (Jon Evans, forum 2026-03-21).

**Schematic proto coverage (verified from the proto tree):**

| Branch | `api/proto/schematic/` | Meaning |
|---|---|---|
| **10.0** | `schematic_commands.proto` = license header only, **zero messages**; `schematic_types.proto` = 6 messages (Line, Text, LocalLabel, GlobalLabel, HierarchicalLabel, DirectiveLabel) | No schematic commands. `eeschema/api/api_handler_sch.cpp` is 10 KB, registers only `GetOpenDocuments`. **The July-2026 finding ("10.0 has no schematic IPC API") is correct.** |
| **master (2026-09-08)** | `schematic_commands.proto` (GetSchematicHierarchy, GetSchematicNetlist), `schematic_types.proto` (43 messages incl. SchematicSymbolInstance, SheetSymbol, Junction, NoConnectMarker, BusEntry, labels, RuleArea, Group, Table, variants), `schematic_jobs.proto`, `schematic_rules.proto` | `api_handler_sch.cpp` is 93 KB; `handleCreateUpdateItemsInternal` is implemented for symbols, sheets, groups, lines/labels/junctions/no-connects/bus-entries/text/shapes. A `HEADLESS_SCH_CONTEXT` exists. Unreleased, unwrapped, still moving (a KiCad dev asked a contributor not to build on write calls yet — https://forum.kicad.info/t/kicad-schematic-python-api/68203). |

**Headless.** dev-docs: "KiCad 9 & 10: No headless support; requires running KiCad GUI… KiCad 11+: Headless mode added through kicad-cli" — https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/index.html. Master CLI: `kicad-cli api-server [--socket SOCKET_PATH] PROJECT_OR_FILE`. CI workaround on 9/10: xvfb + launch pcbnew.

**PCB capability matrix (from `board_commands.proto` + `api_handler_pcb.cpp`):**

| Capability | 10.0.x | master (11-dev) |
|---|---|---|
| Create/update/delete tracks, arcs, vias, pads, footprints, zones, text, shapes, dimensions, groups (`CreateItems`/`UpdateItems`/`DeleteItems`, `BeginCommit`/`EndCommit`) | Yes | Yes |
| `RefillZones` | Yes | Yes |
| Net classes (`GetNetClasses`/`SetNetClasses`, `GetNetClassForNets`, `GetItemsByNetClass`) | Yes (kipy 0.7.0 / KiCad 10.0.1) | same |
| Board stackup / enabled layers / origin | Yes (kipy 0.8.0 / KiCad 10.0.6) | same |
| Design rules (min constraints, presets, teardrops) | **No** | `Get/SetBoardDesignRules` |
| Custom `.kicad_dru` via API | read only | `SetCustomDesignRules` |
| **Run DRC** | **No** (`InjectDrcError` only) | **Still no** run command |
| **Plot/export** | **No** | `RunBoardJobExport*` (gerbers, drill, pos, svg, pdf, 3D, render, ipc2581, odb…) |
| **Netlist import ("Update PCB from Schematic")** | **No** | `ImportNetlist` |
| Interactive move, hit test, selection, `RunAction` (unstable) | Yes | same |
| `SaveDocumentToString` / `ParseAndCreateItemsFromString` | Yes | Yes |
| Open/close documents | No (GUI mode) | Yes (headless) |

Stability policy: new versions add messages but do not change existing meanings; deprecated messages supported ≥1 major version. **10.0.x point releases add API surface**, so pin kipy and KiCad patch together.

## 3. SWIG `pcbnew`, PCM, IPC plugin packaging

- SWIG "deprecated as of KiCad 9.0"; Action Plugins and headless `pcbnew.LoadBoard` still work on 10.x — https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/index.html
- **Removed on master**: commit `65a442b1`, Jon Evans, **2026-03-22**, "REMOVED: SWIG, wxPython, and Python integration. The IPC API will be used going forward." **SWIG works through 10.0.x and is gone in 11.0.**
- 10.0 still ships the Specctra exporter; Freerouting's plugin calls it through SWIG `ExportSpecctraDSN`/`ImportSpecctraSES` — https://github.com/freerouting/freerouting/issues/787
- IPC plugin packaging: `plugin.json` in `${KICAD_DOCUMENTS_HOME}/<version>/plugins/<dir>`; KiCad manages a venv per plugin, passes `KICAD_API_SOCKET` and `KICAD_API_TOKEN`; socket is a named pipe on Windows. Only two IPC-native plugins existed in April 2026.

## 4. `kicad-cli` (headless) — 10.0.6

Subcommands (from `kicad/cli/*.cpp` on 10.0): `fp export svg`, `fp upgrade`, `sym export svg`, `sym upgrade`, `sch erc`, `sch export bom|netlist|pdf|svg|dxf|hpgl|ps|python-bom`, `sch upgrade`, `pcb drc`, `pcb export gerbers|gerber|drill|pos|dxf|pdf|svg|ps|hpgl|gencad|ipc2581|ipcd356|odb|stats|3d(step/glb/stl/brep/ply/xao/vrml)`, `pcb import` (PADS/Altium/EAGLE/CADSTAR/…), `pcb render`, `pcb upgrade`, `jobset run`, `version`. Flags: https://docs.kicad.org/10.0/en/cli/cli.html

JLCPCB-relevant flags:
- `pcb export gerbers … --board-plot-params`, `--use-drill-file-origin`, `--no-protel-ext`, `--subtract-soldermask`, `--precision`, `--variant`
- `pcb export drill --format excellon|gerber --drill-origin … --excellon-*`
- `pcb export pos --format csv --units mm --use-drill-file-origin --side … --smd-only --exclude-dnp --bottom-negate-x --variant`
- `pcb drc --schematic-parity --severity-all --exit-code-violations --refill-zones --format json|report --all-track-errors`
- `sch erc --severity-all --exit-code-violations --format json`
- `sch export netlist --format kicadsexpr|kicadxml|cadstar|orcadpcb2|spice|spicemodel|pads|allegro`

`pcb render`: raytraced PNG/JPEG with `--side`, `--background`, `--quality`, `--preset`, `--zoom`, `--pan`, `--pivot`, `--rotate`, `--perspective`, `--floor`, `--light-*`, `--use-board-stackup-colors`. Arrived in **9.0** (absent from 8.0 docs).

**Not there on 10.0 or master**: no `dsn`/`specctra` export, no `ses` import, no netlist-import-into-board, no autoroute, no DRC-rule editing. Master adds `api-server`, top-level `export bom`, `pcb export png`, `pcb export stackup`, `pcb/sch/fp/sym diff`, `gerber convert png|diff|info`, `git-mergedriver`/`mergetool`, `sch import`.

Jobsets: `.kicad_jobset` = job list + outputs (folder or zip), covering every export, BOM, DRC/ERC, plus copy/execute jobs; `kicad-cli jobset run -f <file> [--output NAME] [--stop-on-error]`. This is the one-command fab export.

## 5. File formats as the automation surface

| File | 10.0 branch | master (2026-09-08) |
|---|---|---|
| `.kicad_pcb` `SEXPR_BOARD_FILE_VERSION` | **20260206** | 20260831 (custom user properties; via stacks; via stitching; geometric constraints) |
| `.kicad_sch` `SEXPR_SCHEMATIC_FILE_VERSION` | **20260306** | 20260830 |
| `.kicad_sym` `SEXPR_SYMBOL_LIB_FILE_VERSION` | **20251024** | 20260830 |

Specs: https://dev-docs.kicad.org/en/file-formats/sexpr-pcb/index.html, https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/index.html. Auto-upgrade: modern versions read earlier formats and write only the current one; `kicad-cli pcb|sch|fp|sym upgrade` does it explicitly. Netcodes are no longer written (20251028) — a writer should not emit them.

Python read/write libraries:

| Library | Latest | Last push | Verdict |
|---|---|---|---|
| kiutils | 1.4.8, 2024-02-02 | 2024-07-10 | "KiCad 6.0 and up"; unmaintained, predates 8/9/10 tokens |
| kicad-skip | 0.2.5, 2024-02-16 | 2024-05-26 | schematic s-expr wrapper; stale |
| kicad-sch-api (circuit-synth) | 0.5.6, 2025-11-19 | 2025-12-05 | writes .kicad_sch byte-for-byte; verified on 7/8 |
| **kicad-tools** (rjwalters) | 0.20.0, 2026-08-07 | 2026-09-09 | agent-oriented parse/modify sch+pcb "8.0+", A* router, pure-Python DRC/ERC, MCP |
| kicad-sym (Diode) | 0.5.3, 2026-08-14 | active | symbol s-expr helper from Zener |
| kicad-library-utils `kicad_sym.py` | — | repo **archived 2026-08-29** | reference symbol parser; frozen |
| sexpdata | 1.0.2 | — | generic tokenizer; fine |

No third-party library tracks the 10.0 format explicitly; all rely on KiCad's tolerant loader. **Every generated file must be round-tripped through `kicad-cli … upgrade`/`erc`/`drc` to prove it parses.**

## 6. Schematic authoring without a schematic API

| Tool | Output | Real .kicad_sch with placed symbols + wires? |
|---|---|---|
| SKiDL 2.3.0 (2026-07-28) | netlist, XML, SPICE, .kicad_pcb, `generate_schematic()` | Yes, KiCad 6–10; force-directed placement + routing; maintainer says cleanup needed |
| atopile 0.15.8 (Python 3.14) | .kicad_pcb (LayoutSync), BOM, mfg-data, STEP/GLB | **No** schematic step in its build pipeline |
| Zener / `pcb` (Diode) | `pcb layout` → .kicad_pcb (KiCad 10.x required); `pcb import` reads a schematic | README says layout only; report 3 found a `pcb-kicad-sch` crate and changelog entries for deterministic schematic placement — **verify by running before relying on it** |
| tscircuit / circuit-json-to-kicad | .kicad_sch (symbols, placement, wires, hierarchical sheets), .kicad_pcb, .kicad_pro | Yes; target format version undocumented |
| circuit-synth 0.12.1 | .kicad_sch + unrouted .kicad_pcb | Yes, on kicad-sch-api (8.0+) |
| JITX | commercial; exports KiCad | Yes per vendor |
| kicad-tools | block-based schematic generation | Yes (8.0+) |

**Netlist → board headlessly on 10.x: no CLI or IPC path.** Options: GUI "Update PCB from Schematic" (F8), or write footprints + nets into the .kicad_pcb directly (what atopile/Zener/tscircuit/SKiDL do). Master's `ImportNetlist` closes this in 11.

## 7. Placement and routing

- **No autorouter in KiCad**; push-and-shove is not scriptable (only `InteractiveMoveItems` and unstable `RunAction`). Autoplacer exists in GUI, unexposed.
- **Freerouting v2.4.1 (2026-09-03)**, Java 25, CLI/REST/GUI share one pipeline: `java -jar freerouting.jar -de in.dsn -do out.ses -mp N -mt N -oit 0.1 -inc GND,VCC -us greedy|global|hybrid --gui.enabled=false --router.via_costs=… --router.layers.routable=…`. Known issue: KiCad DSN exports omit board-edge clearance → `--router.copperToEdgeClearanceUm=500`. Python SDK `freerouting-client`; MCP server.
- Freerouting's KiCad plugin: SWIG-bound, breaks at 11 (issue #787). **DSN export today = SWIG `ExportSpecctraDSN` or GUI menu; no `kicad-cli pcb export dsn`** — an own DSN writer is required.
- DeepPCB plugin: SWIG action plugin, cloud, credits.

## 8. 3D

- Model resolution: `(model "${KICAD10_3DMODEL_DIR}/Lib.3dshapes/Name.wrl")`; KLC F9.3 requires a model path even when no model exists — **a .kicad_mod model reference is not evidence a model exists**.
- `kicad-cli pcb render` (raytraced) and `pcb export step|glb|stl|brep|ply|xao|vrml` with `--subst-models`, `--no-dnp`, `--include-tracks/pads/zones/silkscreen/soldermask`, `--net-filter`, `--component-filter`. Master adds extruded bodies from 2D outlines for parts without STEP.
- Coverage fraction: no official number; 10.0 release lists "1,216 new footprints, 386 new 3D models, 78% of footprints generated from data". Measure per BOM.

## 9. DRC/ERC as code

- `.kicad_dru` beside the project: `(version 1)(rule NAME (layer …)(severity …)(condition "…")(constraint TYPE …))`. 10.0 has a graphical rule editor writing the same file.
- Constraint types: `annular_width, assertion, bridged_mask, clearance, connection_width, courtyard_clearance, creepage, diff_pair_gap, diff_pair_uncoupled, disallow, edge_clearance, hole_clearance, hole_size, hole_to_hole, length, min_resolved_spokes, physical_clearance, physical_hole_clearance, silk_clearance, skew, solder_mask_expansion, solder_paste_abs_margin, solder_paste_rel_margin, text_height, text_thickness, thermal_relief_gap, thermal_spoke_width, track_angle, track_segment_length, track_width, via_count, via_dangling, via_diameter, zone_connection`. **Creepage** since 9.0 (`(constraint creepage (min 5mm))`) — slow with complex NPTH slots, ignores rule-area conditions.
- Expression functions: `enclosedByArea, existsOnLayer, fromTo, getField, hasComponentClass, hasExactNetclass, hasNetclass, inDiffPair, insideArea, insideCourtyard/Front/Back, intersectsArea, intersectsCourtyard/Front/Back, isBlindBuriedVia, isMicroVia, isPlated, memberOf, memberOfFootprint, memberOfGroup, memberOfSheet…`; properties `A.Type, A.Layer, A.NetName, A.NetClass, A.Pad_Type, A.Hole_Size_X/Y, A.Component_Class, A.Do_not_Populate, A.Reference, A.Value…`; `fromTo('U1.A1','J2.3')` for length/skew.
- Net classes in `.kicad_pro` JSON `net_settings.classes[]` (`clearance, track_width, via_diameter, via_drill, diff_pair_gap, diff_pair_width, diff_pair_via_gap, bus_width, wire_width`) + `netclass_assignments`/patterns; minimum constraints in `board.design_settings.rules` — JSON is the only headless write path on 10.x.
- JLCPCB publishes no `.kicad_dru`; community sets: labtroll/KiCad-DesignRules, ziteh/kicad-design-rules, Cimos/KiCad-CustomDesignRules, tinfever (4-layer, PASS/FAIL test boards).

## 10. AI / MCP for KiCad already existing

| Project | Transport | Authoring? | Activity |
|---|---|---|---|
| lamaalrajih/kicad-mcp (516★) | files + kicad-cli | read-only | 2025-10-17 |
| mixelpixx/KiCAD-MCP-Server (2,154★) | SWIG + experimental kipy | 233 tools incl. schematic via s-expr injection, Freerouting, JLCPCB catalog; successor Konnect (Rust, AGPL) | 2026-09-06 |
| oaslananka/kicad-mcp-pro (v3.34.0) | kicad-cli + IPC | sch/PCB edit tools; "first-pass, not sign-off" | 2026-09-09 |
| kicad-mcp on PyPI 0.1.6 | kipy | PCB | 2026-04 |
| Finerestaurant/kicad-mcp-python | kipy | PCB only | 2025-07 |
| rjwalters/kicad-tools MCP | files | sch blocks, A*, DRC/ERC | 2026-09-09 |
| circuit-synth / kicad-sch-mcp | files | sch + unrouted PCB | 2026-03 |
| atopile MCP | own | .ato → .kicad_pcb | 2026-06 |
| Zener/pcb skill | own | .zen → .kicad_pcb | 2026-09 |
| Freerouting MCP | REST | routing only | 2026 |

No Anthropic-published KiCad plugin. Hackaday (2026-09-05) on EEBench: "schematic generation remains problematic — open circuits, components connecting nowhere".

## What this means for an agent architecture

**Durable foundation: (b) direct s-expression authoring + `kicad-cli` verification.** Works on 10.0.6 today, survives 11.0 unchanged, headless/CI-able, and is what every shipping code-to-KiCad tool does. Its weakness (no in-app engine for connectivity, zone fill, DRC) is exactly what `kicad-cli` provides read-only. Pattern: *write files → ask KiCad to judge them → read the JSON report back*, never trusting the writer.

**(a) Live IPC is a tactical add-on.** On 10.x: PCB-only, GUI-only, no DRC, no plot, no netlist import, no min rules, no schematic. Unique value: `RefillZones`, `GetConnectedItems`, `GetPadShapeAsPolygon`, netclass read/write, `InteractiveMoveItems`, and the `SaveDocumentToString`/`ParseAndCreateItemsFromString` round-trip while the user has the board open. Design the IPC layer as an accelerator over the same file-level intent model, so 11.0 adds speed without changing what the agent expresses.

**(c) SWIG is end-of-life.** Only two uses with no other headless route on 10.x: `ExportSpecctraDSN`/`ImportSpecctraSES` and `pcbnew.LoadBoard` inspection. Wrap behind swappable interfaces.

| Stage | files + kicad-cli | IPC 10.x | IPC 11 | SWIG 10.x |
|---|---|---|---|---|
| Schematic draw | **Yes** (only path); verify with `sch erc` + netlist diff | No | create/update implemented, unreleased | No |
| Netlist → board | write footprints/nets into .kicad_pcb | No | `ImportNetlist` | Yes |
| Placement | write `(at x y rot)` | `UpdateItems`, `InteractiveMoveItems` | same + headless | `SetPosition` |
| Routing | write segments/vias; Freerouting via own DSN | create tracks/vias; `RefillZones` | same + headless | DSN/SES round-trip |
| Rules / netclasses | `.kicad_pro` JSON + `.kicad_dru` | netclasses yes; min rules no | `Set*DesignRules` | partial |
| DRC / ERC | **Yes** (JSON) | No | still no | brittle |
| Export | **Yes** (`export *`, `jobset run`) | No | `RunBoardJobExport*` | brittle |
| 3D render | **Yes** (`pcb render`) | No | job | No |

**Gaps no path fills today:** no scriptable interactive router or autoplacer inside KiCad; no headless Specctra export from KiCad itself; no DRC/ERC through the API even on master; no published 3D-model coverage figure; no Python file library that explicitly tracks the 10.0 format tokens.
