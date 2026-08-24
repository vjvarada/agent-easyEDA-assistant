#!/usr/bin/env python3
"""viaspace.py -- is there anywhere to PUT the copper?

Placement decides routability twice over. `placescore` and `routability`
answer the first half: how far the nets must travel, how many cross, and
whether the aggregate width demand fits across a cut line. This script
answers the second half, which is local and physical:

    can a trace get BETWEEN these two parts, and is there room to drop a
    VIA near this pin?

On a SIG-GND-GND-SIG stackup every top-layer signal that has to cross
another one must change layers, and a layer change costs a via. A via that
has nowhere to land turns a 3 mm route into a 20 mm detour around a block,
or into an unroutable pin. Wirelength never sees that; it is a free-space
property of the placement, so it has to be measured as one.

THE GAP LADDER (copper-to-copper, all from netclasses.json)

    clearance c                     track-to-track / via-to-pad
    trace_min = w_min  + 2c         narrowest legal trace can pass
    trace_def = w_def  + 2c         a normal signal trace can pass
    via       = d_via  + 2c         a via can DROP here

THREE REGIMES, AND ONLY TWO OF THEM ARE LEGITIMATE

  HUG      gap < trace_min.  Nothing fits, ON PURPOSE. This is the correct
           state for a decoupling cap against the pin it decouples, for the
           two halves of a differential pair's series elements, for a
           crystal against its load caps. You do not WANT copper threading
           between them -- every mm of separation there is loop inductance.
           A hug is only legitimate when the two parts share a net.

  DEAD     trace_min <= gap < via.  The worst place a gap can land. Too wide
           to be a deliberate hug (it has already paid the area and the loop
           inductance), too narrow to drop a via (so it does not relieve any
           congestion). It buys at most a single trace. Placement should
           never come to rest here by accident.

  CHANNEL  gap >= via.  A real corridor: a via can drop, or two traces pass.
           This is what you spend area on, and only where the net structure
           says crossings must happen.

So the rule this script enforces is not "spread everything out" -- that
would lengthen every decoupling loop and cost board area for nothing. It is:

    A GAP SHOULD BE EITHER TIGHT OR USEFUL. Snap it out of the dead band.
    Parts that share a net hug; parts that do not, and that sit on a path
    the router must cross, get a via-capable channel.

Usage:
  python viaspace.py --board <name> [--res 0.05] [--json] [--save f.json]
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys

import numpy as np
from scipy import ndimage

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parent.parent

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MIL = 0.0254
BOTTOM = 2

# House rule: 30 mil copper to board edge (knowledge/house-rules-fracktal.md).
EDGE_KEEPOUT_MM = 30 * MIL


def load_geometry(board):
    """netclasses-derived clearance + via + width ladder, all mm."""
    p = ROOT / "boards" / board / "netclasses.json"
    nc = json.loads(p.read_text(encoding="utf-8"))
    c = nc["clearance"]["track_track_mil"] * MIL
    # vias.default is "0.6/0.3mm" -> pad / drill
    vd = str(nc.get("vias", {}).get("default", "0.6/0.3mm"))
    try:
        via_pad = float(vd.split("/")[0])
    except ValueError:
        via_pad = 0.6
    w_min = float(nc.get("min_trace_mil", 8)) * MIL
    tiers = nc.get("router_tiers", {}) or {}
    defs = []
    for t in (tiers.values() if isinstance(tiers, dict) else tiers):
        if isinstance(t, dict) and "default" in t:
            defs.append(float(t["default"]) * MIL)
    w_def = min(defs) if defs else 10 * MIL
    return {
        "clearance": c, "via_pad": via_pad,
        "w_min": w_min, "w_def": w_def,
        "trace_min": w_min + 2 * c,
        "trace_def": w_def + 2 * c,
        "via": via_pad + 2 * c,
        "two_trace": 2 * w_def + 3 * c,
    }


def board_pads(snap, cache):
    """Every pad in BOARD frame, rotation applied.

    Returns [{des, net, x, y, hx, hy, circle, through}] -- half-extents.
    Geometry comes from the measured footprint cache (which carries the
    p.rotation correction), NOT from the live snapshot's pad w/h, which are
    template-frame and read 0 deg on pads that are provably turned 90.
    """
    import pcbmetrics as _pm
    cand = _pm.fitted_transform()
    out = []
    for c in snap["components"]:
        entry = cache.get(c.get("footprint") or "")
        cx, cy = c["at_mm"]
        mirrored = c["layer"] == BOTTOM
        if entry and entry.get("pads"):
            for p in entry["pads"]:
                lx, ly = p["at_mm"]
                rx, ry = _pm.apply_transform((lx, ly), c["rot"], mirrored, cand)
                w, h = p.get("w_mm"), p.get("h_mm")
                if not w or not h:
                    # a pad the measure pass could not size is not evidence
                    # of empty space -- skip it rather than rasterize a
                    # zero-area hole that reads as routable channel
                    continue
                rot = (p.get("rot_deg", 0) + c["rot"]) % 180
                if abs(rot - 90) < 1:
                    w, h = h, w
                elif rot % 90 > 1:
                    rad = math.radians(rot)
                    ca, sa = abs(math.cos(rad)), abs(math.sin(rad))
                    w, h = w * ca + h * sa, w * sa + h * ca
                out.append({
                    "des": c["des"], "pin": p.get("n"),
                    "net": (p.get("net") or ""),
                    "x": cx + rx, "y": cy + ry,
                    "hx": w / 2, "hy": h / 2,
                    "circle": p.get("shape") == "ELLIPSE"
                              and abs(p["w_mm"] - p["h_mm"]) < 1e-6,
                    "through": bool(p.get("hole_mm_unverified")),
                })
        else:
            for p in c["pads"]:
                out.append({
                    "des": c["des"], "pin": p.get("n"),
                    "net": (p.get("net") or ""),
                    "x": p["at_mm"][0], "y": p["at_mm"][1],
                    "hx": p["w_mm"] / 2, "hy": p["h_mm"] / 2,
                    "circle": False, "through": False,
                })
    # nets live on the snapshot pads, keyed by (des, pin)
    netmap = {(c["des"], p.get("n")): (p.get("net") or "")
              for c in snap["components"] for p in c["pads"]}
    for p in out:
        p["net"] = netmap.get((p["des"], p["pin"]), p["net"])
    return out


def rasterize(pads, res, lo, hi):
    """Boolean occupancy grid of all pad copper, merged across layers.

    Merged is correct for a THROUGH via: it must clear copper on every
    layer, so a top-layer pad blocks a via just as a bottom-layer one does.
    """
    n = int(round((hi - lo) / res)) + 1
    grid = np.zeros((n, n), dtype=bool)
    ys, xs = np.mgrid[0:n, 0:n]
    for p in pads:
        i0 = max(0, int((p["x"] - p["hx"] - lo) / res))
        i1 = min(n - 1, int(math.ceil((p["x"] + p["hx"] - lo) / res)))
        j0 = max(0, int((p["y"] - p["hy"] - lo) / res))
        j1 = min(n - 1, int(math.ceil((p["y"] + p["hy"] - lo) / res)))
        if i1 < i0 or j1 < j0:
            continue
        if p["circle"]:
            sub_x = xs[j0:j1 + 1, i0:i1 + 1] * res + lo - p["x"]
            sub_y = ys[j0:j1 + 1, i0:i1 + 1] * res + lo - p["y"]
            grid[j0:j1 + 1, i0:i1 + 1] |= (sub_x ** 2 + sub_y ** 2) <= p["hx"] ** 2
        else:
            grid[j0:j1 + 1, i0:i1 + 1] = True
    return grid


def gap_window(A, B):
    """The rectangle a trace would have to thread between boxes A and B.

    Module level (was nested in analyse until 2026-08-24) so escapecheck can
    share the SAME channel-demand model instead of growing a second one. The
    qualifier this enables is the whole point: a narrow gap is a defect only
    where something has to get through it, and without that test escapecheck
    FAILed the board on X1 <-> the IMU decaps -- a crystal guard boundary
    with zero demand, i.e. correct work."""
    gx_ = max(A[0] - B[2], B[0] - A[2])
    gy_ = max(A[1] - B[3], B[1] - A[3])
    if gx_ >= gy_:                       # they face each other in X
        x0, x1 = (A[2], B[0]) if A[2] <= B[0] else (B[2], A[0])
        y0 = max(A[1], B[1])
        y1 = min(A[3], B[3])
    else:
        y0, y1 = (A[3], B[1]) if A[3] <= B[1] else (B[3], A[1])
        x0 = max(A[0], B[0])
        x1 = min(A[2], B[2])
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def seg_hits_box(p, q, box):
    # cheap: sample the segment; the windows are ~1 mm so 40 samples
    # resolve far finer than any placement decision needs
    for t in range(41):
        f = t / 40.0
        x = p[0] + (q[0] - p[0]) * f
        y = p[1] + (q[1] - p[1]) * f
        if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
            return True
    return False


def ratsnest(snap, plane_nets=("GND",)):
    """[(net, p, q)] MST edges for every non-plane net -- the demand model."""
    import placescore as ps
    nets = ps.collect_nets(snap)
    planes = ps.classify_planes(nets, list(plane_nets), True)
    rats = []
    for net, pins in nets.items():
        if net in planes or len(pins) < 2:
            continue
        pts = [p["at"] for p in pins]
        for i, j, _ in ps.mst_edges(pts):
            rats.append((net, pts[i], pts[j]))
    return rats


def analyse(snap, geo, res, outline_box):
    cachef = HERE / "cache" / "footprint-metrics.json"
    cache = json.loads(cachef.read_text(encoding="utf-8"))["footprints"]
    pads = board_pads(snap, cache)

    lo, hi = outline_box[0], outline_box[2]
    lo = math.floor(lo * 10) / 10
    hi = math.ceil(hi * 10) / 10
    grid = rasterize(pads, res, lo, hi)
    n = grid.shape[0]

    # distance (mm) from every free cell to the nearest copper
    dist = ndimage.distance_transform_edt(~grid, sampling=res)

    # inside the board, honouring the copper-to-edge keepout
    gx = np.arange(n) * res + lo
    X, Y = np.meshgrid(gx, gx)
    inb = ((X >= outline_box[0] + EDGE_KEEPOUT_MM)
           & (X <= outline_box[2] - EDGE_KEEPOUT_MM)
           & (Y >= outline_box[1] + EDGE_KEEPOUT_MM)
           & (Y <= outline_box[3] - EDGE_KEEPOUT_MM))

    via_r = geo["via_pad"] / 2 + geo["clearance"]
    trace_r = geo["w_def"] / 2 + geo["clearance"]
    via_ok = (dist >= via_r) & inb
    trace_ok = (dist >= trace_r) & inb

    area_cell = res * res
    board_area = float(inb.sum()) * area_cell
    rep = {
        "geometry_mm": geo,
        "resolution_mm": res,
        "board_area_mm2": round(board_area, 1),
        "via_capable_mm2": round(float(via_ok.sum()) * area_cell, 1),
        "trace_capable_mm2": round(float(trace_ok.sum()) * area_cell, 1),
    }
    rep["via_capable_pct"] = round(100 * rep["via_capable_mm2"] / board_area, 1)
    rep["trace_capable_pct"] = round(
        100 * rep["trace_capable_mm2"] / board_area, 1)

    # --- fanout: how far is the nearest legal via site from each pin? -----
    # distance_transform_edt of the COMPLEMENT gives, at every cell, the
    # distance to the nearest via-capable cell.
    to_via = ndimage.distance_transform_edt(~via_ok, sampling=res)

    def sample(a, x, y):
        i = int(round((x - lo) / res))
        j = int(round((y - lo) / res))
        if not (0 <= i < n and 0 <= j < n):
            return float("inf")
        return float(a[j, i])

    per_part = {}
    for p in pads:
        if not p["net"]:
            continue
        d = sample(to_via, p["x"], p["y"])
        per_part.setdefault(p["des"], []).append((d, p["pin"], p["net"]))

    counts = {c["des"]: len(c["pads"]) for c in snap["components"]}
    fanout = []
    for des, lst in per_part.items():
        if counts.get(des, 0) < 3:      # 2-pin parts escape along their own axis
            continue
        worst = max(lst)
        fanout.append({"des": des, "worst_mm": round(worst[0], 3),
                       "pin": worst[1], "net": worst[2],
                       "mean_mm": round(sum(x[0] for x in lst) / len(lst), 3)})
    fanout.sort(key=lambda r: -r["worst_mm"])
    rep["fanout"] = fanout

    # --- pairwise channel classification ---------------------------------
    import placescore as ps
    cyr, _ = ps.courtyards(snap, 0.0)      # RAW copper|body, no IPC margin
    shapes, _nsh = ps.keepout_shapes(snap, 0.0, cyr)
    cy = {d: v[0] for d, v in cyr.items()}
    comps = {c["des"]: c for c in snap["components"]}
    nets_of = {}
    for c in snap["components"]:
        nets_of[c["des"]] = {p.get("net") for p in c["pads"] if p.get("net")}

    # --- channel DEMAND ---------------------------------------------------
    # A narrow gap is only a DEFECT if the router actually needs to get
    # through it. Most of the tight gaps on a dense board are the decoupling
    # ring around a big IC, where tight is the whole point -- widening those
    # to via width would lengthen every decoupling loop and buy nothing.
    # So: build the rat's nest, and count how many OTHER nets' MST edges
    # have to cross the gap between A and B. Demand > 0 turns a narrow gap
    # from "dense, fine" into "blocked".
    rats = ratsnest(snap)          # (net, (x1,y1), (x2,y2))

    pairs = []
    ds = sorted(cy)
    for i in range(len(ds)):
        for j in range(i + 1, len(ds)):
            a, b = ds[i], ds[j]
            if comps[a]["layer"] != comps[b]["layer"]:
                continue
            A, B = cy[a], cy[b]
            gx_ = max(A[0] - B[2], B[0] - A[2])
            gy_ = max(A[1] - B[3], B[1] - A[3])
            gap = max(gx_, gy_)
            if gap > geo["two_trace"] * 1.5:
                continue                      # far apart, not a channel
            # only count pairs that actually face each other
            if gx_ > 0 and gy_ > 0:
                continue
            # The box picks the facing pairs; the real OUTLINE sets the gap.
            # Against a round body the box gap is not merely pessimistic, it
            # goes NEGATIVE for a part legitimately sitting in the free
            # corner -- R_PPS_STK read -1.616 mm "SEALED" against BT1 while
            # measuring 2.02 mm of clear board to its disc.
            ga, gb = shapes.get(a), shapes.get(b)
            if ga is not None and gb is not None:
                gap = ga.distance(gb)
                if gap > geo["two_trace"] * 1.5:
                    continue
            shared = bool(nets_of[a] & nets_of[b])
            if gap < geo["trace_min"]:
                cls = "HUG" if shared else "SEALED"
            elif gap < geo["via"]:
                cls = "DEAD"
            else:
                cls = "CHANNEL"
            demand = 0
            if cls != "CHANNEL":
                box = gap_window(A, B)
                own = nets_of[a] | nets_of[b]
                for net, p, q in rats:
                    if net in own:
                        continue
                    if seg_hits_box(p, q, box):
                        demand += 1
            pairs.append({"a": a, "b": b, "gap_mm": round(gap, 3),
                          "class": cls, "shared_net": shared,
                          "demand": demand})
    pairs.sort(key=lambda r: (-r["demand"], r["gap_mm"]))
    rep["pairs"] = pairs
    rep["tally"] = {k: sum(1 for p in pairs if p["class"] == k)
                    for k in ("HUG", "SEALED", "DEAD", "CHANNEL")}
    rep["blocked"] = [p for p in pairs
                      if p["demand"] > 0 and p["class"] in ("SEALED", "DEAD")]
    return rep


def print_report(rep, top):
    g = rep["geometry_mm"]
    print(f"viaspace -- resolution {rep['resolution_mm']} mm")
    print(f"  ladder (copper-to-copper): clearance {g['clearance']:.3f} | "
          f"trace_min {g['trace_min']:.3f} | trace_def {g['trace_def']:.3f} | "
          f"VIA {g['via']:.3f} | 2-trace {g['two_trace']:.3f} mm")
    print()
    print("VIA PLACEABILITY")
    print(f"  board area (inside {EDGE_KEEPOUT_MM:.3f} mm edge keepout)"
          f"   {rep['board_area_mm2']:9.1f} mm2")
    print(f"  where a {g['via_pad']:.1f} mm via can drop"
          f"              {rep['via_capable_mm2']:9.1f} mm2"
          f"   ({rep['via_capable_pct']}%)")
    print(f"  where a {g['w_def'] / MIL:.0f} mil trace can pass"
          f"            {rep['trace_capable_mm2']:9.1f} mm2"
          f"   ({rep['trace_capable_pct']}%)")
    print()
    print("FANOUT -- distance from each pin to the nearest legal via site")
    print("  (parts with >=3 pads; a pin with no via within ~1.5 mm cannot")
    print("   change layers locally and must detour on its own layer)")
    bad = [f for f in rep["fanout"] if f["worst_mm"] > 1.5]
    if not bad:
        print("  OK -- every multi-pin part has a via site within 1.5 mm of "
              "all its pins")
    for f in bad[:top]:
        print(f"   {f['des']:12s} worst pin {str(f['pin']):>4s} "
              f"({f['net']:<14s}) {f['worst_mm']:6.3f} mm   "
              f"mean {f['mean_mm']:.3f}")
    print()
    t = rep["tally"]
    print(f"GAP REGIMES   HUG {t['HUG']}   SEALED {t['SEALED']}   "
          f"DEAD {t['DEAD']}   CHANNEL {t['CHANNEL']}")
    print("  SEALED = nothing fits, and the parts share no net")
    print("  DEAD   = too wide to hug, too narrow for a via")
    print("  ...but a narrow gap is only a DEFECT where the rat's nest has "
          "to cross it.")
    print()
    blocked = rep["blocked"]
    if not blocked:
        print("BLOCKED CHANNELS: none -- every narrow gap on this board is "
              "between parts")
        print("  the router has no reason to thread between. Dense, not "
              "blocked.")
    else:
        print(f"BLOCKED CHANNELS ({len(blocked)}) -- narrow AND the rat's "
              f"nest crosses:")
        print("   nets  gap      pair")
        for p in blocked[:top]:
            print(f"   {p['demand']:4d}  {p['gap_mm']:6.3f}  "
                  f"{p['a']:12s} <-> {p['b']:12s} [{p['class']}]")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src", help="score a placescore snapshot")
    ap.add_argument("--res", type=float, default=0.05)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--save")
    args = ap.parse_args(argv)

    import placescore as ps
    if args.src:
        snap = json.loads(pathlib.Path(args.src).read_text(encoding="utf-8"))
    else:
        snap = ps.read_live()
    if args.save:
        pathlib.Path(args.save).write_text(json.dumps(snap), encoding="utf-8")

    poly = ps.outline_polygon(snap.get("outline_segments_mm") or [])
    if poly:
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        box = [min(xs), min(ys), max(xs), max(ys)]
    else:
        box = [-37.5, -37.5, 37.5, 37.5]

    geo = load_geometry(args.board)
    rep = analyse(snap, geo, args.res, box)
    if args.json:
        print(json.dumps(rep, indent=1))
    else:
        print_report(rep, args.top)
    return 0


if __name__ == "__main__":
    sys.exit(main())
