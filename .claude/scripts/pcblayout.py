#!/usr/bin/env python3
"""pcblayout.py -- compile a coordinate-free BLOCK plan into a pcbplace plan.

Stage P3+P5 of knowledge/pcb-placement-pipeline.md: anchors and datasheet
template clusters, with no optimiser. This is the step that covers the
highest-value placements (decoupling, bulk, series elements, buffer cells)
and it is deterministic -- the same plan always compiles to the same board.

The plan says WHAT serves WHAT. Every coordinate is derived:

{
  "clearance_mm": 0.6,
  "blocks": [
    {"name": "gnss", "anchor": "U4",
     "parts": [
       {"id": "C_GNSS1", "serves": "U4.7"},
       {"id": "C_BCKP",  "serves": "U4.6"},
       {"id": "C_GNSS2", "serves": "U4.8", "column": 2},
       {"id": "FB2",     "serves": "U4.7", "column": 2},
       {"id": "U12",     "serves": "U4.4"},
       {"id": "C_BUF",   "serves": "U12.5"}
     ]}
  ]
}

How each coordinate is derived, and why:

* FACE. The target pin decides which side of its anchor the part goes on --
  whichever face of the anchor's copper box that pin sits nearest. A part is
  never placed on a face its own net does not reach, which is what keeps an
  RF face clear without anyone declaring a keep-out.

* ROTATION. All four are tried and scored by how far the part's LIVE pad (the
  one on the same net as the target pin) projects toward the anchor. The
  winner puts the live terminal against the IC and the return terminal
  outboard, where its via drops -- the pin -> cap -> plane order the placement
  SOP requires, derived rather than declared. This is the "4-rotation trial"
  from auto-placement-research.md, and it is only sound because the rotation
  transform was MEASURED: see pcbmetrics.py, which fits it and writes
  cache/footprint-transform.json.

* CLEARANCE. Boxes are pcbmetrics.outline_local -- copper UNION the true
  body from the footprint library's Component Shape Layer (layer 48) -- not
  the API bbox -- that includes silkscreen, and silk is not a keep-out. Parts
  are spaced so that copper gaps exceed clearance_mm, which must be at least
  2x the IPC-7351 courtyard excess (0.25 mm per side => 0.5 mm) or the
  placement passes a copper check and still fails a courtyard check. 0.6 mm
  is the default for that reason.

* ORDER. Parts are placed in dependency order, so a part may serve a pin of
  another part in the same block (C_BUF serves U12.5, U12 serves U4.4).

Anchors never move. Only listed parts move, and only what is listed changes.

Usage:
    python .claude/scripts/pcblayout.py plan.json -o place.json
    python .claude/scripts/pcblayout.py plan.json --check     # report only
Then:
    python .claude/scripts/pcbplace.py place.json [--apply]
    python .claude/scripts/placescore.py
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

import pcbmetrics as pm  # noqa: E402  (apply_transform + the fitted convention)

CACHE = CACHE_DIR / "footprint-metrics.json"
TRANSFORM = CACHE_DIR / "footprint-transform.json"
BOTTOM = 2
ROTS = (0, 90, 180, 270)

# Faces, as (axis, sign): the part sits on that side of the anchor, and
# `toward` points from the part back at the anchor.
FACES = {"left": (0, -1), "right": (0, +1), "below": (1, -1), "above": (1, +1)}


def load_transform():
    if not TRANSFORM.exists():
        sys.exit("no fitted transform -- run: pcbmetrics.py probe "
                 "--designator <an unlocked multi-pad part>. Placing rotated "
                 "parts under a guessed convention is silently wrong at 90 "
                 "and 270 degrees.")
    return json.loads(TRANSFORM.read_text(encoding="utf-8"))["fitted"]


def load_cache():
    if not CACHE.exists():
        sys.exit("no footprint cache -- run: pcbmetrics.py measure --all")
    return json.loads(CACHE.read_text(encoding="utf-8"))["footprints"]


def rot_box(local, rot, mirrored):
    """Local copper box -> axis-aligned box in the placed part's frame."""
    pts = []
    for lx, ly in ((local[0], local[1]), (local[0], local[3]),
                   (local[2], local[1]), (local[2], local[3])):
        pts.append(pm.apply_transform((lx, ly), rot, mirrored, CAND))
    return [min(p[0] for p in pts), min(p[1] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts)]


