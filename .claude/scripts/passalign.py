#!/usr/bin/env python3
"""passalign.py -- audit passive-bank tidiness against industry placement practice.

The geometric gates (placescore, routability, viaspace) answer "is this legal
and routable?". This answers the question a reviewer asks first, by eye:
**is it tidy, and is the tidiness the kind that helps?**

Four things it measures, each from a cited practice rather than taste:

 1. ROWS AND COLUMNS.  "Divide the components into rows and columns, orienting
    them uniformly" -- the matrix arrangement is what makes a bank inspectable
    and gives the router parallel channels instead of a maze.  Measured as
    maximal COLLINEAR RUNS, not spatial blobs: a bank that is two clean
    columns is correct, and a blob-clusterer reports it as one messy group.
    That distinction matters -- a checker that fires on correct work gets
    ignored (see knowledge/pcb-placement-pipeline.md).

 2. RETURN-PAD CONSISTENCY.  Within a run, every part's return terminal
    (GND, or the rail for a series element) should point the same way and sit
    on a common line, so ONE row of vias serves the whole bank.  For
    decoupling the metric is mounting inductance, not distance, so a shared
    via line is worth more than a millimetre of proximity.

 3. ORIENTATION UNIFORMITY per package family.  "All similar components should
    be placed in the same orientation" -- pick-and-place, hand-rework and
    inspection all get faster.  Reported modulo 180, because a chip passive at
    0 and at 180 is the same orientation to a placement machine.
    RADIAL BANKS ARE EXEMPT and must be declared: around a fine-pitch hub the
    right answer is the long axis pointing AWAY from the die, which
    necessarily uses both axes on a square package.  Uniformity is a default
    that yields to escape routing, not a law.

 4. PART-TO-PART SPACING, graded by pair type (Sierra Circuits' table).  A flat
    courtyard number cannot express that a chip beside a chip may sit at
    10-20 mil while a chip beside a QFP wants 50-120 -- the big part needs
    escape lanes and rework access.  Own-decoupling pairs are reported
    SEPARATELY and are not defects: decoupling outranks rework, which is this
    repo's standing tie-break.

Usage:
    passalign.py <snapshot.json> [--tol 0.1] [--radial U1,U2]
"""
import argparse
import json
import math
import pathlib
import sys
from collections import Counter, defaultdict

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import placescore as ps                                      # noqa: E402

MIL = 0.0254
RAILS = {"GND", "AGND"}
# Sierra Circuits part-to-part spacing, mil, by (family, family).
SPACING = {("chip", "chip"): (10, 20), ("chip", "sot"): (15, 25),
           ("chip", "soic"): (20, 25), ("chip", "qfp"): (50, 120),
           ("chip", "bga"): (75, 120), ("sot", "soic"): (15, 25),
           ("soic", "plcc"): (50, 100)}
SKIP = ("J", "TP", "SW", "LED", "BT")


def family(c):
    fn = (c.get("footprint_name") or "").upper()
    if "BGA" in fn:
        return "bga"
    if any(k in fn for k in ("QFN", "QFP", "DFN", "WSON", "LGA")):
        return "qfp"
    if any(k in fn for k in ("SOIC", "MSOP", "SOP", "TSSOP")):
        return "soic"
    if "SOT" in fn:
        return "sot"
    return "chip" if len(c["pads"]) == 2 else "other"


def need_mil(a, b):
    k = tuple(sorted((family(a), family(b))))
    for (x, y), v in SPACING.items():
        if tuple(sorted((x, y))) == k:
            return v
    return None


