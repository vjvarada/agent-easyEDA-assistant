#!/usr/bin/env python3
"""masterblock_k.py -- step 3b-i of the reference-first placement: ONE master block (a schematic
group such as `mcu`) composed OUTSIDE the board from its sub-blocks, the parts interleaving as the
reference boards have them, with the fan-out corridor and the exit channels reserved -- for the
user to judge before anything moves onto the board.

    python masterblock_k.py --board stratos2-comms-kicad --group mcu            # lab copy (the gallery)
    python masterblock_k.py --board stratos2-comms-kicad --group mcu --at 320,140

Two levels, as the schematic has them (USER DIRECTIVE 2026-09-13: the RP2350 and its support
blocks are ONE circuit): the master is the group; inside it every sub-block's anchor takes its
`anchor_slot` (block-templates.json, measured off the reference board relative to the core) and
its satellites take their slots or the standoff rule, so a sub-block's parts can sit between the
core's ring and another sub-block (the 1V1 caps between chip and inductor, the load caps between
ring and crystal). `anchorplace_k` does the geometry; this driver picks the core, the origin in
the gallery, the blocks, and reports what the engine reserved:

  corridor   the fan-out ring: every side's satellite field pushed outward until the innermost
             copper is >= the fan-out's own need (fanout_k: alternate stub + tip + via + clearance)
  channels   per side, the pins whose nets LEAVE the master, their span, and a band n x (trace +
             clearance) wide from the core outward that no sub-block part may occupy; a part that
             serves a pin inside the span (the crystal on XIN/XOUT) is exempt and reported

Nothing is placed ON the board. Outputs: the crop with sub-block frames and the reserved bands,
`.tmp/<lab>-anchor.report.json`, a note on the live hub.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("AGENT_CACHE_DIR", str(HERE / "cache-kicad"))
import pcbcompose as pc  # noqa: E402
import kicadlib  # noqa: E402
import livehub  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--group", required=True, help="schematic group name (plan.json `groups`, pcbplan `group`)")
    ap.add_argument("--core", help="the block the others compose round (default: the group's fine-pitch anchor, else its first block)")
    ap.add_argument("--at", help="x,y of the core anchor in the gallery (default: clear of everything, E of the gallery)")
    ap.add_argument("--apply", action="store_true", help="work on the board itself (still outside its outline)")
    a = ap.parse_args()
    src = a.board
    board = src if a.apply else f"_lab-{src}"
    bd = kicadlib.board_dir(board)
    if not (bd / f"{board}.kicad_pcb").exists():
        sys.exit(f"no boards/{board}: run stageblocks_k first")
    subprocess.run([sys.executable, str(HERE / "kicadrun.py"), "--board", board, "kicadboard.py", "--board", board],
                   capture_output=True, cwd=str(ROOT), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    snap = json.loads((bd / f"{board}.snapshot.json").read_text(encoding="utf-8"))
    cache = json.loads(pc.CACHE.read_text(encoding="utf-8"))["footprints"]
    comps = {c["des"]: c for c in snap["components"] if cache.get(c["footprint"])}
    plan = json.loads((kicadlib.board_dir(src) / "pcbplan.json").read_text(encoding="utf-8"))
    tp = kicadlib.board_dir(src) / "block-templates.json"
    templates = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {}
    matched = templates.get("matched") or {}

    members = [b for b in plan["blocks"] if b.get("group") == a.group]
    if not members:
        sys.exit(f"group {a.group}: no pcbplan block carries it")
    free = [b for b in members if not comps.get(b["anchor"], {}).get("lock")]
    locked = [b["name"] for b in members if b["name"] not in {f["name"] for f in free}]
    core = None
    if a.core:
        core = next((b for b in free if b["name"] == a.core), None)
    if core is None:
        core = next((b for b in free if pc.is_fine(cache[comps[b["anchor"]]["footprint"]])), free[0])
    subs = [b for b in free if b is not core]
    no_slot = [b["name"] for b in subs if not matched.get(b["name"], {}).get("anchor_slot")]
    if no_slot:
        print(f"  note: {', '.join(no_slot)} have no `anchor_slot` in block-templates.json; anchorplace composes "
              f"them only if their anchor is pinned or locked -- they are left where they are")
    subs = [b for b in subs if b["name"] not in no_slot]

    segs = snap.get("outline_segments_mm") or []
    xs = [v for s in segs for v in (s[0], s[2])]; ys = [v for s in segs for v in (s[1], s[3])]
    outline = (min(xs), min(ys), max(xs), max(ys))
    if a.at:
        ox, oy = (float(v) for v in a.at.split(","))
    else:
        # E of everything already staged, level with the board's centre: the master is judged alone
        far = outline[2]
        own = {b["anchor"] for b in members} | {q["id"] for b in members for q in b["parts"]}
        for bn, mt in matched.items():
            own |= {d for d, sl in (mt.get("placed") or {}).items() if sl.get("rel") in {b["anchor"] for b in members}}
        for d, c in comps.items():
            if d in own:
                continue          # the master's own parts must not push its origin further out on a rerun
            bx = pc.part_box(cache[c["footprint"]], c["at_mm"], c["rot"], c["layer"])
            if bx[0] > outline[2]:
                far = max(far, bx[2])
        ox, oy = round(far + 30.0, 1), round((outline[1] + outline[3]) / 2, 1)
    names = [core["name"]] + [b["name"] for b in subs]
    # a block elsewhere whose slot is relative to the core (the USB series pair at the MCU's USB
    # pins) is re-run too, so those parts follow the core
    for bn, mt in matched.items():
        if bn in names or bn not in {b["name"] for b in plan["blocks"]}:
            continue
        if any(sl.get("rel") == core["anchor"] for sl in (mt.get("placed") or {}).values()):
            names.append(bn)
    print(f"master {a.group}: core {core['name']} ({core['anchor']}) at ({ox}, {oy}) in the gallery; "
          f"sub-blocks {', '.join(b['name'] for b in subs)}" + (f"; locked on the board, untouched: {', '.join(locked)}" if locked else ""))
    livehub.note(board, f"master block {a.group}: composing {len(names)} blocks round {core['anchor']} in the gallery", stage="master", refresh=False)
    cmd = [sys.executable, str(HERE / "anchorplace_k.py"), "--board", src, "--at", f"{core['name']}={ox},{oy},0",
           "--blocks", ",".join(names), "--master", a.group] + (["--apply"] if a.apply else [])
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    print((r.stdout or "") + (r.stderr or ""))
    rep_p = ROOT / ".tmp" / f"{board}-anchor.report.json"
    if rep_p.exists():
        rep = json.loads(rep_p.read_text(encoding="utf-8"))
        print(f"report: {rep_p}")
        if rep.get("crop"):
            print(f"crop:   {rep['crop']}")
    livehub.note(board, f"master block {a.group} composed in the gallery: judge the crop (corridor + exit channels drawn)", stage="master")
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
