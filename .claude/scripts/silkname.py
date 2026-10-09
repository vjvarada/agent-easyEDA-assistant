#!/usr/bin/env python3
"""silkname.py -- normalize + place component designators on silkscreen.

The post-placement silk pass (runs AFTER the floorplan is final, BEFORE
routing): footprint-default designator offsets are meaningless once parts
are packed at 0.5 mm clearances -- labels land on neighbours, pads, and
each other. This solves real positions for every visible Designator:

  * style: uniform --size (default 32 mil ~ 0.81 mm, above JLC's 0.8 mm
    recommended floor) with --lw 6 mil (fab minimum 0.15 mm), alignMode
    CENTER, rotation 0 or 90 only.
  * placement: greedy over parts (most-crowded first), candidates swept
    around each part's measured outline (above/below/right/left, both
    rotations, sliding along each face). Cost tiers: own-pad or foreign-pad
    overlap is effectively forbidden, label-label heavily penalized,
    under-a-body discouraged (allowed for big ICs: their own body is the
    only free real estate), then distance + reading-order side preference.
  * obstacles: measured part outlines (pcbmetrics outline_local via
    placescore.courtyards margin 0), every pad box, the board outline
    inset, NPTH holes, corner arcs.
  * parts outside the outline (staged/parked) get the style fix and a
    simple right-of-part label, no solving -- their position isn't final.

Anchor math assumes alignMode CENTER; the tool sets it on every label it
touches. Label text extent is estimated (stroke font advance ~0.62 x size
+ 0.35 x size padding); verify visually with the preview PNG after apply
-- there is no text-extent API.

Usage:
    python silkname.py                # dry run: report solve + collisions
    python silkname.py --apply       # checkpoint, write, read-back verify
    python silkname.py --size 32 --lw 6 --gap 0.15
    python silkname.py --match '^[RCL][0-9]+$' --size 30 --own-body-cost 60

--match restyles and re-places ONLY the designators it matches (anchored
regex); every other visible label keeps its position and size and is a FIXED
obstacle the matched labels must clear. A label whose alignMode is not CENTER
is blocked out over every anchor it could have (2w x 2h round its anchor).
--own-body-cost prices a label over its OWN part's body (default 4 per mm2,
which lets a big IC carry its name on itself); for passives "not obscured by
the part" means price it like a foreign body (60).
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import re
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from edabridge import exj, preflight  # noqa: E402
import placescore as ps               # noqa: E402
from coppergen import checkpoint      # noqa: E402

MM = 0.0254           # mil -> mm
CHAR_ADV = 0.80       # stroke-font advance per char, MEASURED from a live
                      # canvas capture (C_VSYS = 3.9 mm at size 32); the
                      # first guess 0.62 spilled labels 25% past their boxes
PAD_W = 0.35          # extra width padding, fraction of fontSize
ALIGN_CENTER = 5

# side preference: reading order says above beats below beats right ...
SIDE_COST = {"above": 0.0, "below": 0.4, "right": 0.8, "left": 1.0}
ROT_COST = {0: 0.0, 90: 0.6}


def label_wh(text, size_mil, rot):
    w = (CHAR_ADV * len(text) + PAD_W) * size_mil * MM
    h = 1.05 * size_mil * MM
    return (h, w) if rot == 90 else (w, h)


def boxes_overlap(a, b):
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return ox > 0 and oy > 0, max(ox, 0) * max(oy, 0)


def read_attrs():
    js = """
