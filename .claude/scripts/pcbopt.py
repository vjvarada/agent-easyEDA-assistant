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

ROTATION (`--rotate`, 2026-09-11): after the best translation of a part is found,
0/90/180/270 are tried at that spot through pcbmetrics' FITTED transform
(invert at the old angle, apply at the new one -- the same math tryplace.py
verified to 0.0024 mm at pad level), so a rotation is exact, never a guessed
convention. Pads, courtyard box and the measured outline all rotate together
and the net index / decap / serves tables are rebuilt after every accepted turn.
NET-SEPARATION MARGIN (`--ns-weight`, on by default): the NS-Place term that
predicts DRC violations (placescore reports it; until now nothing SEARCHED on
it). Per signal net the convex hull of its pins; every pair of hulls closer
than one trace+clearance pays the shortfall, interpenetrating pairs pay it in
full. ROUTING FEEDBACK (`boards/<b>/route-feedback.json`, written by
autolayout_k after a routed run): a net the router left unrouted, or paid vias
for, gets a heavier wirelength weight next time, so the placement bends toward
what the router actually struggled with rather than an abstract proxy.
Declared plane nets (netclasses.json `plane.nets`) are planes even on a small
board where no net reaches PLANE_PADS pads -- without that, n600 had "0
decoupling caps" because GND was scored as a routable net.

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
import pcbmetrics as _pm  # noqa: E402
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
# NET SEPARATION (NS-Place). Two signal nets whose pin hulls interpenetrate
# force the router to cross them; hulls closer than a trace lane force a
# detour. placescore has reported this since 2026-08; nothing searched on it.
NS_W = 15.0            # mm of wirelength one mm of separation shortfall costs
NS_WINDOW = 3.0        # only hull pairs whose boxes are within this are scored
# ROUTING FEEDBACK. Per-net multipliers on wirelength from the last routed run.
FB_UNROUTED_W = 3.0    # an unrouted net weighs 1 + 3 = 4x
FB_VIA_W = 0.3         # each via the router needed adds 0.3x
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
            "rot": float(c.get("rot") or 0.0), "rot0": float(c.get("rot") or 0.0),
            "mirrored": c.get("layer") == 2,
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


def set_rotation(c, new_rot, cand):
    """Turn a part in place: pads, pin pads, courtyard box and outline are
    re-derived through the FITTED transform (library-local at the old angle,
    world offset at the new one), which is exactly what pcbplace writes."""
    if abs((new_rot - c["rot"]) % 360.0) < 1e-9:
        return
    mir = c["mirrored"]
    old = c["rot"]

    def xf(rel):
        local = _pm.invert_transform(rel, old, mir, cand)
        return _pm.apply_transform(local, new_rot, mir, cand)

    c["pads"] = [(n,) + tuple(xf((dx, dy))) for n, dx, dy in c["pads"]]
    c["pinpads"] = [(pn, n) + tuple(xf((dx, dy)))
                    for pn, n, dx, dy in c["pinpads"]]
    hb = c["hb"]
    rc = [xf(p) for p in ((hb[0], hb[1]), (hb[2], hb[1]),
                          (hb[2], hb[3]), (hb[0], hb[3]))]
    c["hb"] = [min(x for x, _ in rc), min(y for _, y in rc),
               max(x for x, _ in rc), max(y for _, y in rc)]
    poly = c.get("poly")
    if poly is not None:
        try:
            from shapely.geometry import Polygon, MultiPolygon
            geoms = list(poly.geoms) if hasattr(poly, "geoms") else [poly]
            outp = [Polygon([xf(p) for p in g.exterior.coords],
                            [[xf(p) for p in r.coords] for r in g.interiors])
                    for g in geoms]
            c["poly"] = outp[0] if len(outp) == 1 else MultiPolygon(outp)
        except Exception:                      # noqa: BLE001
            c["poly"] = None
    c["rot"] = new_rot % 360.0


def signal_hulls(nets, comps, planes):
    """{net: (hull, bbox)} over every routable non-plane net."""
    out = {}
    for n, pads in nets.items():
        if n in planes:
            continue
        h = _ps.hull(pts_of(pads, comps))
        if h:
            out[n] = (h, (min(p[0] for p in h), min(p[1] for p in h),
                          max(p[0] for p in h), max(p[1] for p in h)))
    return out


