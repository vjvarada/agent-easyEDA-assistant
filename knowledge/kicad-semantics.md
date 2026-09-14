# KiCad semantics — the verified contracts the fork's tools are built on

Every fact here was established by an experiment against **KiCad 10.0.6** on 2026-09-09
(the E-series from `knowledge/kicad-fork-plan.md` §4), with `kicad-cli` as the oracle. The
experiment code lives in `.claude/scripts/kicadsch.py --experiment {frames,wires}` and
`.claude/scripts/kicaddoc.py --roundtrip`; re-run them after any KiCad upgrade. Nothing
in this file is taken from documentation alone — the ones that were (mirror order, ERC
units) turned out to be wrong.

## E1 — Wire connectivity physics (`kicadsch.py --experiment wires`)

Oracle: `kicad-cli sch export netlist --format kicadsexpr` on ten single-purpose sheets.

| Case | Result | Consequence for the wire solver |
|---|---|---|
| Two wires whose **endpoints coincide** | connected | the basic joint; same as EasyEDA |
| A wire **ending mid-segment** of another wire, **no junction** | **NOT connected** | a T needs an explicit `(junction (at x y))` — **differs from EasyEDA**, where endpoint-touch merges. The solver must emit a junction at every T it draws |
| Same T **with** a junction at the touch point | connected | |
| Two **collinear overlapping** wires with no shared endpoint | **NOT connected** | the EasyEDA "collinear overlap MERGES nets" trap does not exist here; `wire_merge_lint` keeps its endpoint-touch check and drops the collinear check (a collinear overlap is a drafting defect, not a short) |
| Two wires **crossing** (no junction) | not connected | same as EasyEDA |
| A wire **passing through** a pin end without ending on it | **NOT connected** | a pin joins a net only when a wire ENDPOINT (or a junction/label/power symbol) sits exactly on the pin end; a stub must terminate on the pin, never run past it |
| A **label anchored mid-segment** of a wire | attached (same net as a label at the endpoint) | labels may be dropped anywhere along a stub; the solver's lane/jog markers keep working |
| A label **0.5 mm off** the wire | not attached | label anchor must be ON the wire polyline, exactly (grid-snapped) |
| Two **power symbols** with the same Value, no wire between them; one placed directly on a pin end with no wire | both pins in one net named after the Value | power symbols are global nets by name — the rails-as-flags pattern carries over one-to-one; a power symbol on the pin end is a legal zero-length connection |
| A **local label** and a **global label** with the same text on one sheet | **same net** (named after the global label, no sheet prefix) | do not rely on local/global spelling to keep two nets apart on one sheet; single-sheet designs may use either, multi-sheet designs must use global/hierarchical labels for cross-sheet nets |

Net naming in the export: a labelled net is `/NAME` (sheet-path prefixed) for local labels,
bare `NAME` for global labels and power symbols; an unlabelled net is `Net-(R1-Pad1)`; a
single-pin net is `unconnected-(R3-Pad1)`. `schlint`'s comparison must strip the `/`
prefix and treat `unconnected-*` as "no net".

## E2 — Coordinate frames and the symbol transform (`kicadsch.py --experiment frames`)

Oracle: `kicad-cli sch erc --format json` `pin_not_connected` item positions on 12
placements (4 rotations × {none, mirror x, mirror y}) of `Transistor_BJT:Q_NPN_BCE`
(pins on both axes), 36 pin samples, **0.0000 mm residual**.

- Library space (`.kicad_sym`) is **y-up**; sheet space (`.kicad_sch`) is **y-down**, mm.
- A pin at library `(px, py)` on a symbol at `(X, Y, rot)` with optional `(mirror x|y)` lands at
  `world = (X, Y) + M(mirror) · R(rot) · (px, −py)`, where `R` is `[[cos, sin], [−sin, cos]]`
  (rot in degrees, as KiCad writes it) and **the mirror is applied AFTER the rotation, in
  sheet space**: `mirror x` negates the world y offset, `mirror y` negates the world x offset.
  Mirror-before-rotation (the EasyEDA convention) fails every mirrored 90°/270° case.
- `kicad-cli` ERC/DRC JSON writes `pos` as **sheet millimetres ÷ 100** while declaring
  `"coordinate_units": "mm"` (a pin at 45.72 mm reports 0.4572). `kicadcli.py` scales by 100.
- Default schematic grid is 1.27 mm (50 mil); library pin ends of the official symbols sit
  on 1.27 mm multiples, so a symbol origin on the grid keeps every pin on the grid at any
  rotation/mirror.

## E3 — Write round-trip (`kicaddoc.py --roundtrip`)

- `parse → dumps → parse` is identical, and the whitespace-normalised text is identical to
  KiCad's own output, on `.kicad_sch` (20260306), `.kicad_pcb` (20260206), `.kicad_sym`
  (20251024) and `.kicad_mod` (20260206) written by KiCad 10.0.6.
- `kicad-cli sch erc` and `pcb drc` accept files re-written by `kicaddoc.save()`.
- Token model that matters: quoted strings vs unquoted symbols are different tokens (pad
  numbers `"1"` are strings, coordinates are numbers, `yes`/`no`/layer names are symbols).
- The ERC on any sheet whose symbols reference libraries not in the global/project tables
  reports `lib_symbol_issues` / `footprint_link_issues` warnings even though the sheet
  embeds its `lib_symbols` — a per-project `sym-lib-table`/`fp-lib-table` naming the
  project libraries silences them.

