#!/usr/bin/env python3
"""routability.py -- WIDTH-AWARE placement gate: will the copper physically fit?

placescore.py answers "is this placement legal and short?" -- courtyard overlap,
HPWL, MST crossings, RUDY. None of those know how WIDE the nets are, so a
placement can score well and still be unroutable the moment the net classes
assign 20 mil to a rail that has to get past a row of 0402s. That is the gap
this closes, and it is why widths belong BEFORE placement in the pipeline, not
after: the widths are a constraint the placement has to satisfy.

Two checks, both read from boards/<b>/netclasses.json so they use THIS board's
real per-net widths and its real track-track clearance.

  CUT LINE   The rigorous one. Sweep a line across the board. Any net with pads
             on both sides MUST cross it -- no placement or router cleverness
             avoids that. Demand = sum of (width + clearance) over those nets.
             Supply = the line's free length x the number of routing layers.
             demand > supply is not "congested", it is arithmetically
             impossible, and it stays impossible however long the router runs.
             (Classic bisection / cut-line congestion analysis.)

  ESCAPE     Per component: every net on the part has to leave it, so it needs
             sum(width + clearance) millimetres of perimeter. Supply is the
             courtyard ring that is not covered by a neighbour's courtyard.
             Catches the part that is walled in by its own decoupling.

Geometry (pads, courtyards) is taken from placescore/pcbmetrics so there is one
implementation of "where is this part and how big is it", not three.

  python routability.py --board <b>
  python routability.py --board <b> --layers 2 --top 15
  python routability.py --board <b> --from snap.json     # offline
  python routability.py --board <b> --json

Exit 0 if every cut and every part is within budget, 1 otherwise.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import placescore as _ps  # noqa: E402
from edabridge import ex, preflight  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MIL = 0.0254
# A net on more pads than this is a distributed rail. It is delivered by a pour
# or by many short spurs, not by one wire crossing the board, so charging it a
# full width at every cut would swamp the arithmetic.
PLANE_PADS = 40
# Fraction of a cut's free length a global router can realistically use. Real
# routers never achieve 100%: vias, pin escapes and detours eat the rest.
# 0.70 is the usual planning figure; reported alongside the raw number so the
# assumption is visible rather than baked in.
UTILISATION = 0.70


def width_table(cfg):
    """{net: width_mm} from this board's own tier assignments."""
    # two schemas: the EasyEDA-era {"router_tiers": {"tiers": {...}}, "net_tier": {net: tier}}
    # and the KiCad boards' {"router_tiers": {tier: {...}}, "classes": [{name, width_mm, nets}]}.
    # The second crashed here with KeyError('tiers') and this gate had never run on the comms
    # board (log 37, closed 2026-09-16).
    rt = cfg.get("router_tiers") or {}
    tiers = rt.get("tiers") if isinstance(rt.get("tiers"), dict) else {k: v for k, v in rt.items() if not k.startswith("_")}
    out = {}
    for net, tier in (cfg.get("net_tier") or {}).items():
        t = tiers.get(tier)
        if t:
            out[net] = t["default_mil"] * MIL
    for c in cfg.get("classes") or []:
        w = c.get("width_mm") or (c.get("width_mil") or 0) * MIL
        for net in c.get("nets") or []:
            out.setdefault(net, w)
    return out


def _board_record_box():
    """[x0,y0,x1,y1] mm from the document's BOARD record, or None."""
    try:
        raw = ex("""
const NL=String.fromCharCode(10);
for(const L of (await eda.sys_FileManager.getDocumentSource()).split(NL)){
  const k=L.indexOf('||'); if(k<0) continue; let h=null;
  try{ h=JSON.parse(L.slice(0,k)); }catch(e){ continue; }
  if(h.type!=='BOARD') continue;
  let v=L.slice(k+2); if(v.charAt(v.length-1)==='|') v=v.slice(0,-1);
  return v;
}
return '';""", timeout=120)
        if not raw:
            return None
        path = (json.loads(raw).get("path") or [None])[0]
        if not path or path[0] != "R":
            return None
        x, y, w, h = path[1], path[2], path[3], path[4]
        return [min(x, x + w) * MIL, min(y, y - h) * MIL,
                max(x, x + w) * MIL, max(y, y - h) * MIL]
    except Exception:
        return None


