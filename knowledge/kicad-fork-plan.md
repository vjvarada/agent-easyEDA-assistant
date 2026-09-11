# KiCad fork — research verdict and execution plan (2026-09-09)

Written after three parallel research passes (~790k tokens, ~460 tool calls, primary sources only) plus an inventory of this repo. The three full reports are in `knowledge/kicad-research/` — cite them, do not re-derive them:

- `01-kicad-automation-surface.md` — KiCad versions, IPC API, kicad-cli, file formats, DRC-as-code, 3D
- `02-jlcpcb-lcsc-integration.md` — LCSC library import, live stock, fab output, CPL rotation, 3D models, ordering
- `03-agents-dsls-routing.md` — existing KiCad agents/MCPs, code-first DSLs, placement/routing engines, benchmarks, adopt-vs-build

Prior evaluation (memory `kicad-vs-easyeda-eval-2026-07`, 2026-07-20) is superseded by this file where they differ; its recommendation ("agent → files → kicad-cli verify, not a live-GUI driver") is confirmed.

---

## 0. Verdict (BLUF)

**Yes — fork to KiCad, and do it files-first.** The right architecture is: the agent **writes `.kicad_sch` / `.kicad_pcb` / `.kicad_pro` / `.kicad_dru` directly**, asks **`kicad-cli`** to judge them (ERC, DRC with schematic parity, netlist, Gerber/drill/pos/BOM, raytraced 3D render, STEP), and uses the **IPC API (`kicad-python` 0.8.0) only as a live accelerator** when the user has the PCB open. This works on today's stable (KiCad 10.0.6, 2026-08-29), needs no plugin, is fully headless, and is exactly what every shipping code-to-KiCad tool does (atopile, Zener, tscircuit, SKiDL, Konnect). It also survives KiCad 11 (Feb 2027) unchanged, and 11 will only *add* speed (headless `api-server`, schematic write API, `ImportNetlist`, export jobs).

**What we gain over EasyEDA Pro:** a deterministic, versionable, diffable design that we can regenerate and verify without a running app; DRC/ERC as JSON from the real engine; custom DRC rules as code (`.kicad_dru`, incl. creepage — EasyEDA has none); scriptable raytraced 3D and STEP; footprints that ship courtyards and fab bodies (half of `pcbmetrics.py` disappears); symbol pin geometry readable from the library file (no live measurement of 40 symbols per board); one-command fab export via jobsets; no permission-gated API, no "write reported success then reverted" class of bug.

**What we lose, and what replaces it (full matrix in §3):** vendor-verified symbol/footprint/3D per LCSC part → community converters (JLC2KiCadLib 1.3.1, easyeda2kicad 1.0.1) **plus a validator we must build**; the authoritative in-app Basic/Extended + live stock read (`getByLcscIds`) → the JLCPCB parts mirror (already installed as the `jlcpcb-parts` MCP) for search plus a per-code live web check at BOM freeze; the live schematic bridge → file writes while the sheet is closed (until KiCad 11); one-click ordering → none (JLCPCB has no public order API for KiCad either; upload stays manual, which is also the safer default).

**How much of this repo carries over:** of 62 Python tools (28k lines), **26 are already fully offline** (they read JSON snapshots and plans) and port with a new snapshot producer and a unit change; **~30 touch the bridge only through a handful of read/write patterns** that become a file-document layer; **6 are EasyEDA-specific and are dropped or rewritten** (`edabridge`, `edaapi`, `edacheck`, `schsource`, `uidsync`, `schartwork`). All of `knowledge/` (6.5k lines of SOPs, rules-index, blocks, component-layout-rules) is tool-agnostic and carries over verbatim except `easyeda-pro-automation.md` and `eagle-migration.md`.

**Recommendation on sequencing:** build on KiCad 10.0.6 now on a `kicad` branch of this repo with a backend seam, prove it on the small board (`n600-fan-controller`), then decide fork-vs-monorepo (§8). Do not wait for KiCad 11 and do not build on SWIG `pcbnew` (deleted from master 2026-03-22).

---

## 1. Where the seam is (repo inventory)

Every bridge-coupled script talks to EasyEDA through one of five patterns. Each has a direct file-level equivalent in KiCad:

| Pattern (EasyEDA) | Scripts | KiCad equivalent |
|---|---|---|
| **Read the whole document** (`getDocumentSource`, chunked `getAll`/`get` pad/line/via scans → `.tmp/all-pads.json`, `.tmp/live-geom.json`) | placescore, routability, routecheck, dsngen, fillcheck, netrules, schsync, pcbmetrics | parse `.kicad_pcb` / `.kicad_sch` once; emit the **same snapshot JSON** the offline scripts already consume |
| **Read library metrics live** (`lib_Device.getByLcscIds`, place-measure-delete on a scratch sheet, `lib_Footprint.openInEditor` for bodies) | schlayout `--measure`, schplan, pcbmetrics `measure`/`bodies` | parse `.kicad_sym` (pins, body bbox) and `.kicad_mod` (pads, `F.CrtYd`, `F.Fab`, model) — **no live app needed** |
| **Write primitives** (`create`/`modify`/`delete` on components, lines, vias, pours, strings, attributes) | schgen, pcbplace, tracegen, coppergen, stitchvias, outlinegen, blockframes, silkname, netmove, ncflag, schdatasheet | write the s-expression file (atomic replace, UUIDs preserved); optionally push the same edit over IPC when the PCB is open |
| **Ask the engine** (`getNetlistFile PADS`, `pcb_Drc.check`, `getGerberFile/BomFile/PickAndPlaceFile`) | schlint, ncflag, mfgexport, boardstate gates | `kicad-cli sch export netlist`, `sch erc --format json`, `pcb drc --schematic-parity --format json`, `pcb export gerbers/drill/pos`, `sch export bom`, `jobset run` |
| **Document/tab control** (`openDocument`, `activateDocument`, `getCurrentDocumentInfo`, checkpoints via `setDocumentSource`) | boardstate, edacheck, schwatch, netmove, uidsync | none needed: the file *is* the document. Checkpoint = copy the file (or git). "Which document is active" becomes "which file path" — the board-identity trap goes away |