## E5 — Converter fidelity (JLC2KiCadLib 1.3.1 vs easyeda2kicad 1.0.1 vs EasyEDA-measured pads)

Eight stratos2 parts: C0402, QFN-60 0.4 mm (RP2350), USB-C receptacle, CR2032 holder,
3.2×2.5 crystal, SOT-23, SOT-223, 2×20 TH header. Reference = `.claude/scripts/cache/
footprint-metrics.json`, measured live from EasyEDA Pro (the oracle we lose after the fork).

- **JLC2KiCadLib pad positions match the EasyEDA measurement to ≤ 0.002 mm and sizes to
  ≤ 0.001 mm on all 8 parts** (169 pads). Pad count and numbering identical. NPTH mounting
  holes are emitted as `np_thru_hole`. A `F.Fab` body outline is emitted on 6 of 8 (none for
  C0402 and the TH header). Courtyard = synthesised bbox + margin (4 lines).
- **easyeda2kicad** agrees on the copper for 7 of 8, but on the USB-C it emits the two
  **NPTH mounting holes as plated `thru_hole`** (a real defect: plated barrels where the
  shell wants bare holes) and shrinks custom-pad base pads to 0.005 mm; it emits **no
  `F.Fab` body** on any part, references the `.wrl` model by default, and its 3D model
  translation is hard-coded to zero.
- Both write `${KIPRJMOD}`-relative model paths — JLC2KiCadLib as `$(KIPRJMOD)` (legacy
  parenthesis syntax) — normalise to `${KIPRJMOD}` in `libfetch.py`.
- Decision: **JLC2KiCadLib is the primary converter**; easyeda2kicad is a cross-check only,
  run as a subprocess (AGPL). `fpvalidate.py` must check: pad count/numbers vs the EasyEDA
  `packageDetail` JSON, NPTH vs PTH per hole, courtyard present, `F.Fab` body present (else
  derive from the 3D bbox), model path syntax, 3D bbox vs pad extent.

## E6 — Headless zone fill and export

- `kicad-cli pcb drc --refill-zones --save-board` **fills every zone and writes the board**
  (a board with its `filled_polygon` stripped came back with it restored). This is the
  fork's headless fill path on 10.x; `kicadcli.refill_zones()` wraps it.
- `kicad-cli pcb export gerbers` **does not fill on the fly**: the unfilled board plotted a
  B.Cu gerber of 6.7 KB with zero `G36` regions vs 56.6 KB for the filled one. **Always
  refill before export**; `mfgexport-k` runs `refill_zones()` first and refuses to export a
  board with an unfilled zone.

## E4 — Live IPC while pcbnew is open (`kicad-python` 0.8.0)

- The API server is enabled with `"api": {"enable_server": true}` in
  `%APPDATA%\kicad\10.0\kicad_common.json` (KiCad must not be running when it is edited).
  The socket is `%TEMP%\kicad\api.sock` (a named pipe on Windows).
- `kicad-python` 0.8.0 needs `protobuf >= 5.29.6`; the 5.29.5 that `pip` resolves by default
  fails with "gencode 5.29.6 runtime 5.29.5" at import.
- First launch of KiCad 10 opens a **"Welcome to KiCad 10.0" setup wizard** that blocks the
  API with "KiCad is not ready to reply" until it is dismissed; `first_run_shown` in
  `kicad.json`/`pcbnew.json` does not suppress it. Walk through it once (Next … Finish).
- Verified round-trip (`.tmp/kicad-experiments/e4_ipc.py`): `KiCad().get_board()` on the open
  board, `begin_commit` → `fp.position += 2.54 mm` → `update_items` → `push_commit` (shows as
  one undo step in the GUI), `get_net_classes()` → `['Default']`, `refill_zones()` in 0.5 s,
  `save()`; the file on disk then carries the new `(at 138.811 107.95 -90)` written by
  pcbnew. So while the board is open, the live edit path is: edit through IPC, save through
  IPC, then re-read the file — never write the file underneath an open editor.
- What IPC on 10.0.6 cannot do (verified against the kipy 0.8.0 surface, see
  `knowledge/kicad-research/01-kicad-automation-surface.md`): run DRC, plot/export, import a
  netlist, set minimum design rules, or touch the schematic. Those remain `kicad-cli` and file
  writes.

## E2b — Board footprint/pad transform (`kicadpcb.py --experiment pcbframes`)

Oracle: `kicad-cli pcb drc` `unconnected_items` pad positions on a SOT-23 placed at
0/90/180/270/45° on both sides (30 pads), **0.0000 mm residual**.

- `pad_world = fp_at + R(fp_rot) · pad_local_from_file`, `R = [[cos, sin], [−sin, cos]]`
  in the y-down board frame — the same rotation as the schematic. **No implicit mirror on
  read**: a bottom-side footprint's pad locals are stored already flipped.
- **Pad `(at x y ANGLE)` inside a board footprint is ABSOLUTE** (library pad angle +
  footprint rotation): on the KiCad-saved ecc83 board a footprint at −90 carries pads at
  270 and one at 90 carries pads at 90, while the library files carry 0. A writer must add
  the footprint rotation to every pad angle; a reader recovers the library-frame angle as
  `file_angle − fp_rot`. Positions are NOT rotated in the file — only angles are absolute.
- `pcb drc` JSON `pos` is plain millimetres (unlike `sch erc`, which is mm/100).
- KiCad's bottom flip (pcbnew preference `flip_left_right: false`, the default) mirrors
  about the X axis: local y negated, angles negated, `F.*` ↔ `B.*` layers swapped. The IPC
  `layer` setter on a footprint does NOT flip (E2c: U1 moved to B.Cu with its locals
  untouched) — use `flip_to_bottom()` in the file, never the IPC layer field, to move a part
  to the back.
