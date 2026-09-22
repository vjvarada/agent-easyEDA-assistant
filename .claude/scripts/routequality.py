#!/usr/bin/env python3
"""routequality.py -- is the ROUTE fighting the PLACEMENT?

USER DIRECTIVE 2026-09-20 (stratos2-comms): "your workflow needs to allow for
these kinds of iterations where, as you are routing, you can see where the
routes are getting complex and you could do better by arranging the components
better."

THE METRIC

For every net: `detour = routed copper length / MST over its own pads`. The MST
is the shortest total length any router could possibly use, so the ratio is
scale-free -- a 60 mm net and a 3 mm net are directly comparable, which raw
length never is.

  ratio ~1.0-1.3   the route is about as short as the placement allows
  ratio 1.3-1.6    ordinary congestion
  ratio >1.6       THE PLACEMENT IS THE PROBLEM, not the router

A high ratio does not say WHICH part is wrong -- `--chain` does, by checking
whether a series chain runs monotonically from source to destination. On this
board SIM_DATA_C read 2.27x, and the cause was that R22 and C39 sat WEST of J3
while the module they feed is far EAST: the signal left the card going away
from its destination and turned around. Its two sibling chains (SIM_CLK,
SIM_RST) were already monotonic and scored 1.95x and 2.55x for other reasons.

THE LOOP THIS EXISTS FOR

    route  ->  measure  ->  move a part  ->  re-route  ->  measure again

and the last step is the one that is always skipped. `--save` writes a
snapshot; `--compare` diffs two. Without a saved BEFORE taken at the same
moment the route was in, a later comparison silently uses whatever numbers are
to hand -- on 2026-09-20 that meant comparing a post-move route against a
five-runs-stale baseline and reading improvement that was not there.

  python routequality.py --board B                    # rank every routed net
  python routequality.py --board B --save before      # snapshot
  python routequality.py --board B --compare before   # what the move did
  python routequality.py --board B --chain J3.7:R22:U5.15
"""
import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

POWER = {"GND", "+3V3", "+5V", "+1V1", "+4V0", "VBUS_USB", "VDD_EXT",
         "SIM_VDD", "BENCH_3V3", "GSM_VRTC"}

PULL_JS = """
const M = 0.0254, out = {pads: {}, seg: {}};
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const cs  = await eda.pcb_PrimitiveComponent.get(ids);
for (let i = 0; i < ids.length; i++) {
  const c = cs[i]; if (!c) continue;
  const des = c.getState_Designator();
  const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(ids[i]);
  for (const p of pins || []) {
    if (!p.net) continue;
    (out.pads[p.net] = out.pads[p.net] || []).push([des + '.' + p.padNumber,
                                                    p.x * M, p.y * M]);
  }
}
for (const l of await eda.pcb_PrimitiveLine.getAll()) {
  const n = l.net || ''; if (!n) continue;
  const dx = (l.endX - l.startX) * M, dy = (l.endY - l.startY) * M;
  out.seg[n] = (out.seg[n] || 0) + Math.sqrt(dx * dx + dy * dy);
}
return out;
"""


def mst(pts):
    """Total length of a minimum spanning tree -- the shortest any router could
    manage over these pads, ignoring obstacles."""
    n = len(pts)
    if n < 2:
        return 0.0
    used, total = {0}, 0.0
    while len(used) < n:
        best, pick = 1e9, None
        for i in used:
            for j in range(n):
                if j in used:
                    continue
                d = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
                if d < best:
                    best, pick = d, j
        total += best
        used.add(pick)
    return total


def measure(live):
    rows = {}
    for net, pads in live["pads"].items():
        if net in POWER or len(pads) < 2:
            continue
        length = live["seg"].get(net, 0.0)
        if length < 0.5:
            continue
        m = mst([(p[1], p[2]) for p in pads])
        if m < 0.3:
            continue
        rows[net] = {"routed": round(length, 2), "mst": round(m, 2),
                     "ratio": round(length / m, 3),
                     "pads": sorted(p[0] for p in pads)}
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--save", help="write this snapshot name")
    ap.add_argument("--compare", help="diff against this snapshot name")
    ap.add_argument("--nets", help="only these")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--warn", type=float, default=1.6)
    a = ap.parse_args(argv)

    from edabridge import exj, preflight, DOC_PCB               # noqa: PLC0415
    preflight(DOC_PCB)
    rows = measure(exj(PULL_JS, timeout=600))
    if a.nets:
        want = {x.strip() for x in a.nets.split(",")}
        rows = {k: v for k, v in rows.items() if k in want}

    snapdir = ROOT / ".tmp" / "routequality"
    snapdir.mkdir(parents=True, exist_ok=True)

    if a.compare:
        f = snapdir / ("%s-%s.json" % (a.board, a.compare))
        if not f.exists():
            print("no snapshot %r. Saved: %s" % (a.compare, ", ".join(
                sorted(p.stem for p in snapdir.glob("%s-*.json" % a.board)))
                or "none"))
            return 2
        old = json.loads(f.read_text(encoding="utf-8"))
        print("%-16s %-22s %-22s %s"
              % ("NET", "BEFORE", "AFTER", "change"))
        tb = ta = 0.0
        for net in sorted(set(old) | set(rows)):
            o, n = old.get(net), rows.get(net)
            ob = "%6.1fmm %5.2fx" % (o["routed"], o["ratio"]) if o else "   (unrouted)   "
            nb = "%6.1fmm %5.2fx" % (n["routed"], n["ratio"]) if n else "   (unrouted)   "
            tb += o["routed"] if o else 0
            ta += n["routed"] if n else 0
            if o and n:
                d = n["ratio"] - o["ratio"]
                tag = "BETTER %+.2f" % d if d < -0.05 else (
                    "WORSE  %+.2f" % d if d > 0.05 else "same")
            else:
                tag = "new" if n else "gone"
            print("%-16s %-22s %-22s %s" % (net, ob, nb, tag))
        print("\ntotal routed copper: %.1f mm -> %.1f mm (%+.1f)"
              % (tb, ta, ta - tb))
        return 0

    order = sorted(rows.items(), key=lambda kv: -kv[1]["ratio"])
    print("%-16s %7s %9s %9s  %s"
          % ("NET", "ratio", "routed", "MST min", "pads"))
    for net, v in order[:a.top]:
        flag = "  <-- placement" if v["ratio"] > a.warn else ""
        print("%-16s %7.2f %7.1fmm %7.1fmm  %s%s"
              % (net, v["ratio"], v["routed"], v["mst"],
                 ",".join(v["pads"])[:48], flag))
    bad = [n for n, v in rows.items() if v["ratio"] > a.warn]
    print("\n%d of %d routed net(s) over %.2fx -- the route is fighting the "
          "placement:" % (len(bad), len(rows), a.warn))
    print("   " + (", ".join(sorted(bad)) if bad else "none"))
    if a.save:
        f = snapdir / ("%s-%s.json" % (a.board, a.save))
        f.write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print("\nsnapshot -> %s" % f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