def ns_cost(hulls, mine, target, window=NS_WINDOW):
    """Separation shortfall (mm) between the hulls of `mine` and every other
    hull within `window`; each unordered pair counted once."""
    tot = 0.0
    mine = [n for n in mine if n in hulls]
    for i, a in enumerate(mine):
        ha, ba = hulls[a]
        for b, (hb_, bb) in hulls.items():
            if b == a or (b in mine and mine.index(b) < i):
                continue
            if _ps.rect_gap(ba, bb) > window:
                continue
            g = _ps.hull_gap(ha, hb_)
            if g is not None and g < target:
                tot += target - g
    return tot


def load_feedback(board):
    """Per-net wirelength multipliers from the last routed run (autolayout_k
    writes boards/<b>/route-feedback.json); 1.0 for everything else."""
    p = HERE.parents[1] / "boards" / board / "route-feedback.json"
    if not p.exists():
        return {}
    try:
        fb = json.loads(p.read_text(encoding="utf-8")).get("nets") or {}
    except Exception:                          # noqa: BLE001
        return {}
    out = {}
    for n, v in fb.items():
        w = 1.0 + FB_UNROUTED_W * float(v.get("unrouted", 0)) \
            + FB_VIA_W * float(v.get("vias", 0))
        for key in (n, n[1:] if n.startswith("/") else "/" + n):
            out[key] = w
    return out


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

        # PRESERVE A GROUP THAT IS ALREADY RIGHT; only SYNTHESISE a broken one.
        # The derivation above exists to rebuild a pair that has come apart
        # (R_USBP/R_USBN were 7.6 mm and diagonal). Applied unconditionally it
        # OVERWRITES hand-tuned geometry with a computed ideal: on 2026-08-24
        # it re-spaced a pair the user had set to 0.924 mm with 10 um of pad
        # matching out to 1.748 mm with 822 um of skew, and groupcheck then
        # reported the group broken -- by the optimiser that was supposed to
        # hold it together. A tool must not rebuild what already satisfies its
        # own declaration.
        want = float(g.get("separation_mm", 0.0))
        cur = math.dist(comps[mem[0]]["at"], comps[mem[1]]["at"])             if len(mem) == 2 else 0.0
        intact = (len(mem) == 2 and
                  (want <= 0.0 or abs(cur - want) <= 0.5) and
                  cur >= 0.2)
        rel = {}
        if intact:
            # measured offsets about the group centroid -- byte-for-byte the
            # geometry on the board, so a rigid translation preserves it
            cx = sum(comps[m]["at"][0] for m in mem) / len(mem)
            cy = sum(comps[m]["at"][1] for m in mem) / len(mem)
            for m in mem:
                rel[m] = (comps[m]["at"][0] - cx, comps[m]["at"][1] - cy)
            sep = cur
        else:
            for i, m in enumerate(sorted(mem)):
                k = (i - (len(mem) - 1) / 2.0) * sep
                rel[m] = (px * k, py * k)
        out[g["id"]] = {"members": sorted(mem), "rel": rel,
                        "axis": (ux, uy), "sep": round(sep, 3),
                        "kept": intact}
    return out


