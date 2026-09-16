#!/usr/bin/env python3
"""powerpoly_k.py -- the POWER copper a board needs, drawn the way a designer draws it: a
rectangular pad-field around every high-current TERMINAL and straight, grid-aligned BARS
of the class width between them, routed around everything else; the low-current pins of
the same net (a controller pin, a pull-up, a decoupling cap) are left to the router as
thin branches to the copper. Output is a coppergen_k plan.

    python powerpoly_k.py --board <b>                 # print the plan + per-net report
    python powerpoly_k.py --board <b> --write         # -> boards/<b>/powerpoly.plan.json
    python coppergen_k.py --board <b> boards/<b>/powerpoly.plan.json --apply --refill

Which nets: every net in a netclasses.json class whose `width_mm` >= --min-width (default
1.0 mm), plus any class carrying `"polygon": true`, minus the `plane.nets` (those are the
outline-wide pours coppergen_k --gnd-pours writes).

Which pads (the TERMINALS): a (part, net) pad group is a terminal when its copper is >= 4 mm2
(a FET tab, a 1210 cap, a shunt, a screw terminal; a 2.54 mm header pin is 2.9 mm2 and is NOT one)
OR the part is a POWER PART (a pad >= 2 mm2
and more than half of its non-plane pins on polygon-class nets: a PowerPAK's three 0.65 mm2
source pins carry 10 A; the choke's 2.5 mm2 pins carry the input). Fine-pitch parts (>= 8
SMD pads, <= 0.65 mm centre pitch among the small ones) never anchor copper. Everything
else on the net is reported as a "thin branch" for the router.

Shape: each terminal = its pads grown --grow (1.0 mm, square corners). Terminals are joined
along the net's spanning tree by BARS one class-width wide, each bar an A* path on the
0.5 mm grid with a turn penalty (a bar turns once, not at every cell), around: foreign pads
>= 1 mm2 and fine-pitch parts (inflated by half the width + the zone clearance), other nets'
power copper on that layer, existing tracks, and the outline. A bar that finds no path on
the terminals' own layer is drawn on the OTHER outer layer, with a via array in each SMD
terminal it lands on (a phase output crossing the bus column: the 4-layer answer). Nets are
drawn largest terminal area first; a net whose bar fails on both layers gets a straight
bar and a warning -- read the report.

Zones are priority 1 (above the plane pours at 0), solid connection (a thermal relief in a
10 A path is a fuse), clearance from drc_matrix_mm copper_zone, min thickness = the class
minimum width. The polygons are poured BEFORE routing; dsngen_k exports them as (plane ...)
so Freerouting connects the pins they cover and only routes the thin branches.
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
import kicadpcb as kp  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FINE_PITCH_MM = 0.65        # >= 8 SMD pads with small pads this close: never a polygon anchor
TERMINAL_AREA_MM2 = 4.0     # a (part, net) pad group this big carries current on its own (a 1210 pad, a shunt end,
                            # a 5.08 mm screw terminal -- not a 2.54 mm signal-connector pin at 2.9 mm2)
POWER_PART_PAD_MM2 = 2.0    # a power part has a pad at least this big ...
SMALL_PAD_MM2 = 1.0         # ... and foreign pads below this are not bar obstacles (the fill clears them)
GRID = 0.5                  # bars live on the placement grid
TURN_COST = 6.0             # in grid steps
FINE_KEEPOUT = 3.0          # extra distance between power copper and a fine-pitch part: its fan-out (stub 1.2-2.0 mm +
                            # a 0.6 mm via + clearance) must land in open board, not in a notch of the bus pour (run 10)
PIN_LANE = 0.3 + 0.26 + 0.2 + 0.1   # a foreign pin of the SAME part keeps a lane round it through a terminal field:
                            # zone clearance + one signal trace + clearance (the FET gate pin at the foot of the source row)
DETOUR_K, DETOUR_MM = 2.0, 8.0   # a path longer than 2x the Manhattan distance + 8 mm is a detour, not a bar
VIA_PENALTY_MM = 12.0            # what a layer change (a via array each end) costs against a longer same-layer bar
MAX_VIAS = 10               # a layer change in a 3 mm class carries ~10 A: as many 0.9/0.4 vias as the terminal holds


def polygon_nets(nc: dict, min_width: float) -> dict[str, dict]:
    """{plan net name: {"width": mm, "layers": [...], "class": name}} for every net that gets copper."""
    planes = set((nc.get("plane") or {}).get("nets") or [])
    out = {}
    for c in nc.get("classes") or []:
        w = float(c.get("width_mm") or 0)
        if not (w >= min_width or c.get("polygon")):
            continue
        for n in c.get("nets") or []:
            if n in planes:
                continue
            out[n] = {"width": w, "layers": list(c.get("polygon_layers") or []), "class": c["name"],
                      "min_width": float(c.get("min_width_mm") or 0) or None}
    return out


class GridRouter:
    """Rectilinear A* on a mm grid: a bar is a path of grid cells, turning as rarely as it can."""

    def __init__(self, board, cell: float):
        from shapely.prepared import prep
        minx, miny, maxx, maxy = board.bounds
        self.cell = cell
        self.x0, self.y0 = math.floor(minx / cell) * cell, math.floor(miny / cell) * cell
        self.nx, self.ny = int((maxx - self.x0) / cell) + 2, int((maxy - self.y0) / cell) + 2
        self.board = board
        self._prep = prep

    def xy(self, i: int, j: int) -> tuple[float, float]:
        return (round(self.x0 + i * self.cell, 3), round(self.y0 + j * self.cell, 3))

    def cell_of(self, x: float, y: float) -> tuple[int, int]:
        return (int(round((x - self.x0) / self.cell)), int(round((y - self.y0) / self.cell)))

    def route(self, a, b, blocked, allow, halfw: float):
        from shapely.geometry import Point
        pb = self._prep(blocked) if blocked is not None and not blocked.is_empty else None
        pa = self._prep(allow) if allow is not None and not allow.is_empty else None
        inside = self._prep(self.board.buffer(-halfw))
        cache: dict[tuple[int, int], bool] = {}

        def free(i: int, j: int) -> bool:
            k = (i, j)
            if k in cache:
                return cache[k]
            if not (0 <= i < self.nx and 0 <= j < self.ny):
                r = False
            else:
                pt = Point(self.xy(i, j))
                if pa is not None and pa.contains(pt):
                    r = True
                elif not inside.contains(pt):
                    r = False
                else:
                    r = pb is None or not pb.contains(pt)
            cache[k] = r
            return r

        s, g = self.cell_of(*a), self.cell_of(*b)
        if not free(*s) or not free(*g):
            return None
        dirs = ((1, 0), (0, 1), (-1, 0), (0, -1))
        h = lambda i, j: abs(i - g[0]) + abs(j - g[1])  # noqa: E731
        start = (s[0], s[1], -1)
        best = {start: 0.0}
        came: dict = {}
        pq = [(h(*s), 0.0, s[0], s[1], -1)]
        while pq:
            _f, cost, i, j, d = heapq.heappop(pq)
            if best.get((i, j, d), 1e18) < cost:
                continue
            if (i, j) == g:
                path = [(i, j)]
                k = (i, j, d)
                while k in came:
                    k = came[k]
                    path.append((k[0], k[1]))
                path.reverse()
                return [self.xy(*c) for c in path]
            for nd, (di, dj) in enumerate(dirs):
                ni, nj = i + di, j + dj
                if not free(ni, nj):
                    continue
                nc = cost + 1.0 + (TURN_COST if d != -1 and nd != d else 0.0)
                k = (ni, nj, nd)
                if nc < best.get(k, 1e18):
                    best[k] = nc
                    came[k] = (i, j, d)
                    heapq.heappush(pq, (nc + h(ni, nj), nc, ni, nj, nd))
        return None


def corners(path):
    """Keep the ends and every point where the path turns."""
    if len(path) <= 2:
        return list(path)
    out = [path[0]]
    for p0, p1, p2 in zip(path, path[1:], path[2:]):
        if (p1[0] - p0[0], p1[1] - p0[1]) != (p2[0] - p1[0], p2[1] - p1[1]):
            out.append(p1)
    out.append(path[-1])
    return out


def build(board: str, min_width: float, grow: float) -> dict:
    p = kb.paths(board)
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8"))
    pcb = kd.Pcb(p["pcb"])
    nets_on_board = kb.net_names(pcb)
    layers = kb.copper_layers(pcb)
    want = polygon_nets(nc, min_width)
    m = nc.get("drc_matrix_mm") or {}
    zone_clr = float(m.get("copper_zone", 0.3))
    edge_clr = float(m.get("outline", 0.5))
    vs, vd = (float(v) for v in ((nc.get("vias") or {}).get("default") or "0.9/0.4mm").replace("mm", "").split("/"))
    try:
        from shapely.geometry import LineString, Point, Polygon
        from shapely.ops import unary_union
    except ImportError:
        sys.exit("powerpoly_k needs shapely (pip install shapely)")
    from dsngen_k import outline_segments, chain
    from viaclear_k import CopperIndex, pad_layers, pad_shape
    board_poly = Polygon(chain(outline_segments(pcb))).buffer(-edge_clr)
    idx = CopperIndex(pcb, nc)
    knet = {plan: kb.match_net(plan, nets_on_board) for plan in want}
    kn2plan = {v: k for k, v in knet.items() if v}
    planes_k = {kb.match_net(n, nets_on_board) or n for n in ((nc.get("plane") or {}).get("nets") or [])}
    outer = [l for l in ("F.Cu", "B.Cu") if l in layers]

    # ---- parts: fine-pitch? power part?
    parts: dict[str, dict] = {}
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        wp = kp.footprint_pads_world(fp)
        smd = [q for q in wp if q["kind"] == "smd"]
        small = [q for q in smd if float(q["w"]) * float(q["h"]) < SMALL_PAD_MM2]
        fine = False
        if len(smd) >= 8 and len(small) >= 2:
            pts = [(float(q["wx"]), float(q["wy"])) for q in small]
            fine = min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1:]) <= FINE_PITCH_MM
        netted = [q for q in wp if q["net"] and not q["net"][1].startswith("unconnected-")]
        nonplane = [q for q in netted if q["net"][1] not in planes_k]
        on_poly = [q for q in nonplane if q["net"][1] in kn2plan]
        big = max((float(q["w"]) * float(q["h"]) for q in wp), default=0.0)
        power = (not fine) and big >= POWER_PART_PAD_MM2 and bool(nonplane) and len(on_poly) * 2 > len(nonplane)
        parts[info["ref"]] = {"fine": fine, "power": power, "pads": wp}

    # ---- terminals per net, thin branches per net
    # `polygon_terminals` in netclasses.json names (part, net) groups that MUST be terminals whatever
    # their pad area: "U5" (every polygon net on it) or "U5.+4V0". Added 2026-09-17: the SIM800C's two
    # VBAT pads (2 x 1.28 mm2) and the MIC29302's IN/OUT leads (1.6 mm2) fell under TERMINAL_AREA_MM2
    # and the regulator missed the power-part rule (2 of 5 non-plane pins), so the one net whose
    # datasheet demands >= 60 mil copper (SIM800C-VBAT-TRACE-60MIL) was left to the router as a thin
    # branch capped by the pad entry width. The datasheet, not the pad area, says what carries current.
    forced = set(nc.get("polygon_terminals") or [])
    terms: dict[str, list[dict]] = {}
    thin: dict[str, list[str]] = {}
    for ref, pt in parts.items():
        groups: dict[str, list] = {}
        for q in pt["pads"]:
            n = q["net"][1] if q["net"] else ""
            if n in kn2plan:
                groups.setdefault(n, []).append(q)
        for n, qs in groups.items():
            area = sum(float(q["w"]) * float(q["h"]) for q in qs)
            forced_here = ref in forced or f"{ref}.{kn2plan.get(n, n)}" in forced
            if pt["fine"] or not (area >= TERMINAL_AREA_MM2 or pt["power"] or forced_here):
                thin.setdefault(n, []).append(ref)
                continue
            shapes = [pad_shape(q) for q in qs]
            th = any(q["kind"] != "smd" for q in qs)
            c = unary_union(shapes).centroid
            field = unary_union([s.buffer(grow * (1.5 if th else 1.0), join_style=2) for s in shapes])   # a screw-terminal pin field is a real pour, not a 1 mm ring
            # own pins of OTHER nets keep an escape lane -- except plane-net pins (2026-09-17): a GND pad
            # beside a VBAT pad reaches the plane by its own via, and a 0.86 mm lane round each of the
            # SIM800C's flanking GND pads cut the VBAT terminal to a 0.78 mm strip no bar could enter.
            others = [pad_shape(q) for q in pt["pads"] if q["net"] and (q["net"][1] if q["net"] else "") != n
                      and q["net"][1] not in planes_k]
            if others:   # the part's own pins of other nets keep an escape lane through the field (gate beside the sources)
                field = field.difference(unary_union([o.buffer(PIN_LANE, join_style=2) for o in others]))
                if field.geom_type != "Polygon":
                    field = max(field.geoms, key=lambda g: g.area)
            terms.setdefault(n, []).append({
                "ref": ref, "net": n, "pads": qs, "area": area, "th": th,
                "side": "both" if th else pad_layers(qs[0], layers)[0],
                "poly": field,
                "c": (c.x, c.y)})

    # ---- obstacles for a (net, layer): foreign pads, fine parts, other power copper, tracks
    drawn: dict[tuple[str, str], object] = {}
    fine_hulls: dict[str, list] = {l: [] for l in layers}
    big_pads: dict[str, list] = {l: [] for l in layers}
    for ref, pt in parts.items():
        if pt["fine"]:
            hull = unary_union([pad_shape(q) for q in pt["pads"]]).convex_hull
            for l in set(l for q in pt["pads"] for l in pad_layers(q, layers)):
                fine_hulls[l].append(hull)
            continue
        for q in pt["pads"]:
            if float(q["w"]) * float(q["h"]) >= SMALL_PAD_MM2:
                n = q["net"][1] if q["net"] else ""
                for l in pad_layers(q, layers):
                    big_pads[l].append((pad_shape(q), n, ref))
    tracks: dict[str, list] = {l: [] for l in layers}
    for s in pcb.segments():
        a, b = kd.first(s, "start"), kd.first(s, "end")
        n = kd._net_ref(kd.first(s, "net"))
        lay = str(kd.first(s, "layer")[1])
        if lay in tracks:
            tracks[lay].append((LineString([(float(a[1]), float(a[2])), (float(b[1]), float(b[2]))])
                                .buffer(float(kd.first(s, "width")[1]) / 2.0), n[1] if n else ""))

    plane_pads = []   # every plane-net SMD pad, whichever outer layer: its via to the plane needs room straight below it
    for ref, pt in parts.items():
        for q in pt["pads"]:
            n = q["net"][1] if q["net"] else ""
            if q["kind"] == "smd" and n and (n in planes_k or n.lstrip("/") in planes_k):
                plane_pads.append((pad_shape(q), ref))

    def obstacles(net: str, layer: str, halfw: float, skip: set | None = None):
        """skip = the refs of the edge's own two terminals (2026-09-17): a bar has to pass BETWEEN
        the neighbouring pins of the part it lands on (the SIM800C's VBAT pads sit between two GND
        pads at 1.1 mm pitch; a TO-252 lead between two leads at 1.27), and the zone fill keeps the
        clearance to those pins itself. Inflating them here made every such terminal unreachable and
        the bar was drawn straight through whatever was in the way."""
        inflate = halfw + zone_clr
        skip = skip or set()
        gs = [g.buffer(inflate, join_style=2) for g, n, r in big_pads[layer] if n != net and r not in skip]
        gs += [g.buffer(inflate + vs, join_style=2) for g, r in plane_pads if r not in skip]   # a bar under a decoupling cap's GND pad steals its via
        gs += [g.buffer(inflate + FINE_KEEPOUT, join_style=2) for g in fine_hulls[layer]]
        gs += [g.buffer(inflate) for g, n in tracks[layer] if n != net]
        gs += [g.buffer(inflate, join_style=2) for (n2, l2), g in drawn.items() if n2 != net and l2 == layer]
        return unary_union(gs) if gs else None

    router = GridRouter(board_poly, GRID)

    def foreign_on(net: str, layer: str, margin: float):
        gs = [g.buffer(margin, join_style=2) for (n2, l2), g in drawn.items() if n2 != net and l2 == layer]
        return unary_union(gs) if gs else None

    def via_array(t: dict, own_copper, far_layer: str) -> list[tuple[float, float]]:
        """Vias through an SMD terminal whose bar runs on the other side: inside the pads first,
        then anywhere on the net's copper CONNECTED to this terminal on its own layer (the tab, the
        bar) -- a three-pin source field alone holds four 0.9 mm vias, the tab beside it ten.
        Never where another net's copper already sits on the far layer (the via would land in a
        clearance hole of a foreign pour and connect nothing)."""
        region = own_copper.buffer(-(vs / 2.0 + 0.05), join_style=2)
        far = foreign_on(t["net"], far_layer, zone_clr + vs / 2.0)
        if far is not None:
            region = region.difference(far)
        if region.is_empty:
            return []
        n_target = MAX_VIAS                       # the terminal's copper, not its pad area, limits the count
        pitch = vs + idx.c_hole
        pads_u = unary_union([pad_shape(q) for q in t["pads"]])
        minx, miny, maxx, maxy = region.bounds
        cands = []
        x = math.ceil(minx / GRID) * GRID
        while x <= maxx:
            y = math.ceil(miny / GRID) * GRID
            while y <= maxy:
                pt = Point(x, y)
                if region.contains(pt) and idx.via_ok(x, y, vs, vd, t["net"]):
                    cands.append((0 if pads_u.contains(pt) else 1, math.dist((x, y), t["c"]), x, y))
                y += GRID
            x += GRID
        picked: list[tuple[float, float]] = []
        for _in, _d, x, y in sorted(cands):
            if all(math.dist((x, y), q) >= pitch for q in picked):
                picked.append((x, y))
                idx.add_via(x, y, vs, vd, t["net"])
                if len(picked) >= n_target:
                    break
        return picked

    def bar(path, halfw: float):
        pts = corners(path)
        if len(pts) < 2:
            return None
        return LineString(pts).buffer(halfw, cap_style=2, join_style=2)

    pours, vias_out, report = [], [], []
    order = sorted(want, key=lambda pn: -sum(t["area"] for t in terms.get(knet.get(pn) or "", [])))
    for plan_name in order:
        spec = want[plan_name]
        kn = knet.get(plan_name)
        if kn is None:
            report.append(f"{plan_name}: not on the board -- skipped")
            continue
        ts = terms.get(kn, [])
        branches = sorted(thin.get(kn, []))
        if len(ts) < 2:
            report.append(f"{plan_name:12} {spec['class']:11} {len(ts)} terminal(s) -- nothing to pour"
                          + (f"; thin branches: {', '.join(branches)}" if branches else ""))
            continue
        W = spec["width"]
        halfw = W / 2.0
        layer_polys: dict[str, list] = {}
        for t in ts:
            for l in (outer if t["side"] == "both" else [t["side"]]):
                layer_polys.setdefault(l, []).append(t["poly"])
        via_done: set[str] = set()
        nvias = 0
        warnings = []
        import placescore as _ps
        for i, j, _d in _ps.mst_edges([t["c"] for t in ts]):
            A, B = ts[i], ts[j]
            if A["th"] and B["th"]:
                cands = list(outer)                      # a through-hole pair: copper on both sides
                need_all = True
            else:
                first = A["side"] if A["side"] != "both" else B["side"]
                cands = [first] + [l for l in outer if l != first]
                need_all = False
            allow = unary_union([A["poly"], B["poly"]])
            manh = abs(A["c"][0] - B["c"][0]) + abs(A["c"][1] - B["c"][1])
            options = []
            for L in cands:
                path = router.route(A["c"], B["c"], obstacles(kn, L, halfw, {A["ref"], B["ref"]}), allow, halfw)
                if path is None:
                    continue
                plen = (len(path) - 1) * GRID
                if plen > DETOUR_K * manh + DETOUR_MM:   # a bar that circles the board is not a bar
                    continue
                needs_via = any(T["side"] not in ("both", L) for T in (A, B))
                options.append((plen + (VIA_PENALTY_MM if needs_via else 0.0), L, path))
            options.sort(key=lambda o: o[0])
            done = 0
            for _cost, L, path in (options if need_all else options[:1]):
                g = bar(path, halfw)
                if g is None:
                    continue
                layer_polys.setdefault(L, []).append(g)
                for T in (A, B):
                    if T["side"] not in ("both", L):     # SMD terminal reached from the other side
                        own = unary_union(layer_polys.get(T["side"], []))
                        comp = next((g for g in (own.geoms if own.geom_type != "Polygon" else [own]) if g.intersects(T["poly"])), T["poly"])
                        far = foreign_on(kn, L, zone_clr)
                        layer_polys[L].append(comp.difference(far) if far is not None else comp)   # the same copper on the far side, under the vias, minus what another net already owns there
                        if T["ref"] not in via_done:
                            via_done.add(T["ref"])
                            for x, y in via_array(T, comp, L):
                                vias_out.append({"net": plan_name, "at": [round(x, 3), round(y, 3)], "diameter": vs, "drill": vd})
                                nvias += 1
                done += 1
            if not done:
                L = cands[0]
                layer_polys.setdefault(L, []).append(LineString([A["c"], B["c"]]).buffer(halfw))
                warnings.append(f"{A['ref']}-{B['ref']} straight (no grid path on {' or '.join(cands)})")
        areas = {}
        for L, gs in layer_polys.items():
            u = unary_union(gs).buffer(0.05, join_style=2).buffer(-0.05, join_style=2).intersection(board_poly)
            pieces = list(u.geoms) if u.geom_type != "Polygon" else [u]
            for k, piece in enumerate(p for p in pieces if p.geom_type == "Polygon" and p.area > 0.5):
                pts = [[round(x, 3), round(y, 3)] for x, y in piece.exterior.coords][:-1]
                pours.append({"net": plan_name, "layer": L, "points": pts, "priority": 1, "connect": "solid",
                              "name": f"{plan_name}-{L}" + (f"-{k}" if k else ""), "clearance": zone_clr,
                              "min_thickness": round(spec["min_width"] or min(0.5, W), 3)})   # the fill's erosion width: 1.0 deleted a 1 mm ring round a connector pin
            areas[L] = u.area
            drawn[(kn, L)] = u
        report.append(f"{plan_name:12} {spec['class']:11} {W:.1f} mm  {len(ts)} terminals ({', '.join(sorted(t['ref'] for t in ts))})  "
                      + "  ".join(f"{L} {a:.0f} mm2" for L, a in areas.items())
                      + (f"  {nvias} vias" if nvias else "")
                      + (f"  thin branches: {', '.join(branches)}" if branches else "")
                      + (f"  !! {'; '.join(warnings)}" if warnings else ""))
    return {"name": "powerpoly", "_doc": "generated by powerpoly_k from netclasses.json; coppergen_k --clear powerpoly removes it",
            "pours": pours, "vias": vias_out, "_report": report}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--min-width", type=float, default=1.0, help="classes at/above this width get polygons (mm)")
    ap.add_argument("--grow", type=float, default=1.0, help="pad-field growth around a terminal's pads (mm)")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    plan = build(a.board, a.min_width, a.grow)
    for line in plan["_report"]:
        print("  " + line)
    print(f"{len(plan['pours'])} polygon(s) for {len({q['net'] for q in plan['pours']})} net(s), {len(plan['vias'])} via(s)")
    if a.write:
        out = kb.paths(a.board)["dir"] / "powerpoly.plan.json"
        out.write_text(json.dumps(plan, indent=1), encoding="utf-8")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
