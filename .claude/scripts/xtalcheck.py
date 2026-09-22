#!/usr/bin/env python3
"""xtalcheck.py -- can every oscillator leg route on the TOP layer?

Three things this gets right that the placement solver did not:

  * It runs on the FINAL placement. The solver verified the XOUT path at a
    stage where the load caps had not been placed yet, so C_X1 was free to
    land 0.098 mm from the XOUT descent and close a corridor that had been
    checked as open. Verify the state you are shipping, not an intermediate.

  * It does not double-count clearance. Buffering the segment by
    (trace/2 + clearance) AND the obstacle by clearance demands 0.417 mm
    where the rule asks 0.264, which reported XIN "BLOCKED" on a leg that is
    provably clear. routability.py carries the same warning in its escape
    check; I reproduced the bug anyway.

  * BLOCKED now means UNROUTABLE, not "not one of the two shapes I tried."
    Until 2026-08-24 this walked straight-and-two-L paths only, printed the
    bare word BLOCKED when neither fit, and I read that as the leg being
    dead. On the user's hand placement it called XOUT blocked while a
    1.099 mm channel (2.17 traces) sat open beside the crystal: the path
    needs one jog, so it is 3 segments, so neither shape found it. It routes
    in 6.01 mm on one layer with 0.298 mm of clearance.
    The fix is not a third shape -- it is to stop proxying. When straight
    and L both fail, this now runs gridroute's clearance-exact A* on the
    same DRC matrix, with vias blocked so the answer stays single-layer.
    A proxy that cannot find a path must say which paths it looked for;
    better, it should ask the real question.

Usage: xtalcheck.py <snapshot.json> [--nudge]
`--nudge` searches for the smallest moves that open every blocked leg.
"""
import itertools
import json
import os
import math
import sys
import pathlib

HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))

import placescore as ps                                    # noqa: E402
from shapely.geometry import LineString, box, Polygon      # noqa: E402
from shapely.ops import unary_union                        # noqa: E402
from shapely.affinity import translate, rotate as shrot    # noqa: E402

CLR, TRACE = 0.152, 0.225
NEED = TRACE / 2 + CLR
GRID = 5 * 0.0254
XN = {"XIN", "XOUT", "XTAL_X2"}
MAX_OSC_NODES = 6   # above this a net is a plane/rail, not an oscillator leg

snap = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
# AGENT_CACHE_DIR selects the cache set, as everywhere else in this repo: the KiCad fork measures
# its own footprints into cache-kicad/, and hardcoding cache/ here made this the one gate that
# could not run on a KiCad board (KeyError on a footprint that was cached all along, next door).
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR")
                         or (HERE / ".claude" / "scripts" / "cache"))
cache = json.loads((CACHE_DIR / "footprint-metrics.json")
                   .read_text(encoding="utf-8"))["footprints"]
comps = {c["des"]: c for c in snap["components"]}


def build(offsets):
    """All pad boxes, with `offsets` {des: (dx, dy)} applied."""
    out = []
    for c in snap["components"]:
        dx, dy = offsets.get(c["des"], (0.0, 0.0))
        for p in c["pads"]:
            x, y = p["at_mm"][0] + dx, p["at_mm"][1] + dy
            w, h = p["w_mm"], p["h_mm"]
            out.append((c["des"], str(p.get("n")), p.get("net") or "",
                        box(x - w / 2, y - h / 2, x + w / 2, y + h / 2),
                        (x, y)))
    return out


def body(des, offsets):
    c = comps[des]
    e = cache[c["footprint"]]
    rings = e.get("body_poly_mm") or []
    if not rings:
        return None
    g = unary_union([Polygon(r).buffer(0) for r in rings if len(r) >= 3])
    dx, dy = offsets.get(des, (0.0, 0.0))
    return translate(shrot(g, c["rot"], origin=(0, 0)),
                     xoff=c["at_mm"][0] + dx, yoff=c["at_mm"][1] + dy)


class _AllBlocked:
    """A vblock that contains every cell -- forces astar to stay on one
    layer, which is the whole question a crystal leg asks."""

    def __contains__(self, _item):
        return True


_GR = None
_FIELDS = {}


def _gridroute():
    """Import lazily: gridroute builds a 751x751 mask per Field, so nothing
    should pay for it unless straight and L have both already failed."""
    global _GR
    if _GR is None:
        import gridroute as gr
        gr.set_width(TRACE)
        _GR = gr
    return _GR


def _gr_pads(offsets):
    """Snapshot pads -> gridroute/plancheck pad dicts.

    w_mm/h_mm in a placescore snapshot are BOARD frame (pcbmetrics applies
    the fitted transform when the snapshot is built), so rot_deg is 0 here.
    Shape is omitted, so every pad is treated as a rectangle -- conservative
    for round TH pads: it can only ever refuse a path, never invent one."""
    gr = _gridroute()
    out = []
    for c in snap["components"]:
        dx, dy = offsets.get(c["des"], (0.0, 0.0))
        for p in c["pads"]:
            out.append({"x_mm": p["at_mm"][0] + dx, "y_mm": p["at_mm"][1] + dy,
                        "w_mm": p["w_mm"], "h_mm": p["h_mm"], "rot_deg": 0,
                        "net": p.get("net"), "layer": 1,
                        "_key": (c["des"], p.get("net"))})
    return gr, out


