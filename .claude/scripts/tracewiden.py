#!/usr/bin/env python3
"""tracewiden.py -- DIFFERENT WIDTHS WITHIN ONE NET: widen a routed net segment by
segment to a target width wherever the live board's clearances allow, and leave the
rest at what it is.  The result is the taper a router never draws: a fat trunk from
the source that necks only where a fine-pitch pad or a neighbour forces it.

USER ASK 2026-09-18 (stratos2-comms): "order out certain sections with a wider trace
within the same net ... taking out power with a thick wire from the source, and then it
branches off into smaller wires that get into the destinations."

In EasyEDA every track segment carries its OWN lineWidth; the net's Track rule is only
the {min, default, max} envelope DRC accepts.  The built-in router routes a net at ONE
width and necks the whole run to its narrowest pin (VREG_LX came out 8 mil over 5 mm
from a 16 mil tier), so this is the pass that follows it.

    python tracewiden.py --net VREG_LX --width 16              # dry run: per-segment verdicts
    python tracewiden.py --net VREG_LX --width 16 --apply      # write, read back, DRC
    python tracewiden.py --net +1V1 --width 16 --min 8 --apply
    python tracewiden.py --net +5V --width 40 --near U6.2:12   # 12 mil within 1.5 mm of U6 pin 2
    python tracewiden.py --net +5V --width 40 --steps 40,32,24,16,12

For each segment of the net: try the target width; if the segment then sits closer than
the DRC matrix allows to any FOREIGN pad, track or via on its layer (routecheck's live
geometry, same-net copper ignored), step down through --steps until it passes; never
below its current width or below --min.  The widened segment keeps its endpoints, so
connectivity is untouched; a step between two widths is legal (round-ended segments
overlap at the joint).  --near DES.PIN:MIL caps the width within --near-mm of that pad
(a pad you want entered thin regardless of clearance).  Locked segments are unlocked
for the write and re-locked; every width is read back, and pcb_Drc.check runs after.
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from edabridge import ex, exj, preflight  # noqa: E402
import routecheck  # noqa: E402
from plancheck import R_TT, R_TP, R_VT, EPS_QUANT, seg_seg_dist  # noqa: E402

MIL = 0.0254


def net_segments(net):
    return exj("""const ls=await eda.pcb_PrimitiveLine.getAll();
return JSON.stringify((ls||[]).filter(l=>l.net===%s).map(l=>[l.primitiveId,l.layer,l.startX,l.startY,l.endX,l.endY,l.lineWidth,!!l.primitiveLock]));"""
               % json.dumps(net), timeout=90) or []


def pad_lookup(des, pin):
    return exj("""const ps=await eda.pcb_PrimitivePad.getAll(); for(const p of ps){ if(p.primitiveId && false){} }