INTENT_W = 400.0        # mm of wirelength one mm of intent violation is worth
# An optimiser parks EXACTLY on a constraint boundary, because the last
# micrometre of compliance is free. placescore then rounds and reports FAIL:
# BUCK-SWITCH-NODE landed at 2.00 against "<= 2.0" and MS5611-VDD-DECAP at
# 2.01, both from a run whose intent cost read zero. Aim at 90% of the limit so
# the search leaves itself room; the gate keeps the real number.
INTENT_MARGIN = 0.90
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
# ALIGNMENT. passalign.py measures "is this tidy" as COLLINEAR RUNS -- maximal
# rows/columns of passives sharing an x or a y. Every pcbopt pass used to cost
# a few of them, because nothing in the objective knew a row existed: a 2 mm
# wirelength gain would happily take a part 0.4 mm off its neighbour's line,
# which is invisible to HPWL and glaring to a reviewer. Measured 2026-08-24:
# an unconstrained run took passives-in-a-run from 50% to 29%.
# The term is a SNAP, not a cluster force: a part already within SNAP_BAND of
# a neighbour's axis pays for the residual offset, so it is pulled onto the
# line; a part further off pays nothing, because it is not trying to be in
# that row. min over neighbours, not sum -- being in ONE run is enough.
ALIGN_W = 15.0          # mm of wirelength one mm of residual misalignment costs
ALIGN_BAND = 1.5        # mm: closer than this to a neighbour's axis = "trying"
ALIGN_RADIUS = 7.0      # mm: only parts this close count as row-mates
# RING CHANNEL. HPWL, decap and serves ALL pull a satellite toward its hub, and
# the only thing pushing back is the courtyard-overlap term -- which stops at
# touching. So an unheld ring collapses to zero clearance and the escape
# channel the board needs goes with it. escapecheck gates this after the fact;
# this keeps the search from proposing it. Target is TWO trace lanes of copper
# (w + 2*track_pad, twice, plus track_track), expressed as a courtyard gap
# because the courtyard already carries the IPC margin on both parts.
RING_W = 60.0


def align_cost(comps, subset, radius=ALIGN_RADIUS, band=ALIGN_BAND):
    """Residual mm by which near-aligned passives miss their neighbour's axis."""
    tot = 0.0
    for d in subset:
        c = comps.get(d)
        if c is None or len(c["pads"]) != 2:
            continue
        x, y = c["at"]
        best = band
        for o, co in comps.items():
            if o == d or len(co["pads"]) != 2:
                continue
            ox, oy = co["at"]
            if abs(ox - x) > radius or abs(oy - y) > radius:
                continue
            m = min(abs(ox - x), abs(oy - y))
            if m < best:
                best = m
        # CAPPED, not gated. The first version charged the residual offset only
        # while inside the band and nothing outside it, which made LEAVING a row
        # free and being nearly-in-one expensive -- a perverse gradient, and the
        # measured result was align 9.65 -> 14.72 mm with the term supposedly
        # active in the objective. Capping at `band` instead makes the cost
        # monotonic in tidiness: perfectly aligned pays 0, slightly off pays the
        # offset, and unaligned pays the full band, so a part can always reduce
        # cost by joining a row and never by fleeing one.
        tot += best
    return tot


