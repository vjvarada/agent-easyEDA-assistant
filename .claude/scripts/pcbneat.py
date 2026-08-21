#!/usr/bin/env python3
"""pcbneat.py -- align solver-placed passives into neat rows/columns.

Aesthetic pass, run LAST (after pcblayout/pcbfloor/keep-out shoves): within
each block, unlocked small parts whose centres almost share an axis get
snapped to that axis (group mean, 0.5 mm grid). Electrical placement wins by
construction: a move is skipped unless the courtyard stays clear of every
other part, inside the outline, and outside declared keep-outs -- so the
worst case is "no change", never a new violation. Locked parts are never
touched and also never dragged into alignment (a human position is not a
suggestion).

Usage:
    python pcbneat.py --check              # report intended moves only
    python pcbneat.py -o neat.place.json   # emit a pcbplace plan
"""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import placescore as ps  # noqa: E402

TOL = 1.2        # mm: centres this close to a common axis count as one run
GRID = 0.5       # mm: aligned axis snaps to this grid
MAX_AREA = 12.0  # mm^2 courtyard: only small parts get pulled into rows


def keepouts(boxes, live):
    """U1 hand-soldering apron (spec.md layout constraint)."""
    if "U1" not in boxes:
        return []
    b = boxes["U1"]
    return [[b[0] - 5, b[1] - 5, b[2] + 5, b[3] + 5]]


def main(argv: list[str]) -> int:
    out_path = pathlib.Path(argv[argv.index("-o") + 1]) if "-o" in argv \
        else None
    snap = ps.read_live()
    cys, _src = ps.courtyards(snap, 0.25)
    boxes = {d: (b if isinstance(b, list) else b[0]) for d, b in cys.items()}
    live = {c["des"]: c for c in snap["components"]}
    kos = keepouts(boxes, live)
    lim = 42.0

    members = {}
    blocks_file = HERE.parent.parent / ".tmp" / "pcb-blocks.json"
    if blocks_file.exists():
        for b in json.loads(blocks_file.read_text())["blocks"]:
            for m in b["members"]:
                members[m] = b["name"]

    def legal(box, skip):
        for k in kos:
            if box[0] < k[2] and box[2] > k[0] and box[1] < k[3] and box[3] > k[1]:
                return False
        if box[0] < -lim or box[1] < -lim or box[2] > lim or box[3] > lim:
            return False
        return not any(box[0] < b2[2] and box[2] > b2[0]
                       and box[1] < b2[3] and box[3] > b2[1]
                       for d2, b2 in boxes.items() if d2 not in skip)

    # candidates: unlocked, small, block-assigned
    cand = {}
    for d, c in live.items():
        if c["lock"] or d not in members or d not in boxes:
            continue
        b = boxes[d]
        if (b[2] - b[0]) * (b[3] - b[1]) > MAX_AREA:
            continue
        cand[d] = c["at_mm"]

    moves = []
    for axis in (0, 1):                      # 0: align x (columns), 1: align y
        by_block: dict[str, list[str]] = {}
        for d in cand:
            by_block.setdefault(members[d], []).append(d)
        for blk, ds in by_block.items():
            ds = sorted(ds, key=lambda d: cand[d][axis])
            run: list[str] = []
            for d in ds + [None]:
                if d is not None and (not run or
                                      abs(cand[d][axis] - cand[run[0]][axis]) <= TOL):
                    run.append(d)
                    continue
                if len(run) >= 2:
                    target = round(sum(cand[r][axis] for r in run)
                                   / len(run) / GRID) * GRID
                    for r in run:
                        delta = target - cand[r][axis]
                        if abs(delta) < 0.05:
                            continue
                        b = boxes[r]
                        nb = list(b)
                        nb[axis] += delta
                        nb[axis + 2] += delta
                        if not legal(nb, {r}):
                            continue
                        at = list(cand[r])
                        at[axis] = target
                        cand[r] = tuple(at)
                        boxes[r] = nb
                        moves.append({"designator": r,
                                      "at": [round(at[0], 3), round(at[1], 3)]})
                run = [d] if d is not None else []

    # merge duplicate designators (x-pass then y-pass) keeping the final at
    final: dict[str, dict] = {}
    for m in moves:
        final[m["designator"]] = m
    for m in final.values():
        m["at"] = [round(cand[m["designator"]][0], 3),
                   round(cand[m["designator"]][1], 3)]
    out = sorted(final.values(), key=lambda m: m["designator"])
    for m in out:
        print(f"  {m['designator']:<10} -> ({m['at'][0]:7.2f},{m['at'][1]:7.2f})")
    print(f"{len(out)} alignment move(s)")
    if out_path and out:
        out_path.write_text(json.dumps({"name": "pcbneat",
                                        "placements": out}, indent=1),
                            encoding="utf-8")
        print(f"-> {out_path}   (apply: pcbplace.py {out_path} --apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
