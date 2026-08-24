#!/usr/bin/env python3
"""pcbopt.py -- local placement improvement against the ROUTING objective.

pcblayout.py solves inside a block and pcbfloor.py arranges blocks as rigid
bodies; both need a coordinate-free pcbplan.json. This one improves a placement
that already exists on the board -- the case where a human has hand-placed and
locked part of it and the rest has drifted into a tangle.

The objective is the one that predicts routing effort, not area:

    cost = HPWL  +  CROSS_W * (rat's-nest crossings)  +  DECAP_W * (decap pull)

Crossings are the term that matters here. A crossing is a topological conflict
the router must resolve with a via pair or a detour, so a placement with the
same wirelength but fewer crossings is strictly easier to route. HPWL alone
does not see them (verified on stratos2: 285 crossings over 186 MST edges at a
perfectly reasonable 1825 mm HPWL).

HARD constraints, never traded against cost:
  * a LOCKED part never moves -- it is a human placement (the pcbplace lock
    contract), and locked parts are obstacles for everything else
  * no courtyard overlap
  * inside the board outline, with an edge margin
  * a decoupling cap stays within --decap-max of the IC pin it serves

TRANSLATION ONLY. Rotation would need pcbmetrics' fitted transform to re-place
pads correctly, and stacking an unverified rotation convention underneath a
placement change is how you get a board that scores well and is wrong. Rotation
advice is reported by routability.py and applied separately, with a read-back.

  python pcbopt.py --board <b>                     # dry run + before/after
  python pcbopt.py --board <b> --out plan.json     # write a pcbplace plan
  python pcbopt.py --board <b> --passes 6 --radius 6

Then: pcbplace.py <plan> --apply, and re-score with placescore + routability.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import pathlib
import random
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import placescore as _ps  # noqa: E402
from edabridge import preflight  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PLANE_PADS = 40
CROSS_W = 8.0      # mm of wirelength one crossing is worth trading away
DECAP_W = 40.0     # penalty per mm a decoupling cap sits beyond its target
# Overlap is a PENALTY, not a hard reject. Hard-rejecting only stops a move
# from CREATING an overlap -- a part that is already overlapping (e.g. after a
# human drags a locked connector onto it) keeps its bad position forever,
# because its base is never tested. At this weight no real wirelength saving
# can buy even a hundredth of a mm^2.
OVERLAP_W = 2000.0
# Edge-to-edge gap left between the members of a rigid placement group. Small
# on purpose: the point of a group is that its members are close and matched.
GROUP_GAP = 0.15


def build(snap, margin):
    courts, _src = _ps.courtyards(snap, margin)
    # The REAL outline, origin-relative, for the parts we have measured one
    # for. The box stays the broad phase (it is what the search grid is
    # indexed on); this is the narrow phase, and it is what lets a passive
    # nestle against a round or L-shaped package instead of against the
    # rectangle circumscribing it. BT1's CR2032 holder is the case that
    # forced it: 425 mm2 of real plastic inside a 572 mm2 box, so a quarter
    # of the keep-out the solver defended was empty air.
    shapes, _n = _ps.keepout_shapes(snap, margin, courts)
    comps = {}
    for c in snap["components"]:
        if c["des"] not in courts:
            continue
        box = courts[c["des"]][0]
        ax, ay = c["at_mm"]
        poly = None
        g = shapes.get(c["des"])
        if g is not None:
            try:
                from shapely.affinity import translate as _tr
                poly = _tr(g, xoff=-ax, yoff=-ay)
            except Exception:                      # noqa: BLE001
                poly = None
        comps[c["des"]] = {
            "des": c["des"], "at": [ax, ay], "lock": bool(c.get("lock")),
            # courtyard as a half-extent around the component ORIGIN, so a pure
            # translation moves it rigidly with the pads
            "hb": [box[0] - ax, box[1] - ay, box[2] - ax, box[3] - ay],
            "poly": poly,
            "pads": [(p["net"], p["at_mm"][0] - ax, p["at_mm"][1] - ay)
                     for p in c["pads"]],
            # pin NUMBER kept separately: a placement-intent proximity may
            # anchor on one pin (VREG_VIN is pin 49; +3V3 is on six pins), and
            # the (net, dx, dy) tuple above cannot express that.
            "pinpads": [(str(p.get("n")), p["net"],
                         p["at_mm"][0] - ax, p["at_mm"][1] - ay)
                        for p in c["pads"]],
        }
    return comps


def _true_overlap(ca, at_a, cb):
    """Outline overlap area of two parts whose BOXES already overlap.

    Falls back to the box area whenever either outline is unknown, so this
    can only ever shrink a reported overlap towards the truth -- never
    invent clearance we have not measured.
    """
    pa, pb = ca.get("poly"), cb.get("poly")
    if pa is None or pb is None:
        return None
    from shapely.affinity import translate as _tr
    ga = _tr(pa, xoff=at_a[0], yoff=at_a[1])
    gb = _tr(pb, xoff=cb["at"][0], yoff=cb["at"][1])
    try:
        return ga.intersection(gb).area
    except Exception:                              # noqa: BLE001
        return None


def net_index(comps):
    nets = collections.defaultdict(list)   # net -> [(des, dx, dy)]
    for d, c in comps.items():
        for net, dx, dy in c["pads"]:
            if net:
                nets[net].append((d, dx, dy))
    return {n: v for n, v in nets.items() if 1 < len(v) <= PLANE_PADS}


def pts_of(net_pads, comps):
    return [(comps[d]["at"][0] + dx, comps[d]["at"][1] + dy)
            for d, dx, dy in net_pads]


def hpwl(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (max(xs) - min(xs)) + (max(ys) - min(ys))


def mst_of(pts):
    uniq = sorted(set(pts))
    return [(uniq[i], uniq[j]) for i, j, _d in _ps.mst_edges(uniq)]


def all_edges(nets, comps):
    out = {}
    for n, pads in nets.items():
        out[n] = mst_of(pts_of(pads, comps))
    return out


def count_crossings(edges):
    """Every crossing pair between edges of DIFFERENT nets, counted once."""
    items = [(n, _boxed(e)) for n, e in edges.items()]
    tot = 0
    for i, (na, ea) in enumerate(items):
        for nb, eb in items[i + 1:]:
            if na == nb:
                continue
            tot += _pairs(ea, eb)
    return tot


def _boxed(e):
    """[(a, b, minx, miny, maxx, maxy)] -- segments with their bounds cached."""
    return [(a, b, min(a[0], b[0]), min(a[1], b[1]),
             max(a[0], b[0]), max(a[1], b[1])) for a, b in e]


def _pairs(ea, eb):
    n = 0
    for a, b, ax0, ay0, ax1, ay1 in ea:
        for c, d, bx0, by0, bx1, by1 in eb:
            # bounding boxes must overlap before an intersection is possible;
            # this rejects the large majority for four comparisons instead of
            # the full orientation test
            if ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0:
                continue
            if _ps._intersects(a, b, c, d):
                n += 1
    return n


def crossings_touching(edges, mine, boxed=None):
    """Crossings where at least one edge belongs to a net in `mine`.

    This is the only term that changes when one part moves, so the inner loop
    scores it instead of the whole board. Pairs with BOTH nets in `mine` are
    counted once, matching count_crossings. `boxed` caches the bounds of the
    nets that are NOT moving, which is almost all of them.
    """
    tot = 0
    mines = [(n, _boxed(edges[n])) for n in mine if n in edges]
    for i, (na, ea) in enumerate(mines):
        for nb, eb in mines[i + 1:]:
            tot += _pairs(ea, eb)
        for nb, eb in boxed.items():
            if nb in mine:
                continue
            tot += _pairs(ea, eb)
    return tot


def overlaps(comps, des, at, exclude_self=True):
    c = comps[des]
    ax, ay = at
    a = (ax + c["hb"][0], ay + c["hb"][1], ax + c["hb"][2], ay + c["hb"][3])
    for d2, o in comps.items():
        if exclude_self and d2 == des:
            continue
        ox, oy = o["at"]
        b = (ox + o["hb"][0], oy + o["hb"][1], ox + o["hb"][2], oy + o["hb"][3])
        if _ps.rect_overlap(a, b) > 1e-9:
            true = _true_overlap(c, at, o)
            if true is not None and true <= 1e-9:
                continue          # boxes touch, packages do not
            return d2
    return None


def build_groups(cfg, comps, nets):
    """Rigid placement groups -> {gid: {members, rel}} with `rel` the IDEAL
    offset of each member from the group anchor.

    A per-part optimiser cannot discover these. It scores each part on its own
    net cost, so the two series resistors of a differential pair drift apart
    and the pair has to split and rejoin -- R_USBP/R_USBN ended up 7.6 mm
    apart. The fix is structural, not a weight: the group moves as ONE body.

    For `diffpair_series` the ideal geometry is derived, not hand-placed: take
    each member's travel direction (centroid of its downstream pads minus
    centroid of its upstream pads), average it over the group, and lay the
    members out along the PERPENDICULAR at +/- separation/2. That is
    side-by-side, square to the direction of travel, equal distance along it.
    """
    out = {}
    for g in ((cfg.get("placement_groups") or {}).get("groups") or []):
        mem = [m for m in g["members"] if m in comps]
        if len(mem) < 2:
            continue
        # travel direction of the group
        vx = vy = 0.0
        for m in mem:
            here = comps[m]["at"]
            far = []
            for net, _dx, _dy in comps[m]["pads"]:
                if net not in nets:
                    continue
                for d2, ddx, ddy in nets[net]:
                    if d2 in mem:
                        continue
                    far.append((comps[d2]["at"][0] + ddx,
                                comps[d2]["at"][1] + ddy))
            if len(far) >= 2:
                # crude but sufficient: the spread of the far endpoints IS the
                # axis the signal runs along
                xs = [q[0] for q in far]
                ys = [q[1] for q in far]
                vx += max(xs) - min(xs)
                vy += max(ys) - min(ys)
            del here
        n = math.hypot(vx, vy)
        if n < 1e-6:
            ux, uy = 1.0, 0.0
        else:
            ux, uy = vx / n, vy / n
        px, py = -uy, ux                       # perpendicular to travel
        # Separation is DERIVED from the courtyards, with the declared value
        # only as a floor. Hardcoding 1.0 mm put two 0402s (courtyard ~2.0 x
        # 1.15 mm) permanently on top of each other: the group then carried a
        # fixed overlap penalty wherever it went, which made its position
        # irrelevant and drove board overlap UP from 1.93 to 2.57 mm2.
        # Project each member's courtyard onto the perpendicular and take the
        # widest, so the members sit shoulder to shoulder with a real gap.
        span = 0.0
        for m in mem:
            hb = comps[m]["hb"]
            span = max(span, abs(px) * (hb[2] - hb[0])
                       + abs(py) * (hb[3] - hb[1]))
        sep = max(float(g.get("separation_mm", 0.0)), span + GROUP_GAP)
        rel = {}
        for i, m in enumerate(sorted(mem)):
            k = (i - (len(mem) - 1) / 2.0) * sep
            rel[m] = (px * k, py * k)
        out[g["id"]] = {"members": sorted(mem), "rel": rel,
                        "axis": (ux, uy), "sep": round(sep, 3)}
    return out


INTENT_W = 400.0        # mm of wirelength one mm of intent violation is worth
# A satellite exists to serve ONE pin, and pcbplan.json records which. Without
# this term pcbopt has only the DECAP rule -- "near any pin of its IC on that
# rail" -- which is trivially satisfiable and says nothing about series
# resistors, ferrites, TVS diodes or filter caps. Measured 2026-08-24: an
# intent-aware but serves-blind run bought 71 fewer crossings and paid for it
# by scattering satellites, servescheck excess 31.7 -> 150.6 mm and passives
# in a run 50% -> 36%. That is exactly the "randomly placed, no placement
# philosophy" the user objected to, produced by an optimiser doing its job on
# an objective missing a constraint.
SERVES_W = 40.0         # penalty per mm a satellite sits beyond its pin
SERVES_FREE = 2.0       # mm it may sit from its served pin for free


def load_serves(board, comps):
    """{satellite: (host, pin)} from pcbplan.json -- the declared assignment."""
    f = HERE.parents[1] / "boards" / board / "pcbplan.json"
    if not f.is_file():
        return {}
    try:
        plan = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    out = {}
    for b in plan.get("blocks", []):
        for q in b.get("parts", []):
            sv = q.get("serves")
            if not sv or q["id"] not in comps:
                continue
            host, _, pin = sv.partition(".")
            if host in comps:
                out[q["id"]] = (host, pin)
    return out


def serves_cost(assign, comps, free=SERVES_FREE):
    """Total mm satellites sit beyond `free` from the pin they serve."""
    tot = 0.0
    for des, (host, pin) in assign.items():
        c, h = comps.get(des), comps.get(host)
        if not c or not h:
            continue
        tgt = [(h["at"][0] + dx, h["at"][1] + dy)
               for n, _nt, dx, dy in h["pinpads"] if n == pin]
        if not tgt:
            continue
        net = next((nt for n, nt, _dx, _dy in h["pinpads"] if n == pin), None)
        live = [(c["at"][0] + dx, c["at"][1] + dy)
                for nt, dx, dy in c["pads"] if nt == net]
        if not live:
            continue
        d = min(math.dist(q, tgt[0]) for q in live)
        if d > free:
            tot += d - free
    return tot


def load_intent(board, comps):
    """placement-intent.json as (kind, a, b, limit, net, pin) tuples.

    WHY THIS EXISTS. Until 2026-08-24 pcbopt optimised HPWL + crossings +
    decap-pull + overlap and knew NOTHING about placement-intent.json. So it
    was free to destroy exactly the placements the domain rules exist to
    protect -- and it did: on the first run against a good board it moved
    C_1V1, the buck OUTPUT capacitor, 12.81 mm away from L_VREG (rule
    BUCK-OUTPUT-CAP wants <= 2.5 mm) because its decap term happily pairs
    C_1V1 with U1's +1V1 pins, and it slid U14 to 3.88 mm from the antenna
    bias-T against RF-ANTENNA-CHAIN's 5.0 mm.

    A cost function that cannot see a constraint will trade it away for
    anything at all. The gate would have caught both AFTER the fact; the
    point of putting them in the objective is that the search never proposes
    them.
    """
    f = HERE.parents[1] / "boards" / board / "placement-intent.json"
    if not f.is_file():
        return []
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return []
    out = []
    for r in d.get("proximities", []):
        a_, b_ = r.get("from"), r.get("to")
        if a_ in comps and b_ in comps:
            out.append(("close", a_, b_, float(r.get("max_mm", 0)),
                        r.get("net"), r.get("pin"), r.get("id", "?")))
    for r in d.get("separations", []):
        froms = r.get("from") if isinstance(r.get("from"), list) else [r.get("from")]
        tos = r.get("to") if isinstance(r.get("to"), list) else [r.get("to")]
        for a_ in froms:
            for b_ in tos:
                if a_ in comps and b_ in comps:
                    out.append(("apart", a_, b_, float(r.get("min_mm", 0)),
                                None, None, r.get("id", "?")))
    return out


def _pad_at(comps, des, net, pin):
    """Absolute pad coords of `des` on `net`, or the single pad `pin`."""
    c = comps.get(des)
    if not c:
        return []
    ax, ay = c["at"]
    if pin is not None:
        return [(ax + dx, ay + dy) for n, _nt, dx, dy in c["pinpads"]
                if n == str(pin)]
    if net:
        return [(ax + dx, ay + dy) for nt, dx, dy in c["pads"] if nt == net]
    return [(ax, ay)]


def intent_cost(rules, comps):
    """Total mm by which the placement violates its declared domain rules."""
    tot = 0.0
    for kind, a_, b_, lim, net, pin, _rid in rules:
        if kind == "close":
            pa = _pad_at(comps, a_, net, pin)
            pb = _pad_at(comps, b_, net, None)
            if not pa or not pb:
                continue
            d = min(math.dist(p, q) for p in pa for q in pb)
            if d > lim:
                tot += d - lim
        else:
            ca, cb_ = comps.get(a_), comps.get(b_)
            if not ca or not cb_:
                continue
            # COURTYARD gap, not centre distance -- placescore's separations
            # gate measures box-to-box, and an optimiser that measures the
            # same rule differently will happily "satisfy" its own version
            # while the gate still fails. Centre distance read 0.0 mm of
            # violation on a board placescore was warning about.
            ax0, ay0 = ca["at"][0] + ca["hb"][0], ca["at"][1] + ca["hb"][1]
            ax1, ay1 = ca["at"][0] + ca["hb"][2], ca["at"][1] + ca["hb"][3]
            bx0, by0 = cb_["at"][0] + cb_["hb"][0], cb_["at"][1] + cb_["hb"][1]
            bx1, by1 = cb_["at"][0] + cb_["hb"][2], cb_["at"][1] + cb_["hb"][3]
            gx = max(ax0 - bx1, bx0 - ax1, 0.0)
            gy = max(ay0 - by1, by0 - ay1, 0.0)
            d = math.hypot(gx, gy)
            if d < lim:
                tot += lim - d
    return tot


def decap_targets(comps, planes):
    """{cap: (rail, [own pad offsets], [(ic, dx, dy) candidates])}

    MIRRORS placescore's rule exactly -- designator starts with C, exactly two
    netted pads, exactly one of them not a plane, and the partner is the
    NEAREST part with >=4 pads on that rail, measured pad-to-pad. Matching it
    matters: an earlier version of this used its own looser rule, paired 19
    caps where placescore pairs 49, and the 30 it missed were free for HPWL to
    drag across the board -- C_LEDB went from 4.79 mm to 13.31 mm from LED1
    while the optimiser reported an improvement.
    """
    rail_pads = collections.defaultdict(list)
    for d, c in comps.items():
        for net, dx, dy in c["pads"]:
            if net:
                rail_pads[net].append((d, len(c["pads"]), dx, dy))
    out = {}
    for d, c in comps.items():
        if not d.upper().startswith("C"):
            continue
        netted = [p for p in c["pads"] if p[0]]
        if len(netted) != 2:
            continue
        rail = [p for p in netted if p[0] not in planes]
        if len(rail) != 1:
            continue
        net = rail[0][0]
        mine = [(dx, dy) for nn, dx, dy in c["pads"] if nn == net]
        cands = [(dd, dx, dy) for dd, npads, dx, dy in rail_pads[net]
                 if dd != d and npads >= 4]
        if mine and cands:
            out[d] = (net, mine, cands)
    return out


def decap_cost(comps, decaps, dmax):
    pen = 0.0
    for cap, (_net, mine, cands) in decaps.items():
        cx, cy = comps[cap]["at"]
        here = [(cx + dx, cy + dy) for dx, dy in mine]
        best = min(math.dist((comps[dd]["at"][0] + dx,
                              comps[dd]["at"][1] + dy), h)
                   for dd, dx, dy in cands for h in here)
        if best > dmax:
            pen += best - dmax
    return pen


def overlap_area(comps, des):
    """Total courtyard overlap this part is in, mm^2."""
    c = comps[des]
    ax, ay = c["at"]
    a = (ax + c["hb"][0], ay + c["hb"][1], ax + c["hb"][2], ay + c["hb"][3])
    tot = 0.0
    for d2, o in comps.items():
        if d2 == des:
            continue
        ox, oy = o["at"]
        b = (ox + o["hb"][0], oy + o["hb"][1], ox + o["hb"][2], oy + o["hb"][3])
        ov = _ps.rect_overlap(a, b)
        if ov <= 1e-9:
            continue
        true = _true_overlap(c, (ax, ay), o)
        tot += ov if true is None else true
    return tot


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src")
    ap.add_argument("--out")
    ap.add_argument("--snap-out", dest="snapout",
                    help="write the optimised placement back into a "
                         "placescore snapshot, so a coarse pass can be "
                         "chained into a fine one")
    ap.add_argument("--passes", type=int, default=4)
    ap.add_argument("--radius", type=float, default=6.0,
                    help="max translation per candidate, mm")
    ap.add_argument("--step", type=float, default=0.5)
    ap.add_argument("--margin", type=float, default=0.25,
                    help="courtyard margin, mm")
    ap.add_argument("--edge", type=float, default=1.5,
                    help="keep parts this far inside the outline, mm")
    ap.add_argument("--decap-max", type=float, default=2.0)
    ap.add_argument("--box", help="board envelope x0,y0,x1,y1 in mm "
                                 "(default: BOARD record, else part extent)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--hold", default="",
                    help="comma-separated designators to treat as locked")
    a = ap.parse_args(argv)

    cfgp = pathlib.Path("boards") / a.board / "netclasses.json"
    cfg = json.loads(cfgp.read_text(encoding="utf-8")) if cfgp.exists() else {}

    if a.src:
        snap = json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
    else:
        preflight()
        snap = _ps.read_live()

    comps = build(snap, a.margin)
    hold = {s.strip() for s in a.hold.split(",") if s.strip()}
    for d in hold:
        if d in comps:
            comps[d]["lock"] = True
    nets = net_index(comps)
    allnets = collections.Counter()
    for c in comps.values():
        for n, _dx, _dy in c["pads"]:
            if n:
                allnets[n] += 1
    planes = {n for n, k in allnets.items() if k > PLANE_PADS}
    decaps = decap_targets(comps, planes)
    groups = build_groups(cfg, comps, nets)
    in_group = {m: gid for gid, g in groups.items() for m in g["members"]}
    for gid, g in groups.items():
        print(f"  group {gid}: {g['members']} sep {g['sep']} mm, "
              f"axis ({g['axis'][0]:+.2f},{g['axis'][1]:+.2f})")

    # board envelope
    box = None
    if a.box:
        box = [float(v) for v in a.box.split(",")]
    elif not a.src:
        import routability as _rt
        box = _rt._board_record_box()
    if box is None:
        xs = [c["at"][0] for c in comps.values()]
        ys = [c["at"][1] for c in comps.values()]
        box = [min(xs) - 2, min(ys) - 2, max(xs) + 2, max(ys) + 2]
    x0, y0, x1, y1 = box

    def inside(des, at):
        c = comps[des]
        ax, ay = at
        return (ax + c["hb"][0] >= x0 + a.edge and ay + c["hb"][1] >= y0 + a.edge
                and ax + c["hb"][2] <= x1 - a.edge
                and ay + c["hb"][3] <= y1 - a.edge)

    intent_rules = load_intent(a.board, comps)
    serves_map = load_serves(a.board, comps)

    def total():
        e = all_edges(nets, comps)
        wl = sum(hpwl(pts_of(p, comps)) for p in nets.values())
        xc = count_crossings(e)
        dp = decap_cost(comps, decaps, a.decap_max)
        ov = sum(overlap_area(comps, d) for d in comps) / 2
        it = intent_cost(intent_rules, comps)
        sv = serves_cost(serves_map, comps)
        return (wl, xc, dp, ov, it, sv,
                wl + CROSS_W * xc + DECAP_W * dp + OVERLAP_W * ov
                + INTENT_W * it + SERVES_W * sv)

    wl0, xc0, dp0, ov0, it0, sv0, c0 = total()
    print(f"pcbopt -- board {a.board}")
    print(f"  {len(comps)} parts ({sum(1 for c in comps.values() if c['lock'])} "
          f"locked), {len(nets)} routable nets, {len(decaps)} decoupling caps")
    print(f"  board {x1-x0:.1f} x {y1-y0:.1f} mm, edge keep-in {a.edge} mm")
    print(f"  START  HPWL {wl0:8.1f} mm  crossings {xc0:4d}  "
          f"decap {dp0:6.2f} mm  overlap {ov0:6.3f} mm2  "
          f"intent {it0:5.2f} mm  serves {sv0:6.2f} mm  cost {c0:9.1f}")

    rnd = random.Random(a.seed)
    movable = [d for d, c in comps.items()
               if not c["lock"] and d not in in_group]
    # a group moves as one unit; skip it entirely if any member is locked
    for gid, g in groups.items():
        if not any(comps[m]["lock"] for m in g["members"]):
            movable.append(("GROUP", gid))
    offs = []
    r = a.radius
    k = int(r / a.step)
    for i in range(-k, k + 1):
        for j in range(-k, k + 1):
            dx, dy = i * a.step, j * a.step
            if 0 < math.hypot(dx, dy) <= r:
                offs.append((dx, dy))
    offs.sort(key=lambda o: math.hypot(*o))

    # persistent edge set; only the moved part's nets are ever rebuilt
    edges = all_edges(nets, comps)
    boxed = {n: _boxed(e) for n, e in edges.items()}
    netsof = {d: {q[0] for q in c["pads"] if q[0] in nets}
              for d, c in comps.items()}

    for p in range(a.passes):
        rnd.shuffle(movable)
        moves = 0
        for unit in movable:
            if isinstance(unit, tuple):
                gid = unit[1]
                g = groups[gid]
                mem = g["members"]
                mynets = set()
                for m in mem:
                    mynets |= netsof[m]
                if not mynets:
                    continue
                # anchor = current centroid; members snap to their IDEAL
                # offsets, so the very first evaluation already squares the
                # group up even if it never finds a better anchor
                base = [sum(comps[m]["at"][0] for m in mem) / len(mem),
                        sum(comps[m]["at"][1] for m in mem) / len(mem)]

                my_intent = [r for r in intent_rules
                             if r[1] in mem or r[2] in mem]
                my_serves = {k: v for k, v in serves_map.items()
                             if k in mem or v[0] in mem}

                def place(at, _mem=mem, _g=g):
                    for m in _mem:
                        r = _g["rel"][m]
                        comps[m]["at"] = [at[0] + r[0], at[1] + r[1]]

                def local(at, _mem=mem, _mine=mynets):
                    place(at)
                    wl = 0.0
                    for n in _mine:
                        pts = pts_of(nets[n], comps)
                        wl += hpwl(pts)
                        edges[n] = mst_of(pts)
                    xc = crossings_touching(edges, _mine, boxed)
                    dp = decap_cost(comps, decaps, a.decap_max)
                    ov = sum(overlap_area(comps, m) for m in _mem)
                    it = intent_cost(my_intent, comps)
                    sv = serves_cost(my_serves, comps)
                    return (wl + CROSS_W * xc + DECAP_W * dp
                            + OVERLAP_W * ov + INTENT_W * it + SERVES_W * sv)

                def ok(at, _mem=mem, _g=g):
                    for m in _mem:
                        r = _g["rel"][m]
                        if not inside(m, (at[0] + r[0], at[1] + r[1])):
                            return False
                    return True

                best_at, best_c = list(base), local(base)
                for dx, dy in offs:
                    cand = (base[0] + dx, base[1] + dy)
                    place(cand)
                    if not ok(cand):
                        continue
                    cc = local(cand)
                    if cc < best_c - 1e-6:
                        best_at, best_c = list(cand), cc
                local(best_at)
                for n in mynets:
                    boxed[n] = _boxed(edges[n])
                if abs(best_at[0] - base[0]) > 1e-9 or                         abs(best_at[1] - base[1]) > 1e-9:
                    moves += 1
                continue

            des = unit
            my_intent = [r for r in intent_rules
                         if r[1] == des or r[2] == des]
            my_serves = {k: v for k, v in serves_map.items()
                         if k == des or v[0] == des}
            mynets = netsof[des]
            if not mynets:
                continue
            base = list(comps[des]["at"])

            def local(at, _des=des, _mine=mynets):
                comps[_des]["at"] = list(at)
                wl = 0.0
                for n in _mine:
                    pts = pts_of(nets[n], comps)
                    wl += hpwl(pts)
                    edges[n] = mst_of(pts)
                xc = crossings_touching(edges, _mine, boxed)
                dp = decap_cost(comps, decaps, a.decap_max)
                ov = overlap_area(comps, _des)
                it = intent_cost(my_intent, comps)
                sv = serves_cost(my_serves, comps)
                return (wl + CROSS_W * xc + DECAP_W * dp + OVERLAP_W * ov
                        + INTENT_W * it + SERVES_W * sv)

            best_at, best_c = base, local(base)
            for dx, dy in offs:
                cand = (base[0] + dx, base[1] + dy)
                comps[des]["at"] = list(cand)
                if not inside(des, cand):
                    continue
                cc = local(cand)
                if cc < best_c - 1e-6:
                    best_at, best_c = list(cand), cc
            local(best_at)          # leave comps AND edges on the winner
            for n in mynets:        # and refresh this part's cached bounds
                boxed[n] = _boxed(edges[n])
            if best_at != base:
                moves += 1
        wl, xc, dp, ov, it, sv, c = total()
        print(f"  pass {p+1}: {moves:3d} moved  HPWL {wl:8.1f} mm  "
              f"crossings {xc:4d}  decap {dp:6.2f} mm  overlap {ov:6.3f} mm2  "
              f"intent {it:5.2f} mm  serves {sv:6.2f} mm  cost {c:9.1f}")
        if moves == 0:
            break

    wl, xc, dp, ov, it, sv, c = total()
    print(f"  END    HPWL {wl:8.1f} mm  crossings {xc:4d}  "
          f"decap {dp:6.2f} mm  overlap {ov:6.3f} mm2  cost {c:9.1f}")
    print(f"  delta  HPWL {wl-wl0:+8.1f} mm  crossings {xc-xc0:+4d}  "
          f"decap {dp-dp0:+6.2f} mm  overlap {ov-ov0:+6.3f} mm2")

    orig = {c["des"]: c["at_mm"] for c in snap["components"]}
    changed = [{"designator": d,
                "at": [round(comps[d]["at"][0], 4), round(comps[d]["at"][1], 4)]}
               for d in sorted(comps)
               if not comps[d]["lock"]
               and (abs(comps[d]["at"][0] - orig[d][0]) > 1e-4
                    or abs(comps[d]["at"][1] - orig[d][1]) > 1e-4)]
    print(f"\n  {len(changed)} part(s) would move")
    for m in changed[:20]:
        o = orig[m["designator"]]
        print(f"    {m['designator']:10s} ({o[0]:7.2f},{o[1]:7.2f}) -> "
              f"({m['at'][0]:7.2f},{m['at'][1]:7.2f})  "
              f"{math.dist(o, m['at']):5.2f} mm")
    if len(changed) > 20:
        print(f"    ... and {len(changed)-20} more")

    if a.snapout:
        for c in snap["components"]:
            if c["des"] in comps:
                nx, ny = comps[c["des"]]["at"]
                ox, oy = c["at_mm"]
                c["at_mm"] = [round(nx, 4), round(ny, 4)]
                for q in c["pads"]:
                    q["at_mm"] = [round(q["at_mm"][0] + nx - ox, 4),
                                  round(q["at_mm"][1] + ny - oy, 4)]
        pathlib.Path(a.snapout).write_text(json.dumps(snap), encoding="utf-8")
        print(f"  snapshot -> {a.snapout}")

    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(
            {"_doc": f"pcbopt output for {a.board}; apply with pcbplace.py",
             "placements": changed}, indent=1), encoding="utf-8")
        print(f"\n  wrote {a.out}  ->  python .claude/scripts/pcbplace.py "
              f"{a.out} --apply")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
