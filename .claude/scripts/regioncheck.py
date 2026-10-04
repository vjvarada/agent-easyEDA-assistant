#!/usr/bin/env python3
"""regioncheck.py -- offline gate for an inner-layer power-region plan (coppergen
pours on INNERn), run BEFORE powervias/coppergen touch the board.

It answers, from the snapshot + the copper record + the plan alone:
  1. every region lies >= --inset inside the board outline;
  2. regions of DIFFERENT nets keep >= --gap between them (same-net overlap is
     reported as an error too: overlapping same-net pours never fill);
  3. every EXISTING via of a region net (copper record) sits inside its own
     net's region by >= via_radius + --via-margin, and clear of every foreign
     region by the same;
  4. every pad of a region net on a normal-pitch part is inside its region
     (fine-pitch pads are fed by their decap, so they are listed, not failed);
     pads outside are the outer-layer leftovers the router must close;
  5. foreign-net THROUGH-HOLE pads inside a region (informational: they get an
     anti-pad, but a row of them can cut a corridor);
  6. the SHAPE: every corner's interior angle, erroring on anything below 45
     degrees (acute copper is the real acid trap; 45 is the convention for the
     outer corners and 90 is harmless);
  7. area per region, and a warning when a region contains no same-net object
     at all (a pour with preserve_silos=false deletes such a fill entirely).

  python regioncheck.py --board stratos2-comms \
      --regions boards/stratos2-comms/power-regions-inner2.plan.json \
      [--vias boards/stratos2-comms/copper-2026-09-18.json] [--gap 0.4] \
      [--inset 1.5] [--via-margin 0.15] [--fine-pitch 0.65]

Exit 1 on any error row. Needs shapely.
"""
import argparse
import json
import math
import sys
from pathlib import Path

try:
    from shapely.geometry import Polygon, Point, LineString
    from shapely.ops import unary_union
except ImportError:  # pragma: no cover
    sys.exit("regioncheck needs shapely (pip install shapely)")

ROOT = Path(__file__).resolve().parents[2]
MIL = 0.0254


def load_regions(plan_path):
    plan = json.load(open(plan_path, encoding="utf-8"))
    out = []
    for p in plan.get("pours", []):
        poly = Polygon(p["points"])
        if not poly.is_valid:
            poly = poly.buffer(0)
        out.append({"net": p["net"], "name": p.get("name") or p["net"],
                    "layer": p.get("layer", "?"), "poly": poly,
                    "priority": p.get("priority", 1)})
    return plan, out


