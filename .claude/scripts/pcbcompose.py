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
SCREW_HEAD_MM = 1.4   # M3 screw head / standoff beyond the hole barrel (same as placescore)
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

    def member_boxes(self, d=None, x=None, y=None):
        """Each member's courtyard in world coordinates at the tile's pose."""
        d = self.d if d is None else d
        x = self.x if x is None else x
        y = self.y if y is None else y
        out = []
        for m in self.members:
            dx, dy, rot, layer = self.pose[m]
            b = part_box(self.cache[self.comps[m]["footprint"]], (dx, dy), rot, layer)
            b = rot_box(b, d)
            out.append([b[0] + x, b[1] + y, b[2] + x, b[3] + y])
        return out

    def occupancy(self, d=None, x=None, y=None, pad=0.0):
        """What the tile actually occupies: member courtyards, overlapping ones merged.

        Merging matters twice over -- it keeps the obstacle list short enough that free_rects
        stays cheap, and it makes a DENSE tile collapse back to (nearly) its bounding box, which
        is the honest description of it. A sparse tile stays sparse, and its void becomes free
        space that a smaller tile can be placed into.
        """
        boxes = [[b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad]
                 for b in self.member_boxes(d, x, y)]
        merged = True
        while merged and len(boxes) > 1:
            merged = False
            out = []
            for b in boxes:
                for q in out:
                    if b[0] < q[2] and b[2] > q[0] and b[1] < q[3] and b[3] > q[1]:
                        q[0], q[1] = min(q[0], b[0]), min(q[1], b[1])
                        q[2], q[3] = max(q[2], b[2]), max(q[3], b[3])
                        merged = True
                        break
                else:
                    out.append(list(b))
            boxes = out
        return boxes

    def place_topleft(self, left, top, d):
        """Set world pose so the rotated box's top-left corner sits at (left, top), on grid."""
        b = rot_box(self.box0, d)
        self.d = d
        self.x = round((left - b[0]) / GRID) * GRID
        self.y = round((top - b[1]) / GRID) * GRID

    def dissolve(self, served=()):
        """LOOSEN this tile: the anchor and every served satellite stay one rigid tile, and only
        the bus members become tiles of their own.

        A satellite with `serves` is where it is because of a PIN -- the datasheet put it there
        and lane packing honoured that. Breaking it loose and trusting a two-pin part's rat's-nest
        pull to bring it back scattered the RP2350's decoupling across the whole board (14 of 15
        caps strayed, the worst 40.7 mm from the pin it decouples). The bus members are the ones
        that genuinely can go anywhere, and they are what gets set loose.
        """
        keep = {self.anchor} | {m for m in self.members if m in served}
        out = []
        if len(keep) > 1 or len(keep) == len(self.members):
            core = Tile(self.name, self.anchor, [m for m in self.members if m in keep],
                        {m: self.pose[m] for m in self.members if m in keep}, self.comps, self.cache)
            core.template = self.template
            core.sig, core.role = None, {m: self.role.get(m, "A") for m in core.members}
            core.edge, core.attach, core.group, core.flow, core.kind = \
                self.edge, self.attach, self.group, self.flow, self.kind
            core.d = 0
            out.append(core)
        for m in self.members:
            if m in keep:
                continue
            _dx, _dy, rot, layer = self.pose[m]
            # the part keeps its ORIENTATION and loses its position: the packer will choose a
            # new one for it, which is the whole point of dissolving the block
            t = Tile(f"{self.name}:{m}", m, [m], {m: (0.0, 0.0, (rot + self.d) % 360, layer)},
                     self.comps, self.cache)
            t.template = f"part of {self.name}"
            t.sig, t.role = None, {m: "A"}
            t.edge = None            # a single part is not what an edge hint was about
            t.attach = self.attach
            t.group = self.group
            t.flow = self.flow
            t.kind = self.kind if self.kind != "edge" else "signal"
            t.from_tile = self.name
            out.append(t)
        return out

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


# Measured off two independent expert layouts of an RP2350 -- Raspberry Pi's own
# RPI-RP2350A-MINIMAL reference (MIT) and the fabricated stratos2-avionics board. Both put the
# satellite ring 2.2-3.0 mm clear of the package pads.
LANE_CLEAR = 2.0      # mm from the package's pad extent to the near edge of the first lane (was 2.5; the
                      # references measure 2.2-3.0 pad-to-pad and a courtyard already adds ~0.25 each side)
LANE_STEP = 2.5       # mm outward to the next lane when one fills
LANE_HALF_RUN = 4.5   # mm: a lane runs at least this far each way from the package centre (was 7.0:
                      # that gave a 6.6 mm D-Pak 14 mm lanes and a 25 x 17 mm tile for ten parts)
                      # before spilling. Both references run lanes 12-14 mm long around a 7 mm
                      # QFN; measured against the package's own corner instead, a 5 mm D-Pak got
                      # two parts per lane and fanned sixteen of them out to dx = -46.
LANE_MAX = 6          # lanes per edge before giving up and leaving it to separate(). Three
                      # ran out on the MIC29302: one +5V pin, seven caps, ~9 mm of edge, and the
                      # overflow was pushed radially into a 40 mm tile.


