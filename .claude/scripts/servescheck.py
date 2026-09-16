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

BANK STANDOFF (added 2026-08-24, read off a human placement).

A per-part distance is only half the rule. Where several satellites serve
DIFFERENT pins of the SAME host and are laid out as a bank -- sharing an x or
a y -- the thing that makes them routable is not that each is close, it is
that each is close by the SAME amount. The user's SD series resistors:

    R_SDCS -> J2.2   1.760 mm      all rot 180, all on x = -20.45
    R_SDD1 -> J2.8   1.759 mm      spacing NOT uniform (2.03/3.05/9.58 y)
    R_SDD2 -> J2.1   1.763 mm      -- it tracks J2's pin pitch, not a bank pitch

Identical to 4 um, so all three legs are the same straight hop. Mine had the
same three parts at 2.14 / 2.46 / 2.69: a tidy-looking column, three different
skewed traces.

The failure is structural, not a bad weight. pcblayout minimises a per-part
cost that includes distance-to-served-pin, and a cost minimised independently
per part lands each part at ITS OWN minimum -- which is a different number for
each one. "Equal offset" is a CONSTRAINT; no weighting of a per-part minimiser
produces a constant. So this reports the spread, and the fix belongs in the
solver (rowlay.py's declarative bank) rather than in a nudge.

Usage:
    python .claude/scripts/servescheck.py --board <b> [--from snap] [--far 2.5]
                                          [--bank-tol 0.15]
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


PLANE_NETS = {"GND", "AGND", "PGND", "DGND"}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src")
    ap.add_argument("--far", type=float, default=2.5,
                    help="mm beyond which a satellite is listed as FAR")
    ap.add_argument("--bank-tol", type=float, default=0.15,
                    help="mm of standoff spread a bank may have and still "
                         "count as a constant")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    snap = (json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
            if a.src else ps.read_live())
    plan = json.loads((HERE / "boards" / a.board / "pcbplan.json")
                      .read_text(encoding="utf-8"))
    comps = {c["des"]: c for c in snap["components"]}

    rows, unresolved, banks = [], [], {}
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
            # A `serves` on a plane-net pin (GND, a rail) passes ANYTHING: the
            # satellite's own GND pad is 2 mm from any GND pin near it. On
            # 2026-09-16 C37/R18 (the reset RC) "served" J1.3/J1.4 (GND) at
            # 2.3-2.8 mm while sitting 30 mm from Q3.1, the pin they exist for.
            # A plane-net target is a plan defect, not a measurement.
            if net in PLANE_NETS:
                unresolved.append((q["id"], s, f"serves a PLANE-NET pin ({net}) -- "
                                   "point `serves` at the signal/supply pin the part exists for"))
                continue
            live = [p["at_mm"] for p in comps[q["id"]]["pads"]
                    if p.get("net") == net]
            if not live:
                unresolved.append((q["id"], s, f"no pad on {net}"))
                continue
            d = min(math.dist(p, tp[0]["at_mm"]) for p in live)
            rows.append((d, q["id"], s, net, b["name"]))
            # Bank membership is for IN-LINE elements only: a series R/L/FB
            # sitting between a host pin and the rest of the net. A part with
            # a GND pad is a decoupler or a pull-down, and its rule is the
            # opposite one -- get each cap as close as possible to ITS OWN
            # pin (decappull.py solves that assignment). Equalising a decap
            # bank would actively hurt; without this filter the check fired
            # on U2/U3/U4's decap columns, all of them correct.
            sat_nets = {p.get("net") for p in comps[q["id"]]["pads"]}
            # ...and only where the element actually sits AT the pin row it
            # would be tracking. R_USBP/R_USBN serve U13 but were moved to
            # the MCU end of the net, 13.5 mm away, deliberately -- their
            # geometry is a matched-pair question (groupcheck.py), and
            # "equalise the standoff to U13" is meaningless there.
            if ("GND" not in sat_nets and len(comps[q["id"]]["pads"]) == 2
                    and d <= a.far):
                banks.setdefault(host, []).append(
                    (q["id"], pin, d, comps[q["id"]]["at_mm"],
                     comps[q["id"]].get("rot", 0)))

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

    # ---- BANK STANDOFF ---------------------------------------------------
    # Satellites serving DIFFERENT pins of the same host, laid out on a
    # shared line, should sit at the SAME standoff -- then every leg is the
    # same straight hop and the bank inherits the pin row's pitch.
    print("\n" + "=" * 62)
    print("BANK STANDOFF -- in-line series elements of one host, on a line")
    print("  (no-GND two-terminal parts only; decaps answer to decappull.py)")
    print("=" * 62)
    ragged = 0
    for host, members in sorted(banks.items()):
        if len(members) < 2:
            continue
        # The rule needs a PIN ROW to track. Where the host is itself a
        # two-terminal passive, its "different pins" are the two ends of a
        # series chain and an equal standoff to each is meaningless -- that
        # fired on L_B2, R_FA, R_FB and C_DCB, all of them correct work.
        if len(comps.get(host, {}).get("pads", [])) < 4:
            continue
        for axis, ai in (("x", 0), ("y", 1)):
            groups = {}
            for des, pin, d, at, rot in members:
                groups.setdefault(round(at[ai] / max(a.bank_tol, 1e-6)),
                                  []).append((des, pin, d, at, rot))
            for _k, g in sorted(groups.items()):
                if len(g) < 2:
                    continue
                ds = [x[2] for x in g]
                spread = max(ds) - min(ds)
                coord = sum(x[3][ai] for x in g) / len(g)
                rots = {x[4] % 360 for x in g}
                tag = ("CONSTANT" if spread <= a.bank_tol else "ragged")
                if spread > a.bank_tol:
                    ragged += 1
                print(f"  {host:6s} {len(g)} part(s) on {axis}={coord:7.2f}  "
                      f"standoff {min(ds):.3f}..{max(ds):.3f} mm  "
                      f"spread {spread:.3f}  rot {sorted(rots)}  {tag}")
                for des, pin, d, _at, _r in sorted(g, key=lambda x: -x[2]):
                    print(f"        {des:10s} -> {host}.{pin:<4s} {d:6.3f} mm")
                if spread > a.bank_tol:
                    print(f"        -> equalise to ~{min(ds):.3f} mm: every "
                          f"leg becomes the same hop. This is a CONSTRAINT, "
                          f"not a cost -- express it in "
                          f"boards/<b>/passive-banks.json and compile with "
                          f"rowlay.py.")
    if not ragged:
        print("  no ragged bank -- every shared-line group holds a constant "
              "standoff")
    if a.json:
        print(json.dumps({"far": len(far), "total": len(rows),
                          "ragged_banks": ragged,
                          "excess_mm": round(sum(r[0]-a.far for r in far), 3)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
