#!/usr/bin/env python3
"""padfield.py -- make a high-current terminal LOOK like one: replace the pile of
stubs at a pad with ONE rectangular copper tab holding a neat row of vias.

`powervias.py` sizes a pad-to-plane drop correctly but draws it as one stub per
via, and a topped-up terminal ends up with a 12 mil stub at one angle and a
1.3 mm stub at another -- electrically fine, visibly accidental (user, 2026-09-19:
"the way you're connecting the diode with the two wires seems a little weird,
why not make it look a bit neater"). A real board draws a high-current terminal
as a copper TAB off the pad with its vias in a row inside it.

  python padfield.py --board <b> --regions <plan> [--budget <budget.json>]
                     [--only D5.2 --only D2.1] [--all] [--apply]

For each terminal it:
  1. sizes the via count from the power budget (same rule as powervias:
     vias = A_rms x factor / the per-via rating), minimum 2 for a field;
  2. picks the exit direction away from the part's centre, then tries the rest;
  3. lays the vias in a ROW perpendicular to that exit, centred on the pad;
  4. draws a rectangle from just inside the pad out past the vias, wide enough
     to hold the row -- and CLEARANCE-CHECKS it against every foreign pad, track
     and via, because a Fill has no auto-clearance (that is the whole reason a
     spreader must be a Fill and not a pour: the pour clears around it);
  5. deletes the terminal's old stubs and drop vias and creates the new ones
     LOCKED plus the fill.

Nothing is created unless the rectangle and every via clear the board. A
terminal that cannot fit a field keeps its stubs and says so.
"""
import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edabridge import exj, preflight  # noqa: E402
import routecheck  # noqa: E402
from plancheck import R_TT, R_TP, R_VP, R_VT, R_VV, EPS_QUANT, pt_rect_dist  # noqa: E402

try:
    from shapely.geometry import Polygon, Point, LineString, box as shbox
except ImportError:  # pragma: no cover
    sys.exit("padfield needs shapely (pip install shapely)")
from powervias import (load_regions, point_in_poly, dist_to_poly_edge,  # noqa: E402
                       via_ok, via_amp, budget_amps, MIL, DIRS)

LAYER_TOP, LAYER_BOT = 1, 2


def rect_corners(cx, cy, hx, hy):
    return [(cx - hx, cy - hy), (cx + hx, cy - hy), (cx + hx, cy + hy), (cx - hx, cy + hy)]


def tab_profile(px, py, ux, uy, u0, u_hold, u_end, half_root, half_field, chamfer):
    """The TAB as a shape, not a box: full pad width at the root, a 45 degree
    taper down to the width the via field actually needs, and chamfered outer
    corners. A rectangle grown to the widest point is over-engineering you can
    see; this is the same copper in the shape the terminal asks for.

    Local frame: u along the exit from the pad centre, v across it.
    """
    sx, sy = -uy, ux
    taper = max(0.0, half_root - half_field)
    # HOLD THE PAD'S FULL WIDTH UNTIL THE PAD'S EDGE, then taper. Tapering from
    # inside the pad leaves the pad's own corners standing proud of the copper
    # that is narrowing away from them -- two little wedges either side of the
    # root that read as a mistake, because they are one (user, 2026-09-19).
    # Flush at the edge, flare outside it.
    u_hold = max(u0, min(u_hold, u_end - 0.05))
    u1 = min(u_hold + taper, u_end - 0.05)
    c = max(0.0, min(chamfer, half_field * 0.6, (u_end - u1) * 0.45))
    loc = [(u0, -half_root)]
    if u_hold > u0 + 1e-6:
        loc.append((u_hold, -half_root))
    if taper > 1e-6:
        loc.append((u1, -half_field))
    if c > 1e-6:
        loc += [(u_end - c, -half_field), (u_end, -half_field + c),
                (u_end, half_field - c), (u_end - c, half_field)]
    else:
        loc += [(u_end, -half_field), (u_end, half_field)]
    if taper > 1e-6:
        loc.append((u1, half_field))
    if u_hold > u0 + 1e-6:
        loc.append((u_hold, half_root))
    loc.append((u0, half_root))
    out, seen = [], set()
    for u, v in loc:
        q = (round(px + ux * u + sx * v, 4), round(py + uy * u + sy * v, 4))
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out