def lane_pack(pose, anchor, serves, comps, cache, clearance, anchor_at=None, bounds=None,
              blocked=(), anchor_locked=False, bus=()):
    """Arrange the anchor's satellites in lanes along the package edges. Returns how many moved.

    Each satellite goes on the edge ITS OWN served pin is on, at the lane's constant offset, with
    the lane's constant rotation, packed along the edge in pin order and pulled toward its pin.
    Collisions are resolved by sliding ALONG the lane -- the direction with room -- instead of
    radially outward, which is what inflated the ring to two and a half times its proper size.
    """
    a = comps[anchor]
    ae = cache.get(a["footprint"])
    if not ae:
        return set()
    pads = {str(n): (x, y) for n, x, y in part_pads(ae, (0, 0), pose[anchor][2], pose[anchor][3])}
    if not pads:
        return set()
    xs = [p[0] for p in pads.values()]
    ys = [p[1] for p in pads.values()]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    hw, hh = max((max(xs) - min(xs)) / 2, 1e-6), max((max(ys) - min(ys)) / 2, 1e-6)

    # which edge each satellite belongs to, and where along that edge its pin sits
    by_edge = {"W": [], "E": [], "N": [], "S": []}
    for m, spec in serves.items():
        if m not in pose or m == anchor or comps.get(m, {}).get("lock"):
            continue
        tgt, _, pin = str(spec).partition(".")
        if tgt != anchor or pin not in pads:
            continue
        px, py = pads[pin]
        rx, ry = (px - cx) / hw, (py - cy) / hh
        if abs(rx) >= abs(ry):
            edge = "E" if rx >= 0 else "W"
        else:
            edge = "S" if ry >= 0 else "N"
        by_edge[edge].append((py if edge in "WE" else px, m))
    # BUS MEMBERS GO ON THE LANES TOO. A member with no `serves` -- a bulk cap, a pull-up --
    # used to be seeded in a ring round the anchor and left to separate(), which then had to
    # negotiate between it and the lanes and did not converge: four overlaps inside the
    # avionics mcu group, every one a bus member against a laned part. It belongs on the edge
    # with the most room, at the end of that edge's queue, where it packs like everything else.
    for m in bus:
        if m in pose and m != anchor and not comps.get(m, {}).get("lock")                 and not any(m == q for lst in by_edge.values() for _w, q in lst):
            edge = min(by_edge, key=lambda e: len(by_edge[e]))
            centre_along = cy if edge in "WE" else cx
            by_edge[edge].append((centre_along, m))
    if not any(by_edge.values()):
        return set()

    moved = set()
    deferred = []            # parts a lane could not hold: laned again on any edge with room
    for edge, items in by_edge.items():
        if not items:
            continue
        items.sort()
        horiz = edge in "WE"
        # one rotation for the whole lane: long axis perpendicular to the edge, which is what
        # both references do and what puts the part's two pads in line with the escape
        rot = (pose[anchor][2] + (0 if horiz else 90)) % 360
        lane, idx = 0, 0
        # A LANE STARTS WHERE THE LAST ONE ENDED. Measuring every lane from the package instead
        # put lane 1 inside lane 0 whenever lane 0 held a deeper part than lane 1 does, which is
        # the usual case -- the big parts get placed first. That was 14 courtyard overlaps.
        inner = (hw if horiz else hh) + LANE_CLEAR
        while idx < len(items) and lane < LANE_MAX:
            # A LANE IS AS DEEP AS THE PARTS ON IT -- not as deep as the deepest part still
            # waiting. Measured on the MIC29302 block: a 6.3 mm electrolytic near the end of
            # the queue made every lane before it 10 mm deep, six lanes of one 0402 each marched
            # out to dx = -60.8, and the tile was 89 x 11 mm. So decide the lane's members first
            # (pass 1, against the corner rule) and take the depth from exactly those (pass 2).
            take = []
            run = None
            for k in range(idx, len(items)):
                want, m = items[k]
                b = part_box(cache[comps[m]["footprint"]], (0, 0), rot, pose[m][3])
                span = (b[3] - b[1]) if horiz else (b[2] - b[0])
                pitch = span + clearance
                pos = want if run is None else max(want, run + pitch)
                # spill when the part STARTS past the package corner -- comparing its far edge
                # meant a part wider than the corner allowance could never sit on a lane at all
                corner = max((hh if horiz else hw) + LANE_CLEAR, LANE_HALF_RUN)
                # spill on the LENGTH of the run, not on where it has got to: packing upward
                # from the first pin and spilling once the position passed +corner used only
                # half of every lane, and the centring that follows can only move a run whose
                # membership left it room to move
                lo_run = take[0][1] - take[0][2] / 2 if take else pos - span / 2
                if take and (pos + span / 2) - lo_run > 2 * corner:
                    break
                take.append((m, pos, span))
                run = pos
            if not take:
                break
            # CENTRE THE LANE ON ITS PINS. Packing from the first pin and advancing one way used
            # only -2.5..+8 of a lane allowed -7..+7: the MIC29302's sixteen satellites filled five
            # lanes stacked out to dx = 37 where three would do. Slide the whole run so its
            # midpoint sits on the mean of the pins it serves, inside the allowed run.
            mid_want = sum(items[k][0] for k in range(idx, idx + len(take))) / len(take)
            lo_run = take[0][1] - take[0][2] / 2
            hi_run = take[-1][1] + take[-1][2] / 2
            shift_ = mid_want - (lo_run + hi_run) / 2
            centre_ = cy if horiz else cx
            lim = corner - (hi_run - lo_run) / 2
            shift_ = max(-lim, min(lim, shift_)) if lim > 0 else 0.0
            if abs(shift_) > 1e-6:
                take = [(m, pos_ + shift_, sp_) for m, pos_, sp_ in take]
            depth = 0.0
            for m, _pos, _span in take:
                b = part_box(cache[comps[m]["footprint"]], (0, 0), rot, pose[m][3])
                depth = max(depth, (b[2] - b[0]) if horiz else (b[3] - b[1]))
            base = inner + depth / 2
            inner += depth + clearance          # where the NEXT lane may begin
            sign = 1.0 if edge in ("E", "S") else -1.0
            # A LANE THAT FALLS OFF THE BOARD FLIPS INBOARD. J1 is locked 31.751 mm below centre
            # on a 75 mm board: its south pins' lane lands between its own courtyard and the
            # outline, where there is 2.03 mm for a 2.14 mm part. The pins do not move, so the
            # lane goes to the other side of the package -- which is where the human put every
            # one of that connector's satellites too.
            # ONLY A LOCKED ANCHOR KNOWS WHERE IT IS. A free tile's anchor position is
            # pcblayout's intermediate -- the packer places the tile later, on whichever side
            # of the board it likes -- so flipping its lanes against the outline put all 16 of
            # the MIC29302's satellites on the side its pins are NOT on. For a locked anchor
            # the position is final, and then the lane must clear both the outline and every
            # OTHER locked part: J4 is 8 mm from D6, and a lane straight into it was 10
            # courtyard overlaps.
            if anchor_locked and anchor_at is not None and bounds is not None:
                def lane_ok(sg):
                    lo_ = (anchor_at[0] if horiz else anchor_at[1]) + (cx if horiz else cy)                         + sg * (base - depth / 2)
                    hi_ = (anchor_at[0] if horiz else anchor_at[1]) + (cx if horiz else cy)                         + sg * (base + depth / 2)
                    lo_, hi_ = min(lo_, hi_), max(lo_, hi_)
                    if lo_ < (bounds[0] if horiz else bounds[1]) or                             hi_ > (bounds[2] if horiz else bounds[3]):
                        return False
                    # the lane as a strip over ITS OWN run -- the parts pass 1 actually put on
                    # it -- not +-corner. A fixed +-7 mm strip beside a locked regulator 11 mm
                    # from an M3 hole failed on both sides, the lane gave up, and five of six
                    # satellites were pushed out radially instead of laned.
                    a0 = min(pos_ - sp_ / 2 for _m, pos_, sp_ in take)
                    a1 = max(pos_ + sp_ / 2 for _m, pos_, sp_ in take)
                    if horiz:
                        strip = (lo_, anchor_at[1] + a0, hi_, anchor_at[1] + a1)
                    else:
                        strip = (anchor_at[0] + a0, lo_, anchor_at[0] + a1, hi_)
                    for ob in blocked:
                        if (strip[0] < ob[2] + clearance and strip[2] > ob[0] - clearance
                                and strip[1] < ob[3] + clearance and strip[3] > ob[1] - clearance):
                            return False
                    return True
                if not lane_ok(sign):
                    if lane_ok(-sign):
                        sign = -sign
                    else:
                        # neither side is wholly free: keep the lane, drop only the parts
                        # whose own box hits a foreign locked part (see .tmp/abc.py, C)
                        kept = []
                        for m, pos_, sp_ in take:
                            bx = part_box(cache[comps[m]["footprint"]],
                                          (anchor_at[0] + ((cx + sign * base) if horiz else pos_),
                                           anchor_at[1] + (pos_ if horiz else (cy + sign * base))),
                                          rot, pose[m][3])
                            hit = any(bx[0] < ob[2] + clearance and bx[2] > ob[0] - clearance
                                      and bx[1] < ob[3] + clearance and bx[3] > ob[1] - clearance
                                      for ob in blocked)
                            if not hit:
                                kept.append((m, pos_, sp_))
                        # DEFER BEFORE BREAKING. When the whole lane collided `kept` was empty,
                        # the loop broke out here, and nothing was ever deferred -- the u.FL's
                        # pi-match went to the second pass on paper and to the reset grid in
                        # fact, 39 mm away, two iterations running.
                        if not kept:
                            for m, _pos_, _sp_ in take:
                                deferred.append(m)
                                items[:] = [it for it in items if it[1] != m]
                            break
                        # parts this lane cannot hold go to the back of the emptiest other
                        # edge's queue: laned somewhere rather than seeded beside the anchor
                        # and shoved across the board (can_term's satellites ended a median
                        # 59 mm from R27 that way)
                        dropped = [it for it in take if it not in kept]
                        take = kept
                        if dropped:
                            # to a SECOND PASS, not to another edge's queue: the edge loop may
                            # already be past that edge, and a part appended there was never
                            # laned at all -- it fell through to seed-and-shove and ended 50 mm
                            # away in the top band (gsm_pwr's R12/R13/C26/C44, iteration 3)
                            for m, _pos_, _sp_ in dropped:
                                deferred.append(m)
                                items[:] = [it for it in items if it[1] != m]
            off = (cx if horiz else cy) + sign * base

            # pass 2: place exactly what pass 1 decided belongs on this lane
            placed_here = 0
            for m, at, _span in take:
                pose[m] = (round(off if horiz else at, 3), round(at if horiz else off, 3),
                           rot, pose[m][3])
                placed_here += 1
                moved.add(m)
            idx += placed_here
            lane += 1
    # SECOND PASS for the parts a lane dropped: the emptiest edge, its next free lane outward,
    # bounds and foreign parts respected the same way. Anything still unplaced is left to
    # separate(), which is the right fallback for one or two parts and the wrong one for ten.
    if deferred:
        # emptiest edge FIRST, but only an edge whose first lane is on the board: J2 sits 4.5 mm
        # from the E edge, its emptiest edge was E, every candidate failed bounds, and the whole
        # pi-match fell through to the reset grid (iteration 4)
        def edge_ok(e_):
            if anchor_at is None or bounds is None:
                return True
            h_ = e_ in "WE"
            sg = 1.0 if e_ in ("E", "S") else -1.0
            first = ((anchor_at[0] + cx) if h_ else (anchor_at[1] + cy))                 + sg * ((hw if h_ else hh) + LANE_CLEAR + 1.0)
            lo_, hi_ = (bounds[0], bounds[2]) if h_ else (bounds[1], bounds[3])
            return lo_ <= first <= hi_
        cands = sorted(by_edge, key=lambda e: sum(1 for _w, q in by_edge[e] if q in moved))
        cands = [e for e in cands if edge_ok(e)] or cands
        edge = cands[0]
        horiz = edge in "WE"
        rot = (pose[anchor][2] + (0 if horiz else 90)) % 360
        sign = 1.0 if edge in ("E", "S") else -1.0
        # start beyond every lane already on that edge
        outer = (hw if horiz else hh) + LANE_CLEAR
        for m in moved:
            if (m in [q for _w, q in by_edge[edge]]):
                b = part_box(cache[comps[m]["footprint"]], pose[m][:2], pose[m][2], pose[m][3])
                outer = max(outer, abs((b[2] if sign > 0 else -b[0]) - (cx if horiz else cy)) if horiz
                            else abs((b[3] if sign > 0 else -b[1]) - (cy if horiz else cx)))
        run = None
        for m in deferred:
            if m in moved:
                continue
            b = part_box(cache[comps[m]["footprint"]], (0, 0), rot, pose[m][3])
            depth = (b[2] - b[0]) if horiz else (b[3] - b[1])
            span = (b[3] - b[1]) if horiz else (b[2] - b[0])
            off = (cx if horiz else cy) + sign * (outer + clearance + depth / 2)
            at = (cy if horiz else cx) if run is None else run + span + clearance
            world = (anchor_at[0] + (off if horiz else at), anchor_at[1] + (at if horiz else off)) if anchor_at else None
            if world and bounds and (world[0] - depth / 2 < bounds[0] or world[0] + depth / 2 > bounds[2]
                                     or world[1] - span / 2 < bounds[1] or world[1] + span / 2 > bounds[3]):
                continue
            pose[m] = (round(off if horiz else at, 3), round(at if horiz else off, 3), rot, pose[m][3])
            moved.add(m)
            run = at
    return moved


