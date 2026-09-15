#!/usr/bin/env python3
"""stageblocks_k.py -- compose every placement block as a rigid group and lay them OUTSIDE the
board, in a gallery E of the outline, on a lab copy. Step 2 of the reference-first placement:

    python stageblocks_k.py --board stratos2-comms-kicad          # lab copy, gallery, render
    python stageblocks_k.py --board stratos2-comms-kicad --apply  # the board itself

What it does, in order: a lab copy of the board (`boards/_lab-<b>/`), the pipeline's rip-up of
its own earlier placement (human locks kept), `pcbcompose --stage --templates` (each block from
its measured template where one exists -- `block-templates.json` `matched`, the fabricated
avionics board -- else from the rule solver; super-blocks at their `neighbours` offsets, measured
off Raspberry Pi's RP2350 minimal design), `pcbplace_k --apply`, a note to the live panel, a
render. Nothing is placed ON the board: the user judges the blocks first, then the next step
decides where each goes. Sources for every block: `boards/<b>/block-references.md`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("AGENT_CACHE_DIR", str(HERE / "cache-kicad"))
import autolayout_k as al  # noqa: E402  -- copy_board, sh, say
import livehub  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true", help="stage on the board itself, not a lab copy")
    ap.add_argument("--no-templates", action="store_true", help="rule solver only, ignore block-templates.json slots")
    a = ap.parse_args()
    src = a.board
    board = src if a.apply else f"_lab-{src}"
    if not a.apply:
        al.copy_board(src, board)
        print(f"working on a lab copy: boards/{board}")
    S = str(HERE)
    livehub.note(board, "staging: composing every block as a rigid group beside the board", stage="stage", refresh=False)
    al.say(board, "1  rip-up (pipeline locks removed, human locks kept)")
    al.sh([f"{S}/ripup_k.py", "--board", board, "--zones", "--auto-locked", "--apply"], quiet=True)
    al.say(board, "2  pcblayout (satellites at their served pins)")
    al.sh([f"{S}/kicadrun.py", "--board", board, "kicadboard.py", "--board", board], ok=(0, 1, 2), quiet=True)
    al.sh([f"{S}/kicadrun.py", "--board", board, "pcblayout.py", f"boards/{board}/pcbplan.json", "--from", "@snap",
           "-o", f".tmp/{board}-layout.place.json"], ok=(0, 1), quiet=True)
    al.sh([f"{S}/pcbplace_k.py", "--board", board, f".tmp/{board}-layout.place.json", "--apply"], "re-read OK", quiet=True)
    al.say(board, "3  pcbcompose --stage (blocks as rigid groups in a gallery E of the outline)")
    comp_p = ROOT / ".tmp" / f"{board}-stage.place.json"
    if comp_p.exists():
        comp_p.unlink()
    out = al.sh([f"{S}/kicadrun.py", "--board", board, "pcbcompose.py", f"boards/{board}/pcbplan.json", "--from", "@snap",
                 "--stage", "--floorplan", ".tmp/no-floorplan.json", "-o", str(comp_p)] + ([] if a.no_templates else ["--templates"]),
                ok=(0, 1))
    for l in out.splitlines():
        if "staged" in l or "template" in l.lower() or "OVERLAP" in l or "WARNING" in l:
            print("     " + l.strip()[:150])
    if not comp_p.exists():
        print(out[-1500:])
        print("pcbcompose refused; nothing staged")
        return 1
    al.sh([f"{S}/pcbplace_k.py", "--board", board, str(comp_p), "--apply"], "re-read OK", quiet=True)
    # THE STANDARD STEP AFTER ANY PLACEMENT WRITE: every courtyard checked, the movable part of
    # each overlapping pair moved to the nearest legal spot near its pin, the rest flagged.
    al.say(board, "3a tidy pass (rows aligned, runs pitched)")
    td = al.sh([f"{S}/tidyrows_k.py", "--board", board, "--apply"], ok=(0, 1), quiet=True)
    for l in td.splitlines():
        if l.startswith("tidyrows"):
            print("     " + l.strip()[:150])
    al.say(board, "3b overlap pass (courtyards; move what can move, flag what cannot)")
    ov = al.sh([f"{S}/overlapfix_k.py", "--board", board, "--apply"], ok=tuple(range(0, 50)), quiet=True)
    for l in ov.splitlines():
        if l.startswith("overlapfix") or l.strip().startswith(("moved", "FLAG")):
            print("     " + l.strip()[:150])
    al.say(board, "4  blocks staged; rendering")
    png = ROOT / ".tmp" / f"{board}-stage.png"
    al.sh([f"{S}/boardview_k.py", "--board", board, "--ratsnest", "--fit", "near", "--size", "2400", "-o", str(png)], quiet=True)
    livehub.note(board, "blocks staged beside the board: judge each group, then decide where it goes", stage="stage")
    print(f"render: {png}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
