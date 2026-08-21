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
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from plancheck import pad_rect, pad_is_circle  # noqa: E402

STEP = 0.1          # overridable via --step (0.05 resolves sub-0.1 channels)
HALF = 37.5
N = int(round(2 * HALF / STEP)) + 1


def set_step(step):
    global STEP, N
    STEP = step
    N = int(round(2 * HALF / STEP)) + 1
TRACE_W = 0.203
HW = TRACE_W / 2
VIA_D, VIA_DRILL = 0.4, 0.2
VIA_R = VIA_D / 2
# matrix rules minus nothing; EPS margin added so plancheck (2 um quantum)
# passes with room
EPS = 0.004
C_TT = 0.102 + EPS
C_TP = 0.152 + EPS
C_VP = 0.152 + EPS
C_VT = 0.102 + EPS
C_VV = 0.150 + EPS
EDGE = 0.30 + EPS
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


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pads", default=".tmp/all-pads.json")
    ap.add_argument("--plan", required=True,
                    help="merged plan of ALL existing copper")
    ap.add_argument("--nets", required=True)
    ap.add_argument("--out", default=".tmp/gridroute.plan.json")
    ap.add_argument("--step", type=float, default=0.1)
    args = ap.parse_args(argv)
    if args.step != STEP:
        set_step(args.step)

    pads = json.loads(pathlib.Path(args.pads).read_text())
    plan = json.loads(pathlib.Path(args.plan).read_text())
    targets = args.nets.split(",")
    new_traces, new_vias = [], []
    for net in targets:
        work = {"traces": plan["traces"] + new_traces,
                "vias": plan["vias"] + new_vias}
        field = Field(pads, work, net)
        # stranded component: pads with no same-net copper endpoint nearby
        npads = [p for p in pads if p.get("net") == net]
        touched = []
        for p in npads:
            near = False
            for t in work["traces"]:
                if t["net"] != net:
                    continue
                for pt in (t["points"][0], t["points"][-1]):
                    if math.dist(pt, (p["x_mm"], p["y_mm"])) < 0.9:
                        near = True
            touched.append(near)
        stranded = [p for p, t in zip(npads, touched) if not t]
        if not stranded:
            print(f"{net}: nothing stranded, skipping")
            continue
        src = stranded[0]
        starts = [(i, j, 0) for i, j in
                  cells_in_rect(src["x_mm"], src["y_mm"], *pad_rect(src))]
        # goals: same-net cells EXCLUDING the source pad's own cells
        own = set(cells_in_rect(src["x_mm"], src["y_mm"], *pad_rect(src)))
        goals = [field.goal[0] - own, field.goal[1] - own]
        path = astar(field, starts, goals)
        if not path:
            print(f"{net}: NO PATH FOUND")
            continue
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
    out = {"name": "gridroute-residual", "traces": new_traces,
           "vias": new_vias}
    pathlib.Path(args.out).write_text(json.dumps(out, indent=1))
    print(f"-> {args.out}: {len(new_traces)} traces, {len(new_vias)} vias")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
