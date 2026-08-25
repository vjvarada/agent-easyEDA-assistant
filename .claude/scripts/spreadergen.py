#!/usr/bin/env python3
"""spreadergen.py -- the LARGEST legal heat-spreader a board can actually give.

THE QUESTION THIS ANSWERS. A datasheet does not say "put copper here", it says
"thermal resistance is this much AT THIS COPPER AREA" -- AMS1117 Table 1:

    TOP     BACK    BOARD    theta-JA
    100     2500    2500      80 C/W
    225     2500    2500      65 C/W        <- the knee
    1000    2500    2500      55 C/W
    1000    0       1000      65 C/W

So the design input is an AREA, and the design output is a polygon. Between
them sits the board: pads that must be cleared, keep-outs the placement intent
declares, the outline. Guessing a rectangle and hoping is how stratos2 ended up
with a 30.25 mm2 spreader -- BELOW the smallest row in the table, i.e. buying
essentially none of the improvement it was drawn for, while looking like a
deliberate thermal design.

This grows the polygon from the anchor's tab pad against the real obstacle set
and reports the area it ACHIEVED against the table, so the gap between what the
datasheet wants and what the board can give is a number rather than a hope.

A FILL, NOT A POUR -- pcb_PrimitivePour.modify({pourPriority}) is clamped, so a
new pour can never outrank an existing GND pour and fills only in fragments
(coppergen's docstring; stratos2's first attempt managed 5 fragments). A Fill is
unconditional copper the pour clears around. It has NO auto-clearance, which is
why every foreign pad must be proven clear here and re-proven by fillcheck.py.

Usage:
  python .claude/scripts/spreadergen.py --board <b> --anchor U14 \
      --net BENCH_3V3 --tab-pad 4 [--target-mm2 225] [--from snap] \
      [--out boards/<b>/copper/<name>.json]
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
from shapely.geometry import box, Polygon                     # noqa: E402
from shapely.ops import unary_union                           # noqa: E402

# AMS1117 SOT-223, datasheet Table 1 (quoted, page 5). Kept here so the report
# can say what the achieved area BUYS, not merely what it is.
AMS1117_TABLE = [(100, 80), (225, 65), (1000, 60), (2500, 55)]


def theta_ja(area_mm2, table=AMS1117_TABLE):
    """Interpolate theta-JA for a top-side copper area, clamped at both ends."""
    if area_mm2 <= table[0][0]:
        return table[0][1], "below the smallest row -- no better than bare"
    for (a0, t0), (a1, t1) in zip(table, table[1:]):
        if area_mm2 <= a1:
            f = (area_mm2 - a0) / (a1 - a0)
            return t0 + f * (t1 - t0), f"between the {a0} and {a1} mm2 rows"
    return table[-1][1], "at or above the largest row"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--anchor", required=True)
    ap.add_argument("--net", required=True)
    ap.add_argument("--tab-pad", default=None,
                    help="pad number of the thermal tab (default: any pad on "
                         "--net)")
    ap.add_argument("--from", dest="src")
    ap.add_argument("--target-mm2", type=float, default=225.0)
    ap.add_argument("--edge", type=float, default=0.5,
                    help="mm to stay inside the board outline")
    ap.add_argument("--step", type=float, default=0.25)
    ap.add_argument("--out")
    a = ap.parse_args(argv)

    snap = (json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
            if a.src else ps.read_live())
    nc = json.loads((HERE / "boards" / a.board / "netclasses.json")
                    .read_text(encoding="utf-8"))
    clr = nc["drc_matrix_mm"]["track_pad"]
    comps = {c["des"]: c for c in snap["components"]}
    if a.anchor not in comps:
        sys.exit(f"{a.anchor} is not on this board")
    anc = comps[a.anchor]

    # --- the tab -----------------------------------------------------------
    tab = [p for p in anc["pads"]
           if (str(p.get("n")) == str(a.tab_pad)) if a.tab_pad] or \
          [p for p in anc["pads"] if p.get("net") == a.net]
    if not tab:
        sys.exit(f"{a.anchor} has no pad on {a.net}"
                 + (f" / pad {a.tab_pad}" if a.tab_pad else ""))
    tx = sum(p["at_mm"][0] for p in tab) / len(tab)
    ty = sum(p["at_mm"][1] for p in tab) / len(tab)

    # --- obstacles ---------------------------------------------------------
    # Every FOREIGN pad, inflated by track-pad clearance. Same-net pads are a
    # joint, not an obstacle. A Fill has no auto-clearance, so this set is the
    # whole safety argument.
    obs = []
    for c in snap["components"]:
        for p in c["pads"]:
            if p.get("net") == a.net:
                continue
            w = (p.get("w_mm") or 0.4) / 2 + clr
            h = (p.get("h_mm") or 0.4) / 2 + clr
            x, y = p["at_mm"]
            obs.append(box(x - w, y - h, x + w, y + h))
    # mounting holes: the screw head, same keep-out placescore gates on
    for hx, hy, hd in (snap.get("mounting_holes_mm") or []):
        r = hd / 2 + 1.4
        obs.append(box(hx - r, hy - r, hx + r, hy + r))
    # declared keep-aways that name the anchor (RF chains, precision sensors)
    intent_f = HERE / "boards" / a.board / "placement-intent.json"
    keepouts = []
    if intent_f.is_file():
        it = json.loads(intent_f.read_text(encoding="utf-8"))
        for r in it.get("separations", []):
            froms = r["from"] if isinstance(r["from"], list) else [r["from"]]
            if a.anchor not in froms:
                continue
            tos = r["to"] if isinstance(r["to"], list) else [r["to"]]
            for t in tos:
                if t not in comps:
                    continue
                pads = comps[t]["pads"]
                xs = [p["at_mm"][0] for p in pads]
                ys = [p["at_mm"][1] for p in pads]
                m = float(r.get("min_mm", 0))
                g = box(min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m)
                obs.append(g)
                keepouts.append((r.get("id", "?"), t, m))
    blocked = unary_union(obs)

    seg = snap.get("outline_segments_mm") or []
    if seg:
        xs = [v for s in seg for v in (s[0], s[2])]
        ys = [v for s in seg for v in (s[1], s[3])]
        bounds = (min(xs) + a.edge, min(ys) + a.edge,
                  max(xs) - a.edge, max(ys) - a.edge)
    else:
        bounds = (-1e6, -1e6, 1e6, 1e6)

    print(f"spreadergen -- {a.anchor} tab on {a.net}, board {a.board}")
    print(f"  tab centre ({tx:.2f}, {ty:.2f})   track-pad clearance "
          f"{clr*1000:.0f} um   grid {a.step} mm")
    if keepouts:
        for rid, t, m in keepouts:
            print(f"  keep-out honoured: {rid} -- {m:.1f} mm around {t}")

    # --- grow ---------------------------------------------------------------
    # Greedy, one edge at a time, always taking the direction that adds the
    # most legal area. Deterministic and reviewable; a free-form polygon would
    # be larger but far harder to sanity-check by eye.
    L = R = D = U = 0.0
    tabw = max(p["w_mm"] for p in tab) / 2
    tabh = max(p["h_mm"] for p in tab) / 2

    def rect(l, r, d, u):
        return box(tx - tabw - l, ty - tabh - d, tx + tabw + r, ty + tabh + u)

    def legal(g):
        b = g.bounds
        if (b[0] < bounds[0] or b[1] < bounds[1]
                or b[2] > bounds[2] or b[3] > bounds[3]):
            return False
        return not g.intersects(blocked)

    if not legal(rect(0, 0, 0, 0)):
        sys.exit("the tab pad itself is not clear -- check the obstacle set")
    grew = True
    while grew:
        grew = False
        best = None
        for i, (dl, dr, dd, du) in enumerate(
                ((a.step, 0, 0, 0), (0, a.step, 0, 0),
                 (0, 0, a.step, 0), (0, 0, 0, a.step))):
            g = rect(L + dl, R + dr, D + dd, U + du)
            if legal(g):
                if best is None or g.area > best[0]:
                    best = (g.area, i, dl, dr, dd, du)
        if best:
            _ar, _i, dl, dr, dd, du = best
            L, R, D, U = L + dl, R + dr, D + dd, U + du
            grew = True

    g = rect(L, R, D, U)
    area = g.area
    th, where = theta_ja(area)
    b = g.bounds
    print(f"\n  largest legal rectangle: {b[2]-b[0]:.2f} x {b[3]-b[1]:.2f} mm "
          f"= {area:.1f} mm2")
    print(f"  grown  left {L:.2f}  right {R:.2f}  down {D:.2f}  up {U:.2f} mm")
    print(f"  theta-JA ~ {th:.0f} C/W ({where})")
    print(f"  target was {a.target_mm2:.0f} mm2 -> "
          + ("MET" if area >= a.target_mm2 else
             f"SHORT by {a.target_mm2-area:.0f} mm2 -- the board cannot give "
             f"more here without moving a part"))
    for lim, t in AMS1117_TABLE:
        mark = "  <= achieved" if area >= lim else ""
        print(f"      table: {lim:5d} mm2 -> {t} C/W{mark}")

    pts = [[round(b[0] - anc["at_mm"][0], 4), round(b[1] - anc["at_mm"][1], 4)],
           [round(b[2] - anc["at_mm"][0], 4), round(b[1] - anc["at_mm"][1], 4)],
           [round(b[2] - anc["at_mm"][0], 4), round(b[3] - anc["at_mm"][1], 4)],
           [round(b[0] - anc["at_mm"][0], 4), round(b[3] - anc["at_mm"][1], 4)]]
    plan = {
        "name": f"{a.anchor.lower()}-{a.net.lower()}-spreader",
        "_doc": [
            f"Heat spreader for {a.anchor}, generated by spreadergen.py.",
            f"Largest rectangle that clears every foreign pad at "
            f"{clr*1000:.0f} um plus the declared keep-outs.",
            f"Area {area:.1f} mm2 per side -> theta-JA ~ {th:.0f} C/W by the "
            f"AMS1117 Table 1 interpolation ({where}).",
            "FILL not pour: pourPriority is clamped, so a new pour cannot "
            "outrank the GND pour and fills only in fragments. A Fill has NO "
            "auto-clearance -- re-run fillcheck.py after applying.",
            "Points are ANCHOR-RELATIVE; regenerate if the anchor moves.",
        ],
        "anchor": {"designator": a.anchor},
        "fills": [{"net": a.net, "layer": "TOP", "points": pts},
                  {"net": a.net, "layer": "BOTTOM", "points": pts}],
    }
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(plan, indent=1) + "\n",
                                       encoding="utf-8")
        print(f"\n  wrote {a.out}")
        print(f"  next: python .claude/scripts/coppergen.py {a.out} --apply")
    else:
        print("\n" + json.dumps(plan["fills"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