def separate(pose, anchor, comps, cache, clearance, rounds=6, keep=()):
    """Push overlapping members apart inside a tile (least-penetration axis, satellite moves).

    `keep` holds parts that must not move -- the ones the user locked. The anchor is always held,
    so an immovable member is simply another anchor as far as this pass is concerned.
    """
    keep = set(keep) | {anchor}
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
                # the pass moves `b`; when `b` is held, move `a` the other way instead, and
                # when both are held there is nothing to do but leave it to the gate
                mover, other, sgn = b, a, 1.0
                if b in keep:
                    if a in keep:
                        continue
                    mover, other, sgn = a, b, -1.0
                mb = part_box(cache[comps[mover]["footprint"]], pose[mover][:2],
                              pose[mover][2], pose[mover][3])
                ob = part_box(cache[comps[other]["footprint"]], pose[other][:2],
                              pose[other][2], pose[other][3])
                dx, dy, rot, layer = pose[mover]
                if px <= py:
                    dx += px * sgn if (mb[0] + mb[2]) >= (ob[0] + ob[2]) else -px * sgn
                else:
                    dy += py * sgn if (mb[1] + mb[3]) >= (ob[1] + ob[3]) else -py * sgn
                pose[mover] = (round(dx, 3), round(dy, 3), rot, layer)
                moved = True
        if not moved:
            return


ALIGN_TOL = 3.5   # mm: same-footprint members closer than this to a shared axis are meant to share it


def align_members(pose, anchor, comps, cache, clearance, keep=()):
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

    # A LANED MEMBER IS ALREADY WHERE IT BELONGS. Its lane gave it the rotation and the offset an
    # expert uses; snapping it onto some other member's axis takes it off the lane.
    keep = set(keep)
    order = [anchor] + sorted(m for m in pose if m != anchor)
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            if b in keep:
                continue            # laned: its rotation and offset are the convention's, not ours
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
    # A POLYGON pad has no w/h in the EasyEDA cache (USB-C shell tabs, 4-lobe test points): null, not absent.
    small = [p for p in pads if float(p.get("w_mm") or 1) * float(p.get("h_mm") or 1) < 1.0]
    if len(pads) < 8 or len(small) < 2:
        return False
    pts = [tuple(p["at_mm"]) for p in small]
    return min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1:]) <= FINE_PITCH_MM


COMPACT_STEP = 0.25   # mm per compaction step (half the 0.5 mm grid, so a move can land on it)
COMPACT_ROUNDS = 40


def pull_inside(pose, anchor, comps, cache, clearance, at, bounds):
    """Bring every member of a PINNED tile back inside `bounds` (world x0,y0,x1,y1).

    A tile pinned by a locked part is composed around an origin the human chose, and that origin
    can be at the board edge -- J1 sits 31.751 mm below centre on a 75 mm board. Members composed
    on the outboard side simply left the board. Each offender is moved in by exactly its excess
    and `separate()` then resolves what that piles up, holding the anchor as always.
    """
    moved = 0
    for m in list(pose):
        if m == anchor or comps.get(m, {}).get("lock"):
            continue
        dx, dy, rot, layer = pose[m]
        b = part_box(cache[comps[m]["footprint"]], (at[0] + dx, at[1] + dy), rot, layer)
        ox = min(0.0, b[0] - bounds[0]) + max(0.0, b[2] - bounds[2])
        oy = min(0.0, b[1] - bounds[1]) + max(0.0, b[3] - bounds[3])
        if abs(ox) > 1e-6 or abs(oy) > 1e-6:
            pose[m] = (round(dx - ox, 3), round(dy - oy, 3), rot, layer)
            moved += 1
    if moved:
        # separate() will happily push back out what we just pulled in -- it knows about
        # courtyards and nothing about the board edge. Alternate the two until they agree;
        # one pass left five of J1's satellites 0.255 mm from the outline, under the 0.5 mm
        # copper-to-edge rule, and the gate caught every one of them.
        separate(pose, anchor, comps, cache, clearance)
        for _ in range(6):
            again = 0
            for m in list(pose):
                if m == anchor or comps.get(m, {}).get("lock"):
                    continue
                dx, dy, rot, layer = pose[m]
                b = part_box(cache[comps[m]["footprint"]], (at[0] + dx, at[1] + dy), rot, layer)
                ox = min(0.0, b[0] - bounds[0]) + max(0.0, b[2] - bounds[2])
                oy = min(0.0, b[1] - bounds[1]) + max(0.0, b[3] - bounds[3])
                if abs(ox) > 1e-6 or abs(oy) > 1e-6:
                    pose[m] = (round(dx - ox, 3), round(dy - oy, 3), rot, layer)
                    again += 1
            if not again:
                break
            separate(pose, anchor, comps, cache, clearance, rounds=3)
    return moved


def compact(pose, anchor, comps, cache, clearance, keep=()):
    """Pull every movable member inward until the tile's bounding box stops shrinking.

    The objective is the tile BOX, not the distance to the anchor: shrinking the box is what
    makes the tile packable, and a member already inside the box's span is free to move sideways
    to let a different one in. Each candidate move is accepted only if every courtyard stays
    clear at its pair clearance, so compaction can never create the overlap `separate()` just
    resolved -- it is a legal-to-legal transform.

    `keep` holds members that must not move (the anchor is always kept). Returns the mm2 removed.
    """
    movable = [m for m in pose if m != anchor and m not in keep and not comps.get(m, {}).get("lock")]
    if not movable:
        return 0.0

    def box_of(m, pz):
        return part_box(cache[comps[m]["footprint"]], pz[:2], pz[2], pz[3])

    boxes = {m: box_of(m, pose[m]) for m in pose}

    def extent(bs):
        return (min(b[0] for b in bs.values()), min(b[1] for b in bs.values()),
                max(b[2] for b in bs.values()), max(b[3] for b in bs.values()))

    def area(bs):
        e = extent(bs)
        return (e[2] - e[0]) * (e[3] - e[1])

    def legal(m, bx):
        for o, ob in boxes.items():
            if o == m:
                continue
            pc = pair_clearance(cache[comps[m]["footprint"]], cache[comps[o]["footprint"]], clearance)
            if (bx[0] < ob[2] + pc - 1e-6 and bx[2] > ob[0] - pc + 1e-6
                    and bx[1] < ob[3] + pc - 1e-6 and bx[3] > ob[1] - pc + 1e-6):
                return False
        return True

    before = area(boxes)
    for _ in range(COMPACT_ROUNDS):
        moved = False
        # biggest first: a large member carries the most box with it, and moving it early opens
        # the slot the small ones then fall into
        for m in sorted(movable, key=lambda q: -((boxes[q][2] - boxes[q][0]) * (boxes[q][3] - boxes[q][1]))):
            dx, dy, rot, layer = pose[m]
            best, best_a = None, area(boxes)
            for sx, sy in ((COMPACT_STEP, 0), (-COMPACT_STEP, 0), (0, COMPACT_STEP), (0, -COMPACT_STEP)):
                bx = [boxes[m][0] + sx, boxes[m][1] + sy, boxes[m][2] + sx, boxes[m][3] + sy]
                if not legal(m, bx):
                    continue
                trial = dict(boxes)
                trial[m] = bx
                a = area(trial)
                if a < best_a - 1e-6:
                    best, best_a = (sx, sy, bx), a
            if best:
                sx, sy, bx = best
                pose[m] = (round(dx + sx, 3), round(dy + sy, 3), rot, layer)
                boxes[m] = bx
                moved = True
        if not moved:
            break
    return before - area(boxes)


def pair_clearance(a_entry, b_entry, clearance) -> float:
    return max(clearance, FINE_CORRIDOR) if (is_fine(a_entry) or is_fine(b_entry)) else clearance


HUG_STEP = 0.25    # mm per slide step toward the served pad
HUG_MAX = 12.0     # mm: how far a satellite may be pulled in


def hug_served(pose, serves, comps, cache, clearance, keep=()):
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


FUSE_MAX_FILL = 0.50   # a fused group may claim at most this much of the usable board


def pack_clusters(members, gap):
    """Pack solved clusters into a compact, roughly square body -- free rectangles, all four
    rotations, occupancy rather than bounding boxes. Returns {name: (x, y)} and {name: rot}.

    Same machinery as the board-level packer, and for the same reason: a rotation-0 shelf leaves
    the space beside a tall cluster unusable, which is most of the space a group has.
    """
    area = sum(w * h for w, h in (m.size(0) for m in members))
    side = (area ** 0.5) * 1.6 + gap * len(members)
    side = max(side, max(max(m.size(0)) for m in members) + gap)
    env = side * 3                       # generous: this only bounds the search, not the result
    pos, rot_of, blockers = {}, {}, []
    for m in sorted(members, key=lambda t: -t.size(0)[0] * t.size(0)[1]):
        rects = free_rects(env, env, blockers, gap)
        best = None
        for d in ROTS:
            if any(m.pose[q][3] == BOTTOM for q in m.members) and d:
                continue
            w, h = m.size(d)
            for r in rects:
                if r[2] - r[0] + 1e-6 < w or r[3] - r[1] + 1e-6 < h:
                    continue
                left, top = r[0], r[1]
                # keep the body square: score the bounding box this placement would produce
                ex = max([left + w] + [pos[q][0] + members_size(members, q, rot_of)[0] for q in pos])
                ey = max([top + h] + [pos[q][1] + members_size(members, q, rot_of)[1] for q in pos])
                c = max(ex, ey) * 2 + ex + ey        # square first, then small
                if best is None or c < best[0] - 1e-9:
                    best = (c, d, left, top)
        if best is None:                  # cannot happen with env = 3 x side, but be explicit
            best = (0.0, 0, 0.0, 0.0)
        _c, d, left, top = best
        pos[m.name], rot_of[m.name] = (left, top), d
        b = rot_box(m.box0, d)
        for q in m.occupancy(d, left - b[0], top - b[1]):
            blockers.append(q)
    return pos, rot_of