const cs=await eda.pcb_PrimitiveComponent.getAll(); const c=(cs||[]).find(x=>x.designator===%s); if(!c) return null;
const pins=await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId); const q=(pins||[]).find(p=>String(p.padNumber)===%s);
return q? JSON.stringify([q.x,q.y]) : null;""" % (json.dumps(des), json.dumps(str(pin))), timeout=60)


def worst_gap(seg, hw_mm, geom, net, lay):
    """Smallest (gap - rule) over every foreign object on the segment's layer."""
    a, b = seg
    worst, what = 1e9, ""
    for p in geom["pads"]:
        if p["net"] == net or (not p["hole"] and p["layer"] != lay):
            continue
        g = routecheck.pad_d(p, a, b) - hw_mm - R_TP
        if g < worst:
            worst, what = g, f"pad {p['net'] or '-'} ({p['x']:.2f},{p['y']:.2f})"
    for s in geom["segs"]:
        if s["net"] == net or s["layer"] != lay:
            continue
        g = seg_seg_dist(a, b, s["a"], s["b"]) - hw_mm - s["hw"] - R_TT
        if g < worst:
            worst, what = g, f"track {s['net']}"
    for v in geom["vias"]:
        if v["net"] == net:
            continue
        g = seg_seg_dist(a, b, (v["x"], v["y"]), (v["x"], v["y"])) - hw_mm - v["r"] - R_VT
        if g < worst:
            worst, what = g, f"via {v['net']}"
    return worst, what


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--net", required=True)
    ap.add_argument("--width", type=float, required=True, help="target width, MIL")
    ap.add_argument("--min", type=float, default=0.0, help="never go below this width, MIL (default: keep current)")
    ap.add_argument("--steps", help="comma list of fallback widths in MIL, widest first (default: target,20,16,12,10)")
    ap.add_argument("--near", action="append", default=[],
                    help="DES.PIN:MIL -- cap the width to MIL within --near-mm of that pad; repeatable")
    ap.add_argument("--near-mm", type=float, default=1.5)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--no-drc", action="store_true")
    a = ap.parse_args(argv)

    preflight()
    geom = routecheck.snapshot()          # live pads / tracks / vias, mm
    segs = net_segments(a.net)
    if not segs:
        print(f"no track segments on net {a.net}")
        return 1
    steps = [float(s) for s in a.steps.split(",")] if a.steps else [a.width, 20, 16, 12, 10]
    steps = sorted({w for w in steps if w <= a.width}, reverse=True)
    caps = []
    for spec in a.near:
        ref, w = spec.split(":")
        des, pin = ref.split(".")
        at = pad_lookup(des, pin)
        if not at:
            print(f"--near {spec}: pad not found"); return 1
        caps.append((at[0] * MIL, at[1] * MIL, float(w), f"{des}.{pin}"))

    plan, total_before, total_after = [], 0.0, 0.0
    print(f"{a.net}: {len(segs)} segment(s); target {a.width:g} mil, steps {steps}\n")
    print(f"  {'seg':4} {'layer':6} {'len mm':7} {'now':>5} {'new':>5}  limit")
    for i, (pid, layer, x1, y1, x2, y2, w, locked) in enumerate(segs):
        seg = ((x1 * MIL, y1 * MIL), (x2 * MIL, y2 * MIL))
        L = math.dist(*seg)
        cap_w, cap_why = a.width, ""
        for cx, cy, cw, name in caps:
            if seg_seg_dist(seg[0], seg[1], (cx, cy), (cx, cy)) <= a.near_mm and cw < cap_w:
                cap_w, cap_why = cw, f"--near {name}"
        chosen, why = w, "kept"
        for cand in steps:
            if cand > cap_w or cand <= w or cand < a.min:
                continue
            gap, what = worst_gap(seg, cand * MIL / 2, geom, a.net, layer)
            if gap >= -EPS_QUANT:
                chosen, why = cand, ("clear" if cand == a.width else f"stepped down: {what} at {a.width:g}")
                break
            why = f"blocked at {cand:g}: {what} ({gap / MIL:+.1f} mil)"
        if cap_why and chosen >= cap_w:
            why = cap_why
        total_before += L * w
        total_after += L * chosen
        plan.append((pid, w, chosen, locked))
        print(f"  {i:4} {routecheck.LAYER_NAME.get(layer, layer):6} {L:7.2f} {w:5.1f} {chosen:5.1f}  {why}")
    n_ch = sum(1 for _, w, c, _ in plan if c != w)
    Ltot = sum(math.dist((x1 * MIL, y1 * MIL), (x2 * MIL, y2 * MIL)) for _, _, x1, y1, x2, y2, _, _ in segs) or 1e-9
    print(f"\n{n_ch}/{len(plan)} segment(s) widen; length-weighted mean width "
          f"{total_before / Ltot:.1f} -> {total_after / Ltot:.1f} mil over {Ltot:.1f} mm")
    if not a.apply:
        print("dry run -- add --apply to write")
        return 0
    if not n_ch:
        return 0

    changes = [(pid, c, locked) for pid, w, c, locked in plan if c != w]
    r = exj("""const ch=%s; const out={ok:0, fail:[]};
for(const [id,w,locked] of ch){ try{
  if(locked) await eda.pcb_PrimitiveLine.modify(id,{primitiveLock:false});
  const r=await eda.pcb_PrimitiveLine.modify(id,{lineWidth:w});
  if(locked) await eda.pcb_PrimitiveLine.modify(id,{primitiveLock:true});
  if(r) out.ok++; else out.fail.push(id);
}catch(e){ out.fail.push(id+':'+e.message); } }
await new Promise(r=>setTimeout(r,600));
const back=(await eda.pcb_PrimitiveLine.getAll()).filter(l=>l.net===%s);
out.readback=back.map(l=>[l.primitiveId,l.lineWidth,!!l.primitiveLock]);
return JSON.stringify(out);""" % (json.dumps(changes), json.dumps(a.net)), timeout=180)
    by = {pid: (w, lk) for pid, w, lk in r.get("readback", [])}
    bad = [(pid, c, by.get(pid)) for pid, c, _ in changes if not by.get(pid) or abs(by[pid][0] - c) > 0.05]
    print(f"\nmodify: {r.get('ok')} ok, {len(r.get('fail', []))} failed; read back "
          f"{len(changes) - len(bad)}/{len(changes)} at the new width"
          + (f"; MISMATCH {bad[:5]}" if bad else ""))
    if not a.no_drc:
        d = exj("const r=await eda.pcb_Drc.check(false,false,true); return JSON.stringify((r||[]).map(c=>[c.name,c.count||((c.list||[]).length)]));",
                timeout=240) or []
        other = [(n, c) for n, c in d if n != "Connection Error"]
        print("DRC:", ", ".join(f"{n} {c}" for n, c in d) or "clean",
              "" if not other else "  <-- non-connection categories present, inspect")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
