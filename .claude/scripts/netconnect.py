#!/usr/bin/env python3
"""netconnect.py -- WHICH PADS OF A NET ARE NOT ACTUALLY JOINED TO IT, computed
from the live copper instead of read off the DRC's rat's-nest ledger.

The ledger names the two ENDPOINTS of every remaining rat's-nest line, which is
not the same question: a via listed "open" is usually the plane-side end of some
pin's unrouted stub, and an unpaired row tells you nothing about which pad is
actually stranded. This unions the real geometry -- pads, vias, track segments,
fills, and every poured fill piece on every layer -- and reports the connected
components of each net.

  python netconnect.py --board <b> [--nets +3V3,+5V] [--json]

A segment joins two things if its endpoint lies inside them (or within --tol).
A via joins every layer, so it merges whatever it touches on each. A pour or
fill piece merges everything inside it that shares its net. That is the whole
model, and it is enough: run it after any copper change and it says what is
still stranded, by name.
"""
import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from shapely.geometry import Polygon, Point, LineString, box as shbox
except ImportError:  # pragma: no cover
    sys.exit("netconnect needs shapely")

from edabridge import exj, preflight  # noqa: E402
import routecheck  # noqa: E402
from planecheck import fill_polygon  # noqa: E402

COPPER = {1: "TOP", 2: "BOTTOM", 15: "INNER1", 16: "INNER2"}

SHAPES_JS = r"""
const M = 0.0254;
const out = {fills: [], pours: []};
for (const f of await eda.pcb_PrimitiveFill.getAll()) {
  let src = null; try { src = f.getState_ComplexPolygon().getSource(); } catch (e) { continue; }
  const pts = [];
  for (let i = 0; i < src.length - 1; i++) {
    if (typeof src[i] === 'number' && typeof src[i + 1] === 'number') { pts.push([src[i] * M, src[i + 1] * M]); i++; }
  }
  if (pts.length > 2) out.fills.push({net: f.getState_Net() || '', layer: f.getState_Layer(), pts});
}
for (const p of await eda.pcb_PrimitivePour.getAll()) {
  let cr = null; try { cr = await p.getCopperRegion(); } catch (e) { continue; }
  if (!cr) continue;
  const fl = cr.getState_PourFills ? cr.getState_PourFills() : cr.pourFills;
  const srcs = [];
  for (const x of fl) { try { srcs.push(x.path.getSourceStrictComplex ? x.path.getSourceStrictComplex() : x.path.getSource()); } catch (e) {} }
  out.pours.push({net: p.getState_Net(), layer: p.getState_Layer(), srcs});
}
return out;"""


class UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--nets", help="comma list; default every net with 2+ pads")
    ap.add_argument("--tol", type=float, default=0.12, help="endpoint touch, mm")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    preflight()
    geom = routecheck.snapshot()
    shapes = exj(SHAPES_JS, timeout=300)
    snap = json.load(open(os.path.join(ROOT, "boards", a.board,
                                       f"{a.board}.snapshot.json"), encoding="utf-8"))

    pads = {}
    for c in snap["components"]:
        for p in c["pads"]:
            if p.get("net"):
                pads.setdefault(p["net"], []).append((f"{c['des']}.{p['n']}", tuple(p["at_mm"])))
    want = set(a.nets.split(",")) if a.nets else {n for n, v in pads.items() if len(v) >= 2}

    # live pad rectangles, by position
    prect = {}
    for g in geom["pads"]:
        prect[(round(g["x"], 3), round(g["y"], 3))] = g

    polys = {}                                   # net -> [(layer, shapely)]
    for f in shapes["fills"]:
        pg = Polygon(f["pts"])
        if not pg.is_valid:
            pg = pg.buffer(0)
        if pg.area > 1e-6:
            polys.setdefault(f["net"], []).append((f["layer"], pg))
    for pr in shapes["pours"]:
        for src in pr["srcs"]:
            pg = fill_polygon(src)
            if pg is not None and pg.area > 0.05:
                polys.setdefault(pr["net"], []).append((pr["layer"], pg))

    report, bad = {}, 0
    for net in sorted(want):
        uf = UF()
        items = []                               # (id, layers, shapely-or-point)
        for name, xy in pads[net]:
            g = prect.get((round(xy[0], 3), round(xy[1], 3)))
            if g is None:
                g = min(geom["pads"], key=lambda q: math.hypot(q["x"] - xy[0], q["y"] - xy[1]))
                if math.hypot(g["x"] - xy[0], g["y"] - xy[1]) > 0.05:
                    g = None
            if g is None:
                rect = shbox(xy[0] - 0.25, xy[1] - 0.25, xy[0] + 0.25, xy[1] + 0.25)
                lays = {1}
            else:
                rect = shbox(g["x"] - g["hx"], g["y"] - g["hy"], g["x"] + g["hx"], g["y"] + g["hy"])
                lays = set(COPPER) if g.get("hole") else {g.get("layer", 1) or 1}
            items.append((f"pad:{name}", lays, rect))
        for i, v in enumerate(x for x in geom["vias"] if x["net"] == net):
            items.append((f"via:{i}", set(COPPER),
                          Point(v["x"], v["y"]).buffer(max(v["r"], 0.05))))
        for i, s in enumerate(x for x in geom["segs"] if x.get("net") == net):
            items.append((f"seg:{i}", {s.get("layer", 1)},
                          LineString([tuple(s["a"]), tuple(s["b"])]).buffer(max(s.get("hw", 0.05), 0.03))))
        for i, (lay, pg) in enumerate(polys.get(net, [])):
            items.append((f"cu:{i}", {lay}, pg))

        for i in range(len(items)):
            ni, li, gi = items[i]
            uf.find(ni)
            for j in range(i + 1, len(items)):
                nj, lj, gj = items[j]
                if not (li & lj):
                    continue
                if gi.distance(gj) <= a.tol:
                    uf.union(ni, nj)

        groups = {}
        for name, _, _ in items:
            groups.setdefault(uf.find(name), []).append(name)
        padgroups = {}
        for root, members in groups.items():
            ps = [m[4:] for m in members if m.startswith("pad:")]
            if ps:
                padgroups[root] = ps
        entry = {"pieces": len(padgroups),
                 "groups": [sorted(v) for v in padgroups.values()]}
        report[net] = entry
        if len(padgroups) > 1:
            bad += 1
            big = max(padgroups.values(), key=len)
            stranded = [p for v in padgroups.values() if v is not big for p in v]
            print(f"{net}: {len(padgroups)} separate pieces -- stranded: "
                  + ", ".join(sorted(stranded)))
        else:
            print(f"{net}: one piece ({len(padgroups and list(padgroups.values())[0] or [])} pads)")

    print(f"\n{len(want)} net(s), {bad} not in one piece")
    if a.json:
        out = os.path.join(ROOT, ".tmp", f"netconnect-{a.board}.json")
        json.dump(report, open(out, "w", encoding="utf-8"), indent=1)
        print(f"-> {out}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
