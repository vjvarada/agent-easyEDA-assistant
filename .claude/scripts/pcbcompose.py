#!/usr/bin/env python3
"""pcbcompose.py -- COMPOSED placement: rigid tiles on a power spine, a control shelf below it,
connectors on the edges, everything on a grid. The neat-board philosophy as an algorithm.

A cost minimiser (pcbfloor + pcbopt) scatters parts to shave wire length, then a box is fitted
round the result; no human accepts that board. A professional placement is a COMPOSITION:

  1. the POWER PATH is a straight spine, not a bias: input connector -> filter -> protection ->
     bus -> switching stages -> output connector laid along one axis in flow order, top-aligned,
     so high current never turns a corner and the power polygons become straight bars;
  2. REPEATED circuits are one tile solved once and stamped N times (Jones's "sore thumb"
     rule): identical blocks get identical geometry and stand in a column at equal pitch;
  3. every block is a RIGID TILE: an IC keeps its satellites where pcblayout put them (at the
     served pins); a block made only of small parts becomes a ROW template (one orientation,
     pads on one axis, order by intra-block wirelength);
  4. the CONTROL SHELF: signal tiles pack below the spine on a skyline, most-connected first,
     each at the shelf slot and rotation that shortens its rat's nest;
  5. connectors define the edges (W in, E out, S signal) and the outline is fitted round the
     content afterwards (autolayout_k step 4b), never the other way round;
  6. alignment is a snap, applied last: tile origins on the 0.5 mm grid, tiles kept apart by a
     fixed gap, so the only things that can touch are the ones pcblayout put together on purpose.

Electrical precedence holds by construction: intra-tile geometry is pcblayout's (serves, faces,
escape corridors), tile rotation is chosen by rat's-nest cost, never by looks.

    python kicadrun.py --board <b> pcbcompose.py boards/<b>/pcbplan.json --from @snap -o out.place.json
    ... --check          # print the composition, write nothing

Reads the snapshot AFTER pcblayout (tiles are its intra-block solutions), `netclasses.json`
next to the plan (power classes >= 1 mm width define the spine). Writes a pcbplace plan +
.tmp/pcb-blocks.json (block map). Locked parts are never moved; when any exist, the composed
assembly is slid to the offset that clears them and shortens the rat's nest to them.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))
sys.path.insert(0, str(HERE))
import pcbmetrics as pm  # noqa: E402
import placescore as ps  # noqa: E402

CACHE = CACHE_DIR / "footprint-metrics.json"
BOTTOM = 2
GRID = 0.5            # mm: tile origins land on this
TILE_GAP = 2.0        # mm between tiles (shelf and spine) -- SET FROM THE PLAN in main().
                      # A flat 2 mm round all 34 tiles cost 1460 mm2 on a 5329 mm2 board: raw
                      # tile area was 3806 mm2 (71 % occupancy, already tight) and the gap pushed
                      # it to 99 %, which no rectangle packer can place. A tile's box is already
                      # the courtyard extent -- the keep-out is IN it -- so the space between two
                      # tiles only has to be the design's copper clearance, not a second courtyard.
SPINE_GAP = 2.5       # mm between spine tiles along the flow axis
EDGE_W = 3.0          # per mm a connector's pads sit away from its edge
EDGE_MARGIN = 1.0     # mm kept clear inside the outline (copper-to-edge lives here)
DOWNSTREAM_MM = 15.0  # virtual pull point for nets that continue down the spine
SHELF_Y_W = 0.3       # per mm of shelf depth: prefer the slot nearest the spine
BEYOND_W = 0.8        # per mm a shelf slot starts past the chain's end: the shelf lives UNDER the chain,
                      # not beside the output connector (SPD/PWM rows drifted under J2, one part isolated)
BBOX_W = 2.0          # per mm the assembly's bounding box grows for a shelf tile: stay compact
ROW_TURN_W = 4.0      # mm of rat's nest a ROW tile pays to stand on end: shelf rows read best horizontal
AREA_W = 0.1          # mm of rat's nest one mm2 of spine bounding box is worth: board area costs
POWER_MIN_W = 1.0     # class width that makes a net a POWER net (pcbplan_k uses the same)
POWER_PAD_MM2 = 3.0   # a member with this much pad copper on a power net is a power part
ROW_MAX_AREA = 20.0   # mm2 courtyard (SOT-23 = 15): blocks made only of parts this small become rows
GROUP_GAP = 1.5       # mm between the solved clusters inside a fused group
ROTS = (0, 90, 180, 270)


def rot_pt(x, y, d):
    """Rigid rotation of a member ORIGIN by the tile rotation d, in the board's own convention.
    It must be the same map the pad transform applies (footprint-transform.json, ydown_cw for
    KiCad): with any other matrix a 90-degree tile rotation moves origins one way and pads the
    other, and the tile is scrambled (verified on the 2x2 FET row: 39 mm2 overlaps)."""
    return pm.apply_transform((x, y), d, False, pm.fitted_transform())


def rot_box(b, d):
    pts = [rot_pt(b[0], b[1], d), rot_pt(b[0], b[3], d), rot_pt(b[2], b[1], d), rot_pt(b[2], b[3], d)]
    return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]


def part_box(entry, at, rot, layer, margin=0.0):
    bb = pm.outline_local(entry, margin)
    pts = []
    for lx, ly in ((bb[0], bb[1]), (bb[0], bb[3]), (bb[2], bb[1]), (bb[2], bb[3])):
        rx, ry = pm.apply_transform((lx, ly), rot, layer == BOTTOM, pm.fitted_transform())
        pts.append((at[0] + rx, at[1] + ry))
    return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]


def part_pads(entry, at, rot, layer):
    out = []
    for p in entry["pads"]:
        rx, ry = pm.apply_transform(tuple(p["at_mm"]), rot, layer == BOTTOM, pm.fitted_transform())
        out.append((p["n"], at[0] + rx, at[1] + ry))
    return out


class Tile:
    """A rigid group: member poses relative to the tile origin at tile rotation 0."""

    def __init__(self, name, anchor, members, pose, comps, cache):
        self.name, self.anchor, self.members, self.pose = name, anchor, members, pose
        self.comps, self.cache = comps, cache
        self.kind, self.edge, self.flow, self.sig = "signal", None, 0.0, None
        self.locked = any(comps[m].get("lock") for m in members if m in comps)
        boxes = [part_box(cache[comps[m]["footprint"]], pose[m][:2], pose[m][2], pose[m][3]) for m in members]
        self.box0 = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        self.pins0 = []     # (net, rx, ry, des)
        netof = {(m, p["n"]): p["net"] for m in members for p in comps[m]["pads"]}
        for m in members:
            for n, x, y in part_pads(cache[comps[m]["footprint"]], pose[m][:2], pose[m][2], pose[m][3]):
                net = netof.get((m, n))
                if net and not net.startswith("unconnected-"):
                    self.pins0.append((net, x, y, m))
        self.nets = {p[0] for p in self.pins0}
        self.x = self.y = 0.0     # world position of the tile origin
        self.d = 0                # world rotation

    def box(self, d=None, x=None, y=None):
        d = self.d if d is None else d
        x = self.x if x is None else x
        y = self.y if y is None else y
        b = rot_box(self.box0, d)
        return [b[0] + x, b[1] + y, b[2] + x, b[3] + y]

    def size(self, d=None):
        b = rot_box(self.box0, self.d if d is None else d)
        return b[2] - b[0], b[3] - b[1]

    def pins(self, d=None, x=None, y=None):
        d = self.d if d is None else d
        x = self.x if x is None else x
        y = self.y if y is None else y
        out = []
        for net, rx, ry, m in self.pins0:
            px, py = rot_pt(rx, ry, d)
            out.append((net, px + x, py + y, m))
        return out

    def place_topleft(self, left, top, d):
        """Set world pose so the rotated box's top-left corner sits at (left, top), on grid."""
        b = rot_box(self.box0, d)
        self.d = d
        self.x = round((left - b[0]) / GRID) * GRID
        self.y = round((top - b[1]) / GRID) * GRID

    def placements(self):
        out = []
        for m in self.members:
            dx, dy, rot, _layer = self.pose[m]
            px, py = rot_pt(dx, dy, self.d)
            out.append({"designator": m, "at": [round(self.x + px, 3), round(self.y + py, 3)],
                        "rotation": (rot + self.d) % 360})
        return out