- Board format 20260206 stores nets **by name only**: `(net "GND")` on pads/segments/vias,
  no top-level `(net N "name")` table (KiCad's tolerant loader still accepts the old form).
- **JLC2KiCadLib writes KiCad-5 legacy footprints** (`(module …)`, `(fp_arc … (angle))`,
  `(width …)`). KiCad's library loader accepts them, but embedding one raw into a 20260206
  board fails to load ("Expecting 'mid'"). `kicadlib.py fetch` runs `kicad-cli fp upgrade
  --force` / `sym upgrade --force` on the converted libraries so what gets embedded is
  what KiCad 10 writes.
- Converted symbols type passives' pins as `input`/`unspecified`; ERC then fires
  `pin_not_driven` on every resistor. `kicadlib.py` retypes 1–2-pin all-input/unspecified
  symbols as `passive`. Power nets need one `power:PWR_FLAG` each or ERC reports
  `power_pin_not_driven`; `schgen_k.py` places one per rail/ground net.

## E8 — KiCad's native autoroute finisher (2026-09-10, KiCad 10.0.6)

KiCad has no batch autorouter, but since 9.0 it has **Route → "Attempt Finish Selected (Autoroute)"** (hotkey **Shift+F**, action `pcbnew.InteractiveRouter.Autoroute`): for every ratsnest anchor on every selected pad it runs the push-and-shove "Attempt Finish" on the **active layer only** (no vias, no layer change). Verified on a copy of the 555 board:

| Trigger | Result |
|---|---|
| IPC only: `Board.add_to_selection(footprints)` + `KiCad.run_action("pcbnew.InteractiveRouter.Autoroute")` | runs (selection is cleared) but draws **0 tracks**; the first call timed out client-side and left the router tool active, after which every API call answered "KiCad is busy" until pcbnew was killed |
| GUI: click empty canvas, **Ctrl+A, Shift+F** with the mouse over the canvas | **34 segments, 0 vias, 13 → 3 unrouted in ≤15 s; DRC 0 clearance errors** |

Rules that follow: (1) the finisher is GUI-bound — select over IPC if you like, but fire it with a Shift+F keystroke while the mouse hovers the canvas; (2) press ESC (canvas focused) after every pass, because a pad it cannot finish leaves the interactive router waiting and `CanAcceptApiCommands()` false ("busy" means *a tool is active*, not load); (3) a focusing click that lands on an item **drags it** (an Edge.Cuts line moved 19.5 mm → `invalid_outline`), so click on empty canvas and gate every GUI pass with a non-track diff of the file; (4) the KiCad 10 start wizard blocks the API server until dismissed — it fires when `SettingsDirectoryValid()` is false, a global lib table is invalid, or `do_not_show_again.data_collection_prompt` / `update_check_prompt` is false in `kicad_common.json`; set both `true`. Full write-up: `knowledge/kicad-research/08-gpt6-astra-demo-and-kicad-native-autoroute.md`.

## E9 — Rules and routers: what binds what (2026-09-10, 555 + n600 boards)

| Fact | Evidence | Consequence |
|---|---|---|
| A `.kicad_pro` net-class `clearance` binds PADS as well as copper | n600: 36 pad-to-pad clearance errors inside U1's 0.5 mm QFN once POWER/plane classes carried 0.4 mm | `netrules_k` keeps every class at the board minimum and writes the wider routing clearance as a `.kicad_dru` rule conditioned on `A.Type == 'Track' \|\| 'Via' \|\| 'Zone'`; `dsngen_k` gives Freerouting the routing clearance from `netclasses.json` |
| KiCad clears two items at the LARGER of their two classes' clearances | 555: a `sig` trace passed a `plane` pad at 0.152 mm, DRC wanted 0.2 | `dsngen_k` emits `(class_class (classes A B) (rule (clearance max)))` for every class pair, and obstacle pads keep their real net's class |
| A broken `.kicad_dru` is dropped SILENTLY by `kicad-cli pcb drc` (no message on stdout or stderr, no violation) | verified with a deliberately unparseable rule | `netrules_k --verify` appends a sentinel rule (pad clearance 1000 mm) to a scratch copy and requires it to fire |
| Freerouting `-drc report.json` is a check-only mode: it loads the DSN, writes the report and exits without routing | 2.4.1, exit 0 in 4 s, no SES | `freeroute_k --drc-only` is a separate invocation |
| DSN `(resolution um 10)` with plain-um coordinates made Freerouting read 250 as 0.0625 mm | log: "DSN=250.0 -> board=2500 (0.0625 mm)" | `dsngen_k` writes `(resolution um 1)`; `sesimport_k` honours whatever resolution the session states |
| Freerouting necks a trace to the PAD width on entry, below any tier floor | n600: 0.186 mm into a 0.2 mm board minimum, 0.224 mm against a 0.25 mm tier min | tier `min_mm` = the board floor; `sesimport_k` raises only sub-board-minimum segments (never to the class width) |
| A via Freerouting leaves on an UNROUTED net has copper on one layer only | n600: 6 `via_dangling` on the 10 unrouted nets | `sesimport_k` drops vias that segments reach on fewer than 2 layers |
| A DSN `class_class` pair clearance at max() of the two classes binds PADS too, so a 0.4 mm power class walls in every signal pin that sits 0.25 mm from a power pin | n600 U1 (0.5 mm pitch): 20 % of nets unrouted, 392 "violations" | `dsngen_k` emits every cross-class pair at the BOARD FLOOR; the class's own rule keeps its wires off its own pads; KiCad DRC judges after import |
| A `.kicad_dru` clearance on a power class's TRACKS fails the pad-entry neck Freerouting lays into a 0.5 mm-pitch pin whatever the rule says | 22 `clearance_POWER_BUS` errors at 0.22-0.38 mm inside U1's pin field | `netrules_k` conditions the wide clearance on `A.Width >= <class width>mm` (KiCad 10.0.6 accepts `A.Width`): the fat bus keeps it, the entry stub does not; vias and zones always |
| A 3 mm class width cannot be routed through 0.5 mm-pitch parts; a polygon poured BEFORE routing is cut by every trace routed through it | n600: 8/8 power nets unrouted at 3 mm; VBB zone in 3 islands after the signal passes | `autolayout_k` routes polygon nets FIRST at `--power-width` (1 mm), LOCKED, then the classes, then pours `powerpoly_k`'s spine polygons over them (priority 1) and the plane pours; `gndvias_k` then gives every plane pad the fill missed its own via |
| Freerouting escapes a 0.5 mm-pitch QFN in arrival order: the first traces off a side bend across the lanes of the pins between them, and the middle pins stay unrouted on an EMPTY board; `--router.fanout.enabled` changes nothing | n600 U1 pins 24/25 open, 22/23/26/27 routed, three runs | `fanout_k` writes locked radial escape stubs (straight past the tip, then 18 deg per pin away from the side centre) before the first pass; every U1 signal pin then connects. Freerouting's own `N unrouted` in the log is NOT the verdict -- KiCad DRC `unconnected_items` is (the log counted 5 while KiCad found only the 3 GND pins gndvias_k serves) |
| `kicad-cli pcb drc` `unconnected_items` pairs can name two items on DIFFERENT nets | n600: 56 of 115 pairs cross-net on a copper-free board; the stripped 555 shows it too | a per-net leftover list must be read as a superset (autolayout_k credits both nets); the COUNT is the gate |
| A tier's `min_mm` above the board floor turns every Freerouting pad-entry neck into a `track_width` error | n600 pwr3000 min 1.0 mm: 31 errors | tier `min_mm` = the board floor (the file's own `_doc` says so); `sesimport_k` raises only sub-floor segments |
| `pcbmetrics.outline_local` ignored the footprint's F.CrtYd, so placescore passed a placement KiCad's `courtyards_overlap` rejected | n600 floorplan: placescore 0, KiCad 42 | `courtyard_mm` (F.CrtYd bbox) is unioned into every courtyard/keep-out; the two now agree exactly |
| `drc --schematic-parity` reports a pad with NO net as `net_conflict` when the sheet names it `unconnected-(REF-PIN-PadN)` | n600: 5 NC pins | `pcbgen_k` writes KiCad's own unconnected-* net names on open pads |
| A footprint with no schematic symbol is an `extra_footprint` unless it carries `(attr board_only ...)` | 555: 4 mounting holes | `outlinegen_k` sets `board_only exclude_from_pos_files exclude_from_bom` |
| A back-layer text without `(justify mirror)` is a `nonmirrored_text_on_back_layer` warning | 555 flip test | `kicadpcb.flip_to_bottom` mirrors property/fp_text on B.* layers |
| Zone fill reaches Gerbers only through `drc --refill-zones --save-board` (E6) | 555/n600 pours | `coppergen_k --refill`, and `mfgexport_k` refills any unfilled zone before the DRC gate |

