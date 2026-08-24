#!/usr/bin/env python3
"""servescheck.py -- is every satellite actually AT the pin it exists to serve?

`boards/<b>/pcbplan.json` already records, per satellite, which anchor PIN it
serves. That turns "these passives look randomly placed" -- a judgement -- into
a measurement: for each satellite, the distance from its LIVE pad (the one on
the served pin's net) to that pin.

WHY THIS IS NOT decappull.py OR placescore's decoupling check.

  * placescore asks "is this cap near ANY pin of its IC on that rail?" On a
    shared rail that is trivially satisfiable -- five supply pins on +3V3 are
    all "satisfied" by one cap.
  * decappull solves the assignment for DECOUPLING caps specifically.
  * this reads the assignment the PLAN already declares, and covers every
    satellite: series resistors, ferrites, TVS diodes, filter caps, pull-ups.

WHAT IT IS NOT. A large number here is not automatically a defect. Three
legitimate reasons a satellite sits far from its pin, all present on stratos2:

  1. it is a BUS member, not a satellite (the QSPI flash to the MCU);
  2. the distance is set by a group whose geometry is separately gated (the
     crystal's damping resistor);
  3. the plan's `serves` pin is not the pin the datasheet measures from (the
     buck output cap is measured from the inductor, not from VREG_FB).

So this ranks and reports; it does not gate. Read the top of the list, decide
per part, and record the ones that are structural.

Usage:
    python .claude/scripts/servescheck.py --board <b> [--from snap] [--far 2.5]
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import placescore as ps                                       # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src")
    ap.add_argument("--far", type=float, default=2.5,
                    help="mm beyond which a satellite is listed as FAR")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    snap = (json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
            if a.src else ps.read_live())
    plan = json.loads((HERE / "boards" / a.board / "pcbplan.json")
                      .read_text(encoding="utf-8"))
    comps = {c["des"]: c for c in snap["components"]}

    rows, unresolved = [], []
    for b in plan["blocks"]:
        for q in b["parts"]:
            s = q.get("serves")
            if not s:
                continue
            if q["id"] not in comps:
                continue
            host, pin = s.split(".", 1)
            if host not in comps:
                unresolved.append((q["id"], s, "host not on board"))
                continue
            tp = [p for p in comps[host]["pads"] if str(p.get("n")) == pin]
            if not tp:
                unresolved.append((q["id"], s, "pin not on host"))
                continue
            net = tp[0].get("net")
            live = [p["at_mm"] for p in comps[q["id"]]["pads"]
                    if p.get("net") == net]
            if not live:
                unresolved.append((q["id"], s, f"no pad on {net}"))
                continue
            d = min(math.dist(p, tp[0]["at_mm"]) for p in live)
            rows.append((d, q["id"], s, net, b["name"]))

    rows.sort(reverse=True)
    print(f"servescheck -- board {a.board}, {len(rows)} satellite(s) with a "
          f"declared `serves`")
    print(f"{'part':10s} {'serves':12s} {'net':13s} {'dist':>7s}  block")
    for d, des, s, net, blk in rows:
        flag = "  <-- FAR" if d > a.far else ""
        print(f"{des:10s} {s:12s} {str(net):13s} {d:7.3f}  {blk}{flag}")
    far = [r for r in rows if r[0] > a.far]
    print(f"\n  {len(far)}/{len(rows)} beyond {a.far} mm; "
          f"total excess {sum(r[0]-a.far for r in far):.2f} mm")
    if unresolved:
        print(f"\n  {len(unresolved)} unresolved `serves` reference(s):")
        for des, s, why in unresolved:
            print(f"     {des:10s} {s:12s} -- {why}")
    if a.json:
        print(json.dumps({"far": len(far), "total": len(rows),
                          "excess_mm": round(sum(r[0]-a.far for r in far), 3)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
