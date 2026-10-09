#!/usr/bin/env python3
"""powervias.py -- a VIA DROP at every rail pin an inner power region serves: for each
SMD pad of the named nets that lies inside its net's Inner-layer region, find the spot
beside the pad where a via clears every foreign pad, track and via on the live board,
draw a short locked stub from the pad centre to the via and the locked via itself.  The
plane on the inner layer then feeds the pin and the router never touches the rail.

USER ASK 2026-09-18 (stratos2-comms): "power plane polygons for one of the inner layers,
available to the pins that actually need them, so there is enough budget for power".

    python powervias.py --board <b> --regions boards/<b>/power-regions-inner2.plan.json
    python powervias.py --board <b> --regions ... --apply
    python powervias.py --board <b> --regions ... --nets +3V3 --apply

Rules it applies:
- only SMD pads (a through-hole pad is already in the plane) on parts whose pad pitch is
  above --fine-pitch (default 0.65 mm): a 0.4 mm QFN pin has no room for a via beside it
  and is fed by its decap, which DOES get the via;
- the via must sit INSIDE the region polygon (margin --inset) so the pour reaches it;
- candidates: 8 directions from the pad centre, the direction away from the part's centre
  first, at a distance that clears the pad's own copper; the first that passes
  routecheck's live clearance check (pads, tracks, vias of other nets on that layer,
  same-net ignored) AND the vias/stubs already chosen in this run wins;
- the stub is a normal track segment of --stub-mil width (must lie within the net's Track
  rule envelope), so DRC credits the connection (it does not credit pad-via overlap);
- everything is created LOCKED (via lock is create()'s 9th argument; a via cannot be locked
  afterwards) and read back.

Emits a tracegen-shaped plan (.tmp/powervias-<board>.plan.json) for the record.
"""
import argparse
import re
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from edabridge import exj, preflight  # noqa: E402
import routecheck  # noqa: E402
from plancheck import R_TT, R_TP, R_VP, R_VT, R_VV, EPS_QUANT, seg_seg_dist, pt_rect_dist  # noqa: E402

MIL = 0.0254
DIRS = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)]


def point_in_poly(x, y, poly):
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


def dist_to_poly_edge(x, y, poly):
    best = 1e9
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        best = min(best, seg_seg_dist((x, y), (x, y), a, b))
    return best


def load_regions(path):
    plan = json.load(open(path, encoding="utf-8"))
    out = {}
    for p in plan.get("pours", []):
        out.setdefault(p["net"], []).append([tuple(q) for q in p["points"]])
    return out


def via_amp(dia_mm, delta_t=10.0, plating_um=25.0):
    """What ONE plated barrel carries. The conductor is the PLATING -- an annulus
    of circumference pi*drill and thickness `plating_um` (JLC plates >= 18 um,
    25 um typical) -- so a 0.3 mm drill is 0.024 mm2, about a 20 mil trace, and
    IPC-2221's internal k gives ~0.9 A at dT 10 C. This is the conservative end
    and it is the one to design to: the drop from a pad to a plane is almost
    always the thinnest link on a power net, and nothing else measures it."""
    drill = max(dia_mm - 0.3, 0.2)
    area_mil2 = (math.pi * drill * (plating_um / 1000.0)) / (MIL ** 2)
    return 0.024 * (delta_t ** 0.44) * (area_mil2 ** 0.725)


def budget_amps(path, factor):
    """pad -> the current its drop must carry, x the safety factor. RMS where the
    budget gives one (heating is an RMS question), else the peak."""
    if not path or not os.path.exists(path):
        return {}
    b = json.load(open(path, encoding="utf-8"))
    need = {}
    for net, spec in (b.get("nets") or {}).items():
        for pth in spec.get("paths") or []:
            amps = pth.get("A_rms", pth.get("A") or 0.0)
            if pth.get("by") == "trace":
                continue
            for nm in (pth.get("from"), pth.get("to")):
                if nm:
                    need[nm] = max(need.get(nm, 0.0), amps * factor)
    return need


