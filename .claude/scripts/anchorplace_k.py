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
        if not comps[an].get("lock") and n not in pinned:
            sys.exit(f"block {n}: anchor {an} is not locked; pin it with --at {n}=x,y,rot")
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
        placed_boxes[blocks[n]["anchor"]] = box(blocks[n]["anchor"])

    def legal(d, bx, ignore=()):
        if not (bx[0] >= ob[0] and bx[1] >= ob[1] and bx[2] <= ob[2] and bx[3] <= ob[3]):
            return False
        for hx, hy, r in holes:
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                return False
        for o, obx in fixed_boxes.items():
            if o != d and overlap(bx, obx, GAP):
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

    def in_margin(bx, anchor_des=None):
        """Inside the outline margin, off the holes, and off the anchor's own courtyard."""
        if not (bx[0] >= ob[0] and bx[1] >= ob[1] and bx[2] <= ob[2] and bx[3] <= ob[3]):
            return False
        for hx, hy, r in holes:
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                return False
        if anchor_des and overlap(bx, box(anchor_des), GAP):
            return False
        return True

    def standoff_pose(anchor_des, pin, d):
        """Outward on the pad's own edge at the human standoff; when the outline margin is in the
        way the standoff SHRINKS toward the pad (never under 1.2 mm), then the part turns its
        long axis along the edge -- the header's south row keeps its parts on the south side, as
        the human had them, instead of sending them across the connector."""
        e = edge_of(anchor_des, pin)
        if not e:
            return None
        (nx, ny), _t, (px, py) = e
        half = long_half(d)
        for rot, h in ((0.0 if nx else 90.0, half), (90.0 if nx else 0.0, 0.5)):
            dist = STANDOFF + h
            while dist >= 1.2 + h:
                x, y = px + nx * dist, py + ny * dist
                if in_margin(box(d, (x, y), rot), anchor_des):
                    return x, y, rot, (nx, ny)
                dist -= STEP
        dist = STANDOFF + half
        return px + nx * dist, py + ny * dist, (0.0 if nx else 90.0), (nx, ny)

    def legalise(d, x, y, r, nrm, ignore=()):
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
                    if legal(d, box(d, (cx, cy), r), ignore):
                        best = (cost, cx, cy, r)
        if best is not None:
            return best[1], best[2], best[3], "slid" if best[0] > 1e-9 else ""
        return None

    # ---- the blocks
    for n in targets:
        b = blocks[n]
        an = b["anchor"]
        tpl = matched.get(n, {}).get("placed", {})
        lane_last = {}
        for q in b["parts"]:
            d = q["id"]
            if d not in comps:
                continue
            if comps[d].get("lock"):
                placed_boxes[d] = box(d)
                log.append(f"  {n}: {d} locked, stays")
                continue
            how, nrm = "", None
            sl = tpl.get(d)
            x = y = r = None
            if sl and not str(sl.get("from_ref", "")).startswith("rule@"):
                base = sl.get("rel") or an
                if base in pos and sl.get("rel") and not inside(box(base)):
                    # the part belongs at an anchor that is still OUT in the gallery: it goes
                    # with that anchor, off the board, and is not legalised against the outline
                    x, y, r = slot_world(base, sl)
                    set_pose(d, x, y, r)
                    placed_boxes[d] = box(d)
                    log.append(f"  {n}: {d:<4} human slot {sl.get('from_ref')} rel {base:<4} -> ({x:7.2f}, {y:7.2f}) r{r:<3.0f}  with {base}, still in the gallery")
                    continue
                if base in pos:
                    x, y, r = slot_world(base, sl)
                    how = f"human slot {sl.get('from_ref')}" + (f" rel {base}" if sl.get("rel") else "")
                    abx = box(base)
                    acx, acy = (abx[0] + abx[2]) / 2, (abx[1] + abx[3]) / 2
                    hw, hh = (abx[2] - abx[0]) / 2 or 1e-6, (abx[3] - abx[1]) / 2 or 1e-6
                    if abs((x - acx) / hw) >= abs((y - acy) / hh):
                        nrm = (1.0 if x >= acx else -1.0, 0.0)
                    else:
                        nrm = (0.0, 1.0 if y >= acy else -1.0)
            if x is None:
                srv = (q.get("serves") or "").split(".", 1)
                if len(srv) == 2 and srv[0] == an:
                    got = standoff_pose(an, srv[1], d)
                    if got:
                        x, y, r, nrm = got
                        how = f"standoff {STANDOFF} mm at {an}.{srv[1]}"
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
            got = legalise(d, x, y, r, nrm)
            if got is None and nrm:
                # the other side of the anchor: mirror the target through the anchor's centre
                ax, ay = pos[an][:2]
                mx, my = x - 2 * nrm[0] * (x - ax), y - 2 * nrm[1] * (y - ay)
                got = legalise(d, mx, my, r, (-nrm[0], -nrm[1]))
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
            px = lambda x: int((x - outline[0]) / ow * W); py = lambda y: int((y - outline[1]) / oh * H)
            crop = im.crop((max(0, px(x0)), max(0, py(y0)), min(W, px(x1)), min(H, py(y1))))
            crop.save(odir / f"{board}-{n}.png")
        print(f"  renders: {png} + one crop per block in {odir}")
    except Exception as e:  # a missing PIL must not fail the placement
        print(f"  (crops skipped: {e})")
    rc, o = sh([HERE / "kicadrun.py", "--board", board, "--no-refresh", "placereview.py", "--board", board])
    for l in o.splitlines():
        if l.startswith(("REVIEW", "  block", "placereview")) or "far" in l[:40]:
            print("  " + l.strip()[:150])
    livehub.note(board, f"anchored blocks done: {len(moved)} placed, {flags} overlap flag(s); judge the crops", stage="anchor")
    return flags


if __name__ == "__main__":
    sys.exit(main())