# ---------------------------------------------------------------- tiles from the plan + snapshot
def row_tile(name, anchor, members, comps, cache, clearance, planes):
    """ROW template: pads on one axis, one shared orientation, order + flips by intra-block HPWL."""
    base, widths, boxes = {}, {}, {}
    for m in members:
        e = cache[comps[m]["footprint"]]
        ext = e["pad_extent_mm"]
        along_x = (ext[2] - ext[0]) >= (ext[3] - ext[1])
        base[m] = 90 if along_x else 0          # pad axis vertical, parts side by side
        boxes[m] = part_box(e, (0, 0), base[m], comps[m]["layer"])
        widths[m] = boxes[m][2] - boxes[m][0]
    nets = {}
    for m in members:
        for p in comps[m]["pads"]:
            if p["net"] and p["net"] not in planes and not p["net"].startswith("unconnected-"):
                nets.setdefault(p["net"], []).append((m, p["n"]))
    nets = {k: v for k, v in nets.items() if len(v) >= 2}

    # big identical parts (four TO-252 FETs) stand in TWO rows: a 2x2 reads as one power element
    # and keeps the spine short; small parts stay in one row
    big = any((boxes[m][2] - boxes[m][0]) * (boxes[m][3] - boxes[m][1]) > ROW_MAX_AREA for m in members)
    rows = 2 if (big and len(members) >= 4) else 1
    cols = math.ceil(len(members) / rows)
    row_h = max(boxes[m][3] - boxes[m][1] for m in members) + clearance

    def layout(order, flips):
        pose, cur = {}, 0.0
        for i, m in enumerate(order):
            r, k = divmod(i, cols)
            if k == 0:
                cur = 0.0
            rot = (base[m] + (180 if flips.get(m) else 0)) % 360
            b = part_box(cache[comps[m]["footprint"]], (0, 0), rot, comps[m]["layer"])
            pose[m] = (cur - b[0], r * row_h - (b[1] + b[3]) / 2, rot, comps[m]["layer"])
            cur += (b[2] - b[0]) + clearance
        return pose

    def cost(pose):
        pads = {}
        for m in members:
            e = cache[comps[m]["footprint"]]
            for n, x, y in part_pads(e, pose[m][:2], pose[m][2], pose[m][3]):
                pads[(m, n)] = (x, y)
        c = 0.0
        for pins in nets.values():
            xs = [pads[p][0] for p in pins if p in pads]
            ys = [pads[p][1] for p in pins if p in pads]
            if xs:
                c += (max(xs) - min(xs)) + (max(ys) - min(ys))
        return c

    n = len(members)
    orders = list(itertools.permutations(members)) if n <= 7 else [tuple(members)]
    flip_sets = ([dict(zip(members, f)) for f in itertools.product((0, 1), repeat=n)] if n <= 5
                 else [{m: 0 for m in members}, {m: 1 for m in members}])
    best = None
    for order in orders:
        for flips in flip_sets:
            pose = layout(order, flips)
            c = cost(pose) + 0.01 * sum(flips.values())   # ties: fewer 180s
            if best is None or c < best[0] - 1e-9:
                best = (c, pose)
    t = Tile(name, anchor, list(members), best[1], comps, cache)
    t.template = "row"
    return t


def separate(pose, anchor, comps, cache, clearance, rounds=6):
    """Push overlapping members apart inside a tile (least-penetration axis, satellite moves)."""
    order = [anchor] + [m for m in pose if m != anchor]
    for _ in range(rounds):
        moved = False
        for i, a in enumerate(order):
            ba = part_box(cache[comps[a]["footprint"]], pose[a][:2], pose[a][2], pose[a][3])
            for b in order[i + 1:]:
                bb = part_box(cache[comps[b]["footprint"]], pose[b][:2], pose[b][2], pose[b][3])
                pc = pair_clearance(cache[comps[a]["footprint"]], cache[comps[b]["footprint"]], clearance)
                px = min(ba[2], bb[2]) - max(ba[0], bb[0]) + pc
                py = min(ba[3], bb[3]) - max(ba[1], bb[1]) + pc
                if px <= 0 or py <= 0:
                    continue
                dx, dy, rot, layer = pose[b]
                if px <= py:
                    dx += px if (bb[0] + bb[2]) >= (ba[0] + ba[2]) else -px
                else:
                    dy += py if (bb[1] + bb[3]) >= (ba[1] + ba[3]) else -py
                pose[b] = (round(dx, 3), round(dy, 3), rot, layer)
                moved = True
        if not moved:
            return


ALIGN_TOL = 3.5   # mm: same-footprint members closer than this to a shared axis are meant to share it


def align_members(pose, anchor, comps, cache, clearance):
    """Two members of one footprint that ALMOST share an axis (a half-bridge's two FETs 2.9 mm
    apart in y) are snapped onto it -- the satellite moves, the anchor holds -- when the move
    keeps every courtyard clear. Electrical precedence: a snap that would overlap is skipped."""
    def boxes():
        return {m: part_box(cache[comps[m]["footprint"]], pose[m][:2], pose[m][2], pose[m][3]) for m in pose}

    def legal(m, bx):
        for o, ob in boxes().items():
            if o == m:
                continue
            if (bx[0] < ob[2] + clearance - 1e-6 and bx[2] > ob[0] - clearance + 1e-6
                    and bx[1] < ob[3] + clearance - 1e-6 and bx[3] > ob[1] - clearance + 1e-6):
                return False
        return True
    order = [anchor] + sorted(m for m in pose if m != anchor)
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            if comps[a]["footprint"] != comps[b]["footprint"]:
                continue
            ax, ay = pose[a][:2]
            bx, by, rot, layer = pose[b]
            for axis in (0, 1):
                d = (ay - by) if axis else (ax - bx)
                if 1e-6 < abs(d) < ALIGN_TOL:
                    cand = (bx, by + d, rot, layer) if axis else (bx + d, by, rot, layer)
                    box = part_box(cache[comps[b]["footprint"]], cand[:2], cand[2], cand[3])
                    saved = pose[b]
                    pose[b] = cand
                    if not legal(b, box):
                        pose[b] = saved
                    else:
                        bx, by = cand[:2]


FINE_CORRIDOR = 2.8   # mm from a fine-pitch part's courtyard to anything else: its fan-out (a 2.0 mm stub, a 0.6 mm
                      # via, 0.2 mm clearance) lives there; satellites hugged to 1.5 mm left U1's west pins without vias (run 10)
FINE_PITCH_MM = 0.65


def is_fine(entry) -> bool:
    pads = [p for p in entry.get("pads", []) if p.get("kind", "smd") == "smd"]
    small = [p for p in pads if float(p.get("w_mm", 1)) * float(p.get("h_mm", 1)) < 1.0]
    if len(pads) < 8 or len(small) < 2:
        return False
    pts = [tuple(p["at_mm"]) for p in small]
    return min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1:]) <= FINE_PITCH_MM


def pair_clearance(a_entry, b_entry, clearance) -> float:
    return max(clearance, FINE_CORRIDOR) if (is_fine(a_entry) or is_fine(b_entry)) else clearance


HUG_STEP = 0.25    # mm per slide step toward the served pad
HUG_MAX = 12.0     # mm: how far a satellite may be pulled in


