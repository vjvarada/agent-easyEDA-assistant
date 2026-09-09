"""Declarative row/column layout for passive banks -- the arrangement the
industry sources call for, computed from MEASURED extents rather than guessed.

Why a solver and not hand coordinates: the spacing between two parts in a row
depends on both parts' real courtyards, which differ per footprint (an 0805 is
2.4 mm wide with its pads, an 0402 is 1.4). Hand arithmetic gets this wrong in
one direction only -- too tight -- and the error shows up as a courtyard
failure after the board has already been written.

A group is a line of parts sharing one coordinate:

  {"name": "u9-west-caps",
   "axis": "y",            parts advance along y  => a vertical column
   "at": 13.4,             the FIXED coordinate (x here)
   "start": -12.0,         first part's coordinate along the axis
   "gap": 0.6,             copper-to-copper, >= 2x the 0.25 IPC excess
   "long_axis": "x",       each part's pad-to-pad axis points this way
   "live_dir": [1, 0],     the live pad points east
   "parts": [{"id": "C_EX", "live": "VEXC_SNS"}, ...]}

ROTATION is chosen, never declared: of the four, keep those whose long axis
matches `long_axis`, then take the one that maximises (live pad offset .
live_dir).  That is pcblayout's 4-rotation trial with an explicit direction
instead of "toward the anchor", and it is only sound because the transform was
measured (cache/footprint-transform.json).

Usage: rowlay.py <snapshot.json> <spec.json> -o <plan.json>
"""
import json
import math
import pathlib
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import pcbmetrics as pm                                       # noqa: E402

SC = HERE / ".claude" / "scripts"
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (SC / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
CAND = json.loads((CACHE_DIR / "footprint-transform.json")
                  .read_text(encoding="utf-8"))["fitted"]
FPC = json.loads((CACHE_DIR / "footprint-metrics.json")
                 .read_text(encoding="utf-8"))["footprints"]
GRID = 5 * 0.0254            # 5 mil canvas grid, measured not assumed
ROTS = (0, 90, 180, 270)

snap = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
spec = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
comps = {c["des"]: c for c in snap["components"]}


def snapg(v):
    return round(v / GRID) * GRID


def local_pads(c):
    """pad offsets in the footprint's own (unrotated) frame."""
    ox, oy = c["at_mm"]
    out = {}
    for p in c["pads"]:
        out[str(p["n"])] = (pm.invert_transform(
            (p["at_mm"][0] - ox, p["at_mm"][1] - oy),
            c["rot"], c.get("layer") == 2, CAND), p.get("net"))
    return out


def rotated(c, rot):
    """pad offsets and axis-aligned extent at rotation `rot`."""
    lp = local_pads(c)
    pads = {n: (pm.apply_transform(loc, rot, c.get("layer") == 2, CAND), net)
            for n, (loc, net) in lp.items()}
    ent = FPC.get(c["footprint"])
    box = pm.outline_local(ent, 0.0) if ent else None
    if box:
        pts = [pm.apply_transform((x, y), rot, c.get("layer") == 2, CAND)
               for x, y in ((box[0], box[1]), (box[0], box[3]),
                            (box[2], box[1]), (box[2], box[3]))]
        ext = (min(p[0] for p in pts), min(p[1] for p in pts),
               max(p[0] for p in pts), max(p[1] for p in pts))
    else:
        xs = [p[0][0] for p in pads.values()]
        ys = [p[0][1] for p in pads.values()]
        ext = (min(xs) - .25, min(ys) - .25, max(xs) + .25, max(ys) + .25)
    return pads, ext


def pick_rot(c, long_axis, live_net, live_dir):
    """the rotation whose long axis matches AND whose live pad points live_dir."""
    best = None
    for r in ROTS:
        pads, ext = rotated(c, r)
        xs = [p[0][0] for p in pads.values()]
        ys = [p[0][1] for p in pads.values()]
        span = (max(xs) - min(xs), max(ys) - min(ys))
        is_x = span[0] >= span[1]
        if long_axis and ((long_axis == "x") != is_x):
            continue
        score = 0.0
        if live_net:
            for (off, net) in pads.values():
                if net == live_net:
                    score = max(score, off[0] * live_dir[0]
                                + off[1] * live_dir[1])
        if best is None or score > best[0]:
            best = (score, r, ext)
    if best is None:                 # no rotation has that long axis
        for r in ROTS:
            _p, ext = rotated(c, r)
            return r, ext
    return best[1], best[2]


plan = {"name": spec.get("name", "rowlay"),
        "_doc": spec.get("_doc", ""), "placements": []}

for g in spec["groups"]:
    ax = 0 if g["axis"] == "x" else 1
    fixed = g["at"]
    cur = g["start"]
    gap = g.get("gap", 0.6)
    print(f"\n{g['name']}  along {g['axis']}  fixed={fixed}  gap={gap}")
    prev_half = None
    for item in g["parts"]:
        d = item["id"]
        c = comps.get(d)
        if c is None:
            print(f"   !! {d} not on board")
            continue
        rot, ext = pick_rot(c, g.get("long_axis"), item.get("live"),
                            g.get("live_dir", [1, 0]))
        lo, hi = (ext[ax], ext[ax + 2])
        half_lo, half_hi = -lo, hi           # extent below/above the origin
        if prev_half is not None:
            cur = cur + prev_half + gap + half_lo
        pos = snapg(cur)
        at = [snapg(fixed), pos] if ax == 1 else [pos, snapg(fixed)]
        plan["placements"].append(
            {"designator": d, "at": [round(at[0], 4), round(at[1], 4)],
             "rotation": rot})
        print(f"   {d:9} at ({at[0]:7.3f},{at[1]:7.3f}) rot {rot:3}  "
              f"extent {hi - lo:.2f} mm along {g['axis']}")
        prev_half = half_hi
        cur = pos

o = sys.argv[sys.argv.index("-o") + 1]
pathlib.Path(o).write_text(json.dumps(plan, indent=1), encoding="utf-8")
print(f"\nwrote {o} ({len(plan['placements'])} placement(s))")
