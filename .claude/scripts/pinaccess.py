#!/usr/bin/env python3
"""pinaccess.py -- did a trace CUT OFF a pin? Measured on live copper.

USER DIRECTIVE 2026-09-20 (stratos2-comms): "make sure that you don't route
long traces in a way in which they can cut off the pins. I moved traces away
from the pins of the SIM card IC as well as the GSM IC so that I have access to
the pins."

WHY THE OTHER GATES CANNOT SEE THIS

- `escapecheck.py` asks the PLACEMENT question from a snapshot and is blind to
  copper by design ([[placement-gates-are-blind-to-existing-copper]]). It
  reports PASS on a pin walled in by traces.
- `routequality.py` measures detour, and would call the owner's own repair a
  REGRESSION: their fix spent 4.0 mm of extra copper to free the SIM and GSM
  pin rows. Length is the wrong objective on its own.
- DRC is happy: a trace 0.25 mm from a foreign pad with 0.2032 mm clearance is
  legal and still leaves that pad unroutable.

THE MEASURE

For each pad, sweep rays in the OUTWARD direction (from the part's pad centroid
through the pad) and take the longest clear run. Taking the best of ALL
directions is meaningless for a pad in a ROW -- the along-the-row ray is always
clear, which is why a first version of this reported "every pad has at least
1.00 mm of escape" minutes after the owner pointed at a picture of pins walled
in.

Then split the blame, because the two cases need different fixes:
  - blocked by a foreign PAD          -> placement is tight (pcbopt/placereview)
  - blocked by a foreign TRACE or VIA -> A ROUTE CUT THIS PIN OFF  <- this gate

Only the second is a routing defect, and only unrouted pins really matter: a
pin already connected has taken the escape it needed.

  python pinaccess.py --board B                 # every part, worst first
  python pinaccess.py --board B --parts U5,J3
  python pinaccess.py --board B --save after    # snapshot / --compare
"""
import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

MIL = 0.0254
STEP = 0.1
MAXR = 3.0
FAN = 70.0          # degrees either side of straight out
NDIR = 19

PULL_JS = """
const M = 0.0254, out = {pads: [], seg: [], via: []};
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const cs  = await eda.pcb_PrimitiveComponent.get(ids);
for (let i = 0; i < ids.length; i++) {
  const c = cs[i]; if (!c) continue;
  const des = c.getState_Designator();
  const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(ids[i]);
  for (const p of pins || [])
    out.pads.push([des, String(p.padNumber), p.net || '', p.x * M, p.y * M,
                   p.layer,
                   Array.isArray(p.pad) ? [p.pad[0], p.pad[1], p.pad[2]] : null]);
}
for (const l of await eda.pcb_PrimitiveLine.getAll())
  out.seg.push([l.net || '', l.layer, l.startX * M, l.startY * M,
                l.endX * M, l.endY * M, l.lineWidth * M]);
for (const v of await eda.pcb_PrimitiveVia.getAll())
  out.via.push([v.net || '', v.x * M, v.y * M, (v.diameter || 24) * M]);
return out;
"""


def half(shape):
    if shape and isinstance(shape[1], (int, float)):
        w = shape[1] * MIL / 2
        h = (shape[2] if isinstance(shape[2], (int, float)) else shape[1]) * MIL / 2
        return w, h
    return 0.25, 0.25


def blocker(x, y, layer, net, des, pads, segs, vias, clear):
    for d2, _pn, pnet, px, py, _pl, shape in pads:
        if d2 == des or pnet == net:
            continue
        hx, hy = half(shape)
        if abs(px - x) < hx + clear and abs(py - y) < hy + clear:
            return "pad", "%s(%s)" % (d2, pnet or "-")
    for snet, slay, x0, y0, x1, y1, w in segs:
        if slay != layer or snet == net:
            continue
        dx, dy = x1 - x0, y1 - y0
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0,
                                             ((x - x0) * dx + (y - y0) * dy) / L2))
        if math.hypot(x - (x0 + t * dx), y - (y0 + t * dy)) < w / 2 + clear:
            return "trace", snet or "-"
    for vnet, vx, vy, dia in vias:
        if vnet == net:
            continue
        if math.hypot(vx - x, vy - y) < dia / 2 + clear:
            return "via", vnet or "-"
    return None, None