def runs(dess, comps, axis, tol, hub=None):
    """maximal collinear runs: parts sharing a coordinate within tol.

    Split by SIDE of the hub. Two banks on opposite faces of an IC share a
    coordinate often enough to look like one run, and then their return pads
    read as "mixed direction" when in fact both point correctly OUTBOARD --
    the rule working, reported as the rule broken. Same lesson as preferring
    collinear runs over spatial blobs: never let the grouping manufacture a
    finding.
    """
    out, seen = [], set()
    for d in sorted(dess, key=lambda d: comps[d]["at_mm"][axis]):
        if d in seen:
            continue
        grp = [e for e in dess
               if abs(comps[e]["at_mm"][axis]
                      - comps[d]["at_mm"][axis]) <= tol]
        if hub is not None:            # same side of the hub, cross-axis
            s = 1 if comps[d]["at_mm"][1 - axis] >= hub[1 - axis] else -1
            grp = [e for e in grp
                   if (1 if comps[e]["at_mm"][1 - axis] >= hub[1 - axis]
                       else -1) == s]
        if len(grp) >= 2 and not (set(grp) & seen):
            out.append(sorted(grp, key=lambda e: comps[e]["at_mm"][1 - axis]))
            seen.update(grp)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot")
    ap.add_argument("--tol", type=float, default=0.1,
                    help="mm a part may deviate and still count as in-line")
    ap.add_argument("--radial", default="",
                    help="comma-separated hubs whose ring is deliberately "
                         "radial and therefore exempt from uniformity")
    a = ap.parse_args()

    snap = json.loads(pathlib.Path(a.snapshot).read_text(encoding="utf-8"))
    comps = {c["des"]: c for c in snap["components"]}
    radial = {s.strip() for s in a.radial.split(",") if s.strip()}

    ics = {d: c for d, c in comps.items()
           if len(c["pads"]) >= 4 and not d.startswith(SKIP)}
    passives = {d: c for d, c in comps.items()
                if len(c["pads"]) == 2 and not d.startswith(SKIP)}

    # ---- map each passive to the IC it serves ------------------------------
    serve, exempt = {}, set()
    for d, c in passives.items():
        sig = [p.get("net") for p in c["pads"]
               if p.get("net") and p["net"] not in RAILS]
        best = None
        for idn, ic in ics.items():
            for p in ic["pads"]:
                if p.get("net") in sig:
                    dd = math.dist(p["at_mm"], c["at_mm"])
                    if best is None or dd < best[0]:
                        best = (dd, idn)
        if best:
            serve[d] = best[1]
            if best[1] in radial:
                exempt.add(d)

    by_ic = defaultdict(list)
    for d, i in serve.items():
        by_ic[i].append(d)

    # ---- 1/2. runs and return-pad consistency ------------------------------
    print("=" * 70)
    print(f"COLLINEAR RUNS  (in-line tolerance {a.tol} mm)")
    print("=" * 70)
    total, in_run, bad = 0, 0, []
    for idn in sorted(by_ic, key=lambda k: -len(by_ic[k])):
        ds = by_ic[idn]
        if len(ds) < 2:
            continue
        hub = comps[idn]["at_mm"]
        rr = (runs(ds, comps, 0, a.tol, hub)
              + runs(ds, comps, 1, a.tol, hub))
        placed = {d for g in rr for d in g}
        total += len(ds)
        in_run += len(placed)
        orph = sorted(set(ds) - placed)
        tag = " [radial -- exempt]" if idn in radial else ""
        print(f"\n  {idn:5} {len(ds):2} passive(s), "
              f"{len(rr)} run(s), {len(orph)} orphan(s){tag}")
        for g in rr:
            ax = "col x" if abs(comps[g[0]]["at_mm"][0]
                                - comps[g[1]]["at_mm"][0]) <= a.tol else "row y"
            dirs = set()
            for d in g:
                gp = [p for p in comps[d]["pads"] if p.get("net") in RAILS]
                if gp:
                    cx, cy = comps[d]["at_mm"]
                    vx = gp[0]["at_mm"][0] - cx
                    vy = gp[0]["at_mm"][1] - cy
                    n = math.hypot(vx, vy) or 1
                    dirs.add((round(vx / n), round(vy / n)))
            ok = len(dirs) <= 1
            if not ok and idn not in radial:
                bad.append((idn, g))
            print(f"      {ax}  {', '.join(g):46} "
                  f"return {'aligned' if ok else 'MIXED (%d dirs)' % len(dirs)}")
        if orph:
            print(f"      orphan: {', '.join(orph)}")
    print(f"\n  {in_run}/{total} passive(s) sit in a run "
          f"({100*in_run/max(total,1):.0f}%); "
          f"{len(bad)} run(s) with mixed return direction")

    # ---- 3. orientation uniformity -----------------------------------------
    print("\n" + "=" * 70)
    print("ORIENTATION UNIFORMITY  (mod 180; radial banks excluded)")
    print("=" * 70)
    byfam = defaultdict(list)
    for d, c in comps.items():
        if d.startswith(SKIP) or d in exempt:
            continue
        byfam[family(c)].append(d)
    for fam in ("chip", "sot", "soic", "qfp"):
        ds = byfam.get(fam, [])
        if len(ds) < 2:
            continue
        hist = Counter(round(comps[d]["rot"] % 180) for d in ds)
        tot = sum(hist.values())
        top, topn = hist.most_common(1)[0]
        print(f"  {fam:5} n={tot:3}  dominant {top:3}deg = "
              f"{100*topn/tot:3.0f}%   ({tot-topn} off-axis)")
    if exempt:
        print(f"  excluded {len(exempt)} radial-bank part(s) around "
              f"{', '.join(sorted(radial))}")

    # ---- 4. graded spacing --------------------------------------------------
    print("\n" + "=" * 70)
    print("PART-TO-PART SPACING  (Sierra Circuits graded table)")
    print("=" * 70)
    cys, _s = ps.courtyards(snap, 0.0)
    shapes, _n = ps.keepout_shapes(snap, 0.0, cys)
    names = sorted(shapes)
    tight, decap = [], []
    for i, x in enumerate(names):
        for y in names[i + 1:]:
            if shapes[x].distance(shapes[y]) > 4.0:
                continue
            rng = need_mil(comps[x], comps[y])
            if not rng:
                continue
            gap = shapes[x].distance(shapes[y]) / MIL
            if gap >= rng[0]:
                continue
            own = serve.get(x) == y or serve.get(y) == x
            (decap if own else tight).append((gap, x, y, rng))
    tight.sort()
    decap.sort()
    print(f"\n  {len(decap)} pair(s) below minimum but OWN-SUPPORT "
          f"(decoupling outranks rework -- not defects):")
    for gap, x, y, rng in decap[:10]:
        print(f"      {x:10} <-> {y:10} {gap:6.1f} mil (table {rng[0]}-{rng[1]})")
    print(f"\n  {len(tight)} pair(s) below minimum and FOREIGN "
          f"(these are the real crowding):")
    for gap, x, y, rng in tight[:12]:
        print(f"      {x:10} <-> {y:10} {gap:6.1f} mil (table {rng[0]}-{rng[1]})")
    return 1 if tight or bad else 0


if __name__ == "__main__":
    sys.exit(main())