def via_ok(x, y, r, net, geom, extra):
    """Clearance of a via at (x,y) radius r against every foreign object."""
    for p in geom["pads"]:
        if p["net"] == net:
            continue
        d = (math.hypot(x - p["x"], y - p["y"]) - p["hx"] if p["round"]
             else pt_rect_dist(x, y, p["x"], p["y"], p["hx"], p["hy"]))
        if d - r < R_VP - EPS_QUANT:
            return False, f"pad {p['net'] or '-'}"
    for s in geom["segs"] + extra["segs"]:
        if s["net"] == net:
            continue
        if seg_seg_dist((x, y), (x, y), s["a"], s["b"]) - r - s["hw"] < R_VT - EPS_QUANT:
            return False, f"track {s['net']}"
    for v in geom["vias"] + extra["vias"]:
        if v["net"] == net:
            continue
        if math.hypot(x - v["x"], y - v["y"]) - r - v["r"] < R_VV - EPS_QUANT:
            return False, f"via {v['net']}"
    # hole-to-hole with same-net vias too (drill spacing), 0.3 mm
    for v in extra["vias"]:
        if math.hypot(x - v["x"], y - v["y"]) < 2 * r + 0.3:
            return False, "own via too close"
    return True, ""


def stub_ok(a, b, hw, net, lay, geom, extra):
    for p in geom["pads"]:
        if p["net"] == net or (not p["hole"] and p["layer"] != lay):
            continue
        if routecheck.pad_d(p, a, b) - hw < R_TP - EPS_QUANT:
            return False, f"pad {p['net'] or '-'}"
    for s in geom["segs"] + extra["segs"]:
        if s["net"] == net or s["layer"] != lay:
            continue
        if seg_seg_dist(a, b, s["a"], s["b"]) - hw - s["hw"] < R_TT - EPS_QUANT:
            return False, f"track {s['net']}"
    for v in geom["vias"] + extra["vias"]:
        if v["net"] == net:
            continue
        if seg_seg_dist(a, b, (v["x"], v["y"]), (v["x"], v["y"])) - hw - v["r"] < R_VT - EPS_QUANT:
            return False, f"via {v['net']}"
    return True, ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--regions", required=True, help="coppergen plan with the inner pours")
    ap.add_argument("--nets", help="comma list (default: every net in the regions plan)")
    ap.add_argument("--fine-pitch", type=float, default=0.65)
    ap.add_argument("--via", default="0.6/0.3", help="diameter/drill mm")
    ap.add_argument("--stub-mil", type=float, default=12.0)
    ap.add_argument("--inset", type=float, default=0.5, help="via must be this far inside the region, mm")
    ap.add_argument("--only", action="append", default=[], help="DES.PIN -- only these pads; repeatable")
    ap.add_argument("--margin", type=float, default=0.05, help="extra clearance on top of the DRC matrix, mm")
    ap.add_argument("--testpoints", action="store_true",
                    help="also drop vias at Test-Point* pads (default: skipped -- test points are wired LAST, owner 2026-09-19)")
    ap.add_argument("--budget", help="power-budget.json: size each drop to the "
                                     "current that terminal actually carries")
    ap.add_argument("--margin", dest="margin", type=float, default=0.05,
                    help=argparse.SUPPRESS) if False else None
    ap.add_argument("--factor", type=float, default=1.25,
                    help="margin on the budget current when sizing a drop. USER "
                         "DIRECTIVE 2026-09-19: 20-30 %% is the budget, not 100 %% "
                         "-- a terminal should not run at its rating, and it should "
                         "not carry four times what it needs either")
    ap.add_argument("--top-up", action="store_true",
                    help="with --budget: ADD vias at terminals whose existing drop "
                         "is below the sized requirement, instead of skipping them")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)

    dia, drill = (float(v) for v in a.via.split("/"))
    r = dia / 2
    regions = load_regions(a.regions)
    nets = a.nets.split(",") if a.nets else list(regions)
    snap = json.load(open(os.path.join(ROOT, "boards", a.board, f"{a.board}.snapshot.json"), encoding="utf-8"))
    preflight()
    geom = routecheck.snapshot()
    geom["fills"] = exj("""const M = 0.0254; const out = [];
for (const f of await eda.pcb_PrimitiveFill.getAll()) {
  let src = null; try { src = f.getState_ComplexPolygon().getSource(); } catch (e) { continue; }
  const xs = [], ys = [];
  for (let i = 0; i < src.length - 1; i++) {
    if (typeof src[i] === 'number' && typeof src[i + 1] === 'number') { xs.push(src[i] * M); ys.push(src[i + 1] * M); i++; }
  }
  if (!xs.length) continue;
  out.push({net: f.getState_Net() || '', cx: (Math.max(...xs) + Math.min(...xs)) / 2,
            cy: (Math.max(...ys) + Math.min(...ys)) / 2,
            hx: (Math.max(...xs) - Math.min(...xs)) / 2, hy: (Math.max(...ys) - Math.min(...ys)) / 2});
}
return out;""", timeout=120)
    extra = {"segs": [], "vias": []}
    hw = a.stub_mil * MIL / 2
    need = budget_amps(a.budget or os.path.join(ROOT, "boards", a.board,
                                                "power-budget.json"), a.factor)
    per_via = via_amp(dia)
    if need:
        print(f"sizing drops from the power budget: one {dia} mm via carries "
              f"{per_via:.2f} A, safety factor {a.factor}")

    plan = {"name": f"powervias {a.board}", "traces": [], "vias": []}
    rows = []
    for comp in snap["components"]:
        pads = comp["pads"]
        pts = [tuple(p["at_mm"]) for p in pads]
        pitch = None
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d = math.dist(pts[i], pts[j])
                if d > 0.05 and (pitch is None or d < pitch):
                    pitch = d
        fine = pitch is not None and pitch <= a.fine_pitch and len(pads) >= 8
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        testpoint = bool(re.search(r"test.?point", comp.get("footprint_name") or "", re.I))
        for p in pads:
            net = p.get("net")
            if net not in nets or net not in regions:
                continue
            if a.only and f"{comp['des']}.{p['n']}" not in a.only:
                continue
            if testpoint and not a.testpoints and not a.only:
                # a probe pad is not a load: it is wired LAST, after every real
                # net, never in a power pass (owner, 2026-09-19)
                rows.append((comp["des"], p["n"], net, "test point: wired last (--testpoints to include)", None))
                continue
            px, py = p["at_mm"]
            # a pad that already has a via drop (same-net via within 2 mm with a
            # stub from this pad) is done: re-runs must not double it
            key = f"{comp['des']}.{p['n']}"
            # "within 2 mm of the pad CENTRE" misses the drop beside a big pad:
            # a 6.3 mm electrolytic's via sits 2.24 mm out and read as no drop,
            # which proposed a second via on top of the first (2026-09-19).
            gq = min(geom["pads"], key=lambda q: math.hypot(q["x"] - px, q["y"] - py))
            ghx, ghy = ((gq["hx"], gq["hy"])
                        if math.hypot(gq["x"] - px, gq["y"] - py) < 0.05
                        else (p["w_mm"] / 2, p["h_mm"] / 2))
            reach = max(2.0, math.hypot(ghx, ghy) + 1.0)
            # NEAR IS NOT CONNECTED. A neighbouring cap's drop 1.6 mm away made
            # this pad read as "already sized" while it had no drop at all and
            # the DRC listed it open (L1.2, 2026-09-19). Count a via only if a
            # stub joins it to this pad, or it sits inside this pad's own tab.
            def _joined(v):
                return any(s["net"] == net
                           and ((math.dist(s["a"], (px, py)) < 0.12
                                 and math.hypot(s["b"][0] - v["x"], s["b"][1] - v["y"]) < 0.12)
                                or (math.dist(s["b"], (px, py)) < 0.12
                                    and math.hypot(s["a"][0] - v["x"], s["a"][1] - v["y"]) < 0.12))
                           for s in geom["segs"])
            have = [v for v in geom["vias"]
                    if v["net"] == net and math.hypot(v["x"] - px, v["y"] - py) < reach
                    and _joined(v)]
            # A TAB's vias hang off no stub and the far one sits outside any
            # sane radius: count every same-net via inside a same-net FILL that
            # touches this pad, or the top-up adds a third 0.15 mm from the
            # second and the DRC reports hole-to-hole (it did, twice).
            for f in geom.get("fills", []):
                if f["net"] != net:
                    continue
                if (abs(f["cx"] - px) > f["hx"] + ghx + 0.4
                        or abs(f["cy"] - py) > f["hy"] + ghy + 0.4):
                    continue
                for v in geom["vias"]:
                    if (v["net"] == net and v not in have
                            and abs(v["x"] - f["cx"]) <= f["hx"] + 0.1
                            and abs(v["y"] - f["cy"]) <= f["hy"] + 0.1):
                        have.append(v)
            drops = [v for v in have
                     if any(s["net"] == net and math.dist(s["a"], (px, py)) < 0.05
                            and math.dist(s["b"], (v["x"], v["y"])) < 0.05
                            for s in geom["segs"])]
            want_a = need.get(key, 0.0)
            # HOW MANY vias this terminal needs, not "one". The pad-to-plane hop
            # is the thinnest link on a power net: a 2 mm SMA pad joined to the
            # plane by ONE 0.3 mm via is a 0.9 A connection behind a 5 A pad
            # (user, 2026-09-19, pointing at the USB ORing diode).
            want_n = max(1, math.ceil(want_a / per_via)) if want_a else 1
            if drops and (not a.top_up or len(have) >= want_n):
                rows.append((comp["des"], p["n"], net,
                             f"already has {len(have)} via(s)"
                             + (f", {len(have) * per_via:.2f} A >= {want_a:.2f} A needed"
                                if want_a else ""), None))
                continue
            add_n = max(0, want_n - len(have)) if a.top_up else want_n
            if add_n <= 0:
                rows.append((comp["des"], p["n"], net, "already sized", None))
                continue
            polys = regions[net]
            # the VIA has to land in the region, not the pad: a pad 0.4 mm past
            # the region edge is still served by a via dropped on the inside
            if not any(dist_to_poly_edge(px, py, poly) < 3.0 or point_in_poly(px, py, poly) for poly in polys):
                rows.append((comp["des"], p["n"], net, "OUTSIDE region (> 3 mm): route it", None))
                continue
            if fine:
                rows.append((comp["des"], p["n"], net, f"fine pitch {pitch:.2f} mm: fed by its decap", None))
                continue
            # is it a through-hole pad? routecheck geom has hole flag by position
            th = any(g["hole"] and abs(g["x"] - px) < 0.05 and abs(g["y"] - py) < 0.05 for g in geom["pads"])
            if th:
                rows.append((comp["des"], p["n"], net, "through-hole: in the plane already", None))
                continue
            # pad half-extents from routecheck's live geometry, which applies the
            # part's rotation; the snapshot's w/h are footprint-local and a 90 deg
            # part would put the via ON its own pad (U6.2 did, first dry run)
            g = min(geom["pads"], key=lambda q: math.hypot(q["x"] - px, q["y"] - py))
            if math.hypot(g["x"] - px, g["y"] - py) < 0.05:
                hx, hy = g["hx"], g["hy"]
            else:
                hx, hy = p["w_mm"] / 2, p["h_mm"] / 2
            # direction preference: away from the part centre first
            ax, ay = px - cx, py - cy
            dirs = sorted(DIRS, key=lambda d: -(d[0] * ax + d[1] * ay) / (math.hypot(*d) or 1))
            # A wide pad deserves a wide stub: a 12 mil neck out of a 2 mm pad is
            # the same defect one size down. Use most of the pad's own width,
            # bounded by what the clearance check will accept.
            stub_hw = max(hw, min(hx, hy) * 0.8)
            # THE STUB LIVES ON THE PAD'S OWN LAYER. Every stub used to be drawn
            # on TOP: for a bottom-side pad that joins the via to nothing (the
            # via clears the pad), so the pad was never fed (stratos2-pdb
            # 2026-10-08: 31 of 91 stubs sat over bottom-side pads).
            lay = 2 if comp.get("layer") == 2 else 1
            # via_ok only rejects FOREIGN copper -- a same-net via is not a
            # clearance error, so without this the top-up cheerfully proposes a
            # second via on top of the first (6 of 7 did, 2026-09-19).
            placed, reasons = [(v["x"], v["y"]) for v in have], []
            pre = len(placed)
            # spread the extra vias along the pad, not stacked on one spot
            offsets = [0.0]
            if add_n > 1:
                span = max(hx, hy)
                offsets = [(-span + 2 * span * i / (add_n - 1)) * 0.75
                           for i in range(add_n)] if add_n > 1 else [0.0]
            for dx, dy in dirs:
                L = math.hypot(dx, dy)
                ux, uy = dx / L, dy / L
                sx, sy = -uy, ux                      # along the pad, across the exit
                ext = abs(ux) * hx + abs(uy) * hy
                for off in offsets:
                    if len(placed) - pre >= add_n:
                        break
                    # reach further out too: on a top-up the natural spot is
                    # taken by the FIRST via, and a second one stacked along
                    # the same exit is better than none.
                    for extra_d in (0.0, 0.15, 0.3, 0.5, 0.8, 1.2):
                        d = ext + r + R_VP + a.margin + extra_d
                        vx, vy = px + ux * d + sx * off, py + uy * d + sy * off
                        if not any(point_in_poly(vx, vy, pp)
                                   and dist_to_poly_edge(vx, vy, pp) >= a.inset for pp in polys):
                            reasons.append("outside region")
                            continue
                        if any(math.hypot(vx - qx, vy - qy) < dia + R_VV
                               for qx, qy in placed):
                            continue
                        ok, why = via_ok(vx, vy, r, net, geom, extra)
                        if not ok:
                            reasons.append(why)
                            continue
                        # via_ok judges FOREIGN copper; hole-to-hole is net-blind
                        if any(math.hypot(vx - w["x"], vy - w["y"]) - r - w["r"]
                               < R_VV - EPS_QUANT for w in geom["vias"]):
                            reasons.append("hole-to-hole with a same-net via")
                            continue
                        w = stub_hw
                        ok2, why2 = stub_ok((px, py), (vx, vy), w, net, lay, geom, extra)
                        if not ok2:
                            w = hw                    # fall back to the thin stub
                            ok2, why2 = stub_ok((px, py), (vx, vy), w, net, lay, geom, extra)
                        if not ok2:
                            reasons.append("stub: " + why2)
                            continue
                        placed.append((vx, vy))
                        extra["vias"].append({"net": net, "x": vx, "y": vy, "r": r})
                        extra["segs"].append({"net": net, "layer": lay, "a": (px, py),
                                              "b": (vx, vy), "hw": w})
                        plan["vias"].append({"net": net, "at": [round(vx, 4), round(vy, 4)],
                                             "drill": drill, "diameter": dia})
                        plan["traces"].append({"net": net, "layer": "BOTTOM" if lay == 2 else "TOP",
                                               "width": round(w * 2, 4),
                                               "points": [[round(px, 4), round(py, 4)],
                                                          [round(vx, 4), round(vy, 4)]]})
                        break
                if len(placed) - pre >= add_n:
                    break
            new_vias = placed[pre:]
            if not new_vias:
                rows.append((comp["des"], p["n"], net, "NO SPOT: " + ", ".join(sorted(set(reasons))[:3]), None))
                continue
            total = len(placed) * per_via
            note = (f"{len(new_vias)} new via(s) at " +
                    ", ".join(f"({vx:.2f},{vy:.2f})" for vx, vy in new_vias[:3]) +
                    (f" [+{pre} existing]" if pre else ""))
            if want_a:
                note += f" = {total:.2f} A vs {want_a:.2f} A needed"
                if len(new_vias) < add_n:
                    note += f"  <-- only {len(new_vias)} of {add_n} fitted"
            rows.append((comp["des"], p["n"], net, note, new_vias[0]))

    by_net = {}
    for des, n, net, note, found in rows:
        by_net.setdefault(net, []).append((des, n, note, found))
    for net in nets:
        items = by_net.get(net, [])
        got = sum(1 for _, _, _, f in items if f)
        print(f"\n== {net}: {got} via drop(s) of {len(items)} pad(s)")
        for des, n, note, f in items:
            print(f"   {des + '.' + str(n):10} {note}")
    tmp = os.path.join(ROOT, ".tmp", f"powervias-{a.board}.plan.json")
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    json.dump(plan, open(tmp, "w", encoding="utf-8"), indent=1)
    print(f"\n{len(plan['vias'])} vias + {len(plan['traces'])} stubs -> {tmp}")
    if not a.apply:
        print("dry run -- add --apply to create (locked)")
        return 0
    if not plan["vias"]:
        return 0

    from coppergen import checkpoint
    ck = checkpoint(f"powervias {a.board}")
    print(f"checkpoint {ck}" if ck else "NO CHECKPOINT (preview server down) -- aborting")
    if not ck:
        return 1
    items = [(t["net"], t["points"][0][0] / MIL, t["points"][0][1] / MIL, t["points"][1][0] / MIL, t["points"][1][1] / MIL,
              t["width"] / MIL, v["at"][0] / MIL, v["at"][1] / MIL, drill / MIL, dia / MIL,
              2 if t.get("layer") == "BOTTOM" else 1)
             for t, v in zip(plan["traces"], plan["vias"])]
    res = exj("""const items=%s; const out={seg:0, via:0, fails:[]};
for (const [net,x1,y1,x2,y2,w,vx,vy,hole,d,lay] of items) {
  try { const s=await eda.pcb_PrimitiveLine.create(net, lay, x1, y1, x2, y2, w, true); if(s) out.seg++; else out.fails.push('seg '+net); } catch(e){ out.fails.push('seg '+net+': '+e.message); }
  try { const v=await eda.pcb_PrimitiveVia.create(net, vx, vy, hole, d, undefined, null, null, true); if(v) out.via++; else out.fails.push('via '+net); } catch(e){ out.fails.push('via '+net+': '+e.message); }
}
await new Promise(r=>setTimeout(r,800));
const vs=await eda.pcb_PrimitiveVia.getAll(); out.vias_on_board=vs.length; out.locked=vs.filter(v=>v.primitiveLock).length;
return JSON.stringify(out);""" % json.dumps(items), timeout=300)
    print(f"created: {res.get('seg')} stubs, {res.get('via')} vias; fails {res.get('fails')}; "
          f"vias on board {res.get('vias_on_board')} ({res.get('locked')} locked)")
    return 1 if res.get("fails") else 0


if __name__ == "__main__":
    sys.exit(main())