def members_size(members, name, rot_of):
    m = next(t for t in members if t.name == name)
    return m.size(rot_of[name])


def fuse_groups(tiles, comps, cache, clearance, report, env=None):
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
        placed, rot_of = pack_clusters(members, gap=GROUP_GAP)

        pose, keep = {}, None
        for m in members:
            ox, oy = placed[m.name]
            gd = rot_of[m.name]
            b = rot_box(m.box0, gd)             # the cluster's own box at its chosen rotation
            for mem, (x, y, rot, layer) in m.pose.items():
                px, py = rot_pt(x, y, gd)
                # shift so the cluster's top-left corner lands on its packed slot
                pose[mem] = (px + ox - b[0], py + oy - b[1], (rot + gd) % 360, layer)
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
        # A GROUP THE BOARD CANNOT TAKE IS NOT FUSED. Cohesion is worth having; it is not worth
        # a rigid body that no rotation of the envelope accepts, because the packer then falls
        # back to rows for the WHOLE board and the result is not a placement at all.
        if env and env[0] > 0 and env[1] > 0:
            ew, eh = env
            fits = (w <= ew + 1e-6 and h <= eh + 1e-6) or (h <= ew + 1e-6 and w <= eh + 1e-6)
            share = (w * h) / (ew * eh)
            if not fits or share > FUSE_MAX_FILL:
                report.append(f"group '{g}': NOT fused -- {len(members)} blocks would be one "
                              f"{w:.1f} x {h:.1f} mm body, {share * 100:.0f}% of the usable "
                              f"{ew:.0f} x {eh:.0f} mm board. Left as separate tiles; the packer "
                              f"keeps them together by shared nets instead.")
                continue
        # keep the constituents: if the packer cannot place this body, it splits it back up
        # rather than giving up free-rectangle packing for the whole board
        t.fused_from = list(members)
        t.served = set().union(*(getattr(m, "served", set()) for m in members))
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


def build_tiles(plan, snap, cache, netclasses, report=None, env=None, env_box=None,
                templates=None):
    templates = templates or {}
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
                area += (p.get("w_mm") or 0) * (p.get("h_mm") or 0)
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
        # a FLOORPLANNED anchor is pinned for this run, not a human decision about geometry:
        # the block keeps whatever template it would have had, and the tile is pinned after.
        # Pinning can_term's 0402 anchor turned a row of four small parts into lanes
        # round a resistor, and two of them were dropped and shoved 59 mm.
        is_fp = any(comps[m].get("_floorplanned") for m in members)
        human_locked = any(comps[m].get("lock") and not comps[m].get("_floorplanned") for m in members)
        # A BANK IS A ROW BY DEFINITION. pcbplan_k splits a rail's bulk capacitors into an
        # attached block with no `serves`; three 1210s and an electrolytic are neither "all
        # small" nor "same footprint", so the block fell to the pcblayout template and came out
        # as a ring round one cap -- 17.8 x 21.2 mm for five parts. Side by side it is ~18 x 6.
        is_bank = bool(b.get("attach")) and not any(q.get("serves") for q in b["parts"])
        if (small or same_fp or is_bank) and len(members) >= 2 and not human_locked and not any(m.startswith("J") for m in members):
            t = row_tile(b["name"], anchor, members, comps, cache, clearance, planes)
            if is_fp:
                a_ = comps[anchor]
                t.x, t.y, t.d = a_["at_mm"][0] - t.pose[anchor][0], a_["at_mm"][1] - t.pose[anchor][1], 0
                t.locked = True
        else:
            a = comps[anchor]
            pose = {m: (comps[m]["at_mm"][0] - a["at_mm"][0], comps[m]["at_mm"][1] - a["at_mm"][1],
                        comps[m]["rot"], comps[m]["layer"]) for m in members}
            # A HUMAN ARRANGEMENT OF THE SAME PART BEATS ANY RULE WE HAVE. If this anchor
            # carries a template measured off a fabricated board (refplace_k), start from the
            # slots the human used -- the decoupling column the RP2350 wants on each side, the
            # crystal above the package facing in -- instead of re-deriving an arrangement.
            # Still a STARTING pose: separate/compact/gates all run after it.
            slots = (templates.get(b["name"]) or {}).get("placed") or {}
            n_tpl = 0
            for m, sl in slots.items():
                if m in pose and m != anchor and not comps.get(m, {}).get("lock"):
                    pose[m] = (sl["at_mm"][0], sl["at_mm"][1], sl["rot"], pose[m][3])
                    n_tpl += 1
            if n_tpl and report is not None:
                src = (templates.get(b["name"]) or {}).get("template_from", "?")
                report.append(f"  {b['name']}: {n_tpl} satellite(s) placed from the human "
                              f"layout of {src} on the fabricated board")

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
            trusted |= set(slots)
            stray = [m for m in members if m not in trusted]
            # A LOCK PINS THE TILE, IT DOES NOT FREEZE THE PARTS INSIDE IT. Every pass below
            # holds the anchor and moves only satellites, so a tile whose ONLY locked member is
            # its anchor composes exactly as a free one does -- against an origin that happens
            # to be fixed. Skipping them abandoned J1's and J4's 15 satellites wherever
            # pcblayout left them, and left R28/R29 (no `serves`, nothing places those) out on
            # the reset grid: a 649 x 82 mm tile on a 75 mm board.
            # A lock on a NON-anchor member is a decision about an interior part that these
            # passes would walk, so that tile is still frozen whole.
            # A LOCK IS A STATEMENT ABOUT ONE PART. Freezing the whole tile because one member
            # is locked left everything else in it unplaced -- locking SW1 and SW2 stopped R8 and
            # R20 being placed at all, and the composition came out 139.9 x 214.4 mm on a 75 mm
            # board. Hold the locked members, compose the rest around them.
            frozen = {m for m in members if comps.get(m, {}).get("lock")}
            composable = True
            # (bus members are seeded here and then re-posed by lane_pack below; the seed is
            # only what separate() would see if a lane had nowhere to put them)
            if stray and composable:
                n = seed_unplaced(pose, anchor, stray, comps, cache)
                if report is not None and n:
                    report.append(f"  {b['name']}: seeded {n} member(s) with no `serves` beside "
                                  f"{anchor} (pcblayout does not place those)")
            if composable:
                # LANES FIRST. An expert's ring is lanes along the package edges, not a cloud
                # resolved by pushing outward; doing it in this order means separate() is
                # repairing the few members lanes do not cover instead of defining the geometry.
                srv = {q["id"]: q["serves"] for q in b["parts"] if q.get("serves")}
                foreign = [part_box(cache[comps[q]["footprint"]], comps[q]["at_mm"],
                                    comps[q]["rot"], comps[q]["layer"])
                           for q in comps
                           if comps[q].get("lock") and q not in members
                           and comps[q]["footprint"] in cache]
                for hx, hy, hd in (snap.get("mounting_holes_mm") or []):
                    r_ = hd / 2.0 + SCREW_HEAD_MM
                    foreign.append([hx - r_, hy - r_, hx + r_, hy + r_])
                bus_members = [m for m in members if m != anchor and m not in srv]
                laned = lane_pack(pose, anchor, srv, comps, cache, clearance,
                                  a["at_mm"],
                                  (env_box[0] + EDGE_MARGIN, env_box[1] + EDGE_MARGIN,
                                   env_box[2] - EDGE_MARGIN, env_box[3] - EDGE_MARGIN)
                                  if env_box else None,
                                  foreign, bool(a.get("lock")), bus_members)
                if laned and report is not None:
                    report.append(f"  {b['name']}: {len(laned)} satellite(s) laned along "
                                  f"{anchor}'s package edges")
                separate(pose, anchor, comps, cache, clearance, keep=frozen)
                # THE REMAINING PASSES MUST NOT UNDO THE LANES. align snaps a part onto another
                # part's axis, hug drags it at its pin, compact pulls it toward the tile centre --
                # each of them takes a laned member off the lane that put it where an expert
                # would. They exist for the members lanes do NOT cover, and now only see those.
                align_members(pose, anchor, comps, cache, clearance, keep=laned | frozen)
                hug_served(pose, {k: v for k, v in srv.items()
                                  if k not in laned and k not in frozen},
                           comps, cache, clearance, keep=frozen)
                # ... and then pull back in what separate() pushed out and nothing pulls back.
                gained = compact(pose, anchor, comps, cache, clearance, keep=laned | frozen)
                if report is not None and gained > 1.0:
                    report.append(f"  {b['name']}: compaction recovered {gained:.0f} mm2")
                if locked and env_box:
                    n = pull_inside(pose, anchor, comps, cache, clearance, a["at_mm"],
                                    (env_box[0] + EDGE_MARGIN, env_box[1] + EDGE_MARGIN,
                                     env_box[2] - EDGE_MARGIN, env_box[3] - EDGE_MARGIN))
                    if report is not None and n:
                        report.append(f"  {b['name']}: {n} member(s) pulled back inside the "
                                      f"outline ({anchor} is locked at the board edge)")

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
        t.served = {q["id"] for q in b["parts"] if q.get("serves")}   # never set loose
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
    tiles = fuse_groups(tiles, comps, cache, clearance, report if report is not None else [], env)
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