def board_box(snap, courts):
    """Board extent: the outline if placescore found one, else the parts."""
    segs = snap.get("outline_segments_mm") or []
    if segs:
        xs = [v for s in segs for v in (s[0], s[2])]
        ys = [v for s in segs for v in (s[1], s[3])]
        return min(xs), min(ys), max(xs), max(ys), "outline"
    box = snap.get("outline_box_mm")
    if box:
        return box[0], box[1], box[2], box[3], "BOARD record"
    xs = [v for b, _ in courts.values() for v in (b[0], b[2])]
    ys = [v for b, _ in courts.values() for v in (b[1], b[3])]
    return min(xs), min(ys), max(xs), max(ys), "component extent (no outline)"


def cut_lines(snap, courts, widths, clr, layers, ncuts, axis):
    """Sweep `ncuts` lines along `axis` and cost each one."""
    x0, y0, x1, y1, _ = board_box(snap, courts)
    lo, hi = (x0, x1) if axis == "V" else (y0, y1)
    span = (y1 - y0) if axis == "V" else (x1 - x0)
    k = 0 if axis == "V" else 1

    netpads = collections.defaultdict(list)
    allpads = []
    for c in snap["components"]:
        for p in c["pads"]:
            allpads.append((p["at_mm"][0], p["at_mm"][1],
                            p["w_mm"] / 2, p["h_mm"] / 2))
            if p["net"]:
                netpads[p["net"]].append((p["at_mm"][0], p["at_mm"][1]))

    rows = []
    for i in range(1, ncuts):
        pos = lo + (hi - lo) * i / ncuts
        demand, crossing = 0.0, []
        for net, pts in netpads.items():
            if len(pts) > PLANE_PADS:
                continue
            v = [q[k] for q in pts]
            if min(v) < pos < max(v):
                demand += widths.get(net, 10 * MIL) + clr
                crossing.append(net)
        # free length: the cut minus the pads it runs into (a pad blocks its own
        # layer, and a through-hole pad blocks all of them; treated uniformly
        # here, which is the conservative direction)
        blocked = 0.0
        for px, py, hx, hy in allpads:
            if axis == "V":
                if px - hx <= pos <= px + hx:
                    blocked += 2 * hy
            else:
                if py - hy <= pos <= py + hy:
                    blocked += 2 * hx
        free = max(span - blocked, 0.0)
        supply = free * layers
        rows.append({"axis": axis, "pos_mm": pos, "nets": len(crossing),
                     "demand_mm": demand, "free_mm": free,
                     "supply_mm": supply,
                     "ratio": demand / supply if supply > 1e-9 else 999.0,
                     "ratio_util": (demand / (supply * UTILISATION)
                                    if supply > 1e-9 else 999.0),
                     "worst": sorted(crossing,
                                     key=lambda n: -widths.get(n, 10 * MIL))[:6]})
    return rows


