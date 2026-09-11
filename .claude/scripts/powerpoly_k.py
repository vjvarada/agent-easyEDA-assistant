#!/usr/bin/env python3
"""powerpoly_k.py -- derive the POWER / THERMAL copper a board needs from its declared net
classes, as a coppergen_k plan: one polygon per high-current net, sized from the net's own
pads, so current paths are copper areas rather than 3 mm traces and every FET tab / shunt /
choke pad sits in a heat-spreading pour.

    python powerpoly_k.py --board <b>                 # print the plan + per-net areas
    python powerpoly_k.py --board <b> --write         # -> boards/<b>/powerpoly.plan.json
    python coppergen_k.py --board <b> boards/<b>/powerpoly.plan.json --apply --refill

Which nets: every net in a netclasses.json class whose `width_mm` >= --min-width (default
1.0 mm), plus any class carrying `"polygon": true`, minus the `plane.nets` (those are the
outline-wide pours coppergen_k --gnd-pours writes). Per net:
  * polygon = the net's rat's-nest SPINE: every MST edge between its pads as a trunk one
    class-width wide either side, plus a disc of pad radius + max(width/2, --grow) (default
    1.5 mm) around each pad; clipped to the outline inset by the outline clearance. A convex
    hull was the first cut and hulled the whole board for a 32-pad bus;
  * layer = the copper layer carrying most of the net's SMD pads (through-hole nets: F.Cu
    and B.Cu both), plus every layer named in the class's `polygon_layers`;
  * priority 1 (above the plane pours at 0, so the plane clears around it), `solid`
    connection (a thermal relief in a 10 A path is a fuse), clearance from drc_matrix_mm
    copper_zone, min thickness = the class minimum width.
The polygon nets are then routed by the ZONES, not by the autorouter: autolayout_k passes
them to dsngen_k as ignored nets (their pads become obstacles in their real class), refills,
and only falls back to Freerouting for a polygon net whose fill did not reach every pad
(a foreign pad's clearance can split a fill; DRC unconnected_items says so).
A hull is deliberately simple. It is the automatic first cut a human refines: coppergen_k's
`--clear powerpoly` removes exactly this plan's copper, and a hand-drawn zone with the same
net at priority 2 wins over it.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
import kicadpcb as kp  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def polygon_nets(nc: dict, min_width: float) -> dict[str, dict]:
    """{plan net name: {"width": mm, "layers": [...], "class": name}} for every net that gets copper."""
    planes = set((nc.get("plane") or {}).get("nets") or [])
    out = {}
    for c in nc.get("classes") or []:
        w = float(c.get("width_mm") or 0)
        if not (w >= min_width or c.get("polygon")):
            continue
        for n in c.get("nets") or []:
            if n in planes:
                continue
            out[n] = {"width": w, "layers": list(c.get("polygon_layers") or []), "class": c["name"],
                      "min_width": float(c.get("min_width_mm") or 0) or None}
    return out


def build(board: str, min_width: float, grow: float) -> dict:
    p = kb.paths(board)
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8"))
    pcb = kd.Pcb(p["pcb"])
    nets_on_board = kb.net_names(pcb)
    layers = kb.copper_layers(pcb)
    want = polygon_nets(nc, min_width)
    m = nc.get("drc_matrix_mm") or {}
    zone_clr = float(m.get("copper_zone", 0.3))
    edge_clr = float(m.get("outline", 0.5))
    try:
        from shapely.geometry import MultiPoint, Polygon
        from shapely.ops import unary_union
    except ImportError:
        sys.exit("powerpoly_k needs shapely (pip install shapely)")
    from dsngen_k import outline_segments, chain
    ring = chain(outline_segments(pcb))
    board_poly = Polygon(ring).buffer(-edge_clr)
    # pad copper per net, per layer
    per_net: dict[str, dict[str, list]] = {}
    for fp in pcb.footprints():
        for pad in kp.footprint_pads_world(fp):
            net = pad["net"][1] if pad["net"] else ""
            if not net:
                continue
            w, h = float(pad["w"]), float(pad["h"])
            x, y = float(pad["wx"]), float(pad["wy"])   # world, not footprint-local
            r = max(w, h) / 2.0
            pl = [str(l) for l in pad.get("layers") or []]
            side = "both" if pad["kind"] != "smd" else ("F.Cu" if any(l.startswith("F.") or l == "*.Cu" for l in pl) else "B.Cu")
            per_net.setdefault(net, {}).setdefault(side, []).append((x, y, r))
    pours = []
    report = []
    for plan_name, spec in sorted(want.items()):
        knet = kb.match_net(plan_name, nets_on_board)
        if knet is None:
            report.append(f"{plan_name}: not on the board -- skipped")
            continue
        pads = per_net.get(knet, {})
        allp = [q for side in pads.values() for q in side]
        if len(allp) < 2:
            report.append(f"{plan_name}: {len(allp)} pad(s) -- nothing to pour")
            continue
        top = len(pads.get("F.Cu", [])) + len(pads.get("both", []))
        bot = len(pads.get("B.Cu", [])) + len(pads.get("both", []))
        use = set(spec["layers"])
        if pads.get("both") and not (pads.get("F.Cu") or pads.get("B.Cu")):
            use |= {"F.Cu", "B.Cu"}
        else:
            use.add("F.Cu" if top >= bot else "B.Cu")
        use = [l for l in layers if l in use]
        g = max(spec["width"] / 2.0, grow)
        # SPINE, not hull: a bus with pads all over the board (VBB: 32 pads) would hull the whole
        # outline. The copper follows the net's own minimum spanning tree -- each MST edge as a
        # trunk one class-width wide either side -- plus a disc around every pad. For a compact net
        # (2-4 pads) that is the hull anyway.
        from shapely.geometry import LineString, Point
        import placescore as _ps
        pts_xy = [(x, y) for x, y, _r in allp]
        uniq = sorted(set(pts_xy))
        trunks = [LineString([uniq[i], uniq[j]]).buffer(spec["width"]) for i, j, _d in _ps.mst_edges(uniq)] if len(uniq) > 1 else []
        discs = [Point(x, y).buffer(r + g) for x, y, r in allp]
        hull = unary_union(trunks + discs).buffer(0.2).buffer(-0.2)   # close slivers between trunk and disc
        hull = hull.intersection(board_poly)
        if hull.is_empty:
            report.append(f"{plan_name}: hull falls outside the outline -- skipped")
            continue
        if hull.geom_type != "Polygon":
            hull = max(hull.geoms, key=lambda q: q.area)
        pts = [[round(x, 3), round(y, 3)] for x, y in hull.exterior.coords][:-1]
        for lay in use:
            pours.append({"net": plan_name, "layer": lay, "points": pts, "priority": 1, "connect": "solid",
                          "name": f"{plan_name}-{lay}", "clearance": zone_clr,
                          "min_thickness": round(spec["min_width"] or min(1.0, spec["width"]), 3)})
        report.append(f"{plan_name:12} {spec['class']:12} width {spec['width']:.1f} mm  {len(allp)} pads  "
                      f"{hull.area:7.1f} mm2 on {','.join(use)}")
    return {"name": "powerpoly", "_doc": "generated by powerpoly_k from netclasses.json; coppergen_k --clear powerpoly removes it",
            "pours": pours, "_report": report}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--min-width", type=float, default=1.0, help="classes at/above this width get polygons (mm)")
    ap.add_argument("--grow", type=float, default=1.5, help="minimum growth around the pad hull (mm)")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    plan = build(a.board, a.min_width, a.grow)
    for line in plan["_report"]:
        print("  " + line)
    print(f"{len(plan['pours'])} polygon(s) for {len({p['net'] for p in plan['pours']})} net(s)")
    if a.write:
        out = kb.paths(a.board)["dir"] / "powerpoly.plan.json"
        out.write_text(json.dumps(plan, indent=1), encoding="utf-8")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
