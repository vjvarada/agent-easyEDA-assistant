#!/usr/bin/env python3
"""tidyscore.py -- does the placement LOOK designed? Six tidiness measurements, next to placescore.

placescore says whether a placement is legal and cheap to route; nothing said whether it reads
as a professional board. These are the by-eye judgements as numbers, so a change to the engine
cannot quietly trade them away:

  rows         fraction of small parts (courtyard <= 20 mm2) whose centre shares an x or y axis
               (+-0.05 mm) with another small part within 12 mm -- parts in rows and columns
  orientation  per footprint family, the share of parts in the family's majority rotation (mod
               180), weighted by family size -- resistors all one way, FETs all one way
  twins        repeated blocks (same footprint multiset, from .tmp/pcb-blocks.json or the plan):
               worst member offset between a block and its template after aligning anchors, mm
               -- 0.00 = stamped copies, anything else is a "sore thumb" (Jones)
  fill         courtyard area / outline area -- empty board is a defect too
  spine        the power path (blocks carrying >= 3 mm2 of pad copper on a >= 1 mm class net) in
               flow order: max deviation of block centres from their best-fit line, and how many
               times the flow REVERSES along that line -- a straight bar has 0 reversals
  isolated     parts whose nearest neighbour courtyard is > 8 mm away -- the scatter count
  dead space   per side, free board area whose width is between TIGHT_MM (abutting) and one
               routing channel (track + 2 clearance, from the Default net class): gaps that are
               neither tight nor useful (pcb-placement-pipeline 1.3), measured MAGE-style by
               morphological opening (2026-11-28). Lower is better; the fabricated avionics
               board (human) reads 48 mm2 in 31 slivers, the n600 engine fixture ~4 mm2

    python kicadrun.py --board <b> tidyscore.py                # KiCad board (snapshot + caches)
    python tidyscore.py --from snapshot.json --plan boards/<b>/pcbplan.json [--netclasses ...] [--out tidy.json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))
sys.path.insert(0, str(HERE))
import pcbmetrics as pm  # noqa: E402
import placescore as ps  # noqa: E402

CACHE = CACHE_DIR / "footprint-metrics.json"
SMALL_MM2 = 20.0
ROW_TOL = 0.05
ROW_REACH = 12.0
ISOLATED_MM = 8.0
POWER_MIN_W = 1.0
POWER_PAD_MM2 = 3.0
TIGHT_MM = 0.25        # courtyard gaps narrower than this are abutting ("tight"), never "dead"


def box_of(c, cache):
    e = cache.get(c.get("footprint") or "")
    if not e:
        return None
    bb = pm.outline_local(e, 0.0)
    pts = []
    for lx, ly in ((bb[0], bb[1]), (bb[0], bb[3]), (bb[2], bb[1]), (bb[2], bb[3])):
        rx, ry = pm.apply_transform((lx, ly), c["rot"], c["layer"] == 2, pm.fitted_transform())
        pts.append((c["at_mm"][0] + rx, c["at_mm"][1] + ry))
    return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]


def gap(a, b):
    dx = max(b[0] - a[2], a[0] - b[2], 0.0)
    dy = max(b[1] - a[3], a[1] - b[3], 0.0)
    return math.hypot(dx, dy)


def score(snap, cache, plan, netclasses):
    comps = {c["des"]: c for c in snap["components"]}
    boxes = {d: box_of(c, cache) for d, c in comps.items()}
    boxes = {d: b for d, b in boxes.items() if b}
    # A board with parts but no measurable box means the footprint cache is the wrong one (run
    # through kicadrun, or set AGENT_CACHE_DIR) -- not a board that scores zero. Say which:
    # reporting "fill 0 mm2 of 5625 (0 %)" for 135 placed parts is a lie a reader cannot catch.
    if comps and not boxes:
        raise SystemExit(f"tidyscore: {len(comps)} component(s) but none in the footprint cache "
                         f"{CACHE} -- wrong cache. Run: kicadrun.py --board <b> tidyscore.py, "
                         f"or set AGENT_CACHE_DIR.")
    area = {d: (b[2] - b[0]) * (b[3] - b[1]) for d, b in boxes.items()}
    out = {}

    # rows / columns
    small = [d for d in boxes if area[d] <= SMALL_MM2]
    aligned = 0
    for d in small:
        x, y = comps[d]["at_mm"]
        for o in small:
            if o == d:
                continue
            ox, oy = comps[o]["at_mm"]
            if math.dist((x, y), (ox, oy)) <= ROW_REACH and (abs(x - ox) <= ROW_TOL or abs(y - oy) <= ROW_TOL):
                aligned += 1
                break
    out["rows"] = {"aligned": aligned, "small": len(small), "pct": round(100.0 * aligned / len(small)) if small else 100}

    # orientation per family
    fam = {}
    for d, c in comps.items():
        fam.setdefault(c.get("footprint") or "?", []).append(int(round(c["rot"])) % 180)
    agree = tot = 0
    for rots in fam.values():
        if len(rots) < 2:
            continue
        maj = max(set(rots), key=rots.count)
        agree += rots.count(maj)
        tot += len(rots)
    out["orientation"] = {"agree": agree, "in_families": tot, "pct": round(100.0 * agree / tot) if tot else 100}

    # twins
    blocks = plan.get("blocks") or []
    groups = {}
    for b in blocks:
        ids = [b["anchor"]] + [p["id"] for p in b["parts"]]
        ids = [i for i in ids if i in comps]
        if len(ids) < 2:
            continue
        key = tuple(sorted(comps[i].get("footprint") or "" for i in ids))
        groups.setdefault(key, []).append((b, ids))
    worst, pairs = 0.0, 0
    for key, g in groups.items():
        if len(g) < 2:
            continue
        (tb, tids) = g[0]
        ta = comps[tb["anchor"]]
        trel = sorted((comps[i].get("footprint"), round(comps[i]["at_mm"][0] - ta["at_mm"][0], 3),
                       round(comps[i]["at_mm"][1] - ta["at_mm"][1], 3)) for i in tids)
        for (wb, wids) in g[1:]:
            wa = comps[wb["anchor"]]
            d_rot = (wa["rot"] - ta["rot"]) % 360
            wrel = []
            for i in wids:
                dx, dy = comps[i]["at_mm"][0] - wa["at_mm"][0], comps[i]["at_mm"][1] - wa["at_mm"][1]
                # undo the twin's whole-block rotation relative to the template
                lx, ly = pm.invert_transform((dx, dy), d_rot, False, pm.fitted_transform())
                wrel.append((comps[i].get("footprint"), round(lx, 3), round(ly, 3)))
            wrel.sort()
            dev = max(math.dist(a[1:], b[1:]) for a, b in zip(trel, wrel)) if len(trel) == len(wrel) else 99.0
            worst = max(worst, dev)
            pairs += 1
    out["twins"] = {"pairs": pairs, "worst_mm": round(worst, 3)}

    # fill
    ring = ps.outline_polygon(snap.get("outline_segments_mm") or [])
    if ring:
        xs, ys = [q[0] for q in ring], [q[1] for q in ring]
        board = (max(xs) - min(xs)) * (max(ys) - min(ys))
        out["fill"] = {"parts_mm2": round(sum(area.values())), "board_mm2": round(board), "pct": round(100.0 * sum(area.values()) / board)}
    else:
        out["fill"] = {"parts_mm2": round(sum(area.values())), "board_mm2": None, "pct": None}

    # spine
    cls = {n: c for c in (netclasses.get("classes") or []) for n in (c.get("nets") or [])}
    explicit = set(plan.get("plane_nets", [])) | set(((netclasses.get("plane") or {}).get("nets") or []))
    power = {n for n, c in cls.items() if float(c.get("width_mm") or 0) >= POWER_MIN_W} - explicit

    def is_power(d):
        return sum(p["w_mm"] * p["h_mm"] for p in comps[d]["pads"]
                   if p["net"] in power or p["net"].lstrip("/") in power) >= POWER_PAD_MM2
    # repeated blocks of one flow rank are ONE station on the path (a column of half-bridges
    # across the flow is the design, not a deviation): their centroids merge
    stations = {}
    for b in sorted(blocks, key=lambda b: float(b.get("flow") or 0)):
        ids = [i for i in [b["anchor"]] + [p["id"] for p in b["parts"]] if i in comps]
        if not ids or not any(is_power(i) for i in ids) and not b.get("edge") in ("W", "E"):
            continue
        bx = [boxes[i] for i in ids if i in boxes]
        if not bx:
            continue          # ids present but none measurable: a block can name a part whose
                              # footprint is not in the cache, and a station with no centroid is
                              # not a station -- dividing by it crashed the whole score
        cx = sum((q[0] + q[2]) / 2 for q in bx) / len(bx)
        cy = sum((q[1] + q[3]) / 2 for q in bx) / len(bx)
        key = (float(b.get("flow") or 0), tuple(sorted(comps[i].get("footprint") or "" for i in ids)))
        stations.setdefault(key, []).append((cx, cy))
    keys = sorted(stations)
    pts = [(sum(q[0] for q in stations[k]) / len(stations[k]), sum(q[1] for q in stations[k]) / len(stations[k])) for k in keys]
    ranks = [k[0] for k in keys]
    if len(pts) >= 3:
        mx = sum(p[0] for p in pts) / len(pts)
        my = sum(p[1] for p in pts) / len(pts)
        sxx = sum((p[0] - mx) ** 2 for p in pts)
        sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
        syy = sum((p[1] - my) ** 2 for p in pts)
        th = 0.5 * math.atan2(2 * sxy, sxx - syy)       # principal axis
        ux, uy = math.cos(th), math.sin(th)
        along = [(p[0] - mx) * ux + (p[1] - my) * uy for p in pts]
        dev = max(abs(-(p[0] - mx) * uy + (p[1] - my) * ux) for p in pts)
        sign = 1 if along[-1] >= along[0] else -1
        # a reversal is a station placed UPSTREAM of one a full flow rank earlier; sub-rank ties
        # (a bulk cap at 2.4 beside bridges at 2.0) are one station's neighbourhood, not a fold
        rev = sum(1 for i in range(1, len(along))
                  if ranks[i] - ranks[i - 1] >= 1.0 and sign * (along[i] - along[i - 1]) < -1.0)
        out["spine"] = {"blocks": len(pts), "max_dev_mm": round(dev, 1), "reversals": rev}
    else:
        out["spine"] = {"blocks": len(pts), "max_dev_mm": None, "reversals": None}

    # isolated
    iso = []
    for d, b in boxes.items():
        near = min((gap(b, ob) for o, ob in boxes.items() if o != d), default=0.0)
        if near > ISOLATED_MM:
            iso.append(d)
    out["isolated"] = {"count": len(iso), "parts": sorted(iso)}
    out["freespace"] = freespace(snap, comps, boxes, ring, netclasses)
    return out


def channel_mm(netclasses) -> float:
    """One routing channel: track + 2 x clearance (Quilter's default minimum part spacing, docs
    2026). Read from the board's Default net class when it states both, else JLC 6-mil."""
    for c in (netclasses.get("classes") or []) if isinstance(netclasses.get("classes"), list) else []:
        if str(c.get("name", "")).lower() == "default" and c.get("width_mm") and c.get("clearance_mm"):
            return float(c["width_mm"]) + 2 * float(c["clearance_mm"])
    return 0.1524 + 2 * 0.1524


