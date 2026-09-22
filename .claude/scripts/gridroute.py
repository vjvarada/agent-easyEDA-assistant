#!/usr/bin/env python3
"""gridroute.py -- clearance-exact residual finisher for trapped pins.

Freerouting (2026-08-22, stratos2 rev B) left 16 nets unrouted: every one a
0.4 mm-QFN pin whose outward lane is blocked by a decap column and whose
interior is walled by power lanes. FR routes at its class clearance (160 um);
the DRC matrix allows 102 um track-track / 152 um track-pad, and in exactly
that 8-50 um window live the only legal escape channels. This router works at
true matrix clearances (plus the 2 um quantization margin plancheck uses), so
it can thread what FR refuses, one net at a time, adding each result to the
obstacle field before the next.

Model: 0.1 mm grid, two routable layers (TOP/BOTTOM), 8-direction A*
(output is inherently axis+45), via moves where a 0.4/0.2 via clears both
layers. Obstacles come from the measured pad table (shape-aware: true round
pads are circles) and a merged plan of ALL existing copper. Every emitted
route must still pass plancheck -- this tool routes, plancheck judges.

Usage:
  python gridroute.py --pads .tmp/all-pads.json --plan .tmp/routes-all.json \
      --nets ACC_INT,PPS [--out plan.json]
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from plancheck import (pad_rect, pad_is_circle, seg_pad_dist,  # noqa: E402
                       pt_pad_dist, seg_seg_dist, pad_layers,
                       R_TT, R_TP, R_VP, R_VT, R_VV, R_EDGE)

STEP = 0.1          # overridable via --step (0.05 resolves sub-0.1 channels)
HALF = 37.5
N = int(round(2 * HALF / STEP)) + 1


def set_step(step):
    global STEP, N
    STEP = step
    N = int(round(2 * HALF / STEP)) + 1


TRACE_W = 0.203
HW = TRACE_W / 2


def set_width(w):
    """Route at a different trace width. Must be called BEFORE the obstacle
    field is built -- HW inflates every keep-out, so a width change after the
    fact would emit copper the field never checked."""
    global TRACE_W, HW
    TRACE_W = w
    HW = w / 2


VIA_D, VIA_DRILL = 0.4, 0.2
VIA_R = VIA_D / 2
# matrix rules minus nothing; EPS margin added so plancheck (2 um quantum)
# passes with room
# Safety margin over the DRC matrix. Floor is plancheck's EPS_QUANT (0.002):
# routes emitted with margin below that would FAIL the offline gate. Override
# via GRIDROUTE_EPS only to squeeze hand-verified micro-windows (QFN pockets).
EPS = max(0.002, float(os.environ.get("GRIDROUTE_EPS", "0.004")))
# The clearances are plancheck's, NEVER restated here. gridroute shipped with
# C_TT/C_VT hardcoded at 0.102 -- the value plancheck itself carried until
# 2026-08-23, when the board's SAFE matrix cell was raised to 0.152 and only
# plancheck was updated. gridroute kept routing at 4 mil against a board
# enforcing 6, so every route it emitted failed routecheck by ~0.04 mm
# (stratos2-comms B1, 2026-09-21: 5 via-track violations on the first route it
# returned). `netrules.py --verify` guards plancheck against the live matrix;
# it cannot guard a second copy of the same number, so there is no second copy.
C_TT = R_TT + EPS
C_TP = R_TP + EPS
C_VP = R_VP + EPS
C_VT = R_VT + EPS
C_VV = R_VV + EPS
EDGE = R_EDGE + EPS
VIA_COST = 60          # grid steps; ~6 mm of detour buys one via
LAYERS = ("TOP", "BOTTOM")


def idx(v):
    return int(round((v + HALF) / STEP))


def pos(i):
    return -HALF + i * STEP


def cells_in_disc(cx, cy, r):
    i0, i1 = max(0, idx(cx - r)), min(N - 1, idx(cx + r))
    j0, j1 = max(0, idx(cy - r)), min(N - 1, idx(cy + r))
    r2 = r * r
    for i in range(i0, i1 + 1):
        dx = pos(i) - cx
        for j in range(j0, j1 + 1):
            dy = pos(j) - cy
            if dx * dx + dy * dy <= r2:
                yield i, j


def cells_in_rect(cx, cy, hx, hy):
    i0, i1 = max(0, idx(cx - hx)), min(N - 1, idx(cx + hx))
    j0, j1 = max(0, idx(cy - hy)), min(N - 1, idx(cy + hy))
    for i in range(i0, i1 + 1):
        for j in range(j0, j1 + 1):
            yield i, j


def cells_near_rect(cx, cy, hx, hy, gap):
    """Cells whose center is within `gap` (EUCLIDEAN) of the rect. Blocking
    the axis-dilated rect instead overblocks corners by 0.41*gap — which at
    QFN escape margins (5-40 um) walls off every legal channel (verified:
    all 15 trapped pins reported NO PATH until this fix)."""
    i0, i1 = max(0, idx(cx - hx - gap) - 1), min(N - 1, idx(cx + hx + gap) + 1)
    j0, j1 = max(0, idx(cy - hy - gap) - 1), min(N - 1, idx(cy + hy + gap) + 1)
    g2 = gap * gap
    for i in range(i0, i1 + 1):
        dx = max(abs(pos(i) - cx) - hx, 0.0)
        if dx > gap:
            continue
        for j in range(j0, j1 + 1):
            dy = max(abs(pos(j) - cy) - hy, 0.0)
            if dx * dx + dy * dy <= g2:
                yield i, j


def cells_along_seg(a, b, r):
    """Cells within r of segment ab (capsule)."""
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    minx, maxx = min(ax, bx) - r, max(ax, bx) + r
    miny, maxy = min(ay, by) - r, max(ay, by) + r
    i0, i1 = max(0, idx(minx)), min(N - 1, idx(maxx))
    j0, j1 = max(0, idx(miny)), min(N - 1, idx(maxy))
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy
    r2 = r * r
    for i in range(i0, i1 + 1):
        px = pos(i)
        for j in range(j0, j1 + 1):
            py = pos(j)
            if L2 == 0:
                t = 0.0
            else:
                t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / L2))
            dx, dy = px - (ax + t * vx), py - (ay + t * vy)
            if dx * dx + dy * dy <= r2:
                yield i, j


class Field:
    """Blocked-cell masks for one target net."""

    def __init__(self, pads, plan, net):
        self.tblock = [set(), set()]   # trace-position blocked, per layer
        self.vblock = set()            # via-position blocked (all layers)
        self.goal = [set(), set()]
        self.starts = []
        border = int(round((EDGE + HW) / STEP))
        for k in range(N):
            for b in range(border + 1):
                for lay in (0, 1):
                    self.tblock[lay].update({(k, b), (k, N - 1 - b),
                                             (b, k), (N - 1 - b, k)})
                self.vblock.update({(k, b), (k, N - 1 - b),
                                    (b, k), (N - 1 - b, k)})
        for p in pads:
            hx, hy = pad_rect(p)
            same = p.get("net") == net
            lays = (0, 1) if p.get("hole") else \
                ((0,) if p.get("layer") in (1, None) else (1,))
            if same:
                for lay in lays:
                    if pad_is_circle(p):
                        self.goal[lay].update(
                            cells_in_disc(p["x_mm"], p["y_mm"], p["w_mm"] / 2))
                    else:
                        self.goal[lay].update(
                            cells_in_rect(p["x_mm"], p["y_mm"], hx, hy))
                continue
            gt, gv = C_TP + HW, C_VP + VIA_R
            if pad_is_circle(p):
                r = p["w_mm"] / 2
                tc = list(cells_in_disc(p["x_mm"], p["y_mm"], r + gt))
                vc = cells_in_disc(p["x_mm"], p["y_mm"], r + gv)
            else:
                tc = list(cells_near_rect(p["x_mm"], p["y_mm"], hx, hy, gt))
                vc = cells_near_rect(p["x_mm"], p["y_mm"], hx, hy, gv)
            for lay in lays:
                self.tblock[lay].update(tc)
            self.vblock.update(vc)     # vias exist on all layers
        for t in plan["traces"]:
            same = t["net"] == net
            lay = 0 if t["layer"] == "TOP" else 1
            hw = t["width"] / 2
            pts = t["points"]
            for k in range(len(pts) - 1):
                a, b = pts[k], pts[k + 1]
                if same:
                    self.goal[lay].update(cells_along_seg(a, b, hw))
                else:
                    self.tblock[lay].update(
                        cells_along_seg(a, b, hw + C_TT + HW))
                    self.vblock.update(
                        cells_along_seg(a, b, hw + C_VT + VIA_R))
        for v in plan["vias"]:
            same = v["net"] == net
            r = v["diameter"] / 2
            if same:
                for lay in (0, 1):
                    self.goal[lay].update(
                        cells_in_disc(v["at"][0], v["at"][1], r))
                continue
            for lay in (0, 1):
                self.tblock[lay].update(
                    cells_in_disc(v["at"][0], v["at"][1], r + C_VT + HW))
            self.vblock.update(
                cells_in_disc(v["at"][0], v["at"][1], r + C_VV + VIA_R))


DIRS = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
        (1, 1, 1.41421), (1, -1, 1.41421), (-1, 1, 1.41421), (-1, -1, 1.41421)]


def astar(field, starts, goals_by_layer):
    """starts: [(i,j,layer)]; returns [(i,j,layer)] path or None."""
    all_goals = goals_by_layer[0] | goals_by_layer[1]
    if not all_goals:
        return None
    gx = [pos(i) for i, _ in all_goals]
    gy = [pos(j) for _, j in all_goals]

    def h(i, j):
        px, py = pos(i), pos(j)
        best = 1e9
        for x, y in zip(gx, gy):
            dx, dy = abs(px - x), abs(py - y)
            d = (max(dx, dy) + 0.41421 * min(dx, dy)) / STEP
            if d < best:
                best = d
        return best

    openq = []
    dist = {}
    prev = {}
    for i, j, lay in starts:
        dist[(i, j, lay)] = 0.0
        heapq.heappush(openq, (h(i, j), 0.0, (i, j, lay)))
    while openq:
        f, g, node = heapq.heappop(openq)
        i, j, lay = node
        if g > dist.get(node, 1e18) + 1e-9:
            continue
        if (i, j) in goals_by_layer[lay]:
            path = [node]
            while node in prev:
                node = prev[node]
                path.append(node)
            return path[::-1]
        for di, dj, c in DIRS:
            ni, nj = i + di, j + dj
            if not (0 <= ni < N and 0 <= nj < N):
                continue
            if (ni, nj) in field.tblock[lay] and \
                    (ni, nj) not in goals_by_layer[lay]:
                continue
            nn = (ni, nj, lay)
            ng = g + c
            if ng < dist.get(nn, 1e18) - 1e-9:
                dist[nn] = ng
                prev[nn] = node
                heapq.heappush(openq, (ng + h(ni, nj), ng, nn))
        ol = 1 - lay
        if (i, j) not in field.vblock and (i, j) not in field.tblock[ol]:
            nn = (i, j, ol)
            ng = g + VIA_COST
            if ng < dist.get(nn, 1e18) - 1e-9:
                dist[nn] = ng
                prev[nn] = node
                heapq.heappush(openq, (ng + h(i, j), ng, nn))
    return None


def simplify(path):
    """Merge collinear runs; return [(x, y, layer)] vertices + via marks."""
    out = [path[0]]
    for k in range(1, len(path) - 1):
        (i0, j0, l0), (i1, j1, l1), (i2, j2, l2) = path[k - 1], path[k], path[k + 1]
        if l0 == l1 == l2 and (i1 - i0, j1 - j0) == (i2 - i1, j2 - j1):
            continue
        out.append(path[k])
    out.append(path[-1])
    return out


def net_islands(pads, plan, net):
    """Union-find the net's copper into connected islands (same physics as
    conncheck: overlap = contact; SMD pads on their layer, vias all layers).
    Returns a list of islands, each {'pads': [...], 'segs': [(lay,a,b,hw)],
    'vias': [(x,y,r)]}. Needed so hand-authored dive assemblies touching a
    pad are the SOURCE side of a route, not an instant goal — the old
    stranded-pad logic declared such nets 'nothing stranded' and skipped."""
    mypads = [p for p in pads if p.get("net") == net]
    segs, vias_n = [], []
    for t in plan["traces"]:
        if t["net"] != net:
            continue
        lay = 0 if t["layer"] == "TOP" else 1
        pts = t["points"]
        for k in range(len(pts) - 1):
            segs.append((lay, tuple(pts[k]), tuple(pts[k + 1]),
                         t["width"] / 2))
    for v in plan["vias"]:
        if v["net"] == net:
            vias_n.append((v["at"][0], v["at"][1], v["diameter"] / 2))
    np_, ns = len(mypads), len(segs)
    total = np_ + ns + len(vias_n)
    parent = list(range(total))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    CONTACT = 0.001
    for si, (lay, a, b, hw) in enumerate(segs):
        for pi, p in enumerate(mypads):
            lname = ("TOP", "BOTTOM")[lay]
            if lname not in pad_layers(p):
                continue
            hx, hy = pad_rect(p)
            if seg_pad_dist(p, a, b, hx, hy) - hw < CONTACT:
                union(np_ + si, pi)
        for sj in range(si + 1, ns):
            l2, a2, b2, hw2 = segs[sj]
            if l2 == lay and seg_seg_dist(a, b, a2, b2) - hw - hw2 < CONTACT:
                union(np_ + si, np_ + sj)
        for vi, (vx, vy, vr) in enumerate(vias_n):
            if seg_seg_dist(a, b, (vx, vy), (vx, vy)) - hw - vr < CONTACT:
                union(np_ + si, np_ + ns + vi)
    for vi, (vx, vy, vr) in enumerate(vias_n):
        for pi, p in enumerate(mypads):
            hx, hy = pad_rect(p)
            if pt_pad_dist(p, vx, vy, hx, hy) - vr < CONTACT:
                union(np_ + ns + vi, pi)
        for vj in range(vi + 1, len(vias_n)):
            ux, uy, ur = vias_n[vj]
            if math.hypot(ux - vx, uy - vy) - vr - ur < CONTACT:
                union(np_ + ns + vi, np_ + ns + vj)

    groups = {}
    for k in range(total):
        groups.setdefault(find(k), {"pads": [], "segs": [], "vias": []})
    for pi, p in enumerate(mypads):
        groups[find(pi)]["pads"].append(p)
    for si, s in enumerate(segs):
        groups[find(np_ + si)]["segs"].append(s)
    for vi, v in enumerate(vias_n):
        groups[find(np_ + ns + vi)]["vias"].append(v)
    return list(groups.values())


def island_cells(isl):
    """Per-layer grid cells of an island's copper: [(i, j, lay), ...]."""
    out = set()
    for p in isl["pads"]:
        lays = [0, 1] if p.get("hole") else \
            ([0] if p.get("layer") in (1, None) else [1])
        hx, hy = pad_rect(p)
        cells = (cells_in_disc(p["x_mm"], p["y_mm"], p["w_mm"] / 2)
                 if pad_is_circle(p) else
                 cells_in_rect(p["x_mm"], p["y_mm"], hx, hy))
        cl = list(cells)
        for lay in lays:
            out.update((i, j, lay) for i, j in cl)
    for lay, a, b, hw in isl["segs"]:
        out.update((i, j, lay) for i, j in cells_along_seg(a, b, hw))
    for vx, vy, vr in isl["vias"]:
        cl = list(cells_in_disc(vx, vy, vr))
        for lay in (0, 1):
            out.update((i, j, lay) for i, j in cl)
    return out


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pads", default=".tmp/all-pads.json")
    ap.add_argument("--plan", required=True,
                    help="merged plan of ALL existing copper")
    ap.add_argument("--nets", required=True)
    ap.add_argument("--out", default=".tmp/gridroute.plan.json")
    ap.add_argument("--step", type=float, default=0.1)
    ap.add_argument("--width", type=float, default=TRACE_W,
                    help="trace width mm (default 0.203). Widen for power "
                         "nets; the obstacle field is built from it.")
    args = ap.parse_args(argv)
    if args.step != STEP:
        set_step(args.step)
    set_width(args.width)

    pads = json.loads(pathlib.Path(args.pads).read_text())
    plan = json.loads(pathlib.Path(args.plan).read_text())
    targets = args.nets.split(",")
    new_traces, new_vias = [], []
    for net in targets:
        routed_this_net = False
        for _pass in range(4):   # a k-island net needs k-1 bridges
            work = {"traces": plan["traces"] + new_traces,
                    "vias": plan["vias"] + new_vias}
            islands = net_islands(pads, work, net)
            if len(islands) <= 1:
                if not routed_this_net:
                    print(f"{net}: already one island, skipping")
                break
            # source = smallest island (fewest pads, then least copper);
            # goals = every other island's cells
            islands.sort(key=lambda g: (len(g["pads"]),
                                        len(g["segs"]) + len(g["vias"])))
            field = Field(pads, work, net)
            src_cells = island_cells(islands[0])
            starts = sorted(src_cells)
            own2d = [set(), set()]
            for i, j, lay in src_cells:
                own2d[lay].add((i, j))
            goals = [field.goal[0] - own2d[0], field.goal[1] - own2d[1]]
            path = astar(field, starts, goals)
            if not path:
                print(f"{net}: NO PATH FOUND "
                      f"({len(islands)} islands remain)")
                break
            routed_this_net = True
            emit_route(net, path, new_traces, new_vias)
    out = {"name": "gridroute-residual", "traces": new_traces,
           "vias": new_vias}
    pathlib.Path(args.out).write_text(json.dumps(out, indent=1))
    print(f"-> {args.out}: {len(new_traces)} traces, {len(new_vias)} vias")


def emit_route(net, path, new_traces, new_vias):
    verts = simplify(path)
    pts, lay = [], verts[0][2]
    for k, (i, j, vl) in enumerate(verts):
        if vl != lay:
            if len(pts) > 1:
                new_traces.append({"net": net,
                                   "layer": LAYERS[lay], "width": TRACE_W,
                                   "points": pts})
            new_vias.append({"net": net, "at": [pos(verts[k-1][0]),
                                                pos(verts[k-1][1])],
                             "drill": VIA_DRILL, "diameter": VIA_D})
            pts = [[round(pos(i), 4), round(pos(j), 4)]]
            lay = vl
        else:
            pt = [round(pos(i), 4), round(pos(j), 4)]
            if not pts or pts[-1] != pt:
                pts.append(pt)
    if len(pts) > 1:
        new_traces.append({"net": net, "layer": LAYERS[lay],
                           "width": TRACE_W, "points": pts})
    nv = sum(1 for v in new_vias if v["net"] == net)
    print(f"{net}: routed, {nv} via(s), "
          f"{sum(len(t['points'])-1 for t in new_traces if t['net']==net)}"
          " segs")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