def outward(pad, centre, pads, segs, vias, clear):
    des, _pn, net, x, y, layer, _s = pad
    base = math.atan2(y - centre[1], x - centre[0])
    best, kind, who = 0.0, None, None
    for k in range(NDIR):
        a = base + math.radians(-FAN + 2 * FAN * k / (NDIR - 1))
        cx, cy = math.cos(a), math.sin(a)
        r = STEP
        bk = bw = None
        while r <= MAXR:
            bk, bw = blocker(x + cx * r, y + cy * r, layer, net, des,
                             pads, segs, vias, clear)
            if bk:
                break
            r += STEP
        run = (r - STEP) if bk else MAXR
        if run > best:
            best, kind, who = run, bk, bw
    return best, kind, who


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--parts", help="comma list; default every multi-pad part")
    ap.add_argument("--min-pads", type=int, default=4)
    ap.add_argument("--need", type=float, default=1.0,
                    help="mm of outward room a pin needs to be routable")
    ap.add_argument("--clear", type=float, default=0.2032 + 0.1016,
                    help="track clearance + half a min-width trace, mm")
    ap.add_argument("--save")
    ap.add_argument("--compare")
    ap.add_argument("--all", action="store_true",
                    help="report connected pins too (default: only pins that "
                         "still have to be routed -- a connected pin has "
                         "already taken the escape it needed)")
    a = ap.parse_args(argv)

    from edabridge import exj, preflight, DOC_PCB               # noqa: PLC0415
    preflight(DOC_PCB)
    live = exj(PULL_JS, timeout=600)
    pads, segs, vias = live["pads"], live["seg"], live["via"]

    bypart = {}
    for p in pads:
        bypart.setdefault(p[0], []).append(p)
    want = ({x.strip() for x in a.parts.split(",")} if a.parts
            else {d for d, v in bypart.items() if len(v) >= a.min_pads})

    routed = {s[0] for s in segs} | {v[0] for v in vias}
    rows = []
    for des in sorted(want):
        own = bypart.get(des) or []
        if not own:
            continue
        centre = (sum(p[3] for p in own) / len(own),
                  sum(p[4] for p in own) / len(own))
        for p in own:
            if not p[2]:
                continue
            if not a.all and p[2] in routed:
                continue
            run, kind, who = outward(p, centre, pads, segs, vias, a.clear)
            rows.append({"pad": "%s.%s" % (des, p[1]), "net": p[2],
                         "mm": round(run, 2), "by": kind, "who": who})

    cut = [r for r in rows if r["mm"] < a.need and r["by"] in ("trace", "via")]
    tight = [r for r in rows if r["mm"] < a.need and r["by"] == "pad"]
    rows.sort(key=lambda r: r["mm"])

    print("%-10s %-16s %8s  %s" % ("PAD", "NET", "outward", "blocked by"))
    for r in rows[:25]:
        print("%-10s %-16s %6.2f mm  %s %s"
              % (r["pad"], r["net"], r["mm"],
                 r["by"] or "(clear)", r["who"] or ""))
    print()
    print("CUT OFF BY COPPER (a routing defect): %d" % len(cut))
    for r in cut:
        print("   %-10s %-16s %.2f mm, walled by the %s on %s"
              % (r["pad"], r["net"], r["mm"], r["by"], r["who"]))
    print("tight because of a NEIGHBOURING PAD (placement, not routing): %d"
          % len(tight))
    for r in tight[:8]:
        print("   %-10s %-16s %.2f mm, against %s" % (r["pad"], r["net"],
                                                      r["mm"], r["who"]))

    snapdir = ROOT / ".tmp" / "pinaccess"
    snapdir.mkdir(parents=True, exist_ok=True)
    if a.compare:
        f = snapdir / ("%s-%s.json" % (a.board, a.compare))
        if f.exists():
            old = {r["pad"]: r for r in json.loads(f.read_text(encoding="utf-8"))}
            print("\nvs snapshot %r:" % a.compare)
            for r in rows:
                o = old.get(r["pad"])
                if o and abs(o["mm"] - r["mm"]) > 0.15:
                    print("   %-10s %.2f -> %.2f mm  %s"
                          % (r["pad"], o["mm"], r["mm"],
                             "BETTER" if r["mm"] > o["mm"] else "WORSE"))
    if a.save:
        f = snapdir / ("%s-%s.json" % (a.board, a.save))
        f.write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print("\nsnapshot -> %s" % f)
    return 1 if cut else 0


if __name__ == "__main__":
    sys.exit(main())