const ids = await eda.pcb_PrimitiveAttribute.getAllPrimitiveId();
const out = [];
for (let i = 0; i < ids.length; i += 60) {
  const chunk = await eda.pcb_PrimitiveAttribute.get(ids.slice(i, i + 60));
  for (const a of chunk) {
    if (a && a.key === 'Designator' && a.valueVisible)
      out.push([a.primitiveId, a.parentPrimitiveId, a.value, a.x, a.y,
                a.fontSize, a.lineWidth, a.rotation || 0, a.alignMode]);
  }
}
return out;"""
    return exj(js, timeout=300) or []


def solve(args):
    snap = ps.read_live()
    comps = {c["des"]: c for c in snap["components"]}
    cys, _src = ps.courtyards(snap, 0.0)      # measured outline, no margin
    attrs = read_attrs()
    by_des = {a[2]: a for a in attrs}

    ring = ps.outline_polygon(snap.get("outline_segments_mm") or [])
    if ring:
        rxs = [p[0] for p in ring]
        rys = [p[1] for p in ring]
        env = [min(rxs) + 0.3, min(rys) + 0.3, max(rxs) - 0.3, max(rys) - 0.3]
    else:
        env = None

    pads = []                                  # every pad box, mm
    for c in snap["components"]:
        for p in c["pads"]:
            hw = p.get("w_mm", 0.6) / 2
            hh = p.get("h_mm", 0.6) / 2
            pads.append((p["at_mm"][0] - hw, p["at_mm"][1] - hh,
                         p["at_mm"][0] + hw, p["at_mm"][1] + hh, c["des"]))
    holes = []
    hf = HERE.parent.parent / ".tmp" / "board-holes.json"
    if hf.exists():
        for hx, hy, hd in json.loads(
                hf.read_text(encoding="utf-8")).get("holes_mm", []):
            r = hd / 2 + 0.3
            holes.append((hx - r, hy - r, hx + r, hy + r))

    def inside_env(box):
        return env is None or (box[0] >= env[0] and box[1] >= env[1]
                               and box[2] <= env[2] and box[3] <= env[3])

    def on_board(des):
        c = comps[des]
        return env is None or (env[0] <= c["at_mm"][0] <= env[2]
                               and env[1] <= c["at_mm"][1] <= env[3])

    # crowding = occupied area near the part; most-crowded parts pick first
    def crowding(des):
        box = cys[des][0]
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        win = (cx - 4, cy - 4, cx + 4, cy + 4)
        area = 0.0
        for d2, (b2, _s) in cys.items():
            if d2 != des:
                area += boxes_overlap(win, b2)[1]
        return -area

    placed_labels = []                        # (box, des)
    result, misses = [], []
    want = (lambda d: bool(args.match.search(d))) if args.match else (lambda d: True)
    for a in attrs:                           # labels this run leaves alone
        if want(a[2]):
            continue
        rot = 90 if int(round(a[7] or 0)) % 180 == 90 else 0
        w_, h_ = label_wh(a[2], a[5] or args.size, rot)
        ax, ay = a[3] * MM, a[4] * MM
        if a[8] == ALIGN_CENTER:
            placed_labels.append(((ax - w_ / 2, ay - h_ / 2,
                                   ax + w_ / 2, ay + h_ / 2), a[2]))
        else:                                 # anchor side unknown: block all
            placed_labels.append(((ax - w_, ay - h_, ax + w_, ay + h_), a[2]))
    order = sorted((d for d in by_des if d in comps and d in cys
                    and on_board(d) and want(d)), key=crowding)
    parked = [d for d in by_des if d in comps and want(d)
              and (d not in cys or not on_board(d))]

    for des in order:
        box = cys[des][0]
        text = des
        gap = args.gap
        best = None
        for rot in (0, 90):
            lw_, lh_ = label_wh(text, args.size, rot)
            cands = []
            x0, y0, x1, y1 = box
            n = 5
            for i in range(n):                # slide along each face
                t = i / (n - 1)
                sx = x0 + lw_ / 2 + t * max((x1 - x0) - lw_, 0)
                sy = y0 + lh_ / 2 + t * max((y1 - y0) - lh_, 0)
                cands.append(("above", sx, y1 + gap + lh_ / 2))
                cands.append(("below", sx, y0 - gap - lh_ / 2))
                cands.append(("right", x1 + gap + lw_ / 2, sy))
                cands.append(("left", x0 - gap - lw_ / 2, sy))
            # own-body fallback (big parts: only free space is themselves)
            cands.append(("above", (x0 + x1) / 2, (y0 + y1) / 2))
            for side, cx, cy in cands:
                lbox = (cx - lw_ / 2, cy - lh_ / 2,
                        cx + lw_ / 2, cy + lh_ / 2)
                if not inside_env(lbox):
                    continue
                cost = SIDE_COST[side] + ROT_COST[rot]
                pcx = (x0 + x1) / 2
                pcy = (y0 + y1) / 2
                cost += 0.35 * math.dist((cx, cy), (pcx, pcy))
                ok = True
                for pb in pads:
                    hit, a = boxes_overlap(lbox, pb[:4])
                    if hit:                    # silk over pad: clipped at fab
                        ok = False
                        break
                if not ok:
                    continue
                for hb in holes:
                    hit, a = boxes_overlap(lbox, hb)
                    if hit:
                        ok = False
                        break
                if not ok:
                    continue
                for lb, _d in placed_labels:
                    _hit, a = boxes_overlap(lbox, lb)
                    if a > 0.02:      # overlapping text prints as smudge:
                        ok = False    # a far label beats an illegible one
                        break
                if not ok:
                    continue
                for d2, (b2, _s) in cys.items():
                    _hit, a = boxes_overlap(lbox, b2)
                    if a:
                        cost += (args.own_body_cost if d2 == des else 60) * a
                if best is None or cost < best[0]:
                    best = (cost, cx, cy, rot, lbox)
        if best is None:
            # densest zones: every face candidate hit a pad. Sweep rings
            # outward -- a label 2-3 mm out beats one clipped by the fab.
            pcx = (box[0] + box[2]) / 2
            pcy = (box[1] + box[3]) / 2
            lw_, lh_ = label_wh(text, args.size, 0)
            for r in (1.2, 1.6, 2.0, 2.5, 3.0, 3.6, 4.3, 5.0):
                for k in range(16):
                    ang = k * math.pi / 8
                    cx = pcx + r * math.cos(ang)
                    cy = pcy + r * math.sin(ang)
                    lbox = (cx - lw_ / 2, cy - lh_ / 2,
                            cx + lw_ / 2, cy + lh_ / 2)
                    if not inside_env(lbox):
                        continue
                    if any(boxes_overlap(lbox, pb[:4])[0] for pb in pads):
                        continue
                    if any(boxes_overlap(lbox, hb)[0] for hb in holes):
                        continue
                    if any(boxes_overlap(lbox, lb)[1] > 0.02
                           for lb, _d in placed_labels):
                        continue
                    cost = r
                    for d2, (b2, _s) in cys.items():
                        a = boxes_overlap(lbox, b2)[1]
                        if a:
                            cost += (args.own_body_cost if d2 == des else 60) * a
                    if best is None or cost < best[0]:
                        best = (cost, cx, cy, 0, lbox)
                if best is not None:
                    break
        if best is None:
            misses.append(des)
            continue
        _c, cx, cy, rot, lbox = best
        placed_labels.append((lbox, des))
        result.append((des, cx, cy, rot))

    for des in parked:                        # style only, label to the right
        box = None
        c = comps[des]
        lw_, lh_ = label_wh(des, args.size, 0)
        result.append((des, c["at_mm"][0] + 2.5 + lw_ / 2, c["at_mm"][1], 0))

    return result, misses, by_des


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--size", type=float, default=32, help="fontSize, mil")
    p.add_argument("--lw", type=float, default=6, help="lineWidth, mil")
    p.add_argument("--gap", type=float, default=0.15,
                   help="label-to-part gap, mm")
    p.add_argument("--match", type=re.compile, default=None,
                   help="regex: restyle/re-place only these designators; "
                        "the rest are fixed obstacles")
    p.add_argument("--own-body-cost", type=float, default=4.0,
                   help="cost per mm2 of a label over its own part's body")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)
    preflight()

    result, misses, by_des = solve(args)
    print(f"solved {len(result)} label(s); "
          f"unplaceable: {misses or 'none'}")
    if not args.apply:
        print("dry run -- re-run with --apply")
        return 0

    ck = checkpoint("silkname designators")
    print(f"checkpoint {ck}" if ck else "WARN: checkpoint failed")

    jobs = []
    for des, cx, cy, rot in result:
        aid = by_des[des][0]
        jobs.append([aid, round(cx / MM, 2), round(cy / MM, 2), rot,
                     args.size, args.lw])
    for i in range(0, len(jobs), 25):
        chunk = jobs[i:i + 25]
        exj("""
const jobs = %s;
let n = 0;
for (const [id, x, y, rot, size, lw] of jobs) {
  const r = await eda.pcb_PrimitiveAttribute.modify(id,
    {x, y, rotation: rot, fontSize: size, lineWidth: lw,
     alignMode: %d, keyVisible: false, valueVisible: true});
  if (r) n++;
}
return n;""" % (json.dumps(chunk), ALIGN_CENTER), timeout=300)

    # writes lie: read back
    back = {a[2]: a for a in read_attrs()}
    bad = []
    for des, cx, cy, rot in result:
        a = back.get(des)
        if not a or abs(a[3] - cx / MM) > 2 or abs(a[4] - cy / MM) > 2 \
                or a[5] != args.size:
            bad.append(des)
    if bad:
        print(f"VERIFY FAILED for {len(bad)}: {bad[:12]}")
        return 1
    print(f"applied + verified {len(result)} labels "
          f"(size {args.size} mil, lw {args.lw} mil, align CENTER)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
