#!/usr/bin/env python3
"""tidyrows_k.py -- after ANY placement pass: two-terminal parts that are nearly in a row become
exactly a row, and a run at nearly one pitch becomes exactly one pitch.

    python tidyrows_k.py --board _lab-stratos2-comms-kicad            # report + plan
    python tidyrows_k.py --board _lab-stratos2-comms-kicad --apply    # move them

The rule (user, 2026-09-15): "if resistors are close together and are almost aligned, ensure they
are properly aligned ... whatever components you place should be neat and tidy." Here that is:

  ROW      two-terminal parts (R, C, L, small D) with the same orientation whose centres lie
           within LINE_TOL of a common line and within RUN_GAP of each other along it are one
           row (or column); every member snaps to the line the most of them already hold (the
           mode; the median when there is no mode).
  PITCH    a run of >= 3 members of the same footprint whose neighbour gaps are all within
           PITCH_TOL of one dominant gap (the mode of the gaps, e.g. a header's 2.54 mm) is laid
           at exactly that gap, the middle member held still, the others walked outward.
  LIMITS   a tidy move is at most MAX_MOVE; a moved courtyard must stay clear of every other
           courtyard (touching allowed), inside the outline margin and off the hole keep-outs;
           locked parts and the parts of a `matched_set` are never moved; a move that fails is
           reported and the part stays. The standard overlap pass runs after the write.

Why a separate pass and not a solver term: alignment is worth ~0 mm of wire, so no cost finds
it (pcb-placement-pipeline.md 8.5); it is a template applied AFTER the geometry is decided.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("AGENT_CACHE_DIR", str(HERE / "cache-kicad"))
import pcbcompose as pc  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LINE_TOL = 0.6     # mm: centres this close to a common line are meant to be on it
RUN_GAP = 4.0      # mm: edge-to-edge distance along the line that still makes one run
PITCH_TOL = 0.5    # mm: a gap this close to the dominant gap is meant to be that gap
MAX_MOVE = 1.0     # mm: a tidy move is a nudge, never a relocation
EDGE_MARGIN = 1.0
HOLE_CLEAR = 1.4
ROUND = 0.05       # mm: the bucket that decides which values are 'the same'; positions keep 0.005
NOISE = 0.02       # mm: a nudge smaller than this is not reported


def overlap(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def load(board):
    bd = kicadlib.board_dir(board)
    subprocess.run([sys.executable, str(HERE / "kicadrun.py"), "--board", board, "kicadboard.py", "--board", board],
                   capture_output=True, cwd=str(ROOT), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    snap = json.loads((bd / f"{board}.snapshot.json").read_text(encoding="utf-8"))
    cache = json.loads(pc.CACHE.read_text(encoding="utf-8"))["footprints"]
    src = board[5:] if board.startswith("_lab-") else board
    plan_p = kicadlib.board_dir(src) / "pcbplan.json"
    plan = json.loads(plan_p.read_text(encoding="utf-8")) if plan_p.exists() else {"blocks": []}
    return snap, cache, plan


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()
    snap, cache, plan = load(a.board)
    comps = {c["des"]: c for c in snap["components"] if cache.get(c["footprint"])}
    blk = {}
    held = set()
    for b in plan["blocks"]:
        blk[b["anchor"]] = b["name"]
        for q in b["parts"]:
            blk[q["id"]] = b["name"]
        for ms in b.get("matched_sets") or []:
            held |= set(ms if isinstance(ms, list) else ms.get("parts", []))
    segs = snap.get("outline_segments_mm") or []
    ob = None
    if segs:
        xs = [v for s in segs for v in (s[0], s[2])]; ys = [v for s in segs for v in (s[1], s[3])]
        outline = (min(xs), min(ys), max(xs), max(ys))
        ob = (outline[0] + EDGE_MARGIN, outline[1] + EDGE_MARGIN, outline[2] - EDGE_MARGIN, outline[3] - EDGE_MARGIN)
    holes = [(hx, hy, hd / 2 + HOLE_CLEAR) for hx, hy, hd in (snap.get("mounting_holes_mm") or [])]
    pos = {d: [c["at_mm"][0], c["at_mm"][1], float(c["rot"])] for d, c in comps.items()}

    def box(d, at=None):
        c = comps[d]
        x, y, r = pos[d]
        if at is not None:
            x, y = at
        return pc.part_box(cache[c["footprint"]], (x, y), r, c["layer"])

    boxes = {d: box(d) for d in comps}

    def inside(bx):
        return ob is None or (bx[0] >= outline[0] and bx[1] >= outline[1] and bx[2] <= outline[2] and bx[3] <= outline[3])

    def legal(d, bx, was_inside):
        if was_inside and ob is not None and not (bx[0] >= ob[0] and bx[1] >= ob[1] and bx[2] <= ob[2] and bx[3] <= ob[3]):
            return False
        for hx, hy, r in holes:
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                return False
        return not any(o != d and overlap(bx, obx) for o, obx in boxes.items())

    def movable(d):
        c = comps[d]
        return not c.get("lock") and d not in held and len(c.get("pads") or []) <= 2

    moved = {}
    notes = []

    def try_move(d, x, y, why):
        x0, y0 = pos[d][:2]
        if math.hypot(x - x0, y - y0) < 1e-6:
            return True
        if math.hypot(x - x0, y - y0) > MAX_MOVE + 1e-9:
            notes.append(f"  kept   {d:<5} {why}: would move {math.hypot(x - x0, y - y0):.2f} mm (> {MAX_MOVE})")
            return False
        bx = box(d, (x, y))
        if not legal(d, bx, inside(boxes[d])):
            notes.append(f"  kept   {d:<5} {why}: no legal room")
            return False
        pos[d][0], pos[d][1] = round(x, 3), round(y, 3)
        boxes[d] = box(d)
        if math.hypot(x - x0, y - y0) >= NOISE:
            moved[d] = moved.get(d, 0.0) + math.hypot(x - x0, y - y0)
        return True

    # ---- rows (perp = y, along = x) and columns (perp = x, along = y)
    for axis, perp in ((0, 1), (1, 0)):
        cand = [d for d in comps if movable(d)]
        # a two-terminal part's pads along `axis` make it a row member (its long axis is the row's)
        # -- and across it a column member; both are allowed: a row of standing parts is a row.
        by_rot = {}
        for d in cand:
            by_rot.setdefault(round(pos[d][2]) % 180, []).append(d)
        for rot, members in by_rot.items():
            members.sort(key=lambda d: pos[d][axis])
            # chain along the axis: consecutive members near one perpendicular line, within RUN_GAP
            runs, cur = [], []
            for d in members:
                if cur:
                    p = cur[-1]
                    gap = boxes[d][axis] - boxes[p][axis + 2]         # edge to edge along the axis
                    line = sum(pos[m][perp] for m in cur) / len(cur)
                    if gap <= RUN_GAP and abs(pos[d][perp] - line) <= LINE_TOL:
                        cur.append(d)
                        continue
                    if len(cur) >= 2:
                        runs.append(cur)
                cur = [d]
            if len(cur) >= 2:
                runs.append(cur)
            for run in runs:
                keyed = [(round(pos[m][perp] / ROUND) * ROUND, pos[m][perp]) for m in run]
                cnt = Counter(k for k, _ in keyed).most_common()
                if cnt[0][1] > 1:      # the line the most members already hold, at their real value
                    line = sum(v for k, v in keyed if k == cnt[0][0]) / cnt[0][1]
                else:
                    line = sorted(v for _, v in keyed)[len(keyed) // 2]
                names = ",".join(run)
                for m in run:
                    if abs(pos[m][perp] - line) > 1e-6:
                        tgt = [pos[m][0], pos[m][1]]
                        tgt[perp] = line
                        if try_move(m, tgt[0], tgt[1], f"row {names} on {'y' if perp else 'x'}={line:.2f}") and m in moved:
                            notes.append(f"  aligned {m:<4} {moved[m]:.2f} mm onto {'y' if perp else 'x'}={line:.2f}  (row {names}; {blk.get(m, '?')})")
                # pitch: same-footprint runs of 3+, gaps near one dominant gap
                same = [m for m in run if comps[m]["footprint"] == comps[run[0]]["footprint"]]
                if len(same) >= 3:
                    same.sort(key=lambda d: pos[d][axis])
                    gaps = [pos[same[i + 1]][axis] - pos[same[i]][axis] for i in range(len(same) - 1)]
                    cg = Counter(round(g / ROUND) * ROUND for g in gaps).most_common()
                    dom = (sum(g for g in gaps if round(g / ROUND) * ROUND == cg[0][0]) / cg[0][1]
                           if cg[0][1] > 1 else sorted(gaps)[len(gaps) // 2])
                    if all(abs(g - dom) <= PITCH_TOL for g in gaps) and any(abs(g - dom) > 1e-6 for g in gaps):
                        mid = len(same) // 2
                        ok = True
                        for i in range(mid + 1, len(same)):
                            tgt = [pos[same[i]][0], pos[same[i]][1]]
                            tgt[axis] = pos[same[i - 1]][axis] + dom
                            ok &= try_move(same[i], tgt[0], tgt[1], f"pitch {dom:.2f} in {names}")
                        for i in range(mid - 1, -1, -1):
                            tgt = [pos[same[i]][0], pos[same[i]][1]]
                            tgt[axis] = pos[same[i + 1]][axis] - dom
                            ok &= try_move(same[i], tgt[0], tgt[1], f"pitch {dom:.2f} in {names}")
                        notes.append(f"  pitched {','.join(same)} at {dom:.2f} mm" + ("" if ok else " (partly)"))

    print(f"tidyrows {a.board}: {len(moved)} part(s) nudged, {sum(1 for n in notes if n.startswith('  kept'))} kept")
    for n in notes:
        print(n)
    out = Path(a.out) if a.out else ROOT / ".tmp" / f"{a.board}-tidyrows.place.json"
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
            livehub.note(a.board, f"tidy pass: {len(moved)} part(s) aligned/pitched", stage="tidy")
        except Exception:
            pass
    elif moved:
        print(f"  plan: {out}  (--apply to move them)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