def ring_cost(comps, subset, target):
    """Courtyard mm by which a satellite crowds a multi-pin neighbour's ring."""
    tot = 0.0
    for d in subset:
        c = comps.get(d)
        if c is None or len(c["pads"]) != 2:
            continue
        ax0, ay0 = c["at"][0] + c["hb"][0], c["at"][1] + c["hb"][1]
        ax1, ay1 = c["at"][0] + c["hb"][2], c["at"][1] + c["hb"][3]
        for o, co in comps.items():
            if o == d or len(co["pads"]) < 4:
                continue
            bx0, by0 = co["at"][0] + co["hb"][0], co["at"][1] + co["hb"][1]
            bx1, by1 = co["at"][0] + co["hb"][2], co["at"][1] + co["hb"][3]
            gx = max(ax0 - bx1, bx0 - ax1, 0.0)
            gy = max(ay0 - by1, by0 - ay1, 0.0)
            if gx > target and gy > target:
                continue
            g = math.hypot(gx, gy)
            if g < target:
                tot += target - g
    return tot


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
            aim = lim * INTENT_MARGIN
            if d > aim:
                tot += d - aim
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
            aim = lim / INTENT_MARGIN
            if d < aim:
                tot += aim - d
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
    ap.add_argument("--cohesion", type=float, default=6.0,
                    help="a part may not move further than this from its BLOCK centroid (mm, 0 = off); "
                         "blocks from boards/<b>/pcbplan.json")
    ap.add_argument("--rotate", action="store_true",
                    help="also try 90/180/270 at each part's best spot "
                         "(needs the fitted transform cache)")
    ap.add_argument("--ns-weight", type=float, default=NS_W,
                    help="net-separation shortfall weight, mm per mm (0 = off)")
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
    for n in ((cfg.get("plane") or {}).get("nets") or []):
        planes |= {n, "/" + n}
    decaps = decap_targets(comps, planes)
    feedback = load_feedback(a.board)
    if feedback:
        print(f"  routing feedback: {sum(1 for n in nets if feedback.get(n, 1.0) > 1.0)} "
              f"net(s) weighted from the last routed run")
    cand = None
    if a.rotate:
        cand = _pm.fitted_transform()
        print(f"  rotation search ON via fitted transform {_pm.cand_name(cand)}")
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

    # BLOCK COHESION. pcbfloor lays blocks down as rigid bodies; without this the per-part
    # search then scattered them (n600: the two FETs of one half-bridge 28 mm apart, U1's
    # decap 17 mm from U1) because nothing in the objective knew a block existed.
    block_of, block_ctr = {}, {}
    plan_p = HERE.parents[1] / "boards" / a.board / "pcbplan.json"
    if a.cohesion > 0 and plan_p.exists():
        try:
            for b in json.loads(plan_p.read_text(encoding="utf-8")).get("blocks", []):
                mem = [b["anchor"]] + [q["id"] for q in b.get("parts", [])]
                mem = [m for m in mem if m in comps]
                if len(mem) < 2:
                    continue
                cx = sum(comps[m]["at"][0] for m in mem) / len(mem)
                cy = sum(comps[m]["at"][1] for m in mem) / len(mem)
                # the radius scales with the block: four PowerPAK FETs cannot all sit within
                # 6 mm of one centre, and a fixed radius then FORBADE the move that would have
                # cleared their overlap (n600: 14.7 mm2 left after every pass)
                xs = [comps[m]["at"][0] + comps[m]["hb"][k] for m in mem for k in (0, 2)]
                ys = [comps[m]["at"][1] + comps[m]["hb"][k] for m in mem for k in (1, 3)]
                diag = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
                for m in mem:
                    block_of[m] = b["name"]
                block_ctr[b["name"]] = (cx, cy, max(a.cohesion, 0.6 * diag + 2.0))
            print(f"  block cohesion: {len(block_of)} part(s) in {len(block_ctr)} block(s), radius {a.cohesion} mm")
        except Exception as e:  # noqa: BLE001
            print(f"  block cohesion off ({e})")

    def cohesive(des, at):
        b = block_of.get(des)
        if b is None:
            return True
        cx, cy, r = block_ctr[b]
        return math.hypot(at[0] - cx, at[1] - cy) <= r

    def inside(des, at):
        c = comps[des]
        ax, ay = at
        return (cohesive(des, at)
                and ax + c["hb"][0] >= x0 + a.edge and ay + c["hb"][1] >= y0 + a.edge
                and ax + c["hb"][2] <= x1 - a.edge
                and ay + c["hb"][3] <= y1 - a.edge)

    intent_rules = load_intent(a.board, comps)
    serves_map = load_serves(a.board, comps)
    # two trace lanes of COPPER, expressed as a courtyard gap (the courtyard
    # already carries args.margin of IPC excess on each of the two parts)
    _nc = json.loads((HERE.parents[1] / "boards" / a.board /
                      "netclasses.json").read_text(encoding="utf-8"))
    _m = _nc["drc_matrix_mm"]
    _w = _nc.get("min_trace_mil", 8) * 0.0254
    ring_target = max(0.0, (2 * _w + _m["track_track"] + 2 * _m["track_pad"])
                      - 2 * a.margin)
    print(f"  ring channel target {ring_target:.3f} mm courtyard gap "
          f"(= {2*_w + _m['track_track'] + 2*_m['track_pad']:.3f} mm copper "
          f"= two trace lanes)")
    ns_target = _w + 2 * _m["track_track"]     # one trace lane between two nets' pin hulls
    NSW = a.ns_weight
    print(f"  net-separation target {ns_target:.3f} mm between signal-net pin hulls, weight {NSW}")
    hulls = signal_hulls(nets, comps, planes)

    def wl_of(n, pts):
        return feedback.get(n, 1.0) * hpwl(pts)

    def total():
        e = all_edges(nets, comps)
        wl = sum(wl_of(n, pts_of(p, comps)) for n, p in nets.items())
        xc = count_crossings(e)
        dp = decap_cost(comps, decaps, a.decap_max)
        ov = sum(overlap_area(comps, d) for d in comps) / 2
        it = intent_cost(intent_rules, comps)
        sv = serves_cost(serves_map, comps)
        al = align_cost(comps, comps)
        rg = ring_cost(comps, comps, ring_target)
        hs = signal_hulls(nets, comps, planes)
        ns = ns_cost(hs, list(hs), ns_target) if NSW else 0.0
        return (wl, xc, dp, ov, it, sv, al, rg, ns,
                wl + CROSS_W * xc + DECAP_W * dp + OVERLAP_W * ov
                + INTENT_W * it + SERVES_W * sv + ALIGN_W * al + RING_W * rg
                + NSW * ns)

    wl0, xc0, dp0, ov0, it0, sv0, al0, rg0, ns0, c0 = total()
    print(f"pcbopt -- board {a.board}")
    print(f"  {len(comps)} parts ({sum(1 for c in comps.values() if c['lock'])} "
          f"locked), {len(nets)} routable nets, {len(decaps)} decoupling caps")
    print(f"  board {x1-x0:.1f} x {y1-y0:.1f} mm, edge keep-in {a.edge} mm")
    print(f"  START  HPWL {wl0:8.1f} mm  crossings {xc0:4d}  "
          f"decap {dp0:6.2f} mm  overlap {ov0:6.3f} mm2  "
          f"intent {it0:5.2f}  serves {sv0:6.2f}  align {al0:6.2f}  "
          f"ring {rg0:6.2f} mm  nsep {ns0:6.2f} mm  cost {c0:9.1f}")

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
                        wl += wl_of(n, pts)
                        edges[n] = mst_of(pts)
                        if n in hulls:
                            h = _ps.hull(pts)
                            hulls[n] = (h, (min(p[0] for p in h), min(p[1] for p in h),
                                            max(p[0] for p in h), max(p[1] for p in h)))
                    xc = crossings_touching(edges, _mine, boxed)
                    dp = decap_cost(comps, decaps, a.decap_max)
                    ov = sum(overlap_area(comps, m) for m in _mem)
                    it = intent_cost(my_intent, comps)
                    sv = serves_cost(my_serves, comps)
                    al = align_cost(comps, _mem)
                    rg = ring_cost(comps, _mem, ring_target)
                    ns = ns_cost(hulls, _mine, ns_target) if NSW else 0.0
                    return (wl + CROSS_W * xc + DECAP_W * dp
                            + OVERLAP_W * ov + INTENT_W * it + SERVES_W * sv
                            + ALIGN_W * al + RING_W * rg + NSW * ns)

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
                    wl += wl_of(n, pts)
                    edges[n] = mst_of(pts)
                    if n in hulls:
                        h = _ps.hull(pts)
                        hulls[n] = (h, (min(p[0] for p in h), min(p[1] for p in h),
                                        max(p[0] for p in h), max(p[1] for p in h)))
                xc = crossings_touching(edges, _mine, boxed)
                dp = decap_cost(comps, decaps, a.decap_max)
                ov = overlap_area(comps, _des)
                it = intent_cost(my_intent, comps)
                sv = serves_cost(my_serves, comps)
                al = align_cost(comps, (_des,))
                rg = ring_cost(comps, (_des,), ring_target)
                ns = ns_cost(hulls, _mine, ns_target) if NSW else 0.0
                return (wl + CROSS_W * xc + DECAP_W * dp + OVERLAP_W * ov
                        + INTENT_W * it + SERVES_W * sv
                        + ALIGN_W * al + RING_W * rg + NSW * ns)

            best_at, best_c = base, local(base)
            for dx, dy in offs:
                cnd = (base[0] + dx, base[1] + dy)
                comps[des]["at"] = list(cnd)
                if not inside(des, cnd):
                    continue
                cc = local(cnd)
                if cc < best_c - 1e-6:
                    best_at, best_c = list(cnd), cc
            local(best_at)          # leave comps AND edges on the winner
            turned = False
            if cand is not None and not in_group.get(des):
                # ROTATION TRIAL at the winning spot. The net index, decap and
                # serves tables carry pad OFFSETS, so an accepted turn rebuilds
                # them; a rejected one restores the part exactly (the transform
                # is a bijection at 90-degree steps).
                rot_base = comps[des]["rot"]
                best_rot, best_rc = rot_base, best_c
                for dth in (90.0, 180.0, 270.0):
                    set_rotation(comps[des], rot_base + dth, cand)
                    nets = net_index(comps)
                    if not inside(des, best_at):
                        set_rotation(comps[des], rot_base, cand)
                        nets = net_index(comps)
                        continue
                    decaps = decap_targets(comps, planes)
                    serves_map = load_serves(a.board, comps)
                    my_serves = {k: v for k, v in serves_map.items()
                                 if k == des or v[0] == des}
                    cc = local(best_at)
                    if cc < best_rc - 1e-6:
                        best_rot, best_rc = comps[des]["rot"], cc
                    set_rotation(comps[des], rot_base, cand)
                    nets = net_index(comps)
                if abs((best_rot - rot_base) % 360.0) > 1e-9:
                    set_rotation(comps[des], best_rot, cand)
                    turned = True
                nets = net_index(comps)
                decaps = decap_targets(comps, planes)
                serves_map = load_serves(a.board, comps)
                my_serves = {k: v for k, v in serves_map.items()
                             if k == des or v[0] == des}
                local(best_at)
            for n in mynets:        # and refresh this part's cached bounds
                boxed[n] = _boxed(edges[n])
            if best_at != base or turned:
                moves += 1
        wl, xc, dp, ov, it, sv, al, rg, ns, c = total()
        print(f"  pass {p+1}: {moves:3d} moved  HPWL {wl:8.1f} mm  "
              f"crossings {xc:4d}  decap {dp:6.2f} mm  overlap {ov:6.3f} mm2  "
              f"intent {it:5.2f}  serves {sv:6.2f}  align {al:6.2f}  "
              f"ring {rg:6.2f} mm  nsep {ns:6.2f} mm  cost {c:9.1f}")
        if moves == 0:
            break

    wl, xc, dp, ov, it, sv, al, rg, ns, c = total()
    print(f"  END    HPWL {wl:8.1f} mm  crossings {xc:4d}  "
          f"decap {dp:6.2f} mm  overlap {ov:6.3f} mm2  nsep {ns:6.2f} mm  cost {c:9.1f}")
    print(f"  delta  HPWL {wl-wl0:+8.1f} mm  crossings {xc-xc0:+4d}  "
          f"decap {dp-dp0:+6.2f} mm  overlap {ov-ov0:+6.3f} mm2  nsep {ns-ns0:+6.2f} mm")

    orig = {c["des"]: c["at_mm"] for c in snap["components"]}
    changed = []
    for d in sorted(comps):
        c = comps[d]
        if c["lock"]:
            continue
        moved_xy = (abs(c["at"][0] - orig[d][0]) > 1e-4
                    or abs(c["at"][1] - orig[d][1]) > 1e-4)
        turned = abs((c["rot"] - c["rot0"]) % 360.0) > 1e-9
        if not (moved_xy or turned):
            continue
        entry = {"designator": d,
                 "at": [round(c["at"][0], 4), round(c["at"][1], 4)]}
        if turned:
            entry["rotation"] = round(c["rot"] % 360.0, 3)
        changed.append(entry)
    nturn = sum(1 for e in changed if "rotation" in e)
    if nturn:
        print(f"  {nturn} part(s) rotated")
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
                cc = comps[c["des"]]
                nx, ny = cc["at"]
                c["at_mm"] = [round(nx, 4), round(ny, 4)]
                c["rot"] = cc["rot"]
                # comps[..]["pads"] is in snapshot pad order and already carries
                # the rotated offsets, so the snapshot pads follow exactly
                for q, (_n, dx, dy) in zip(c["pads"], cc["pads"]):
                    q["at_mm"] = [round(nx + dx, 4), round(ny + dy, 4)]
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