def snap(v, grid, out=0):
    """Quantise to the placement grid. out=+1/-1 rounds outward, not nearest.

    NOTE this board had NO grid to discover: 0 of 180 untouched coordinates
    landed on any of 0.1/0.25/0.5/1.0 mm or 1/5/10/25/50 mil, and their gcd
    was 0, because importChanges dumps parts at arbitrary schematic-mirrored
    positions. So `grid_mm` is a CHOICE recorded in the plan, not a
    measurement -- unlike the schematic side, where the user's own edits had
    established one and it had to be measured (gcd of the live coordinates).
    Re-measure before assuming this stays true of a hand-placed board.
    """
    if not grid:
        return v
    q = v / grid
    if out > 0:
        q = math.ceil(q - 1e-9)
    elif out < 0:
        q = math.floor(q + 1e-9)
    else:
        q = round(q)
    return q * grid


def pad_centroid(entry, pad_nos, rot, mirrored):
    offs = [pad_offset(entry, n, rot, mirrored) for n in pad_nos]
    offs = [o for o in offs if o]
    if not offs:
        return (0.0, 0.0)
    return (sum(o[0] for o in offs) / len(offs),
            sum(o[1] for o in offs) / len(offs))


def pad_offset(entry, pad_no, rot, mirrored):
    for p in entry["pads"]:
        if p["n"] == pad_no:
            return pm.apply_transform(tuple(p["at_mm"]), rot, mirrored, CAND)
    return None


def part_geom(comp, cache):
    entry = cache.get(comp.get("footprint") or "")
    if not entry:
        return None
    return entry


def abs_pad(comp, pad_no):
    for p in comp["pads"]:
        if p["n"] == pad_no:
            return tuple(p["at_mm"]), p["net"]
    return None, None


def copper_box_abs(comp, entry):
    """Anchor's copper box in board coordinates."""
    # body-aware: the XH connector's 7 mm latch overhang and the CR2032
    # holder are invisible to copper-only boxes -- packing on pad_extent
    # walked five connectors onto their neighbours (22 intra-block courtyard
    # overlaps). outline_local = copper UNION the layer-48 body.
    bb = rot_box(pm.outline_local(entry, 0.0), comp["rot"],
                 comp["layer"] == BOTTOM)
    x, y = comp["at_mm"]
    return [x + bb[0], y + bb[1], x + bb[2], y + bb[3]]


def choose_face(pin_xy, anchor_box):
    """Which face of the anchor the pin sits nearest."""
    cx = (anchor_box[0] + anchor_box[2]) / 2
    cy = (anchor_box[1] + anchor_box[3]) / 2
    dx, dy = pin_xy[0] - cx, pin_xy[1] - cy
    halfw = (anchor_box[2] - anchor_box[0]) / 2 or 1
    halfh = (anchor_box[3] - anchor_box[1]) / 2 or 1
    if abs(dx) / halfw >= abs(dy) / halfh:
        return "right" if dx >= 0 else "left"
    return "above" if dy >= 0 else "below"


ANCHOR_W = 8.0     # the anchor net outweighs the part's other nets
RETURN_W = 2.0     # keeping the return terminal outboard outranks sub-0.1 mm
SEARCH_MM = 6.0    # how far along the face a part may slide to balance them

# Holistic terms (zeroed by --no-holistic for A/B measurement).
# The base cost is airline distance, which is blind to two ways a placement
# hurts OTHER routes: standing in a pin's escape path, and making block
# ratsnest edges cross. Both are priced here in mm-equivalents.
CROSS_W = 5.0        # one intra-block ratsnest crossing ~ a 5 mm detour
ESCAPE_W = 3.0       # blocking one anchor pin's escape corridor ~ 3 mm
CORRIDOR_MM = 2.5    # how far a pin's escape corridor reaches past the body
CORRIDOR_HALF_W = 0.4
SWEEP_PASSES = 3     # post-greedy improvement sweeps (fixed point, usually 1)


def _seg_cross(a, b, c, d):
    """Proper crossing of open segments ab, cd (same test as pcbfloor's
    orientation pass; shared endpoints at a pad do not count)."""
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)
    o1, o2 = orient(a, b, c), orient(a, b, d)
    o3, o4 = orient(c, d, a), orient(c, d, b)
    return o1 != o2 and o3 != o4 and 0 not in (o1, o2, o3, o4)


