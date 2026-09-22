# Research report 2 — KiCad ↔ JLCPCB / LCSC integration (2026-09-09)

**Bottom line:** A KiCad stack can match EasyEDA Pro on fab output (Gerber/BOM/CPL via `kicad-cli` + a rotation post-processor), on 3D (`kicad-cli pcb render` / STEP, vendor STEP models downloadable), and on parts search (same jlcparts mirror the local MCP already uses). It cannot match on two things: **vendor-verified libraries** (every KiCad path is a community conversion of EasyEDA data with a documented defect list) and **authoritative Basic/Extended + live stock** (no official self-serve JLCPCB API; KiCad-side sources are ≤24 h-stale mirrors or unauthenticated website endpoints). Ordering has no API. The two dominant plugins (Bouni kicad-jlcpcb-tools, Fabrication Toolkit) are SWIG-bound and will break at KiCad 11; build on `kicad-cli` + the plugins' *data files*.

## 1. Library import per LCSC part

### 1.1 easyeda2kicad.py (uPesy)
- **1.0.1, 2026-04-06** on PyPI (0.8.0 was 2024-06-17). Python ≥3.9, **AGPL-3.0**. 1.6k★. Maintenance widened Apr 2026 (#184, #176).
- 1.0.1: dropped Pydantic v1, via support, STEP importer, custom-polygon pad fix, arc/rect/polygon fixes.
- Output: `.kicad_sym` (v6+ only), `.pretty`, 3D as **both `.wrl` and `.step`**.
- Endpoints: `https://easyeda.com/api/products/{lcsc}/components`, `.../svgs`; OBJ `https://modules.easyeda.com/3dmodel/{uuid}`; STEP `https://modules.easyeda.com/qAxj6KHrDKw4blvCG8QJPs7Y/{uuid}`. Spoofed Chrome UA. No rate-limit handling. Issue #197 HTTP 403 (closed 2026-06-30).
- CLI: `--lcsc_id`, `--symbol/--footprint/--3d/--full`, `--overwrite`, `--project-relative` (`${KIPRJMOD}`), `--use-cache`, `--custom-field`.
- 3D placement: **translation hard-coded to (0,0,0)**; rotation `(360−r)%360`; footprint references `.wrl` by default.
- Courtyard: lines from EasyEDA layer 99 when present; RefDes moved to Fab.
- Live probe C1525: `components` API returns `lcsc:{stock,price,...}`, `jlcOnSale`, `SMT`, `packageDetail.dataStr.shape` SVGNODE with `uuid`, `c_rotation`, `z`, `c_origin`, `title "C0402_L1.0-W0.5-H0.5"`. STEP endpoint: 1.48 MB ISO-10303-21 AP214. OBJ 56 KB.

### 1.2 JLC2KiCadLib (TousstNicolas)
- **1.3.1 PyPI 2026-08-24**. MIT, Python ≥3.8, 473★. "Project completed, maintained on bug reports" — 12 issues closed in 2026.
- Endpoints: `https://easyeda.com/api/components/{uuid}`; STEP same as above; WRL from OBJ `https://easyeda.com/analyzer/api/3dmodel/{uuid}`.
- 3D: **applies translation** `(t−origin)/100` (Y negated); `-models STEP WRL`; `-model_base_variable KIPRJMOD`.
- Courtyard: bbox + 0.25 mm synthesized.

### 1.3 kicad-jlcpcb-tools (Bouni)
- 2026.04.03 (2026-04-23) forced DRC via **SWIG**; 2026.04.01 KiCad 10 support. MIT. **SWIG-bound**, no IPC statement.
- Parts DB: `https://bouni.github.io/kicad-jlcpcb-tools/` — 9 chunks × 80 MB, Last-Modified 2026-09-08, built **daily 05:00 UTC** from jlcparts cache; columns incl. **Stock, Price, Library Type (Basic/Extended/Preferred)**; out-of-stock >365 d dropped.
- Live enrichment: `https://cart.jlcpcb.com/shoppingCart/smtGood/getComponentDetail?componentCode=` (no auth); throttled 1 call/3 s.
- Rotation corrections: matthewlai `cpl_rotations_db.csv` (49 regex rows: `^SOT-23,-90`, `^SOIC-,270`, `^QFN-(16|20|24|28|40)...,270`, `^LQFP-,270`) + offsets, global + board-local.
- CPL `Designator, Val, Package, Mid X, Mid Y, Rotation, Layer`; BOM `Comment, Designator, Footprint, LCSC, Quantity`. Bottom: `(180−rot)%360` then correction.
- Open: #776 LCSC field not persisted; #636 bottom rotations mirrored; #752 derive rotation from EasyEDA footprint names.

### 1.4 JLCPCB official KiCad plugin — **none exists.** JLCPCB help (KiCad 10.0.3 guide, 2026-09-09) recommends Fabrication Toolkit. `@jlcpcb/mcp` on npm is NOT JLCPCB (l3wi/jlc-cli).

### 1.5 LCSC/JLCPCB product pages — EasyEDA-only download; no KiCad export. Browser route: Easy-ECAD-Downloader (Chrome ext, AGPL).

### 1.6 Other importers
- kicad_jlcimport (jvanderberg) v1.6.7, KiCad 8/9/10, own converter, plugin+CLI, MIT.
- kicad-lcsc-manager v0.5.0 (2026-05-11) vendors easyeda2kicad 1.0.1 (SWIG action plugin).
- jlc-kicad-lib-loader (dsa-t) KiCad ≥8.0.7, `.elibz`.
- **CDFER/JLCPCB-Kicad-Library**: pre-converted Basic+Preferred parts, KiCad 8/9, "99% with STEP", daily stock updates, MIT.

### 1.7 Verify on every converted footprint
No courtyard in EasyEDA data (both tools synthesize bbox+0.25); silk oversize; arc inversion; custom polygon pads; **3D z-offset wrong for PTH** (easyeda2kicad #91); origins wrong (#142); pads w/o numbers / swapped pins / THT-vs-SMD attr (JLC2KiCad #88/#83/#77); multi-unit symbol splitting (#205). Checks: pad count+numbers vs EasyEDA `packageDetail`; pad extents vs datasheet; courtyard present; 3D bbox vs pad extents; silk not over pads; SMD/THT attribute.

## 2. Live stock / price / Basic-Extended

### 2.1 yaqwsx/jlcparts — cron 03/11/19 UTC; `fetchdb` uses **LCSC official API** `ips.lcsc.com/rest/wmsc2agent/product/info/{code}` (signed); `updatepreferred` via jlcpcb.com selectSmtComponentList; also official OpenAPI `open.jlcpcb.com/.../getComponentLibraryList` (HMAC). Cache `https://yaqwsx.github.io/jlcparts/data/cache.zip` (+z01…), Last-Modified 2026-09-08.

### 2.2 The MCP on this machine — **peterb154/jlcpcb-search-mcp 1.2.1** (PyPI 2026-04-29, MIT, FastMCP). DB 2.03 GB, downloaded **2026-07-18** from jlcparts (586,036 components). Schema `components(lcsc, mfr_part, category, subcategory, description, stock, datasheet, image, basic, manufacturer, package, attributes)`, `prices(...)`. **Only `basic` — no `preferred`.** Live calls to `wmsc.lcsc.com/ftps/wm/product/detail`. **Mirror is 53 days stale** — run `refresh_database`.

### 2.3 Other mirrors / APIs
| Source | Cadence | Fields | Access |
|---|---|---|---|
| CDFER/jlcpcb-parts-database | daily | in-stock SQLite ~1 GB; CSV Basic+Preferred | MIT |
| tscircuit jlcsearch | nightly | `stock`, `price1`, `in_stock`, **`is_basic`, `is_preferred`**; `/api/easyeda_components/{LCSC}` | no key, MIT |
| JLCPCB API platform (official) | real-time | PCB, Stencil, 3D-print, Components | application reviewed on order history; not all approved |
| LCSC OpenAPI (official) | real-time | product info, keyword search | key+signature, application |
| Unofficial website endpoints | real-time | easyeda `products/{code}/components` (stock/price/jlcOnSale/SMT), cart.jlcpcb.com getComponentDetail | no auth, no terms, 403 incidents |

mageoch/JLCPCB-MCP-Server (MIT, 2026) wraps the official Components API (needs APP_ID/KEY/SECRET).

### 2.4 Basic/Extended authority — **no KiCad-side peer of `lib_Device.getByLcscIds`.** Rule: mirrors for search, per-code live call at BOM freeze.

## 3. Fab output for JLCPCB

### 3.1 Fabrication Toolkit — 5.3.1 (2026-05-15) KiCad 10; 5.2.0 CLI; Apache-2.0; **SWIG** (`import pcbnew`); CLI `python3 -m plugins.cli -p board.kicad_pcb` needs KiCad python. Outputs gerber zip, `bom.csv` (`Designator, Footprint, Quantity, Value, LCSC Part #`), `positions.csv` (`Designator, Mid X, Mid Y, Rotation, Layer`). `transformations.csv` 49 rows (`^SOT-23,180`, `^SOIC-,270`, `^QFN-,90`, `^TSSOP-,270`, `^LQFP-,270`) + per-footprint `FT Rotation Offset`; bottom `180−rot`. Open bug #195: offset field ignored in KiCad 9. LCSC field names accepted: `LCSC Part #`, `LCSC Part`, `LCSC PN`, ... fallbacks `LCSC`, `JLC`, `MPN`.

**The two rotation DBs disagree**: `^SOT-23` 180 (FT) vs −90 (matthewlai/Bouni); `^QFN-` 90 vs 270. Never merge; pick one and verify per board.

### 3.2 kicad-cli-only recipe (no SWIG)
- `kicad-cli pcb export gerbers --layers F.Cu,B.Cu,In1.Cu,…,F.Paste,B.Paste,F.Silkscreen,B.Silkscreen,F.Mask,B.Mask,Edge.Cuts --common-layers Edge.Cuts --subtract-soldermask --precision 6 board.kicad_pcb` (Protel ext default, X2 + netlist on).
- `kicad-cli pcb export drill --format excellon --excellon-units mm --excellon-oval-format alternate --drill-origin absolute [--generate-map]`.
- `kicad-cli pcb export pos --format csv --units mm --side both --exclude-dnp` → rename `Ref,Val,Package,PosX,PosY,Rot,Side` → `Designator,Mid X,Mid Y,Rotation,Layer`; `top/bottom` → `Top/Bottom`.
- `kicad-cli sch export bom --fields "Value,Reference,Footprint,LCSC Part #" --labels "Comment,Designator,Footprint,JLCPCB Part #" --group-by "Value,Footprint,LCSC Part #" --exclude-dnp`.
- JLCPCB guides (2026-09-09): symbol field **`LCSC Part #`**; CPL mm, "Positive values are counter clockwise". Canonical field: `LCSC Part #` (+ `LCSC` alias only if Bouni in the loop).

### 3.3 Rotation problem, 2026 — JLCPCB publishes no zero-rotation reference; official guide says edit CPL by hand or their engineers fix by email. Order preview has pin-1 dot + "Parts placement editor". "JLCPCB follows silkscreen" claim = folklore. KiKit 1.8.1 (`JLCPCB_CORRECTION` field) and KiBot 1.9.1 (`JLCPCB Rotation Offset`, `mirror_bottom`) both SWIG. **easyeda2kicad footprints are in EasyEDA's orientation = JLCPCB's own library orientation** → expected correction 0 for converted parts, but a name-regex DB will still fire on names like `SOT-23-3_L2.9-W1.3-…` and *introduce* an error. Needs a 3-part test-order preview.

### 3.4 DFM / DRC — JLCDFM (jlcdfm.com) web only, no API. `.kicad_dru` sets: ziteh/kicad-design-rules, tinfever (4-layer with PASS/FAIL test PCBs), MuratovAS, Cimos, darkxst gist.

## 4. 3D rendering
- `kicad-cli pcb render` since KiCad 9.0 (raytraced): `--quality basic|high|user`, `--side`, `--width/--height`, `--zoom/--pan/--pivot/--rotate`, `--floor`, `--perspective`, lights.
- KiCad 10.0.0 (2026-03-20): official libs STEP-only; 3D PDF export.
- `kicad-cli pcb export step --no-dnp --include-silkscreen --include-soldermask --include-tracks`; XAO/STL/BREP/PLY also.
- LCSC 3D: STEP AP214 + OBJ verified. Placement metadata in SVGNODE attrs. easyeda2kicad zeroes translation (PTH floating bug class); JLC2KiCadLib applies it. Use `${KIPRJMOD}` paths, commit `.3dshapes`.
- Verdict: parity or better on rendering; gap is model-placement trust (bbox-vs-pads check).

## 5. Ordering — **no public self-serve order API**; API platform gated on order history; no PCBA order API listed. Tools only deep-link to the upload page. No `placePcbOrder` peer.

## 6. KiCad-native library integration
- **HTTP libraries** (`.kicad_httplib`): REST `v1` endpoints `/v1/categories.json`, `/v1/parts/category/{id}.json`, `/v1/parts/{id}.json`; strings only; read-only; must reference symbols/footprints in real libraries. Reference server afkiwers/inventree_kicad.
- **Database libraries** (`.kicad_dbl`, ODBC SQLite): `connection_string "Driver={SQLite3};Database=${CWD}/db.sqlite"`, `libraries[]{table,key,symbols,footprints,fields[]}` — can point at a view over `components.sqlite`; stock as chooser column. Needs SQLite ODBC driver.
- **No existing project exposes jlcparts as a KiCad HTTP/DB library** — build item.
- SnapEDA plugin ≤5.1.10; SamacSys/Ultra Librarian not LCSC-aware.
- API status: SWIG deprecated 9.0, removal planned 11 (postponed once); devlist 2026-01-06: schematic IPC not in 10, "KiCad 11 possible"; kicad-python 0.8.0 (2026-08-30) PCB-only.

## 7. Recommended stack
| Layer | Tool |
|---|---|
| LCSC → sym/fp/3D | **JLC2KiCadLib 1.3.1** primary (MIT, applies 3D translation); **easyeda2kicad 1.0.1** as subprocess cross-check (AGPL) |
| Parts search | jlcpcb-search-mcp 1.2.1 (refresh mirror) + jlcsearch for `is_preferred` |
| Live per-code truth | easyeda `products/{code}/components` + cart.jlcpcb.com getComponentDetail at BOM freeze; throttle ≤1/3 s; apply for official API |
| Fab files | `kicad-cli` 10.0.x |
| Rotation/CPL | FT `transformations.csv` + matthewlai CSV **as data** + per-footprint correction field; guarded like `mfgexport.py --rot` |
| 3D | `kicad-cli pcb render --quality high --floor --perspective`; `export step` |
| DRC | one `.kicad_dru` set (tinfever) |
| DFM | JLCDFM manual |

BUILD: CPL post-processor w/ guarded rotation deltas; footprint validator; `.kicad_dbl`/HTTP-lib bridge over `components.sqlite`; rotation-calibration test order; BOM-freeze live re-check.
AVOID as deps: kicad-jlcpcb-tools, Fabrication Toolkit, KiBot, KiKit (SWIG).

Risks: SWIG removal; rotation DB conflict; unofficial endpoints (403s, no terms); EasyEDA data quality (no courtyards, PTH offsets); mirror staleness; no schematic API.
Honest gaps vs EasyEDA Pro: vendor-verified libraries; in-app authoritative Basic/Extended; one-click ordering; JLCPCB-tuned CPL rotation by construction.
