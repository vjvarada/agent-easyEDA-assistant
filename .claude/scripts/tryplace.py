"""Apply a pcbplace plan to a SNAPSHOT, offline, so a layout can be iterated
without touching the live board.

pcbplace --apply is the only way to test a plan today, and it mutates the
document. That is the wrong loop for designing a layout: every rejected idea
costs a write, a read-back and a pour rebuild. This rewrites the snapshot
instead, so placescore / routability / viaspace / xtalcheck all run against the
proposed board and nothing is committed until it passes.

Pad positions are recomputed with the FITTED transform (pcbmetrics probe:
mirror-y-before / math_ccw), never a hand convention -- a rotation applied
under a guessed convention is silently wrong at exactly 90 and 270 degrees,
which is where all the interesting placements are.

Usage: tryplace.py <in.snap.json> <plan.json> <out.snap.json>
"""
import json
import math
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import pcbmetrics as pm                                       # noqa: E402

CAND = json.loads((HERE / ".claude" / "scripts" / "cache"
                   / "footprint-transform.json")
                  .read_text(encoding="utf-8"))["fitted"]

snap = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
plan = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
comps = {c["des"]: c for c in snap["components"]}

# Must match pcbplace.KNOWN's annotation keys or the SAME plan file cannot be
# tested offline and then applied -- which defeats the point of this tool.
ALLOWED = {"designator", "at", "rotation", "_why", "note", "_note", "_doc"}
# Keys pcbplace honours that this tool cannot model. Silently ignoring one
# would resolve a part to a different place than the live apply does, so they
# are refused by name rather than swept into the unknown-key message.
UNMODELLED = {"relative_to": "resolves against another part's live position",
              "layer": "a side change needs the mirror transform"}
moved = []
for p in plan["placements"]:
    cant = sorted(set(p) & set(UNMODELLED))
    if cant:
        sys.exit(f"{p.get('designator')}: this tool cannot model "
                 + ", ".join(f"'{k}' ({UNMODELLED[k]})" for k in cant)
                 + " -- resolve it to an absolute 'at' first, or the offline "
                   "prediction will not match what pcbplace --apply writes")
    bad = set(p) - ALLOWED
    if bad:                       # pcbplace's own lesson: reject at the door
        sys.exit(f"unknown key(s) {sorted(bad)} in placement for "
                 f"{p.get('designator')} -- a silently dropped key is how four "
                 f"parts landed at the right place at the wrong angle")
    d = p["designator"]
    c = comps.get(d)
    if c is None:
        sys.exit(f"{d} is not on the board")
    if c.get("lock"):
        print(f"  SKIP {d}: locked (human placement)")
        continue
    ox, oy = c["at_mm"]
    orot = c["rot"]
    nx, ny = p.get("at", [ox, oy])
    nrot = p.get("rotation", orot)
    mirrored = c.get("layer") == 2
    dth = math.radians(nrot - orot)
    cos, sin = math.cos(dth), math.sin(dth)
    # A rotation CHANGE on a bottom-side part: with the mirror applied BEFORE the
    # rotation (the fitted transform, measured by `pcbmetrics probe` on both
    # sides: 0.0026 mm; mirror-AFTER is the runner-up at 3-13 mm) the pads turn by
    # plain +delta, exactly like a top-side part. Only a mirror-after convention
    # reverses the sense. This branch used to flip unconditionally, which put
    # every rotated bottom part's pads up to 8 mm from where the app draws them
    # (found 2026-10-06 on the first two-sided board; pcbcompose refused the snapshot).
    if mirrored and CAND.get("order") == "after":
        cos, sin = cos, -sin
    for pad in c["pads"]:
        rx, ry = pad["at_mm"][0] - ox, pad["at_mm"][1] - oy
        pad["at_mm"] = [nx + rx * cos - ry * sin, ny + rx * sin + ry * cos]
    c["at_mm"] = [nx, ny]
    c["rot"] = nrot
    moved.append((d, (ox, oy, orot), (nx, ny, nrot)))

out = pathlib.Path(sys.argv[3])
out.write_text(json.dumps(snap, indent=1), encoding="utf-8")
print(f"{len(moved)} part(s) moved -> {out}")
for d, a, b in moved:
    dd = math.dist(a[:2], b[:2])
    r = f" rot {a[2]:.0f}->{b[2]:.0f}" if a[2] != b[2] else ""
    print(f"   {d:9} ({a[0]:7.2f},{a[1]:7.2f}) -> "
          f"({b[0]:7.2f},{b[1]:7.2f})  d={dd:5.2f} mm{r}")
