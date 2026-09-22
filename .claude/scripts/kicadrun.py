#!/usr/bin/env python3
"""kicadrun.py -- run any of the offline placement/routing gates or solvers against a KiCad
board, unchanged: refreshes the board's snapshot and caches from the `.kicad_pcb`, points the
scripts at them, and execs the command.

    python kicadrun.py --board <b> placescore.py
    python kicadrun.py --board <b> pcbfloor.py boards/<b>/pcbplan.json -o .tmp/floor.json
    python kicadrun.py --board <b> routability.py --from @snap
    python kicadrun.py --board <b> --no-refresh silkname.py

What it sets for the child process:
  KICAD_PCB        = boards/<b>/<b>.kicad_pcb   -> placescore.read_live() returns a kicadsnap
                                                   snapshot instead of asking the EasyEDA bridge
  AGENT_CACHE_DIR  = .claude/scripts/cache-kicad -> footprint/symbol metrics measured from the
                                                   board's own library, not the EasyEDA caches
  .tmp/all-pads.json, .tmp/live-geom.json         -> what plancheck / routecheck / gridroute read
  boards/<b>/<b>.snapshot.json                    -> for scripts that take `--from <snapshot>`;
                                                   the literal argument `@snap` expands to it
Every script that WRITES to the board still goes through its KiCad twin (`pcbplace_k`,
`coppergen_k`, ...): this wrapper only makes the readers see the KiCad board.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CACHE = HERE / "cache-kicad"


def refresh(board: str) -> Path:
    pcb = kicadlib.board_dir(board) / f"{board}.kicad_pcb"
    snap_p = pcb.with_suffix(".snapshot.json")
    r = subprocess.run([sys.executable, str(HERE / "kicadsnap.py"), str(pcb), "--all", "--snapshot", str(snap_p)],
                       capture_output=True, text=True, cwd=str(ROOT), env={**os.environ, "AGENT_CACHE_DIR": str(CACHE)})
    if r.returncode:
        sys.exit(r.stdout + r.stderr)
    return snap_p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--no-refresh", action="store_true", help="reuse the existing snapshot/caches")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="script (name or path) and its arguments")
    a = ap.parse_args()
    if not a.cmd:
        sys.exit("give a script to run, e.g. placescore.py")
    pcb = kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb"
    if not pcb.exists():
        sys.exit(f"{pcb} does not exist")
    snap_p = pcb.with_suffix(".snapshot.json")
    if not a.no_refresh or not snap_p.exists():
        snap_p = refresh(a.board)
    script = a.cmd[0]
    if not Path(script).exists() and (HERE / script).exists():
        script = str(HERE / script)
    args = [str(snap_p) if x == "@snap" else x for x in a.cmd[1:]]
    env = {**os.environ, "KICAD_PCB": str(pcb), "AGENT_CACHE_DIR": str(CACHE), "AGENT_BOARD": a.board}
    return subprocess.run([sys.executable, script, *args], cwd=str(ROOT), env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