def astar_leg(a_k, b_k, offsets):
    """Clearance-exact single-layer path from pad a_k to pad b_k.

    Returns (length_mm, segment_count) or None. Same DRC matrix gridroute
    routes at, so a hit here is a path plancheck will accept."""
    gr, pads = _gr_pads(offsets)
    net = a_k[1]
    key = (net, tuple(sorted(offsets.items())))
    field = _FIELDS.get(key)
    if field is None:
        field = gr.Field(pads, {"traces": [], "vias": []}, net)
        _FIELDS[key] = field
    src = [p for p in pads if p["_key"] == a_k]
    dst = [p for p in pads if p["_key"] == b_k]
    if not src or not dst:
        return None

    def cells(ps):
        s = set()
        for p in ps:
            hx, hy = gr.pad_rect(p)
            s.update(gr.cells_in_rect(p["x_mm"], p["y_mm"], hx, hy))
        return s

    goal = cells(dst)
    # Same-net pads are neither obstacle nor goal for THIS leg; the field
    # already leaves them unblocked, so only the goal set needs narrowing.
    field.goal = [goal, set()]
    field.vblock = _AllBlocked()
    starts = [(i, j, 0) for i, j in cells(src)
              if (i, j) not in field.tblock[0]]
    if not starts:
        starts = [(i, j, 0) for i, j in cells(src)]
    path = gr.astar(field, starts, field.goal)
    if path is None:
        return None
    pts = [(gr.pos(i), gr.pos(j)) for i, j, _ in gr.simplify(path)]
    length = sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
    # A* starts and ends on a cell INSIDE each pad, so its raw length is pad
    # edge to pad edge, while the straight/L branch measures centre to
    # centre. Printing both in one column would invite a comparison that is
    # off by half a pad at each end (2.31 vs 3.12 mm on the XIN leg -- a
    # "shorter than straight line" result, which is impossible). Re-base it.
    length += math.dist((src[0]["x_mm"], src[0]["y_mm"]), pts[0])
    length += math.dist((dst[0]["x_mm"], dst[0]["y_mm"]), pts[-1])
    return length, max(1, len(pts) - 1)


LEGS = [("XIN   U1.21 -> X1.1", ("U1", "XIN"), ("X1", "XIN"), False),
        ("XIN   C_X1  -> X1.1", ("C_X1", "XIN"), ("X1", "XIN"), False),
        ("XOUT  U1.22 -> R_XOUT", ("U1", "XOUT"), ("R_XOUT", "XOUT"), True),
        ("X2    R_XOUT -> X1.3", ("R_XOUT", "XTAL_X2"), ("X1", "XTAL_X2"),
         False),
        ("X2    C_X2  -> X1.3", ("C_X2", "XTAL_X2"), ("X1", "XTAL_X2"),
         False)]


def find_crystal():
    """The crystal on THIS board: the part whose footprint says so, else one sitting on the
    oscillator nets."""
    for des, c in comps.items():
        if "CRYSTAL" in str(c.get("footprint", "")).upper() or "XTAL" in str(c.get("footprint", "")).upper():
            return des
    for des, c in comps.items():
        nets = {str(q.get("net") or "").lstrip("/").upper() for q in c.get("pads", [])}
        if len(nets & XN) >= 2:
            return des
    return None


def derive_legs(xdes):
    """LEGS for a board that is not the one this gate was written against.

    The tuned list below names n600's parts outright (U1, X1, C_X1, R_XOUT, C_X2) -- so on any other
    board it raised KeyError and looked like a port failure. It was never a general gate. When those
    parts are absent, build the same shape from the netlist: every OTHER pad on each oscillator net
    has to reach the crystal pad on that net, which is the question the gate asks. The `under` flag
    (a leg that must pass beneath the crystal body) is board knowledge we cannot infer, so it is
    False here and the result is a floor, not the tuned answer."""
    legs, seen = [], set()
    # how many pads each net touches: an oscillator net is a handful of nodes, a plane is hundreds,
    # and asking whether every GND part can reach the crystal on one layer is noise, not a check
    nodes = {}
    for c in comps.values():
        for q in c.get("pads", []):
            n = str(q.get("net") or "").lstrip("/").upper()
            if n:
                nodes[n] = nodes.get(n, 0) + 1
    # key on the net EXACTLY as the pad carries it ("/XIN", not "XIN"): the index `check` builds is
    # keyed that way, and a stripped key silently matches nothing and reports a clean board
    xn_by_net = {}
    for q in comps[xdes].get("pads", []):
        raw = str(q.get("net") or "")
        n = raw.lstrip("/")
        if n and nodes.get(n.upper(), 0) <= MAX_OSC_NODES:
            xn_by_net.setdefault(n.upper(), raw)
    for netU, raw in sorted(xn_by_net.items()):
        for des, c in comps.items():
            if des == xdes:
                continue
            for q in c.get("pads", []):
                qraw = str(q.get("net") or "")
                if qraw.lstrip("/").upper() != netU or (des, netU) in seen:
                    continue
                seen.add((des, netU))
                legs.append((f"{netU:6s} {des} -> {xdes}", (des, qraw), (xdes, raw), False))
    return legs