def _boxes_overlap(a, b):
    return (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def solve_block(block, live, cache, clearance, warn, grid=0.5, planes=(),
                movable=frozenset(), done=None, shared_boxes=None):
    """-> [{designator, at, rotation}]  (all coordinates derived)"""
    out = []
    # Collision context is BOARD-wide, not block-wide: seeded by main() with
    # every part this plan will not move, and grown as each block lands.
    # With only own-block boxes, two blocks whose anchors sit adjacent in the
    # schematic dump walked satellites into each other (BT1 x R_EX3,
    # 3.9 mm2) -- a cross-block overlap no per-block solver could see.
    placed_boxes = shared_boxes if shared_boxes is not None else {}
    done = done if done is not None else set()
    anchor_id = block["anchor"]
    if anchor_id not in live:
        warn.append(f"{block['name']}: anchor {anchor_id} is not on the board")
        return out

    # A part with NO `serves` is a BUS MEMBER, not a satellite -- the QSPI
    # flash next to the MCU is in the block because it belongs to the
    # subsystem, not because it exists to serve one pin. It has no served
    # pin to face and no chain to resolve, so it is excluded from the
    # dependency order and left where it is. Until 2026-08-24 this raised
    # KeyError, which is why U6 carried a fake `serves U1.60` that reported
    # 7.59 mm of false excess and would have pulled an 8-pin IC onto one pin
    # of the hub.
    bus = [p for p in block["parts"] if not p.get("serves")]
    if bus:
        warn.append(f"{block['name']}: bus member(s) "
                    f"{[p['id'] for p in bus]} have no 'serves' -- left in "
                    f"place, not solved as satellites")
    # Dependency order: a part may serve a pin of another part in the block.
    parts = [p for p in block["parts"] if p.get("serves")]
    known = {anchor_id} | {p["id"] for p in bus}
    ordered, guard = [], 0
    while parts and guard < 100:
        guard += 1
        for p in list(parts):
            if p["serves"].split(".")[0] in known:
                ordered.append(p)
                known.add(p["id"])
                parts.remove(p)
    if parts:
        warn.append(f"{block['name']}: unreachable parts "
                    f"{[p['id'] for p in parts]} -- 'serves' must chain back "
                    f"to the anchor {anchor_id}")

    # Live state, updated as parts land so later parts see earlier ones.
    state = {d: dict(c) for d, c in live.items()}
    block_ids = {anchor_id}

    # Escape corridors off the block anchor: every non-plane anchor pin owns
    # a strip from its pad outward past the satellite ring. A part standing
    # in the corridor of a net it does NOT carry walls that pin's route in --
    # the failure mode airline distance cannot see (the cap was "close", the
    # route around its body was not).
    corridors = []
    acomp = state.get(anchor_id)
    aentry = part_geom(acomp, cache) if acomp else None
    if aentry and ESCAPE_W > 0:
        abox0 = copper_box_abs(acomp, aentry)
        for p in acomp["pads"]:
            net = p["net"]
            if not net or net in planes:
                continue
            px, py = p["at_mm"]
            ax, sg = FACES[choose_face((px, py), abox0)]
            per = 1 - ax
            rect = [0.0, 0.0, 0.0, 0.0]
            rect[per] = (px, py)[per] - CORRIDOR_HALF_W
            rect[per + 2] = (px, py)[per] + CORRIDOR_HALF_W
            if sg > 0:
                rect[ax] = abox0[ax + 2]
                rect[ax + 2] = abox0[ax + 2] + CORRIDOR_MM
            else:
                rect[ax] = abox0[ax] - CORRIDOR_MM
                rect[ax + 2] = abox0[ax]
            corridors.append((net, rect))

    def member_edges(exclude):
        """Rat's-nest edges the block's placed members currently own: each
        non-plane pad -> its nearest fixed partner. The geometry the router
        will have to realise, so candidate placements are scored against it."""
        eds = []
        for d in sorted(block_ids):
            if d == exclude or d not in state:
                continue
            for p in state[d]["pads"]:
                net = p["net"]
                if not net or net in planes:
                    continue
                pts = [tuple(q["at_mm"]) for d2, c2 in state.items()
                       if d2 != d and (d2 not in movable or d2 in done)
                       for q in c2["pads"] if q["net"] == net]
                if pts:
                    a = tuple(p["at_mm"])
                    eds.append((a, min(pts, key=lambda q: math.dist(a, q))))
        return eds

    def attempt(spec, replace=False):
        """Search the best placement for one part; None if it cannot place.
        replace=True re-solves an already-placed part with everything else
        held fixed (its own box and edges removed first)."""
        pid, target = spec["id"], spec["serves"]
        tdes, tpad = target.split(".", 1)
        if pid not in state:
            warn.append(f"{block['name']}: {pid} is not on the board")
            return None
        comp, tcomp = state[pid], state.get(tdes)
        # THE LOCK CONTRACT: a locked part is a human placement. It stays
        # exactly where it is, but it still participates -- as a collision
        # obstacle and as a rat's-nest member the other satellites arrange
        # around. It is not a warning; it is the collaboration working.
        if comp.get("lock"):
            e_l = part_geom(comp, cache)
            if e_l:
                bb_l = rot_box(pm.outline_local(e_l, 0.0), comp["rot"],
                               comp["layer"] == BOTTOM)
                x_l, y_l = comp["at_mm"]
                placed_boxes[pid] = [x_l + bb_l[0], y_l + bb_l[1],
                                     x_l + bb_l[2], y_l + bb_l[3]]
            done.add(pid)
            block_ids.add(pid)
            return None
        entry, tentry = part_geom(comp, cache), part_geom(tcomp or {}, cache)
        if not entry or not tentry:
            warn.append(f"{block['name']}: {pid} or {tdes} has no measured "
                        f"footprint -- run pcbmetrics.py measure")
            return None
        pin_xy, pin_net = abs_pad(tcomp, tpad)
        if pin_xy is None:
            warn.append(f"{block['name']}: {tdes} has no pad {tpad}")
            return None

        # The LIVE pad is the one sharing the target pin's net.
        live_pads = [p["n"] for p in comp["pads"] if p["net"] == pin_net]
        if not live_pads:
            warn.append(f"{block['name']}: {pid} has no pad on net "
                        f"{pin_net!r} -- it does not serve {target}")
            return None

        saved_box = placed_boxes.pop(pid, None) if replace else None

        # Where every OTHER net this part carries wants it to go. Without
        # this the solver is one-sided: it pulls a part hard against its
        # anchor and silently lengthens everything else the part connects to.
        # Measured on U12 (a PPS buffer): hugging U4's PPS pin shortened PPS
        # by 47% and lengthened PPS_STK_BUF by 45%, because nothing in the
        # model knew its outputs feed connectors 30 mm away.
        partners = {}
        for p in comp["pads"]:
            if not p["net"] or p["net"] in planes:
                continue
            # Only pins that are actually FIXED may pull on this part: parts
            # this plan has yet to place are about to move, so counting them
            # makes the answer depend on the board's current state. It did:
            # the same plan compiled to rot 0 against a board holding the
            # previous run's output and rot 180 against the run before that,
            # oscillating instead of converging. Parts already placed earlier
            # in THIS run are fine -- they are fixed and order is
            # deterministic. (During the sweep every block member is in
            # `done`, which is exactly what makes the sweep holistic.)
            pts = [tuple(q["at_mm"]) for d2, c2 in state.items()
                   if d2 != pid and (d2 not in movable or d2 in done)
                   for q in c2["pads"] if q["net"] == p["net"]]
            if pts:
                partners[p["n"]] = (p["net"], pts)

        own_nets = {p["net"] for p in comp["pads"] if p["net"]}
        fixed_edges = member_edges(pid) if CROSS_W > 0 else []
        # A part serving the anchor DIRECTLY is exempt from the escape
        # penalty: a decoupler's job puts it against the pin row, which
        # unavoidably blocks the neighbouring pins' corridors, and the SOP
        # ranks mounting inductance above escape convenience. Without this
        # exemption the corridor term pushed C_VSYS/C_ADC/C_RTC1/C_GNSS1
        # 1-3 mm off their pins (8/27 -> 12/27 over-threshold). Chained
        # parts (second-tier bulk, buffers) still yield to escapes.
        direct_server = (tdes == anchor_id)

        abox = copper_box_abs(tcomp, tentry)
        face = spec.get("face") or choose_face(pin_xy, abox)
        axis, sign = FACES[face]
        cross, along = axis, 1 - axis

        # All four rotations stay on the table; the cost below picks one
        # jointly with the position, so "live terminal faces the IC" is an
        # OUTCOME of the anchor net being weighted, not a hard-coded rule.
        rot_options = [
            (r, rot_box(pm.outline_local(entry, 0.0), r,
                        comp["layer"] == BOTTOM))
            for r in ROTS]

        # ACROSS the face: start hard against the anchor and push out only as
        # far as something in the way requires.
        #
        # An earlier version reserved a fixed-width COLUMN per face and slid
        # colliding parts along it. That is wrong because a column is
        # vertically sparse: one wide part (U12, 3.8 mm) set the width for the
        # whole face and shoved two bulk caps from 3.8 mm to 6.3 mm off their
        # pins, even though they sat 3 mm away from it and never touched.
        # Columns are an OUTCOME of this packing, not an input to it.
        def settle(at_, bb_):
            box_ = [at_[0] + bb_[0], at_[1] + bb_[1],
                    at_[0] + bb_[2], at_[1] + bb_[3]]
            for _ in range(60):
                hit = None
                for ob in list(placed_boxes.values()) + [abox]:
                    if (box_[0] < ob[2] + clearance
                            and ob[0] < box_[2] + clearance
                            and box_[1] < ob[3] + clearance
                            and ob[1] < box_[3] + clearance):
                        hit = ob
                        break
                if hit is None:
                    return at_, box_
                if sign > 0:
                    shift = (hit[cross + 2] + clearance) - box_[cross]
                else:
                    shift = (hit[cross] - clearance) - box_[cross + 2]
                at_[cross] += shift
                box_[cross] += shift
                box_[cross + 2] += shift
            return at_, box_

        def net_cost(at_, rot_):
            """Weighted rat's-nest this part would contribute here.

            The anchor's net is weighted ANCHOR_W because serving it is the
            reason the part exists; every other net counts once. For a
            decoupler the only other net is the plane, which is skipped, so
            nothing pulls it off its pin. For a buffer or series part with
            real signals on the far side, those nets now pull back -- which
            is the whole point of this term.
            """
            total = 0.0
            for pn, (net, pts) in partners.items():
                off = pad_offset(entry, pn, rot_, comp["layer"] == BOTTOM)
                if off is None:
                    continue
                here = (at_[0] + off[0], at_[1] + off[1])
                if net == pin_net:
                    # The served net pulls toward the SERVED PIN, never the
                    # nearest same-net pad: during the sweep a sibling cap on
                    # the same rail becomes the nearest partner, and under
                    # nearest-pad pull a decoupler drifts off its IC pin
                    # while staying "close" to the cap beside it (C_VSYS
                    # ended 6.25 mm from U1.39 with C_5V as its anchor).
                    total += ANCHOR_W * math.dist(here, pin_xy)
                else:
                    total += min(math.dist(here, q) for q in pts)

            # Return-path orientation. Plane pads have no partner pin to pull
            # on -- they drop straight into the pour through a via -- so they
            # contribute nothing above and the rotation of a decoupler would
            # be left completely unconstrained. It showed: caps started
            # standing on end at rot 90/270 because that shaved a hundredth
            # of a millimetre off the live pad after grid snapping.
            # The SOP's current path is pin -> cap -> plane, so reward the
            # return terminal pointing OUTBOARD, away from the anchor.
            for p in comp["pads"]:
                if p["net"] not in planes:
                    continue
                off = pad_offset(entry, p["n"], rot_, comp["layer"] == BOTTOM)
                if off:
                    total -= RETURN_W * (off[cross] * sign)
            return total

        def holistic_cost(at_, rot_, box_):
            """Crossing + escape terms: what this placement costs OTHERS."""
            extra = 0.0
            if fixed_edges:
                for pn, (net, pts) in partners.items():
                    off = pad_offset(entry, pn, rot_,
                                     comp["layer"] == BOTTOM)
                    if off is None:
                        continue
                    a_ = (at_[0] + off[0], at_[1] + off[1])
                    b_ = min(pts, key=lambda q: math.dist(a_, q))
                    for e1, e2 in fixed_edges:
                        if _seg_cross(a_, b_, e1, e2):
                            extra += CROSS_W
            if ESCAPE_W > 0 and not direct_server:
                for net, rect in corridors:
                    if net in own_nets:
                        continue
                    if _boxes_overlap(box_, rect):
                        extra += ESCAPE_W
            return extra

        # Joint search over the 4 rotations and a window of grid-aligned
        # positions along the face. ALONG the face the pin-aligned position
        # is only the starting guess now, not a constraint.
        step = grid if grid > 0 else 0.25
        span = int(round(SEARCH_MM / step))
        chosen = None
        for rot_c, bb_c in rot_options:
            off_c = pad_centroid(entry, live_pads, rot_c,
                                 comp["layer"] == BOTTOM)
            ideal_along = pin_xy[along] - off_c[along]
            base_cross = ((abox[cross + 2] + clearance - bb_c[cross])
                          if sign > 0
                          else (abox[cross] - clearance - bb_c[cross + 2]))
            for k in range(-span, span + 1):
                trial = [0.0, 0.0]
                trial[along] = snap(ideal_along + k * step, grid)
                trial[cross] = snap(base_cross, grid, out=sign)
                trial, box_c = settle(trial, bb_c)
                # settle() pushes by an exact amount, which lands off-grid;
                # re-snap OUTWARD so the fix never eats into the clearance
                # it just created, then confirm it is still clear.
                trial[cross] = snap(trial[cross], grid, out=sign)
                trial, box_c = settle(trial, bb_c)
                c = net_cost(trial, rot_c) + holistic_cost(trial, rot_c,
                                                           box_c)
                if chosen is None or c < chosen[0] - 1e-9:
                    chosen = (c, list(trial), box_c, rot_c, bb_c)
        if chosen is None:
            if saved_box is not None:
                placed_boxes[pid] = saved_box
            return None
        _cost, at, box, rot, bb = chosen
        live_off = pad_centroid(entry, live_pads, rot,
                                comp["layer"] == BOTTOM)

        placed_boxes[pid] = box
        done.add(pid)
        block_ids.add(pid)
        state[pid]["at_mm"] = [round(at[0], 4), round(at[1], 4)]
        state[pid]["rot"] = rot
        # keep pad coordinates coherent for parts that later serve others
        state[pid]["pads"] = [
            {"n": p["n"], "net": p["net"],
             "at_mm": [at[0] + o[0], at[1] + o[1]]}
            for p in comp["pads"]
            for o in [pad_offset(entry, p["n"], rot,
                                 comp["layer"] == BOTTOM) or (0, 0)]]
        # also block out the anchor itself
        placed_boxes.setdefault(tdes, abox)

        dist = math.dist(
            (at[0] + live_off[0], at[1] + live_off[1]), pin_xy)
        return {"designator": pid,
                "at": [round(at[0], 3), round(at[1], 3)],
                "rotation": rot,
                "_serves": target, "_face": face,
                "_live_pad_mm": round(dist, 3)}

    for spec in ordered:
        g = attempt(spec)
        if g:
            out.append(g)

    # Improvement sweep: re-place each part with every OTHER part held fixed,
    # to a fixed point. The greedy pass is order-biased -- an early part can
    # force a later one into a worse spot with no way to revisit -- and this
    # is the cheap cure: the search is deterministic, so re-running it under
    # complete information either improves the placement or reproduces it.
    swept = 0
    if out and SWEEP_PASSES > 0:
        spec_by = {s["id"]: s for s in ordered}
        for _ in range(SWEEP_PASSES):
            moved = 0
            for g in out:
                g2 = attempt(spec_by[g["designator"]], replace=True)
                if g2 and (g2["at"] != g["at"]
                           or g2["rotation"] != g["rotation"]):
                    g.clear()
                    g.update(g2)
                    moved += 1
            swept += moved
            if not moved:
                break

    # Report what the block's rat's nest actually looks like now.
    eds = member_edges(None)
    block["_crossings"] = sum(
        _seg_cross(a, b, c2, d2)
        for i, (a, b) in enumerate(eds) for (c2, d2) in eds[i + 1:])
    block["_swept"] = swept
    return out


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("plan")
    p.add_argument("-o", "--out")
    p.add_argument("--check", action="store_true",
                   help="report the derived placement, write nothing")
    p.add_argument("--from", dest="src",
                   help="use a saved board snapshot instead of the bridge")
    p.add_argument("--own-block", action="store_true",
                   help="collide only with the block's own parts and LOCKED parts (pre-floorplan mode)")
    p.add_argument("--no-holistic", action="store_true",
                   help="zero the crossing/escape terms and skip the sweep "
                        "(A/B measurement of the holistic upgrade)")
    args = p.parse_args(argv)

    global CAND, CROSS_W, ESCAPE_W, SWEEP_PASSES
    if args.no_holistic:
        CROSS_W = ESCAPE_W = 0.0
        SWEEP_PASSES = 0
    CAND = load_transform()
    cache = load_cache()
    plan = json.loads(pathlib.Path(args.plan).read_text(encoding="utf-8"))

    if args.src:
        snap = json.loads(pathlib.Path(args.src).read_text(encoding="utf-8"))
    else:
        import placescore
        snap = placescore.read_live()
    live = {c["des"]: {"at_mm": c["at_mm"], "rot": c["rot"],
                       "layer": c["layer"], "footprint": c["footprint"],
                       "lock": c.get("lock", False), "pads": c["pads"]}
            for c in snap["components"]}

    # Positions are emitted rounded to 0.001 mm, so solving at EXACTLY the
    # requested clearance lets rounding eat a fraction of a micron and the
    # courtyard check then reports a real (if absurd) violation -- 5 grazing
    # pairs totalling 0.0022 mm2. Solve with a guard band an order of
    # magnitude above the rounding quantum; it costs 5 um of spacing.
    ROUND_GUARD = 0.005
    clearance = plan.get("clearance_mm", 0.6) + ROUND_GUARD
    if clearance < 0.5:
        print(f"WARNING: clearance_mm={clearance} is below 2x the IPC-7351 "
              f"courtyard excess (0.5 mm). Copper will clear and courtyards "
              f"will not.", file=sys.stderr)

    import placescore as ps
    nets = ps.collect_nets(snap)
    planes = ps.classify_planes(nets, plan.get("plane_nets", []), True)
    grid = plan.get("grid_mm", 0.5)
    print(f"grid {grid} mm | clearance {plan.get('clearance_mm', 0.6)} mm | "
          f"{len(planes)} plane net(s) ignored when balancing\n")

    movable = {p["id"] for b in plan["blocks"] for p in b["parts"]}
    done = set()
    shared = {}
    for des, c in live.items():
        if des in movable:
            continue
        # --own-block: before a floorplan the other blocks' anchors sit wherever the seed left
        # them, and settling against them walked a bus cap 49 mm from the FET pin it serves
        # (n600). Only LOCKED parts are obstacles then; pcbfloor keeps the blocks apart after.
        if args.own_block and not c.get("lock"):
            continue
        e = cache.get(c.get("footprint") or "")
        if not e:
            continue
        bb = rot_box(pm.outline_local(e, 0.0), c["rot"],
                     c["layer"] == BOTTOM)
        x, y = c["at_mm"]
        shared[des] = [x + bb[0], y + bb[1], x + bb[2], y + bb[3]]
    warn, placements = [], []
    for block in plan["blocks"]:
        # --own-block: each block is solved in ISOLATION -- the members other blocks landed at
        # their stale anchors are not obstacles either (they walked C10 58 mm from D4 on n600)
        got = solve_block(block, live, cache, clearance, warn, grid, planes,
                          movable, done, dict(shared) if args.own_block else shared)
        print(f"{block['name']}  anchor {block['anchor']}  "
              f"{len(got)} part(s)")
        for g in got:
            print(f"   {g['designator']:9} -> ({g['at'][0]:9.3f},"
                  f"{g['at'][1]:9.3f}) rot {g['rotation']:3}  "
                  f"{g['_face']:5}  serves {g['_serves']:8} "
                  f"live pad {g['_live_pad_mm']:5.2f} mm")
        if got:
            print(f"   [ratsnest: {block.get('_crossings', 0)} crossing(s), "
                  f"sweep moved {block.get('_swept', 0)}]")
        placements += got

    for w in warn:
        print(f"WARN {w}", file=sys.stderr)
    if not placements:
        sys.exit("nothing to place")

    out = {"name": plan.get("name", pathlib.Path(args.plan).stem),
           "_generated_by": "pcblayout.py",
           "_clearance_mm": clearance,
           "placements": [{k: v for k, v in g.items()
                           if not k.startswith("_")} for g in placements]}
    if args.check:
        print("\n--check: nothing written")
        return 1 if warn else 0
    dest = pathlib.Path(args.out or (pathlib.Path(args.plan).stem + ".place.json"))
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\n-> {dest}   (review, then: pcbplace.py {dest} --apply)")
    return 1 if warn else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