ALIGN_BONUS = 1.5
CONTACT_W = 0.45      # mm of cost per mm of tile perimeter placed against something solid
ATTACH_W = 12.0       # cost per mm an attached bank sits from the host pad it feeds
EDGE_BAND = 6.0       # mm: a locked part this close to an edge counts as occupying it
EDGE_FULL = 0.45      # a hinted edge more than this occupied by locked parts is re-hinted
EDGE_PACK_W = 25.0    # cost per mm an edge-hinted tile sits away from the edge it was given.
                      # 4.0 lost to the rat's nest every time: a three-part u.FL block's nest cost
                      # is in the hundreds, so 4 x 13.7 mm never moved it. An edge hint is a design
                      # decision; it has to outweigh wirelength, not negotiate with it.
SHIFT_W = 6.0         # cost per mm a spine unit must step sideways to clear an obstacle.
                      # Steep on purpose: the spine is laid along +x with no width bound, so a
                      # unit that walks 14.8 mm round a locked USB-C puts the whole spine past
                      # the board (measured: 0.6 mm over a 73 mm envelope, with zero tile
                      # overlaps -- nothing else could recover it). Going UNDER the obstacle is
                      # already a candidate; this makes the cost say so.
# How much of the rat's-nest objective to keep, tried in order until the board takes the result.
# 1.0 is the placement wirelength alone would choose; 0.0 is pure packing.
QUALITY_SWEEP = (1.0, 0.35, 0.1, 0.0)
# How many blocks may be broken into loose parts before the composition is called impossible.
# Each one is a real loss of block identity, so this is a budget, not a limit to spend.
DISSOLVE_MAX = 8     # cost discount for lining an edge or centre up with a placed tile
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


def step_right(poses, d, blockers, gap, limit=200):
    """Smallest +x shift that clears every blocker, or None if `limit` rounds is not enough."""
    shift = 0.0
    for _ in range(limit):
        need = 0.0
        for t, x, y in poses:
            for bx in t.occupancy(d, x + shift, y):
                for ob in blockers:
                    if (bx[0] < ob[2] + gap - 1e-6 and bx[2] > ob[0] - gap + 1e-6
                            and bx[1] < ob[3] + gap - 1e-6 and bx[3] > ob[1] - gap + 1e-6):
                        need = max(need, ob[2] + gap - bx[0])
        if need <= 1e-6:
            return shift
        shift += max(need, GRID)
    return None


def hpwl_of(tiles, planes):
    """Half-perimeter wirelength over every signal net these tiles carry.

    The same quantity placescore ranks placements by, so choosing a packing with it cannot
    disagree with the gate that judges the result afterwards.
    """
    box = {}
    for t in tiles:
        for net, x, y, _m in t.pins():
            if net in planes:
                continue
            b = box.get(net)
            if b is None:
                box[net] = [x, y, x, y]
            else:
                b[0], b[1] = min(b[0], x), min(b[1], y)
                b[2], b[3] = max(b[2], x), max(b[3], y)
    return sum((b[2] - b[0]) + (b[3] - b[1]) for b in box.values())


def contact_len(box, blockers, env_w, env_h, gap):
    """How much of `box`'s perimeter sits against an obstacle or the board edge.

    Two boxes are in contact when they are `gap` apart on one axis and overlap on the other --
    the same relation the legality test rejects one step closer. The board edge counts: a tile
    against the outline wastes nothing behind it either.
    """
    tol = gap + 1e-3
    total = 0.0
    if box[0] <= tol:
        total += box[3] - box[1]
    if box[2] >= env_w - tol:
        total += box[3] - box[1]
    if box[1] <= tol:
        total += box[2] - box[0]
    if box[3] >= env_h - tol:
        total += box[2] - box[0]
    for ob in blockers:
        oy = min(box[3], ob[3]) - max(box[1], ob[1])
        if oy > 1e-6 and (abs(box[0] - ob[2]) <= tol or abs(ob[0] - box[2]) <= tol):
            total += oy
        ox = min(box[2], ob[2]) - max(box[0], ob[0])
        if ox > 1e-6 and (abs(box[1] - ob[3]) <= tol or abs(ob[1] - box[3]) <= tol):
            total += ox
    return total


def pack_free(shelf_tiles, placed, env_w, env_h, obstacles, planes, nest, grid, gap, quality=1.0):
    """Place every tile at the best corner of the best free rectangle. Returns what it placed.

    `nest(pins, idx)` is the caller's rat's-nest cost so the objective stays identical to the row
    packer's; the only additions are a pull toward the top-left (so the board fills from a corner
    rather than speckling) and the alignment discount that keeps rows and columns forming.

    There is no `rows_top` here on purpose. The row packer needs one because it works downward in
    bands; this one is free to use any gap in the envelope, including one beside the spine, and
    it is kept off the spine by having it in the obstacle set instead.
    """
    put = []
    todo = list(shelf_tiles)
    while todo:
        idx = placed_pins(placed + put)
        # FIRST-FIT-DECREASING, then affinity. Area buckets are 5 % of the envelope, so tiles of
        # comparable size are still ordered by what they share nets with -- the affinity that the
        # row packer used for everything, kept where it costs no feasibility.
        pl_nets = set(idx)
        bucket = max(1.0, 0.05 * env_w * env_h)

        def order(q):
            w, h = q.size(0)
            return (-int(w * h / bucket),
                    -sum(1 for net in q.nets if net in pl_nets and net not in planes),
                    -len(q.members), q.name)
        todo.sort(key=order)
        t = todo.pop(0)
        # EVERYTHING ALREADY ON THE BOARD IS AN OBSTACLE -- the spine included. `obstacles` is
        # built for the row packer, which starts below the spine and so only needs the tiles
        # that dip under it; this searches the whole envelope and was placing through it.
        # And a placed tile blocks its COURTYARDS, not its bounding box: reserving the box
        # walled off every tile's empty corner, 2 193 mm2 of a 5 329 mm2 board.
        blockers = (list(obstacles)
                    + [b for x in placed for b in x.occupancy()]
                    + [b for x in put for b in x.occupancy()])
        rects = free_rects(env_w, env_h, blockers, gap)

        def clear(boxes):
            """Every one of this tile's occupancy boxes clears every obstacle, at `gap`."""
            for bx in boxes:
                for ob in blockers:
                    if (bx[0] < ob[2] + gap - 1e-6 and bx[2] > ob[0] - gap + 1e-6
                            and bx[1] < ob[3] + gap - 1e-6 and bx[3] > ob[1] - gap + 1e-6):
                        return False
            return True

        # CANDIDATE POSITIONS. Free-rectangle corners are where empty space begins; obstacle
        # corners are where an interlocking piece has to start, and a tile that nests into a
        # neighbour's void is never at a free rectangle's corner. Both are only candidates --
        # `clear()` decides.
        corners = set()
        for r in rects:
            corners.add((r[0], r[1]))
            corners.add((r[2], r[1]))
            corners.add((r[0], r[3]))
            corners.add((r[2], r[3]))
        for ob in blockers:
            corners.add((ob[2] + gap, ob[1]))
            corners.add((ob[0], ob[3] + gap))
            corners.add((ob[0], ob[1]))
            corners.add((ob[2] + gap, ob[3] + gap))
        best = None
        for d in ROTS:
            if any(t.pose[m][3] == BOTTOM for m in t.members) and d:
                continue
            tw, th = t.size(d)
            b = rot_box(t.box0, d)
            seen = set()
            for cx, cy in corners:
                for left, top in ((cx, cy), (cx - tw, cy), (cx, cy - th), (cx - tw, cy - th)):
                    # Round the ORIGIN, then derive the corner from it: the tile origin is what
                    # lands on the grid, so checking an independently-rounded corner checks a
                    # pose that is not the one placed (and passed a 73.2 mm board as 73.0).
                    # Then snap back INSIDE -- the rounding moves the box up to half a step, and
                    # at the envelope's own corner that step goes outward. Rejecting it instead
                    # of stepping back left an empty 73 x 73 board unable to take a 24 x 27 tile,
                    # because with no obstacles those four corners are the entire search.
                    x = round((left - b[0]) / grid) * grid
                    y = round((top - b[1]) / grid) * grid
                    if x + b[0] < -1e-6:
                        x += grid
                    if y + b[1] < -1e-6:
                        y += grid
                    if x + b[0] + tw > env_w + 1e-6:
                        x -= grid
                    if y + b[1] + th > env_h + 1e-6:
                        y -= grid
                    left, top = x + b[0], y + b[1]
                    if left < -1e-6 or top < -1e-6 or left + tw > env_w + 1e-6 or top + th > env_h + 1e-6:
                        continue
                    if (left, top) in seen:
                        continue
                    seen.add((left, top))
                    if not clear(t.occupancy(d, x, y)):
                        continue
                    # `quality` weights the rat's nest down when the board will not take the
                    # placement wirelength alone would choose. Packing terms are not scaled:
                    # they are what has to survive when there is no room to be choosy.
                    c = quality * nest(t.pins(d, x, y), idx)
                    c += SHELF_Y_W * top + 0.01 * left          # fill from the top-left corner
                    # ... and reward a snug fit, or the corner pull alone leaves a sliver
                    # beside every tile and the board fragments into unusable strips.
                    c -= CONTACT_W * contact_len([left, top, left + tw, top + th],
                                                 blockers, env_w, env_h, gap)
                    # AN EDGE HINT IS A DESIGN DECISION, NOT A SUGGESTION. The row shelf honoured
                    # `edge`; this packer replaced it on every bounded board and never did, so
                    # the LoRa u.FL landed 17 mm from the edge it was asked for. An antenna
                    # connector in the middle of the board is wrong when it is legal.
                    if t.edge:
                        far = {"W": left, "E": env_w - (left + tw),
                               "N": top, "S": env_h - (top + th)}[t.edge]
                        c += EDGE_PACK_W * max(0.0, far)
                    # an attached bank pays for every mm between its own pins on the host net
                    # and the host pad it feeds
                    tgt = getattr(t, "attach_xy", None)
                    if tgt is not None:
                        mine = [(px, py) for n_, px, py, _m in t.pins(d, x, y) if n_ == t.attach_net]
                        if mine:
                            c += ATTACH_W * min(math.dist(q, tgt) for q in mine)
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
            # say what space there WAS: fragmentation and fullness need different answers
            t.stuck_gaps = sorted(((r[2] - r[0]) * (r[3] - r[1]), r[2] - r[0], r[3] - r[1])
                                  for r in rects)[::-1]
            return None, t          # this tile fits nowhere: the caller reports it
        _c, d, x, y = best
        t.d, t.x, t.y = d, x, y          # already on the grid, and checked there
        put.append(t)
    return put, None