The 26 offline scripts (`blocks, circuitcheck, decappull, dsrules, escapecheck, gridroute, groupcheck, learnplace, passalign, pcbfloor, pcblayout, pcbneat, plancheck, refcite, rowlay, rules, schcheck, schlive, schpreview, schreview, servescheck, spreadergen, tryplace, viaspace, xtalcheck`) never see the app. Their inputs are `boards/<b>/{plan,ir,pcbplan,placement-intent,netclasses,passive-banks}.json`, `cache/{symbol-metrics,footprint-metrics,footprint-transform}.json`, `.tmp/all-pads.json`, `.tmp/live-geom.json`. **Keep those schemas, change the producers, and the solvers and gates come along for free.**

The preview server (`preview/src/{bridge,extract}.ts`) extracts over the bridge into a `RawPcb` model; its renderer is bridge-agnostic. Only `extract.ts` changes (parse the file instead).

---

## 2. Target architecture

```
                 boards/<b>/plan.json, pcbplan.json, netclasses.json, placement-intent.json   (unchanged, coordinate-free)
                                   │
       schlayout ──► ir.json ──► schgen-k ──► <board>.kicad_sch ──► kicad-cli sch erc / export netlist ──► schlint (verify)
                                   │                 ▲ file watcher (mtime+hash) replaces schwatch polling
       pcblayout/pcbfloor/pcbopt ──► pcbplace-k ──► <board>.kicad_pcb ◄──► [optional] kicad-python IPC while pcbnew is open
       netrules-k ──► <board>.kicad_pro (net_settings, design_settings.rules) + <board>.kicad_dru
       tracegen/coppergen/stitchvias/outlinegen ──► segments/vias/zones/Edge.Cuts in .kicad_pcb
       dsngen-k ──► board.dsn ──► Freerouting 2.4.1 CLI ──► board.ses ──► sesimport-k (write tracks) [BUILD: no headless SES import in KiCad]
                                   │
       kicad-cli pcb drc --schematic-parity --refill-zones --format json   ──► drcgate (parse JSON, map to our severities)
       kicad-cli jobset run (gerbers+drill+pos+bom) ──► cplfix (rotation guard, column rename, live BOM check) ──► outputs/<b>/export-<date>/
       kicad-cli pcb render / export step / export svg ──► preview panel + in-chat PNGs
```

Three new core modules replace `edabridge.py` / `edaapi.py`:

1. **`kicaddoc.py`** — the s-expression document layer. Parse to a lossless tree (keep unknown tokens, comments, ordering), typed accessors for the objects we touch (symbols, wires, labels, junctions, no-connects, sheets; footprints, pads, segments, arcs, vias, zones, gr_lines, text), atomic write (temp + fsync + rename), UUID preservation, format-version emitted = the one KiCad 10.0.6 writes (`.kicad_sch` 20260306, `.kicad_pcb` 20260206, `.kicad_sym` 20251024). **No third-party library tracks the 10.0 tokens** (kiutils and kicad-skip stopped in 2024; kicad-sch-api verified on 7/8 only), so we own this, thin, with `sexpdata` as the tokenizer. Every write is followed by `kicad-cli <type> upgrade --force`-style round-trip in tests to prove KiCad parses it.
2. **`kicadcli.py`** — typed wrapper over `kicad-cli`: erc/drc (JSON parsed into our finding model), netlist (parsed into `{net:[DES.PIN]}` — the same dict `schlint` compares today), exports, render, jobset. Locates the binary (`C:\Program Files\KiCad\10.0\bin\kicad-cli.exe`), pins and asserts the version.
3. **`kicadipc.py`** — optional accelerator on `kicad-python` 0.8.0: detect a running pcbnew with the API enabled, `RefillZones`, live `UpdateItems` for moves (so the user sees pcbplace/decappull results instantly), `GetSelection` (read what the user has selected — a co-pilot signal we never had), commits for undo. Every IPC write is mirrored to the file model, so the file stays truth. If pcbnew is not running the tool falls back to file write + "reopen/revert" instruction. Pin `kicad-python` to the installed KiCad patch (the API grows inside 10.0.x).

Unit contract: **millimetres everywhere internally** (KiCad native). The EasyEDA fork's mil/10-mil mixes go away; the placement scorers already work in mm. Schematic grid = 1.27 mm (50 mil) — the solver's "5 unit" snap becomes 1.27 mm.

---

## 3. Parity matrix vs EasyEDA Pro