def escape(snap, courts, widths, clr, ring, shapes=None):
    rows = []
    boxes = {d: b for d, (b, _) in courts.items()}
    shapes = shapes or {}
    try:
        from shapely.geometry import Point as _Pt
    except ImportError:                                # pragma: no cover
        _Pt = None
    for c in snap["components"]:
        nets = sorted({p["net"] for p in c["pads"] if p["net"]})
        nets = [n for n in nets]
        if not nets or c["des"] not in boxes:
            continue
        demand = sum(widths.get(n, 10 * MIL) + clr for n in nets)
        bx = boxes[c["des"]]
        hx, hy = (bx[2] - bx[0]) / 2 + ring, (bx[3] - bx[1]) / 2 + ring
        cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
        per = 4 * (hx + hy)
        NS, blocked = 200, 0
        for s in range(NS):
            t = s / NS * per
            if t < 2 * hx:
                px, py = cx - hx + t, cy - hy
            elif t < 2 * hx + 2 * hy:
                px, py = cx + hx, cy - hy + (t - 2 * hx)
            elif t < 4 * hx + 2 * hy:
                px, py = cx + hx - (t - 2 * hx - 2 * hy), cy + hy
            else:
                px, py = cx - hx, cy + hy - (t - 4 * hx - 2 * hy)
            for d2, ob in boxes.items():
                if d2 == c["des"]:
                    continue
                # NO extra clearance here. The courtyard already carries the
                # --margin allowance (0.25 mm each side by default), so adding
                # the track-track clearance on top double-counts it. With the
                # double count this reported 5 parts "WALLED IN" on a board
                # where every one of them measured >= 0.507 mm of clear gap
                # (one 8 mil trace + two clearances) on at least one side.
                if not (ob[0] <= px <= ob[2] and ob[1] <= py <= ob[3]):
                    continue
                # The box is the broad phase only. A part legitimately placed
                # in the free corner of a ROUND neighbour is inside that
                # neighbour's bounding box and outside its body -- reporting
                # it "WALLED IN" (R_PPS_STK: 0% ring open, sitting 2.0 mm
                # clear of BT1's disc) is the bbox lying, not congestion.
                g = shapes.get(d2)
                if g is not None and _Pt is not None and not g.covers(
                        _Pt(px, py)):
                    continue
                blocked += 1
                break
        supply = per * (1 - blocked / NS)
        rows.append({"des": c["des"], "nets": len(nets),
                     "demand_mm": demand, "supply_mm": supply,
                     "open_pct": 100 * (1 - blocked / NS),
                     "ratio": demand / supply if supply > 1e-6 else 999.0,
                     "lock": c.get("lock", False)})
    rows.sort(key=lambda r: -r["ratio"])
    return rows


def ratsnest(snap, widths):
    """MST edges per net, tagged with the components they touch."""
    padof = {}
    netpads = collections.defaultdict(list)
    for c in snap["components"]:
        for p in c["pads"]:
            if not p["net"]:
                continue
            xy = (p["at_mm"][0], p["at_mm"][1])
            netpads[p["net"]].append(xy)
            padof[xy] = c["des"]
    edges = []
    for net, pts in netpads.items():
        if len(pts) > PLANE_PADS:
            continue
        uniq = sorted(set(pts))
        for i, j, _d in _ps.mst_edges(uniq):
            a, b = uniq[i], uniq[j]
            edges.append({"net": net, "a": a, "b": b,
                          "ca": padof.get(a), "cb": padof.get(b),
                          "w": widths.get(net, 10 * MIL)})
    return edges


def crossings(edges):
    """Pairs of DIFFERENT-net ratsnest edges that cross ("flossing").

    Each one is a topological conflict the router must resolve with a via pair
    or a detour, so the count is a direct measure of how much work the
    placement is handing the router. Same-net edges are skipped -- a net
    crossing itself is just its own tree.
    """
    out = []
    for i in range(len(edges)):
        for j in range(i + 1, len(edges)):
            e, f = edges[i], edges[j]
            if e["net"] == f["net"]:
                continue
            if _ps._intersects(e["a"], e["b"], f["a"], f["b"]):
                out.append((e, f))
    return out


def rotate_about(pt, cx, cy, deg):
    r = math.radians(deg)
    dx, dy = pt[0] - cx, pt[1] - cy
    return (cx + dx * math.cos(r) - dy * math.sin(r),
            cy + dx * math.sin(r) + dy * math.cos(r))