# ---------------------------------------------------------------- the composition
def stage(tiles, args, neighbours, pre_report=None):
    """Lay the tiles OUTSIDE the board: a gallery of blocks, each composed as a rigid group, in
    rows E of the outline. Locked tiles (a human-placed anchor and its satellites) stay where
    they are on the board. A tile with a `neighbours` entry sits at its measured offset from
    the tile it is relative to -- the RP2350 super-block stages as the reference boards show it.

    Nothing here decides where a block goes ON the board; that is the next step, and it is the
    user's to judge from this gallery first.
    """
    report = list(pre_report or [])
    env = getattr(args, "env_box", None) or (0.0, 0.0, 100.0, 100.0)
    x0 = env[2] + 10.0                    # the gallery starts 10 mm E of the outline
    y0 = env[1]
    gap = 4.0
    row_w = max(90.0, (env[2] - env[0]) * 1.3)
    byname = {t.name: t for t in tiles}
    free = [t for t in tiles if not t.locked]
    placed = [t for t in tiles if t.locked]
    # 1. super-blocks: a relative tile follows its base; bases first, in plan order
    rel = {n: q for n, q in (neighbours or {}).items() if not n.startswith("_") and n in byname
           and q.get("rel") in byname and not byname[n].locked}
    bases = []
    for t in free:
        if t.name in rel:
            continue
        bases.append(t)
    # order: the tile with the most dependants first (the MCU), then by size
    dep = {}
    for n, q in rel.items():
        dep[q["rel"]] = dep.get(q["rel"], 0) + 1
    bases.sort(key=lambda t: (-dep.get(t.name, 0), -(t.size()[0] * t.size()[1])))

    def group_box(t):
        """The base tile's box together with its dependants at their offsets (world frame)."""
        boxes = [t.box()]
        for n, q in rel.items():
            if q["rel"] == t.name:
                boxes.append(byname[n].box())
        return [min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes)]

    def put_relatives(t):
        ax, ay, _r, _l = t.pose[t.anchor]
        awx, awy = t.x + rot_pt(ax, ay, t.d)[0], t.y + rot_pt(ax, ay, t.d)[1]
        for n, q in rel.items():
            if q["rel"] != t.name:
                continue
            u = byname[n]
            u.d = int(q.get("rot", 0)) % 360
            tx, ty = awx + float(q["at"][0]), awy + float(q["at"][1])
            ux, uy, _ur, _ul = u.pose[u.anchor]
            px, py = rot_pt(ux, uy, u.d)
            u.x, u.y = round((tx - px) / GRID) * GRID, round((ty - py) / GRID) * GRID
            report.append(f"  {n} staged at ({q['at'][0]:+.1f}, {q['at'][1]:+.1f}) from {t.name}'s anchor "
                          f"({q.get('src', 'measured')})")

    cx, cy, row_h = x0, y0, 0.0
    for t in bases:
        t.d = 0
        # place the base so that its GROUP box's top-left lands at the cursor
        t.x, t.y = 0.0, 0.0
        put_relatives(t)
        gb = group_box(t)
        w, h = gb[2] - gb[0], gb[3] - gb[1]
        if cx > x0 and cx + w > x0 + row_w:
            cx, cy, row_h = x0, cy + row_h + gap, 0.0
        shift_x, shift_y = cx - gb[0], cy - gb[1]
        t.x = round((t.x + shift_x) / GRID) * GRID
        t.y = round((t.y + shift_y) / GRID) * GRID
        put_relatives(t)
        placed.append(t)
        for n, q in rel.items():
            if q["rel"] == t.name:
                placed.append(byname[n])
        cx += w + gap
        row_h = max(row_h, h)
    report.append(f"  staged {len(placed)} tile(s) in a gallery from x = {x0:.1f} mm, rows {row_w:.0f} mm wide")
    return placed, report