| Capability today (EasyEDA path) | KiCad path | Status |
|---|---|---|
| Part by LCSC code, symbol+footprint+3D vendor-verified (`lib_Device.getByLcscIds`) | `JLC2KiCadLib 1.3.1` (MIT; applies 3D translation; STEP default; `${KIPRJMOD}` paths) into `boards/<b>/lib/`, cross-checked by `easyeda2kicad 1.0.1` run as a subprocess (AGPL — never import it); **`fpvalidate.py` (BUILD)** compares pad count/numbers/extents vs the EasyEDA `packageDetail` JSON, checks courtyard presence, 3D bbox vs pads, SMD/THT attribute, silk-over-pad | **Degraded → recoverable.** The data source is the same EasyEDA JSON EasyEDA Pro uses; the risk is the converter, and the validator closes it |
| Live stock / price / Basic-Extended | search: `jlcpcb-parts` MCP (586k parts, jlcparts mirror — **refresh it, currently 53 days old**) + tscircuit `jlcsearch` for `is_preferred`; truth at BOM freeze: per-code call to `easyeda.com/api/products/{code}/components` (returns `lcsc.stock/price`, `jlcOnSale`, `SMT`) throttled ≤1/3 s; optional: apply for the official JLCPCB Components API (gated on order history) | **Equivalent for decisions**, with the mirror-vs-live split made explicit (it was already true in EasyEDA: the SQLite lagged `getByLcscIds`) |
| Parts picked inside the editor | Phase-2 build: a `.kicad_dbl` (ODBC SQLite) view over `components.sqlite` so KiCad's symbol chooser shows stock and class as columns; no existing project does this | Gain once built; not needed for the agent path |
| Schematic drawn by API on the live sheet | write `.kicad_sch`; verify with `sch erc` + netlist diff; user opens/reverts in eeschema | **Degraded until KiCad 11** (no live sheet co-editing; file-watch co-editing instead, which is *more* robust than hash polling) |
| PCB placed/routed by API live | write `.kicad_pcb`; when pcbnew is open, IPC mirrors the edit instantly | Equivalent, and headless |
| Autorouter | built-in EasyEDA router was UI-only anyway; Freerouting is already our scripted path; DSN needs our own writer (no `kicad-cli` DSN) and **SES import must be built** (no headless path in KiCad 9/10) | Equivalent; `dsngen.py`/`sesimport.py` already exist here and port |
| DRC | `kicad-cli pcb drc --schematic-parity --severity-all --format json` — real engine, headless, JSON; plus `.kicad_dru` custom rules incl. **creepage** (EasyEDA has no creepage DRC) | **Gain** |
| ERC / unused-pin flags | `kicad-cli sch erc --format json`; no-connect = a `(no_connect (at x y))` object in the file — `ncflag.py` becomes trivial | Gain |
| Net classes / rules | `.kicad_pro` `net_settings.classes[]` + patterns, `board.design_settings.rules`, `.kicad_dru`; IPC can set netclasses live | Gain: `createNetClass` was a silent no-op in EasyEDA |
| Gerber + BOM + CPL | `kicad-cli pcb export gerbers/drill/pos` + `sch export bom` via a `.kicad_jobset`; `cplfix` renames columns, `Top/Bottom`, applies **guarded** rotation deltas (port of `mfgexport.py --rot`), live-rechecks stock/class; **field convention `LCSC Part #`** | Equivalent. Rotation: JLCPCB documents no convention; the two community DBs contradict each other (`^SOT-23` 180 vs −90). Converted-from-EasyEDA footprints are in JLCPCB's own orientation, so the expected delta is 0 — **verify with a 3-part test-order preview before trusting it (E7)** |
| 3D view of whole board | `kicad-cli pcb render --quality high --floor --perspective` (raytraced PNG), `export step/glb`; models = STEP AP214 from EasyEDA's own model endpoint | **Gain** (scriptable, in-chat PNGs) — with a per-BOM model-presence audit, since a `.kicad_mod` model path is not evidence a file exists |
| Order placement (`placePcbOrder`) | none; deep-link to upload page; JLCDFM upload manual | Lost, by design acceptable (was never to be automated without per-order confirmation) |
| Schematic screenshot for review | `kicad-cli sch export svg` (no PNG) → PyMuPDF raster; our `schpreview`/`schlive` SVG stay | Equivalent |
| Board identity / two-window traps / permission-gated nulls / write-then-revert | gone — files | Gain |

---

## 4. Contracts that must be re-verified by experiment before any solver is ported

Every non-obvious EasyEDA fact in CLAUDE.md was learned by running an experiment against the real app. KiCad needs the same seven, run in Phase 0 and written into `knowledge/kicad-semantics.md`:

- **E1 — Wire connectivity physics.** In KiCad, do wires connect when (a) endpoints coincide, (b) an endpoint lands mid-segment of another wire without a `(junction)`, (c) two collinear wires overlap, (d) wires cross? Does a `(label)` attach anywhere along a wire or only at its anchor? Do same-named local labels merge across a sheet, and global labels across sheets? Prove each with a 3-part file and `kicad-cli sch export netlist`. The `wire_merge_lint` rule (endpoint-touch/collinear = MERGE) is expected to hold; the junction requirement is expected to differ.
- **E2 — Coordinate frames.** `.kicad_sym` pins are y-up in library space and flipped when instanced; `.kicad_sch` and `.kicad_pcb` are y-down mm; symbol `(at x y rot)` + `(mirror x|y)` order of operations; footprint pad `(at x y rot)` is relative to the footprint and pad rotation is absolute-in-file. Fit the transform the way `pcbmetrics probe` did (probe with a rotated/mirrored part, read back pin/pad world coords from `kicad-cli` netlist + a DRC-marker trick or from IPC `GetPadShapeAsPolygon`).
- **E3 — Write round-trip.** Hand-write a minimal `.kicad_sch` and `.kicad_pcb` with our writer; `kicad-cli sch erc`, `pcb drc`, open in the GUI, save, diff. Establish which tokens KiCad rewrites (so our differ ignores them) and that netcodes must not be emitted.
- **E4 — IPC while open.** With pcbnew open on the file: `UpdateItems` on a footprint position, `RefillZones`, `SaveDocument`; then confirm the file on disk matches our model. Also: what happens when *we* write the file while pcbnew has it open (expect: no auto-reload; user must File → Revert). This determines the co-editing rules.
- **E5 — Converter fidelity.** Convert 10 parts already on stratos2 (0402, 0.4 mm QFN-60, USB-C, CR2032 holder, MAX-M10S module, crystal, TH header) with both converters; diff pads against the EasyEDA `packageDetail` JSON and against our existing `cache/footprint-metrics.json` (measured live from EasyEDA — a free oracle we will not have later, so **run this before leaving EasyEDA**). Check the 3D bbox against the pads for the PTH-offset defect class.
- **E6 — Zone fill headless.** `kicad-cli pcb drc --refill-zones` fills zones during DRC; confirm the fill is saved back (it is not — DRC is read-only) and decide the fill path: IPC `RefillZones` when open, otherwise accept unfilled zones in the file and let DRC/Gerber export fill on the fly (`gerbers` plots with the saved fill — **verify whether export refills**).
- **E7 — CPL rotation of converted footprints.** Three known parts (SOT-23, QFN, a polarised cap) placed at 0°, exported through `pos`, uploaded to JLCPCB's order preview; read the pin-1 dot. This calibrates whether the delta for EasyEDA-derived footprints is 0 and whether a regex DB must be **disabled** for them (a `^SOT-23` rule firing on `SOT-23-3_L2.9-W1.3-…` would introduce the error it exists to fix).

---

## 5. JLCPCB / LCSC stack (what to adopt, what to build)

Adopt (with pinned versions):

