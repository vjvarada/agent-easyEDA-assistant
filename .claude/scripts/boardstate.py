#!/usr/bin/env python3
"""Board build state machine -- where is this board, and what happens next.

    python .claude/scripts/boardstate.py status  --board <b>   # offline, instant
    python .claude/scripts/boardstate.py brief   --board <b>   # brief the NEXT stage
    python .claude/scripts/boardstate.py gate    --board <b>   # run this stage's gates
    python .claude/scripts/boardstate.py advance --board <b>   # move on (gated)
    python .claude/scripts/boardstate.py init    --board <b>
    python .claude/scripts/boardstate.py handoff --board <b> --note "..."

WHY THIS EXISTS
---------------
`knowledge/board-creation-workflow.md` is the reasoning; this is the part a
session can *execute*.  A knowledge file is passive -- an agent has to know to
read it, and nothing tells it which of the eight stages a half-built board is
actually in.  State that lives only in a conversation is lost at the next
session; state that lives in `boards/<b>/build-state.json` is not.

THE CO-PILOT CONTRACT IS ENCODED, NOT DESCRIBED
-----------------------------------------------
Every stage declares an `owner`.  Stages owned by `user` or `both` carry a
`handoff` -- the thing the agent must STOP and hand over, rather than solve.
`advance` refuses to cross a handoff that has not been recorded, because the
whole failure mode this workflow exists to prevent is an agent optimising
straight through a decision that was the user's to make.

`advance` also refuses on a failing blocking gate.  `--force "<reason>"` is
allowed and the reason is written into the state file, so a knowingly-accepted
failure stays visible instead of becoming folklore.

GATES ARE REAL COMMANDS
-----------------------
Every entry below is a script that exists in this repo, with its real argument
form (verified 2026-08-25 by reading each one's argparse -- a gate list of
plausible-looking commands that error out is worse than no gate list).
Gates that need a live document declare `doc`; the runner activates it from
`board.json` and restores whatever was active when it started.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".claude" / "scripts"


def _utf8():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ---------------------------------------------------------------- the stages

STAGES = [
    {
        "id": "A", "name": "Schematic v1", "owner": "agent",
        "summary": "Block-level plan with NO coordinates; the compiler solves "
                   "geometry against the measured symbol cache.",
        "chain": "plan.json -> schlayout -> schplan -> schgen -> schlint",
        "traps": [
            "Never hand-drive eda.sch_* for a from-scratch drawing -- schgen "
            "gates on schplan + preflight before it wipes anything.",
            "A wire's `net` arg is a GLOBAL LABEL, so connectivity is "
            "name-driven and routing is cosmetic. Endpoint-touch and collinear "
            "overlap MERGE nets; crossings are safe.",
            "No auto-annotation ever fires -- schgen forces designator = IR id.",
        ],
        "gates": [
            {"label": "IR/plan validity + solver regression",
             "cmd": ["python", "{S}/schcheck.py"], "doc": None, "blocking": True},
            {"label": "interface support-circuit completeness",
             "cmd": ["python", "{S}/circuitcheck.py", "--board", "{board}"],
             "doc": None, "blocking": True},
            {"label": "netlist vs expected + geometric lint",
             "cmd": ["python", "{S}/schlint.py", "{boarddir}/expected.json", "--geom"],
             "doc": "sch", "blocking": True},
        ],
        "handoff": None,
    },
    {
        "id": "B", "name": "Placement", "owner": "both",
        "summary": "Solve blocks, floorplan as rigid bodies, apply, score -- "
                   "then hand to the user and read their pass back as RULES.",
        "chain": "pcblayout -> pcbfloor -> pcbplace --apply -> placescore -> USER -> learnplace",
        "traps": [
            "Decide net-class WIDTHS BEFORE placing, then place to satisfy them "
            "(gate with routability.py). Width is a placement constraint.",
            "Re-measuring footprints is TWO commands: `pcbmetrics measure --all` "
            "THEN `pcbmetrics bodies`. measure alone restores pads but NOT the "
            "layer-48 package bodies, and every courtyard silently degrades.",
            "Evaluate offline with tryplace.py before writing -- pcbplace --apply "
            "mutates the document, so every rejected idea otherwise costs a write.",
            "pcbplace rejects UNKNOWN PLAN KEYS as a hard error. A plan that said "
            "`rot` where the schema says `rotation` had its angles silently "
            "dropped and the read-back verifier still reported a match.",
            "RF SECTION: plan it BEFORE placing it -- boards/<b>/rf-plan.json (zone, RF nets, "
            "reference layer, fence offset/pitch, stitch gap, shield-can decision). A via fence "
            "needs +-(trace hw + gap + via) of clear space beside every RF run, a can needs its "
            "wall band and every RF part inside it, and stitching needs open GND area: all three "
            "are PLACEMENT room that routing cannot add without re-placing the block (rfcheck "
            "P1-P5; owner, 2026-10-03, before the OpenLST radio).",
        ],
        "gates": [
            {"label": "hard gates / cost ranks / domain intent",
             "cmd": ["python", "{S}/placescore.py", "--board", "{board}", "--save", "{snap}"],
             "doc": "pcb", "blocking": True},
            {"label": "width-aware routability (cut line + escape)",
             "cmd": ["python", "{S}/routability.py", "--board", "{board}"],
             "doc": "pcb", "blocking": False},
            {"label": "via space / channel demand",
             "cmd": ["python", "{S}/viaspace.py", "--board", "{board}"],
             "doc": "pcb", "blocking": False},
            {"label": "per-IC pin escape",
             "cmd": ["python", "{S}/escapecheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": False},
            {"label": "satellites at the pin they serve",
             "cmd": ["python", "{S}/servescheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": False},
            {"label": "RF room: fence, GND-pad vias, stitch sites, shield-can band (rfcheck P1-P5)",
             "cmd": ["python", "{S}/rfcheck.py", "--board", "{board}", "--snapshot", "{snap}"],
             "doc": None, "blocking": False},
        ],
        "handoff": "USER fine-tunes the placement by hand and LOCKS what they "
                   "decide. Then run learnplace.py on the before/after pair and "
                   "absorb the result as a rule -- never re-solve over it.",
    },
    {
        "id": "C", "name": "Feedback -- placement changes the schematic", "owner": "both",
        "summary": "A pin assignment made before placement is a guess; once the "
                   "parts are down it is a measurable question. Re-open it.",
        "chain": "pinswap (propose) -> netmove.py --apply -> re-run stage A gates",
        "traps": [
            "MEASURE BEFORE COMMITTING. A full MCU remap bought only 9% of "
            "pin-to-target wirelength and was correctly REJECTED.",
            "The assignment lives in FOUR places -- plan.json (by pin NAME), "
            "expected.json, the live schematic stub, the live PCB PAD_NET record. "
            "All four must move together or the next tool silently reverts it.",
            "Never `schgen` to make a small pin change: it WIPES, and pushing to "
            "the PCB needs Update-PCB-from-Schematic which re-places every "
            "unlocked part off-board and strips locks.",
        ],
        "gates": [
            {"label": "netlist still matches expected",
             "cmd": ["python", "{S}/schlint.py", "{boarddir}/expected.json", "--geom"],
             "doc": "sch", "blocking": True},
            {"label": "interfaces still complete",
             "cmd": ["python", "{S}/circuitcheck.py", "--board", "{board}"],
             "doc": None, "blocking": True},
        ],
        "handoff": "USER approves each proposed pin move. Price every one in mm "
                   "before proposing it.",
    },
    {
        "id": "D", "name": "Widths and rules", "owner": "agent",
        "summary": "Width is decided by measured pad geometry, PER NET not per "
                   "class -- the ceiling is a function of pitch, not pad size.",
        "chain": "netclasses.json -> netrules --install --apply --verify -> routeorder --write (the routing ladder)",
        "traps": [
            "The ROUTING LADDER is part of this stage's output (user directive "
            "2026-09-18): routeorder.py ranks every net most-critical-first from "
            "netclasses.json + plan.json + the snapshot and writes "
            "boards/<b>/routing-order.{json,md}. Stage E walks it tier by tier; "
            "a net not on the ladder is a net nobody decided about.",
            "A Track rule is a {min, default, max} TRIPLE in MIL, and min<default "
            "is the neck-down mechanism -- it does NOT make the router taper.",
            "The router's `layers` ships as ALL copper layers, which is exactly "
            "why an autoroute buries signals in the inner GND planes.",
            "Declare max_frequency_hz here -- stitching pitch defaults to 5.0 mm "
            "and the RF corner, not the digital knee, sets it.",
        ],
        "gates": [
            {"label": "live ruleset / router config / diff pairs vs declaration",
             "cmd": ["python", "{S}/netrules.py", "--board", "{board}", "--verify"],
             "doc": "pcb", "blocking": True},
            {"label": "routing ladder written and current (routeorder --check)",
             "cmd": ["python", "{S}/routeorder.py", "--board", "{board}", "--check"],
             "doc": None, "blocking": True},
        ],
        "handoff": None,
    },
    {
        "id": "E", "name": "Routing -- densest component first", "owner": "both",
        "summary": "Walk the routing ladder (routing-order.md) top down: tier 1 by "
                   "hand and LOCKED, tier 2 bus by bus, then one router pass per "
                   "tier (Selected Nets, Existing = Keep), finish the leftovers by hand.",
        "chain": "routeorder --check (the ladder) -> USER hand-routes tier 1 + locks -> "
                 "PASS P (power distribution): power-budget.json -> regioncheck -> powervias --budget --top-up --apply -> padfield --all --apply -> "
                 "coppergen --apply -> copperrebuild.py (rebuilds AND closes the modal) -> planecheck -> "
                 "tier 2 bus by bus -> checkpoint -> autoroute tiers 3..5 one tier per run (UI) -> gridroute -> plancheck",
        "traps": [
            "ROUTE IN LADDER ORDER, never 'All Nets'. Each router run is ONE tier "
            "(or one bus) with Routing Nets = Selected Nets and Existing tracks = "
            "Keep; the earlier tiers' copper is the obstacle set of the later ones. "
            "The ladder is boards/<b>/routing-order.md; regenerate it with "
            "routeorder.py --write whenever netclasses.json or plan.json change.",
            "DELETE EVERY DIFFERENTIAL-PAIR DECLARATION before the autoroute. A "
            "declared pair is routed by a separate path that does not credit "
            "existing copper -- it laid a second complete path beside correct USB "
            "routing at 7.09 mil against an 8 mil floor.",
            "The Auto Route DIALOG governs the run, not the document -- it "
            "rewrites the AUTO_ROUTER record from its own widgets every time. "
            "The handoff is a BRIEFING, not a config push.",
            "Exclusion defends against ADDED copper; locking defends against "
            "DELETED copper. Neither substitutes for the other -- do both.",
            "Checkpoint first, and verify the checkpoint's -<docUuid8> suffix "
            "against board.json pcbUuid: reading the UI over the bridge can leave "
            "the SCHEMATIC active and silently checkpoint the wrong document.",
            "FINISH POWER BEFORE TIER 2 -- every power net in ONE PIECE, proved "
            "by netconnect (which unions the real copper: pads, vias, tracks, "
            "fills and every poured piece per layer) and not by reading the DRC's "
            "rat's-nest ledger, which names endpoints and cannot tell you which "
            "pad is stranded. That includes the fine-pitch pins' stubs to their "
            "own decaps, any local power net with no plane of its own (a USB VBUS "
            "input), and the test points last, on whatever layer is still free.",
            "PASS P COMES BEFORE TIER 2, not at stage F. Every power net becomes a "
            "poured region on ONE inner layer with a locked via at each rail pin, "
            "so the router never sees a power net and the outer layers stay free "
            "for the buses. Author boards/<b>/power-budget.json FIRST (what each "
            "net carries, between which pads) -- it is design intent, not geometry.",
            "REGIONS MUST NOT OVERLAP. Pour priority is not a usable mechanism "
            "(a priority-1 island created after a priority-2 rail poured NOTHING, "
            "and readback priorities do not follow the created value), and a "
            "polygon with a HOLE ring breaks the app's rebuild. An island inside a "
            "rail is a KEYHOLE: the island offset by the gap, opened to the rail's "
            "outer edge by a 0.3 mm slit. regioncheck.py enforces non-overlap.",
            "ORDER: vias, then pours, then copperrebuild.py (Rebuild All, and it CLOSES the dialog -- left open it blocks all drawing) "
            "(the DOM; rebuildCopperRegion() returns another pour's fills and "
            "rebuilds nothing). A via added AFTER a pour is not wrapped by it and "
            "a via added after the tracks that meet it is not credited by the DRC "
            "ledger -- recreate the pour, and create vias before traces.",
            "THE PAD-TO-PLANE HOP IS PART OF THE POWER BUDGET, and it is where "
            "power nets are actually thin. A 0.3 mm barrel plated 25 um is "
            "0.024 mm2 -- about a 20 mil trace, ~0.9 A at 10 C -- so a 2 A "
            "terminal on one via is a 0.9 A connection behind a 5 A pad, and no "
            "DRC, no area measurement and no picture shows it. Size every drop "
            "from the budget (powervias --budget --top-up --factor 2.0: vias = "
            "A_rms x factor / 0.9 A, stub widened to 80 % of the pad) and "
            "re-measure with planecheck, which counts drops along the stub CHAIN "
            "and by a pad-sized radius. The same applies to a pour's THERMAL "
            "SPOKES into a same-net pad: n spokes of the pour's line width IS "
            "the connection.",
            "OVER-ENGINEER BY 20-30 %, NOT 100 % (user, 2026-09-19). The margin "
            "on a drop is factor 1.25. Where a whole number of vias overshoots "
            "it, that is granularity, not margin -- say so. A 0.4 A terminal on "
            "two vias is 4x its current and looks like what it is.",
            "A HIGH-CURRENT TERMINAL IS A COPPER TAB, NOT A PILE OF STUBS. Sizing "
            "a drop adds vias, and one stub per via leaves a 12 mil wire at one "
            "angle beside a 1.3 mm wire at another -- correct and visibly "
            "accidental. padfield.py redraws it as one rectangle holding the vias "
            "in a row -- SHAPED: full pad width at the root, a 45 degree taper to "
            "the width the field needs, chamfered corners, never wider than the "
            "pad. It is a FILL, so it has no auto-clearance: it is checked "
            "against every foreign pad, track and via before it is drawn. A "
            "terminal needing ONE via keeps a single pad-width stub.",
            "RATE HEATING ON RMS, NOT THE PEAK. A 2.1 A / 577 us pulse at 12.5 % "
            "duty heats copper like 0.74 A. The peak sets the IR DROP, a different "
            "test against a different budget. Gating thermals on the peak condemns "
            "correct copper; gating IR drop on the RMS passes a rail that sags.",
            "RF lines go on TOP only, over an Inner1 that carries NO track anywhere in the RF "
            "zone (TI AN094 9.6 / AN096 7.5: 'Layer two is a complete ground plane and is not used "
            "for any routing'), and no other net's via within trace hw + 3 x dielectric of an RF "
            "trace -- its antipad opens the plane under the line. Draw the fence GND vias WITH "
            "the RF trace, at rf-plan's offset and pitch: added afterwards they find the space "
            "already taken. And pass routecheck --board: the bare matrix is 6 mil.",
        ],
        "gates": [
            {"label": "routing ladder current (routeorder --check)",
             "cmd": ["python", "{S}/routeorder.py", "--board", "{board}", "--check"],
             "doc": None, "blocking": True},
            {"label": "power planes: neck, ampacity, IR drop, via count per terminal",
             "cmd": ["python", "{S}/planecheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": True},
            {"label": "every power net in ONE piece (netconnect, from the copper)",
             "cmd": ["python", "{S}/netconnect.py", "--board", "{board}"],
             "doc": "pcb", "blocking": True},
            {"label": "RF: lines on TOP over an unrouted Inner1, fence drawn with the line (rfcheck C1/C2)",
             "cmd": ["python", "{S}/rfcheck.py", "--board", "{board}", "--refresh"],
             "doc": "pcb", "blocking": False},
            {"label": "DRC (run pcb_Drc.check(false,true,true) -- all three args)",
             "cmd": None, "doc": "pcb", "blocking": True,
             "manual": "DRC must be 0 before leaving this stage."},
            {"label": "oscillator routable on one layer",
             "cmd": ["python", "{S}/xtalcheck.py", "{snap}"], "doc": "pcb",
             "blocking": False},
        ],
        "handoff": "USER hand-routes the critical nets first and LOCKS them, then "
                   "runs the autoroute dialog from the agent's briefing, then "
                   "approves the finish-by-hand pass.",
    },
    {
        "id": "F", "name": "Copper", "owner": "agent",
        "summary": "Pours every layer -> verify the FILL -> stitching vias -> "
                   "orphan-island audit. In that order.",
        "chain": "coppergen -> getCopperRegion -> stitchvias --apply -> audit",
        "traps": [
            "SEQUENCING IS THE POINT: stitching must come AFTER the final route, "
            "or the copper it was placed against moves and every via is void.",
            "Verify the fill through getCopperRegion() -- an INSTANCE method. "
            "rebuildCopperRegion reports success even when nothing filled.",
            "A pour clears foreign copper automatically; a FILL does not. That is "
            "why a heat spreader must be a Fill, and why a foreign-net pad on one "
            "is a short no placement gate can see.",
            "A two-layer spreader is two ISLANDS until vias bond them -- "
            "spreadergen sizes copper and knows nothing about bonding.",
            "The GND pours RE-CUT every power region (a plane pour claims the "
            "space between them, and its own vias anti-pad through them), so "
            "re-run planecheck AFTER this stage, not only in E.",
            "Stitch an RF zone at the VENDOR board's density, not the board-wide lambda/20 "
            "grid: TI's CC1101-CC1190EM 869 MHz has a GND via within 2.4 mm of the next for 90 % "
            "of its 249 vias (lambda/20 at the PA's 3rd harmonic is 3.2 mm; at the carrier "
            "8 mm). Every RF-part GND pad gets its own via; a shield-can frame gets a via ring "
            "at the fence pitch. rfcheck C3 / P4.",
        ],
        "gates": [
            {"label": "no foreign-net pad on a fill",
             "cmd": ["python", "{S}/fillcheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": True},
            {"label": "orphan-island audit",
             "cmd": ["python", "{S}/stitchvias.py", "--board", "{board}", "--audit-only"],
             "doc": "pcb", "blocking": False},
            {"label": "power planes still good after the GND pours (planecheck)",
             "cmd": ["python", "{S}/planecheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": True},
            {"label": "RF zone: Inner1 continuous, fence gaps, stitch density, can ring (rfcheck)",
             "cmd": ["python", "{S}/rfcheck.py", "--board", "{board}", "--refresh"],
             "doc": "pcb", "blocking": True},
        ],
        "handoff": None,
    },
    {
        "id": "G", "name": "Pre-fabrication review", "owner": "both",
        "summary": "A board is not finished when DRC is clean. Run every gate and "
                   "report each finding with severity AND whether it blocks fab.",
        "chain": "every schematic + PCB gate, then the reviewer's sweep",
        "traps": [
            "A GREEN EXIT ON A GATE THAT PRINTS A TO-DO LIST IS NOT A PASS. "
            "circuitcheck exits 0 while reporting 'N manual check(s) listed', "
            "and on stratos2 those 15 rows went unworked for weeks while stage "
            "G looked passable. The MANUAL list IS the work list: close each "
            "row with a verbatim datasheet quote + file:line, or defer it with "
            "a stated reason. Working it once found a GNSS that would silently "
            "never get a fix. See knowledge/schematic-functional-review.md.",
            "SEVEN CHECK CLASSES HAVE NO GATE AT ALL -- peripheral pin "
            "capability, strap/mode pins AT THE SPEC CORNERS (the MCU's "
            "power-up pull is a circuit element), shared-function pins (a "
            "pin's second name can be a boot strap), bus address collisions, "
            "TX/RX direction from the pin table's I/O column, shared-bus "
            "tristate, and floating inputs vs the MCU's input-leakage errata.",
            "READ THE FAILURES BEFORE BELIEVING THEM -- several gates "
            "threshold-graze on correct work. 0.25 mm courtyard is IPC-7351B "
            "Level B, a density class, not a fab limit.",
            "BEFORE REPORTING RAW TOOL OUTPUT AS A DEFECT, read whether this "
            "repo's own wrapper already fixes it -- mfgexport.py already drops "
            "the CPL rows JLCPCB rejects. And check a mirror's TIMESTAMP "
            "before diffing it: a stale live.json invents defects both ways.",
            "Read the DRC LOG, not the DRC count. sch_Drc.check returns only "
            "[{type,count}] and the log container is VIRTUALISED.",
            "A no-connect flag is a design ASSERTION, not a warning suppressor. "
            "Clear every unconnected pin by datasheet quotation.",
            "A rail's NAME is not its voltage -- enumerate every power SOURCE "
            "MODE and check the worst rail against the highest load minimum.",
            "Check the CURRENT PATH, not the net's width histogram: widest-path "
            "bottleneck, then drop-below-W reachability to tell leaf from trunk.",
            "'WILL IT WORK FIRST TIME?' IS AN ADVERSARIAL REVIEW OF THE RELEASED "
            "FILES, not of the document: five parallel areas (gates, circuit, RF, "
            "power/thermal, assembly/DFM) reading Gerbers, BOM/CPL and rendered "
            "datasheet figures; re-verify every finding with one measurement "
            "before acting; one disposition table. That is how a CPL device-name "
            "defect and a via on an isolated plane pad were found on a board "
            "every gate passed. knowledge/design-review-and-response.md.",
            "ANSWERING A REVIEWER: say exactly what is established -- "
            "'implemented', 'mitigation implemented', 'documents corrected', "
            "'pending <bench test>' -- never 'fixed' or 'validated' for what a "
            "bench test owns; label every worst-case input Guaranteed / Typical "
            "/ Assumption / eXtrapolation; never write a limit as an inequality "
            "on a register code that is not monotonic (CC1101 PATABLE).",
        ],
        "gates": [
            {"label": "schematic: solver regression",
             "cmd": ["python", "{S}/schcheck.py"], "doc": None, "blocking": True},
            {"label": "schematic: interface completeness",
             "cmd": ["python", "{S}/circuitcheck.py", "--board", "{board}"],
             "doc": None, "blocking": True},
            {"label": "schematic: netlist + geometry",
             "cmd": ["python", "{S}/schlint.py", "{boarddir}/expected.json", "--geom"],
             "doc": "sch", "blocking": True},
            {"label": "schematic: unused-pin census (ERC)",
             "cmd": ["python", "{S}/ncflag.py"], "doc": "sch", "blocking": False},
            {"label": "PCB: placement gates",
             "cmd": ["python", "{S}/placescore.py", "--board", "{board}", "--save", "{snap}"],
             "doc": "pcb", "blocking": False},
            {"label": "PCB: per-part datasheet layout rules",
             "cmd": ["python", "{S}/dsrules.py", "--board", "{board}", "--snapshot", "{snap}"],
             "doc": "pcb", "blocking": False},
            {"label": "PCB: foreign-net pad on a fill",
             "cmd": ["python", "{S}/fillcheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": True},
            {"label": "PCB: declared matched sets still matched",
             "cmd": ["python", "{S}/groupcheck.py", "--board", "{board}"],
             "doc": "pcb", "blocking": False},
            {"label": "PCB: rules vs declaration",
             "cmd": ["python", "{S}/netrules.py", "--board", "{board}", "--verify"],
             "doc": "pcb", "blocking": False},
            {"label": "PCB: DRC (pcb_Drc.check(false,true,true))",
             "cmd": None, "doc": "pcb", "blocking": True,
             "manual": "must be 0 violations"},
        ],
        "handoff": "USER accepts or defers every open finding. Nothing ships with "
                   "an unreviewed FAIL.",
    },
    {
        "id": "H", "name": "Silkscreen x2, then ship", "owner": "both",
        "summary": "Designators AND connector legends -- two different record "
                   "types, and no tool reports the second one missing.",
        "chain": "silkname --apply -> connector legends -> verify vs nets -> mfgexport "
                 "(--rot / --cpl-device) -> release folder + README (fabrelease "
                 "manifest/compare/check, fabdfm, mslcheck) -> ORDER-SPEC.md -> owner "
                 "fills the JLC form, agent checks it field by field "
                 "(knowledge/fab-release-and-order.md)",
        "traps": [
            "A RELEASE FOLDER IS IMMUTABLE once reviewed or ordered: a one-cell "
            "fix is a NEW folder (fabrelease compare proves what changed) and "
            "the old README gets only a SUPERSEDED banner (fabrelease "
            "supersede). After any EasyEDA hang, and before upload, re-export "
            "to scratch and gbrdiff against the release: copper XOR 0 or it is "
            "not the release (observation 94). Order from the committed folder, "
            "never a fresh export -- it drops the CSV corrections.",
            "THE CPL 'Device' COLUMN IS THE LIBRARY DEVICE'S NAME, not the part: "
            "mfgexport now prints a mismatch against the BOM part and the "
            "guarded --cpl-device flag to fix it in the CSV. Renaming the "
            "library device instead is owner-gated and can re-sync a "
            "hand-edited footprint.",
            "THE JLC FORM'S DEFAULTS ARE WRONG IN FIVE PLACES for an RF / "
            "via-in-pad board: Specify Stackup (No), Impedance Control (No "
            "requirement), Via Covering (Plugged), Min via size (0.3 mm), "
            "Confirm Production File (No) -- plus Confirm Parts Placement and "
            "Assembly remark both default to No, and 'rails on the shorter "
            "sides' is undefined on a square board. Check every screenshot.",
            "BAKE: mslcheck lists MSL>=4 parts with the datasheet's OWN bake "
            "limit. WS2812B is MSL 5a and limited to 70-75 C; a standard 125 C "
            "bake damages it. The bake remark names part, LCSC code, "
            "temperature and time.",
            "TWO PASSES. Designators are ATTR records (silkname owns them); "
            "connector legends are free-standing pcb_PrimitiveString records, so "
            "silkname and pcb_attr never touch them and neither reports them "
            "missing. Found only because a human noticed.",
            "VERIFY EACH LEGEND AGAINST THE NET, not the text -- it is the one "
            "artifact the harness integrator trusts absolutely. Three were wrong "
            "on an otherwise finished board (two swapped, one duplicated).",
            "Audit for designators that are HIDDEN rather than misplaced -- the "
            "solver never sees them. Four were invisible, including the crystal.",
            "Verify with an OS WINDOW CAPTURE, never the preview panel: the panel "
            "draws designators synthetically at part centres.",
            "placePcbOrder / placeSmtComponentsOrder SPEND REAL MONEY. Never call "
            "without explicit per-order confirmation.",
        ],
        "gates": [
            {"label": "no silkscreen stroke below the 6 mil fab floor",
             "cmd": ["python", str(ROOT / ".claude/skills/pcb-bulk-select/scripts/pcb_attr.py"),
                     "--key", "ALL", "--where", "lineWidth<6"],
             "doc": "pcb", "blocking": True, "expect": "matched: 0"},
        ],
        "handoff": "USER places the connector legends and approves the final "
                   "artwork, then confirms the order explicitly.",
    },
]

BY_ID = {s["id"]: s for s in STAGES}
ORDER = [s["id"] for s in STAGES]


# ---------------------------------------------------------------- state io

def board_dir(board: str) -> pathlib.Path:
    return ROOT / "boards" / board


def state_path(board: str) -> pathlib.Path:
    return board_dir(board) / "build-state.json"


def today() -> str:
    return _dt.date.today().isoformat()


def load(board: str) -> dict:
    p = state_path(board)
    if not p.exists():
        raise SystemExit(
            f"no build state for {board!r}.\n"
            f"  create it:  python .claude/scripts/boardstate.py init --board {board}\n"
            f"  (an existing board mid-build should init then --set-stage <ID>)")
    return json.loads(p.read_text(encoding="utf-8"))


def save(board: str, st: dict) -> None:
    state_path(board).write_text(
        json.dumps(st, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- rendering

def show_stage(s: dict, *, full: bool) -> None:
    own = {"agent": "AGENT", "user": "USER", "both": "AGENT + USER"}[s["owner"]]
    print(f"\n  STAGE {s['id']} -- {s['name']}   [{own}]")
    print(f"  {s['summary']}")
    print(f"  chain: {s['chain']}")
    if not full:
        return
    if s["traps"]:
        print("\n  TRAPS (each one shipped a wrong board first):")
        for t in s["traps"]:
            print(f"    - {t}")
    if s["handoff"]:
        print(f"\n  HANDOFF -- stop here and hand over:\n    {s['handoff']}")
    print("\n  GATES:")
    for g in s["gates"]:
        tag = "BLOCK" if g["blocking"] else "warn "
        doc = f" [{g['doc']}]" if g.get("doc") else ""
        if g.get("cmd"):
            print(f"    {tag}{doc} {g['label']}")
        else:
            print(f"    {tag}{doc} {g['label']}  -- MANUAL: {g.get('manual','')}")


# ---------------------------------------------------------------- gate runner

def _activate(board: str, want: str) -> str | None:
    """Switch the live app to the board's SCH or PCB document.

    Imported lazily so `status` stays offline and instant.  Returns the uuid
    that was active before, so the caller can put the user's tab back --
    tab context governs the API (sch_* returns [] on the PCB tab), and a gate
    run that silently leaves the wrong document active is how a later tool
    reads the wrong board.
    """
    sys.path.insert(0, str(SCRIPTS))
    from edabridge import exj                                  # noqa: PLC0415
    b = json.loads((board_dir(board) / "board.json").read_text(encoding="utf-8"))
    uuid = b["schUuid"] if want == "sch" else b["pcbUuid"]
    prev = (exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
                "return {uuid: (i && i.uuid) || null};", timeout=30) or {}).get("uuid")
    if prev == uuid:
        return prev
    exj('const r = await eda.dmt_EditorControl.openDocument("%s");'
        'await new Promise(x=>setTimeout(x,1000));'
        'try { await eda.dmt_EditorControl.activateDocument(r && r.tabId); }'
        'catch(e) {} await new Promise(x=>setTimeout(x,1200)); return true;'
        % uuid, timeout=90)
    return prev


def run_gates(board: str, sid: str, only_offline: bool) -> tuple[int, int, list]:
    s = BY_ID[sid]
    snap = ROOT / ".tmp" / f"boardstate-{board}.json"
    snap.parent.mkdir(parents=True, exist_ok=True)
    subs = {"S": str(SCRIPTS), "board": board,
            "boarddir": str(board_dir(board)), "snap": str(snap)}
    passed = failed = 0
    results = []
    entry_doc = None
    cur_doc = None
    if not only_offline and any(g.get("doc") and g.get("cmd") for g in s["gates"]):
        try:
            first = next(g["doc"] for g in s["gates"] if g.get("doc") and g.get("cmd"))
            entry_doc = _activate(board, first)
            cur_doc = first
        except Exception as e:                                  # noqa: BLE001
            print(f"  ! could not reach the live app ({e}) -- "
                  f"running offline gates only")
            only_offline = True
    for g in s["gates"]:
        if not g.get("cmd"):
            results.append((g["label"], "MANUAL", g.get("manual", "")))
            print(f"  MANUAL  {g['label']} -- {g.get('manual','')}")
            continue
        if only_offline and g.get("doc"):
            results.append((g["label"], "SKIP", f"needs the {g['doc']} document"))
            print(f"  skip    {g['label']}  (needs the {g['doc']} document)")
            continue
        if g.get("doc") and g["doc"] != cur_doc:
            try:
                _activate(board, g["doc"])
                cur_doc = g["doc"]
            except Exception as e:                              # noqa: BLE001
                failed += 1
                results.append((g["label"], "ERROR", f"activate: {e}"))
                print(f"  ERROR   {g['label']}: could not activate "
                      f"the {g['doc']} document ({e})")
                continue
        cmd = [c.format(**subs) for c in g["cmd"]]

        def _run():
            return subprocess.run(cmd, cwd=ROOT, capture_output=True,
                                  text=True, encoding="utf-8",
                                  errors="replace", timeout=900)
        try:
            r = _run()
            # A live gate can fail transiently: the app stays busy for a moment
            # after a heavy call (schlint's netlist export made the very next
            # getAllPrimitiveId 500 with "failed to get primitive IDs"), and a
            # gate that flakes is worse than no gate. Retry ONCE, and only on a
            # transport-shaped error -- never on a real gate verdict. The retry
            # is announced, so it can never be mistaken for a clean first pass.
            blob = (r.stdout or "") + (r.stderr or "")
            transient = any(k in blob for k in
                            ("HTTP 5", "BridgeError", "BridgeDisconnected",
                             "returned null"))
            if r.returncode != 0 and g.get("doc") and transient:
                print(f"  ...    {g['label']}: transient bridge error, "
                      f"settling 4 s and retrying once")
                import time
                time.sleep(4)
                r = _run()
        except Exception as e:                                   # noqa: BLE001
            failed += 1
            results.append((g["label"], "ERROR", str(e)))
            print(f"  ERROR   {g['label']}: {e}")
            continue
        tail = [ln for ln in (r.stdout or "").strip().splitlines() if ln.strip()]
        last = tail[-1] if tail else (r.stderr or "").strip().splitlines()[-1:] or [""]
        last = last if isinstance(last, str) else (last[0] if last else "")
        # An exit code is not always the criterion. `pcb_attr.py --where
        # lineWidth<6` exits NON-ZERO when nothing matched -- and nothing
        # matching is exactly this gate's pass condition. Where a gate declares
        # `expect`, that string in stdout is the verdict and the exit code is
        # ignored; otherwise exit 0 is the verdict.
        if g.get("expect"):
            ok = g["expect"] in (r.stdout or "")
        else:
            ok = r.returncode == 0
        if ok:
            passed += 1
        else:
            failed += 1
        mark = "ok     " if ok else ("FAIL   " if g["blocking"] else "warn   ")
        print(f"  {mark} {g['label']}")
        if last:
            print(f"          {last[:140]}")
        results.append((g["label"], "ok" if ok else "fail", last[:400]))

    # put the user's tab back -- leave the UI as you found it
    if entry_doc:
        try:
            sys.path.insert(0, str(SCRIPTS))
            from edabridge import exj                           # noqa: PLC0415
            now = (exj("const i = await eda.dmt_SelectControl"
                       ".getCurrentDocumentInfo();"
                       "return {uuid: (i && i.uuid) || null};",
                       timeout=30) or {}).get("uuid")
            if now != entry_doc:
                exj('const r = await eda.dmt_EditorControl.openDocument("%s");'
                    'await new Promise(x=>setTimeout(x,900));'
                    'try { await eda.dmt_EditorControl'
                    '.activateDocument(r && r.tabId); } catch(e) {}'
                    'return true;' % entry_doc, timeout=60)
        except Exception:                                       # noqa: BLE001
            pass
    return passed, failed, results


def blocking_failures(sid: str, results: list) -> list:
    block = {g["label"] for g in BY_ID[sid]["gates"] if g["blocking"]}
    return [lbl for lbl, st, _ in results if st in ("fail", "ERROR") and lbl in block]


# ---------------------------------------------------------------- commands

def cmd_init(a) -> int:
    p = state_path(a.board)
    if p.exists() and not a.force:
        raise SystemExit(f"{p} already exists (use --force to reset)")
    if not board_dir(a.board).exists():
        raise SystemExit(f"no such board directory: {board_dir(a.board)}")
    stage = a.set_stage or "A"
    if stage not in BY_ID:
        raise SystemExit(f"unknown stage {stage!r} -- one of {', '.join(ORDER)}")
    st = {
        "board": a.board,
        "created": today(),
        "stage": stage,
        "stages": {sid: {"status": "done" if ORDER.index(sid) < ORDER.index(stage)
                         else ("active" if sid == stage else "pending")}
                   for sid in ORDER},
        "handoffs": [],
        "accepted_failures": [],
    }
    save(a.board, st)
    print(f"  initialised {p.relative_to(ROOT)} at stage {stage}")
    show_stage(BY_ID[stage], full=True)
    return 0


def cmd_status(a) -> int:
    st = load(a.board)
    sid = st["stage"]
    print(f"\n  BOARD {st['board']}   started {st.get('created','?')}")
    print("  " + "-" * 64)
    for i in ORDER:
        mk = {"done": "[x]", "active": "[>]", "pending": "[ ]"}[
            st["stages"].get(i, {}).get("status", "pending")]
        s = BY_ID[i]
        own = {"agent": "agent", "user": "USER ", "both": "both "}[s["owner"]]
        print(f"  {mk} {i}  {own}  {s['name']}")
    show_stage(BY_ID[sid], full=False)
    hs = [h for h in st.get("handoffs", []) if h["stage"] == sid]
    if BY_ID[sid]["handoff"]:
        print(f"\n  HANDOFF {'RECORDED' if hs else 'OUTSTANDING'} for stage {sid}")
        if not hs:
            print(f"    {BY_ID[sid]['handoff']}")
    if st.get("accepted_failures"):
        print(f"\n  {len(st['accepted_failures'])} knowingly-accepted failure(s):")
        for f in st["accepted_failures"]:
            print(f"    {f['stage']}: {f['reason']}")
    print(f"\n  next: boardstate.py brief --board {st['board']}")
    return 0


def cmd_brief(a) -> int:
    st = load(a.board)
    show_stage(BY_ID[a.stage or st["stage"]], full=True)
    return 0


def unrun_blocking(sid: str, results: list, states: tuple = ()) -> list:
    """Blocking gates that never actually ran.

    A SKIPPED gate is not a PASSED gate. Reporting "no blocking failures" while
    a blocking gate was skipped for want of a live document is the same class of
    error this whole workflow exists to catch -- a verdict that overstates what
    was measured.
    """
    block = {g["label"] for g in BY_ID[sid]["gates"] if g["blocking"]}
    want = states or ("SKIP", "MANUAL")
    return [lbl for lbl, stt, _ in results if stt in want and lbl in block]


def cmd_gate(a) -> int:
    st = load(a.board)
    sid = a.stage or st["stage"]
    print(f"\n  gates for stage {sid} -- {BY_ID[sid]['name']}\n")
    _, failed, results = run_gates(a.board, sid, a.offline)
    bad = blocking_failures(sid, results)
    unrun = unrun_blocking(sid, results)
    print()
    if bad:
        print(f"  VERDICT: {len(bad)} BLOCKING gate(s) FAILED -- {', '.join(bad)}")
        if unrun:
            print(f"           and {len(unrun)} blocking gate(s) NOT RUN")
        return 1
    if unrun:
        print(f"  VERDICT: nothing failed, but {len(unrun)} BLOCKING gate(s) were "
              f"NOT RUN -- this is NOT a pass:")
        for lbl in unrun:
            print(f"           - {lbl}")
        return 1
    print(f"  VERDICT: all blocking gates passed "
          f"({failed} non-blocking issue(s))")
    return 0


def cmd_handoff(a) -> int:
    st = load(a.board)
    sid = a.stage or st["stage"]
    st.setdefault("handoffs", []).append(
        {"stage": sid, "date": today(), "note": a.note})
    save(a.board, st)
    print(f"  recorded handoff for stage {sid}: {a.note}")
    return 0


def cmd_advance(a) -> int:
    st = load(a.board)
    sid = st["stage"]
    s = BY_ID[sid]
    if s["handoff"] and not any(h["stage"] == sid for h in st.get("handoffs", [])):
        if not a.force:
            print(f"  REFUSED: stage {sid} has an unrecorded HANDOFF.\n"
                  f"    {s['handoff']}\n"
                  f"  Record it once the user has actually done it:\n"
                  f"    boardstate.py handoff --board {a.board} --note \"...\"")
            return 1
        print(f"  WARNING: crossing stage {sid}'s handoff with --force")

    if not a.skip_gates:
        print(f"\n  running stage {sid} gates before advancing\n")
        _, _, results = run_gates(a.board, sid, a.offline)
        bad = (blocking_failures(sid, results)
               + unrun_blocking(sid, results, ("SKIP",)))
        if bad and not a.force:
            print(f"\n  REFUSED: {len(bad)} blocking gate(s) failed -- "
                  f"{', '.join(bad)}\n"
                  f"  Fix them, or accept knowingly:\n"
                  f"    boardstate.py advance --board {a.board} "
                  f"--force \"<why this is acceptable>\"")
            return 1
        if bad:
            st.setdefault("accepted_failures", []).append(
                {"stage": sid, "date": today(),
                 "gates": bad, "reason": a.force})

    st["stages"][sid] = {"status": "done", "completed": today()}
    if sid == ORDER[-1]:
        save(a.board, st)
        print(f"\n  stage {sid} done -- BOARD COMPLETE.")
        print("  Nothing further is automatic: placePcbOrder / "
              "placeSmtComponentsOrder spend real money and")
        print("  need explicit per-order confirmation every time.")
        return 0
    nxt = ORDER[min(ORDER.index(sid) + 1, len(ORDER) - 1)]
    st["stage"] = nxt
    st["stages"][nxt] = {"status": "active"}
    save(a.board, st)
    print(f"\n  stage {sid} done -> now at stage {nxt}")
    show_stage(BY_ID[nxt], full=True)
    return 0


def main() -> int:
    _utf8()
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--board", required=True)
        return p

    p = common(sub.add_parser("init", help="create the state file"))
    p.add_argument("--set-stage", help="start at a stage other than A")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)

    p = common(sub.add_parser("status", help="offline: where are we"))
    p.set_defaults(fn=cmd_status)

    p = common(sub.add_parser("brief", help="full brief for a stage"))
    p.add_argument("--stage")
    p.set_defaults(fn=cmd_brief)

    p = common(sub.add_parser("gate", help="run a stage's gates"))
    p.add_argument("--stage")
    p.add_argument("--offline", action="store_true",
                   help="skip gates that need a live document")
    p.set_defaults(fn=cmd_gate)

    p = common(sub.add_parser("handoff", help="record that the user did their part"))
    p.add_argument("--stage")
    p.add_argument("--note", required=True)
    p.set_defaults(fn=cmd_handoff)

    p = common(sub.add_parser("advance", help="move to the next stage (gated)"))
    p.add_argument("--force", metavar="REASON",
                   help="cross a failing gate or handoff; the reason is recorded")
    p.add_argument("--skip-gates", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(fn=cmd_advance)

    a = ap.parse_args()
    _select_stages(a.board)
    return a.fn(a)


def _select_stages(board: str) -> None:
    """KiCad boards (a `.kicad_pcb`/`.kicad_sch` in the board dir) use the KiCad stage table:
    same ids, owners and handoffs, files-first chains and gates, no live document."""
    global STAGES, BY_ID, ORDER
    bd = board_dir(board)
    if (bd / f"{board}.kicad_pcb").exists() or (bd / f"{board}.kicad_sch").exists():
        sys.path.insert(0, str(SCRIPTS))
        from boardstate_kicad import STAGES_KICAD               # noqa: PLC0415
        STAGES = STAGES_KICAD
        BY_ID = {s["id"]: s for s in STAGES}
        ORDER = [s["id"] for s in STAGES]


if __name__ == "__main__":
    sys.exit(main())
