#!/usr/bin/env python3
"""xtalcheck.py -- can every oscillator leg route on the TOP layer?

Two things this gets right that the placement solver did not:

  * It runs on the FINAL placement. The solver verified the XOUT path at a
    stage where the load caps had not been placed yet, so C_X1 was free to
    land 0.098 mm from the XOUT descent and close a corridor that had been
    checked as open. Verify the state you are shipping, not an intermediate.

  * It does not double-count clearance. Buffering the segment by
    (trace/2 + clearance) AND the obstacle by clearance demands 0.417 mm
    where the rule asks 0.264, which reported XIN "BLOCKED" on a leg that is
    provably clear. routability.py carries the same warning in its escape
    check; I reproduced the bug anyway.

Usage: xtalcheck.py <snapshot.json> [--nudge]
`--nudge` searches for the smallest moves that open every blocked leg.
"""
import itertools
import json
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

snap = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
cache = json.loads((HERE / ".claude" / "scripts" / "cache"
                    / "footprint-metrics.json")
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


LEGS = [("XIN   U1.21 -> X1.1", ("U1", "XIN"), ("X1", "XIN"), False),
        ("XIN   C_X1  -> X1.1", ("C_X1", "XIN"), ("X1", "XIN"), False),
        ("XOUT  U1.22 -> R_XOUT", ("U1", "XOUT"), ("R_XOUT", "XOUT"), True),
        ("X2    R_XOUT -> X1.3", ("R_XOUT", "XTAL_X2"), ("X1", "XTAL_X2"),
         False),
        ("X2    C_X2  -> X1.3", ("C_X2", "XTAL_X2"), ("X1", "XTAL_X2"),
         False)]


def check(offsets, verbose=False):
    pads = build(offsets)
    xb = body("X1", offsets)
    idx = {(d, net): c for d, _n, net, _g, c in pads}
    total, blocked = 0.0, []
    for name, a_k, b_k, under in LEGS:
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
            blocked.append(name)
            if verbose:
                print(f"  {name:24} BLOCKED")
        else:
            total += length
            if verbose:
                print(f"  {name:24} {kind:8} {length:5.2f} mm")
    return total, blocked


print(f"oscillator routability on TOP, single layer (need {NEED:.3f} mm):")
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