XDES = find_crystal() or "X1"
DERIVED = derive_legs(XDES) if XDES in comps else []


def check(offsets, verbose=False):
    pads = build(offsets)
    idx = {(d, net): c for d, _n, net, _g, c in pads}
    legs = LEGS if all(k in idx for _l, k, _b, _u in LEGS) else DERIVED
    xb = body(XDES, offsets)
    total, blocked = 0.0, []
    for name, a_k, b_k, under in legs:
        if a_k not in idx or b_k not in idx:
            continue
        a, b = idx[a_k], idx[b_k]
        # ONE clearance allowance, on the segment only
        obs = [g for d, _n, net, g, _c in pads
               if (d, net) not in (a_k, b_k)]
        if under and xb is not None:
            obs = obs + [xb]

        def hit(p, q):
            seg = LineString([p, q]).buffer(NEED, resolution=3)
            return any(g.intersects(seg) for g in obs)

        kind = length = None
        if not hit(a, b):
            kind, length = "straight", math.dist(a, b)
        else:
            best = None
            for c in ((a[0], b[1]), (b[0], a[1])):
                if not hit(a, c) and not hit(c, b):
                    L = math.dist(a, c) + math.dist(c, b)
                    if best is None or L < best:
                        best = L
            if best is not None:
                kind, length = "L", best
        if kind is None:
            # Neither shape fits. That is a fact about the SHAPES, not about
            # the board -- ask the router before calling the leg dead.
            found = astar_leg(a_k, b_k, offsets)
            if found is not None:
                length, nseg = found
                kind = f"jog({nseg}seg)"
        if kind is None:
            blocked.append(name)
            if verbose:
                print(f"  {name:24} BLOCKED  -- no single-layer path exists "
                      f"(straight, L and A* all failed)")
        else:
            total += length
            if verbose:
                print(f"  {name:24} {kind:10} {length:5.2f} mm")
    return total, blocked


print(f"oscillator routability on TOP, single layer (need {NEED:.3f} mm):")
print("  path shapes tried: straight, L, then clearance-exact A* "
      "(gridroute, vias blocked)")
tot, bad = check({}, verbose=True)
print(f"  total {tot:.2f} mm, {len(bad)} blocked")

if len(sys.argv) > 2 and sys.argv[2] == "--nudge" and bad:
    print("\nsearching for the smallest nudge that opens every leg...")
    cys, _ = ps.courtyards(snap, 0.25)
    shapes, _n = ps.keepout_shapes(snap, 0.25, cys)
    movers = ["C_X1", "C_DV2"]
    best = None
    rng = [i * GRID for i in range(0, 7)]
    for d1, d2 in itertools.product(rng, repeat=2):
        off = {"C_X1": (d1, 0.0), "C_DV2": (d2, 0.0)}
        # courtyard legality for the moved parts
        ok = True
        for m in movers:
            g = translate(shapes[m], xoff=off[m][0], yoff=off[m][1])
            for d, go in shapes.items():
                if d == m:
                    continue
                gg = (translate(go, xoff=off[d][0], yoff=off[d][1])
                      if d in off else go)
                if g.intersects(gg):
                    ok = False
                    break
            if not ok:
                break
        if not ok:
            continue
        t, b = check(off)
        if b:
            continue
        cost = d1 + d2
        if best is None or cost < best[0]:
            best = (cost, d1, d2, t)
    if best is None:
        print("  no nudge within 0.76 mm opens every leg")
    else:
        cost, d1, d2, t = best
        print(f"  C_X1 +{d1:.3f} mm x, C_DV2 +{d2:.3f} mm x  "
              f"-> all legs route, total {t:.2f} mm")
        plan = {"_doc": "open the XOUT descent corridor beside the crystal",
                "placements": []}
        for m, dx in (("C_X1", d1), ("C_DV2", d2)):
            if dx <= 0:
                continue
            at = comps[m]["at_mm"]
            plan["placements"].append(
                {"designator": m,
                 "at": [round(at[0] + dx, 4), round(at[1], 4)]})
        (HERE / ".tmp" / "xtal-nudge.place.json").write_text(
            json.dumps(plan, indent=1))
        print(f"  wrote .tmp/xtal-nudge.place.json "
              f"({len(plan['placements'])} move(s))")
