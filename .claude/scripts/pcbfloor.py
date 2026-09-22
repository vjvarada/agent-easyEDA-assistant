#!/usr/bin/env python3
"""pcbfloor.py -- arrange the subsystem BLOCKS relative to each other.

Stage P4 of knowledge/pcb-placement-pipeline.md, run AFTER pcblayout.py has
solved each block internally. Blocks move as RIGID bodies: every member gets
the same translation, so the verified intra-block geometry (decoupler
distances, return-terminal orientation, body clearances) survives byte-exact.
An earlier draft placed anchors first and re-gathered satellites afterwards;
rigid translation replaced it because re-solving on moved anchors can only
lose information the block solve already earned.

Method, all deterministic:
  1. MEASURE  each block's real bounding box from the live board
              (outline_local per member -- copper UNION layer-48 body).
  2. SEED     Laplacian-eigenvector projection of the block connectivity
              graph (NS-Place's initialisation): blocks sharing many nets
              land near each other with no iteration.
  3. LEGALIZE scale onto a working envelope, pin connector-anchored blocks
              to their nearest edge (restriction, not penalty), push apart
              until no two block boxes are closer than --block-gap, snap
              every translation to the grid.
  4. ORIENT   greedy whole-block rotation search (0/90/180/270 about the
              block centre, members rotate WITH it so intra-block geometry
              still survives byte-exact): for each block pick the delta
              minimising the EXTERNAL rat's nest -- per-net MST length over
              real pin positions plus a penalty per edge crossing -- so a
              multi-pin IC's pins end up facing the blocks they talk to.
              Edge-pinned connector blocks pay an extra cost when their
              anchor connector's pins turn away from the pinned edge.
              90/270 swap a block's w/h, so orient and legalize alternate
              until the choice is stable (2 rounds is enough in practice).

--block-gap (default 2 mm) is the "tell the subsystems apart" margin: it
separates block BOXES, on top of the intra-block part clearance. The
envelope is provisional -- no outline exists on this board -- and is sized
from the measured block area at --density unless --board-mm is given.

Unassigned parts (e.g. test points, which probe scattered signals and
belong to no cluster) are parked in a row below the envelope so they stay
visible and out of the way.

Usage:
    python pcbfloor.py blocks.json --check          # report, write nothing
    python pcbfloor.py blocks.json -o floor.place.json
    python pcbplace.py floor.place.json --apply
    python placescore.py
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import os
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
sys.path.insert(0, str(HERE))

import pcbmetrics as pm  # noqa: E402
import placescore as ps  # noqa: E402

CACHE = CACHE_DIR / "footprint-metrics.json"
BOTTOM = 2


def part_box(c, cache):
    e = cache.get(c.get("footprint") or "")
    if not e:
        return None
    bb = pm.outline_local(e, 0.0)
    pts = []
    for lx, ly in ((bb[0], bb[1]), (bb[0], bb[3]),
                   (bb[2], bb[1]), (bb[2], bb[3])):
        rx, ry = pm.apply_transform((lx, ly), c["rot"], c["layer"] == BOTTOM,
                                    pm.fitted_transform())
        pts.append((c["at_mm"][0] + rx, c["at_mm"][1] + ry))
    return [min(p[0] for p in pts), min(p[1] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts)]


def measure_blocks(blocks, comps, cache):
    out = {}
    for b in blocks:
        ids = [b["anchor"]] + [p["id"] for p in b["parts"]]
        boxes = [bx for i in ids if i in comps
                 for bx in [part_box(comps[i], cache)] if bx]
        if not boxes:
            continue
        bb = [min(x[0] for x in boxes), min(x[1] for x in boxes),
              max(x[2] for x in boxes), max(x[3] for x in boxes)]
        out[b["name"]] = {"anchor": b["anchor"], "members": ids, "bb": bb,
                          "w": bb[2] - bb[0], "h": bb[3] - bb[1]}
    return out


def connectivity(geo, snap, planes):
    owner = {i: n for n, g in geo.items() for i in g["members"]}
    w = {}
    for net, pins in ps.collect_nets(snap).items():
        if net in planes:
            continue
        bs = sorted({owner[p["des"]] for p in pins if p["des"] in owner})
        for i in range(len(bs)):
            for j in range(i + 1, len(bs)):
                w[(bs[i], bs[j])] = w.get((bs[i], bs[j]), 0) + 1
    return w


def spectral_seed(names, wgt):
    import numpy as np
    n = len(names)
    idx = {nm: i for i, nm in enumerate(names)}
    A = np.zeros((n, n))
    for (a, b), v in wgt.items():
        A[idx[a], idx[b]] = A[idx[b], idx[a]] = v
    d = A.sum(1)
    d[d == 0] = 1
    Dh = np.diag(1 / np.sqrt(d))
    L = np.eye(n) - Dh @ A @ Dh
    _vals, vecs = np.linalg.eigh(L)
    return {nm: (float(vecs[idx[nm], 1]), float(vecs[idx[nm], 2]))
            for nm in names}


def scale_into(names, pos, bw, bh):
    """Spectral coordinates -> envelope-frame box centres (mm)."""
    xs = [pos[n][0] for n in names]
    ys = [pos[n][1] for n in names]
    sx = (bw * 0.75) / max(max(xs) - min(xs), 1e-9)
    sy = (bh * 0.75) / max(max(ys) - min(ys), 1e-9)
    return {n: [(pos[n][0] - min(xs)) * sx + bw * 0.125,
                (pos[n][1] - min(ys)) * sy + bh * 0.125] for n in names}


def legalize(names, geo, P, bw, bh, edge_blocks, gap, iters=600,
             locked=frozenset(), obstacles=()):
    """Push-apart. `locked` blocks (human-placed members) never move at all;
    `obstacles` are static boxes in envelope coordinates (mounting holes,
    locked loose parts) that blocks are pushed away from."""
    def clamp(n):
        g = geo[n]
        P[n][0] = min(max(P[n][0], g["w"] / 2), bw - g["w"] / 2)
        P[n][1] = min(max(P[n][1], g["h"] / 2), bh - g["h"] / 2)

    def immovable(n, axis):
        return n in locked or frozen.get(n) == axis

    frozen, pinned = {}, {}
    for n in edge_blocks:
        if n in locked:
            continue
        x, y = P[n]
        g = geo[n]
        _, side = min([(x, "W"), (bw - x, "E"), (y, "S"), (bh - y, "N")])
        if side in ("W", "E"):
            P[n][0] = g["w"] / 2 if side == "W" else bw - g["w"] / 2
            frozen[n] = 0
        else:
            P[n][1] = g["h"] / 2 if side == "S" else bh - g["h"] / 2
            frozen[n] = 1
        pinned[n] = side

    overlapping = True
    for _ in range(iters):
        overlapping = False
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = names[i], names[j]
                if a in locked and b in locked:
                    continue      # two human placements never fight
                ga, gb = geo[a], geo[b]
                dx = P[b][0] - P[a][0]
                dy = P[b][1] - P[a][1]
                ox = (ga["w"] + gb["w"]) / 2 + gap - abs(dx)
                oy = (ga["h"] + gb["h"]) / 2 + gap - abs(dy)
                if ox <= 0 or oy <= 0:
                    continue
                overlapping = True
                if ox < oy:
                    axis, push, s = 0, ox, (1 if dx >= 0 else -1)
                else:
                    axis, push, s = 1, oy, (1 if dy >= 0 else -1)
                # Two blocks pinned to the same edge freeze the same axis;
                # if that is also the cheap separation axis, neither can
                # move and the loop spins to its cap reporting overlap.
                # Separate along the other axis instead.
                if immovable(a, axis) and immovable(b, axis):
                    axis = 1 - axis
                    push = oy if axis == 1 else ox
                    s = (1 if (dy if axis == 1 else dx) >= 0 else -1)
                for n, k in ((a, -s), (b, s)):
                    if immovable(n, axis):
                        continue
                    other = b if n == a else a
                    share = push if immovable(other, axis) else push / 2
                    P[n][axis] += k * share
                if a not in locked:
                    clamp(a)
                if b not in locked:
                    clamp(b)
            # static obstacles: only the block moves
            n = names[i]
            if n in locked:
                continue
            g = geo[n]
            for obx in obstacles:
                ocx = (obx[0] + obx[2]) / 2
                ocy = (obx[1] + obx[3]) / 2
                ow = obx[2] - obx[0]
                oh = obx[3] - obx[1]
                dx = P[n][0] - ocx
                dy = P[n][1] - ocy
                ox = (g["w"] + ow) / 2 + gap - abs(dx)
                oy = (g["h"] + oh) / 2 + gap - abs(dy)
                if ox <= 0 or oy <= 0:
                    continue
                overlapping = True
                if ox < oy:
                    axis, push, s = 0, ox, (1 if dx >= 0 else -1)
                else:
                    axis, push, s = 1, oy, (1 if dy >= 0 else -1)
                if frozen.get(n) == axis:
                    axis = 1 - axis
                    push = oy if axis == 1 else ox
                    s = (1 if (dy if axis == 1 else dx) >= 0 else -1)
                    if frozen.get(n) == axis:
                        continue
                P[n][axis] += s * push
                clamp(n)
        if not overlapping:
            break
    return P, overlapping, pinned


# --------------------------------------------------------------------------
# whole-block orientation search
# --------------------------------------------------------------------------
ROTS = (0, 90, 270, 180)          # 0 first: ties keep the current orientation
CROSS_W = 10.0                    # one rat's-nest crossing "costs" 10 mm wire
EDGE_W = 3.0                      # per-mm cost of a connector facing inward


def _rot_rel(rel, delta):
    if delta == 0:
        return rel
    c, s = {90: (0, 1), 180: (-1, 0), 270: (0, -1)}[delta]
    return [(x * c - y * s, x * s + y * c) for x, y in rel]


def _seg_cross(a, b, c, d):
    """Proper crossing of open segments ab, cd (shared endpoints don't count).

    A rat's-nest edge pair that merely meets at a pin is not a crossing; only
    a genuine X forces one net to route around the other.
    """
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)
    o1, o2 = orient(a, b, c), orient(a, b, d)
    o3, o4 = orient(c, d, a), orient(c, d, b)
    return o1 != o2 and o3 != o4 and 0 not in (o1, o2, o3, o4)


def block_pins(geo, comps):
    """Per block: pin (net, rel-to-block-centre) lists + anchor pin rels +
    whether every member sits on the top layer (rotation is only proven for
    the fitted top-layer transform; a bottom member locks its block at 0)."""
    out = {}
    for n, g in geo.items():
        cx = (g["bb"][0] + g["bb"][2]) / 2
        cy = (g["bb"][1] + g["bb"][3]) / 2
        pins, anchor_rel, top_only = [], [], True
        for m in g["members"]:
            c = comps.get(m)
            if not c:
                continue
            if c["layer"] == BOTTOM:
                top_only = False
            for p in c["pads"]:
                rel = (p["at_mm"][0] - cx, p["at_mm"][1] - cy)
                if p["net"]:
                    pins.append((p["net"], rel))
                if m == g["anchor"]:
                    anchor_rel.append(rel)
        out[n] = {"pins": pins, "anchor_rel": anchor_rel, "top": top_only,
                  "centre": (cx, cy)}
    return out


def _ratsnest_cost(names, bp, P, deltas, planes, pinned, bw, bh):
    """External-nets MST length + crossing penalty + connector-inward cost."""
    import placescore as _ps
    nets = {}
    for n in names:
        rel = _rot_rel([r for _, r in bp[n]["pins"]], deltas[n])
        for (net, _), (rx, ry) in zip(bp[n]["pins"], rel):
            if net in planes:
                continue
            nets.setdefault(net, []).append((n, (P[n][0] + rx, P[n][1] + ry)))
    edges, length = [], 0.0
    for pins in nets.values():
        blocks = {b for b, _ in pins}
        if len(blocks) < 2:
            continue                      # internal net: orientation-neutral
        pts = [p for _, p in pins]
        for i, j, d in _ps.mst_edges(pts):
            edges.append((pts[i], pts[j]))
            length += d
    crossings = sum(_seg_cross(a1, a2, b1, b2)
                    for k, (a1, a2) in enumerate(edges)
                    for b1, b2 in edges[k + 1:])
    edge_cost = 0.0
    for n, side in pinned.items():
        rel = _rot_rel(bp[n]["anchor_rel"], deltas[n])
        if not rel:
            continue
        mx = sum(r[0] for r in rel) / len(rel) + P[n][0]
        my = sum(r[1] for r in rel) / len(rel) + P[n][1]
        dist = {"W": mx, "E": bw - mx, "S": my, "N": bh - my}[side]
        edge_cost += EDGE_W * max(dist, 0.0)
    return length + CROSS_W * crossings + edge_cost, crossings, length


def orient_blocks(names, geo, bp, P, planes, pinned, bw, bh, passes=4,
                  locked=frozenset()):
    """Greedy per-block rotation, big pin counts first; returns deltas."""
    deltas = {n: 0 for n in names}
    order = sorted(names, key=lambda n: -len(bp[n]["pins"]))
    cost, x0, l0 = _ratsnest_cost(names, bp, P, deltas, planes, pinned,
                                  bw, bh)
    print(f"  orient: start cost {cost:.0f} ({x0} crossings, "
          f"{l0:.0f} mm external MST)")
    for it in range(passes):
        changed = False
        for n in order:
            if not bp[n]["top"] or n in locked:
                continue
            best = (cost, deltas[n])
            for d in ROTS:
                if d == deltas[n]:
                    continue
                trial = dict(deltas, **{n: d})
                c, _, _ = _ratsnest_cost(names, bp, P, trial, planes,
                                         pinned, bw, bh)
                if c < best[0] - 1e-9:
                    best = (c, d)
            if best[1] != deltas[n]:
                deltas[n] = best[1]
                cost = best[0]
                changed = True
        if not changed:
            break
    cost, x1, l1 = _ratsnest_cost(names, bp, P, deltas, planes, pinned,
                                  bw, bh)
    rotated = {n: d for n, d in deltas.items() if d}
    print(f"  orient: final cost {cost:.0f} ({x1} crossings, "
          f"{l1:.0f} mm external MST), rotated {len(rotated)}: "
          + (", ".join(f"{n}+{d}" for n, d in sorted(rotated.items()))
             or "none"))
    return deltas


FLOW_META = {"flow": {}, "edge": {}, "repeat": {}}   # set by main() from the plan: rank, edge, repeat-key
FLOW_W = 0.2        # mm of attractor pull per mm a block sits off its flow column (a bias, not a column)
REPEAT_W = 0.4      # per mm a repeated block sits off its twin's column


def mask_place(names, geo, comps, cache, snap, planes, locked_blocks,
               obstacles, bw, bh, ox, oy, gap, res=0.5, step=1.0):
    """Silhouette packing: blocks occupy their MEMBER footprints, not their
    bounding box. The stack header is a thin L, the rtc block a T -- boxing
    them wasted the very space this board is short of (verified: bbox
    packing needed 77% occupancy and cost +100% ratsnest crossings).

    Occupancy is a boolean grid at `res` mm. Each block's mask is the union
    of its member outline boxes dilated by gap/2 (so any two blocks keep
    `gap` between PARTS, while their empty bbox regions interleave freely).
    Placement is greedy in connectivity order -- each block lands at the
    legal position+rotation minimising the pull of its external nets toward
    everything already placed (pin-group centroids, math-CCW rotation
    matching the emission transform), then one refinement pass re-places
    each block under full information. Returns (P, deltas, stray_pos) or
    None when some block fits nowhere (caller falls back to bl_pack)."""
    import numpy as np
    W, H = int(math.ceil(bw / res)), int(math.ceil(bh / res))
    half = gap / 2

    def paint(arr, box):
        x0 = max(int(box[0] / res), 0)
        y0 = max(int(box[1] / res), 0)
        x1 = min(int(math.ceil(box[2] / res)), arr.shape[1])
        y1 = min(int(math.ceil(box[3] / res)), arr.shape[0])
        if x1 > x0 and y1 > y0:
            arr[y0:y1, x0:x1] = True

    # member boxes per block, envelope-relative to the block's bb origin
    member_boxes, net_pins = {}, {}
    for n in names:
        g = geo[n]
        rel, pins = [], {}
        for m in g["members"]:
            c = comps.get(m)
            bx = part_box(c, cache) if c else None
            if bx:
                rel.append([bx[0] - g["bb"][0], bx[1] - g["bb"][1],
                            bx[2] - g["bb"][0], bx[3] - g["bb"][1]])
            for p in (c or {}).get("pads", []):
                if p["net"] and p["net"] not in planes:
                    pins.setdefault(p["net"], []).append(
                        (p["at_mm"][0] - (g["bb"][0] + g["bb"][2]) / 2,
                         p["at_mm"][1] - (g["bb"][1] + g["bb"][3]) / 2))
        member_boxes[n] = rel
        net_pins[n] = {net: (sum(q[0] for q in v) / len(v),
                             sum(q[1] for q in v) / len(v))
                       for net, v in pins.items()}

    def base_mask(n):
        g = geo[n]
        w_mm = g["bb"][2] - g["bb"][0] + gap
        h_mm = g["bb"][3] - g["bb"][1] + gap
        m = np.zeros((int(math.ceil(h_mm / res)) + 1,
                      int(math.ceil(w_mm / res)) + 1), bool)
        for b in member_boxes[n]:
            paint(m, [b[0], b[1], b[2] + gap, b[3] + gap])
        return m

    # math-CCW rotation of a [y,x] y-up mask is np.rot90(m, k=3) -- k=1 is
    # CLOCKWISE for this axis order. VERIFIED numerically (L-shape point set
    # vs (x,y)->(-y,x)) because the emission transform must agree with the
    # mask or every rotated block ships 90 degrees off its tested position;
    # the first guess (k=1) was indeed the wrong direction.
    ROTK = {0: 0, 90: 3, 180: 2, 270: 1}

    def rot_centroid(cxy, d):
        c, s = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[d]
        return (cxy[0] * c - cxy[1] * s, cxy[0] * s + cxy[1] * c)

    # net attractor centroids seeded by everything locked
    attract = {}

    def add_pins(des_list):
        for m in des_list:
            c = comps.get(m)
            for p in (c or {}).get("pads", []):
                if p["net"] and p["net"] not in planes:
                    sx, sy, k = attract.get(p["net"], (0.0, 0.0, 0))
                    attract[p["net"]] = (sx + p["at_mm"][0] - ox,
                                         sy + p["at_mm"][1] - oy, k + 1)

    board = np.zeros((H, W), bool)
    for b in obstacles:
        paint(board, [b[0] - half, b[1] - half, b[2] + half, b[3] + half])
    for des, c in comps.items():
        if c.get("lock") and des not in {m for g2 in geo.values()
                                         for m in g2["members"]}:
            add_pins([des])
    for n in locked_blocks:
        g = geo[n]
        for b in member_boxes[n]:
            paint(board, [b[0] + g["bb"][0] - ox - half,
                          b[1] + g["bb"][1] - oy - half,
                          b[2] + g["bb"][0] - ox + half,
                          b[3] + g["bb"][1] - oy + half])
        add_pins(g["members"])

    wgt_total = {}
    for n in names:
        wgt_total[n] = sum(len(v) for v in net_pins[n].values())

    P, deltas = {}, {}
    free = [n for n in names if n not in locked_blocks]

    def tie_to_placed(n):
        return sum(1 for net in net_pins[n] if net in attract)

    def place_one(n, brd):
        g = geo[n]
        bcx = (g["bb"][2] - g["bb"][0]) / 2
        bcy = (g["bb"][3] - g["bb"][1]) / 2
        m0 = base_mask(n)
        best = None
        st = max(int(round(step / res)), 1)
        flow = FLOW_META["flow"].get(n)
        nranks = FLOW_META.get("nranks") or 1
        edge = FLOW_META["edge"].get(n)
        rkey = FLOW_META["repeat"].get(n)
        twin = next((P[m] for m in P if m != n and FLOW_META["repeat"].get(m) == rkey), None) if rkey else None
        twin_rot = next((deltas[m] for m in deltas if m != n and FLOW_META["repeat"].get(m) == rkey), None) if rkey else None
        rots = (twin_rot,) if twin_rot is not None else (0, 90, 180, 270)
        for d in rots:
            mk = np.rot90(m0, ROTK[d])
            h, w = mk.shape
            if h > H or w > W:
                continue
            offs = {net: rot_centroid(c_, d)
                    for net, c_ in net_pins[n].items() if net in attract}
            for cy in range(0, H - h + 1, st):
                for cx in range(0, W - w + 1, st):
                    # an EDGE block (a connector) lives in its edge band, nowhere else
                    if edge == "W" and cx > st: continue
                    if edge == "E" and cx < W - w - st: continue
                    if edge == "N" and cy > st: continue
                    if edge == "S" and cy < H - h - st: continue
                    if np.any(brd[cy:cy + h, cx:cx + w] & mk):
                        continue
                    ctr = (cx * res + (w * res) / 2,
                           cy * res + (h * res) / 2)
                    # compactness pulls toward the ORIGIN CORNER, not the
                    # centre: centre-seeded growth clumped radially and cut
                    # the leftover space into strips 1.5 mm too short for
                    # the 4th-largest block. Corner growth keeps the free
                    # area one contiguous region, like a packer, while the
                    # attractor terms still dominate once anything is
                    # placed.
                    cost = 0.02 * (ctr[0] + ctr[1])
                    # POWER FLOW: rank r of R wants its block in column (r+0.5)/R of the board
                    if flow is not None:
                        cost += FLOW_W * abs(ctr[0] - bw * (flow + 0.5) / nranks)
                    # REPEATED blocks (three half-bridges) share a column, same rotation
                    if twin is not None:
                        cost += REPEAT_W * abs(ctr[0] - twin[0])
                    for net, off in offs.items():
                        sx, sy, k = attract[net]
                        cost += math.dist((ctr[0] + off[0], ctr[1] + off[1]),
                                          (sx / k, sy / k))
                    if best is None or cost < best[0] - 1e-9:
                        best = (cost, cx, cy, d, mk)
        if best is None:
            return None
        _c, cx, cy, d, mk = best
        h, w = mk.shape
        P[n] = [cx * res + (w * res) / 2,
                cy * res + (h * res) / 2]
        deltas[n] = d
        return (cx, cy, mk)

    placements_px = {}
    remaining = list(free)
    while remaining:
        # ties to already-placed pull a block in early; AREA breaks the
        # tie so the big pieces land before the space fragments (rtc,
        # 900 mm2, failed to fit when it came last)
        # flow rank first (the input side of the chain lands first and pulls the rest), then
        # ties to what is placed, then AREA
        remaining.sort(key=lambda n: (
            FLOW_META["flow"].get(n, 99),
            -tie_to_placed(n),
            -(geo[n]["bb"][2] - geo[n]["bb"][0])
            * (geo[n]["bb"][3] - geo[n]["bb"][1])))
        n = remaining.pop(0)
        got = place_one(n, board)
        if got is None:
            print(f"  silhouette: no legal position for {n} "
                  f"({geo[n]['bb'][2]-geo[n]['bb'][0]:.1f}x"
                  f"{geo[n]['bb'][3]-geo[n]['bb'][1]:.1f} mm)",
                  file=sys.stderr)
            return None
        cx, cy, mk = got
        placements_px[n] = got
        print(f"    place {n:16} tie {tie_to_placed(n):2} at "
              f"({P[n][0]:5.1f},{P[n][1]:5.1f}) rot {deltas[n]:3} "
              f"free {100 * (1 - board.mean()):.0f}%")
        board[cy:cy + mk.shape[0], cx:cx + mk.shape[1]] |= mk
        # attractors move with the block: shift stored pins by the delta
        g = geo[n]
        d = deltas[n]
        for m in g["members"]:
            c = comps.get(m)
            for p in (c or {}).get("pads", []):
                if p["net"] and p["net"] not in planes:
                    rel = (p["at_mm"][0] - (g["bb"][0] + g["bb"][2]) / 2,
                           p["at_mm"][1] - (g["bb"][1] + g["bb"][3]) / 2)
                    rx, ry = rot_centroid(rel, d)
                    sx, sy, k = attract.get(p["net"], (0.0, 0.0, 0))
                    attract[p["net"]] = (sx + P[n][0] + rx,
                                         sy + P[n][1] + ry, k + 1)

    # one refinement pass: re-place each block with the rest fixed
    for n in free:
        brd = np.zeros((H, W), bool)
        for b in obstacles:
            paint(brd, [b[0] - half, b[1] - half, b[2] + half, b[3] + half])
        for n2 in locked_blocks:
            g2 = geo[n2]
            for b in member_boxes[n2]:
                paint(brd, [b[0] + g2["bb"][0] - ox - half,
                            b[1] + g2["bb"][1] - oy - half,
                            b[2] + g2["bb"][0] - ox + half,
                            b[3] + g2["bb"][1] - oy + half])
        for n2, (cx, cy, mk) in placements_px.items():
            if n2 != n:
                brd[cy:cy + mk.shape[0], cx:cx + mk.shape[1]] |= mk
        got = place_one(n, brd)
        if got:
            placements_px[n] = got
            cx, cy, mk = got

    # strays: tiny masks, same cost, placed last
    board = np.zeros((H, W), bool)
    for b in obstacles:
        paint(board, [b[0] - half, b[1] - half, b[2] + half, b[3] + half])
    for n2 in locked_blocks:
        g2 = geo[n2]
        for b in member_boxes[n2]:
            paint(board, [b[0] + g2["bb"][0] - ox - half,
                          b[1] + g2["bb"][1] - oy - half,
                          b[2] + g2["bb"][0] - ox + half,
                          b[3] + g2["bb"][1] - oy + half])
    for n2, (cx, cy, mk) in placements_px.items():
        board[cy:cy + mk.shape[0], cx:cx + mk.shape[1]] |= mk
    assigned = {m for g2 in geo.values() for m in g2["members"]}
    stray_pos = {}
    for des in sorted(d for d in comps if d not in assigned
                      and not comps[d].get("lock")):
        c = comps[des]
        bx = part_box(c, cache)
        w_mm = (bx[2] - bx[0] if bx else 2.0) + gap
        h_mm = (bx[3] - bx[1] if bx else 2.0) + gap
        mk = np.ones((int(math.ceil(h_mm / res)) + 1,
                      int(math.ceil(w_mm / res)) + 1), bool)
        h, w = mk.shape
        nets = [p["net"] for p in c.get("pads", [])
                if p["net"] and p["net"] not in planes and p["net"] in attract]
        best = None
        for cy in range(0, H - h + 1, 2):
            for cx in range(0, W - w + 1, 2):
                if np.any(board[cy:cy + h, cx:cx + w] & mk):
                    continue
                ctr = (cx * res + (w * res) / 2, cy * res + (h * res) / 2)
                cost = 0.02 * (ctr[0] + ctr[1])
                for net in nets:
                    sx, sy, k = attract[net]
                    cost += math.dist(ctr, (sx / k, sy / k))
                if best is None or cost < best[0] - 1e-9:
                    best = (cost, cx, cy)
        if best is None:
            return None
        _c, cx, cy = best
        board[cy:cy + h, cx:cx + w] |= mk
        stray_pos[des] = [cx * res + (w * res) / 2 + ox,
                          cy * res + (h * res) / 2 + oy]
    return P, deltas, stray_pos


def bl_pack(order, sizes, bw, bh, gap, fixed_boxes):
    """Bottom-left packer: guaranteed-legal positions when push-apart fails.

    Classic BL: candidate corners are the envelope origin plus the top-left
    and bottom-right of every placed box; each block takes the lowest, then
    leftmost, candidate where it fits (inside the envelope, clear of placed
    and fixed boxes by `gap`). Legality is guaranteed for whatever it
    places; blocks that genuinely do not fit are returned unplaced rather
    than overlapped -- a truthful "the board is too small" signal.
    """
    placed, rotated = {}, set()
    boxes = [list(b) for b in fixed_boxes]
    unplaced = []
    for n in order:
        cands = {(0.0, 0.0)}
        for b in boxes:
            cands.add((b[2] + gap, b[1]))
            cands.add((b[0], b[3] + gap))
        best = None
        # blocks rotate rigidly, so the packer may turn a piece 90 degrees
        # when its natural orientation finds no slot (verified: the 51 mm
        # stack_if strip fit no column once hole keep-outs fragmented the
        # corners, but fits lying down)
        for rot, (w, h) in ((False, sizes[n]), (True, sizes[n][::-1])):
            for cx, cy in sorted(cands, key=lambda c: (c[1], c[0])):
                if cx < 0 or cy < 0 or cx + w > bw or cy + h > bh:
                    continue
                box = [cx, cy, cx + w, cy + h]
                if any(box[0] < b[2] + gap and b[0] < box[2] + gap
                       and box[1] < b[3] + gap and b[1] < box[3] + gap
                       for b in boxes):
                    continue
                best = (box, rot)
                break
            if best:
                break
        if best is None:
            unplaced.append(n)
            continue
        box, rot = best
        if rot:
            rotated.add(n)
        placed[n] = [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]
        boxes.append(box)
    return placed, unplaced, boxes, rotated


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("plan", help="the blocks JSON pcblayout.py used")
    p.add_argument("--from", dest="src", help="board snapshot (else bridge)")
    p.add_argument("--board-mm", default="auto",
                   help="envelope WxH, or 'auto' from block area (default)")
    p.add_argument("--block-gap", type=float, default=2.0,
                   help="minimum gap between block boxes, mm (default 2)")
    p.add_argument("--density", type=float, default=0.35,
                   help="block-area/envelope-area for auto sizing")
    p.add_argument("--check", action="store_true")
    p.add_argument("-o", "--out")
    args = p.parse_args(argv)

    plan = json.loads(pathlib.Path(args.plan).read_text(encoding="utf-8"))
    snap = (json.loads(pathlib.Path(args.src).read_text(encoding="utf-8"))
            if args.src else ps.read_live())
    comps = {c["des"]: c for c in snap["components"]}
    cache = json.loads(CACHE.read_text(encoding="utf-8"))["footprints"]
    grid = plan.get("grid_mm", 0.127)

    geo = measure_blocks(plan["blocks"], comps, cache)
    names = sorted(geo)
    planes = ps.classify_planes(ps.collect_nets(snap),
                                plan.get("plane_nets", []), True)
    wgt = connectivity(geo, snap, planes)

    # THE LOCK CONTRACT: a block containing any human-locked part neither
    # translates nor rotates -- the human placement propagates to the whole
    # block. Locked loose parts (mounting holes, fixed hardware) become
    # static keep-outs the free blocks are pushed away from.
    locked_blocks = {n for n, g in geo.items()
                     if any(comps.get(m, {}).get("lock")
                            for m in g["members"])}

    area = sum((g["w"] + args.block_gap) * (g["h"] + args.block_gap)
               for g in geo.values())
    ring = ps.outline_polygon(snap.get("outline_segments_mm") or [])
    if ring:
        # A drawn board outline IS the envelope: real edges, real origin.
        # (Rectangular bbox for now -- containment inside a non-rectangular
        # ring is checked by placescore, not enforced here yet.)
        rxs = [q[0] for q in ring]
        rys = [q[1] for q in ring]
        # inset the working envelope from the outline: 0.8 mm covers the
        # scorer's 0.25 courtyard margin + the 0.5 edge-clearance rule
        # (house rules want 30 mil copper-to-edge) -- packing flush to the
        # bbox scored 3 parts "outside outline" + 1 edge violation.
        inset = 0.8
        ox, oy = min(rxs) + inset, min(rys) + inset
        bw = max(rxs) - min(rxs) - 2 * inset
        bh = max(rys) - min(rys) - 2 * inset
        print(f"board outline found: envelope {bw:.1f}x{bh:.1f} mm working "
              f"area (inset {inset}) at ({ox:.1f},{oy:.1f}), "
              f"{100 * area / (bw * bh):.0f}% occupied")
    else:
        if args.board_mm == "auto":
            side = math.sqrt(area / args.density)
            bw = bh = round(side / 5) * 5
        else:
            bw, bh = (float(v) for v in args.board_mm.lower().split("x"))
        # provisional envelope: centre on the placement's centre of mass
        axs = [c["at_mm"][0] for c in snap["components"]]
        ays = [c["at_mm"][1] for c in snap["components"]]
        ox = round(((min(axs) + max(axs)) / 2 - bw / 2) / grid) * grid
        oy = round(((min(ays) + max(ays)) / 2 - bh / 2) / grid) * grid
    print(f"{len(names)} blocks ({len(locked_blocks)} locked), padded area "
          f"{area:.0f} mm2 -> envelope {bw:.0f}x{bh:.0f} mm, "
          f"block gap {args.block_gap} mm")

    # locked loose parts -> static obstacle boxes (envelope frame)
    assigned = {m for g in geo.values() for m in g["members"]}
    obstacles = []
    for des, c in comps.items():
        if des in assigned or not c.get("lock"):
            continue
        bx = part_box(c, cache)
        if bx:
            obstacles.append([bx[0] - ox, bx[1] - oy, bx[2] - ox, bx[3] - oy])
    # mounting holes are bare PADS, invisible to every component reader --
    # outlinegen records them in .tmp/board-holes.json when it draws them
    holes_file = HERE.parent.parent / ".tmp" / "board-holes.json"
    if holes_file.exists():
        for hx, hy, hd in json.loads(
                holes_file.read_text(encoding="utf-8")).get("holes_mm", []):
            r = hd / 2 + 0.5          # annular keep-out margin
            obstacles.append([hx - r - ox, hy - r - oy,
                              hx + r - ox, hy + r - oy])
    # rounded/cut corners: the envelope is the ring's BBOX, so its corners
    # may not be board at all -- verified: two pullups packed at the exact
    # lower-left corner of an r=3 rounded board sat outside the outline.
    # Chebyshev distance from each bbox corner to the nearest ring vertex
    # sizes a square keep-out (slightly conservative vs the true arc).
    if ring:
        for kx, ky in ((0, 0), (bw, 0), (0, bh), (bw, bh)):
            c = min(max(abs(qx - ox - kx), abs(qy - oy - ky))
                    for qx, qy in ring)
            if c > 0.05:
                obstacles.append([min(kx, abs(kx - c)), min(ky, abs(ky - c)),
                                  max(kx, abs(kx - c)), max(ky, abs(ky - c))])
    if obstacles:
        print(f"  {len(obstacles)} keep-out(s): locked parts, holes, "
              f"corner cutouts")

    edge_blocks = {n for n, g in geo.items() if g["anchor"].startswith("J")}
    # flow ranks / edges / repeated-block keys from the plan (pcbplan_k writes them)
    flows = {b["name"]: float(b["flow"]) for b in plan["blocks"] if b.get("flow") is not None and b["name"] in geo}
    if flows:
        order = sorted(set(flows.values()))
        FLOW_META["flow"] = {n: order.index(v) for n, v in flows.items()}
        FLOW_META["nranks"] = len(order)
    FLOW_META["edge"] = {b["name"]: b["edge"] for b in plan["blocks"] if b.get("edge") and b["name"] in geo}
    sig = {}
    for n, g in geo.items():
        key = tuple(sorted(comps[m].get("footprint", "") for m in g["members"] if m in comps))
        sig.setdefault(key, []).append(n)
    FLOW_META["repeat"] = {n: i for i, (k, ns) in enumerate(sig.items()) if len(ns) > 1 for n in ns}
    if FLOW_META["flow"] or FLOW_META["edge"] or FLOW_META["repeat"]:
        print(f"  flow ranks {len(FLOW_META['flow'])}, edge blocks {FLOW_META['edge']}, repeated groups "
              f"{len(set(FLOW_META['repeat'].values()))}")

    # PRIMARY: silhouette packing (form-fitting masks + connectivity-driven
    # greedy). Falls through to the box pipeline only if a block fits
    # nowhere at this resolution.
    mp = mask_place(names, geo, comps, cache, snap, planes, locked_blocks,
                    obstacles, bw, bh, ox, oy, args.block_gap)
    if mp is not None:
        P, deltas, mask_strays = mp
        for n in locked_blocks:
            g = geo[n]
            P[n] = [(g["bb"][0] + g["bb"][2]) / 2 - ox,
                    (g["bb"][1] + g["bb"][3]) / 2 - oy]
        bp = block_pins(geo, comps)
        rotated = {n: d for n, d in deltas.items() if d}
        print(f"  silhouette-packed {len(P) - len(locked_blocks)} block(s) "
              f"+ {len(mask_strays)} stray(s); rotated {len(rotated)}: "
              + (", ".join(f"{n}+{d}" for n, d in sorted(rotated.items()))
                 or "none"))
        stray_pos = mask_strays
        bad = False
        pinned = {}
    else:
        print("silhouette packing found no fit -- box pipeline fallback",
              file=sys.stderr)
        stray_pos = {}

    P0 = scale_into(names, spectral_seed(names, wgt), bw, bh) \
        if mp is None else None
    if mp is None:
        P = P0
        # locked blocks sit exactly where the human left them
        for n in locked_blocks:
            g = geo[n]
            P[n] = [(g["bb"][0] + g["bb"][2]) / 2 - ox,
                    (g["bb"][1] + g["bb"][3]) / 2 - oy]
        P, bad, pinned = legalize(names, geo, P, bw, bh, edge_blocks,
                                  args.block_gap, locked=locked_blocks,
                                  obstacles=obstacles)

    # orient <-> legalize (box pipeline only; the mask placer chooses its
    # rotations with pin-accurate cost during placement)
    if mp is None:
        bp = block_pins(geo, comps)
        deltas = {n: 0 for n in names}
        for rnd in range(2):
            new = orient_blocks(names, geo, bp, P, planes, pinned, bw, bh,
                                locked=locked_blocks)
            swapped = False
            for n in names:
                if (new[n] % 180) != (deltas[n] % 180):
                    geo[n]["w"], geo[n]["h"] = geo[n]["h"], geo[n]["w"]
                    swapped = True
            deltas = new
            P, bad, pinned = legalize(names, geo, P, bw, bh, edge_blocks,
                                      args.block_gap, locked=locked_blocks,
                                      obstacles=obstacles)
            if not swapped:
                break
    if bad:
        # Local push-apart cannot legalize dense boards (verified: 74%
        # occupancy left 21 courtyard overlaps + 21 parts off-board). Fall
        # back to guaranteed-legal bottom-left packing: fit is a HARD gate,
        # wirelength is not, so descending-area order wins over adjacency.
        print("push-apart could not legalize -- bottom-left packing fallback "
              "(fit guaranteed; adjacency approximate)", file=sys.stderr)
        free = [n for n in names if n not in locked_blocks]
        sizes = {n: (geo[n]["w"], geo[n]["h"]) for n in free}
        fixed = [[P[n][0] - geo[n]["w"] / 2, P[n][1] - geo[n]["h"] / 2,
                  P[n][0] + geo[n]["w"] / 2, P[n][1] + geo[n]["h"] / 2]
                 for n in locked_blocks] + [list(b) for b in obstacles]
        order = sorted(free, key=lambda n: -(geo[n]["w"] * geo[n]["h"]))
        packed, unplaced, taken, packrot = bl_pack(order, sizes, bw, bh,
                                                   args.block_gap, fixed)
        for n, c in packed.items():
            P[n] = list(c)
        for n in packrot:
            deltas[n] = (deltas[n] + 90) % 360
            geo[n]["w"], geo[n]["h"] = geo[n]["h"], geo[n]["w"]
        if packrot:
            print(f"  packer turned {len(packrot)} block(s) 90 deg to fit: "
                  + ", ".join(sorted(packrot)))
        # strays (test points) get packed on-board too, in leftover space
        stray_names = sorted(d for d in comps if d not in assigned
                             and not comps[d].get("lock"))
        ssizes = {}
        for d in stray_names:
            bx = part_box(comps[d], cache)
            ssizes[d] = ((bx[2] - bx[0], bx[3] - bx[1]) if bx else (2.0, 2.0))
        spacked, sunplaced, _taken2, _srot = bl_pack(
            stray_names, ssizes, bw, bh, args.block_gap, taken)
        stray_pos = {d: [c[0] + ox, c[1] + oy] for d, c in spacked.items()}
        bad = bool(unplaced or sunplaced)
        if unplaced or sunplaced:
            print("DOES NOT FIT even bottom-left packed: "
                  + ", ".join(unplaced + sunplaced)
                  + " -- the board is genuinely too small", file=sys.stderr)
        else:
            print(f"  packed {len(packed)} free block(s) + "
                  f"{len(spacked)} stray(s), all inside the envelope")

    placements, report = [], []
    for n in names:
        g = geo[n]
        if n in locked_blocks:
            report.append(f"  LOCK {n:16} {g['w']:5.1f}x{g['h']:5.1f} "
                          f"held where the human placed it")
            continue
        d = deltas[n]
        cth, sth = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[d]
        cx, cy = bp[n]["centre"]
        # rigid motion p -> R(d)p + off. off is snapped ONCE per block: the
        # original coordinates already sit on the grid and R maps the square
        # grid onto itself, so one snapped offset keeps every member both
        # on-grid and exactly rigid.
        offx = P[n][0] + ox - (cx * cth - cy * sth)
        offy = P[n][1] + oy - (cx * sth + cy * cth)
        offx = round(offx / grid) * grid
        offy = round(offy / grid) * grid
        tag = "EDGE" if n in edge_blocks else "    "
        links = sorted(((v, (a if b2 == n else b2))
                        for (a, b2), v in wgt.items() if n in (a, b2)),
                       reverse=True)[:3]
        report.append(f"  {tag} {n:16} {g['w']:5.1f}x{g['h']:5.1f} "
                      f"rot{d:+4} at ({P[n][0] + ox:7.2f},"
                      f"{P[n][1] + oy:7.2f})  "
                      + ", ".join(f"{m}({v})" for v, m in links))
        for i in g["members"]:
            if i not in comps:
                continue
            at = comps[i]["at_mm"]
            item = {"designator": i,
                    "at": [round(at[0] * cth - at[1] * sth + offx, 3),
                           round(at[0] * sth + at[1] * cth + offy, 3)]}
            if d:
                item["rotation"] = (comps[i]["rot"] + d) % 360
            placements.append(item)
    print("\n".join(report))

    # strays: packed on-board when the BL fallback ran, else parked in a
    # strip below the envelope -- but never a locked one: a mounting hole
    # is not a stray, it is a datum
    if stray_pos:
        for d, (sx, sy) in sorted(stray_pos.items()):
            placements.append({"designator": d,
                               "at": [round(round(sx / grid) * grid, 3),
                                      round(round(sy / grid) * grid, 3)]})
        print(f"  {len(stray_pos)} stray(s) packed on-board")
    strays = sorted(d for d in comps if d not in assigned
                    and not comps[d].get("lock") and d not in stray_pos)
    if strays:
        x = ox
        y = oy - 6.0
        print(f"  park {len(strays)} unassigned part(s) in a strip below: "
              + ", ".join(strays[:10]) + ("..." if len(strays) > 10 else ""))
        for d in strays:
            bx = part_box(comps[d], cache)
            w = (bx[2] - bx[0]) if bx else 2.0
            placements.append({"designator": d,
                               "at": [round(x + w / 2, 3), round(y, 3)]})
            x += w + 1.5

    if args.check:
        print("\n--check: nothing written")
        return 1 if bad else 0

    # publish block MEMBERSHIP for the preview's frame overlay (.tmp is the
    # right home: regenerable, never committed). The preview recomputes frame
    # geometry from live outlines on every extraction, so only names+members
    # belong here -- coordinates would go stale on the first hand-drag.
    tmp = HERE.parent.parent / ".tmp"
    tmp.mkdir(exist_ok=True)
    (tmp / "pcb-blocks.json").write_text(json.dumps({
        "blocks": [{"name": n, "members": geo[n]["members"]} for n in names],
    }, indent=1), encoding="utf-8")
    out = {"name": "floorplan-rigid", "_generated_by": "pcbfloor.py",
           "_envelope_mm": [bw, bh], "_origin_mm": [ox, oy],
           "_block_gap_mm": args.block_gap,
           "placements": placements}
    dest = pathlib.Path(args.out or "floor.place.json")
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\n-> {dest}  ({len(placements)} parts, rigid per block)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
