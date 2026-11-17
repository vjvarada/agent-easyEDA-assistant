#!/usr/bin/env python3
"""boardstate_kicad.py -- the KiCad stage table for `boardstate.py`: same eight stages, same
owners and handoffs (the co-pilot contract is EDA-agnostic), KiCad chains and gates. Selected
automatically when `boards/<b>/<b>.kicad_pcb` or `.kicad_sch` exists. Every gate is a real
command with its verified argument form; none needs a live app (`doc` is None throughout --
`kicadrun` feeds the offline gates from the file, `kicad-cli` judges).
"""
from __future__ import annotations

STAGES_KICAD = [
    {
        "id": "A", "name": "Schematic v1 (KiCad)", "owner": "agent",
        "summary": "Block-level plan with NO coordinates; schlayout solves geometry against the "
                   "KiCad symbol metrics; schgen_k writes the sheet and proves netlist == plan + ERC 0.",
        "chain": "kicadlib fetch/metrics/tables -> AGENT_CACHE_DIR=cache-kicad schlayout -> schgen_k -> (ERC, netlist)",
        "traps": [
            "A T needs an explicit junction and collinear overlap does NOT merge (opposite of EasyEDA); "
            "schgen_k draws junctions itself -- never hand-patch wires without one.",
            "schgen_k WIPES the sheet: it refuses over un-absorbed human edits (schsync_k changes) "
            "unless --force. Absorb first: schlayout --absorb boards/<b>/live.json.",
            "Symbol ids are STABLE uuid5 of board/ref -- keep it that way or every board link breaks.",
            "Only ROUTINE pin names (NC/DNC/RSVD) get an automatic no_connect; every other open pin is "
            "an ERC finding a human clears with a datasheet quote.",
        ],
        "gates": [
            {"label": "IR/plan validity + solver regression",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "schcheck.py"], "doc": None, "blocking": True},
            {"label": "interface support-circuit completeness",
             "cmd": ["python", "{S}/circuitcheck.py", "--board", "{board}"], "doc": None, "blocking": True},
            {"label": "sheet in sync with what we wrote (no un-absorbed edits)",
             "cmd": ["python", "{S}/schsync_k.py", "--board", "{board}", "changes"], "doc": None, "blocking": True},
            {"label": "ERC 0 errors (kicad-cli)",
             "cmd": ["python", "{S}/kicadcli.py", "erc", "{boarddir}/{board}.kicad_sch"], "doc": None, "blocking": True},
            {"label": "library parts validated (pins vs pads, courtyard, 3D)",
             "cmd": ["python", "{S}/fpvalidate_k.py", "--board", "{board}"], "doc": None, "blocking": True},
        ],
        "handoff": None,
    },
    {
        "id": "B", "name": "Placement (KiCad)", "owner": "both",
        "summary": "REFERENCE-FIRST (user's method, 2026-09-15; pcb-placement-pipeline.md 8.6): GATHER each "
                   "block's references, STAGE every block as a rigid group OUTSIDE the board and have the user "
                   "judge the gallery, only THEN place; an overlap pass after every write; hand to the user and "
                   "read their pass back as RULES.",
        "chain": "pcbgen_k -> outlinegen_k -> pcbplan_k --write -> USER places + LOCKS the fixed parts -> "
                 "1 GATHER: boards/<b>/block-references.md + block-templates.json (vendor figure read by eye, "
                 "a real board measured) -> 2 STAGE: stageblocks_k (pcbcompose --stage --templates on a lab copy, "
                 "overlapfix_k, render --blocks; USER judges the gallery) -> 3a ANCHORED: anchorplace_k (the blocks on the "
                 "USER's fixed parts composed round them from the human reference; nothing else moves in) -> 3b-i MASTER: masterblock_k "
                 "--group <g> (one schematic group composed OUTSIDE the board, two-level, corridor + exit channels reserved) -> "
                 "3b-i ESCAPE REVIEW: dsrules --snapshot (datasheet) + fanout_k --via --staged --detail <REF> (can a wire "
                 "LEAVE the part) against a BARE-part control; USER judges the crop -> 3b-ii the rest, block by block as the user directs: floorplan.json + placeloop_k (bounded, scorecard per iteration) or by hand; autolayout_k --place-only --apply "
                 "(ripup -> pcblayout -> pcbcompose -> pcbplace_k -> overlapfix_k -> placescore/routability/"
                 "placereview) -> USER -> learnplace",
        "traps": [
            "GATHER before STAGE before PLACE. Two floorplan loops scored better each time and looked wrong; "
            "a block composed from its datasheet figure and a fabricated board is right by construction. "
            "Judge each staged group by EYE (the hub, --blocks frames) AND by measurement (part_box on a "
            "FRESH snapshot: pcbplace_k writes the board, not the snapshot).",
            "After EVERY write that moves parts: tidyrows_k (nearly-aligned two-terminal parts onto one line, a "
            "nearly-even run onto one pitch -- the user reads a 0.3 mm misalignment at a glance), THEN overlapfix_k.",
            "After EVERY write that moves parts run overlapfix_k: it moves what can move and FLAGS only what "
            "cannot (locked x locked, no legal spot). Never report a scorecard without it; the composer "
            "skipped locked x locked tile pairs in silence for a day.",
            "A gate that insets to the board OUTLINE says nothing about a block STAGED outside it: "
            "fanout_k read '0 of 51 pins fanned out' and viaspace 'inf' for every part on the comms "
            "gallery, both facts about where the block was parked. Use fanout_k --staged, and read the "
            "escape against a BARE-part control (every other footprint removed) before blaming the "
            "ring: 29 of 51 pins reaching another layer sounds bad until the bare chip measures 34.",
            "kicadsnap --cache REPLACES the shared footprint cache: after snapshotting a REFERENCE board, "
            "refresh the target board's cache before composing (else '0 tiles').",
            "Decide net-class WIDTHS BEFORE placing (netrules_k), then gate with routability.",
            "pcbplace_k REBUILDS a moved footprint from its library file -- hand-moved reference text "
            "returns to the library default; silkname_k re-places it anyway.",
            "Rip up copper BEFORE re-placing (ripup_k): a floorplan pass over routed copper left 556 "
            "clearance errors on n600.",
            "KiCad's own courtyard DRC uses the footprint's F.CrtYd polygon; placescore uses copper+body "
            "+ IPC margin. When they disagree, KiCad is the authority.",
            "A locked footprint is a human decision: pcbplace_k skips it even when a plan asks.",
        ],
        "gates": [
            {"label": "hard gates / cost ranks / domain intent",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "placescore.py"], "doc": None, "blocking": True},
            {"label": "width-aware routability (cut line + escape)",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "routability.py", "--board", "{board}"],
             "doc": None, "blocking": False},
            {"label": "via space / channel demand",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "viaspace.py", "--board", "{board}"],
             "doc": None, "blocking": False},
            {"label": "satellites at the pin they serve",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "servescheck.py", "--board", "{board}"],
             "doc": None, "blocking": False},
            {"label": "courtyard overlaps: none left that could have moved (overlapfix_k report; exit = flags)",
             "cmd": ["python", "{S}/overlapfix_k.py", "--board", "{board}"], "doc": None, "blocking": False},
            {"label": "placement follows the DESIGN (satellite distance, cohesion, edge hints, adjacency)",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "placereview.py", "--board", "{board}"],
             "doc": None, "blocking": False},
            {"label": "KiCad DRC: courtyards, edge clearance (unconnected expected)",
             "cmd": ["python", "{S}/kicadcli.py", "drc", "{boarddir}/{board}.kicad_pcb"], "doc": None, "blocking": False},
        ],
        "handoff": "USER fine-tunes the placement in pcbnew and LOCKS what they decide (a locked "
                   "footprint is never moved by any tool). Then learnplace on the before/after "
                   "snapshots and absorb the result as a rule -- never re-solve over it.",
    },
    {
        "id": "C", "name": "Feedback -- placement changes the schematic (KiCad)", "owner": "both",
        "summary": "Once parts are down a pin assignment is measurable. Propose moves priced in mm; "
                   "apply them in plan.json, regenerate the sheet, and sync the board WITHOUT re-placing.",
        "chain": "kicadrun pinswap (propose) -> edit plan.json -> schlayout -> schgen_k -> pcbupdate_k --apply -> ripup_k --nets <changed>",
        "traps": [
            "pcbupdate_k relinks paths and rewrites pad nets in place -- placement and locks survive. "
            "Copper on a changed net stays and DRC shouts; rip it up with ripup_k --nets.",
            "MEASURE BEFORE COMMITTING: a full remap that buys < 10 % is not worth a regenerate.",
        ],
        "gates": [
            {"label": "sheet in sync",
             "cmd": ["python", "{S}/schsync_k.py", "--board", "{board}", "changes"], "doc": None, "blocking": True},
            {"label": "board matches sheet (parity)",
             "cmd": ["python", "{S}/pcbupdate_k.py", "--board", "{board}"], "doc": None, "blocking": True},
            {"label": "interfaces still complete",
             "cmd": ["python", "{S}/circuitcheck.py", "--board", "{board}"], "doc": None, "blocking": True},
        ],
        "handoff": "USER approves each proposed pin move.",
    },
    {
        "id": "D", "name": "Widths and rules (KiCad)", "owner": "agent",
        "summary": "netclasses.json -> project net classes + .kicad_dru width triples. Freerouting, "
                   "KiCad's finisher and DRC read ONE set of numbers.",
        "chain": "netclasses.json -> netrules_k --apply -> netrules_k --verify",
        "traps": [
            "A class clearance in the project binds PADS too; netrules_k keeps the class at the board "
            "minimum and writes wider routing clearances as track/via/zone rules (E9).",
            "kicad-cli drops a broken .kicad_dru SILENTLY -- --verify proves it parses with a sentinel.",
            "Tier min_mm must be >= the board floor and >= what Freerouting necks to at a pad.",
        ],
        "gates": [
            {"label": "project classes + rules file parse and bind",
             "cmd": ["python", "{S}/netrules_k.py", "--board", "{board}", "--verify"], "doc": None, "blocking": True},
        ],
        "handoff": None,
    },
    {
        "id": "E", "name": "Routing -- densest component first (KiCad)", "owner": "both",
        "summary": "AUTOMATIC by default: autolayout_k --route-only pours the power/thermal polygons "
                   "(powerpoly_k) + plane pours, routes class by class widest first (the first class "
                   "LOCKED), Freeroutes polygon nets the fill missed, gridroutes trapped pins, stitches, "
                   "scores and writes route-feedback.json. The human takes only what is left.",
        "chain": "kicadrun routeorder.py --write (the ladder, most critical first; USER DIRECTIVE 2026-09-18) -> autolayout_k --route-only --apply  (= powerpoly_k -> coppergen_k --gnd-pours -> freeroute_k --ignore <others> --import [--lock] per class IN LADDER ORDER -> gridroute -> stitchvias_k -> silkname_k -> drc); leftovers: tracegen_k plan --lock / kicadroute --classes ... --apply",
        "traps": [
            "Pour-only nets (a 15 A rail) are EXCLUDED from the router (--ignore-classes) and become "
            "copper in stage F; routing them at 3 mm through 0805s is how a seed run failed.",
            "kicadroute is GUI-bound (E8): no other pcbnew may be open; it proves nothing but copper "
            "changed, or restores the file.",
            "Existing copper is exported as protected wiring, so a second pass never routes through "
            "the first; a placement change must be preceded by ripup_k.",
            "Judge Freerouting by completion and KiCad DRC, never its own violation count.",
        ],
        "gates": [
            {"label": "KiCad DRC: no clearance/width errors (unconnected reported)",
             "cmd": ["python", "{S}/kicadcli.py", "drc", "{boarddir}/{board}.kicad_pcb"], "doc": None, "blocking": True},
            {"label": "oscillator routable on one layer",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "xtalcheck.py", "@snap"], "doc": None, "blocking": False},
        ],
        "handoff": "USER hand-routes the critical nets in pcbnew and LOCKS them (tracegen_k --lock for "
                   "scripted ones), then approves the finisher pass.",
    },
    {
        "id": "F", "name": "Copper (KiCad)", "owner": "agent",
        "summary": "Zones every layer -> headless refill -> stitching vias -> orphan-island audit.",
        "chain": "coppergen_k --gnd-pours --apply --refill (+ plan JSON for spreaders) -> stitchvias_k --apply -> audit",
        "traps": [
            "Gerber export does NOT fill zones: only drc --refill-zones --save-board does (E6). "
            "mfgexport_k refills before its gate, coppergen_k --refill after writing.",
            "KiCad zone priority: HIGHER wins -- a spreader may be a pour here, unlike EasyEDA.",
            "Stitch AFTER the final route or the copper the vias were placed against moves.",
        ],
        "gates": [
            {"label": "toolchain + board health (zones, libs, sync, parity)",
             "cmd": ["python", "{S}/kicadcheck.py", "--board", "{board}", "--quiet"], "doc": None, "blocking": False},
            {"label": "orphan-island audit",
             "cmd": ["python", "{S}/stitchvias_k.py", "--board", "{board}", "--audit-only"], "doc": None, "blocking": False},
            {"label": "KiCad DRC after copper",
             "cmd": ["python", "{S}/kicadcli.py", "drc", "{boarddir}/{board}.kicad_pcb"], "doc": None, "blocking": True},
        ],
        "handoff": None,
    },
    {
        "id": "G", "name": "Pre-fabrication review (KiCad)", "owner": "both",
        "summary": "A board is not finished when DRC is clean. Run every gate and report each finding "
                   "with severity AND whether it blocks fab; work the MANUAL lists.",
        "chain": "every schematic + PCB gate, then the reviewer's sweep (knowledge/schematic-functional-review.md)",
        "traps": [
            "A GREEN EXIT ON A GATE THAT PRINTS A TO-DO LIST IS NOT A PASS -- circuitcheck's MANUAL rows are the work list.",
            "Read the failures before believing them: courtyard margin is a density class, not a fab limit.",
            "CPL rotations are UNVERIFIED until the E7 JLCPCB test order; mfgexport_k says so in its manifest.",
            "A rail's NAME is not its voltage; enumerate every power source mode.",
            "'Will it work first time?' = an adversarial review of the RELEASED files in five parallel "
            "areas, every finding re-verified before acting; answering a reviewer = say exactly what is "
            "established (knowledge/design-review-and-response.md).",
        ],
        "gates": [
            {"label": "schematic: solver regression", "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "schcheck.py"], "doc": None, "blocking": True},
            {"label": "schematic: interface completeness", "cmd": ["python", "{S}/circuitcheck.py", "--board", "{board}"], "doc": None, "blocking": True},
            {"label": "schematic: in sync + ERC", "cmd": ["python", "{S}/kicadcli.py", "erc", "{boarddir}/{board}.kicad_sch"], "doc": None, "blocking": True},
            {"label": "libraries validated", "cmd": ["python", "{S}/fpvalidate_k.py", "--board", "{board}"], "doc": None, "blocking": True},
            {"label": "BOM: stock / Basic-Extended / mirror age", "cmd": ["python", "{S}/bomcheck_k.py", "--board", "{board}"], "doc": None, "blocking": False},
            {"label": "PCB: placement gates", "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "placescore.py"], "doc": None, "blocking": False},
            {"label": "PCB: per-part datasheet layout rules",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "dsrules.py", "--board", "{board}", "--snapshot", "@snap"],
             "doc": None, "blocking": False},
            {"label": "PCB: declared matched sets still matched",
             "cmd": ["python", "{S}/kicadrun.py", "--board", "{board}", "--no-refresh", "groupcheck.py", "--board", "{board}"], "doc": None, "blocking": False},
            {"label": "PCB: rules vs declaration", "cmd": ["python", "{S}/netrules_k.py", "--board", "{board}", "--verify"], "doc": None, "blocking": False},
            {"label": "PCB: parity + DRC 0 errors", "cmd": ["python", "{S}/pcbupdate_k.py", "--board", "{board}"], "doc": None, "blocking": True},
            {"label": "PCB: DRC", "cmd": ["python", "{S}/kicadcli.py", "drc", "{boarddir}/{board}.kicad_pcb"], "doc": None, "blocking": True},
        ],
        "handoff": "USER accepts or defers every open finding. Nothing ships with an unreviewed FAIL.",
    },
    {
        "id": "H", "name": "Silkscreen, then ship (KiCad)", "owner": "both",
        "summary": "Designators by silkname_k, connector legends by hand, then the DRC-gated export.",
        "chain": "silkname_k --apply -> legends (gr_text on F.SilkS, by hand) -> mfgexport_k",
        "traps": [
            "Re-run silkname_k after ANY re-place; verify with a kicad-cli render, not by trusting the solver.",
            "mfgexport_k refuses on DRC errors/unconnected/parity unless --force; the CPL rotation is "
            "unverified until the E7 test order.",
            "The release, the order and the review answer are tool-independent: an immutable release "
            "folder + README (fabrelease manifest/compare/check/supersede, gbrdiff, fabdfm), "
            "mslcheck for the bake remark, ORDER-SPEC.md, and the JLC form's five wrong defaults "
            "(stackup, impedance, via covering, min via, confirm production file). "
            "knowledge/fab-release-and-order.md.",
            "Ordering spends real money: explicit per-order confirmation, always.",
        ],
        "gates": [
            {"label": "manufacturing export dry run (DRC gate + files)",
             "cmd": ["python", "{S}/mfgexport_k.py", "--board", "{board}", "--out", ".tmp/mfg-gate-{board}", "--no-archive"],
             "doc": None, "blocking": True},
        ],
        "handoff": "USER places the connector legends, approves the final artwork, then confirms the order explicitly.",
    },
]