def hug_served(pose, serves, comps, cache, clearance):
    """A satellite is AT the pin it serves (pipeline rule 1.8, hug distance): after alignment each
    served member slides toward its served pad, one axis at a time, while every courtyard stays
    clear. pcblayout leaves a decoupling cap 7-10 mm from the drain it serves when it has to
    clear the other FET first; the hug closes that gap without moving the anchor."""
    def box(m, pz):
        return part_box(cache[comps[m]["footprint"]], pz[:2], pz[2], pz[3])

    def legal(m, pz):
        bx = box(m, pz)
        for o in pose:
            if o == m:
                continue
            ob = box(o, pose[o])
            pc = pair_clearance(cache[comps[m]["footprint"]], cache[comps[o]["footprint"]], clearance)
            if (bx[0] < ob[2] + pc - 1e-6 and bx[2] > ob[0] - pc + 1e-6
                    and bx[1] < ob[3] + pc - 1e-6 and bx[3] > ob[1] - pc + 1e-6):
                return False
        return True

    def pad_xy(m, pin):
        for n, x, y in part_pads(cache[comps[m]["footprint"]], pose[m][:2], pose[m][2], pose[m][3]):
            if n == pin:
                return (x, y)
        return None

    def nearest_pad(m, tgt):
        pts = [(x, y) for _n, x, y in part_pads(cache[comps[m]["footprint"]], pose[m][:2], pose[m][2], pose[m][3])]
        return min(pts, key=lambda q: math.dist(q, tgt)) if pts else pose[m][:2]

    for m, sv in serves.items():
        tdes, _, tpin = sv.partition(".")
        if m not in pose or tdes not in pose:
            continue
        tgt = pad_xy(tdes, tpin)
        if tgt is None:
            continue
        moved = 0.0
        while moved < HUG_MAX:
            mine = nearest_pad(m, tgt)
            dx, dy = tgt[0] - mine[0], tgt[1] - mine[1]
            steps = sorted(((abs(dx), (math.copysign(HUG_STEP, dx), 0.0)), (abs(dy), (0.0, math.copysign(HUG_STEP, dy)))), reverse=True)
            done = False
            for mag, (sx, sy) in steps:
                if mag <= HUG_STEP:
                    continue
                cand = (round(pose[m][0] + sx, 3), round(pose[m][1] + sy, 3), pose[m][2], pose[m][3])
                if legal(m, cand):
                    pose[m] = cand
                    moved += HUG_STEP
                    done = True
                    break
            if not done:
                break


def fuse_groups(tiles, comps, cache, clearance, report):
    """Blocks carrying the same "group" become ONE rigid tile.

    The members keep the poses their own block template solved; this only decides
    where each solved cluster sits inside the group, by shelf-packing the clusters
    biggest-first into a roughly square body. Square matters: the group is placed as
    a unit afterwards, and a long thin body is what makes a composer push a cluster
    into a corner it does not fit.

    A locked member vetoes the fusion -- a lock is a human decision about one part's
    position, and fusing would move it. Says so rather than silently ignoring one.
    """
    order, by = [], {}
    for t in tiles:
        g = getattr(t, "group", None)
        if not g:
            continue
        if g not in by:
            order.append(g)
            by[g] = []
        by[g].append(t)

    fused, drop = [], set()
    for g in order:
        members = by[g]
        if len(members) < 2:
            continue
        if any(m.locked for m in members):
            report.append(f"WARNING: group '{g}' has a LOCKED member; left as {len(members)} "
                          "separate tiles rather than moving a locked part")
            continue
        boxes = {m.name: m.size(0) for m in members}
        total = sum(w * h for w, h in boxes.values())
        target = (total ** 0.5) * 1.25          # shelf width for a ~square body
        target = max(target, max(w for w, _ in boxes.values()))

        # shelf-pack biggest-first, then centre nothing: the offsets are relative and
        # the Tile constructor re-derives the box from the member poses anyway
        placed, cx, cy, shelf_h = {}, 0.0, 0.0, 0.0
        for m in sorted(members, key=lambda t: -boxes[t.name][0] * boxes[t.name][1]):
            w, h = boxes[m.name]
            if cx > 0 and cx + w > target:
                cx, cy, shelf_h = 0.0, cy + shelf_h + GROUP_GAP, 0.0
            placed[m.name] = (cx, cy)
            cx += w + GROUP_GAP
            shelf_h = max(shelf_h, h)

        pose, keep = {}, None
        for m in members:
            ox, oy = placed[m.name]
            b = m.box(0, 0, 0)                  # the cluster's own box at rot 0
            for mem, (x, y, rot, layer) in m.pose.items():
                # shift so the cluster's top-left corner lands on its shelf slot
                pose[mem] = (x + ox - b[0], y + oy - b[1], rot, layer)
            if keep is None or m.flow < keep.flow:
                keep = m                        # earliest in the signal flow anchors the group
        anchor = keep.anchor
        members_all = [mem for m in members for mem in m.members]
        t = Tile(g, anchor, members_all, pose, comps, cache)
        t.template = "group"
        t.group = g
        t.sig, t.role = None, {}
        t.edge = next((m.edge for m in members if m.edge), None)
        t.attach = next((m.attach for m in members if m.attach), None)
        t.flow = min(m.flow for m in members)
        t.kind = ("edge" if t.edge else "attach" if t.attach
                  else "power" if any(m.kind == "power" for m in members) else "signal")
        w, h = t.size(0)
        report.append(f"group '{g}': fused {len(members)} blocks "
                      f"({', '.join(m.name for m in members)}) into one rigid tile, "
                      f"{len(members_all)} parts, {w:.1f} x {h:.1f} mm")
        fused.append(t)
        drop.update(id(m) for m in members)

    if not fused:
        return tiles
    return [t for t in tiles if id(t) not in drop] + fused


def seed_unplaced(pose, anchor, unplaced, comps, cache):
    """Give every member pcblayout never placed a position beside its anchor.

    Ring by ring around the anchor, nearest first, so the tile stays compact; separate() then
    resolves any overlap properly against real courtyards. Returns how many were seeded.
    """
    if not unplaced:
        return 0
    ab = part_box(cache[comps[anchor]["footprint"]], (0, 0), pose[anchor][2], pose[anchor][3])
    step = 1.4
    ring, seeded = 1, 0
    slots = []
    while len(slots) < len(unplaced):
        n = 8 * ring
        rx = (ab[2] - ab[0]) / 2 + step * ring
        ry = (ab[3] - ab[1]) / 2 + step * ring
        for k in range(n):
            a = 2 * math.pi * k / n
            slots.append((math.cos(a) * rx, math.sin(a) * ry))
        ring += 1
    for m, (dx, dy) in zip(sorted(unplaced), slots):
        pose[m] = (round(dx, 3), round(dy, 3), pose[m][2], pose[m][3])
        seeded += 1
    return seeded


