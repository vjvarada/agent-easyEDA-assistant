#!/usr/bin/env python3
"""routecheck.py -- clearance-check a proposed route against the LIVE board.

plancheck.py validates a tracegen plan against measured PADS and against other
primitives IN THE SAME PLAN. It cannot see copper that is already on the board,
which is exactly what you need once an autorouter has filled the space and you
are hand-adding the deliberate routes (buck switch node, RF feed, crystal).

This snapshots the live board once (pads + traces + vias -> .tmp/live-geom.json)
and then scores proposed polylines against it with the board's real DRC matrix.
Same-net copper is ignored (that is a connection, not a violation).

  python routecheck.py --snapshot                 # refresh the cached geometry
  python routecheck.py route.json                 # check a route plan
  python routecheck.py route.json --json
  python routecheck.py route.json --board <b>     # + net-class clearance (pwr 8 mil etc.)

Route plan == tracegen's shape:
  {"traces":[{"net":"VREG_LX","layer":"TOP","width":0.4,
              "points":[[x,y],[x,y],...]}],
   "vias":[{"net":"GND","at":[x,y],"diameter":0.6,"drill":0.3}]}
Exit 0 clean / 1 violation.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from edabridge import ex, preflight  # noqa: E402
from plancheck import (R_TT, R_TP, R_VP, R_VT, R_VV, EPS_QUANT,  # noqa: E402
                       seg_seg_dist, seg_rect_dist, pt_rect_dist)

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MIL = 0.0254
CACHE = pathlib.Path(".tmp/live-geom.json")
LAYER_NAME = {1: "TOP", 2: "BOTTOM", 15: "INNER1", 16: "INNER2"}
NAME_LAYER = {v: k for k, v in LAYER_NAME.items()}


def snapshot():
    preflight()
    raw = ex("""
const ps=await eda.pcb_PrimitivePad.getAll();
const ls=await eda.pcb_PrimitiveLine.getAll();
const vs=await eda.pcb_PrimitiveVia.getAll();
const out={p:[],l:[],v:[]};
for(const p of ps||[]){ const a=p.pad; if(!Array.isArray(a)) continue;
  out.p.push([p.net||'',p.x,p.y,a[0],
              (typeof a[1]==='number'?a[1]:0),(typeof a[2]==='number'?a[2]:0),
              p.rotation||0,p.layer,p.hole?1:0,
              a[0]==='POLYGON'?(a[1]||[]).filter(z=>typeof z==='number'):[]]); }
// COPPER layers only (TOP 1, BOTTOM 2, INNER_1..32 = 15..46): pcb_PrimitiveLine also returns
// DOCUMENT/mechanical/silk lines, and blockframes' frames (layer 13) reached the hub as red
// "tracks" with no net (2026-10-02)
for(const l of ls||[]){ const y=l.layer; if(!(y===1||y===2||(y>=15&&y<=46))) continue;
  out.l.push([l.net||'',l.layer,l.startX,l.startY,l.endX,l.endY,l.lineWidth]); }
for(const v of vs||[]) out.v.push([v.net||'',v.x,v.y,v.diameter||24]);
return JSON.stringify(out);
""", timeout=300)
    d = json.loads(raw)
    pads = []
    for net, x, y, shape, w, h, rot, layer, hole, poly in d["p"]:
        if shape == "POLYGON" and poly:
            xs, ys = poly[0::2], poly[1::2]
            hx, hy = (max(xs)-min(xs))/2, (max(ys)-min(ys))/2
            cx, cy = (max(xs)+min(xs))/2, (max(ys)+min(ys))/2
        else:
            if abs(math.degrees(rot) % 180 - 90) < 1:
                w, h = h, w
            hx, hy, cx, cy = w/2, h/2, x, y
        pads.append({"net": net, "x": cx*MIL, "y": cy*MIL,
                     "hx": hx*MIL, "hy": hy*MIL, "layer": layer, "hole": hole,
                     "round": shape == "ELLIPSE" and abs(w - h) < 1e-6})
    segs = [{"net": n, "layer": l, "a": (x1*MIL, y1*MIL), "b": (x2*MIL, y2*MIL),
             "hw": w*MIL/2} for n, l, x1, y1, x2, y2, w in d["l"]]
    vias = [{"net": n, "x": x*MIL, "y": y*MIL, "r": dia*MIL/2} for n, x, y, dia in d["v"]]
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps({"pads": pads, "segs": segs, "vias": vias}))
    print(f"snapshot: {len(pads)} pads, {len(segs)} traces, {len(vias)} vias -> {CACHE}")
    return {"pads": pads, "segs": segs, "vias": vias}


def pad_d(p, a, b):
    if p["round"]:
        return seg_seg_dist(a, b, (p["x"], p["y"]), (p["x"], p["y"])) - p["hx"]
    return seg_rect_dist(a, b, p["x"], p["y"], p["hx"], p["hy"])


def class_clearance(board):
    """{net: clearance_mm} from boards/<board>/netclasses.json, plus the default class's value under ''."""
    nc = json.loads((pathlib.Path("boards") / board / "netclasses.json").read_text(encoding="utf-8"))
    out = {}
    for c in nc.get("classes") or []:
        cl = c.get("clearance_mm")
        if cl is None:
            continue
        if c.get("name") == "default":
            out[""] = cl
        for n in c.get("nets") or []:
            out[n] = cl
    return out