def freespace(snap, comps, boxes, ring, netclasses):
    """DEAD free space: board area left between parts that is too narrow for one routing channel.

    The rule it measures is the harness's own (pcb-placement-pipeline.md 1.3, "a gap should be
    either TIGHT or USEFUL"); the shape of the metric is MAGE's pocket/notch idea (arXiv
    2607.18536, 2026): free space a router cannot use is a placement defect no legality gate sees.
    Per side: free = outline - union(courtyard boxes of that side's parts); dead = free minus its
    morphological opening by the channel width. Boxes overstate round parts, so dead area is an
    UPPER bound around a coin cell or a round connector (memory: a bounding box is a claim)."""
    try:
        from shapely.geometry import Polygon, box as sbox
        from shapely.ops import unary_union
    except ImportError:
        return {"error": "shapely not installed"}
    if not ring or len(ring) < 3:
        return {"error": "no closed outline"}
    board = Polygon(ring).buffer(0)
    w = channel_mm(netclasses)
    res = {"channel_mm": round(w, 3), "sides": {}}
    for side, name in ((1, "top"), (2, "bottom")):
        parts = [sbox(*b) for d, b in boxes.items() if comps[d]["layer"] == side]
        if not parts:
            continue
        free = board.difference(unary_union(parts))
        # a gap under TIGHT_MM is courtyards abutting -- "tight" by the rule, not dead. Without
        # this floor, 14 of the fabricated avionics board's 45 slivers were 0.09 mm hairlines
        # between passives in a row, which is exactly the hugging the rule asks for.
        tight_open = free.buffer(-TIGHT_MM / 2, join_style=2).buffer(TIGHT_MM / 2, join_style=2)
        opened = free.buffer(-w / 2, join_style=2).buffer(w / 2, join_style=2)
        dead = tight_open.difference(opened)
        pieces = [g for g in getattr(dead, "geoms", [dead]) if g.area >= 0.05]
        pieces.sort(key=lambda g: -g.area)
        res["sides"][name] = {
            "free_mm2": round(free.area), "dead_mm2": round(sum(g.area for g in pieces), 1),
            "dead_pct_of_free": round(100.0 * sum(g.area for g in pieces) / free.area, 1) if free.area else 0.0,
            "pieces": len(pieces),
            "worst": [[round(g.centroid.x, 1), round(g.centroid.y, 1), round(g.area, 2)] for g in pieces[:5]]}
    return res


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="src")
    ap.add_argument("--plan")
    ap.add_argument("--netclasses")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    snap = json.loads(pathlib.Path(a.src).read_text(encoding="utf-8")) if a.src else ps.read_live()
    board = os.environ.get("AGENT_BOARD")
    bdir = HERE.parents[1] / "boards" / board if board else None
    plan_p = pathlib.Path(a.plan) if a.plan else (bdir / "pcbplan.json" if bdir else None)
    nc_p = pathlib.Path(a.netclasses) if a.netclasses else (bdir / "netclasses.json" if bdir else None)
    plan = json.loads(plan_p.read_text(encoding="utf-8")) if plan_p and plan_p.exists() else {}
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p and nc_p.exists() else {}
    cache = json.loads(CACHE.read_text(encoding="utf-8"))["footprints"]
    s = score(snap, cache, plan, nc)
    r, o, t, f, sp, i = s["rows"], s["orientation"], s["twins"], s["fill"], s["spine"], s["isolated"]
    print("TIDINESS")
    print(f"  rows          {r['aligned']}/{r['small']} small parts share an axis with a neighbour ({r['pct']} %)")
    print(f"  orientation   {o['agree']}/{o['in_families']} parts in their family's majority rotation ({o['pct']} %)")
    print(f"  twins         {t['pairs']} repeated block(s), worst member offset {t['worst_mm']} mm")
    print(f"  fill          {f['parts_mm2']} mm2 of parts on {f['board_mm2']} mm2 of board ({f['pct']} %)" if f["board_mm2"]
          else f"  fill          {f['parts_mm2']} mm2 of parts, no outline")
    print(f"  spine         {sp['blocks']} power block(s), max {sp['max_dev_mm']} mm off the flow line, {sp['reversals']} reversal(s)")
    print(f"  isolated      {i['count']} part(s) > {ISOLATED_MM:.0f} mm from anything" + (f": {', '.join(i['parts'][:8])}" if i["parts"] else ""))
    fs = s.get("freespace") or {}
    dead_top = (fs.get("sides") or {}).get("top") or {}
    for side, v in (fs.get("sides") or {}).items():
        print(f"  dead space    {side}: {v['dead_mm2']} mm2 in {v['pieces']} sliver(s) narrower than one "
              f"{fs['channel_mm']} mm channel ({v['dead_pct_of_free']} % of free)" +
              (f"; worst at {', '.join(f'({x},{y})' for x, y, _ in v['worst'][:3])}" if v["worst"] else ""))
    if fs.get("error"):
        print(f"  dead space    not measured: {fs['error']}")
    print(f"TIDY: rows {r['pct']}% | orientation {o['pct']}% | twins {t['worst_mm']} mm | fill {f['pct']}% | "
          f"spine dev {sp['max_dev_mm']} mm / {sp['reversals']} rev | isolated {i['count']} | "
          f"dead {dead_top.get('dead_mm2', 'n/a')} mm2")
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(s, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