def rotation_advice(snap, widths, edges, cross, top):
    """For the parts most tangled in crossings, which of the four rotations
    reduces (crossings + wirelength) most.

    Approximate on purpose: pads are rotated about the component centre rather
    than through pcbmetrics' fitted transform, and every other part is held
    still. It is a ranking of what to TRY, not a placement to apply blind --
    pcbplace.py + a re-score is what confirms it.
    """
    blame = collections.Counter()
    for e, f in cross:
        for d in (e["ca"], e["cb"], f["ca"], f["cb"]):
            if d:
                blame[d] += 1
    bydes = {c["des"]: c for c in snap["components"]}
    advice = []
    for des, n in blame.most_common():
        c = bydes.get(des)
        if c is None or c.get("lock"):
            continue
        pads = [(p["at_mm"][0], p["at_mm"][1]) for p in c["pads"] if p["net"]]
        if len(pads) < 2:
            continue
        cx = sum(q[0] for q in pads) / len(pads)
        cy = sum(q[1] for q in pads) / len(pads)
        mine = {(round(q[0], 4), round(q[1], 4)) for q in pads}
        base = None
        best = None
        for deg in (0, 90, 180, 270):
            moved = {}
            for q in pads:
                moved[(round(q[0], 4), round(q[1], 4))] =                     rotate_about(q, cx, cy, deg)
            new = []
            for e in edges:
                a = moved.get((round(e["a"][0], 4), round(e["a"][1], 4)), e["a"])
                b = moved.get((round(e["b"][0], 4), round(e["b"][1], 4)), e["b"])
                new.append({**e, "a": a, "b": b})
            touch = [e for e in new
                     if (round(e["a"][0], 4), round(e["a"][1], 4)) in mine
                     or (round(e["b"][0], 4), round(e["b"][1], 4)) in mine
                     or e["ca"] == des or e["cb"] == des]
            xc = 0
            for e in touch:
                for f in new:
                    if f is e or f["net"] == e["net"]:
                        continue
                    if _ps._intersects(e["a"], e["b"], f["a"], f["b"]):
                        xc += 1
            wl = sum(math.dist(e["a"], e["b"]) for e in touch)
            cost = xc * 5.0 + wl
            if deg == 0:
                base = (xc, wl, cost)
            if best is None or cost < best[3]:
                best = (deg, xc, wl, cost)
        if best and best[0] != 0 and best[3] < base[2] - 0.5:
            advice.append({"des": des, "blame": n, "rot": best[0],
                           "cross_now": base[0], "cross_new": best[1],
                           "wl_now": base[1], "wl_new": best[2],
                           "gain": base[2] - best[3]})
        if len(advice) >= top:
            break
    return blame, advice


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src", help="score a saved placescore snapshot")
    ap.add_argument("--save", help="write the snapshot for offline re-runs")
    ap.add_argument("--layers", type=int, default=None,
                    help="routing layers (default: from netclasses autorouter)")
    ap.add_argument("--cuts", type=int, default=40)
    ap.add_argument("--ring", type=float, default=0.10,
                    help="how far outside the courtyard to sample the escape "
                         "ring, mm. Small on purpose: the courtyard margin is "
                         "already the clearance allowance.")
    ap.add_argument("--margin", type=float, default=0.25)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    cp = pathlib.Path("boards") / a.board / "netclasses.json"
    if not cp.exists():
        sys.exit(f"no netclasses.json at {cp}")
    cfg = json.loads(cp.read_text(encoding="utf-8"))
    widths = width_table(cfg)
    clr = (cfg.get("clearance") or {}).get("track_track_mil", 5.9843) * MIL
    layers = a.layers or len((cfg.get("autorouter") or {}).get("layers")
                             or [1, 2])

    if a.src:
        snap = json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
    else:
        preflight()
        snap = _ps.read_live()
    if a.save:
        pathlib.Path(a.save).write_text(json.dumps(snap), encoding="utf-8")

    courts, _csrc = _ps.courtyards(snap, a.margin)
    if not snap.get("outline_segments_mm") and not snap.get("outline_box_mm")             and not a.src:
        # This board's outline is a POLY record of polyType BOARD_OUTLINE, not
        # a chain of lines on the board-outline layer, so placescore's
        # line-only reader finds nothing and silently skips containment. The
        # BOARD record carries the same path and is the reliable fallback.
        snap["outline_box_mm"] = _board_record_box()
    x0, y0, x1, y1, src = board_box(snap, courts)

    edges = ratsnest(snap, widths)
    cross = crossings(edges)
    blame, advice = rotation_advice(snap, widths, edges, cross, a.top)

    vcuts = cut_lines(snap, courts, widths, clr, layers, a.cuts, "V")
    hcuts = cut_lines(snap, courts, widths, clr, layers, a.cuts, "H")
    shapes, _nsh = _ps.keepout_shapes(snap, a.margin, courts)
    esc = escape(snap, courts, widths, clr, a.ring, shapes)

    cuts = sorted(vcuts + hcuts, key=lambda r: -r["ratio_util"])
    over = [c for c in cuts if c["ratio"] > 1.0]
    tight = [c for c in cuts if 1.0 >= c["ratio_util"] > 1.0 - 1e-9] + \
            [c for c in cuts if c["ratio"] <= 1.0 < c["ratio_util"]]
    walled = [r for r in esc if r["ratio"] > 1.0]

    if a.json:
        print(json.dumps({"cuts": cuts, "escape": esc,
                          "crossings": len(cross),
                          "blame": blame.most_common(30),
                          "rotation_advice": advice,
                          "layers": layers, "clearance_mm": clr}, indent=1))
        return 1 if (over or walled) else 0

    print(f"routability -- board {a.board}")
    print(f"  board {x1-x0:.1f} x {y1-y0:.1f} mm (from {src}), "
          f"{layers} routing layer(s)")
    print(f"  widths from netclasses.json ({len(widths)} nets), "
          f"track-track clearance {clr/MIL:.4f} mil")
    print(f"  nets on >{PLANE_PADS} pads treated as plane-delivered and skipped")
    print()
    print("CUT LINES  (a net with pads on both sides MUST cross -- demand is")
    print("            unavoidable; supply is free length x layers)")
    print(f"  {'cut':>14s} {'nets':>4s} {'demand':>9s} {'supply':>9s} "
          f"{'raw':>6s} {f'@{int(UTILISATION*100)}%':>6s}")
    for c in cuts[:a.top]:
        ax = "x =" if c["axis"] == "V" else "y ="
        flag = ("  IMPOSSIBLE" if c["ratio"] > 1.0
                else "  tight" if c["ratio_util"] > 1.0 else "")
        print(f"  {ax}{c['pos_mm']:9.2f}mm {c['nets']:4d} "
              f"{c['demand_mm']:8.2f}mm {c['supply_mm']:8.2f}mm "
              f"{c['ratio']:6.2f} {c['ratio_util']:6.2f}{flag}")
    print(f"  -> {len(over)} cut(s) over raw capacity, "
          f"{sum(1 for c in cuts if c['ratio_util'] > 1.0)} over the "
          f"{int(UTILISATION*100)}% planning figure")

    print("\nESCAPE  (perimeter each part's nets need vs the ring left open)")
    print(f"  {'part':10s} {'nets':>4s} {'demand':>9s} {'supply':>9s} "
          f"{'open':>6s} {'ratio':>6s}")
    for r in esc[:a.top]:
        flag = "  WALLED IN" if r["ratio"] > 1.0 else ""
        lk = " [locked]" if r["lock"] else ""
        print(f"  {r['des']:10s} {r['nets']:4d} {r['demand_mm']:8.2f}mm "
              f"{r['supply_mm']:8.2f}mm {r['open_pct']:5.0f}% "
              f"{r['ratio']:6.2f}{flag}{lk}")
    print(f"  -> {len(walled)} part(s) over budget")

    lockset = {c["des"] for c in snap["components"] if c.get("lock")}
    print(f"\nRAT'S NEST  ({len(edges)} MST edges, {len(cross)} crossings -- "
          f"each is a via pair\n             or a detour the router has to "
          f"invent)")
    print(f"  {'part':10s} {'crossings':>9s}")
    for des, n in blame.most_common(a.top):
        print(f"  {des:10s} {n:9d}{' [locked]' if des in lockset else ''}")
    if advice:
        print("\n  rotating these untangles the most "
              "(a ranking to TRY, then re-score):")
        for r in advice:
            print(f"    {r['des']:10s} rot {r['rot']:3d} deg  "
                  f"crossings {r['cross_now']}->{r['cross_new']}, "
                  f"wire {r['wl_now']:.1f}->{r['wl_new']:.1f} mm")
    else:
        print("\n  no single rotation improves any movable part")

    print(f"\nVERDICT: {len(over)} cut(s) arithmetically impossible, "
          f"{len(walled)} part(s) walled in, {len(cross)} rat's-nest crossings")
    return 1 if (over or walled) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