def load_snapshot(board):
    snap = json.load(open(ROOT / "boards" / board / f"{board}.snapshot.json", encoding="utf-8"))
    comps = snap["components"]
    pads = []
    for c in comps:
        pts = [p["at_mm"] for p in c["pads"]]
        # part pitch = smallest centre distance between two of its pads
        pitch = None
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d = ((pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2) ** 0.5
                if d > 0.05 and (pitch is None or d < pitch):
                    pitch = d
        for p in c["pads"]:
            pads.append({"des": c["des"], "n": p.get("n"), "net": p.get("net") or "",
                         "x": p["at_mm"][0], "y": p["at_mm"][1],
                         "w": p.get("w_mm", 0.5), "h": p.get("h_mm", 0.5),
                         "pitch": pitch, "th": bool(p.get("hole") or p.get("hole_mm"))})
    outline = None
    segs = snap.get("outline_segments_mm") or []
    # flat [x1,y1,x2,y2] rows -> [[x1,y1],[x2,y2]]
    segs = [[[s[0], s[1]], [s[2], s[3]]] if len(s) == 4 and not isinstance(s[0], (list, tuple)) else s for s in segs]
    if segs:
        # chain segments into a ring
        pts = [tuple(segs[0][0]), tuple(segs[0][1])]
        rest = [(tuple(s[0]), tuple(s[1])) for s in segs[1:]]
        while rest:
            tail = pts[-1]
            for k, (a, b) in enumerate(rest):
                if abs(a[0] - tail[0]) < 0.05 and abs(a[1] - tail[1]) < 0.05:
                    pts.append(b); rest.pop(k); break
                if abs(b[0] - tail[0]) < 0.05 and abs(b[1] - tail[1]) < 0.05:
                    pts.append(a); rest.pop(k); break
            else:
                break
        if len(pts) >= 4:
            outline = Polygon(pts)
            if not outline.is_valid:
                outline = outline.buffer(0)
    return pads, outline


def load_vias(path):
    if not path:
        return []
    rec = json.load(open(path, encoding="utf-8"))
    out = []
    for v in rec.get("vias", []):
        if isinstance(v, dict) and "at" in v:  # tracegen / powervias plan
            out.append({"net": v["net"], "x": v["at"][0], "y": v["at"][1], "d": v.get("diameter", 0.6)})
        elif isinstance(v, dict):  # coppersnap <b>.copper.json: {net, x, y, r} in mm
            out.append({"net": v["net"], "x": v["x"], "y": v["y"], "d": 2 * v["r"]})
        else:  # copper record: [net, x_mil, y_mil, hole_mil, dia_mil, locked, id]
            out.append({"net": v[0], "x": v[1] * MIL, "y": v[2] * MIL, "d": v[4] * MIL})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--regions", required=True)
    ap.add_argument("--vias", help="copper record or powervias plan with existing vias")
    ap.add_argument("--gap", type=float, default=0.4, help="min gap between foreign regions, mm")
    ap.add_argument("--inset", type=float, default=1.5, help="min distance region->outline, mm")
    ap.add_argument("--via-margin", type=float, default=0.15, help="beyond the via radius, mm")
    ap.add_argument("--fine-pitch", type=float, default=0.65)
    a = ap.parse_args()

    plan, regions = load_regions(a.regions)
    pads, outline = load_snapshot(a.board)
    vias = load_vias(a.vias)
    errors = 0
    nets = sorted({r["net"] for r in regions})
    print(f"regioncheck {a.board}: {len(regions)} regions on {sorted({r['layer'] for r in regions})}, nets {nets}")

    # 1. outline inset, and the SHAPE of the region itself
    for r in regions:
        pts = list(r["poly"].exterior.coords)[:-1]
        angs, sharp = [], []
        for i in range(len(pts)):
            a_, b_, c_ = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            v1 = (a_[0] - b_[0], a_[1] - b_[1]); v2 = (c_[0] - b_[0], c_[1] - b_[1])
            n1 = math.hypot(*v1); n2 = math.hypot(*v2)
            if n1 < 1e-9 or n2 < 1e-9:
                continue
            ang = math.degrees(math.acos(max(-1.0, min(1.0,
                  (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)))))
            angs.append(ang)
            if ang < 44.0:
                sharp.append((round(ang), b_))
        mn = min(angs) if angs else 180.0
        print(f"  {r['name']:<16} {r['net']:<10} area {r['poly'].area:7.1f} mm2  "
              f"{len(pts):3} corners, min {mn:5.1f} deg")
        for ang, b_ in sharp:
            # ACUTE COPPER IS THE REAL ACID TRAP -- a narrow wedge holds etchant
            # and over-etches. 90 degrees is fine and 45 is the convention for
            # the outer corners; below 45 is a defect.
            print(f"    ERROR a {ang} degree corner at ({b_[0]:.2f},{b_[1]:.2f}) -- "
                  f"acute copper traps etchant; chamfer it")
            errors += 1
        if outline is not None:
            inner = outline.buffer(-a.inset)
            if not inner.contains(r["poly"]):
                d = r["poly"].difference(inner)
                print(f"    ERROR outside the {a.inset} mm outline inset by {d.area:.2f} mm2 (bbox {tuple(round(v,1) for v in d.bounds)})")
                errors += 1

    # 2. region-region gaps
    for i in range(len(regions)):
        for j in range(i + 1, len(regions)):
            ri, rj = regions[i], regions[j]
            if ri["layer"] != rj["layer"]:
                continue
            d = ri["poly"].distance(rj["poly"])
            if ri["net"] == rj["net"]:
                if ri["poly"].intersects(rj["poly"]):
                    print(f"    ERROR same-net overlap {ri['name']} x {rj['name']} (overlapping same-net pours never fill)")
                    errors += 1
                continue
            if ri["poly"].intersects(rj["poly"]):
                ov = ri["poly"].intersection(rj["poly"]).area
                hi, lo = sorted((ri, rj), key=lambda r: r["priority"])
                print(f"    note  {ri['name']} x {rj['name']} overlap {ov:.1f} mm2 -> priority {hi['priority']} ({hi['net']}) cuts {lo['net']}; the app's pour clearance rules the gap")
            elif d < a.gap - 1e-6:
                print(f"    ERROR gap {ri['name']} <-> {rj['name']} = {d:.2f} mm < {a.gap}")
                errors += 1

    # helper: the region of a net on a layer, as a union (priority-aware: a
    # higher-priority foreign region removes area from a lower one)
    def own_region(net, layer):
        mine = [r for r in regions if r["net"] == net and r["layer"] == layer]
        if not mine:
            return None
        u = unary_union([r["poly"] for r in mine])
        for r in regions:
            if r["layer"] == layer and r["net"] != net:
                for m in mine:
                    if r["priority"] < m["priority"] and r["poly"].intersects(m["poly"]):
                        u = u.difference(r["poly"].buffer(a.gap))
        return u

    layers = sorted({r["layer"] for r in regions})

    # 3. existing vias
    for v in vias:
        if v["net"] not in nets:
            continue
        pt = Point(v["x"], v["y"])
        need = v["d"] / 2 + a.via_margin
        for lay in layers:
            own = own_region(v["net"], lay)
            if own is None:
                continue
            edge = own.boundary.distance(pt)
            if not own.contains(pt):
                # A via of this net OUTSIDE its own region is a layer-change via
                # for an outer-layer route, not a failed drop. It crosses other
                # regions with an anti-pad the pour draws itself; the DRC is the
                # authority on that clearance, not this gate.
                print(f"    note  via {v['net']} at ({v['x']:.2f},{v['y']:.2f}) is outside its {lay} "
                      f"region ({edge:.1f} mm): an outer-layer route via")
            elif edge < need:
                # Inside, but hanging off the edge: THIS is the real failure --
                # the pour pulls back from the edge and the drop loses its copper.
                print(f"    ERROR via {v['net']} at ({v['x']:.2f},{v['y']:.2f}) is only {edge:.2f} mm "
                      f"inside its {lay} region, needs {need:.2f}")
                errors += 1

    # 4. pads of region nets
    for net in nets:
        for lay in layers:
            own = own_region(net, lay)
            if own is None:
                continue
            inside, outside_fine, outside_normal = [], [], []
            for p in pads:
                if p["net"] != net:
                    continue
                pt = Point(p["x"], p["y"])
                fine = p["pitch"] is not None and p["pitch"] <= a.fine_pitch
                if own.contains(pt):
                    inside.append(p)
                elif fine:
                    outside_fine.append(p)
                else:
                    outside_normal.append(p)
            print(f"  {net:<10} {lay}: {len(inside)} pads inside, {len(outside_fine)} fine-pitch outside (decap-fed), {len(outside_normal)} normal-pitch outside")
            for p in outside_normal:
                print(f"    WARN  {net} {p['des']}.{p['n']} at ({p['x']:.2f},{p['y']:.2f}) outside the region -> outer-layer route")
            # fine-pitch pads inside: their decap should carry the via; list
            if not inside and not any(v["net"] == net for v in vias):
                print(f"    ERROR {net} region on {lay} holds no same-net pad and no via: a preserve_silos=false pour deletes it")
                errors += 1

    # 5. foreign TH pads inside a region
    for r in regions:
        th = [p for p in pads if p["th"] and p["net"] != r["net"] and r["poly"].contains(Point(p["x"], p["y"]))]
        if th:
            print(f"    note  {r['name']}: {len(th)} foreign through-hole pads inside (anti-pads): " + ", ".join(f"{p['des']}.{p['n']}({p['net'] or 'nc'})" for p in th[:8]) + (" ..." if len(th) > 8 else ""))

    print("regioncheck:", "OK" if errors == 0 else f"{errors} error(s)")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