def compose(tiles, planes, power_k, args, pre_report=None):
    pre_report = pre_report if pre_report is not None else []
    # AN EDGE HINT AGAINST A FULL EDGE IS RE-HINTED. Written from the netlist before anything
    # was locked, "S" for the SIM socket and the u.FL pointed at the edge the user then gave
    # the 51 mm stack header. Priced at 25/mm the packer still could not put them there --
    # there was nowhere legal -- so they sat 6-14 mm short of an edge that was never free.
    env_box = getattr(args, "env_box", None)
    if env_box and getattr(args, "locked_boxes", None):
        W_, H_ = env_box[2] - env_box[0], env_box[3] - env_box[1]
        run = {"N": 0.0, "S": 0.0, "E": 0.0, "W": 0.0}
        for bx in args.locked_boxes:
            if bx[1] - env_box[1] < EDGE_BAND:
                run["N"] += bx[2] - bx[0]
            if env_box[3] - bx[3] < EDGE_BAND:
                run["S"] += bx[2] - bx[0]
            if bx[0] - env_box[0] < EDGE_BAND:
                run["W"] += bx[3] - bx[1]
            if env_box[2] - bx[2] < EDGE_BAND:
                run["E"] += bx[3] - bx[1]
        frac = {"N": run["N"] / W_, "S": run["S"] / W_, "E": run["E"] / H_, "W": run["W"] / H_}
        for t in tiles:
            if t.edge and not t.locked and frac.get(t.edge, 0.0) > EDGE_FULL:
                best = min(frac, key=frac.get)
                pre_report.append(f"  {t.name}: edge {t.edge} is {frac[t.edge] * 100:.0f}% locked "
                                  f"parts; re-hinted to {best} ({frac[best] * 100:.0f}%)")
                t.edge = best
    spine = [t for t in tiles if not t.locked and (t.kind == "power" or t.edge in ("W", "E"))]
    # A SPINE OF TWO TILES IS NOT A SPINE. The power row along the top edge is a composition
    # for a board whose power path is a chain of blocks and whose top edge is free. On comms the
    # "spine" was buzzer -> gsm_pwr, laid as a 57 mm bar down the side of a board whose top
    # edge is the user's locked USB-C, buttons, LED and regulator. With nothing to lay in flow
    # order, those tiles are better off with the free packer, which prices their edge hints and
    # can put them anywhere the board has room.
    if getattr(args, "pack", "auto") == "free" or (len(spine) < 3 and getattr(args, "env_box", None)):
        if spine:
            report_early = f"  no spine: {len(spine)} power/edge tile(s) go to the free packer instead"
        spine = []
    attached = [t for t in tiles if not t.locked and t.kind == "attach"]
    # ON A BOUNDED BOARD AN ATTACHED BANK IS PACKED, NOT BOLTED ON (see .tmp/abc.py, B).
    if getattr(args, "env_box", None):
        for t in attached:
            t.attach_pin = t.attach
        shelf_extra = attached
        attached = []
    else:
        shelf_extra = []
    # NOT ALSO IN THE SHELF. On a bounded board `attached` was emptied into shelf_extra before
    # this list was built, so every attached bank was in the shelf AND in shelf_extra and
    # todo_free placed it twice ("C3 in mcu_core_bulk_3v3 + mcu_core_bulk_3v3", 2026-09-15);
    # the only way round it was to floorplan every bank by hand.
    shelf = [t for t in tiles if not t.locked and t not in spine and t not in attached
             and t not in shelf_extra and t.edge != "S"]
    south = [t for t in tiles if not t.locked and t.edge == "S"]
    fixed = [t for t in tiles if t.locked]
    report = []
    try:
        report.append(report_early)
    except NameError:
        pass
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
    # Same for the immovable ones: J1 is a 51 mm header whose box is 41 % courtyard, and
    # reserving the whole rectangle walls off a 13 mm band across the bottom of the board.
    fixed_local = [[b[0] - org[0], b[1] - org[1], b[2] - org[0], b[3] - org[1]]
                   for t in fixed for b in t.occupancy()] if pinned else []
    # A MOUNTING HOLE IS NOT A COMPONENT. outlinegen_k draws it as a board_only footprint with
    # no pads, so it is not in snap["components"] and was invisible to every obstacle set here
    # -- two ICs went straight onto two M3 holes. Same keep-out placescore gates on, and it
    # covers the outline's rounded corners too, which a bounding-box envelope cannot describe.
    if pinned:
        for hx, hy, hd in (getattr(args, "holes_mm", None) or []):
            r = hd / 2.0 + SCREW_HEAD_MM
            fixed_local.append([hx - r - org[0], hy - r - org[1],
                                hx + r - org[0], hy + r - org[1]])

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
    spilled_names: set[str] = set()
    for _pass in range(2):
        units = [[t for t in u if t.name not in spilled_names] for u in units]
        units = [u for u in units if u]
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
                # GOING UNDER IS ALSO GOING PAST. A locked connector 14 mm deep at the top of
                # the board costs 28 mm of spine to walk around and nothing to sit below.
                for ob in fixed_local:
                    if ob[2] > cursor - TILE_GAP and ob[0] < cursor + w + TILE_GAP:
                        tops.append(ob[3] + TILE_GAP)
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
                    # what this candidate would cost to make legal, priced like everything
                    # else rather than applied afterwards to whatever won on other grounds
                    cand_shift = step_right(poses, d, fixed_local, TILE_GAP)
                    if cand_shift is None:
                        continue
                    # ... and it has to still be ON THE BOARD afterwards. Without this the spine
                    # walks round a locked connector and off the edge, and the composition is
                    # rejected for a reason no other stage can fix.
                    if pinned and args.env_w > 0 and cursor + w + cand_shift > args.env_w + 1e-6:
                        continue
                    # ... and the same in Y. "Go under the obstacle" is a good candidate when the
                    # obstacle is near the top; offered against a connector locked at the BOTTOM
                    # edge it put a 57 mm tile at y = 172.5 on a board ending at 174, and the
                    # composition was rejected 44.8 mm too tall for one spine unit.
                    if pinned and args.env_h > 0 and top0 + h_all > args.env_h + 1e-6:
                        continue
                    cost += SHIFT_W * cand_shift
                    shape = AREA_W * (cursor + w + cand_shift) * max(spine_h, top0 + h_all)
                    if os.environ.get("PCBCOMPOSE_DEBUG") and _pass:
                        print(f"    cand {unit[0].name[:24]:24} rot{d:4} top {top0:5.1f} nest {cost:7.1f} shape {shape:6.1f} w {w:5.1f} h {h_all:5.1f}")
                    cost += shape
                    if best is None or cost < best[0] - 1e-9:
                        best = (cost, d, w, poses, top0, top0 + h_all, cand_shift)
            if best is None:
                # No rotation and no top offset keeps this unit inside the width. It is not a
                # spine tile on this board; hand it to the shelf, where the free packer has the
                # whole envelope to work with. Done HERE, before the rows are built from `shelf`.
                for t in unit:
                    if t not in shelf:
                        shelf.append(t)
                    spilled_names.add(t.name)
                continue
            cost, d, w, poses, t0, t1, shift = best
            if shift and report is not None and _pass:
                report.append(f"  spine: {unit[0].name} stepped {shift:.1f} mm right to clear a "
                              f"mounting hole or a locked part")
            if best is None:
                sys.exit(f"pcbcompose: no legal pose for spine unit {unit[0].name!r} -- a locked "
                         f"part or mounting hole blocks the whole spine band")
            for t, x, y in poses:
                t.d, t.x, t.y = d, round((x + shift) / GRID) * GRID, round(y / GRID) * GRID
                placed.append(t)
            prev_ext = (t0, t1)
            spine_h = max(spine_h, t1)
            cursor += w + SPINE_GAP + shift
        chain_bottom = max((t.box()[3] for u in units if len(u) == 1 for t in u), default=0.0)
    if spilled_names:
        report.append("  spine: " + ", ".join(sorted(spilled_names))
                      + f" moved to the shelf -- no pose keeps them inside the "
                        f"{args.env_w:.1f} mm usable width")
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
        for t in shelf_extra:
            des, _, pin = t.attach_pin.partition(".")
            hc = t.comps.get(des)
            pad = next((q for q in (hc or {}).get("pads", []) if str(q["n"]) == pin), None)
            t.attach_net = pad["net"] if pad else None
            t.attach_xy = None
            if pad and hc.get("lock"):
                t.attach_xy = (pad["at_mm"][0] - org[0], pad["at_mm"][1] - org[1])
            elif pad:
                host = next((u for u in placed if des in u.members), None)
                if host:
                    t.attach_xy = next(((px, py) for n_, px, py, m in host.pins()
                                        if m == des and n_ == pad["net"]), None)
            if t.attach_xy is None:
                report.append(f"  {t.name}: host pad {t.attach_pin} not placed yet; packed by nets only")
        todo_free = shelf + south + shelf_extra
        got = stuck = None
        released = []             # groups given up, in the order the board forced them
        dissolved = []            # blocks loosened -- bus members set free, served ones kept
        served_all = set()
        for q in tiles:
            served_all |= getattr(q, "served", set())
        best_pack = None          # (hpwl, tiles, note)
        while True:
            fit_here = False
            # COST CONTROL. Sweeping four weights at every rung is affordable while the blocks
            # are whole (20 tiles); once a block is dissolved there are 80 and each pack costs
            # accordingly. Dissolving is already a concession, so try it at full quality only --
            # and if the whole ladder fails at full quality the sweep still gets its turn,
            # because the rungs above are re-run before this one is reached.
            for qw in (QUALITY_SWEEP if not dissolved else (1.0,)):
                cand, stuck = pack_free(todo_free, placed, args.env_w, args.env_h,
                                        obstacles, planes, _nest, GRID, TILE_GAP, qw)
                if os.environ.get("PCBCOMPOSE_DEBUG"):
                    gaps = getattr(stuck, "stuck_gaps", None) if stuck is not None else None
                    print(f"    ladder: quality {qw:g}, released {released or '-'}, loosened "
                          f"{dissolved or '-'}: "
                          + ("FIT" if cand is not None else
                             f"stuck on {stuck.name} {stuck.size()[0]:.1f}x{stuck.size()[1]:.1f}"
                             + (f", largest gap {gaps[0][1]:.1f}x{gaps[0][2]:.1f}" if gaps else "")),
                          file=sys.stderr)
                if cand is None:
                    continue
                fit_here = True
                # the LOCKED tiles carry pins too -- J1 is 40 of them. Scoring without them
                # ranks packings by half the board's connectivity.
                # CONCESSIONS OUTRANK WIRELENGTH (see .tmp/abc.py, A).
                score = (len(released) + len(dissolved), round(1.0 - qw, 3),
                         hpwl_of(placed + cand + fixed, planes))
                note = []
                if qw < 1.0:
                    note.append(f"rat's-nest term at {qw:g} of its weight")
                if released:
                    note.append("group(s) released: " + ", ".join(released))
                if dissolved:
                    note.append("block(s) loosened, served satellites kept: " + ", ".join(dissolved))
                if best_pack is None or score < best_pack[0]:
                    # A pose lives on the Tile, and the next attempt overwrites it. Keep the
                    # coordinates, not just the objects that currently hold them.
                    best_pack = (score, cand, "; ".join(note),
                                 [(t, t.d, t.x, t.y) for t in cand])
                break_early = qw >= 1.0 and not released
                if break_early:
                    break             # full cohesion at full weight: nothing above this rung
            if best_pack is not None and fit_here:
                break                 # a rung fitted; every further rung only concedes more
            # RUN THE LADDER OUT. Weighting wirelength down, releasing a group and breaking a
            # block into loose parts are different kinds of concession, so which is cheaper is a
            # question about this board, not one to settle with an ordering. Each rung strictly
            # shrinks the largest rigid constraint, so this terminates.
            fused = [q for q in todo_free if getattr(q, "fused_from", None)]
            if fused:
                worst = max(fused, key=lambda q: q.size(0)[0] * q.size(0)[1])
                parts = worst.fused_from
                todo_free = [q for q in todo_free if q is not worst] + parts
                released.append(worst.name)
                continue
            # NOTHING RIGID LEFT TO SPLIT INTO BLOCKS, SO SPLIT A BLOCK INTO PARTS. A tile's box
            # is mostly the air inside its satellite ring, and another block's parts belong in
            # that air -- the human's U1 ring holds four parts from other blocks. Each dissolved
            # part is still pulled back beside its own block by the rat's-nest cost, so the block
            # survives as a preference; only the wall goes. This is pcbfloor's silhouette packing,
            # which pcbcompose dropped when it replaced it.
            # only a block that HAS loose members can give any up; a block that is all anchor
            # and served satellites is already as small as its datasheet allows
            loose_in = {q.name: [m for m in q.members if m != q.anchor and m not in served_all]
                        for q in todo_free if len(q.members) > 1}
            solid = [q for q in todo_free if loose_in.get(q.name)]
            if not solid or len(dissolved) >= DISSOLVE_MAX:
                break
            worst = max(solid, key=lambda q: q.size(0)[0] * q.size(0)[1])
            todo_free = [q for q in todo_free if q is not worst] + worst.dissolve(served_all)
            dissolved.append(f"{worst.name} ({len(loose_in[worst.name])} loose)")
        if best_pack is not None:
            got = best_pack[1]
            for t, d, x, y in best_pack[3]:
                t.d, t.x, t.y = d, x, y          # restore the winning arrangement
            if best_pack[2]:
                report.append(f"  the board would not take the placement wirelength alone chose; "
                              f"best of the fallbacks: {best_pack[2]}")
        if got is not None:
            placed.extend(got)
            report.append(f"  free-rectangle packing: {len(got)} tile(s) into the bounded envelope")
            # Emptying these makes the row shelf and the south pass no-ops, so the function still
            # runs on to step 5 and the composition gets translated into the BOARD's frame. An
            # early return skipped that and left every packed tile in composition coordinates.
            shelf, south = [], []
        else:
            gaps = getattr(stuck, "stuck_gaps", []) or []
            detail = (f"largest gap {gaps[0][1]:.1f} x {gaps[0][2]:.1f} mm, "
                      f"{sum(g[0] for g in gaps):.0f} mm2 free in {len(gaps)} piece(s)"
                      if gaps else "no free space at all")
            report.append(f"  free-rectangle packing could not place {stuck.name!r} "
                          f"({stuck.size()[0]:.1f} x {stuck.size()[1]:.1f} mm): {detail}; "
                          f"falling back to rows")
            # whatever was un-fused on the way stays un-fused: those bodies were already
            # measured against this board and rejected
            shelf = [q for q in todo_free if q.edge != "S"]
            south = [q for q in todo_free if q.edge == "S"]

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
    p.add_argument("--floorplan", help="boards/<b>/floorplan.json: block anchors pinned for this "
                                      "run (default: that file next to the plan, if present)")
    p.add_argument("--stage", action="store_true",
                   help="compose every block as a rigid tile and lay them OUTSIDE the outline (a "
                        "gallery E of the board) instead of placing them on it; super-blocks per "
                        "block-templates.json `neighbours`")
    p.add_argument("--templates", action="store_true",
                   help="start blocks from boards/<b>/block-templates.json -- the placement a "
                        "HUMAN gave the same part on a fabricated board (refplace_k). "
                        "EXPERIMENTAL: see the note where it is read.")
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
    a.holes_mm = snap.get("mounting_holes_mm") or []
    # A FLOORPLAN PINS BLOCK ANCHORS FOR THIS RUN ONLY. Written by the model (or the user) as
    # boards/<b>/floorplan.json; the anchors are marked locked in the in-memory snapshot so the
    # whole pinned-tile path -- lanes clamped inside the outline and clear of locked parts, banks
    # attached, no packer involvement -- applies to them. They are emitted in the placement, and
    # nothing is written as a lock on the board.
    a.floorplanned = set()
    fp_path = pathlib.Path(a.floorplan) if getattr(a, "floorplan", None) else \
        pathlib.Path(a.plan).parent / "floorplan.json"
    if fp_path.exists():
        fp = json.loads(fp_path.read_text(encoding="utf-8"))
        by_name = {b["name"]: b for b in plan["blocks"]}
        n_fp = 0
        for bname, spec in (fp.get("blocks") or {}).items():
            b = by_name.get(bname)
            if not b:
                print(f"  floorplan: no block named {bname!r} in the plan; ignored")
                continue
            c = comps.get(b["anchor"])
            if not c:
                continue
            if c.get("lock"):
                print(f"  floorplan: {bname}'s anchor {b['anchor']} is locked on the board; "
                      f"the board wins")
                continue
            c["at_mm"] = [float(spec["at"][0]), float(spec["at"][1])]
            c["rot"] = float(spec.get("rot", c["rot"]))
            # pads move with the part: re-derive them so lane_pack and the pins index agree
            e = cache.get(c["footprint"])
            if e:
                fresh = {str(n): (x, y) for n, x, y in part_pads(e, c["at_mm"], c["rot"], c["layer"])}
                for pd in c["pads"]:
                    if str(pd["n"]) in fresh:
                        pd["at_mm"] = [fresh[str(pd["n"])][0], fresh[str(pd["n"])][1]]
            c["lock"] = True
            c["_floorplanned"] = True
            a.floorplanned.add(b["anchor"])
            n_fp += 1
        if n_fp:
            print(f"  floorplan: {n_fp} block anchor(s) pinned for this run from {fp_path.name}")
            a.locked_boxes = []
            for c in snap["components"]:
                if c.get("lock") and cache.get(c["footprint"]):
                    a.locked_boxes.append(part_box(cache[c["footprint"]], c["at_mm"], c["rot"], c["layer"]))
    if a.locked_boxes:
        print(f"  {len(a.locked_boxes)} locked part(s) treated as obstacles to compose around")
    if a.holes_mm:
        print(f"  {len(a.holes_mm)} mounting hole(s) kept clear by "
              f"hole/2 + {SCREW_HEAD_MM} mm screw head")

    pre_report = []
    # OPT-IN, and measured rather than believed. refplace_k extracts the conventions correctly,
    # but APPLYING them still puts two caps on top of each other whenever the pins they serve are
    # adjacent on a fine-pitch edge: the rule says "outward from your own pin" and 0.4 mm pitch
    # does not leave room for two 0402s side by side. The human's measured columns are ~1 mm
    # apart in y because the pins they serve are spread out, not because the rule spaced them.
    # Until the slots are de-conflicted ALONG the edge this loses to the rule solver -- 10 hard
    # violations against 1 on stratos2-comms -- so it is off unless asked for.
    tpl_p = pathlib.Path(a.plan).parent / "block-templates.json"
    tpl = {}
    if getattr(a, "templates", False) and tpl_p.exists():
        tpl = (json.loads(tpl_p.read_text(encoding="utf-8")) or {}).get("matched") or {}
        n = sum(len((v.get("placed") or {})) for v in tpl.values())
        print(f"  {n} satellite(s) start from a human layout of the same part "
              f"({tpl_p.name})")
    tiles, planes, power_k, twins = build_tiles(plan, snap, cache, nc, pre_report,
                                               (a.env_w, a.env_h) if a.env_w > 0 else None,
                                               getattr(a, "env_box", None), tpl)
    if a.stage:
        nb = {}
        if tpl_p.exists():
            nb = (json.loads(tpl_p.read_text(encoding="utf-8")) or {}).get("neighbours") or {}
        placed, report = stage(tiles, a, nb, pre_report)
        units, width = [[t] for t in placed], 0.0
    else:
        placed, units, width, report = compose(tiles, planes, power_k, a, pre_report)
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
                # not a defect of this run, but not invisible either: J4's satellites sat on
                # the locked LED for a whole day because this pair was skipped in silence
                if any(b[0] < c[2] and b[2] > c[0] and b[1] < c[3] and b[3] > c[1]
                       for b in t.occupancy() for c in u.occupancy()):
                    print(f"  WARNING: locked tiles {t.name} x {u.name} overlap (the user's positions); "
                          f"the overlap pass will move what it can", file=sys.stderr)
                continue
            # Tile BOXES may interleave: the packer places into a tile's void on purpose, so
            # the question is whether any two COURTYARDS touch. Boxes were reporting a defect
            # for exactly the interlocking that lets a full board be placed at all.
            if any(b[0] < c[2] and b[2] > c[0] and b[1] < c[3] and b[3] > c[1]
                   for b in t.occupancy() for c in u.occupancy()):
                bad += 1
                print(f"  OVERLAP {t.name} x {u.name}", file=sys.stderr)
    all_b = [t.box() for t in placed]
    ext = [min(b[0] for b in all_b), min(b[1] for b in all_b), max(b[2] for b in all_b), max(b[3] for b in all_b)]
    print(f"  extent {ext[2]-ext[0]:.1f} x {ext[3]-ext[1]:.1f} mm, tile overlaps {bad}")
    over = [0.0, 0.0]
    if a.stage:
        print("  --stage: blocks laid outside the outline on purpose; the fit test does not apply")
    if a.env_w > 0 and not a.stage:
        # Measure what THIS RUN PLACED. A locked connector sits at the board edge by the human's
        # decision -- outside the margin reserved for our own tiles -- so including it in the fit
        # test reports an overflow that is neither ours nor a defect.
        own = [t.box() for t in placed if not t.locked] or [ext]
        oe = [min(b[0] for b in own), min(b[1] for b in own),
              max(b[2] for b in own), max(b[3] for b in own)]
        over = [max(0.0, (oe[2] - oe[0]) - a.env_w), max(0.0, (oe[3] - oe[1]) - a.env_h)]
        # tolerance is the packer's own grid: a tile origin is rounded to 0.5 mm, so a fit can
        # legitimately come out up to GRID/2 past the envelope and still be the pose that was
        # checked. 0.01 rejected a board that fitted by 0.03 mm.
        if over[0] > GRID / 2 or over[1] > GRID / 2:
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
    # A pinned tile emits placements for every member the human did NOT lock: its origin is the
    # locked anchor's own position and its rotation is 0, so pose-relative coordinates land in
    # the world frame already. The locked part itself is filtered out rather than emitted
    # unchanged -- pcbplace_k skips locked parts by contract, and a no-op move should not be in
    # a plan that is read as a record of what this run decided.
    placements = [pl for t in placed for pl in t.placements()
                  if not (t.locked and comps.get(pl["designator"], {}).get("lock")
                          and not comps[pl["designator"]].get("_floorplanned"))]
    # A DUPLICATE PLACEMENT IS A PLAN DEFECT, AND IT IS REPORTED HERE WITH THE BLOCKS NAMED. Left
    # in, pcbplace_k refuses the whole plan with "exit 1" and the pipeline's harness swallows the
    # reason; the person then has a failed iteration and no idea why.
    seen_des = {}
    for t in placed:
        for m in t.members:
            seen_des.setdefault(m, []).append(t.name)
    dups = {m: names for m, names in seen_des.items() if len(names) > 1}
    if dups:
        sys.exit("pcbcompose: a part is in more than one block, so it would be placed twice: "
                 + "; ".join(f"{m} in {' + '.join(n)}" for m, n in sorted(dups.items()))
                 + " -- fix pcbplan.json (a part belongs to exactly one block)")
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