| Layer | Tool | Notes |
|---|---|---|
| LCSC → symbol/footprint/3D | **JLC2KiCadLib 1.3.1** (PyPI 2026-08-24, MIT) primary; **easyeda2kicad 1.0.1** (2026-04-06, AGPL) as subprocess cross-check | both hit `easyeda.com/api/...` + `modules.easyeda.com` STEP; spoofed UA; 403 incidents recorded — cache raw JSON per code in `.tmp/`, resume on ban, like `schartwork.py` already does |
| Parts search | `jlcpcb-search-mcp 1.2.1` (installed) | `refresh_database` first; add `jlcsearch.tscircuit.com` for `is_preferred` (the local schema has only `basic`) |
| Per-code live truth | `easyeda.com/api/products/{code}/components` (+ `cart.jlcpcb.com/.../getComponentDetail` for library type) | at BOM freeze only, ≤1 call/3 s, expect class flips vs the mirror |
| Fab files | `kicad-cli` 10.0.x via a committed `boards/<b>/jlcpcb.kicad_jobset` | Protel ext default, X2 + netlist on, `--subtract-soldermask`, drill Excellon mm absolute alternate-oval, pos csv mm both sides `--exclude-dnp`, bom `--fields "Value,Reference,Footprint,LCSC Part #" --labels "Comment,Designator,Footprint,JLCPCB Part #"` |
| Rotation data | Fabrication-Toolkit `transformations.csv` and matthewlai `cpl_rotations_db.csv` **as data files only** | plus a per-footprint `JLCPCB_CORRECTION`-style field; applied by our guarded pass, never by their SWIG plugins |
| DRC rules | one community `.kicad_dru` set (tinfever's 4-layer set ships PASS/FAIL test boards) as the JLC capability floor; house rules (`house-rules-fracktal.md`) layered above | our `netclasses.json` compiles into `.kicad_pro` + `.kicad_dru` |
| DFM | JLCDFM upload (manual) | no API |

Build: `libfetch.py` (per-code fetch → project libs + `LCSC Part #` field + raw-JSON cache), `fpvalidate.py`, `cplfix.py` (port of the `mfgexport.py` rotation guard), `bomcheck.py` (BOM-freeze live re-check; Basic/Extended/Preferred; stock ≥ qty × margin), `model3d-audit` (every footprint's model path resolves; bbox vs pads), and later the `.kicad_dbl` chooser bridge.

Avoid as dependencies: kicad-jlcpcb-tools, Fabrication Toolkit, KiBot, KiKit plugins, Freerouting's KiCad plugin, DeepPCB plugin — all SWIG-bound, all dead at KiCad 11.

---

## 6. Script-by-script port map

Verdict key: **KEEP** (unchanged or unit-only), **PORT** (same logic, new producer/writer), **REWRITE** (same purpose, different mechanism), **DROP**, **BUILD** (new).

| Script | Verdict | What changes |
|---|---|---|
| `edabridge.py`, `edaapi.py`, `edacheck.py` | DROP → BUILD `kicaddoc.py`, `kicadcli.py`, `kicadipc.py`, `kicadcheck.py` | kicadcheck walks: kicad-cli present+version → project files parse → libs resolve → 3D models resolve → Freerouting → IPC reachable (optional) |
| `schsource.py`, `uidsync.py`, `schartwork.py` | DROP | document-source hacks and symbol-artwork scraping are unnecessary: the `.kicad_sym` *is* the artwork |
| `boardstate.py` + `board-creation` skill | KEEP (gate commands re-pointed) | stages/handoffs unchanged; "activate the SCH/PCB tab" step deleted |
| `rules.py`, `blocks.py`, `circuitcheck.py`, `dsrules.py`, `refcite.py`, `dsdb.py`, `datasheet.py` | KEEP | tool-agnostic; dsdb's LCSC→datasheet resolution unchanged |
| `schlayout.py` | PORT | symbol metrics from `.kicad_sym` (pins + body bbox) instead of `--measure` live; grid 1.27 mm; `SYS:` pseudo-ids → KiCad power symbols / our own `agent.kicad_sym` |
| `schplan.py` | PORT | `--live` LCSC resolution → lib presence check + `libfetch` |
| `schgen.py` | REWRITE (writer) | emit `.kicad_sch`: `lib_symbols` cache, `(symbol ... (property "Reference"/"Value"/"Footprint"/"LCSC Part #"))`, wires, `(label)` for nets, `(global_label)`/power symbols for rails, `(junction)` where E1 says so, `(no_connect)`. Designator forcing and net-label hiding disappear (no auto-annotation in a file; labels are explicit objects). Multi-page = hierarchical sheets |
| `schlint.py` | PORT | netlist oracle = `kicad-cli sch export netlist --format kicadsexpr`; tier-2 geometric lint on the parsed file; add ERC JSON pass-through |
| `schcheck.py`, `schpreview.py`, `schlive.py`, `schreview.py` | KEEP/PORT | renderers read the file model; artwork from `.kicad_sym` graphics |
| `schsync.py`, `schwatch.py` | REWRITE | file watcher (mtime + content hash, settle window); baseline = a copy of the file; `changes` = structural diff of two parsed files keyed on UUID — the same output schema, no bridge |
| `ncflag.py` | PORT (simpler) | census from netlist + pin table; write `(no_connect)` objects; ERC JSON confirms |
| `schdatasheet.py` | PORT | set `Datasheet` property in the file |
| `netmove.py` | PORT | edit label + pin nets in `.kicad_sch`, pad nets in `.kicad_pcb`; refuses on occupied pins as today |
| `pinswap.py` | KEEP | reads the pad snapshot |
| `pcbmetrics.py` | PORT (shrinks) | `measure` = parse `.kicad_mod` pads; `bodies` = `F.Fab` outline (+ `F.CrtYd` as the vendor courtyard); `probe` re-run for E2; the "delete cache drops bodies" trap disappears |
| `placescore, routability, viaspace, escapecheck, xtalcheck, servescheck, passalign, groupcheck, fillcheck, learnplace, decappull, pcblayout, pcbfloor, pcbopt, rowlay, tryplace, pcbneat, spreadergen, gridroute, plancheck, routecheck` | KEEP (snapshot producer swapped, mm) | zero solver changes; `fillcheck` reads `(fp_poly)`/`(gr_poly)` fills and zones |
| `pcbplace.py` | PORT | write `(at x y rot)` + `(layer B.Cu)` flip; lock contract = `(locked yes)`; IPC mirror when open |
| `outlinegen.py` | PORT | `gr_line`/`gr_arc` on `Edge.Cuts` (real arcs work in files — no "arc create lies" trap); NPTH holes = footprint-less `(pad "" np_thru_hole)` inside a mounting-hole footprint |
| `blockframes.py` | PORT | `gr_rect` + `gr_text` on `User.Drawings` |
| `silkname.py` | PORT | `fp_text reference` position/size in the file |
| `netclass.py`, `netrules.py` | REWRITE (merge) | compile `netclasses.json` → `.kicad_pro` `net_settings` (classes + patterns) + `board.design_settings.rules` + `.kicad_dru` (per-net `track_width` min/opt/max, diff-pair gap, hole/edge clearances, creepage). "Router config" section becomes the Freerouting rules/flags file |
| `tracegen.py` | PORT | `(segment)`/`(via)` writes; `plancheck` unchanged |
| `coppergen.py` | PORT | `(zone ...)` with priority, thermal settings, keepouts; fills via IPC `RefillZones` or GUI |
| `stitchvias.py` | PORT | via writes; island audit via DRC JSON ("isolated copper") |
| `dsngen.py` | PORT | build DSN from the file model (already avoids `getDsnFile`); cross-check once against SWIG `ExportSpecctraDSN` on 10.x |
| `sesimport.py` | PORT → the missing piece | write SES tracks/vias into `.kicad_pcb` (no headless import exists in KiCad 9/10) |
| `mfgexport.py` | REWRITE | `kicad-cli jobset run` + `cplfix` + `bomcheck` + archive to `outputs/` |
| `preview/` | PORT `extract.ts`; add `kicad-cli pcb render`/`export svg` endpoints; consider embedding KiCanvas (MIT) for interactive view | renderer unchanged |
| `bootstrap.mjs` | PORT | also verifies KiCad 10.0.x + kicad-python pin + Freerouting |

---

## 7. Phased plan with gates

Sizes are relative (S ≈ a session, M ≈ a few, L ≈ a week of sessions). Each phase ends on a gate that must pass before the next starts.

**Phase 0 — Environment + semantics (S–M).** `winget install KiCad.KiCad` (10.0.6), `pip install kicad-python==0.8.0 JLC2KiCadLib==1.3.1 easyeda2kicad==1.0.1 sexpdata`, refresh the parts mirror, confirm Freerouting 2.3.0 + JRE 25 still run (upgrade to 2.4.1 if the DSN/SES tests want it). Run E1–E7. **Gate:** `knowledge/kicad-semantics.md` written with every experiment's file and observed result; E5 converter diff against the live EasyEDA footprint cache done while EasyEDA is still available.

**Phase 1 — Document layer (M).** `kicaddoc.py` (parse/write, lossless), `kicadcli.py`, `kicadipc.py`, `kicadcheck.py`; snapshot producers emitting `all-pads.json`, `live-geom.json`, `footprint-metrics.json`, `symbol-metrics.json`, `live.json` in the existing schemas. **Gate:** `placescore`, `routability`, `viaspace`, `xtalcheck`, `schcheck` run unmodified against a KiCad-native import of stratos2 (use `pcb import`-free route: EasyEDA Pro exports KiCad? — no; instead convert the EasyEDA BOM's parts and re-place from `pcbplan.json`) and against the n600 board; results within tolerance of the EasyEDA numbers where geometry is identical.

**Phase 2 — Library pipeline (M).** `libfetch.py`, `fpvalidate.py`, model audit, `LCSC Part #` convention, project-local `lib/` layout with `${KIPRJMOD}` paths, `blocks.py` LCSC resolution. **Gate:** all stratos2 + n600 parts fetched, validated, rendered (`kicad-cli fp export svg`, 3D render of a test board with every footprint) and eyeballed; validator finds the known defect classes on deliberately broken inputs.

**Phase 3 — Schematic pipeline (L).** `schlayout` on `.kicad_sym` metrics, `schgen-k` writer, `schlint` on `kicad-cli` netlist/ERC, file watcher, `ncflag`, `schdatasheet`, `netmove`, renderers. **Gate:** 555 example, n600, then stratos2 regenerate from their plans; `schlint expected.json --geom` 0 errors, ERC 0 errors (excluding documented exclusions), `schcheck` green, `schreview` score at parity with the EasyEDA sheet; a human opens it in eeschema and accepts it.

**Phase 4 — PCB pipeline (L).** Netlist→board writer (footprints + nets), `netrules-k` → `.kicad_pro`/`.kicad_dru`, `pcbplace-k` (+IPC mirror), `outlinegen`, `coppergen`, `tracegen`, `stitchvias`, `dsngen`/`sesimport`, `drcgate`. **Gate:** n600 placed from `pcbplan.json`, autorouted through Freerouting, DRC 0 violations from `kicad-cli pcb drc --schematic-parity`; stratos2 rev B reproduced from its committed placement (`pcbplace --dump` on the EasyEDA side, replay on the KiCad side) with DRC clean.

**Phase 5 — Manufacturing + 3D (S–M).** `jlcpcb.kicad_jobset`, `mfgexport-k`, `cplfix` (E7-calibrated), `bomcheck`, `kicad-cli pcb render` + STEP in the preview panel. **Gate:** JLCPCB order preview of n600 shows correct rotations and matched parts without manual edits; BOM live check reports class/stock for every line.

**Phase 6 — Directives + skills (M).** New `CLAUDE.md` for the branch (hard rules become: never guess a token — check the format spec / a KiCad-saved reference file; every write proven by `kicad-cli`; SWIG only behind the two wrappers), `boardstate` gates re-pointed, skills rewritten where they name `eda.*` (schematic-generation, pcb-part-swap, pcb-bulk-select; `easyeda-ui-dom` dropped), knowledge files: add `kicad-automation.md` + `kicad-semantics.md`, retire the EasyEDA-only two, regenerate `rules-index.json`. **Gate:** a fresh session on the branch takes n600 from `status` to a fab export using only the documented tools.

**Phase 7 — Second board end-to-end (L).** A new small Fracktal board (or the toolhead reference design) designed from scratch on KiCad with the co-pilot contract: user hand-places connectors and locks, hand-routes critical nets, agent does the rest, Stage G review. This is where the annealing log for KiCad starts.

---

## 8. Repo and branch strategy

Do this as a **branch `kicad` in this repo first**, not a separate repository yet:

- The shared surface is large: all of `knowledge/` (except two files), `boards/*/{plan,pcbplan,netclasses,placement-intent}.json`, the 26 offline scripts, `preview/` renderer, the `board-creation` state machine. A separate repo on day one duplicates all of it and the two copies drift within a month (this repo's own memory `one-quantity-stated-twice-always-drifts` is the rule).
- Introduce the seam as a package: `.claude/scripts/backends/{easyeda,kicad}/` each exposing the same five functions (§1: read document → snapshot, read library metrics, write primitives, ask engine, checkpoint), selected by `boards/<b>/board.json` `"eda": "kicad"`. Offline scripts import from `backends` not from `edabridge`.
- **Fork into its own repo at the end of Phase 5** if the EasyEDA line is still in active use and the two CLAUDE.md files have diverged past what one file can carry with `APPLIES-WHEN` qualifiers. If EasyEDA use stops, the branch simply becomes `main`.
- The stratos2 board stays where it is (junction into the product repo); a KiCad version of it lives beside the EasyEDA one under `hardware/design/stratos2-avionics-kicad/` until one wins.

---

## 9. Decisions needed from the user

1. **Branch-first, fork-later (§8)** — or a clean separate repo from day one despite the drift cost.
2. **Unofficial endpoints for live stock/class** (EasyEDA/JLCPCB website JSON, UA-spoofed, no terms, occasional 403) are acceptable for the BOM-freeze check — or apply for the official JLCPCB Components API now (gated on order history; Constellation/Fracktal order volume may qualify).
3. **License posture:** easyeda2kicad is AGPL — subprocess only, never imported; Konnect (AGPL) not adopted; everything else in the stack is MIT/Apache/GPL-tool-use. Confirm.
4. **KiCad 10 now vs wait for 11 (Feb 2027):** recommendation is now; the files-first design is version-proof and 11 only adds accelerators. Confirm.
5. **Which board proves Phase 3/4:** n600-fan-controller (small, cheap) — recommended — or go straight to a stratos2 replay.

---

## 10. Risks, ranked

1. **Schematic co-editing is file-based until KiCad 11.** The user must reopen/revert in eeschema after an agent write, and the agent must not write while the user has unsaved edits. Mitigation: file watcher + "sheet is dirty in eeschema?" cannot be detected from outside — so the rule is *the agent writes the schematic only at handoff points the user has agreed to*, exactly the co-pilot contract already in force.
2. **Converter fidelity.** No courtyards in EasyEDA data (synthesised), PTH 3D offsets, occasional wrong pin numbers. Mitigation: `fpvalidate.py` on every part, E5 baseline against the live-measured EasyEDA footprints before that oracle is gone.
3. **CPL rotation.** No vendor convention; contradictory DBs; regex DBs will misfire on EasyEDA-derived names. Mitigation: E7 calibration, guarded per-footprint deltas, and the order-preview check stays a mandatory human step.
4. **Owning the s-expression writer.** No maintained library tracks 10.0 tokens. Mitigation: lossless tree + conservative subset + `kicad-cli` round-trip test on every emitted file class; reference files saved by KiCad 10.0.6 checked into `tests/kicad-ref/`.
5. **Zone fills headless.** Unresolved until E6; worst case fills happen via IPC with pcbnew open, which is the normal co-pilot state anyway.
6. **Endpoint bans / mirror staleness.** Cache raw JSON per code; treat stock as advisory; live re-check only at BOM freeze.
7. **KiCad 10.0.x API drift.** kipy `versionadded` shows the IPC surface changing inside 10.0.x; pin both and record in `kicadcheck`.

---

## 11. Evidence that this architecture is the right shape

- SchGen (Microsoft, 2026-05): a compiled *relative-placement + pin-name* representation produces **82% valid / 60.5% functionally correct** schematics vs **32% / 3%** when the model emits raw `.kicad_sch` — our `plan.json → schlayout → IR → writer` split, independently validated.
- PCBWorld (2026-09 rev): engine-grounded tool loops score 0.65 Clean-Pass; Freerouting 0.80; freehand LLM geometry 0.02. Routing stays Freerouting + deterministic finishers; the model never emits coordinates.
- Every code-to-KiCad tool that ships (atopile, Zener, tscircuit, SKiDL, circuit-synth, Konnect, KiCadRoutingTools) writes files and verifies with `kicad-cli`; none of the read-only MCPs and none of the SWIG plugins is a foundation.
- This repo's own history: the hardest EasyEDA lessons (write-then-revert, permission-gated nulls, board identity, tab context, hash-polling a live document, `createNetClass` no-op, arc create lies) are all *live-app* failure classes. A file is not permission-gated, does not lie about what it contains, and diffs.

---

## 12. Status (updated 2026-09-10)

**Composed placement (2026-09-11 night):** the user's second verdict on the n600 render was still
"untidy", and the diagnosis was that a cost minimiser cannot produce what a professional board is
made of -- a straight power bar, stamped repeated blocks, aligned rows, connectors on edges with the
outline drawn round the content. `pcbcompose.py` now does exactly that (rigid tiles, power spine, control
shelf, twins stamped, 0.5 mm grid; rotation by rat's nest + board area) and replaces pcbfloor+pcbopt in
`autolayout_k` (`--legacy-floor` keeps the old path); `tidyscore.py` turns the by-eye judgement into six
numbers and `placetest --place-only` holds them. n600: 117 x 65 mm, placescore PASS, rows 100 %, twins
0.0 mm, spine 0 reversals, HPWL 743 vs 820 mm for the minimiser. The rotation-convention trap found on the way
(a rigid rotation must use the pad transform, not a fixed matrix) is in the pcbcompose row of
`.claude/scripts/AGENTS.md`. Routing resumes on this placement.

**Automatic layout engine (2026-09-11):** `autolayout_k` runs the whole layout after the user's locked
parts: rip-up (pipeline locks removed, human locks kept) -> `pcblayout --own-block` -> `pcbfloor` with
power-flow ranks, connector edge bands and matched repeated blocks -> `pcbopt --rotate` with block
cohesion, net-separation margin and routing feedback -> outline fitted -> gates -> `fanout_k` escape
stubs -> Freerouting per class (power nets first at a pad-entry-capped width, locked; per-class
vias) -> `powerpoly_k` polygons + plane pours -> `gndvias_k` -> leftovers -> stitch, silk, DRC ->
`route-score.json` / `route-feedback.json`. The user's verdict on the first renders was that the
PLACEMENT read badly, and that was right: the fixes that made it read like the circuit are in
`.claude/scripts/AGENTS.md` (placement engine row). Routing is parked until the placement reads well.

**Streamlining pass (2026-09-10 pm):** shared `kicadboard.py` (net names, net matching, copper
layers, insertion point, project readers, `drc_hard`) replaces 6+5+2+2+4 duplicated helpers;
`pcbgen_k` refuses to overwrite an existing board without `--force` and exits 1 on parity issues;
`mfgexport_k` no longer double-counts unconnected/parity items; `freeroute_k` keeps the previous
`.ses` as `.ses.prev`; `schgen_k` stamps `baseline.json` with `verified`; every script sets UTF-8
stdout. `kicadtest.py` 20/20 after the pass. Owner gates moved into a fail-closed `PreToolUse`
hook (`.claude/hooks/plan-guard.mjs`, from vjvarada/coding-agent-setup); CLAUDE.md shrank from
120 KB to ~41 KB with the per-file/per-script contracts in `knowledge/AGENTS.md` and
`.claude/scripts/AGENTS.md`.

| Phase | State | Evidence |
|---|---|---|
| 0 Environment + semantics | **done** (E7 CPL rotation pending a test order) | `knowledge/kicad-semantics.md`; KiCad 10.0.6 via winget; kicad-python 0.8.0 (protobuf ≥ 5.29.6); JLC2KiCadLib 1.3.1; easyeda2kicad 1.0.1 |
| 1 Document layer | **done**: read/write, snapshots, `kicadcheck`, `schwatch_k` file watcher | `kicaddoc`, `kicadcli`, `kicadsch`, `kicadpcb`, `kicadsnap`; `placescore --from` PASS on a KiCad snapshot |
| 2 Library pipeline | fetch/metrics/tables, `fpvalidate_k` (pins vs pads, courtyard, 3D, EasyEDA cross-check), `bomcheck_k` (mirror stock/basic/price) **done**; live stock check = user decision | `kicadlib.py`; `boards/555-astable-kicad/lib` |
| 3 Schematic pipeline | done: stubs+labels+power symbols (rail clones live in the project library, so ERC lib_symbol_issues = 0), junctions, verify, no_connect (routine names), Datasheet fields, stable uuid5 ids, guard + baseline, `schsync_k`/`schwatch_k` + `--absorb` (exact 47/47); routed sheets (the unchanged wiring solver, every wire group labelled), multi-page (root + child sheets, global labels, one PWR_FLAG per rail), `netmove_k` one-command pin moves -- all **done 2026-09-10** | `schgen_k.py`; 555 netlist == IR, ERC 0 errors |
| 4 PCB pipeline | netlist→board, seed placement, DRC parity, `netrules_k`, `pcbplace_k`, `outlinegen_k`, `dsngen_k`/`freeroute_k`/`sesimport_k`, `kicadroute`, `coppergen_k` **done 2026-09-10**; `tracegen`, `stitchvias`, placement-solver write-back pending; routing verdict 2026-09-10: Freerouting for bulk, **KiCad's own Shift+F finisher** (E8, GUI-bound, single-layer) for the residue and the per-class single-layer pass — report 08 | `pcbgen_k.py`; 555 board 0 parity issues; E8: 13 → 3 unrouted on the 555 copy |
| 5 Manufacturing + 3D | render verified; `mfgexport_k` (Gerber/drill zip, JLC BOM, JLC CPL, DRC-gated) **done 2026-09-10**; E7 rotation test order pending | `kicad-cli pcb render` of the 555 board |
| 6 Directives + skills | CLAUDE.md fork table; board-creation + schematic-generation skills carry KiCad sections; `boardstate_kicad` stage table with offline gates; `kicadcheck` | 2026-09-10 |
| 7 Second board | **n600 fan controller run end to end 2026-09-10** (`boards/n600-kicad`): 47 parts / 29 nets, 4 layers; sheet ERC 0, board parity 0, Freerouting on the non-pour classes + GND pours on 4 layers -> 0 hard DRC errors; Gerber/BOM/CPL exported (`--force`, 57 unconnected = pour-only power nets awaiting a copper plan + 10 signal leftovers). Placement is the seed rows: the placement solvers' write-back and a human pass are the next work | E9 in `kicad-semantics.md` lists the eight rule/router facts this run taught |


**2026-09-12 — routing engine rework + Stratos 2 in KiCad.** The user looked at the first fully
routed n600 lab board and asked whether it was really good; it was not (see `.claude/scripts/AGENTS.md`,
"routing engine" row, and `knowledge/kicad-semantics.md` E10). The power copper is now DRAWN by
`powerpoly_k` (terminals, grid bars, layer choice, via arrays, pin lanes) and poured before routing;
one clearance oracle (`viaclear_k`) serves every via/stub tool; the DSN carries the pours as planes;
the shunt is placed by `attach`; fine-pitch parts keep a fan-out corridor. Stratos 2 avionics now
exists in KiCad in two forms under `boards/stratos2-avionics-kicad/`: the REBUILT board (product
`plan.json` -> `resolvepins_k` -> schlayout -> `schgen_k` (netlist 89 nets == plan, ERC: only two
"input not driven" on the USB ESD array) -> `pcbgen_k` -> EasyEDA placement + outline via
`easyedaimport_k` -> parity 0, pad-for-pad within 0.05 mm on 510/514 pads) and the one-to-one
REPLICA (`stratos2-avionics-easyeda-replica.kicad_pcb`, KiCad's own importer: every track, via,
zone and silk item of the EasyEDA board). Two EasyEDA-only devices (solder jumper, 0.5 mm test
point) are hand-made lib entries keyed by their `SYS:` ids. Open: the last thin branches round n600's
controller, routing the rebuilt Stratos board with the engine against `routing-brief.md`, the
design-animation capture, and moving `boards/stratos2-avionics-kicad` into the product repo behind a
junction like its EasyEDA sibling.