def check(plan, geom, ncl=None):
    """ncl: {net: class clearance mm} (--board). Without it every pair is judged at the board-wide matrix,
    which is 6 mil: a TPS62933 switch-node segment 6.19 mil from the BST pin printed as a mere note while
    the pwr-buck class needs 8 (stratos2-comms-v2, 2026-10-03). With it a pair needs the LARGER of the
    matrix rule and the two nets' class clearances (a net in no class takes the default class)."""
    viol, notes = [], []
    ncl = ncl or {}
    dflt = ncl.get("", 0.0)

    def need(base, n1, n2):
        if not ncl:
            return base
        return max(base, ncl.get(n1, dflt), ncl.get(n2, dflt))

    def rec(kind, gap, rule, what):
        if gap < rule - EPS_QUANT:
            viol.append((kind, gap, rule, what))
        elif gap < rule + 0.02:
            notes.append((kind, gap, rule, what))

    for t in plan.get("traces", []):
        lay = NAME_LAYER.get(str(t.get("layer", "TOP")).upper(), 1)
        hw, net, pts = t["width"]/2, t["net"], t["points"]
        for k in range(len(pts)-1):
            a, b = tuple(pts[k]), tuple(pts[k+1])
            tag = f"{net} seg{k} {a}->{b}"
            for p in geom["pads"]:
                if p["net"] == net:
                    continue
                if not p["hole"] and p["layer"] != lay:
                    continue
                rec("track-pad", pad_d(p, a, b) - hw, need(R_TP, net, p["net"]),
                    f"{tag} vs pad({p['x']:.2f},{p['y']:.2f} {p['net'] or '-'})")
            for s in geom["segs"]:
                if s["net"] == net or s["layer"] != lay:
                    continue
                rec("track-track",
                    seg_seg_dist(a, b, s["a"], s["b"]) - hw - s["hw"], need(R_TT, net, s["net"]),
                    f"{tag} vs {s['net']} {s['a']}->{s['b']}")
            for v in geom["vias"]:
                if v["net"] == net:
                    continue
                rec("via-track",
                    seg_seg_dist(a, b, (v["x"], v["y"]), (v["x"], v["y"])) - hw - v["r"],
                    need(R_VT, net, v["net"]), f"{tag} vs via {v['net']}({v['x']:.2f},{v['y']:.2f})")

    for i, nv in enumerate(plan.get("vias", [])):
        x, y = nv["at"]
        r = nv.get("diameter", 0.6)/2
        for p in geom["pads"]:
            if p["net"] == nv["net"]:
                continue
            d = (math.hypot(x-p["x"], y-p["y"]) - p["hx"] if p["round"]
                 else pt_rect_dist(x, y, p["x"], p["y"], p["hx"], p["hy"]))
            rec("via-pad", d - r, need(R_VP, nv["net"], p["net"]), f"newvia{i}({x:.2f},{y:.2f}) vs pad {p['net'] or '-'}")
        for s in geom["segs"]:
            if s["net"] == nv["net"]:
                continue
            rec("via-track", seg_seg_dist((x, y), (x, y), s["a"], s["b"]) - r - s["hw"],
                need(R_VT, nv["net"], s["net"]), f"newvia{i} vs {s['net']}")
        for v in geom["vias"]:
            if v["net"] == nv["net"]:
                continue
            rec("via-via", math.hypot(x-v["x"], y-v["y"]) - r - v["r"], need(R_VV, nv["net"], v["net"]),
                f"newvia{i} vs via {v['net']}")
    return viol, notes


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("plan", nargs="?")
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--board", help="judge each pair at its net classes' clearance (boards/<b>/netclasses.json)")
    ap.add_argument("--max-age", type=float, default=15.0,
                    help="minutes before the cached geometry is re-read from the live board (default 15)")
    a = ap.parse_args(argv)

    # the cache is written by --snapshot, coppersnap and netconnect -- NOT by placescore or a placement write,
    # so after moving parts a gate could judge the board as it was. Say how old it is; re-read it when stale.
    import time
    age = (time.time() - CACHE.stat().st_mtime) / 60 if CACHE.exists() else None
    if a.snapshot or age is None or age > a.max_age:
        geom = snapshot()
        src = "live board (fresh read)"
    else:
        geom = json.loads(CACHE.read_text())
        src = f"{CACHE} ({age:.0f} min old; --snapshot to re-read)"
    if not a.plan:
        return 0
    plan = json.loads(pathlib.Path(a.plan).read_text(encoding="utf-8"))
    ncl = class_clearance(a.board) if a.board else None
    if not a.json:
        print(f"geometry: {src}")
        print("rules: " + (f"net-class clearance from boards/{a.board}/netclasses.json (max of the pair, "
                           f"matrix as the floor)" if ncl else "board-wide matrix only (6 mil) -- pass --board "
                           "for net-class clearance"))
    viol, notes = check(plan, geom, ncl)
    if a.json:
        print(json.dumps({"violations": viol, "marginal": notes}))
    else:
        for k, g, r, w in sorted(viol, key=lambda x: x[1])[:25]:
            print(f"FAIL {k:11s} gap {g*39.37:7.2f} mil (need {r*39.37:.1f})  {w}")
        for k, g, r, w in sorted(notes, key=lambda x: x[1])[:10]:
            print(f"note {k:11s} gap {g*39.37:7.2f} mil (rule {r*39.37:.1f})  {w}")
        print(f"\n{len(viol)} violation(s), {len(notes)} marginal")
    return 1 if viol else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