def build_tiles(plan, snap, cache, netclasses, report=None):
    comps = {c["des"]: c for c in snap["components"]}
    nets = ps.collect_nets(snap)
    explicit = set(plan.get("plane_nets", [])) | set(((netclasses.get("plane") or {}).get("nets") or []))
    planes = ps.classify_planes(nets, explicit, True)      # for rat's-nest costs: a bus that becomes a pour pulls nothing
    cls = {n: c for c in (netclasses.get("classes") or []) for n in (c.get("nets") or [])}
    power = {n for n, c in cls.items() if float(c.get("width_mm") or 0) >= POWER_MIN_W} - explicit
    # KiCad nets may carry a sheet prefix ("/VBB"): match on the bare name
    power_k = {n for n in nets if n in power or n.lstrip("/") in power}
    clearance = float(plan.get("clearance_mm", 0.5)) + 0.01

    def is_power_part(des):
        c = comps[des]
        pnets, area = set(), 0.0
        for p in c["pads"]:
            if p["net"] in power_k:
                pnets.add(p["net"])
                area += p["w_mm"] * p["h_mm"]
        return area >= POWER_PAD_MM2

    tiles, sigs = [], {}
    for b in plan["blocks"]:
        members = [b["anchor"]] + [p["id"] for p in b["parts"]]
        members = [m for m in members if m in comps and comps[m]["footprint"] in cache]
        if not members:
            continue
        anchor = b["anchor"] if b["anchor"] in members else members[0]
        role = {p["id"]: (p.get("serves") or "-").split(".")[-1] for p in b["parts"]}
        role[anchor] = "A"
        sig = tuple(sorted((comps[m]["footprint"], role.get(m, "-")) for m in members))
        small = all((lambda bx: (bx[2] - bx[0]) * (bx[3] - bx[1]))(part_box(cache[comps[m]["footprint"]], (0, 0), 0, 1))
                    <= ROW_MAX_AREA for m in members)
        same_fp = len({comps[m]["footprint"] for m in members}) == 1
        locked = any(comps[m].get("lock") for m in members)
        if (small or same_fp) and len(members) >= 2 and not locked and not any(m.startswith("J") for m in members):
            t = row_tile(b["name"], anchor, members, comps, cache, clearance, planes)
        else:
            a = comps[anchor]
            pose = {m: (comps[m]["at_mm"][0] - a["at_mm"][0], comps[m]["at_mm"][1] - a["at_mm"][1],
                        comps[m]["rot"], comps[m]["layer"]) for m in members}
            # Members pcblayout never placed are still on the RESET grid; their coordinates say
            # nothing about where they belong, so do not build a tile out of them.
            #
            # TRUST IS TRANSITIVE. `serves` puts a satellite at a pin of the part it serves, so a
            # part serving something that was never placed is dragged out to the reset grid with
            # it and its own coordinate is just as meaningless. On avionics C_FLS `serves U6.8`,
            # U6 has no `serves` of its own and was never placed, and pcblayout duly put C_FLS at
            # U6's pin 178 mm away -- so trusting `serves` alone still built a 178 mm tile.
            serves_of = {q["id"]: (q.get("serves") or "").split(".")[0] for q in b["parts"]}
            trusted = {anchor}
            grew = True
            while grew:
                grew = False
                for m, tgt in serves_of.items():
                    if m not in trusted and tgt and tgt in trusted:
                        trusted.add(m)
                        grew = True
            stray = [m for m in members if m not in trusted]
            if stray and not locked:
                n = seed_unplaced(pose, anchor, stray, comps, cache)
                if report is not None and n:
                    report.append(f"  {b['name']}: seeded {n} member(s) with no `serves` beside "
                                  f"{anchor} (pcblayout does not place those)")
            if not locked:
                separate(pose, anchor, comps, cache, clearance)
                align_members(pose, anchor, comps, cache, clearance)
                hug_served(pose, {q["id"]: q["serves"] for q in b["parts"] if q.get("serves")}, comps, cache, clearance)
            t = Tile(b["name"], anchor, members, pose, comps, cache)
            t.template = "pcblayout"
            if locked:
                # A LOCKED TILE HAS A REAL POSITION AND MUST CARRY IT. `pose` is relative to the
                # anchor, and Tile.x/.y are only ever assigned while a tile is being COMPOSED --
                # which a locked tile never is. Left at (0, 0) all 17 of them piled onto the
                # origin, and since compose() returns `placed + fixed` that poisoned the overlap
                # report (105 phantom overlaps), the extent, and the block map. Nothing rearranges
                # a tile that cannot move, either.
                t.x, t.y, t.d = a["at_mm"][0], a["at_mm"][1], 0
        t.sig, t.role = sig, role
        t.edge = b.get("edge")
        t.attach = b.get("attach")   # "Q6.1": this block sits AGAINST that pad's part, not on the spine/shelf
        t.group = b.get("group")     # blocks sharing this are fused into one rigid tile below
        t.flow = float(b.get("flow") or 0.0)
        t.kind = "edge" if t.edge else ("attach" if t.attach else ("power" if any(is_power_part(m) for m in members) else "signal"))
        tiles.append(t)
        if not t.group:
            # a grouped block is about to be fused away; letting it seed a replication
            # signature would stamp a twin of a tile that no longer exists
            sigs.setdefault(sig, []).append(t)
    # strays: parts in no block become one-part tiles on the shelf
    assigned = {m for t in tiles for m in t.members}
    for des, c in comps.items():
        if des in assigned or c["footprint"] not in cache:
            continue
        t = Tile(des, des, [des], {des: (0.0, 0.0, c["rot"], c["layer"])}, comps, cache)
        t.template, t.sig, t.role = "stray", (("stray", des),), {des: "A"}
        t.kind = "edge" if des.startswith("J") else "signal"
        tiles.append(t)
    # REPLICATION: the first block of a repeated signature is the template, twins copy its geometry
    twins = []
    for sig, group in sigs.items():
        if len(group) < 2:
            continue
        tmpl = group[0]
        order_t = sorted(tmpl.members, key=lambda m: (comps[m]["footprint"], tmpl.role[m], m))
        for tw in group[1:]:
            if tw.locked:
                continue
            order_w = sorted(tw.members, key=lambda m: (comps[m]["footprint"], tw.role[m], m))
            new = {}
            for mt, mw in zip(order_t, order_w):
                dx, dy, rot, _l = tmpl.pose[mt]
                new[mw] = (dx, dy, rot, comps[mw]["layer"])
            keep = (tw.role, tw.edge, tw.flow, tw.kind)
            tw.__init__(tw.name, tw.anchor, tw.members, new, comps, cache)
            tw.template, tw.sig = f"twin of {tmpl.name}", sig
            tw.role, tw.edge, tw.flow, tw.kind = keep
            twins.append((tw.name, tmpl.name))
    # LAST: fuse declared groups. After replication (a grouped block never seeds a
    # signature) and after strays, so the fused tile is the final word on what moves.
    tiles = fuse_groups(tiles, comps, cache, clearance, report if report is not None else [])
    return tiles, planes, power_k, twins


# ---------------------------------------------------------------- rat's-nest cost helpers
def placed_pins(tiles):
    idx = {}
    for t in tiles:
        for net, x, y, _m in t.pins():
            idx.setdefault(net, []).append((x, y))
    return idx


def nest_cost(pins, idx, planes, virtual=None):
    """One rat's-nest term per NET the tile carries: the distance from the centroid of the
    tile's pins on that net to the nearest placed pin of the net (a 9-pad drain is one
    connection, not nine); nets with no placed pin fall back to a virtual pull point."""
    groups = {}
    for net, x, y, _m in pins:
        if net in planes:
            continue
        groups.setdefault(net, []).append((x, y))
    c = 0.0
    for net, pts in groups.items():
        cx = sum(q[0] for q in pts) / len(pts)
        cy = sum(q[1] for q in pts) / len(pts)
        tgt = idx.get(net)
        if tgt:
            c += min(math.dist((cx, cy), q) for q in tgt)
        elif virtual and net in virtual:
            c += math.dist((cx, cy), virtual[net])
    return c


ALIGN_BONUS = 1.5     # cost discount for lining an edge or centre up with a placed tile
ALIGN_TOL = 0.26      # mm: within half a grid step counts as aligned (tidyscore uses 0.05)


def free_rects(env_w, env_h, obstacles, gap):
    """Maximal free rectangles of the envelope once every obstacle is removed.

    Guillotine-style subtraction: start with the whole board and, for each obstacle, replace every
    rectangle it touches with the (up to four) maximal strips left around it. Contained duplicates
    are pruned so the list stays short -- with 20-odd obstacles it settles around a few hundred.
    """
    rects = [(0.0, 0.0, env_w, env_h)]
    for ob in obstacles:
        ox0, oy0, ox1, oy1 = ob[0] - gap, ob[1] - gap, ob[2] + gap, ob[3] + gap
        out = []
        for r in rects:
            if ox1 <= r[0] or ox0 >= r[2] or oy1 <= r[1] or oy0 >= r[3]:
                out.append(r)
                continue
            if ox0 > r[0]:
                out.append((r[0], r[1], min(ox0, r[2]), r[3]))
            if ox1 < r[2]:
                out.append((max(ox1, r[0]), r[1], r[2], r[3]))
            if oy0 > r[1]:
                out.append((r[0], r[1], r[2], min(oy0, r[3])))
            if oy1 < r[3]:
                out.append((r[0], max(oy1, r[1]), r[2], r[3]))
        rects = [r for r in out if r[2] - r[0] > 0.05 and r[3] - r[1] > 0.05]
        pruned = []
        for i, r in enumerate(rects):
            if not any(i != j and q[0] <= r[0] + 1e-9 and q[1] <= r[1] + 1e-9
                       and q[2] >= r[2] - 1e-9 and q[3] >= r[3] - 1e-9
                       and (q[2] - q[0]) * (q[3] - q[1]) > (r[2] - r[0]) * (r[3] - r[1]) - 1e-9
                       and (i > j or q != r)
                       for j, q in enumerate(rects)):
                pruned.append(r)
        rects = pruned or rects
    return rects