## E11 — Where a 3D model actually sits (2026-09-12, `model3d_k.py`, Stratos 2 + n600)

The `(model ...)` node of a JLC2KiCadLib footprint carries EasyEDA's 3D placement record, which is
relative to the EasyEDA canvas, not to the footprint. On Stratos 2 that left 15 of 39 footprints with
their bodies somewhere else; on n600, 5 of 19. Nothing in the KiCad tool-chain checks it: DRC, parity
and the offline gates never look at a model, and `kicad-cli pcb render` draws the mistake without
complaint.

| # | Fact | Consequence |
|---|---|---|
| E11.1 | A model is placed at `(offset.x, -offset.y, offset.z)` in the footprint's frame -- the 3D frame is Y-UP, the board file Y-DOWN. Fitted by moving one model 2 mm in each axis and measuring the render. `(rotate ...)` spins the model about its own origin and does not move a body that is centred there. | The offset that centres a body-centred model on a courtyard centred at (cx, cy) is `(cx, -cy)`. |
| E11.2 | The offsets JLC2KiCadLib writes are EasyEDA canvas coordinates: SOT-23 at (-861.6, 843.3), MSOP-10 at (-914.2, 685.9), SOIC-16 at -12.1 mm (it landed on the coin cell), 0805 at -1.41 mm (beside its own pads), TO-252 at (3.7, -2.3). | `model3d_k --fix` snaps every stray onto its courtyard; run it on any board built with `kicadlib fetch`. |
| E11.3 | A STEP file cannot say where its body is: control points overshoot the solid (a 1.6 mm 0603 measures 4.0 mm across its CARTESIAN_POINTs). | The oracle is a RENDER, not the file. Two renders of a one-part test board, with and without the `(model ...)`, differ exactly by the model's silhouette; the board outline (known mm) gives the mm-per-pixel scale. |
| E11.4 | Two traps in that diff: a dark body on a dark board differs only where it COVERS a pad, arriving as a dozen fragments (erode and the IMU vanishes -- "correctly placed model missing"); and a model parked off the canvas still changes ~270 px, because the silk under the reference text is lit differently. | Dilate-then-label to cluster the fragments, and require a component to be big (the smallest real body is ~1900 px at 900 px / 14 mm). |
| E11.5 | Many of these models are authored with their body CENTRED on z=0, so an 0603 sits half inside the board; `offset.z` fixes it. Others are authored seated (z=0 is the board surface) with the pins below. | For a footprint whose pads are all SMD the silhouette's bottom in a `--side front` render IS the seat, so `model3d_k --fix` corrects z from it. |
| E11.6 | For a through-hole part the silhouette bottom is the pin tips, and the "widest row" of the profile is not the seat either -- the 40 tails of a 2x20 header read as the widest row and would lift a correctly seated body 2.5 mm off the board. | `--fix` never moves a through-hole model in z. Probe it by eye (`--z` prints the numbers, a front render shows it) and write the value with `--set NAME=x,y,z`. Stratos 2 needed it for the header and the coin cell, n600 for the toroid, the two terminal blocks and the XH. |
| E11.7 | A model whose `offset.z` buries it under the board renders nothing from the top and no error anywhere (Stratos 2's J3). | "Not visible in the top view" is the detector; the front view says how far to lift it. |
| E11.8 | A frame file written to `.tmp` resolves `${KIPRJMOD}` to its own directory, so every model path dies and the render shows a bare board. `-D KIPRJMOD=<board dir>` fixes it; the `KIPRJMOD` environment variable does NOT. | `designfilm_k` passes `-D`; so does `model3d_k`. |
| E11.9 | `kicad-cli pcb render` fits the camera to the BOARD, not to the scene: a model 861 mm away does not change the framing (verified: identical board silhouette with and without it). | Per-frame renders of a film are directly comparable, and parts flying in from a bin outside the board do not zoom the camera. |
| E11.10 | An opaque solder mask hides the copper: in a 3D render the routing barely changes as it is drawn. A stackup whose mask colour carries a low alpha (`#20202050`) plus `--use-board-stackup-colors` shows traces and pours through it. | `designfilm_k --mask-color` (default translucent) is what makes the 3D half of the film move while the router works. |
| E11.11 | **The courtyard is only a reference when it DESCRIBES the body.** It is the pads plus a clearance ring, so for a part whose body sits OFF its pads it is neither the right size nor the right centre: the microSD socket's courtyard is 18.5x13.2 mm around a 14.8x14.5 mm body, and centring the model on it moved a CORRECT body 2.0 mm off its pads -- an audit that then reported "0 misplaced". The size disagreement is the tell, because a clearance margin grows both dimensions evenly. | `--fix` refuses to move a body whose courtyard misses its size by > `REF_TOL_MM` (1.5 mm) and names it. For those parts F.SilkS or F.Fab IS the body outline (verified on the socket, both XH connectors, the u.FL): read the centre off it and write it with `--set`. |
| E11.13 | **KiCad's EasyEDA importer misplaces a ROTATED logo.** EasyEDA stores a logo as an `IMAGE` record: sub-paths centred on the origin, a placed size, the top-left of the UNROTATED bbox as the anchor, and a rotation about that anchor, y UP. Bottom-side artwork is additionally stored as it READS FROM BELOW, so it mirrors in x into KiCad's top-view frame. The importer gets an un-rotated image exact but mirrors the y component of a rotated one about its anchor: Stratos 2's bottom wordmark (rot 270) landed 5.0 mm off the top board edge. | Rebuild from the archive: `easyedaimport_k --graphics-into` re-derives every `IMAGE` from the `.epro` when one is present. The un-rotated images are the built-in check -- they must land where the importer already put them (0.0002 mm on Stratos 2) -- and only then is the rotated one trustworthy. A bbox alone cannot settle it: the mirror and the 180-degree rotation give the SAME bbox and differ only in whether the letters read back to front, so look at a bottom render. |
| E11.12 | The silhouette is EVERYTHING in the STEP, not the housing: a through-hole connector's pin tails hang below its body and drag the measured centre off the housing centre (XH-2AW reads 1.0 mm low while its housing matches its silk exactly). And a diff of two renders cannot see ROTATION on a body that is roughly square. | Neither is fixable by arithmetic. Render the part with its silk/fab rectangle drawn over it and LOOK -- that ends the argument in one image, and it is the only check that catches a 180-degree flip. |
| E12.1 | **Only a GLOBAL label can carry a shape.** KiCad's local `label` is plain text whatever its effects say; `global_label` and `hierarchical_label` take `(shape input|output|bidirectional|tri_state|passive)` and draw the chevron box that reads as EasyEDA's net port. The switch is not free: a global label names its net `USB_DP` where a local one named it `/USB_DP`. Verified on n600 -- 34 nets, the set of pin-sets identical, ERC clean both ways, 21 of 34 names changed. | Use `global_label` with `bidirectional` for signal terminators (direction-agnostic, so it cannot be WRONG the way an input/output arrow can when vendor symbols carry untrustworthy pin types). `kicadboard.match_net` already tries both spellings, so the rename costs nothing downstream and in fact makes board net names equal the plan's rather than merely map to them. |
| E12.2 | **A wire endpoint that lands on another wire CONNECTS, and `add_junctions` will bond it.** Any pass that lengthens, shortens or moves a wire end is a pass that can short a net while every other check stays green. Two real cases, both on Stratos 2 comms: sliding a label 6.35 mm out to relieve a text collision merged USB_DN_J into USB_DP_J; promoting a crossing wire to a named tail dropped the tail's tip on a crossing point and CANH swallowed CANL and GND -- 130 pins on one net, **with ERC reporting zero errors**. | Clear the swept segment geometrically BEFORE moving anything (`schtidy_k._clear_run`, and the tip walk-back in `schgen_k.promote_crossings`), and keep the netlist-vs-IR comparison downstream of every cosmetic pass. ERC does not see this class of fault: a shorted net is a perfectly legal schematic. The netlist diff is the only gate that caught either one. |
| E12.3 | A tidiness pass must be able to say NO. A label boxed in on every side has no safe placement, and moving it anyway is how both faults above happened. | `schtidy_k` reports `BOXED IN <name>` and leaves it. 0 overlaps on comms, 1 left on avionics -- the honest number. A sheet that lies about being tidy is worse than one that visibly is not. |
| E12.4 | **A net reference on these boards is a NAME, not an index** (`(net "GND")`, KiCad 10.0.6). So a rename must rewrite the net table, pads, segments, vias and zones together; doing pads only splits the net from its own copper. Switching the sheet's terminators from local to global labels drops the leading `/` from every name and triggers exactly this: n600 went from 8 unconnected to 31, **schematic parity 0**, no DRC message naming the cause. | `kicadboard.rename_nets` rewrites every reference; `pcbupdate_k` calls it before its pad pass. Verify with `unconnected_items` against the board's own prior number, never with parity -- parity compares pads to the sheet and is blind to a track left behind. |
| E12.5 | **`.kicad_pro` binds net classes by NAME.** Re-spell the nets and every assignment key stops matching, so each re-spelled net falls back to Default and its real clearance/width rules stop being enforced -- silently, and in the direction that makes a board look *better* or worse at random. | Run `netrules_k --apply` after any rename. And when comparing a board against an older copy, copy its `.kicad_dru` too: a DRC run without it skips the custom rules entirely and invents a clean baseline (this cost an hour here -- 'HEAD had 287 errors' was really 361). |
| E12.6 | **A symbol property's rotation is relative to its symbol.** `(at x y 0)` on a symbol placed at 90 is drawn VERTICALLY, and KiCad normalises the result to horizontal-or-vertical so text never reads upside down. 262 of Stratos 2 comms' 310 symbols are rotated, so any audit that reads the stored angle alone is measuring 85% of the sheet wrongly -- ours reported 0 text overlaps on sheets with 78 real Reference-over-Value collisions. | Effective angle = `(symbol_rot + prop_rot) % 180`. And a field added to a SYMBOL must be mirrored onto the FOOTPRINT or KiCad's schematic parity reports it missing, once per part. |
| E12.7 | A tool that legitimately rewrites the sheet after `schgen_k` must RE-BASELINE, or `schsync_k` reports the tool's own output as human edits (118 of them) and the next `schgen_k` refuses to regenerate over changes it made itself. | `schsync_k.rebaseline(board)`; `schannotate_k` and `schtidy_k` both call it after `--apply`. |
| E12.8 | **A shaped label's box side comes from `justify`, not from its angle.** KiCad never draws label text upside down, so `(at x y 0)` and `(at x y 180)` render IDENTICALLY, as do 90 and 270 -- the angle only chooses horizontal or vertical. `justify left` puts the body to the RIGHT (horizontal) or UP (vertical) of the anchor; `justify right` puts it left / down. Omitting justify entirely is worse than either: the text straddles the box. Verified by rendering all eight combinations. | Set justify from the direction the port must read, never a constant. `kicadsch.label()` maps rot -> (angle, justify) and `schtidy_k` reads the box side back out of justify. Writing `justify left` unconditionally made every port extend +x whatever direction was asked for, so a port on a right-hand pin ran back across the pin numbers into its symbol -- the first thing a human notices, and invisible to the netlist, to ERC, and to a text-vs-text overlap check alike. |
| E12.9 | **A symbol PROPERTY's box side comes from `justify` too, and the SYMBOL's rotation flips it.** Effective angle is `symbol_rot + prop_rot` (E12.6); on top of that, KiCad never draws text upside down, so at 180 and 270 it renders the text the readable way round and INVERTS the justification to compensate -- a `justify left` property on a symbol placed at 180 draws to the LEFT of its anchor. Measured, not assumed: `GND` on a `power:GND` at 180 renders left of its anchor and `C_VCCB` on a capacitor at 90 renders above it, both carrying `(justify left)`. | Model the box from justify, never as "centred on the anchor". Every one of Stratos 2 comms' 1798 properties carries `justify left`; treating them as centred put every box half a text-length away from its own text, so `GND` printed straight through `C_VCCB` while `schtidy_k` reported the sheet clean -- **93 real overlaps invisible**. `schtidy_k.prop_dir()` is the one reader; `anchor_for()` inverts it when placing. Omit the justify token when you want KiCad to centre the text (what a power symbol's name wants). |
| E12.10 | **A power symbol IS its glyph, and its pin sits at the ORIGIN.** So the generic property offset every other symbol uses -- `(+2.54, +1.27)` from the origin -- lands the net name inside the arrow or bar as soon as the symbol is rotated to point the other way. 69 of Stratos 2 comms' 180 power texts printed through their own glyph. Nothing could see it: the overlap audit excludes `#PWR`/`#FLG` symbols as obstacles **deliberately**, because a port may legitimately sit near a power stub. | Measure the glyph's real extent from the library symbol and put the name BEYOND it, centred on the stub -- above a rail, below a ground, which is both KiCad's own convention and what a reader expects. `kicadsch._place_power_text()` does it at creation; `kicadtest.py` asserts it for all four rotations. An exclusion that makes a gate blind is a reason to check the thing at its source, not to widen the gate. |
| E12.11 | **A symbol's REFERENCE lives in its `(instances ...)` block.** The `Reference` property is display text; the netlister, the renderer and every export read the instance. Setting only the property renames nothing -- 112 of Stratos 2 comms' 124 symbols held `C18` in the property and `C_IO1` in the instance, and the sheet netlisted and exported as `C_IO1`, so `--style numbered` had never renumbered anything. | Write both, or better, know the designator BEFORE placing the symbol (`schannotate_k.designators()` is a pure function of plan + style + record, so `schgen_k` resolves it up front). And never identify a part by its reference across a rename: stamp `Plan ID` at creation. Matching plan id -> "the symbol whose Reference equals it" put the SIM holder's part number on the u.FL connector, with netlist, ERC and BOM all still passing. |
| E12.12 | **A shaped label's BOX is bigger than its text, and the text is centred in it.** The box runs about 2 x the font size tall (2.54 mm at size 1.27) against a 1.59 mm glyph height, and it is centred on the anchor. So `(justify left bottom)` -- putting the baseline on the anchor -- rides the glyphs up until the box's own top edge cuts through them, and modelling a port as its glyph box alone lets two ports stack 2.54 mm apart with their boxes touching (38 pairs read as clear). | Give a label a HORIZONTAL justify only. Model its obstacle box at the drawn height, not the text height. And leave a label enough stub to slide PAST a neighbour -- a box is ~13 mm long, so a 10 mm slide limit cannot clear one. |
| E12.13 | **A label is a BOX on a drawing, and a wire drawn through that box is invisible to every connectivity check.** KiCad does not connect two wires that merely cross, and a wire crossing a label's chevron connects to nothing either -- so the netlist, ERC, the text-vs-text audit and the symbol-body audit all pass while a reader sees the net name printed across three other wires. 11 of Stratos 2 comms' 149 labels had a foreign wire through them; `CANL` sat inside the stack header's fan of eight GND wires collecting to their rail, and the board was reported as ready for layout. | Audit a label's box against WIRES, and decide *foreign* by connectivity, not distance -- `schtidy_k.net_groups()` unions wire endpoints, bonded T's, and ends that share only a NAME, because a label lying along its own net is how every stub is drawn. Relief then needs two things the pass did not have: a transverse crossing must be PRICED rather than vetoed (the only exit from a fan is across it), and enough reach to clear the whole fan -- 14 steps left five labels sitting on wires, 28 clears them and 36 gains nothing. |
| E12.14 | **A block frame drawn from the plan's bbox does not contain what gets drawn.** `schlayout` sizes a block from its PARTS; `schgen_k` then draws an outward stub at every pin, a net name at the end of it, and a collector rail for a multi-pin net -- none of which a part position predicts. The stack header's GND rail sits 6.35 mm outside its own block, so the `STACK IF` frame was drawn straight through eight wires and both `CANL` boxes: a blue rule cut across the circuit it exists to contain. | Fit the frame to the DRAWING, from the pass that MOVES things (`schtidy_k.fit_frames`, called by `relieve()`) -- not from the generator. Written as a step of schgen_k it ran last only within schgen_k; `schannotate_k --apply` then re-tidied the sheet, slid a `CANL` port 6 mm further out and saved, and the same frame cut the same net again. **A rule enforced by one writer is not enforced**; put it where the mutation happens and make the shared verdict report it, so no writer can leave the sheet in a state the audit would fail. Grow it to hold whatever it intersects, up to a cap; a run needing more than the cap is a wire genuinely leaving the block and is reported, never swallowed. Then say so if two grown frames now overlap, which would be worse than the clipping it fixed. |
| E12.15 | **The sheet speaks DESIGNATORS; the IR speaks PLAN IDS. Every lookup across that boundary must translate, and on a `semantic` board you cannot tell whether it did.** `kicad-cli sch netlist` keys pins as `REF.PIN`. `pcbgen_k` looked them up as `<plan id>.PIN` while building its IR-net -> KiCad-net-name map. Where plan id == reference (every board before this one) the two are identical, so the 555 regression reported `parity 0` throughout. On stratos2-comms (`designators: numbered`) plan `U3` is the SIM800C and the SHEET's `U3` is a different part, so `+4V0` -- the 2.1 A GSM rail -- was built onto the board as `LORA_NRESET`: **24 pads on the wrong net, and 4 nets that never reached the board at all.** | Translate at the boundary and name the function that does it (`pcbgen_k.live_netnames`), so it can be tested with plan ids and references that DISAGREE -- a test that only exercises the case where two things are equal cannot tell you which one the code used. Nothing upstream can catch this: the netlist-vs-plan check proves the SHEET, and `drc --schematic-parity` is the only gate that compares board to sheet -- so treat a `net_conflict` as an error, never as one warning among hundreds. Give no-connect pads their `unconnected-(REF-PIN-PadN)` net too, or 61 cosmetic conflicts bury the 24 real ones in the same list. |
| E11.14 | **A logo's COUNTERS are sub-paths too, and a `gr_poly` has no holes.** EasyEDA stores the inside of an O as a second, oppositely-wound sub-path within the letter; outside a zone KiCad has no polygon-with-holes primitive, so there is nowhere for it to go. Both available behaviours are wrong and both shipped: KiCad's importer DROPS the inner rings (24 of 32 on Stratos 2's bottom wordmark) and the first rebuild filled all 32 -- either way every O, A, R and P was a solid blob, and the roundel's star field was a disc. Nothing flagged it: the bbox, the 24-to-32 count and the 34 mm move were all exactly as expected. | `fracture_rings()` does what KiCad's own bitmap2component does (`SHAPE_POLY_SET::Fracture`): group the rings by containment, decide fill-vs-hole by DEPTH PARITY (so the star inside the roundel's counter is an outline again), and splice each hole into its parent through a zero-width slit -- one simply-connected ring that Clipper's nonzero, PIL's even-odd and the gerber renderer all empty correctly. Verify by area, not by eye or by count: the union of the emitted rings must equal the even-odd union of the source sub-paths (symmetric difference 0.000000 on both Stratos 2 logos). |