def seg_rect_gap(a, b, cx, cy, hx, hy):
    """Distance from segment a-b to an axis-aligned rectangle (0 if it hits)."""
    best = min(pt_rect_dist(a[0], a[1], cx, cy, hx, hy),
               pt_rect_dist(b[0], b[1], cx, cy, hx, hy))
    # sample along the segment: enough for the sizes involved here
    n = max(2, int(math.dist(a, b) / 0.1))
    for i in range(n + 1):
        t = i / n
        px, py = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        best = min(best, pt_rect_dist(px, py, cx, cy, hx, hy))
    return best


def poly_ok(pts, net, geom, skip_vias, layer=LAYER_TOP, own=None):
    """A FILL has no auto-clearance: prove the SHAPE against everything. Any
    polygon, not just a box, so the tab can be the shape the terminal needs.

    `own` is this TERMINAL's pads -- one (x, y) or a list of them: the tab
    overlaps those by design and nothing else. A SAME-NET neighbour outside the
    terminal is still an obstacle: it is not a short, so no rule objects, but a
    tab that wanders sideways across the pad next door reads as a mistake and
    spends its copper going nowhere instead of out into free space (U5.35's tab
    did exactly that across U5.34's pad, 2026-09-19).

    Two ADJACENT pads of the same net on the same part are not neighbours,
    though -- they are one terminal, and the copper joining them is the point.
    The GSM module's VBAT pair (U5.34/35, 2.1 A burst) was left as three
    diagonal stubs fanning out of ONE of the two pads because this rule could
    not tell those cases apart (user, 2026-09-20). Pass both centres as `own`
    and the tab spans them."""
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = poly.buffer(0)
    owns = [] if own is None else ([own] if isinstance(own[0], (int, float)) else list(own))
    for p in geom["pads"]:
        if p.get("net") == net:
            if any(math.hypot(p["x"] - o[0], p["y"] - o[1]) < 0.05 for o in owns):
                continue                      # our own pad: overlap is the bond
            if not p.get("hole") and p.get("layer") not in (layer, 12, None):
                continue
            if poly.intersects(shbox(p["x"] - p["hx"], p["y"] - p["hy"],
                                     p["x"] + p["hx"], p["y"] + p["hy"])):
                return False, (f"lies across the same-net pad at "
                               f"({p['x']:.2f},{p['y']:.2f}) -- go the other way")
            continue
        if not p.get("hole") and p.get("layer") not in (layer, 12, None):
            continue
        gap = poly.distance(shbox(p["x"] - p["hx"], p["y"] - p["hy"],
                                  p["x"] + p["hx"], p["y"] + p["hy"]))
        if gap < R_TP - EPS_QUANT:
            return False, f"pad {p.get('net') or 'nc'} at ({p['x']:.2f},{p['y']:.2f}) gap {gap:.3f}"
    for sg in geom["segs"]:
        if sg.get("net") == net or sg.get("layer") != layer:
            continue
        a_, b_ = tuple(sg["a"]), tuple(sg["b"])
        if math.dist(a_, b_) < 1e-9:
            continue
        gap = poly.distance(LineString([a_, b_])) - sg.get("hw", 0.1)
        if gap < R_TT - EPS_QUANT:
            return False, f"track {sg.get('net')} gap {gap:.3f}"
    for v in geom["vias"]:
        if v["net"] == net or (v["x"], v["y"]) in skip_vias:
            continue
        gap = poly.distance(Point(v["x"], v["y"])) - v["r"]
        if gap < R_VT - EPS_QUANT:
            return False, f"via {v['net']} at ({v['x']:.2f},{v['y']:.2f}) gap {gap:.3f}"
    return True, ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--regions", required=True)
    ap.add_argument("--budget")
    ap.add_argument("--only", action="append", default=[], help="DES.PIN; repeatable")
    ap.add_argument("--group", action="append", default=[],
                    help="DES.PIN+DES.PIN: adjacent same-net pads of one part that are ONE "
                         "terminal, given one tab spanning both. Repeatable.")
    ap.add_argument("--all", action="store_true",
                    help="every HIGH-CURRENT terminal in the budget (see --min-amps)")
    ap.add_argument("--min-amps", type=float, default=0.2,
                    help="with --all: only terminals whose budget current (RMS) is "
                         "at least this. A copper tab is for a terminal that carries "
                         "current; a pull-up's pad keeps its stub (default 0.2 A)")
    ap.add_argument("--factor", type=float, default=1.25,
                    help="margin on the budget current. USER DIRECTIVE 2026-09-19: "
                         "20-30 %% is the budget -- do not over-engineer by a large "
                         "margin, and do not run a terminal at its rating either")
    ap.add_argument("--chamfer", type=float, default=0.3,
                    help="45 degree cut on the tab's outer corners, mm")
    ap.add_argument("--via", default="0.6/0.3", help="diameter/drill mm")
    ap.add_argument("--gap", type=float, default=0.30, help="between vias in the row, mm")
    ap.add_argument("--edge", type=float, default=0.18,
                    help="copper around a via inside the tab, mm")
    ap.add_argument("--margin", type=float, default=0.05)
    ap.add_argument("--inset", type=float, default=0.5, help="via this far inside the region, mm")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)

    dia, drill = (float(v) for v in a.via.split("/"))
    r = dia / 2
    regions = load_regions(a.regions)
    snap = json.load(open(os.path.join(ROOT, "boards", a.board,
                                       f"{a.board}.snapshot.json"), encoding="utf-8"))
    preflight()
    geom = routecheck.snapshot()
    geom["fills"] = exj("""const M = 0.0254; const out = [];
for (const f of await eda.pcb_PrimitiveFill.getAll()) {
  let src = null; try { src = f.getState_ComplexPolygon().getSource(); } catch (e) { continue; }
  const xs = [], ys = [];
  for (let i = 0; i < src.length - 1; i++) {
    if (typeof src[i] === 'number' && typeof src[i + 1] === 'number') { xs.push(src[i] * M); ys.push(src[i + 1] * M); i++; }
  }
  if (!xs.length) continue;
  out.push({net: f.getState_Net() || '', layer: f.getState_Layer(),
            cx: (Math.max(...xs) + Math.min(...xs)) / 2, cy: (Math.max(...ys) + Math.min(...ys)) / 2,
            hx: (Math.max(...xs) - Math.min(...xs)) / 2, hy: (Math.max(...ys) - Math.min(...ys)) / 2});
}
return out;""", timeout=120)
    need = budget_amps(a.budget or os.path.join(ROOT, "boards", a.board,
                                                "power-budget.json"), a.factor)
    per_via = via_amp(dia)

    # every pad, with its component centre
    pad_of = {}
    for c in snap["components"]:
        pts = [tuple(p["at_mm"]) for p in c["pads"]]
        cx = sum(q[0] for q in pts) / len(pts)
        cy = sum(q[1] for q in pts) / len(pts)
        for p in c["pads"]:
            pad_of[f"{c['des']}.{p['n']}"] = (p, (cx, cy), c)

    # which terminals to field
    targets = list(a.only)
    if a.all:
        for key, (p, _, c) in pad_of.items():
            if p.get("net") not in regions or key in targets:
                continue
            # a tab is for a terminal that CARRIES something. Every pad with two
            # vias is not that: a 12 mA divider leg had picked up a second drop
            # and would have been given a copper tab (2026-09-19).
            if need.get(key, 0.0) / max(a.factor, 1e-9) >= a.min_amps:
                targets.append(key)
    # terminal GROUPS: adjacent same-net pads of one part are one terminal, and
    # the copper joining them is the point -- a 2.1 A VBAT pair wants one tab,
    # not a stub off each pad (user, 2026-09-20).
    grp = {}
    for spec in a.group:
        members = [m.strip() for m in spec.split("+") if m.strip()]
        members = [m for m in members if m in pad_of]
        if len(members) < 2:
            print(f"  group {spec}: needs two known pads -- ignored")
            continue
        nets = {pad_of[m][0].get("net") for m in members}
        if len(nets) != 1:
            print(f"  group {spec}: pads are on different nets {sorted(nets)} -- ignored")
            continue
        grp[members[0]] = members
        for m in members[1:]:
            if m in targets:
                targets.remove(m)
        if members[0] not in targets:
            targets.append(members[0])
    targets = [t for t in targets if t in pad_of]

    plan = {"name": f"padfield {a.board}", "fills": [], "vias": [], "delete": []}
    print(f"padfield {a.board}: {len(targets)} terminal(s), one {dia} mm via = "
          f"{per_via:.2f} A, factor {a.factor}\n")

    for key in sorted(targets):
        p, (ccx, ccy), comp = pad_of[key]
        net = p.get("net")
        # THE TAB LIVES ON THE PAD'S OWN LAYER (a bottom-side terminal's tab on
        # TOP would join its vias to nothing -- stratos2-pdb 2026-10-08).
        lay = 2 if comp.get("layer") == 2 else 1
        px, py = p["at_mm"]
        if net not in regions:
            print(f"  {key:<8} {net}: no region on this net -- skipped")
            continue
        polys = regions[net]
        g = min(geom["pads"], key=lambda q: math.hypot(q["x"] - px, q["y"] - py))
        hx, hy = ((g["hx"], g["hy"]) if math.hypot(g["x"] - px, g["y"] - py) < 0.05
                  else (p["w_mm"] / 2, p["h_mm"] / 2))
        owns = [(px, py)]
        seeds = None
        members = grp.get(key)
        if members:
            # the terminal is the UNION of its pads: root extent, centre and
            # current all come from the whole group
            boxes = []
            for m in members:
                mp = pad_of[m][0]
                mx, my = mp["at_mm"]
                mg = min(geom["pads"], key=lambda q: math.hypot(q["x"] - mx, q["y"] - my))
                if math.hypot(mg["x"] - mx, mg["y"] - my) < 0.05:
                    boxes.append((mg["x"] - mg["hx"], mg["y"] - mg["hy"],
                                  mg["x"] + mg["hx"], mg["y"] + mg["hy"]))
                else:
                    boxes.append((mx - mp["w_mm"] / 2, my - mp["h_mm"] / 2,
                                  mx + mp["w_mm"] / 2, my + mp["h_mm"] / 2))
                owns.append((mx, my))
            x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
            x1 = max(b[2] for b in boxes); y1 = max(b[3] for b in boxes)
            px, py = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            hx, hy = (x1 - x0) / 2.0, (y1 - y0) / 2.0
            seeds = [(pad_of[m][0]["at_mm"][0], pad_of[m][0]["at_mm"][1]) for m in members]
            owns = list({(round(o[0], 3), round(o[1], 3)) for o in owns})
            print(f"  {key:<8} grouped with {', '.join(members[1:])}: one terminal "
                  f"{2*hx:.2f} x {2*hy:.2f} mm")
        # THE BUDGET DECIDES THE VIA COUNT -- there is no floor of two. A pad
        # that needs 0.4 A gets ONE 0.9 A via; giving it two is 4x its actual
        # current and reads as over-engineering, which is exactly how it looked
        # (user, 2026-09-19: "some of the boxes look a little larger than
        # needed, ensure you're not over-engineering anything").
        want_a = need.get(key, 0.0)
        n = max(1, math.ceil(want_a / per_via))
        # a THROUGH-HOLE pad is already in the plane: its barrel is the drop.
        if any(q.get("hole") and math.hypot(q["x"] - px, q["y"] - py) < 0.05
               for q in geom["pads"]):
            print(f"  {key:<8} {net:<10} through-hole: the barrel IS the drop -- skipped")
            continue

        # THIS TERMINAL'S OWN DROPS, by the stub CHAIN and not by a radius: the
        # cap next door can have its via 1.36 mm away, and a radius sweep would
        # delete it and orphan that pad (C26 sat that close to C29).
        # Seed the stub chain from EVERY pad of the terminal. Seeded from the
        # group's centroid alone it found U5.34's tab and missed the three
        # diagonals hanging off U5.35, which are the copper being replaced.
        start = list(seeds) if seeds else [(px, py)]
        chain_pts, frontier = list(start), list(start)
        chain_segs = []
        # A DROP STUB ENDS AT A VIA. Following every short same-net segment
        # instead walked the RP2350's real +1V1 feed -- five chained 2.4 mm
        # segments from L1.2 back to the DVDD pin -- and deleted it (2026-09-19).
        # A segment whose far end is not a via is a route, and routes are not ours.
        via_pts = [(v["x"], v["y"]) for v in geom["vias"] if v["net"] == net]
        at_via = lambda q: any(math.hypot(q[0] - w[0], q[1] - w[1]) < 0.12 for w in via_pts)
        stubs = [sg for sg in geom["segs"]
                 if sg.get("net") == net and sg.get("layer") == lay
                 and math.dist(tuple(sg["a"]), tuple(sg["b"])) <= 3.0
                 and (at_via(tuple(sg["a"])) or at_via(tuple(sg["b"])))]
        for _ in range(4):
            nxt = []
            for pt in frontier:
                for sg in stubs:
                    a_, b_ = tuple(sg["a"]), tuple(sg["b"])
                    for e1, e2 in ((a_, b_), (b_, a_)):
                        if (math.dist(e1, pt) < 0.12 and at_via(e2)
                                and all(math.dist(e2, q) >= 0.12 for q in chain_pts)):
                            chain_pts.append(e2)
                            nxt.append(e2)
                            if sg not in chain_segs:
                                chain_segs.append(sg)
            frontier = nxt
            if not frontier:
                break
        mine = [v for v in geom["vias"] if v["net"] == net
                and any(math.hypot(v["x"] - q[0], v["y"] - q[1]) < 0.12 for q in chain_pts)]
        # a tab this pad already has: its vias hang off no stub, so the chain
        # never sees them. Re-running padfield must REPLACE a tab, not stack on it.
        old_tabs = [f for f in geom.get("fills", [])
                    if f["net"] == net
                    and abs(f["cx"] - px) <= f["hx"] + hx + 0.6
                    and abs(f["cy"] - py) <= f["hy"] + hy + 0.6]
        for f in old_tabs:
            for v in geom["vias"]:
                if (v["net"] == net and abs(v["x"] - f["cx"]) <= f["hx"] + 0.1
                        and abs(v["y"] - f["cy"]) <= f["hy"] + 0.1
                        and v not in mine):
                    mine.append(v)
        skip = {(v["x"], v["y"]) for v in mine}
        reach = max(2.0, math.hypot(hx, hy) + 1.5)
        gsub = {"pads": geom["pads"],
                "segs": [s for s in geom["segs"] if s not in chain_segs],
                "vias": [v for v in geom["vias"] if (v["x"], v["y"]) not in skip]}
        empty = {"segs": [], "vias": []}

        # NEVER take copper away -- but DO tidy the drawing. A terminal that
        # already has enough vias keeps that many; they are simply re-laid in a
        # row under one tab, which is the whole point (the pads the user objected
        # to were exactly the ones that already had two vias, drawn as two stubs
        # at two angles and two widths).
        # An ARRAY is counted IN THE PAD, not along the stubs: a thermal array
        # is bonded by the copper, not by stubs, so the chain walk saw 2 of
        # U3.4's 9 and would have re-laid the regulator's thermal array as a row.
        in_pad = [v for v in geom["vias"] if v["net"] == net
                  and abs(v["x"] - px) <= hx + 0.3 and abs(v["y"] - py) <= hy + 0.3]
        # The "already has many vias, leave it" half of this guard counts along
        # the STUBS, and across a two-pad terminal those add up on their own --
        # U5's VBAT pair reached 5 between them and was mistaken for an array.
        # An explicit --group is a statement of intent, so there only the true
        # array signature counts: vias INSIDE the pad.
        many = len(in_pad) > 4 if members else (len(mine) > 4 or len(in_pad) > 4)
        if many:
            print(f"  {key:<8} {net:<10} {max(len(mine), len(in_pad))} vias: "
                  f"a deliberate array, left alone")
            continue
        # "never take copper away" protects what the DESIGN put here -- not what
        # a previous padfield run did. Inheriting our own count perpetuates
        # whatever it got wrong: a 0.4 A terminal kept the two vias an earlier
        # pass gave it and no re-run could ever bring it back to one.
        ours = {(v["x"], v["y"]) for f in old_tabs for v in geom["vias"]
                if abs(v["x"] - f["cx"]) <= f["hx"] + 0.1
                and abs(v["y"] - f["cy"]) <= f["hy"] + 0.1}
        protected = [v for v in mine if (v["x"], v["y"]) not in ours]
        n = max(n, len(protected))

        # A TAB IS FOR A TERMINAL THAT NEEDS MORE THAN ONE VIA. With one via the
        # right drawing is a single pad-width stub -- which is what powervias
        # already makes -- and a rectangle round it is decoration.
        if n < 2:
            if old_tabs:
                print(f"  {key:<8} {net:<10} needs 1 via ({want_a:.2f} A): tab removed, "
                      f"a single pad-width stub is the right drawing")
                plan["delete"].append({
                    "pad": key, "net": net,
                    "vias": [[round(v["x"], 4), round(v["y"], 4)] for v in mine],
                    "segs": [[[round(sg["a"][0], 4), round(sg["a"][1], 4)],
                              [round(sg["b"][0], 4), round(sg["b"][1], 4)]] for sg in chain_segs],
                    "fills": [[round(f["cx"], 4), round(f["cy"], 4)] for f in old_tabs]})
                plan.setdefault("detabbed", []).append(key)
            continue

        best = None
        ax, ay = px - ccx, py - ccy
        dirs = sorted(DIRS, key=lambda d: -(d[0] * ax + d[1] * ay) / (math.hypot(*d) or 1))
        for dx, dy in dirs:
            if dx and dy:                    # a tab is orthogonal, never diagonal
                continue
            L = math.hypot(dx, dy)
            ux, uy = dx / L, dy / L
            sx, sy = -uy, ux
            ext = abs(ux) * hx + abs(uy) * hy       # pad half-extent along the exit
            across = abs(sx) * hx + abs(sy) * hy    # pad half-extent across it
            d0 = ext + r + R_VP + a.margin
            pitch = dia + a.gap
            # A TAB IS NEVER WIDER THAN ITS PAD. It reads as an extension of the
            # pad; grown past it, it reads as a blob -- a 0402's 0.5 mm pad had
            # been given a 2.05 mm tab, 9x its area, for 0.3 A. So fit as many
            # vias ACROSS as the pad's own width allows and put the rest BEHIND
            # them, along the exit.
            k = int((2 * across - 2 * a.edge - dia) // pitch) + 1
            k = max(1, min(n, k))
            ranks = math.ceil(n / k)
            span = (k - 1) * pitch
            vias, bad = [], None
            for i in range(n):
                col, rank = i % k, i // k
                off = -span / 2 + col * pitch
                d = d0 + rank * pitch
                vx, vy = px + ux * d + sx * off, py + uy * d + sy * off
                if not any(point_in_poly(vx, vy, pp)
                           and dist_to_poly_edge(vx, vy, pp) >= a.inset for pp in polys):
                    bad = "a via falls outside the region"
                    break
                ok, why = via_ok(vx, vy, r, net, gsub, empty)
                if not ok:
                    bad = why
                    break
                # via_ok judges FOREIGN copper only; hole-to-hole is net-blind,
                # so a same-net via 0.3 mm away is still a DRC error (it was).
                clash = next((w for w in gsub["vias"]
                              if math.hypot(vx - w["x"], vy - w["y"]) - r - w["r"]
                              < R_VV - EPS_QUANT), None)
                if clash:
                    bad = f"hole-to-hole with a same-net via at ({clash['x']:.2f},{clash['y']:.2f})"
                    break
                vias.append((vx, vy))
            if bad:
                continue
            # the tab: from just inside the pad, out past the last rank,
            # tapered from the pad's own width to what the field needs
            near = ext - 0.15                      # overlap the pad so it bonds
            far = d0 + (ranks - 1) * pitch + r + a.edge
            half_field = min(across, span / 2 + r + a.edge)
            pts = tab_profile(px, py, ux, uy, near, ext, far, across, half_field, a.chamfer)
            if members:
                # A GROUPED terminal must also BOND its pads: the profile grows
                # outward from the terminal's edge and would otherwise leave the
                # gap between the two pads bare, which is the whole complaint.
                from shapely.geometry import box as _bx                # noqa: PLC0415
                merged = Polygon(pts).union(_bx(px - hx, py - hy, px + hx, py + hy))
                if merged.geom_type != "Polygon" or not merged.is_valid:
                    merged = merged.buffer(0)
                if merged.geom_type == "Polygon":
                    pts = [(round(x, 4), round(y, 4))
                           for x, y in merged.exterior.coords[:-1]]
            ok, why = poly_ok(pts, net, gsub, skip, layer=lay, own=owns)
            if not ok:
                bad = "tab: " + why
                continue
            best = (vias, pts, (ux, uy))
            break

        if not best:
            print(f"  {key:<8} {net:<10} NO FIELD FITS ({bad}); keeping its stubs")
            continue
        vias, pts, _ = best
        shape = Polygon(pts)
        bxs = [q[0] for q in pts]; bys = [q[1] for q in pts]
        bx, by = (max(bxs) + min(bxs)) / 2, (max(bys) + min(bys)) / 2
        print(f"  {key:<8} {net:<10} tab {max(bxs) - min(bxs):.2f} x {max(bys) - min(bys):.2f} mm, "
              f"{shape.area:.2f} mm2 ({shape.area / (4 * hx * hy):.2f}x the pad), "
              f"{len(pts)} corners, {len(vias)} via(s) = {len(vias) * per_via:.2f} A"
              + (f" vs {want_a:.2f} A needed" if want_a else "")
              + (f"; replaces {len(mine)} via(s)" if mine else ""))
        plan["delete"].append({
            "pad": key, "net": net,
            "vias": [[round(v["x"], 4), round(v["y"], 4)] for v in mine],
            "segs": [[[round(sg["a"][0], 4), round(sg["a"][1], 4)],
                      [round(sg["b"][0], 4), round(sg["b"][1], 4)]] for sg in chain_segs],
            "fills": [[round(f["cx"], 4), round(f["cy"], 4)] for f in old_tabs]})
        for vx, vy in vias:
            plan["vias"].append({"net": net, "at": [round(vx, 4), round(vy, 4)],
                                 "drill": drill, "diameter": dia})
        plan["fills"].append({"net": net, "layer": "BOTTOM" if lay == 2 else "TOP", "pad": key,
                              "points": [[q[0], q[1]] for q in pts]})
        # keep the running geometry honest for the next terminal
        geom["vias"] = [v for v in geom["vias"] if (v["x"], v["y"]) not in skip]
        for vx, vy in vias:
            geom["vias"].append({"net": net, "x": vx, "y": vy, "r": r})

    out = os.path.join(ROOT, ".tmp", f"padfield-{a.board}.plan.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(plan, open(out, "w", encoding="utf-8"), indent=1)
    print(f"\n{len(plan['fills'])} tab(s), {len(plan['vias'])} via(s) -> {out}")
    if not a.apply or not (plan["fills"] or plan["delete"]):
        print("dry run -- add --apply to draw" if not a.apply else "nothing to do")
        return 0

    from coppergen import checkpoint, mil
    ck = checkpoint(f"padfield {a.board}")
    print(f"checkpoint {ck}")

    js = f"""
const dels = {json.dumps(plan['delete'])};
const vias = {json.dumps(plan['vias'])};
const fills = {json.dumps(plan['fills'])};
const M = 0.0254;
let killedV = 0, killedS = 0, killedF = 0, madeV = 0, madeF = 0;
const hit = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]) < 0.12;
for (const d of dels) {{
  for (const pass of [0, 1]) {{
    for (const l of await eda.pcb_PrimitiveLine.getAll(d.net)) {{
      if (l.getState_Layer() !== 1) continue;
      const a1 = [l.getState_StartX() * M, l.getState_StartY() * M];
      const b1 = [l.getState_EndX() * M, l.getState_EndY() * M];
      const match = d.segs.some(sg => (hit(a1, sg[0]) && hit(b1, sg[1]))
                                   || (hit(a1, sg[1]) && hit(b1, sg[0])));
      if (!match) continue;
      if (pass === 0) {{ try {{ await eda.pcb_PrimitiveLine.modify(l.getState_PrimitiveId(), {{primitiveLock: false}}); }} catch (e) {{}} }}
      else {{ await eda.pcb_PrimitiveLine.delete(l.getState_PrimitiveId()); killedS++; }}
    }}
    for (const v of await eda.pcb_PrimitiveVia.getAll()) {{
      if ((v.getState_Net() || '') !== d.net) continue;
      const at = [v.getState_X() * M, v.getState_Y() * M];
      if (!d.vias.some(q => hit(at, q))) continue;
      if (pass === 0) {{ try {{ await eda.pcb_PrimitiveVia.modify(v.getState_PrimitiveId(), {{primitiveLock: false}}); }} catch (e) {{}} }}
      else {{ await eda.pcb_PrimitiveVia.delete(v.getState_PrimitiveId()); killedV++; }}
    }}
  }}
  for (const f of await eda.pcb_PrimitiveFill.getAll()) {{
    if ((f.getState_Net() || '') !== d.net) continue;
    let src = null; try {{ src = f.getState_ComplexPolygon().getSource(); }} catch (e) {{ continue; }}
    const xs = [], ys = [];
    for (let i = 0; i < src.length - 1; i++) {{
      if (typeof src[i] === 'number' && typeof src[i + 1] === 'number') {{ xs.push(src[i] * M); ys.push(src[i + 1] * M); i++; }}
    }}
    if (!xs.length) continue;
    const c = [(Math.max(...xs) + Math.min(...xs)) / 2, (Math.max(...ys) + Math.min(...ys)) / 2];
    if (!(d.fills || []).some(q => Math.hypot(c[0] - q[0], c[1] - q[1]) < 0.2)) continue;
    await eda.pcb_PrimitiveFill.delete(f.getState_PrimitiveId()); killedF++;
  }}
}}
for (const v of vias) {{
  const p = await eda.pcb_PrimitiveVia.create(v.net, v.at[0] / M, v.at[1] / M,
      v.drill / M, v.diameter / M, undefined, null, null, true);
  if (p) madeV++;
}}
for (const f of fills) {{
  const src = [];
  for (let i = 0; i < f.points.length; i++) {{
    const [x, y] = f.points[i];
    if (i === 0) {{ src.push(x / M, y / M, 'L'); }} else {{ src.push(x / M, y / M); }}
  }}
  src.push(f.points[0][0] / M, f.points[0][1] / M);
  const poly = eda.pcb_MathPolygon.createComplexPolygon(src);
  if (!poly) continue;
  const prim = await eda.pcb_PrimitiveFill.create(f.layer === 'BOTTOM' ? 2 : 1, poly, f.net);
  if (prim) madeF++;
}}
return {{killedV, killedS, killedF, madeV, madeF}};"""
    res = exj(js, timeout=300)
    print(f"deleted {res.get('killedV')} via(s), {res.get('killedS')} stub(s) and "
          f"{res.get('killedF')} old tab(s); created {res.get('madeV')} via(s) and "
          f"{res.get('madeF')} tab(s)")
    print("now: Tools > Copper Manager > Rebuild All, then planecheck and DRC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