def pack_free(shelf_tiles, placed, rows_top, env_w, env_h, obstacles, planes, nest, grid, gap):
    """Place every tile at the best corner of the best free rectangle. Returns what it placed.

    `nest(pins, idx)` is the caller's rat's-nest cost so the objective stays identical to the row
    packer's; the only additions are a pull toward the top-left (so the board fills from a corner
    rather than speckling) and the alignment discount that keeps rows and columns forming.
    """
    put = []
    todo = list(shelf_tiles)
    while todo:
        idx = placed_pins(placed + put)
        # same order as the row packer: whatever shares the most nets with what is already down
        pl_nets = set(idx)
        todo.sort(key=lambda q: (-sum(1 for net in q.nets if net in pl_nets and net not in planes),
                                 -len(q.members), q.name))
        t = todo.pop(0)
        rects = free_rects(env_w, env_h, obstacles + [x.box() for x in put], gap)
        best = None
        for d in ROTS:
            if any(t.pose[m][3] == BOTTOM for m in t.members) and d:
                continue
            tw, th = t.size(d)
            b = rot_box(t.box0, d)
            for r in rects:
                if r[2] - r[0] + 1e-6 < tw or r[3] - r[1] + 1e-6 < th:
                    continue
                for left, top in ((r[0], r[1]), (r[2] - tw, r[1]),
                                  (r[0], r[3] - th), (r[2] - tw, r[3] - th)):
                    left = round(left / grid) * grid
                    top = round(top / grid) * grid
                    if left < -1e-6 or top < -1e-6 or left + tw > env_w + 1e-6 or top + th > env_h + 1e-6:
                        continue
                    x, y = left - b[0], top - b[1]
                    c = nest(t.pins(d, x, y), idx)
                    c += SHELF_Y_W * top + 0.01 * left          # fill from the top-left corner
                    for q in put:                                # tidiness, priced not assumed
                        qb = q.box()
                        if (abs(qb[1] - top) < ALIGN_TOL or abs(qb[3] - (top + th)) < ALIGN_TOL
                                or abs((qb[1] + qb[3]) / 2 - (top + th / 2)) < ALIGN_TOL):
                            c -= ALIGN_BONUS
                            break
                    for q in put:
                        qb = q.box()
                        if (abs(qb[0] - left) < ALIGN_TOL or abs(qb[2] - (left + tw)) < ALIGN_TOL
                                or abs((qb[0] + qb[2]) / 2 - (left + tw / 2)) < ALIGN_TOL):
                            c -= ALIGN_BONUS
                            break
                    if best is None or c < best[0] - 1e-9:
                        best = (c, d, x, y)
        if best is None:
            return None, t          # this tile fits nowhere: the caller reports it
        _c, d, x, y = best
        t.d, t.x, t.y = d, round(x / grid) * grid, round(y / grid) * grid
        put.append(t)
    return put, None