## Verified vertical slice (2026-09-10, `boards/555-astable-kicad`)

`plan.json` → `kicadlib fetch` (7 LCSC parts → `lib/`) → `kicadlib metrics` (symbol metrics
from `.kicad_sym`) → `schlayout.py` (unchanged) → `schgen_k.py` → `.kicad_sch` whose
`kicad-cli` netlist equals the IR on the first run, ERC 0 errors → `pcbgen_k.py` →
`.kicad_pcb` (parity link per footprint) → `kicadsnap` → `placescore.py` (unchanged) PASS
→ `kicad-cli pcb drc --schematic-parity` 0 parity issues → `kicad-cli pcb render` shows
every STEP model in place.


## E10 — Power copper, Freerouting's model, and the EasyEDA Pro importer (2026-09-12, n600 runs 5-11 + Stratos 2)

| # | Fact (verified) | Consequence in the scripts |
|---|---|---|
| E10.1 | An autorouter routes a net at ONE width; a 3 mm class net with one 0.5 mm-pitch pin is either left unrouted or necked to what that pin admits for its whole length (plain Freerouting on n600: the 12 A bus, the 10 A return and the phases on 0.25 mm, 9 nets + 34 items open). | Power copper is DRAWN (`powerpoly_k`: terminals + bars + via arrays) before any router runs; the router only gets the thin branches. |
| E10.2 | Freerouting accepts `(plane "NET" (polygon L 0 ...))` in `structure` and treats it as connected copper of that net: pins it covers are connected, branches route to it. Export the FILLED polygon (KiCad's `filled_polygon`, holes as slits), not the zone outline -- the outline overlaps foreign pads and each overlap is a pre-existing violation Freerouting will not route through. | `dsngen_k` exports zones this way; a refill runs after the last via is placed so the fills carry the holes. |
| E10.3 | Freerouting applies hole clearance between a via and a pad of the SAME net (KiCad does not): a via array inside a tab = one violation per via (86 on n600). Left out of the DSN the router routes over the vias (78 hard errors). | Power via arrays go out as `(keepout "via" (circle ...))` discs, size + 2 x clearance. |
| E10.4 | Two overlapping same-net pads in one footprint (PowerPAK's second `8`) are two pins to Freerouting and one clearance violation each. | A pad mostly inside a bigger same-net pad of its own footprint is not exported. |
| E10.5 | `freeroute_k --drc-only` (Freerouting 2.4.1 `-drc`) writes its own DRC JSON: the pre-existing "violations" a pass reports are listed with both items. | Read it before touching a rule. Run 7's 88 were fan-out stubs 0.153 mm from neighbouring pins -- a capsule pad model. |
| E10.6 | KiCad DRC's `via_dangling`/`track_dangling` warnings do not stop the fill; `unconnected_items` between two ZONES of one net means their fills do not touch and no via links them. | `powerpoly_k` mirrors the connected own-layer copper under a via array and subtracts what another net already owns on the far side. |
| E10.7 | A footprint `Value` is compared UNESCAPED by `--schematic-parity`; a symbol NAME escapes `/` as `{slash}` and JLC2KiCadLib names symbols by value, so `WS2812B-B{slash}W` in a footprint Value is a parity error; DNP/in_bom on a symbol must be `(attr dnp exclude_from_bom)` on the footprint. | `kicadpcb.place(..., dnp=)` + value unescape; `pcbupdate_k` unescapes too. |
| E10.8 | KiCad connects a pin whose connection point lies on the MIDDLE of a wire (a rail through a regulator's two VOUT pins is fine; a rail through a foreign pin merges the nets with no ERC error of its own -- only `multiple_net_names` when a label disagrees). | `schgen_k.lint_wires_vs_pins` refuses a wire through a pin of another net; the fix is a plan `nudge`. |
| E10.9 | KiCad 10.0.6 still ships the SWIG `pcbnew` module (`<KiCad>/bin/python.exe`) with `PCB_IO_MGR.EASYEDAPRO`: `LoadBoard(epro, EASYEDAPRO)` imports an EasyEDA Pro project archive headlessly (multi-PCB projects: the first board). EasyEDA exports the archive over the bridge with `sys_FileManager.getProjectFile(name, undefined, "epro")` (447 KB for Stratos 2). | `easyedaimport_k`: replica board, placement plan, outline transplant, footprint extraction (pad angles ABSOLUTE in a board: subtract the instance rotation). |
| E10.10 | A pad `(drill oval w h)` carries the token `oval` before its numbers. | `kicadsnap` / `viaclear_k` read the numbers after the token. |
