#!/usr/bin/env python3
"""anchorplace_k.py -- step 3a of the reference-first placement: the blocks whose anchor the USER
fixed get their satellites composed around that anchor, from the human reference first; a block
pinned with --at is treated the same way; neighbour super-blocks follow their base rigidly.

    python anchorplace_k.py --board stratos2-comms-kicad                 # lab copy; every block with a locked anchor
    python anchorplace_k.py --board stratos2-comms-kicad --at mcu_core=140.5,133.5,0 --neighbours
    python anchorplace_k.py --board stratos2-comms-kicad ... --apply     # the board itself

Where each satellite goes, in this order of evidence:
  1. the HUMAN's slot for it in block-templates.json `matched` (a slot whose `from_ref` is a part
     of the fabricated board, not `rule@...`), in the anchor's frame; a slot with `rel` is in
     another anchor's frame (the USB series pair sits at the MCU's USB pins, as the human had it);
  2. else the human's STANDOFF applied to the pin it serves: outward on that pad's own edge of the
     anchor (the edge measured from the pad cloud -- a header's two rows are two edges), the part's
     long axis along the normal, the courtyard kept inside the outline margin;
  3. else a free human slot of the same footprint, else beside the last sibling on the same lane.
Then every part is LEGALISED where it lands: slid along its edge, then outward, then to the
opposite edge, until its courtyard clears every locked part, every part placed this run, every
other part inside the outline, the mounting-hole keep-outs and the outline margin. What still
overlaps is left for the standard overlap pass (overlapfix_k), which runs after the write.

A block named in `neighbours` (block-templates.json) whose base is placed this run moves as ONE
rigid group -- its members translate together so its anchor lands at the measured offset; the
group's internal geometry is whatever the gallery gave it (stageblocks_k).

Outputs: the plan in .tmp/<b>-anchor.place.json, a render of the board and a crop per block in
.tmp/anchor/, placereview for the board, notes on the live hub.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("AGENT_CACHE_DIR", str(HERE / "cache-kicad"))
import pcbcompose as pc  # noqa: E402  -- part_box / part_pads on the footprint cache
import ringdesign_k as rg  # noqa: E402  -- datasheet ring distances for a fine-pitch anchor
import refplace_k as rp  # noqa: E402  -- the template learner's own frame map
import kicadlib  # noqa: E402
import livehub  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

GAP = 0.0            # mm between courtyards after legalising: touching courtyards pass KiCad DRC, and -- F.CrtYd already carries the part's clearance;
                     # the human's USB slots leave 3.72 mm between the CC resistors for a 3.62 mm array
EDGE_MARGIN = 1.0    # mm inside the outline (the composer's own)
HOLE_CLEAR = 1.4     # mm beyond a mounting hole's radius (screw head)
STANDOFF = 2.5       # mm pad-centre to pad-centre, the human's median (refplace_k standoff_of)
STEP = 0.1           # mm: the human's USB slot is legal 0.1 mm from where it was measured; a 0.25 step missed it
ALONG = 6.0          # mm slid along the edge before trying outward
OUT = 3.0            # mm outward before flipping to the other edge
GRID = 0.01          # mm: a header's pins sit on 0.01 (146.39); a 0.05 snap took a pin-aligned part 0.01 off its pin and the row's pitch off 2.54


def pin_functions(board: str, des: str) -> dict:
    """{pin number: pin NAME} for one part, read from the sheet's own symbol definition.

    The datasheet rules are written about FUNCTIONS (DVDD, VREG_VIN, ADC_AVDD) and a net name
    says nothing about the function of the pin it lands on -- `a-pin-role-is-not-its-net`.
    """
    import kicaddoc as kd
    src = board[5:] if board.startswith("_lab-") else board
    sch = kicadlib.board_dir(board) / f"{board}.kicad_sch"
    if not sch.exists():
        sch = kicadlib.board_dir(src) / f"{src}.kicad_sch"
    if not sch.exists():
        return {}
    doc = kd.load(sch)
    lib = kd.first(doc, "lib_symbols")
    if lib is None:
        return {}
    want = None
    for n in doc:
        if isinstance(n, list) and n and n[0] == "symbol" and kd.prop(n, "Reference") == des:
            li = kd.first(n, "lib_id")
            want = str(li[1]).split(":")[-1] if li is not None else None
            break
    out: dict[str, str] = {}

    def walk(n, cur=None):
        if not isinstance(n, list) or not n:
            return
        if n[0] == "symbol" and len(n) > 1 and isinstance(n[1], str):
            cur = n[1]
        if n[0] == "pin":
            nm, nu = kd.first(n, "name"), kd.first(n, "number")
            if nm is not None and nu is not None and cur and (want is None or cur.startswith(want)):
                out.setdefault(str(nu[1]), str(nm[1]))
        for c in n:
            if isinstance(c, list):
                walk(c, cur)
    walk(lib)
    return out


def overlap(a, b, gap=0.0):
    return a[0] < b[2] + gap and a[2] > b[0] - gap and a[1] < b[3] + gap and a[3] > b[1] - gap


def sh(args, cwd=ROOT):
    r = subprocess.run([sys.executable] + [str(a) for a in args], capture_output=True, text=True,
                       cwd=str(cwd), encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def refresh(board):
    sh([HERE / "kicadrun.py", "--board", board, "kicadboard.py", "--board", board])


def load(board):
    bd = kicadlib.board_dir(board)
    refresh(board)
    snap = json.loads((bd / f"{board}.snapshot.json").read_text(encoding="utf-8"))
    cache = json.loads(pc.CACHE.read_text(encoding="utf-8"))["footprints"]
    src = board[5:] if board.startswith("_lab-") else board
    sbd = kicadlib.board_dir(src)
    plan = json.loads((sbd / "pcbplan.json").read_text(encoding="utf-8"))
    tp = sbd / "block-templates.json"
    templates = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {}
    return snap, cache, plan, templates, src


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--blocks", help="comma list of block names (default: every block whose anchor is locked, plus --at blocks)")
    ap.add_argument("--at", action="append", default=[], metavar="BLOCK=x,y,rot",
                    help="pin an UNLOCKED anchor at this pose for the run (a proposal, never a board lock)")
    ap.add_argument("--neighbours", action="store_true", help="move `neighbours` blocks of the placed bases rigidly to their offsets")
    ap.add_argument("--apply", action="store_true", help="work on the board itself, not the lab copy")
    ap.add_argument("--no-overlapfix", action="store_true")
    ap.add_argument("--master", help="schematic group name: this run's blocks are ONE master block; the fan-out "
                                     "corridor and the exit channels are reserved round its fine-pitch anchor")
    a = ap.parse_args()
    src = a.board
    board = src if a.apply else f"_lab-{src}"
    if not a.apply and not (kicadlib.board_dir(board) / f"{board}.kicad_pcb").exists():
        sys.exit(f"no lab copy boards/{board}: run stageblocks_k first (the gallery is the starting state)")
    snap, cache, plan, templates, _src = load(board)
    comps = {c["des"]: c for c in snap["components"] if cache.get(c["footprint"])}
    blocks = {b["name"]: b for b in plan["blocks"]}
    matched = templates.get("matched") or {}
    neighbours = {k: v for k, v in (templates.get("neighbours") or {}).items() if not k.startswith("_")}

    nc_p0 = kicadlib.board_dir(src) / "netclasses.json"
    _nc0 = json.loads(nc_p0.read_text(encoding="utf-8")) if nc_p0.exists() else {}
    clr_pad = float((_nc0.get("clearance") or {}).get("track_track_mil", 6.0)) * 0.0254
    segs = snap.get("outline_segments_mm") or []
    xs = [v for s in segs for v in (s[0], s[2])]; ys = [v for s in segs for v in (s[1], s[3])]
    outline = (min(xs), min(ys), max(xs), max(ys))
    ob = (outline[0] + EDGE_MARGIN, outline[1] + EDGE_MARGIN, outline[2] - EDGE_MARGIN, outline[3] - EDGE_MARGIN)
    holes = [(hx, hy, hd / 2 + HOLE_CLEAR) for hx, hy, hd in (snap.get("mounting_holes_mm") or [])]

    pos = {d: [c["at_mm"][0], c["at_mm"][1], float(c["rot"])] for d, c in comps.items()}

    def box(d, at=None, rot=None):
        c = comps[d]
        x, y, r = pos[d]
        if at is not None:
            x, y = at
        if rot is not None:
            r = rot
        return pc.part_box(cache[c["footprint"]], (x, y), r, c["layer"])

    def pads(d):
        c = comps[d]
        return list(pc.part_pads(cache[c["footprint"]], pos[d][:2], pos[d][2], c["layer"]))

    def inside(bx):
        return bx[0] >= outline[0] and bx[1] >= outline[1] and bx[2] <= outline[2] and bx[3] <= outline[3]

    # ---- which blocks, and their anchor poses
    pinned = {}
    for s in a.at:
        name, _, v = s.partition("=")
        x, y, r = (float(t) for t in v.split(","))
        if name not in blocks:
            sys.exit(f"--at {name}: no such block")
        pinned[name] = (x, y, r % 360)
    targets = [n for n in (a.blocks.split(",") if a.blocks else []) if n]
    if not targets:
        targets = [n for n, b in blocks.items() if comps.get(b["anchor"], {}).get("lock")] + [n for n in pinned if n not in targets]
    for n in pinned:
        if n not in targets:
            targets.append(n)
    for n in targets:
        if n not in blocks:
            sys.exit(f"block {n}: not in pcbplan.json")
        an = blocks[n]["anchor"]
        if an not in comps:
            sys.exit(f"block {n}: anchor {an} not on the board")
        if not comps[an].get("lock") and n not in pinned and not matched.get(n, {}).get("anchor_slot"):
            sys.exit(f"block {n}: anchor {an} is not locked; pin it with --at {n}=x,y,rot (or give it an anchor_slot)")
    # a block that composes INSIDE another (anchor_slot) comes after the block it is relative to
    targets.sort(key=lambda n: 1 if (matched.get(n, {}).get("anchor_slot") and n not in pinned
                                     and not comps[blocks[n]["anchor"]].get("lock")) else 0)
    livehub.note(board, f"anchored placement: {', '.join(targets)} composed round their fixed anchors", stage="anchor", refresh=False)

    moved = {}          # des -> (x, y, rot)
    log = []

    def set_pose(d, x, y, r):
        pos[d] = [round(x / GRID) * GRID, round(y / GRID) * GRID, r % 360]
        moved[d] = tuple(pos[d])

    for n, (x, y, r) in pinned.items():
        set_pose(blocks[n]["anchor"], x, y, r)
        log.append(f"  {n}: anchor {blocks[n]['anchor']} pinned at ({x:.2f}, {y:.2f}) rot {r:.0f} (a proposal; not a lock)")

    # ---- obstacles: everything inside the outline that is not being re-placed this run
    replaced = set()
    for n in targets:
        replaced |= {q["id"] for q in blocks[n]["parts"]}
    rel_blocks = {}
    if a.neighbours:
        for n, q in neighbours.items():
            if q.get("rel") in targets and n in blocks and blocks[n]["anchor"] in comps \
                    and not any(comps[m].get("lock") for m in [blocks[n]["anchor"]] + [p["id"] for p in blocks[n]["parts"]] if m in comps):
                rel_blocks[n] = q
                replaced |= {blocks[n]["anchor"]} | {p["id"] for p in blocks[n]["parts"]}
    fixed_boxes = {}
    for d in comps:
        if d in replaced:
            continue
        bx = box(d)
        if comps[d].get("lock") or inside(bx) or overlap(bx, outline):
            fixed_boxes[d] = bx
    placed_boxes = {}
    for n in targets:
        an_ = blocks[n]["anchor"]
        # AN UNPLACED ANCHOR'S CURRENT POSE IS NOT A DECISION. Seeding every target anchor at
        # wherever the last run left it made those stale boxes obstacles: the regulator's input cap
        # could not reach VREG_VIN because the inductor's PREVIOUS position sat in the way, and the
        # inductor then moved anyway. Only a locked or pinned anchor is real at this point.
        if comps[an_].get("lock") or n in pinned:
            placed_boxes[an_] = box(an_)

    def legal(d, bx, ignore=(), need_inside=True):
        if need_inside and not (bx[0] >= ob[0] and bx[1] >= ob[1] and bx[2] <= ob[2] and bx[3] <= ob[3]):
            return False
        for hx, hy, r in holes:
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                return False
        for o, obx in fixed_boxes.items():
            if o != d and o not in ignore and overlap(bx, obx, GAP):
                return False
        for o, obx in placed_boxes.items():
            if o != d and o not in ignore and overlap(bx, obx, GAP):
                return False
        return True

    def slot_world(anchor_des, slot):
        ax, ay, ar = pos[anchor_des]
        dx, dy = rp.rot_pt(slot["at_mm"][0], slot["at_mm"][1], -ar)
        return ax + dx, ay + dy, (ar + float(slot.get("rot", 0))) % 360

    def edge_of(anchor_des, pin):
        """(normal, tangent, pad xy) for the anchor's pad `pin`, the edge measured from the pad cloud."""
        pp = {str(n): (x, y) for n, x, y in pads(anchor_des)}
        if pin not in pp:
            return None
        xs_ = [p[0] for p in pp.values()]; ys_ = [p[1] for p in pp.values()]
        cx, cy = (min(xs_) + max(xs_)) / 2, (min(ys_) + max(ys_)) / 2
        hw = (max(xs_) - min(xs_)) / 2 or 1e-6; hh = (max(ys_) - min(ys_)) / 2 or 1e-6
        px, py = pp[pin]
        if abs((px - cx) / hw) >= abs((py - cy) / hh):
            nrm = (1.0 if px >= cx else -1.0, 0.0)
        else:
            nrm = (0.0, 1.0 if py >= cy else -1.0)
        return nrm, (-nrm[1], nrm[0]), (px, py)

    def long_half(d):
        e = cache[comps[d]["footprint"]]
        pw = [p["at_mm"] for p in e["pads"]]
        if not pw:
            return 0.5
        return max(max(x for x, _ in pw) - min(x for x, _ in pw), max(y for _, y in pw) - min(y for _, y in pw)) / 2

    def side_normal(base_des, x, y):
        """Which side of `base_des` the point is on, by the dominant normalised axis."""
        abx = box(base_des)
        acx, acy = (abx[0] + abx[2]) / 2, (abx[1] + abx[3]) / 2
        hw, hh = (abx[2] - abx[0]) / 2 or 1e-6, (abx[3] - abx[1]) / 2 or 1e-6
        if abs((x - acx) / hw) >= abs((y - acy) / hh):
            return (1.0 if x >= acx else -1.0, 0.0)
        return (0.0, 1.0 if y >= acy else -1.0)

    def in_margin(bx, anchor_des=None, need_inside=True):
        """Inside the outline margin, off the holes, and off the anchor's own courtyard."""
        if need_inside and not (bx[0] >= ob[0] and bx[1] >= ob[1] and bx[2] <= ob[2] and bx[3] <= ob[3]):
            return False
        for hx, hy, r in holes:
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                return False
        if anchor_des and overlap(bx, box(anchor_des), GAP):
            return False
        return True

    def standoff_pose(anchor_des, pin, d, standoff=None):
        """Outward on the pad's own edge at the human standoff; when the outline margin is in the
        way the standoff SHRINKS toward the pad (never under 1.2 mm), then the part turns its
        long axis along the edge -- the header's south row keeps its parts on the south side, as
        the human had them, instead of sending them across the connector."""
        e = edge_of(anchor_des, pin)
        if not e:
            return None
        (nx, ny), _t, (px, py) = e
        half = long_half(d)
        ni = inside(box(anchor_des))
        so = STANDOFF if standoff is None else standoff
        for rot, h in ((0.0 if nx else 90.0, half), (90.0 if nx else 0.0, 0.5)):
            dist = so + h
            while dist >= 1.2 + h:
                x, y = px + nx * dist, py + ny * dist
                if in_margin(box(d, (x, y), rot), anchor_des, ni):
                    return x, y, rot, (nx, ny)
                dist -= STEP
        dist = so + half
        return px + nx * dist, py + ny * dist, (0.0 if nx else 90.0), (nx, ny)

    def legalise(d, x, y, r, nrm, ignore=(), need_inside=True):
        """Nearest legal pose to (x, y): along the edge first, then outward, then the other side."""
        tx, ty = (-nrm[1], nrm[0]) if nrm else (1.0, 0.0)
        nx, ny = nrm if nrm else (0.0, 1.0)
        best = None
        for out in [i * STEP for i in range(0, int(OUT / STEP) + 1)]:
            for k in range(0, int(ALONG / STEP) + 1):
                for sgn in ((1,) if k == 0 else (1, -1)):
                    al = sgn * k * STEP
                    cost = abs(al) + 2.0 * out
                    if best is not None and cost >= best[0]:
                        continue
                    cx, cy = x + tx * al + nx * out, y + ty * al + ny * out
                    if legal(d, box(d, (cx, cy), r), ignore, need_inside):
                        best = (cost, cx, cy, r)
        if best is not None:
            return best[1], best[2], best[3], "slid" if best[0] > 1e-9 else ""
        return None

    # ---- master block: the fine-pitch anchor's fan-out corridor and its exit channels
    fine_an, corridor, chan, chan_pins, stub = None, None, {}, {}, 0.0
    tip, pre_push = {}, {}
    ring_rules = (templates.get("rules") or {}).get("ring") or {}
    use_ring = bool(ring_rules.get("by_function"))
    ring_poses, ring_shadow, pin_fn = {}, {}, {}
    EXCESS = 0.25            # F.CrtYd beyond the copper (IPC-7351B nominal)

    def side_gap(bx_):
        """(side, copper gap from the fine anchor's pad tip) of a box, in the anchor's frame."""
        ax_, ay_, ar_ = pos[fine_an]
        lb = pc.rot_box([bx_[0] - ax_, bx_[1] - ay_, bx_[2] - ax_, bx_[3] - ay_], -ar_)
        lcx, lcy = (lb[0] + lb[2]) / 2, (lb[1] + lb[3]) / 2
        if abs(lcx) >= abs(lcy):
            sd_ = "E" if lcx > 0 else "W"
            return sd_, (lb[0] + EXCESS - tip.get("E", 0)) if sd_ == "E" else (-(lb[2] - EXCESS) - tip.get("W", 0))
        sd_ = "S" if lcy > 0 else "N"
        return sd_, (lb[1] + EXCESS - tip.get("S", 0)) if sd_ == "S" else (-(lb[3] - EXCESS) - tip.get("N", 0))

    stack_shift = {}         # des -> extra outward mm: a column re-pitched for our footprint sizes

    def out_vec(sd_):
        nl = {"E": (1.0, 0.0), "W": (-1.0, 0.0), "S": (0.0, 1.0), "N": (0.0, -1.0)}[sd_]
        return pc.rot_pt(nl[0], nl[1], pos[fine_an][2])

    def shifted(base_, sl_, d_):
        """slot_world, plus the side's pre-push and the column re-stack when the slot is round
        the fine anchor."""
        x_, y_, r_ = slot_world(base_, sl_)
        if base_ == fine_an and pre_push:
            sd_, _g = side_gap(box(d_, (x_, y_), r_))
            dl = pre_push.get(sd_, (0.0,))[0] + stack_shift.get(d_, 0.0)
            if dl > 0:
                nwx, nwy = out_vec(sd_)
                x_, y_ = x_ + nwx * dl, y_ + nwy * dl
        return x_, y_, r_

    def restack(slot_list):
        """slot_list: (des, world box after the pre-push, side). Parts on one side whose extents
        along the edge overlap are a COLUMN; walking outward from the chip, each one's inner edge
        is at least the previous one's outer edge (+GAP) -- the reference's order at our pitch."""
        ax_, ay_, ar_ = pos[fine_an]
        per = {}
        for d_, bx_, sd_ in slot_list:
            lb = pc.rot_box([bx_[0] - ax_, bx_[1] - ay_, bx_[2] - ax_, bx_[3] - ay_], -ar_)
            if sd_ in ("E", "W"):
                inner, outer = (lb[0], lb[2]) if sd_ == "E" else (-lb[2], -lb[0])
                t0, t1 = lb[1], lb[3]
            else:
                inner, outer = (lb[1], lb[3]) if sd_ == "S" else (-lb[3], -lb[1])
                t0, t1 = lb[0], lb[2]
            per.setdefault(sd_, []).append([d_, inner, outer, t0, t1])
        for sd_, L_ in per.items():
            L_.sort(key=lambda e: e[1])
            placed_ = []
            for e in L_:
                # a column member overlaps the one below by more than a sliver: a part 0.06 mm into
                # a neighbour's lane slides along the edge instead of stacking above it
                need = max((q[2] + GAP for q in placed_ if min(q[4], e[4]) - max(q[3], e[3]) > 0.3), default=None)
                if need is not None and e[1] < need:
                    dl = need - e[1]
                    stack_shift[e[0]] = round(stack_shift.get(e[0], 0.0) + dl, 3)
                    e[1] += dl; e[2] += dl
                placed_.append(e)
    if a.master:
        for n in targets:
            if pc.is_fine(cache[comps[blocks[n]["anchor"]]["footprint"]]):
                fine_an = blocks[n]["anchor"]
                break
        if fine_an is None:
            log.append(f"  master {a.master}: no fine-pitch anchor among {', '.join(targets)}; no corridor or channels")
    if fine_an:
        try:
            import fanout_k
            stub = float(fanout_k.TURN_LEN_ALT) + float(fanout_k.TIP_EXTRA)
        except Exception:
            stub = 2.35
        nc_p = kicadlib.board_dir(src) / "netclasses.json"
        nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
        via_d = float(str((nc.get("vias") or {}).get("default", "0.6/0.3mm")).split("/")[0].replace("mm", "") or 0.6)
        clr = float((nc.get("clearance") or {}).get("track_track_mil", 6.0)) * 0.0254
        trace = float(nc.get("min_trace_mil", 8)) * 0.0254
        corridor = stub + via_d / 2 + clr
        pitch_tr = trace + clr
        planes = set((nc.get("plane") or {}).get("nets") or []) | {"GND"}
        grp = [bb for bb in blocks.values() if a.master and bb.get("group") == a.master]
        local = {fine_an}
        for bb in grp + [blocks[n] for n in targets]:
            local |= {bb["anchor"]} | {q["id"] for q in bb["parts"]}
        for _bn, mt in matched.items():
            for d_, sl_ in (mt.get("placed") or {}).items():
                if sl_.get("rel") == fine_an:
                    local.add(d_)
        netparts = {}
        for d_, c_ in comps.items():
            for p_ in c_["pads"]:
                netparts.setdefault(p_["net"], set()).add(d_)
        pw = {str(nn): (x_, y_) for nn, x_, y_ in pads(fine_an)}
        xs_ = [p_[0] for p_ in pw.values()]; ys_ = [p_[1] for p_ in pw.values()]
        fcx, fcy = (min(xs_) + max(xs_)) / 2, (min(ys_) + max(ys_)) / 2
        fhw, fhh = (max(xs_) - min(xs_)) / 2 or 1e-6, (max(ys_) - min(ys_)) / 2 or 1e-6
        exits = {}
        for p_ in comps[fine_an]["pads"]:
            nn, net = str(p_["n"]), p_["net"]
            if nn not in pw or net.startswith("unconnected") or net in planes or net.startswith("+"):
                continue
            others = netparts.get(net, set()) - {fine_an}
            if not others or others <= local:
                continue
            px_, py_ = pw[nn]
            if abs((px_ - fcx) / fhw) >= abs((py_ - fcy) / fhh):
                sd, along = ("E" if px_ >= fcx else "W"), py_
            else:
                sd, along = ("S" if py_ >= fcy else "N"), px_
            exits.setdefault(sd, []).append((nn, net, along))
        abox = box(fine_an)
        reach = 40.0
        for sd, L in exits.items():
            lo, hi = min(t[2] for t in L), max(t[2] for t in L)
            w_ = max(hi - lo + 1.0, len(L) * pitch_tr)
            mid = (lo + hi) / 2
            if sd == "W":
                cb = [abox[0] - reach, mid - w_ / 2, abox[0], mid + w_ / 2]
            elif sd == "E":
                cb = [abox[2], mid - w_ / 2, abox[2] + reach, mid + w_ / 2]
            elif sd == "N":
                cb = [mid - w_ / 2, abox[1] - reach, mid + w_ / 2, abox[1]]
            else:
                cb = [mid - w_ / 2, abox[3], mid + w_ / 2, abox[3] + reach]
            chan[sd] = {"n": len(L), "width_mm": round(w_, 2), "span": [round(lo, 2), round(hi, 2)],
                        "box": [round(v, 2) for v in cb], "pins": [t[0] for t in L], "nets": [t[1] for t in L]}
            chan_pins[sd] = {t[1] for t in L}
            fixed_boxes[f"chan:{sd}"] = cb
        # the pad tips per side (local frame), and the PRE-PUSH: every reference slot round the fine
        # anchor, measured at its slot pose for copper gap; each side's slots shift outward rigidly
        # by what that side's innermost slot lacks -- the reference's arrangement survives, the ring
        # radius grows to what the fan-out needs, BEFORE legalisation has to fight it
        for p_ in cache[comps[fine_an]["footprint"]]["pads"]:
            if p_.get("kind", "smd") != "smd" or float(p_.get("w_mm", 1)) * float(p_.get("h_mm", 1)) >= 1.0:
                continue
            lx_, ly_ = p_["at_mm"]
            ex_ = (float(p_.get("w_mm", 0.5)) if float(p_.get("rot_deg", 0)) % 180 == 0 else float(p_.get("h_mm", 0.5))) / 2
            ey_ = (float(p_.get("h_mm", 0.5)) if float(p_.get("rot_deg", 0)) % 180 == 0 else float(p_.get("w_mm", 0.5))) / 2
            if abs(lx_) >= abs(ly_):
                sd_ = "E" if lx_ > 0 else "W"; tip[sd_] = max(tip.get(sd_, 0.0), abs(lx_) + ex_)
            else:
                sd_ = "S" if ly_ > 0 else "N"; tip[sd_] = max(tip.get(sd_, 0.0), abs(ly_) + ey_)
        gaps_ = {}
        for bn_, mt in matched.items():
            cand = list((mt.get("placed") or {}).items())
            if mt.get("anchor_slot"):
                cand.append((mt.get("anchor"), mt["anchor_slot"]))
            for d_, sl_ in cand:
                if d_ not in comps or str(sl_.get("from_ref", "")).startswith("rule@"):
                    continue
                if (sl_.get("rel") or mt.get("anchor")) != fine_an:
                    continue
                x_, y_, r_ = slot_world(fine_an, sl_)
                sd_, g_ = side_gap(box(d_, (x_, y_), r_))
                gaps_.setdefault(sd_, []).append((g_, d_))
        for sd_, L_ in gaps_.items():
            g_, inner = min(L_)
            if not use_ring:       # the ring model places by datasheet distance instead
                pre_push[sd_] = (round(max(0.0, corridor - g_), 2), inner, round(g_, 2), len(L_))
        # the column re-stack, measured on the pre-pushed slot poses
        col = []
        for bn_, mt in matched.items():
            cand = list((mt.get("placed") or {}).items())
            if mt.get("anchor_slot"):
                cand.append((mt.get("anchor"), mt["anchor_slot"]))
            for d_, sl_ in cand:
                if d_ not in comps or str(sl_.get("from_ref", "")).startswith("rule@"):
                    continue
                if (sl_.get("rel") or mt.get("anchor")) != fine_an:
                    continue
                x_, y_, r_ = shifted(fine_an, sl_, d_)
                bx_ = box(d_, (x_, y_), r_)
                col.append((d_, bx_, side_gap(bx_)[0]))
        if not use_ring:
            # the column re-pitch belongs to the corridor model: it walks a whole side's slots
            # outward so a stack of reference offsets clears OUR footprint sizes. Under the ring
            # model each satellite is posed against its own pin and legalised there, so re-pitching
            # only drags the second row away from the parts it serves (R11 +4.4 mm off the flash)
            restack(col)
        log.append(f"  master {a.master}: fine anchor {fine_an}; fan-out corridor {corridor:.2f} mm from the pad tip "
                   f"(stub {stub:.2f} + via {via_d / 2:.2f} + clearance {clr:.3f}); exits: "
                   + (", ".join(f"{sd} {c_['n']} pins -> {c_['width_mm']:.1f} mm channel" for sd, c_ in chan.items()) or "none"))
        if use_ring:
            # THE RING IS A DATASHEET DISTANCE, NOT A CORRIDOR. Each satellite that serves a pin of
            # the fine anchor is posed at the distance its own rule allows, laterally where it
            # shadows the fewest escaping pins; what it does shadow is reported, not hidden.
            pin_fn = pin_functions(board, fine_an)
            srv_fine = {}
            for n_ in targets:
                for q_ in blocks[n_]["parts"]:
                    sv = (q_.get("serves") or "").split(".", 1)
                    if len(sv) == 2 and sv[0] == fine_an and q_["id"] in comps and not comps[q_["id"]].get("lock"):
                        srv_fine[q_["id"]] = sv[1]
            # which pin of a repeated function is the FAR one (RP2350-DVDD-FAR is about the DVDD
            # pin furthest from the regulator, and that is a geometric question, not a name)
            far_of = {}
            ref_fn = (ring_rules.get("far_from") or "")
            ref_pin = next((k for k, v in pin_fn.items() if v == ref_fn), None)
            if ref_pin:
                lp_ref = rg.pad_local(cache[comps[fine_an]["footprint"]], ref_pin)
                by_fn = {}
                for d_, pin_ in srv_fine.items():
                    by_fn.setdefault(pin_fn.get(str(pin_), ""), []).append((d_, pin_))
                for fn_, lst in by_fn.items():
                    if len(lst) < 2 or lp_ref is None:
                        continue
                    def _dist(item):
                        lp = rg.pad_local(cache[comps[fine_an]["footprint"]], item[1])
                        return math.dist(lp["at_mm"], lp_ref["at_mm"]) if lp else 0.0
                    lst.sort(key=_dist)
                    for d_, _pin in lst[:-1]:
                        far_of[d_] = "_near"
                    far_of[lst[-1][0]] = "_far"
            tgts = rg.targets_for(ring_rules, pin_fn, srv_fine, far_of)
            for d_, spec in (ring_rules.get("by_designator") or {}).items():
                if d_ in tgts:
                    tgts[d_] = (float(spec.get("target", 2.5)), float(spec.get("max", 4.0)),
                                str(spec.get("rule", "by designator")))
            ent = cache[comps[fine_an]["footprint"]]
            pads_world = {str(nn): (x_, y_) for nn, x_, y_ in pads(fine_an)}
            # only the pads on the PIN'S OWN NET: measuring to whichever pad happens to be nearest
            # flatters every datasheet distance and lets a two-pad part sit back to front
            pin_net = {str(p_["n"]): p_.get("net") for p_ in comps[fine_an]["pads"]}
            sat_pads = {}
            for d_ in srv_fine:
                want = pin_net.get(str(srv_fine[d_]))
                own = {str(q_["n"]) for q_ in comps[d_]["pads"] if q_.get("net") == want}
                pts = [tuple(q_["at_mm"]) for q_ in cache[comps[d_]["footprint"]]["pads"] if str(q_["n"]) in own]
                sat_pads[d_] = pts or [tuple(q_["at_mm"]) for q_ in cache[comps[d_]["footprint"]]["pads"]]
            # EVERY SIGNAL PIN NEEDS A CLEAR RUN, not only the ones leaving the master. XIN and
            # XOUT go to the crystal INSIDE the block, so they were absent from the exit channels
            # and the S ring closed over their lane: xtalcheck found no single-layer path from the
            # XIN pin to the crystal at all (2026-09-15). A pin's escape does not care where its
            # net ends up.
            exits_all = set()
            for c_ in chan.values():
                exits_all |= set(c_["pins"])
            planes_ = set((_nc0.get("plane") or {}).get("nets") or []) | {"GND"}
            for p_ in comps[fine_an]["pads"]:
                net_ = p_.get("net") or ""
                if net_ and not net_.startswith("unconnected") and net_ not in planes_ and not net_.startswith("+"):
                    exits_all.add(str(p_["n"]))
            chan_keys = tuple(f"chan:{sd_}" for sd_ in chan)   # a decap's own pin is INSIDE its
            # side's exit channel by construction; the band is a keep-out for blocks, not for the
            # ring, whose shadowing is priced and reported instead
            # pins whose lane no satellite may close: the oscillator's, by default
            crit_fns = set(ring_rules.get("critical_pin_functions") or ["XIN", "XOUT"])
            crit_pins = {n_ for n_, f_ in pin_fn.items() if f_ in crit_fns}
            rlog = []
            ring_poses, ring_shadow = rg.design_ring(
                anchor=fine_an, anchor_at=pos[fine_an][:2], anchor_rot=pos[fine_an][2], entry=ent,
                pads_world=pads_world, sat_pads=sat_pads,
                box_of=lambda d_, at_, r_: box(d_, at_, r_),
                legal=lambda d_, bx_: legal(d_, bx_, ignore=chan_keys, need_inside=False),
                serves=srv_fine, targets=tgts, exits=exits_all, clearance=clr_pad, rot_pt=pc.rot_pt,
                report=rlog, critical=crit_pins,
                commit=lambda d_, at_, r_: (set_pose(d_, at_[0], at_[1], r_),
                                            placed_boxes.__setitem__(d_, box(d_))))
            log.append(f"  ring: {len(ring_poses)}/{len(srv_fine)} satellite(s) at their datasheet distance from {fine_an}")
            log += rlog
            if ring_shadow:
                log.append("  escapes shadowed by the ring: " + ", ".join(
                    f"{sd} {len(set(v))} pin(s)" for sd, v in sorted(ring_shadow.items()))
                    + "  -- fanout_k turns those stubs (up to 45 deg) or pushes their via further out")
        if pre_push and not use_ring:
            log.append("  reference slots pre-pushed per side: " + ", ".join(
                f"{sd} +{v[0]:.2f} mm ({v[3]} slots; {v[1]} was {v[2]:.2f} from the pad tip)" for sd, v in sorted(pre_push.items())))
        if stack_shift:
            log.append("  columns re-pitched for our footprints: " + ", ".join(
                f"{d_} +{v:.2f}" for d_, v in sorted(stack_shift.items(), key=lambda kv: -kv[1])))
    exempt_report = {}

    def block_ignores(n):
        """Channel bands this block may sit in: it holds a net of a fine-anchor pin on that side."""
        if not chan:
            return set()
        def sig(net):
            return not (net == "GND" or net.startswith("+") or net.startswith("unconnected"))
        nets_ = set()
        for m in [blocks[n]["anchor"]] + [q["id"] for q in blocks[n]["parts"]]:
            if m in comps:
                nets_ |= {p_["net"] for p_ in comps[m]["pads"] if sig(p_["net"])}
        ign = set()
        fine_nets = {p_["net"] for p_ in comps[fine_an]["pads"] if sig(p_["net"])} if fine_an else set()
        for sd in chan:
            # every part serving the fine anchor sits at its own pin (the ring); a block whose nets
            # belong to that side's pins (the crystal on XIN/XOUT) is exempt and REPORTED
            if blocks[n]["anchor"] == fine_an or (nets_ & fine_nets and not (nets_ & chan_pins[sd]) and
                                                  any(pp_["net"] in nets_ for pp_ in comps[fine_an]["pads"]
                                                      if str(pp_["n"]) in pw and _side_of(pw[str(pp_["n"])]) == sd)):
                ign.add(f"chan:{sd}")
                if blocks[n]["anchor"] != fine_an and n not in exempt_report.get(sd, []):
                    exempt_report.setdefault(sd, []).append(n)
        return ign

    def _side_of(pt):
        if abs((pt[0] - fcx) / fhw) >= abs((pt[1] - fcy) / fhh):
            return "E" if pt[0] >= fcx else "W"
        return "S" if pt[1] >= fcy else "N"

    # ---- the blocks
    # TWO PASSES: every part with a reference slot first (any block), then the rule-placed ones --
    # a slot is measured evidence and takes its spot; a standoff is a rule and fills round it.
    for pass_no in (1, 2):
        for n in targets:
            b = blocks[n]
            an = b["anchor"]
            tpl = matched.get(n, {}).get("placed", {})
            ign = block_ignores(n)
            asl = matched.get(n, {}).get("anchor_slot")
            if asl and not comps[an].get("lock") and n not in pinned and pass_no == 1:
                base = asl.get("rel")
                if base not in pos:
                    log.append(f"  {n}: anchor_slot rel {base}: not on the board; block left where it is")
                    continue
                x, y, r = shifted(base, asl, an)
                got = legalise(an, x, y, r, side_normal(base, x, y), ign, need_inside=inside(box(base)))
                if got is None:
                    set_pose(an, x, y, r)
                    note = "NO LEGAL SPOT"
                else:
                    x, y, r, note = got
                    set_pose(an, x, y, r)
                placed_boxes[an] = box(an)
                log.append(f"  {n}: anchor {an:<4} slot {str(asl.get('from_ref')):<12} rel {base:<4} -> ({x:7.2f}, {y:7.2f}) r{r:<3.0f}  {note}")
            need_inside = inside(box(an))
            lane_last = {}
            for q in b["parts"]:
                d = q["id"]
                if d not in comps:
                    continue
                if d in ring_poses:
                    continue                    # posed by the ring design, at its datasheet distance
                if comps[d].get("lock"):
                    placed_boxes[d] = box(d)
                    log.append(f"  {n}: {d} locked, stays")
                    continue
                how, nrm = "", None
                sl = tpl.get(d)
                has_slot = bool(sl and not str(sl.get("from_ref", "")).startswith("rule@"))
                if (pass_no == 1) != has_slot:
                    continue
                x = y = r = None
                if sl and not str(sl.get("from_ref", "")).startswith("rule@"):
                    base = sl.get("rel") or an
                    if base in pos:
                        x, y, r = shifted(base, sl, d)
                        how = f"slot {sl.get('from_ref')}" + (f" rel {base}" if sl.get("rel") else "")
                        nrm = side_normal(base, x, y)
                        if sl.get("rel"):
                            need_inside = inside(box(base))     # with its own anchor, on or off the board
                if x is None:
                    srv = (q.get("serves") or "").split(".", 1)
                    if len(srv) == 2 and srv[0] == an:
                        so = (corridor + 0.7) if (an == fine_an and corridor) else STANDOFF   # tip -> copper, plus two pad halves
                        got = standoff_pose(an, srv[1], d, so)
                        if got:
                            x, y, r, nrm = got
                            how = f"standoff {so:.1f} mm at {an}.{srv[1]}"
                            lane_last[tuple(nrm)] = (x, y)
                if x is None:
                    # no slot and no serves: beside the last sibling on a lane, else N of the anchor
                    if lane_last:
                        nrm_, (lx, ly) = next(iter(lane_last.items()))
                        nrm = nrm_
                        tx, ty = -nrm[1], nrm[0]
                        w = (box(d)[2] - box(d)[0]) if nrm[0] == 0 else (box(d)[3] - box(d)[1])
                        x, y, r = lx + tx * (w + GAP + 0.5), ly + ty * (w + GAP + 0.5), (0.0 if nrm[0] else 90.0)
                        how = "beside its sibling on the lane"
                    else:
                        x, y, r = pos[an][0], pos[an][1] - 6.0, 90.0
                        nrm = (0.0, -1.0)
                        how = "no slot, no serves: N of the anchor"
                got = legalise(d, x, y, r, nrm, ign, need_inside=need_inside)
                if got is None and nrm:
                    # the other side of the anchor: mirror the target through the anchor's centre
                    ax, ay = pos[an][:2]
                    mx, my = x - 2 * nrm[0] * (x - ax), y - 2 * nrm[1] * (y - ay)
                    got = legalise(d, mx, my, r, (-nrm[0], -nrm[1]), ign, need_inside=need_inside)
                    if got:
                        got = (got[0], got[1], got[2], "flipped to the other edge")
                if got is None:
                    set_pose(d, x, y, r)
                    placed_boxes[d] = box(d)
                    log.append(f"  {n}: {d} {how} -> ({x:.2f}, {y:.2f}) r{r:.0f}  NO LEGAL SPOT (left for the overlap pass)")
                    continue
                fx, fy, fr, note = got
                set_pose(d, fx, fy, fr)
                placed_boxes[d] = box(d)
                dm = math.hypot(fx - x, fy - y)
                log.append(f"  {n}: {d:<4} {how:<44} -> ({fx:7.2f}, {fy:7.2f}) r{fr:<3.0f}"
                           + (f"  {note} {dm:.2f} mm" if note else ""))

    # ---- the fan-out corridor: each side's satellite field moves outward, rigidly, by what its
    # innermost copper lacks -- the reference's arrangement survives, the ring radius grows
    push = {}
    if fine_an and corridor and not use_ring:
        ax_, ay_, ar_ = pos[fine_an]
        field = {}
        for d_ in list(moved):
            if d_ == fine_an or comps[d_].get("lock"):
                continue
            sd, gap = side_gap(box(d_))
            field.setdefault(sd, []).append((gap, d_))
        for sd, L in field.items():
            g, inner = min(L)
            delta = max(0.0, corridor - g)
            push[sd] = {"mm": round(delta, 2), "innermost": inner, "gap_was": round(g, 2), "parts": len(L)}
            if delta <= 0.0:
                continue
            nl = {"E": (1.0, 0.0), "W": (-1.0, 0.0), "S": (0.0, 1.0), "N": (0.0, -1.0)}[sd]
            nwx, nwy = pc.rot_pt(nl[0], nl[1], ar_)
            for _g, d_ in L:
                set_pose(d_, pos[d_][0] + nwx * delta, pos[d_][1] + nwy * delta, pos[d_][2])
                placed_boxes[d_] = box(d_)
        log.append("  corridor push per side: " + ", ".join(
            f"{sd} +{v['mm']:.2f} mm ({v['parts']} parts; {v['innermost']} was {v['gap_was']:.2f} from the pad tip)"
            for sd, v in sorted(push.items())))
        for sd, blks in exempt_report.items():
            log.append(f"  channel {sd}: {', '.join(blks)} sit(s) in it -- their nets ARE that side's pins; the "
                       f"{chan[sd]['n']} exits route round them (or the pins move; stage C)")

    # ---- neighbour super-blocks: rigid translation so the anchor lands at the measured offset
    for n, q in rel_blocks.items():
        base = blocks[q["rel"]]["anchor"]
        bx_, by_, br_ = pos[base]
        ox, oy = pc.rot_pt(float(q["at"][0]), float(q["at"][1]), br_)
        tgt = (bx_ + ox, by_ + oy)
        an = blocks[n]["anchor"]
        dx, dy = tgt[0] - pos[an][0], tgt[1] - pos[an][1]
        members = [an] + [p["id"] for p in blocks[n]["parts"] if p["id"] in comps]
        for m in members:
            set_pose(m, pos[m][0] + dx, pos[m][1] + dy, pos[m][2])
        clash = [m for m in members if not legal(m, box(m), ignore=set(members))]
        for m in members:
            placed_boxes[m] = box(m)
        log.append(f"  {n}: {len(members)} part(s) moved rigidly {math.hypot(dx, dy):.1f} mm so {an} sits at "
                   f"({q['at'][0]:+.1f}, {q['at'][1]:+.1f}) from {base}" + (f"  CLASH on {', '.join(clash)}" if clash else ""))

    print(f"anchorplace {board}: {len(targets)} block(s) round fixed anchors, {len(rel_blocks)} neighbour block(s), {len(moved)} part(s) posed")
    for l in log:
        print(l)
    out = ROOT / ".tmp" / f"{board}-anchor.place.json"
    out.write_text(json.dumps({"placements": [
        {"designator": d, "at": [round(p[0], 3), round(p[1], 3)], "rotation": p[2]} for d, p in moved.items()]}, indent=1),
        encoding="utf-8")
    if not moved:
        return 0
    rc, o = sh([HERE / "pcbplace_k.py", "--board", board, out, "--apply"])
    if "re-read OK" not in o:
        print(o[-1500:])
        print("pcbplace_k failed; nothing written")
        return 2
    print(f"  written to boards/{board}")
    livehub.note(board, f"anchored: {len(moved)} part(s) placed round {', '.join(targets)}; overlap pass next", stage="anchor")
    flags = 0
    # THE TIDY PASS (user, 2026-09-15): nearly-aligned two-terminal parts become a row, a
    # nearly-even run becomes one pitch -- before the overlap pass, so its result is what is checked
    rc, o = sh([HERE / "tidyrows_k.py", "--board", board, "--apply"])
    for l in o.splitlines():
        if l.startswith("tidyrows") or l.strip().startswith(("aligned", "pitched", "kept")):
            print("  " + l.strip()[:150])
    if not a.no_overlapfix:
        rc, o = sh([HERE / "overlapfix_k.py", "--board", board, "--apply"])
        flags = rc
        for l in o.splitlines():
            if l.startswith("overlapfix") or l.strip().startswith(("moved", "FLAG")):
                print("  " + l.strip()[:150])
    # ---- pictures: the board, and a crop per block
    odir = ROOT / ".tmp" / "anchor"
    odir.mkdir(parents=True, exist_ok=True)
    png = odir / f"{board}-board.png"
    sh([HERE / "boardview_k.py", "--board", board, "--fit", "outline", "--blocks", "--ratsnest", "--size", "2400", "-o", png])
    try:
        from PIL import Image
        im = Image.open(png)
        W, H = im.size
        ow, oh = outline[2] - outline[0], outline[3] - outline[1]
        refresh(board)
        snap2 = json.loads((kicadlib.board_dir(board) / f"{board}.snapshot.json").read_text(encoding="utf-8"))
        at2 = {c["des"]: c for c in snap2["components"]}
        for n in targets + list(rel_blocks):
            mem = [blocks[n]["anchor"]] + [p["id"] for p in blocks[n]["parts"]]
            bxs = [pc.part_box(cache[at2[m]["footprint"]], at2[m]["at_mm"], at2[m]["rot"], at2[m]["layer"]) for m in mem if m in at2 and at2[m]["footprint"] in cache]
            if not bxs:
                continue
            x0 = min(b[0] for b in bxs) - 4; y0 = min(b[1] for b in bxs) - 4
            x1 = max(b[2] for b in bxs) + 4; y1 = max(b[3] for b in bxs) + 4
            if x1 <= outline[0] or x0 >= outline[2] or y1 <= outline[1] or y0 >= outline[3]:
                continue
            px = lambda x: int((x - outline[0]) / ow * W); py = lambda y: int((y - outline[1]) / oh * H)
            crop = im.crop((max(0, px(x0)), max(0, py(y0)), min(W, px(x1)), min(H, py(y1))))
            crop.save(odir / f"{board}-{n}.png")
        print(f"  renders: {png} + one crop per block in {odir}")
    except Exception as e:  # a missing PIL must not fail the placement
        print(f"  (crops skipped: {e})")
    if fine_an:
        refresh(board)
        snap3 = json.loads((kicadlib.board_dir(board) / f"{board}.snapshot.json").read_text(encoding="utf-8"))
        at3 = {c["des"]: c for c in snap3["components"]}
        fx3, fy3 = at3[fine_an]["at_mm"]
        # the master's own parts frame the crop: a re-run block on the board (the USB connector's
        # satellites, whose series pair lives here) must not stretch it back to the outline
        mem = [d_ for d_ in moved if d_ in at3 and math.hypot(at3[d_]["at_mm"][0] - fx3, at3[d_]["at_mm"][1] - fy3) <= 35.0] + [fine_an]
        bxs = [pc.part_box(cache[at3[m]["footprint"]], at3[m]["at_mm"], at3[m]["rot"], at3[m]["layer"])
               for m in mem if m in at3 and at3[m]["footprint"] in cache]
        win = (min(b_[0] for b_ in bxs) - 5, min(b_[1] for b_ in bxs) - 5, max(b_[2] for b_ in bxs) + 5, max(b_[3] for b_ in bxs) + 5)
        odir = ROOT / ".tmp" / "anchor"
        odir.mkdir(parents=True, exist_ok=True)
        crop = odir / f"{board}-master-{a.master}.png"
        sh([HERE / "boardview_k.py", "--board", board, "--window", ",".join(f"{v:.2f}" for v in win), "--blocks",
            "--ratsnest", "--size", "2000", "-o", crop])
        try:
            from PIL import Image, ImageDraw
            import boardview_k as bv
            im = Image.open(crop).convert("RGBA")
            view = bv.View(win, im.size[0], im.size[1])
            ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
            dr = ImageDraw.Draw(ov)
            for sd, c_ in chan.items():
                b_ = c_["box"]
                (x0, y0), (x1, y1) = view.px(b_[0], b_[1]), view.px(b_[2], b_[3])
                x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
                dr.rectangle([x0, y0, x1, y1], fill=(255, 80, 80, 45), outline=(255, 80, 80, 200), width=2)
                dr.text((min(x0, x1) + 4, min(y0, y1) + 4), f"exit {sd}: {c_['n']} nets, {c_['width_mm']:.1f} mm", fill=(255, 120, 120, 255))
            ax3, ay3 = at3[fine_an]["at_mm"]
            for sd, t_ in tip.items():
                pass
            ring = max(tip.values()) + corridor
            (x0, y0), (x1, y1) = view.px(ax3 - ring, ay3 - ring), view.px(ax3 + ring, ay3 + ring)
            x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
            dr.rectangle([x0, y0, x1, y1], outline=(120, 255, 160, 220), width=2)
            dr.text((x0 + 4, y0 - 16), f"fan-out corridor {corridor:.2f} mm", fill=(120, 255, 160, 255))
            Image.alpha_composite(im, ov).convert("RGB").save(crop)
        except Exception as e_:
            print(f"  (overlay skipped: {e_})")
        rep = {"master": a.master, "fine_anchor": fine_an, "corridor_mm": round(corridor, 3), "stub_mm": stub,
               "ring": {d_: {"at": [round(v[0], 3), round(v[1], 3)], "rot": v[2]} for d_, v in ring_poses.items()},
               "ring_shadow": {k_: sorted(set(v_), key=int) for k_, v_ in ring_shadow.items()},
               "push": push, "exits": chan, "exempt_in_channel": exempt_report, "window": [round(v, 2) for v in win],
               "crop": str(crop), "blocks": targets}
        (ROOT / ".tmp" / f"{board}-anchor.report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
        print(f"  master crop: {crop}")
    rc, o = sh([HERE / "kicadrun.py", "--board", board, "--no-refresh", "placereview.py", "--board", board])
    for l in o.splitlines():
        if l.startswith(("REVIEW", "  block", "placereview")) or "far" in l[:40]:
            print("  " + l.strip()[:150])
    livehub.note(board, f"anchored blocks done: {len(moved)} placed, {flags} overlap flag(s); judge the crops", stage="anchor")
    return flags


if __name__ == "__main__":
    sys.exit(main())
