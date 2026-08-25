#!/usr/bin/env python3
"""learnplace.py -- read a HUMAN placement back as measurements.

Point it at a before/after pair of placescore snapshots and it reports what a
person actually did, in the units the solvers use. The purpose is not to grade
the placement -- it is to recover the RULE the placement embodies, so it can be
written into placement-intent.json / pcbplan.json and enforced, instead of
being admired once and lost.

For every part that moved:

  * delta position and rotation
  * COPPER GAP to the named hub, before and after      <- the spacing rule
  * radius from the hub centre, before and after
  * live-pad-to-served-pin distance (from pcbplan.json's `serves`)
  * radial / diagonal / tangential orientation w.r.t. the hub

Then, across the moved set, the things a rule would be made of:

  * the MINIMUM copper gap the human left to the hub, and how tightly that
    number is held (if every part lands at ~the same gap, that IS the rule)
  * gaps between neighbouring moved parts (the bank pitch)
  * collinear runs created or destroyed
  * whether rotation was made uniform, or radial, or neither

Usage:
    python .claude/scripts/learnplace.py --board <b> --before <snap>
                                         [--after <snap>] [--hub U1]
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import statistics
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import placescore as ps                                       # noqa: E402
from shapely.geometry import box                              # noqa: E402
from shapely.ops import unary_union                           # noqa: E402


def copper(c):
    gs = []
    for p in c["pads"]:
        w = p.get("w_mm") or 0.4
        h = p.get("h_mm") or 0.4
        x, y = p["at_mm"]
        gs.append(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2))
    return unary_union(gs) if gs else None


def serves_map(board):
    f = HERE / "boards" / board / "pcbplan.json"
    if not f.exists():
        return {}
    plan = json.loads(f.read_text(encoding="utf-8"))
    return {q["id"]: q["serves"] for b in plan["blocks"] for q in b["parts"]
            if q.get("serves")}


def pin_dist(comps, des, serves):
    if not serves or des not in comps:
        return None
    host, pin = serves.split(".", 1)
    if host not in comps:
        return None
    tp = [p for p in comps[host]["pads"] if str(p.get("n")) == pin]
    if not tp:
        return None
    net = tp[0].get("net")
    live = [p["at_mm"] for p in comps[des]["pads"] if p.get("net") == net]
    if not live:
        return None
    return min(math.dist(p, tp[0]["at_mm"]) for p in live)


def orient(c, hub, cys):
    b = cys[c["des"]][0]
    w, h = b[2] - b[0], b[3] - b[1]
    long_world = 0.0 if w >= h else 90.0
    ang = math.degrees(math.atan2(c["at_mm"][1] - hub[1],
                                  c["at_mm"][0] - hub[0])) % 180
    dev = abs(long_world - ang)
    return min(dev, 180 - dev)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--before", required=True)
    ap.add_argument("--after")
    ap.add_argument("--hub", default="U1")
    ap.add_argument("--tol", type=float, default=0.02,
                    help="mm below which a part counts as unmoved")
    a = ap.parse_args(argv)

    A = json.loads(pathlib.Path(a.before).read_text(encoding="utf-8"))
    B = (json.loads(pathlib.Path(a.after).read_text(encoding="utf-8"))
         if a.after else ps.read_live())
    ca = {c["des"]: c for c in A["components"]}
    cb = {c["des"]: c for c in B["components"]}
    sm = serves_map(a.board)
    cya, _ = ps.courtyards(A, 0.25)
    cyb, _ = ps.courtyards(B, 0.25)
    hub = a.hub
    ha, hb = ca[hub]["at_mm"], cb[hub]["at_mm"]
    hca, hcb = copper(ca[hub]), copper(cb[hub])

    moved = []
    for d in sorted(cb):
        if d not in ca:
            continue
        dd = math.dist(ca[d]["at_mm"], cb[d]["at_mm"])
        dr = (cb[d].get("rot", 0) - ca[d].get("rot", 0)) % 360
        if dd < a.tol and dr == 0:
            continue
        moved.append((d, dd, dr))

    print(f"learnplace -- board {a.board}, hub {hub}")
    print(f"  {len(moved)} of {len(cb)} part(s) moved\n")
    if not moved:
        print("  nothing changed yet.")
        return 0

    print(f"{'part':10s} {'moved':>7s} {'rot':>9s} {'gap->'+hub:>12s} "
          f"{'radius':>13s} {'pin dist':>15s}  orient")
    rows = []
    for d, dd, dr in moved:
        ga = hca.distance(copper(ca[d])) if hca is not None else float("nan")
        gb = hcb.distance(copper(cb[d])) if hcb is not None else float("nan")
        ra = math.dist(ca[d]["at_mm"], ha)
        rb = math.dist(cb[d]["at_mm"], hb)
        pa = pin_dist(ca, d, sm.get(d))
        pb = pin_dist(cb, d, sm.get(d))
        oa, ob = orient(ca[d], ha, cya), orient(cb[d], hb, cyb)
        tag = ("RADIAL" if ob <= 25 else "tangential" if ob >= 65 else "diag")
        rot = (f"{ca[d].get('rot',0):g}->{cb[d].get('rot',0):g}"
               if dr else f"{cb[d].get('rot',0):g}")
        ps_ = (f"{pa:5.2f}->{pb:5.2f}" if pa is not None and pb is not None
               else "      -      ")
        print(f"{d:10s} {dd:7.2f} {rot:>9s} {ga:5.2f}->{gb:5.2f} "
              f"{ra:6.2f}->{rb:6.2f} {ps_:>15s}  {tag}")
        rows.append((d, gb, rb, pb, ob, cb[d].get("rot", 0)))

    print("\n" + "=" * 68)
    print("WHAT THE PLACEMENT SAYS -- candidate rules")
    print("=" * 68)

    gaps = [r[1] for r in rows if not math.isnan(r[1])]
    if gaps:
        gaps_s = sorted(gaps)
        print(f"\ncopper gap to {hub}: min {min(gaps):.3f}  median "
              f"{statistics.median(gaps):.3f}  max {max(gaps):.3f} mm")
        if len(gaps) > 2:
            sd = statistics.pstdev(gaps)
            print(f"  spread (sd) {sd:.3f} mm -- "
                  + ("HELD TIGHT: this looks like a deliberate constant"
                     if sd < 0.15 else
                     "varies: the gap is not a single constant here"))
        nc = json.loads((HERE / "boards" / a.board / "netclasses.json")
                        .read_text(encoding="utf-8"))
        m = nc["drc_matrix_mm"]
        w = nc.get("min_trace_mil", 8) * 0.0254
        tmin = w + 2 * m["track_pad"]
        print(f"  one trace needs {tmin:.3f} mm; the minimum gap left is "
              f"{min(gaps)/tmin:.2f} trace(s)")
        print(f"  -> as a rule: keep >= {min(gaps):.2f} mm "
              f"({min(gaps)/tmin:.1f} traces) of copper between {hub} and its "
              f"satellites")

    rr = sorted(r[2] for r in rows)
    if rr:
        print(f"\nradius from {hub} centre: {rr[0]:.2f} .. {rr[-1]:.2f} mm")

    pins = [r[3] for r in rows if r[3] is not None]
    if pins:
        print(f"\nlive-pad to served pin: min {min(pins):.2f}  median "
              f"{statistics.median(pins):.2f}  max {max(pins):.2f} mm")

    rad = sum(1 for r in rows if r[4] <= 25)
    tan = sum(1 for r in rows if r[4] >= 65)
    print(f"\norientation w.r.t. {hub}: {rad} radial, "
          f"{len(rows)-rad-tan} diagonal, {tan} tangential")
    from collections import Counter
    rc = Counter(r[5] % 180 for r in rows)
    top, n = rc.most_common(1)[0]
    print(f"  rotation mod 180: {dict(rc)} -- dominant {top} deg "
          f"({100*n/len(rows):.0f}%)")

    # neighbour pitch among the moved set
    pitch = []
    for i, (d1, *_ ) in enumerate(rows):
        g1 = copper(cb[d1])
        best = None
        for j, (d2, *_) in enumerate(rows):
            if i == j:
                continue
            g = g1.distance(copper(cb[d2]))
            if best is None or g < best:
                best = g
        if best is not None:
            pitch.append(best)
    if pitch:
        print(f"\nnearest-neighbour copper gap within the moved set: "
              f"min {min(pitch):.3f}  median {statistics.median(pitch):.3f} mm")

    xs = [round(cb[d]["at_mm"][0], 2) for d, *_ in rows]
    ys = [round(cb[d]["at_mm"][1], 2) for d, *_ in rows]
    from collections import Counter as C2
    cx = [v for v, k in C2(xs).items() if k > 1]
    cy = [v for v, k in C2(ys).items() if k > 1]
    print(f"\nshared coordinates (alignment): {len(cx)} common x value(s) "
          f"{cx[:6]}, {len(cy)} common y value(s) {cy[:6]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