# ---------------------------------------------------------------- the composition
def compose(tiles, planes, power_k, args):
    spine = [t for t in tiles if not t.locked and (t.kind == "power" or t.edge in ("W", "E"))]
    attached = [t for t in tiles if not t.locked and t.kind == "attach"]
    shelf = [t for t in tiles if not t.locked and t not in spine and t not in attached and t.edge != "S"]
    south = [t for t in tiles if not t.locked and t.edge == "S"]
    fixed = [t for t in tiles if t.locked]
    report = []
    # With an envelope the composition frame is the BOARD's, not a free canvas that gets slid
    # into place afterwards -- which lets the locked parts be obstacles in the same coordinates
    # the shelf packs in.
    env_box = getattr(args, "env_box", None)
    pinned = env_box is not None
    org = (env_box[0] + EDGE_MARGIN, env_box[1] + EDGE_MARGIN) if pinned else (0.0, 0.0)
    # locked boxes in COMPOSITION coordinates -- from the snapshot, never from a tile: a locked
    # tile's x/y are never assigned, so Tile.box() would hand back origin-relative numbers.
    # The obstacle is the whole IMMOVABLE TILE. A tile with one locked member emits no
    # placements at all, so every part in it stays put -- reserving only the locked pad's own
    # box would let the shelf pack straight through its siblings.
    fixed_local = [(t.box()[0] - org[0], t.box()[1] - org[1],
                    t.box()[2] - org[0], t.box()[3] - org[1]) for t in fixed] if pinned else []

    # ---- 1 spine order: W connector, then flow rank, E connector last; same-signature
    # neighbours of one rank form a STACK (a column across the flow axis)
    def key(t):
        return (-1 if t.edge == "W" else (10 ** 6 if t.edge == "E" else t.flow), t.name)
    spine.sort(key=key)
    units, i = [], 0
    while i < len(spine):
        j = i + 1
        while j < len(spine) and spine[j].sig == spine[i].sig and spine[j].flow == spine[i].flow and len(spine[i].members) > 1:
            j += 1
        units.append(spine[i:j])
        i = j
    # adjacent-swap refinement on the chain: fewer power-net spans between non-adjacent units
    unit_nets = [set().union(*(t.nets for t in u)) - planes for u in units]

    def span_cost(order):
        c = 0
        for net in set().union(*unit_nets):
            idxs = [k for k, ui in enumerate(order) if net in unit_nets[ui]]
            if len(idxs) >= 2:
                c += (max(idxs) - min(idxs)) * (3 if net in power_k else 1)
        return c
    order = list(range(len(units)))
    lo = 1 if units and units[0][0].edge == "W" else 0
    hi = len(units) - (1 if units and units[-1][0].edge == "E" else 0)
    improved = True
    while improved:
        improved = False
        for k in range(lo, hi - 1):
            trial = order[:]
            trial[k], trial[k + 1] = trial[k + 1], trial[k]
            if span_cost(trial) < span_cost(order):
                order, improved = trial, True
    units = [units[k] for k in order]

    # ---- 2 lay the spine along +x, top-aligned at y = 0, rotation by rat's-nest cost. Two
    # passes: the first measures the chain line (bottom of the single tiles), the second uses
    # it so a STACK's shelf-bound pins face left-below (where the shelf actually is) and a
    # single tile may sit top-aligned, centred on, or bottom-aligned with its predecessor.
    shelf_nets = set().union(*(t.nets for t in shelf + south)) if (shelf or south) else set()
    chain_bottom = None
    for _pass in range(2):
        placed, cursor, prev_ext, spine_h = [], 0.0, None, 0.0
        for ui, unit in enumerate(units):
            down_nets = set()
            for later in units[ui + 1:]:
                for t in later:
                    down_nets |= t.nets
            is_stack = len(unit) > 1
            best = None
            for d in ROTS:
                if any(any(t.pose[m][3] == BOTTOM for m in t.members) for t in unit) and d:
                    continue
                w = max(t.size(d)[0] for t in unit)
                h_all = sum(t.size(d)[1] for t in unit) + TILE_GAP * (len(unit) - 1)
                tops = [0.0]
                if not is_stack and prev_ext is not None:
                    pcy = (prev_ext[0] + prev_ext[1]) / 2
                    tops += [max(0.0, pcy - h_all / 2), max(0.0, prev_ext[1] - h_all)]
                for top0 in tops:
                    idx = placed_pins(placed)
                    cost, top, poses = 0.0, top0, []
                    for t in unit:
                        tw, th = t.size(d)
                        b = rot_box(t.box0, d)
                        x = cursor + (w - tw) / 2 - b[0]
                        y = top - b[1]
                        pins = t.pins(d, x, y)
                        cx, cy = cursor + w / 2, top + th / 2
                        virtual = {}
                        for net in t.nets - planes:
                            if net in down_nets:
                                virtual[net] = (cursor + w + DOWNSTREAM_MM, cy)
                            elif net in shelf_nets:
                                if is_stack and chain_bottom is not None:
                                    virtual[net] = (cursor - DOWNSTREAM_MM, max(cy, chain_bottom + DOWNSTREAM_MM))
                                else:
                                    virtual[net] = (cx, (chain_bottom if chain_bottom is not None else top + th) + DOWNSTREAM_MM)
                        cost += nest_cost(pins, idx, planes, virtual)
                        if t.edge in ("W", "E"):
                            conn = [(px, py) for net, px, py, m in pins if m.startswith("J")] or [(px, py) for _n, px, py, _m in pins]
                            mx = sum(p[0] for p in conn) / len(conn)
                            cost += EDGE_W * ((mx - cursor) if t.edge == "W" else (cursor + w - mx))
                        poses.append((t, x, y))
                        top += th + TILE_GAP
                    # board SHAPE is part of the objective: a chain tile standing tall and narrow
                    # keeps the spine short, a stack column keeps the board low -- both put the
                    # shelf under the chain instead of leaving an empty corner
                    shape = AREA_W * (cursor + w) * max(spine_h, top0 + h_all)
                    if os.environ.get("PCBCOMPOSE_DEBUG") and _pass:
                        print(f"    cand {unit[0].name[:24]:24} rot{d:4} top {top0:5.1f} nest {cost:7.1f} shape {shape:6.1f} w {w:5.1f} h {h_all:5.1f}")
                    cost += shape
                    if best is None or cost < best[0] - 1e-9:
                        best = (cost, d, w, poses, top0, top0 + h_all)
            cost, d, w, poses, t0, t1 = best
            for t, x, y in poses:
                t.d, t.x, t.y = d, round(x / GRID) * GRID, round(y / GRID) * GRID
                placed.append(t)
            prev_ext = (t0, t1)
            spine_h = max(spine_h, t1)
            cursor += w + SPINE_GAP
        chain_bottom = max((t.box()[3] for u in units if len(u) == 1 for t in u), default=0.0)
    spine_w = max((t.box()[2] for t in placed), default=0.0)
    chain_right = max((t.box()[2] for u in units if len(u) == 1 and not u[0].edge for t in u), default=spine_w)
    spine_bottom = max((t.box()[3] for t in placed), default=0.0)
    chain_bottom = chain_bottom or spine_bottom

    # ---- 3 the control shelf: SHELF rows under the chain line. Every tile in a row shares the
    # row's top line; a row's height is its tallest tile; the next row starts under it. The spine
    # tiles that hang below the chain line (a stack, a tall connector) are obstacles: each row is
    # cut into the free x-intervals beside them. A tile takes the (row, interval, rotation) slot
    # that shortens its rat's nest, with a small preference for the upper rows and the left.
    area = sum((t.size()[0] + TILE_GAP) * (t.size()[1] + TILE_GAP) for t in shelf + south)
    # THE BOARD'S OWN WIDTH WINS. Without an envelope the shelf width is a density guess
    # (sqrt(area / 0.55)) and the outline gets fitted round whatever comes out -- fine while the
    # envelope is still free, wrong whenever it is not, which is every board that has to fit a
    # mechanical stack. Given one, the shelf wraps inside it instead of sprawling past it.
    env_w = getattr(args, "env_w", 0.0) or 0.0
    width = env_w if env_w > 0 else max(spine_w, math.sqrt(area / 0.55) if area else 0.0, 10.0)
    width = max(width, 10.0)
    # Every locked part is an obstacle for the whole height of the shelf, not just below the
    # chain line: a pinned connector on the south edge has to be packed around like any other
    # solid thing. The spine tiles that hang below the chain line join them.
    obstacles = [t.box() for t in placed if t.box()[3] > chain_bottom + 1e-6] + fixed_local
    rows = [{"top": chain_bottom + TILE_GAP, "h": 0.0, "tiles": []}]

    def intervals(top, h):
        free = [[0.0, width]]
        for ob in obstacles:
            if ob[3] + TILE_GAP <= top or ob[1] - TILE_GAP >= top + h:
                continue
            nxt = []
            for l, r in free:
                if ob[2] + TILE_GAP <= l or ob[0] - TILE_GAP >= r:
                    nxt.append([l, r])
                    continue
                if l < ob[0] - TILE_GAP:
                    nxt.append([l, ob[0] - TILE_GAP])
                if r > ob[2] + TILE_GAP:
                    nxt.append([ob[2] + TILE_GAP, r])
            free = nxt
        return free

    def slots_in(row, tw, th):
        """(left, top) slots: both ends of every free sub-interval of the row (a tile may pack
        against the stack on its right as well as against the row's left end)."""
        h = max(row["h"], th)
        out = []
        for l, r in intervals(row["top"], h):
            free = [[l, r]]
            for b in sorted(t.box() for t in row["tiles"]):
                nxt = []
                for fl, fr in free:
                    if b[2] + TILE_GAP <= fl or b[0] - TILE_GAP >= fr:
                        nxt.append([fl, fr])
                        continue
                    if fl < b[0] - TILE_GAP:
                        nxt.append([fl, b[0] - TILE_GAP])
                    if fr > b[2] + TILE_GAP:
                        nxt.append([b[2] + TILE_GAP, fr])
                free = nxt
            for fl, fr in free:
                if fr - fl + 1e-6 >= tw:
                    out.append((fl, row["top"]))
                    out.append((fr - tw, row["top"]))
        return sorted(set(out))

    ext_bottom = max((t.box()[3] for t in placed), default=0.0)

    # FREE-RECTANGLE PACKING when the board is bounded. Rows cannot use the space beside an
    # obstacle two rows up, and a board with connectors pinned all round it is nothing but such
    # gaps; on avionics the row packer wanted 320 mm of height for a 73 mm board. Only on a
    # bounded board -- with a free outline the row model's tidiness is worth more than the
    # density, because there is no density pressure at all.
    if pinned and getattr(args, "pack", "auto") != "rows" and (shelf or south):
        def _nest(pins, idx):
            return nest_cost(pins, idx, planes)
        got, stuck = pack_free(shelf + south, placed, chain_bottom + TILE_GAP,
                               args.env_w, args.env_h, obstacles, planes, _nest, GRID, TILE_GAP)
        if got is not None:
            placed.extend(got)
            report.append(f"  free-rectangle packing: {len(got)} tile(s) into the bounded envelope")
            # Emptying these makes the row shelf and the south pass no-ops, so the function still
            # runs on to step 5 and the composition gets translated into the BOARD's frame. An
            # early return skipped that and left every packed tile in composition coordinates.
            shelf, south = [], []
        else:
            report.append(f"  free-rectangle packing could not place {stuck.name!r} "
                          f"({stuck.size()[0]:.1f} x {stuck.size()[1]:.1f} mm); falling back to rows")

    # A row whose whole span is blocked by a locked part must still be allowed to exist further
    # down; `intervals()` returning nothing for a row is a legitimate answer, not a dead end.
    todo = shelf[:]
    while todo:
        idx = placed_pins(placed)
        pl_nets = set(idx)

        def weight(t):
            return sum(1 for net in t.nets if net in pl_nets and net not in planes)
        todo.sort(key=lambda t: (-weight(t), -len(t.members), t.name))
        t = todo.pop(0)
        best = None
        for d in ROTS:
            if any(t.pose[m][3] == BOTTOM for m in t.members) and d:
                continue
            tw, th = t.size(d)
            b = rot_box(t.box0, d)
            turn = ROW_TURN_W if (t.template == "row" and d in (90, 270)) else 0.0
            for ri, row in enumerate(rows):
                last = ri == len(rows) - 1
                if th > row["h"] + 1e-6 and not last:
                    continue        # only the last row may still grow
                for left, top in slots_in(row, tw, th):
                    x, y = left - b[0], top - b[1]
                    grow = max(0.0, top + th - ext_bottom)
                    beyond = BEYOND_W * max(0.0, left - chain_right)
                    c = nest_cost(t.pins(d, x, y), idx, planes) + SHELF_Y_W * top + BBOX_W * grow + turn + beyond + 0.01 * left
                    if best is None or c < best[0] - 1e-9:
                        best = (c, d, x, y, ri, None)
            if rows[-1]["tiles"]:      # a fresh row under the last one
                nr = {"top": rows[-1]["top"] + rows[-1]["h"] + TILE_GAP, "h": 0.0, "tiles": []}
                for left, top in slots_in(nr, tw, th):
                    x, y = left - b[0], top - b[1]
                    beyond = BEYOND_W * max(0.0, left - chain_right)
                    c = nest_cost(t.pins(d, x, y), idx, planes) + SHELF_Y_W * top + BBOX_W * th + turn + beyond + 0.01 * left
                    if best is None or c < best[0] - 1e-9:
                        best = (c, d, x, y, len(rows), nr["top"])
        if best is None:
            # Every row, and the one under it, is blocked clear across by a locked part. Walk
            # down until the tile fits. The step is the placement grid, so nothing is missed.
            probe = rows[-1]["top"] + rows[-1]["h"] + TILE_GAP
            for _ in range(600):
                for d in ROTS:
                    if any(t.pose[m][3] == BOTTOM for m in t.members) and d:
                        continue
                    tw, th = t.size(d)
                    b = rot_box(t.box0, d)
                    for left, top in slots_in({"top": probe, "h": 0.0, "tiles": []}, tw, th):
                        x, y = left - b[0], top - b[1]
                        c = nest_cost(t.pins(d, x, y), idx, planes) + SHELF_Y_W * top + 0.01 * left
                        if best is None or c < best[0] - 1e-9:
                            best = (c, d, x, y, len(rows), probe)
                if best is not None:
                    break
                probe += GRID * 2
            if best is None:
                sys.exit(f"pcbcompose: nowhere to put tile {t.name!r} "
                         f"({t.size()[0]:.1f} x {t.size()[1]:.1f} mm) -- every row within "
                         f"{probe:.0f} mm is blocked across the usable {width:.1f} mm width. "
                         f"The board is too narrow for this block, or a locked part is in the way.")
        c, d, x, y, ri, new_top = best
        if ri == len(rows):
            rows.append({"top": new_top if new_top is not None
                         else rows[-1]["top"] + rows[-1]["h"] + TILE_GAP, "h": 0.0, "tiles": []})
        t.d, t.x, t.y = d, round(x / GRID) * GRID, round(y / GRID) * GRID
        rows[ri]["tiles"].append(t)
        rows[ri]["h"] = max(rows[ri]["h"], t.box()[3] - rows[ri]["top"])
        placed.append(t)
        ext_bottom = max(t.box()[3] for t in placed)

    # ---- 3b attached tiles: `attach: "Q6.1"` puts the block AGAINST that pad's part, its own pin
    # on the pad's net nearest the pad, wherever round the host it fits (the current-sense shunt
    # at the foot of the low-side source column; flow-ranked it landed past the connector and the
    # 10 A return had to cross every phase and the bus)
    for t in attached:
        des, _, pin = t.attach.partition(".")
        host = next((u for u in placed if des in u.members), None)
        net = next((q["net"] for q in t.comps.get(des, {}).get("pads", []) if str(q["n"]) == pin), None) if host else None
        tgt = next(((px, py) for n, px, py, m in host.pins() if m == des and n == net), None) if host else None
        if tgt is None:
            report.append(f"WARNING: {t.name} attaches to {t.attach} but that pad is not placed; the block is left where it was")
            continue
        hb = host.box()
        idx = placed_pins(placed)
        best = None
        for d in ROTS:
            tw, th = t.size(d)
            b = rot_box(t.box0, d)
            for side in ("W", "E", "N", "S"):
                for k in range(-10, 11):
                    off = k * GRID * 2
                    if side == "W":
                        left, top = hb[0] - TILE_GAP - tw, tgt[1] - th / 2 + off
                    elif side == "E":
                        left, top = hb[2] + TILE_GAP, tgt[1] - th / 2 + off
                    elif side == "N":
                        left, top = tgt[0] - tw / 2 + off, hb[1] - TILE_GAP - th
                    else:
                        left, top = tgt[0] - tw / 2 + off, hb[3] + TILE_GAP
                    x, y = round((left - b[0]) / GRID) * GRID, round((top - b[1]) / GRID) * GRID
                    bb = t.box(d, x, y)
                    if bb[0] < -1e-6 or bb[1] < -1e-6:
                        continue
                    if any(bb[0] < ob[2] + TILE_GAP - 1e-6 and bb[2] > ob[0] - TILE_GAP + 1e-6
                           and bb[1] < ob[3] + TILE_GAP - 1e-6 and bb[3] > ob[1] - TILE_GAP + 1e-6
                           for ob in (o.box() for o in placed)):
                        continue
                    pins = t.pins(d, x, y)
                    mine = [(px, py) for n, px, py, m in pins if n == net]
                    dist = min(math.dist(q, tgt) for q in mine) if mine else 0.0
                    c = dist + 0.2 * nest_cost(pins, idx, planes)
                    if best is None or c < best[0] - 1e-9:
                        best = (c, d, x, y)
        if best is None:
            report.append(f"WARNING: no room for {t.name} against {t.attach}; the block is left where it was")
            continue
        _c, d, x, y = best
        t.d, t.x, t.y = d, x, y
        placed.append(t)
        report.append(f"  {t.name} attached to {t.attach} ({_c:.1f} mm from its pin)")

    # ---- 4 south-edge connectors under the shelf, x at the centroid of what they connect to
    bottom = max((t.box()[3] for t in placed), default=0.0)
    for t in south:
        idx = placed_pins(placed)
        best = None
        for d in ROTS:
            tw, th = t.size(d)
            b = rot_box(t.box0, d)
            pts = [q for net in t.nets - planes for q in idx.get(net, [])]
            cx = (sum(p[0] for p in pts) / len(pts)) if pts else width / 2
            left = min(max(cx - tw / 2, 0.0), max(width - tw, 0.0))
            x, y = left - b[0], bottom + TILE_GAP - b[1]
            pins = t.pins(d, x, y)
            conn = [(px, py) for net, px, py, m in pins]
            my = sum(p[1] for p in conn) / len(conn)
            c = nest_cost(pins, idx, planes) + EDGE_W * (bottom + TILE_GAP + th - my)
            if best is None or c < best[0] - 1e-9:
                best = (c, d, x, y)
        _c, d, x, y = best
        t.d, t.x, t.y = d, round(x / GRID) * GRID, round(y / GRID) * GRID
        placed.append(t)

    # ---- 5 world frame. With an envelope the frame was fixed before anything was placed and the
    # locked parts were packed around, so there is nothing to slide: sliding now would only move
    # the composition off the board it was just fitted to.
    ox, oy = (org if pinned else (10.0, 10.0))
    if fixed and not pinned:
        # Same correction for the un-pinned path: real boxes, not tile-relative ones.
        fboxes = getattr(args, "locked_boxes", []) or [t.box() for t in fixed]
        fidx = placed_pins(fixed)
        ab = [min(t.box()[0] for t in placed), min(t.box()[1] for t in placed),
              max(t.box()[2] for t in placed), max(t.box()[3] for t in placed)]
        fb = [min(b[0] for b in fboxes), min(b[1] for b in fboxes), max(b[2] for b in fboxes), max(b[3] for b in fboxes)]
        best = None
        for gx in range(-60, 61, 2):
            for gy in range(-60, 61, 2):
                dx, dy = fb[0] + gx - ab[0], fb[1] + gy - ab[1]
                bad = False
                for t in placed:
                    b = t.box()
                    b = [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy]
                    if any(b[0] < f[2] + 0.5 and b[2] > f[0] - 0.5 and b[1] < f[3] + 0.5 and b[3] > f[1] - 0.5 for f in fboxes):
                        bad = True
                        break
                if bad:
                    continue
                c = sum(nest_cost([(n, x + dx, y + dy, m) for n, x, y, m in t.pins()], fidx, planes) for t in placed)
                if best is None or c < best[0]:
                    best = (c, dx, dy)
        if best is None:
            report.append("WARNING: no offset clears the locked parts; assembly left at (10,10)")
        else:
            ox, oy = best[1], best[2]
        report.append(f"  {len(fixed)} locked tile(s) held; assembly slid by ({ox:.1f},{oy:.1f}) to sit against them")
    for t in placed:
        t.x = round((t.x + ox) / GRID) * GRID
        t.y = round((t.y + oy) / GRID) * GRID
    return placed + fixed, units, width, report


