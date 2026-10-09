#!/usr/bin/env python3
"""plancheck.py -- verify a tracegen routing plan against the live board's
measured pad geometry BEFORE drawing anything (stage-5 gate of
knowledge/pcb-layout-methodology.md).

Why this exists (2026-08-21): hand-derived clearance arithmetic around a
0.4 mm QFN produced collisions twice (the v2 USB drop at x=0.749 sat 0.06 mm
INSIDE a U13 pad because pad [w,h] is template-frame and p.rotation must be
applied). Every proposed segment/via is checked here against every pad, every
other plan primitive, and the board outline, with the DRC matrix's real
numbers -- so the iteration happens offline in seconds instead of as live DRC
archaeology.

Model (verified on this board):
- pad rect = [w,h] from p.pad rotated by p.rotation (absolute, RADIANS;
  90/270 swap the extents). Non-orthogonal rotations use the rotated-corner
  AABB (conservative).
- pads with a hole exist on ALL layers; SMD pads only on their own layer.
- traces are capsules (segment + width/2); vias are circles (diameter/2),
  present on all layers.
- same-net contact is legal everywhere and skipped.

Rules (mm) default to the JLCPCB Multiple-Layers preset matrix recorded in
boards/<b>/netclasses.json drc_matrix_mm, with these keys:
  track-track 0.102 | track-pad 0.152 | via-pad 0.152 | via-track 0.102
  via-via 0.15 | pad-hole extra via pad rect | outline 0.30
Gaps in [rule, rule+0.02) are reported as MARGINAL (pass, but verify live).

Usage:
  python plancheck.py plan.json [--pads .tmp/all-pads.json] [--json]
Exit 0 clean / 1 violations.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# track-track was 0.102 (4 mil) until 2026-08-23, when the board's SAFE matrix
# cell [0][0] was raised to 5.9843 mil so the matrix is uniform. This constant
# was not raised with it, so for two days these checkers judged track-track at
# 4 mil on a board enforcing 6 -- passing routes its DRC rejects by 0.05 mm.
# Exactly the R_VT defect below, repeated. Verified against the live matrix
# 2026-08-25; `netrules.py --verify` now fails if the two ever diverge again.
R_TT = 0.152   # track-track
R_TP = 0.152   # track-pad
R_VP = 0.152   # via-pad
# via-track is 6 mil on this board's matrix, NOT the 4 mil of track-track:
# read off a live pcb_Drc.check(false,true,true) row ("should be >= 6mil",
# 2026-08-22). The old 0.102 let 375 real violations through every gate.
R_VT = 0.1524  # via-track
R_VV = 0.150   # via-via
R_EDGE = 0.30  # copper to board outline
MARGIN_NOTE = 0.020
# two geometry models of the same board disagree by sub-um rounding (0.1 um
# coordinate quanta on both sides): a shortfall below EPS_QUANT is at-rule
# within manufacturing precision (fab tolerance is +/-25 um), reported as
# marginal rather than FAIL. 2 um cannot mask a real violation.
EPS_QUANT = 0.002
BOARD_HALF = 37.5  # |x|,|y| of outline (75x75 centered)

LAYER_TOP, LAYER_BOT = "TOP", "BOTTOM"


def pad_rect(p):
    """Board-frame half-extents (hx, hy) with rotation applied."""
    w, h = p["w_mm"], p["h_mm"]
    rot = p["rot_deg"] % 360
    if rot % 180 == 90:
        w, h = h, w
    elif rot % 90 != 0:
        rad = math.radians(rot)
        c, s = abs(math.cos(rad)), abs(math.sin(rad))
        w, h = w * c + h * s, w * s + h * c
    return w / 2.0, h / 2.0


def pad_is_circle(p):
    """True round pads (ELLIPSE w==h) are circles, not squares — modelling
    them as rects flags phantom corner hits on tangent 45-degree traces
    (2026-08-21: 20+ false FAILs on J1's round TH pads)."""
    return p.get("shape") == "ELLIPSE" and abs(p["w_mm"] - p["h_mm"]) < 1e-6


def seg_pad_dist(p, a, b, hx, hy):
    if pad_is_circle(p):
        return seg_seg_dist(a, b, (p["x_mm"], p["y_mm"]),
                            (p["x_mm"], p["y_mm"])) - p["w_mm"] / 2.0
    return seg_rect_dist(a, b, p["x_mm"], p["y_mm"], hx, hy)


def pt_pad_dist(p, px, py, hx, hy):
    if pad_is_circle(p):
        return math.hypot(px - p["x_mm"], py - p["y_mm"]) - p["w_mm"] / 2.0
    return pt_rect_dist(px, py, p["x_mm"], p["y_mm"], hx, hy)


def pad_layers(p):
    if p.get("hole"):
        return (LAYER_TOP, LAYER_BOT)
    return (LAYER_TOP,) if p.get("layer") in (1, None) else (LAYER_BOT,)


def seg_seg_dist(a1, a2, b1, b2):
    def d2(p, q):
        return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2

    def seg_pt(p, a, b):
        ax, ay = b[0] - a[0], b[1] - a[1]
        L2 = ax * ax + ay * ay
        if L2 == 0:
            return d2(p, a)
        t = max(0.0, min(1.0, ((p[0] - a[0]) * ax + (p[1] - a[1]) * ay) / L2))
        return d2(p, (a[0] + t * ax, a[1] + t * ay))

    def ccw(A, B, C):
        return (C[1] - A[1]) * (B[0] - A[0]) - (B[1] - A[1]) * (C[0] - A[0])

    if (ccw(a1, a2, b1) * ccw(a1, a2, b2) < 0 and
            ccw(b1, b2, a1) * ccw(b1, b2, a2) < 0):
        return 0.0
    return math.sqrt(min(seg_pt(b1, a1, a2), seg_pt(b2, a1, a2),
                         seg_pt(a1, b1, b2), seg_pt(a2, b1, b2)))


def seg_rect_dist(a, b, cx, cy, hx, hy):
    """Distance from segment ab to axis-aligned rect (0 if intersecting)."""
    def inside(p):
        return abs(p[0] - cx) <= hx and abs(p[1] - cy) <= hy
    if inside(a) or inside(b):
        return 0.0
    corners = [(cx - hx, cy - hy), (cx + hx, cy - hy),
               (cx + hx, cy + hy), (cx - hx, cy + hy)]
    best = float("inf")
    for k in range(4):
        d = seg_seg_dist(a, b, corners[k], corners[(k + 1) % 4])
        if d < best:
            best = d
        if best == 0.0:
            return 0.0
    return best


def pt_rect_dist(px, py, cx, cy, hx, hy):
    dx = max(abs(px - cx) - hx, 0.0)
    dy = max(abs(py - cy) - hy, 0.0)
    return math.hypot(dx, dy)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("plan")
    ap.add_argument("--pads", default=".tmp/all-pads.json")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    plan = json.loads(pathlib.Path(args.plan).read_text(encoding="utf-8"))
    pads = json.loads(pathlib.Path(args.pads).read_text(encoding="utf-8"))
    # the default pads file is whatever board last wrote it: on 2026-10-03 it was another board's from two
    # weeks earlier and reported pads (+5V, BENCH_3V3) that do not exist on the board being routed
    import time as _t
    _age_h = (_t.time() - pathlib.Path(args.pads).stat().st_mtime) / 3600
    if _age_h > 24 and not args.json:
        print(f"WARNING: pads file {args.pads} is {_age_h / 24:.1f} days old -- its pad findings may be another "
              f"board's; refresh it, or pass --pads with an empty list to check the plan against itself only")

    traces = plan.get("traces", [])
    vias = plan.get("vias", [])
    segs = []  # (net, layer, a, b, halfw, trace_idx)
    for ti, t in enumerate(traces):
        pts = t["points"]
        for k in range(len(pts) - 1):
            segs.append((t["net"], t.get("layer", "TOP"),
                         tuple(pts[k]), tuple(pts[k + 1]),
                         t["width"] / 2.0, ti))

    viol, marginal = [], []

    def check(kind, gap, rule, desc):
        if gap < rule - EPS_QUANT:
            viol.append((kind, gap, rule, desc))
        elif gap < rule + MARGIN_NOTE:
            marginal.append((kind, gap, rule, desc))

    # segments / vias vs pads
    for p in pads:
        hx, hy = pad_rect(p)
        pl = pad_layers(p)
        pnet = p.get("net")
        ptag = f"pad({p['x_mm']:.2f},{p['y_mm']:.2f} net={pnet or '-'})"
        for net, layer, a, b, hw, ti in segs:
            if net == pnet or layer not in pl:
                continue
            d = seg_pad_dist(p, a, b, hx, hy) - hw
            if d < R_TP + MARGIN_NOTE:
                check("track-pad", d, R_TP,
                      f"{net} T{ti} {a}->{b} vs {ptag}")
        for vi, v in enumerate(vias):
            if v["net"] == pnet:
                continue
            d = pt_pad_dist(p, v["at"][0], v["at"][1],
                            hx, hy) - v["diameter"] / 2
            if d < R_VP + MARGIN_NOTE:
                check("via-pad", d, R_VP,
                      f"{v['net']} V{vi}@{tuple(v['at'])} vs {ptag}")

    # segment vs segment (different nets, same layer)
    for i in range(len(segs)):
        n1, l1, a1, b1, w1, t1 = segs[i]
        for j in range(i + 1, len(segs)):
            n2, l2, a2, b2, w2, t2 = segs[j]
            if n1 == n2 or l1 != l2:
                continue
            d = seg_seg_dist(a1, b1, a2, b2) - w1 - w2
            if d < R_TT + MARGIN_NOTE:
                check("track-track", d, R_TT,
                      f"{n1} T{t1} {a1}->{b1} vs {n2} T{t2} {a2}->{b2} [{l1}]")

    # vias vs segments and vias (vias are on all layers)
    for vi, v in enumerate(vias):
        vr = v["diameter"] / 2
        vx, vy = v["at"]
        for net, layer, a, b, hw, ti in segs:
            if net == v["net"]:
                continue
            d = seg_seg_dist((vx, vy), (vx, vy), a, b) - vr - hw
            if d < R_VT + MARGIN_NOTE:
                check("via-track", d, R_VT,
                      f"{v['net']} V{vi}@{(vx, vy)} vs {net} T{ti} {a}->{b}")
        for vj in range(vi + 1, len(vias)):
            u = vias[vj]
            if u["net"] == v["net"]:
                continue
            d = math.hypot(u["at"][0] - vx, u["at"][1] - vy) \
                - vr - u["diameter"] / 2
            if d < R_VV + MARGIN_NOTE:
                check("via-via", d, R_VV,
                      f"{v['net']} V{vi} vs {u['net']} V{vj}")

    # board edge
    for net, layer, a, b, hw, ti in segs:
        m = max(abs(a[0]), abs(b[0]), abs(a[1]), abs(b[1])) + hw
        d = BOARD_HALF - m
        if d < R_EDGE + MARGIN_NOTE:
            check("edge", d, R_EDGE, f"{net} T{ti} {a}->{b}")
    for vi, v in enumerate(vias):
        m = max(abs(v["at"][0]), abs(v["at"][1])) + v["diameter"] / 2
        check("edge", BOARD_HALF - m, R_EDGE, f"{v['net']} V{vi}") \
            if BOARD_HALF - m < R_EDGE + MARGIN_NOTE else None

    if args.json:
        print(json.dumps({"violations": viol, "marginal": marginal}))
    else:
        for kind, gap, rule, desc in sorted(viol, key=lambda x: x[1]):
            print(f"FAIL {kind}: gap {gap*39.37:6.2f} mil "
                  f"(need {rule*39.37:.1f}) {desc}")
        for kind, gap, rule, desc in sorted(marginal, key=lambda x: x[1]):
            print(f"note {kind}: gap {gap*39.37:6.2f} mil "
                  f"(rule {rule*39.37:.1f}) {desc}")
        print(f"\n{len(segs)} segments, {len(vias)} vias: "
              f"{len(viol)} violation(s), {len(marginal)} marginal")
    return 1 if viol else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
