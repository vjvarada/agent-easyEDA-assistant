#!/usr/bin/env python3
"""overlapfix_k.py -- after ANY placement pass: find every courtyard overlap, move the part that
can move to the nearest legal spot near its pin, and flag only what cannot be moved.

    python overlapfix_k.py --board _lab-stratos2-comms-kicad            # report + plan, nothing written
    python overlapfix_k.py --board _lab-stratos2-comms-kicad --apply    # move them on the board

The rule (user, 2026-09-15): "after every single pass of setting up components, check whether
there's a basic overlap anywhere and try to fix it. This should be a standard thing every time
you move a component. Only if you physically cannot move a component without overlap, flag it."

What counts as an overlap: two F.CrtYd courtyards (the cache's `part_box`) intersecting. What
may move: an unlocked part. Which one moves: the unlocked one; if both are unlocked, the one
with the smaller courtyard (a satellite before its chip). Where it goes: the nearest legal
position -- clear of every other courtyard by GAP, inside the outline (if it was inside) and
off the mounting-hole keep-outs -- that keeps it closest to the pad it serves (pcbplan.json
`serves`), or to its block anchor when it serves nothing; a 90 degree turn is tried when no
translation within REACH works. Passes repeat until nothing overlaps or nothing improves.
Whatever is left is printed as FLAG with the reason: locked x locked, or no legal spot within
REACH mm. The exit code is the number of flags, so a pipeline can stop on it.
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
import pcbcompose as pc  # noqa: E402  -- part_box on the footprint cache
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

GAP = 0.2          # mm kept between courtyards after a move
REACH = 8.0        # mm: how far a part may be moved from where it is
STEP = 0.25        # mm search grid
EDGE_MARGIN = 1.0  # mm inside the outline (the composer's own)
HOLE_CLEAR = 1.4   # mm round a mounting hole beyond its radius (the composer's own)
MAX_PASSES = 12


def overlap(a, b, gap=0.0):
    return a[0] < b[2] + gap and a[2] > b[0] - gap and a[1] < b[3] + gap and a[3] > b[1] - gap


def load(board: str):
    bd = kicadlib.board_dir(board)
    snap_p = bd / f"{board}.snapshot.json"
    # a FRESH snapshot: pcbplace_k writes the board, not the snapshot, and a stale one measures
    # the previous pass
    subprocess.run([sys.executable, str(HERE / "kicadrun.py"), "--board", board, "kicadboard.py", "--board", board],
                   capture_output=True, cwd=str(ROOT), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    snap = json.loads(snap_p.read_text(encoding="utf-8"))
    cache = json.loads(pc.CACHE.read_text(encoding="utf-8"))["footprints"]
    src = board[5:] if board.startswith("_lab-") else board
    plan_p = kicadlib.board_dir(src) / "pcbplan.json"
    plan = json.loads(plan_p.read_text(encoding="utf-8")) if plan_p.exists() else {"blocks": []}
    return snap, cache, plan


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--reach", type=float, default=REACH)
    ap.add_argument("-o", "--out", help="plan path (default .tmp/<b>-overlapfix.place.json)")
    a = ap.parse_args()
    snap, cache, plan = load(a.board)
    comps = {c["des"]: c for c in snap["components"] if cache.get(c["footprint"])}
    blk, serves, anchor_of = {}, {}, {}
    for b in plan["blocks"]:
        blk[b["anchor"]] = b["name"]
        for q in b["parts"]:
            blk[q["id"]] = b["name"]
            anchor_of[q["id"]] = b["anchor"]
            if q.get("serves"):
                serves[q["id"]] = q["serves"]
    segs = snap.get("outline_segments_mm") or []
    ob = None
    if segs:
        xs = [v for s in segs for v in (s[0], s[2])]; ys = [v for s in segs for v in (s[1], s[3])]
        ob = (min(xs) + EDGE_MARGIN, min(ys) + EDGE_MARGIN, max(xs) - EDGE_MARGIN, max(ys) - EDGE_MARGIN)
    holes = [(hx, hy, hd / 2 + HOLE_CLEAR) for hx, hy, hd in (snap.get("mounting_holes_mm") or [])]
    pos = {d: (c["at_mm"][0], c["at_mm"][1], c["rot"]) for d, c in comps.items()}

    def box(d, at=None, rot=None):
        c = comps[d]
        x, y, r = pos[d]
        if at is not None:
            x, y = at
        if rot is not None:
            r = rot
        return pc.part_box(cache[c["footprint"]], (x, y), r, c["layer"])

    def pad_xy(ref_pin):
        des, _, pin = ref_pin.partition(".")
        c = comps.get(des)
        if not c:
            return None
        # the pad moves with its part: re-derive from the cache at the CURRENT pose
        e = cache[c["footprint"]]
        for n, px, py in pc.part_pads(e, pos[des][:2], pos[des][2], c["layer"]):
            if str(n) == pin:
                return (px, py)
        return None

    def target(d):
        s = serves.get(d)
        if s:
            t = pad_xy(s)
            if t:
                return t
        an = anchor_of.get(d)
        if an and an in pos:
            return pos[an][:2]
        return pos[d][:2]

    def inside_outline(bx):
        return ob is None or (bx[0] >= ob[0] and bx[1] >= ob[1] and bx[2] <= ob[2] and bx[3] <= ob[3])

    def legal(d, bx, was_inside):
        if was_inside and not inside_outline(bx):
            return False
        for hx, hy, r in holes:
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                return False
        for o, ob_ in boxes.items():
            if o != d and overlap(bx, ob_, GAP):
                return False
        return True

    boxes = {d: box(d) for d in comps}
    moved = {}
    flags = []
    for _pass in range(MAX_PASSES):
        names = sorted(boxes)
        pairs = [(p, q) for i, p in enumerate(names) for q in names[i + 1:] if overlap(boxes[p], boxes[q])]
        pairs = [(p, q) for p, q in pairs if (p, q) not in {(f[0], f[1]) for f in flags}]
        if not pairs:
            break
        progress = False
        for p, q in pairs:
            if not overlap(boxes[p], boxes[q]):
                continue        # fixed by an earlier move this pass
            lp, lq = comps[p].get("lock"), comps[q].get("lock")
            if lp and lq:
                flags.append((p, q, "both locked -- the user's positions overlap; move one by hand"))
                continue
            cand = [d for d, l in ((p, lp), (q, lq)) if not l]
            cand.sort(key=lambda d: (boxes[d][2] - boxes[d][0]) * (boxes[d][3] - boxes[d][1]))
            done = False
            for d in cand:
                tx, ty = target(d)
                x0, y0, r0 = pos[d]
                was_inside = inside_outline(boxes[d])
                best = None
                rots = (r0, (r0 + 90) % 360, (r0 + 270) % 360, (r0 + 180) % 360)
                for rot in rots:
                    n = int(a.reach / STEP)
                    for i in range(-n, n + 1):
                        for j in range(-n, n + 1):
                            dx, dy = i * STEP, j * STEP
                            if math.hypot(dx, dy) > a.reach:
                                continue
                            if rot == r0 and i == 0 and j == 0:
                                continue
                            bx = box(d, (x0 + dx, y0 + dy), rot)
                            if not legal(d, bx, was_inside):
                                continue
                            cost = math.hypot(x0 + dx - tx, y0 + dy - ty) + 0.5 * math.hypot(dx, dy) + (2.0 if rot != r0 else 0.0)
                            if best is None or cost < best[0]:
                                best = (cost, x0 + dx, y0 + dy, rot)
                    if best is not None and rot == r0:
                        break   # a translation at the current rotation beats any turn
                if best is None:
                    continue
                _c, nx, ny, nr = best
                pos[d] = (nx, ny, nr)
                boxes[d] = box(d)
                moved[d] = (round(math.hypot(nx - x0, ny - y0), 2), nr != r0, p if d == q else q)
                progress = True
                done = True
                break
            if not done:
                flags.append((p, q, f"no legal spot within {a.reach:.0f} mm for either part"))
        if not progress:
            break

    left = [(p, q) for i, p in enumerate(sorted(boxes)) for q in sorted(boxes)[i + 1:] if overlap(boxes[p], boxes[q])]
    print(f"overlapfix {a.board}: {len(moved)} part(s) moved, {len(left)} overlap(s) left, {len(flags)} flagged")
    for d, (mm, turned, other) in sorted(moved.items(), key=lambda kv: -kv[1][0]):
        print(f"  moved  {d:<5} {mm:5.2f} mm{' + turned' if turned else ''}  (was on {other}; {blk.get(d, '?')})")
    for p, q, why in flags:
        print(f"  FLAG   {p} x {q}  ({blk.get(p, '?')} x {blk.get(q, '?')}): {why}")
    out = Path(a.out) if a.out else ROOT / ".tmp" / f"{a.board}-overlapfix.place.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"placements": [
        {"designator": d, "at": [round(pos[d][0], 3), round(pos[d][1], 3)], "rotation": pos[d][2]} for d in moved]},
        indent=1), encoding="utf-8")
    if moved and a.apply:
        r = subprocess.run([sys.executable, str(HERE / "pcbplace_k.py"), "--board", a.board, str(out), "--apply"],
                           capture_output=True, text=True, cwd=str(ROOT), encoding="utf-8", errors="replace")
        ok = "re-read OK" in (r.stdout or "")
        print(f"  applied to boards/{a.board}" if ok else f"  pcbplace_k failed:\n{(r.stdout or '')[-800:]}{(r.stderr or '')[-400:]}")
        try:
            import livehub
            livehub.note(a.board, f"overlap pass: {len(moved)} part(s) moved, {len(flags)} flagged"
                         + (": " + ", ".join(f"{p}x{q}" for p, q, _ in flags[:4]) if flags else ""), stage="overlapfix")
        except Exception:
            pass
    elif moved:
        print(f"  plan: {out}  (--apply to move them)")
    return len(flags)


if __name__ == "__main__":
    sys.exit(main())
