#!/usr/bin/env python3
"""replicaparity_k.py -- is a generated KiCad schematic the same CIRCUIT as the board that was
actually FABRICATED?

    python replicaparity_k.py --board stratos2-avionics-kicad

A board rebuilt from `plan.json` is only usable as a reference for the flight article if the two
agree, and "I generated it from the same plan" is not evidence -- the plan is the thing that could
be wrong. The fabricated article is the live EasyEDA board, imported 1:1 as
`<board>-easyeda-replica.kicad_pcb`; this compares the sheet's netlist against that board's pad
nets, sharing no code with either generator.

Net NAMES are not compared -- the two tools name nets differently and always will. What must match
is the PARTITION: which pins share a net. Three results, because they mean different things:

  * a net whose pin set differs  -> the schematic does not describe the fabricated board
  * a pin only the schematic has -> added after fabrication
  * a pin only the replica has   -> on the board and missing from the schematic

Exit 0 when the partition is identical, 1 otherwise.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd          # noqa: E402
import kicadcli                # noqa: E402
import kicadlib                # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def compare(sch_path: Path, rep_path: Path) -> int:
    nl = kicadcli.KicadCli().netlist(str(sch_path))
    sch = {n.lstrip("/"): frozenset(p) for n, p in nl.items() if not n.startswith("unconnected-")}

    rep: dict = {}
    root = kd.parse(rep_path.read_text(encoding="utf-8"))
    for fp in kd.all_(root, "footprint"):
        ref = kd.prop(fp, "Reference")
        for pad in kd.all_(fp, "pad"):
            n = kd.first(pad, "net")
            if n is None or len(n) < 2:
                continue
            name = str(n[-1]).lstrip("/")
            if name:
                rep.setdefault(name, set()).add(f"{ref}.{pad[1]}")
    rep = {k: frozenset(v) for k, v in rep.items() if len(v) > 1}

    sch_pins = {p for v in sch.values() for p in v}
    rep_pins = {p for v in rep.values() for p in v}
    only_sch = sorted(sch_pins - rep_pins)
    only_rep = sorted(rep_pins - sch_pins)
    common = sch_pins & rep_pins

    def partition(d):
        return {frozenset(v & common) for v in d.values() if len(v & common) > 1}

    ps, pr = partition(sch), partition(rep)
    print(f"pins compared (present on both sides): {len(common)}")
    print(f"nets whose pin set is IDENTICAL:       {len(ps & pr)}")
    print(f"  groupings only the schematic has:    {len(ps - pr)}")
    print(f"  groupings only the replica has:      {len(pr - ps)}")
    name_of = {frozenset(v & common): k for k, v in sch.items()}
    for g in sorted(ps - pr, key=lambda s: -len(s))[:8]:
        mates = [k for k, v in rep.items() if v & g]
        print(f"   sch net {name_of.get(g, '?'):<18} {sorted(g)[:6]} -> replica calls them {mates[:3]}")
    if only_sch:
        print(f"pins only in the schematic ({len(only_sch)}): {only_sch[:12]}")
    if only_rep:
        print(f"pins only in the replica   ({len(only_rep)}): {only_rep[:12]}")
    bad = len(ps - pr) + len(pr - ps) + len(only_sch) + len(only_rep)
    print("VERDICT: the schematic describes the fabricated board" if not bad else
          f"VERDICT: {bad} difference(s) -- the schematic does NOT describe the fabricated board")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    a = ap.parse_args()
    d = kicadlib.board_dir(a.board)
    sch = d / f"{a.board}.kicad_sch"
    rep = d / f"{a.board}-easyeda-replica.kicad_pcb"
    if not rep.exists():
        sys.exit(f"no fabricated replica to compare against at {rep}")
    return compare(sch, rep)


if __name__ == "__main__":
    sys.exit(main())