# ---------------------------------------------------------------- main
def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("plan", help="boards/<b>/pcbplan.json (blocks, anchors, serves, flow, edge)")
    p.add_argument("--from", dest="src", help="board snapshot AFTER pcblayout (kicadrun: @snap)")
    p.add_argument("--netclasses", help="default: netclasses.json next to the plan")
    p.add_argument("--check", action="store_true")
    p.add_argument("--envelope", help="usable board size WxH in mm; default: the board's own Edge.Cuts")
    p.add_argument("--gap", type=float, default=None,
                   help="mm between tile courtyards; default: the plan's clearance_mm (0.5). A tile "
                        "box is already a courtyard, so this is copper clearance, not a keep-out.")
    p.add_argument("--pack", choices=("auto", "rows", "free"), default="auto",
                   help="auto (default): free-rectangle packing on a bounded board, rows on a free "
                        "one; rows: always the row/skyline shelf; free: always free rectangles")
    p.add_argument("--no-envelope", action="store_true",
                   help="compose freely and let the outline be fitted afterwards (the old behaviour; "
                        "only right when the board's size is genuinely still open)")
    p.add_argument("-o", "--out")
    a = p.parse_args(argv)
    plan = json.loads(pathlib.Path(a.plan).read_text(encoding="utf-8"))
    global TILE_GAP
    TILE_GAP = float(a.gap) if a.gap is not None else max(0.3, float(plan.get("clearance_mm", 0.5)))
    ncp = pathlib.Path(a.netclasses) if a.netclasses else pathlib.Path(a.plan).parent / "netclasses.json"
    nc = json.loads(ncp.read_text(encoding="utf-8")) if ncp.exists() else {}
    snap = json.loads(pathlib.Path(a.src).read_text(encoding="utf-8")) if a.src else ps.read_live()
    cache = json.loads(CACHE.read_text(encoding="utf-8"))["footprints"]
    comps = {c["des"]: c for c in snap["components"]}
    # the transform convention is proven on the snapshot itself before any pose is trusted
    worst = 0.0
    for c in snap["components"]:
        e = cache.get(c["footprint"])
        if not e:
            continue
        got = part_pads(e, c["at_mm"], c["rot"], c["layer"])
        for q in c["pads"]:   # a pad NUMBER can repeat (PowerPAK: two pads "8"), so match the nearest
            same = [(x, y) for n, x, y in got if n == q["n"]]
            if same:
                worst = max(worst, min(math.dist(s, q["at_mm"]) for s in same))
    if worst > 0.02:
        sys.exit(f"pad transform disagrees with the snapshot by {worst:.3f} mm -- refusing to compose")

    # The envelope the placement has to live inside, from the board's own Edge.Cuts. `--envelope`
    # overrides it; `--no-envelope` restores the old free-sprawl behaviour for a board whose
    # outline really is still to be decided.
    a.env_w = a.env_h = 0.0
    a.env_box = None
    if not a.no_envelope:
        if a.envelope:
            try:
                w_s, h_s = a.envelope.lower().split("x")
                a.env_w, a.env_h = float(w_s), float(h_s)
            except ValueError:
                sys.exit(f"--envelope wants WxH in mm, got {a.envelope!r}")
        else:
            segs = snap.get("outline_segments_mm") or []
            if segs:
                xs = [v for sg in segs for v in (sg[0], sg[2])]
                ys = [v for sg in segs for v in (sg[1], sg[3])]
                a.env_box = (min(xs), min(ys), max(xs), max(ys))
                a.env_w = (max(xs) - min(xs)) - 2 * EDGE_MARGIN
                a.env_h = (max(ys) - min(ys)) - 2 * EDGE_MARGIN
    if a.env_w > 0:
        print(f"  envelope {a.env_w + 2 * EDGE_MARGIN:.1f} x {a.env_h + 2 * EDGE_MARGIN:.1f} mm "
              f"(usable {a.env_w:.1f} x {a.env_h:.1f} after {EDGE_MARGIN:.1f} mm edge margin)")

    # WHERE THE LOCKED PARTS ACTUALLY ARE. Straight from the snapshot: a locked part does not
    # move, so its obstacle box is its own footprint at its own pose -- no tile frame involved.
    a.locked_boxes = []
    for c in snap["components"]:
        if not c.get("lock"):
            continue
        e = cache.get(c["footprint"])
        if e:
            a.locked_boxes.append(part_box(e, c["at_mm"], c["rot"], c["layer"]))
    if a.locked_boxes:
        print(f"  {len(a.locked_boxes)} locked part(s) treated as obstacles to compose around")

    pre_report = []
    tiles, planes, power_k, twins = build_tiles(plan, snap, cache, nc, pre_report)
    placed, units, width, report = compose(tiles, planes, power_k, a)
    report = pre_report + report
    for w in report:
        print(w)
    # block map
    print(f"{len(tiles)} tiles: {sum(1 for t in tiles if t.kind == 'power')} spine, "
          f"{sum(1 for t in tiles if t.kind == 'edge')} edge, {sum(1 for t in tiles if t.kind == 'signal')} shelf; "
          f"{len(twins)} twin(s) replicated" + (": " + ", ".join(f"{a_} <- {b_}" for a_, b_ in twins) if twins else ""))
    print(f"  spine: " + " -> ".join("[" + " | ".join(t.name for t in u) + "]" if len(u) > 1 else u[0].name for u in units))
    print(f"  shelf width {width:.1f} mm")
    for t in sorted(placed, key=lambda t: (t.box()[1], t.box()[0])):
        b = t.box()
        print(f"  {t.kind:6} {t.name:34} {t.template:18} rot{t.d:4} at ({b[0]:6.1f},{b[1]:6.1f})-({b[2]:6.1f},{b[3]:6.1f}) "
              f"{b[2]-b[0]:5.1f}x{b[3]-b[1]:5.1f}  {' '.join(t.members)}")
    # tiles never overlap by construction; prove it anyway (the gate that matters is placescore)
    bad = 0
    for i, t in enumerate(placed):
        for u in placed[i + 1:]:
            # Two LOCKED tiles are on the board as the human left them; their bounding boxes may
            # interleave without a single part touching, and neither can be moved anyway. Only a
            # tile this run actually placed can be a placement defect.
            if t.locked and u.locked:
                continue
            b, c = t.box(), u.box()
            if b[0] < c[2] and b[2] > c[0] and b[1] < c[3] and b[3] > c[1]:
                bad += 1
                print(f"  OVERLAP {t.name} x {u.name}", file=sys.stderr)
    all_b = [t.box() for t in placed]
    ext = [min(b[0] for b in all_b), min(b[1] for b in all_b), max(b[2] for b in all_b), max(b[3] for b in all_b)]
    print(f"  extent {ext[2]-ext[0]:.1f} x {ext[3]-ext[1]:.1f} mm, tile overlaps {bad}")
    over = [0.0, 0.0]
    if a.env_w > 0:
        # Measure what THIS RUN PLACED. A locked connector sits at the board edge by the human's
        # decision -- outside the margin reserved for our own tiles -- so including it in the fit
        # test reports an overflow that is neither ours nor a defect.
        own = [t.box() for t in placed if not t.locked] or [ext]
        oe = [min(b[0] for b in own), min(b[1] for b in own),
              max(b[2] for b in own), max(b[3] for b in own)]
        over = [max(0.0, (oe[2] - oe[0]) - a.env_w), max(0.0, (oe[3] - oe[1]) - a.env_h)]
        if over[0] > 0.01 or over[1] > 0.01:
            # Say it in millimetres. "It did not fit" is not actionable; "22.4 mm too wide,
            # 153.2 mm too tall" tells you whether to re-block the design or grow the board.
            print(f"  DOES NOT FIT: {over[0]:.1f} mm too wide, {over[1]:.1f} mm too tall "
                  f"for the usable {a.env_w:.1f} x {a.env_h:.1f} mm", file=sys.stderr)
        else:
            print(f"  fits the envelope with {a.env_w - (oe[2]-oe[0]):.1f} x "
                  f"{a.env_h - (oe[3]-oe[1]):.1f} mm to spare")
    if a.check:
        print("--check: nothing written")
        return 1 if bad else 0
    placements = [pl for t in placed if not t.locked for pl in t.placements()]
    tmp = HERE.parent.parent / ".tmp"
    tmp.mkdir(exist_ok=True)
    (tmp / "pcb-blocks.json").write_text(json.dumps({
        "blocks": [{"name": t.name, "members": t.members, "kind": t.kind, "template": t.template} for t in placed]}, indent=1),
        encoding="utf-8")
    out = {"name": "composed", "_generated_by": "pcbcompose.py", "_extent_mm": [round(v, 2) for v in ext],
           "_tile_overlaps": bad, "_envelope_mm": [round(a.env_w, 2), round(a.env_h, 2)],
           "_overflow_mm": [round(over[0], 2), round(over[1], 2)],
           "_spine": [[t.name for t in u] for u in units], "placements": placements}
    dest = pathlib.Path(a.out or "compose.place.json")
    dest.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"-> {dest} ({len(placements)} parts)")
    return 1 if (bad or over[0] > 0.01 or over[1] > 0.01) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
