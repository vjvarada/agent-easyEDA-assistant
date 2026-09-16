#!/usr/bin/env python3
"""viaclear_k.py -- the ONE clearance oracle for anything that drops a via or a stub onto a
KiCad board (gndvias_k, fanout_k, stitchvias_k, powerpoly_k's via arrays).

    from viaclear_k import CopperIndex
    idx = CopperIndex(pcb, netclasses)          # every pad / track / via / hole on the board
    idx.via_ok(x, y, size, drill, net)          # ring vs foreign copper on EVERY layer, hole vs
                                                # any copper, hole vs any hole -- the DRC matrix
    idx.seg_ok((x0, y0), (x1, y1), width, net, layer)
    idx.add_via(...) / idx.add_segment(...)     # what you just planned is an obstacle for the next

Pads are their REAL shape (rotated rectangle, circle, capsule). n600 run 5, 2026-09-11: all
five hard DRC errors were vias, placed by three different tools, each with its own wrong pad
model -- a disc of the long half-dimension (refused every 0.5 mm-pitch stub), a capsule of the
short one (a fan-out via 0.13 mm from an 0603 corner), a grid with no inner-layer track check
(a stitching via 0.18 mm from a PGATE track on In2). One index, one answer.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
import kicadpcb as kp  # noqa: E402

from shapely import affinity  # noqa: E402
from shapely.geometry import LineString, Point, Polygon, box  # noqa: E402
from shapely.ops import unary_union  # noqa: E402
from shapely.strtree import STRtree  # noqa: E402

EPS = 1e-6


def pad_shape(q: dict) -> Polygon:
    """A pad's copper as a shapely polygon in board mm (world), rotated as KiCad draws it."""
    w, h = float(q["w"]), float(q["h"])
    x, y = float(q["wx"]), float(q["wy"])
    rot = float(q.get("abs_rot") or q.get("rot") or 0.0)
    shape = str(q.get("shape") or "rect")
    if shape == "custom" and q.get("primitives"):
        polys = [Polygon([(x + px, y + py) for px, py in pts]) for pts in q["primitives"] if len(pts) >= 3]
        polys.append(Point(x, y).buffer(max(w, h) / 2.0, 8))      # the anchor is copper too
        g = unary_union([g.buffer(0) for g in polys])
        return affinity.rotate(g, -rot, origin=(x, y)) if rot % 360 else g
    if shape == "circle" or (shape == "oval" and abs(w - h) < 1e-6):
        return Point(x, y).buffer(max(w, h) / 2.0, 16)
    if shape == "oval":
        half = (max(w, h) - min(w, h)) / 2.0
        core = LineString([(x - half, y), (x + half, y)]) if w >= h else LineString([(x, y - half), (x, y + half)])
        g = core.buffer(min(w, h) / 2.0, 16)
    else:
        g = box(x - w / 2.0, y - h / 2.0, x + w / 2.0, y + h / 2.0)
    return affinity.rotate(g, -rot, origin=(x, y)) if rot % 360 else g


def pad_layers(q: dict, copper: list[str]) -> list[str]:
    if q["kind"] != "smd":
        return list(copper)
    pl = [str(l) for l in q.get("layers") or []]
    if any(l.startswith("B.") for l in pl) and not any(l.startswith("F.") or l == "*.Cu" for l in pl):
        return ["B.Cu"]
    return ["F.Cu"]


class CopperIndex:
    def __init__(self, pcb: kd.Pcb, nc: dict):
        m = nc.get("drc_matrix_mm") or {}
        self.c_pad = float(m.get("via_pad", 0.2))
        self.c_trk = float(m.get("track_track", 0.2))
        self.c_hole = float(m.get("hole_any", 0.3))
        self.c_zone = float(m.get("copper_zone", 0.3))
        self.edge = float(m.get("outline", 0.5))
        self.planes = set((nc.get("plane") or {}).get("nets") or [])
        self.copper = kb.copper_layers(pcb)
        self.items: dict[str, list] = {l: [] for l in self.copper}   # (geom, net, kind, label)
        self.holes: list[tuple[float, float, float, str]] = []        # (x, y, hole radius, net)
        self._tree: dict[str, STRtree | None] = {l: None for l in self.copper}
        for fp in pcb.footprints():
            info = kp.footprint_info(fp)
            for q in kp.footprint_pads_world(fp):
                net = q["net"][1] if q["net"] else ""
                g = pad_shape(q)
                for l in pad_layers(q, self.copper):
                    self.items[l].append((g, net, "pad", f"{info['ref']}.{q['number']}"))
                d = q.get("drill")
                if d:
                    nums = [float(v) for v in (d if isinstance(d, (list, tuple)) else [d]) if not hasattr(v, "startswith")]
                    if nums:   # (drill 1.1) or (drill oval 1.1 1.7): the long dimension bounds the hole (conservative for a slot)
                        self.holes.append((float(q["wx"]), float(q["wy"]), max(nums) / 2.0, net))
        for s in pcb.segments():
            a, b = kd.first(s, "start"), kd.first(s, "end")
            n = kd._net_ref(kd.first(s, "net"))
            lay = str(kd.first(s, "layer")[1])
            if lay in self.items:
                self.items[lay].append((LineString([(float(a[1]), float(a[2])), (float(b[1]), float(b[2]))])
                                        .buffer(float(kd.first(s, "width")[1]) / 2.0, 8), n[1] if n else "", "track", ""))
        for v in pcb.vias():
            at = kd.first(v, "at"); n = kd._net_ref(kd.first(v, "net"))
            sz = float(kd.first(v, "size")[1]); dr = kd.first(v, "drill")
            self.add_via(float(at[1]), float(at[2]), sz, float(dr[1]) if dr is not None else sz / 2.0, n[1] if n else "")
        # the FILLED copper of every non-plane zone (the power pours): a foreign via dropped inside a
        # 3 mm bar cuts it -- two GND stitching vias split a phase bar in half (n600 run 11); a plane
        # pour is not indexed (it flows round whatever is placed in it)
        net_by_idx = {}
        for n in kd.all_(pcb.root, "net"):
            na = kd.atoms(n)
            if len(na) >= 2:
                net_by_idx[int(na[0])] = str(na[1])
        for z in pcb.zones():
            zref = kd._net_ref(kd.first(z, "net"))
            zn = (zref[1] if zref and zref[1] else net_by_idx.get(zref[0] if zref else -1, "")) or ""
            if not zn or zn.lstrip("/") in self.planes or zn in self.planes:
                continue
            for fpg in kd.all_(z, "filled_polygon"):
                fl = kd.first(fpg, "layer")
                pts = [tuple(float(v) for v in kd.atoms(q)) for q in kd.all_(kd.first(fpg, "pts"), "xy")]
                if fl is not None and len(pts) >= 3 and str(kd.atoms(fl)[0]) in self.items:
                    g = Polygon(pts).buffer(0)
                    if not g.is_empty:
                        self.items[str(kd.atoms(fl)[0])].append((g, zn, "zone", ""))
        try:
            from dsngen_k import outline_segments, chain
            self.board = Polygon(chain(outline_segments(pcb)))
        except Exception:  # noqa: BLE001
            self.board = None

    # ---- growth
    def add_via(self, x: float, y: float, size: float, drill: float, net: str) -> None:
        g = Point(x, y).buffer(size / 2.0, 16)
        for l in self.copper:
            self.items[l].append((g, net, "via", ""))
            self._tree[l] = None
        self.holes.append((x, y, drill / 2.0, net))

    def add_segment(self, a, b, width: float, net: str, layer: str) -> None:
        if layer in self.items:
            self.items[layer].append((LineString([a, b]).buffer(width / 2.0, 8), net, "track", ""))
            self._tree[layer] = None

    def _near(self, layer: str, g, margin: float):
        if self._tree[layer] is None:
            self._tree[layer] = STRtree([it[0] for it in self.items[layer]]) if self.items[layer] else None
        t = self._tree[layer]
        if t is None:
            return []
        return [self.items[layer][i] for i in t.query(g.buffer(margin))]

    # ---- questions
    def via_ok(self, x: float, y: float, size: float, drill: float, net: str, layers=None) -> bool:
        p = Point(x, y)
        ring = p.buffer(size / 2.0, 16)
        if self.board is not None and not self.board.buffer(-(self.edge + size / 2.0)).contains(p):
            return False
        margin = max(self.c_pad, self.c_trk, self.c_hole) + drill / 2.0
        for l in (layers or self.copper):
            for g, n, kind, _ in self._near(l, ring, margin):
                if n == net:
                    continue                       # same-net copper may overlap; holes are checked below
                need = self.c_pad if kind == "pad" else (self.c_zone if kind == "zone" else self.c_trk)
                if g.distance(ring) < need - EPS:
                    return False
                if g.distance(p) < drill / 2.0 + self.c_hole - EPS:   # this via's hole vs foreign copper
                    return False
        for hx, hy, hr, hn in self.holes:
            dd = math.hypot(hx - x, hy - y)
            if dd < hr + drill / 2.0 + self.c_hole - EPS:            # hole to hole, any net
                return False
            if hn != net and dd < hr + size / 2.0 + self.c_hole - EPS:   # a foreign hole vs this ring
                return False
        return True

    def seg_ok(self, a, b, width: float, net: str, layer: str) -> bool:
        g = LineString([a, b]).buffer(width / 2.0, 8)
        if self.board is not None and not self.board.buffer(-self.edge).contains(g):
            return False
        if layer not in self.items:
            return False
        margin = max(self.c_pad, self.c_trk, self.c_hole)
        for og, n, kind, _ in self._near(layer, g, margin):
            if n == net:
                continue
            need = self.c_pad if kind == "pad" else (self.c_zone if kind == "zone" else self.c_trk)
            if og.distance(g) < need - EPS:
                return False
        for hx, hy, hr, hn in self.holes:
            if hn != net and g.distance(Point(hx, hy)) < hr + self.c_hole - EPS:
                return False
        return True


    # ---- diagnostics: not "is it clear" but "what refuses it".
    # A bare refusal count cannot be acted on -- fanout_k reported "10 refused" on the RP2350 and
    # the only way to learn WHICH neighbour was in the way was to re-derive the clearances in a
    # second script, which promptly disagreed with the first (2026-09-15). These share the fast
    # path's rules and are called only when something has already been refused.
    def seg_blocker(self, a, b, width: float, net: str, layer: str):
        """(gap_mm, label, needed_mm) of the nearest foreign copper that refuses this segment."""
        g = LineString([a, b]).buffer(width / 2.0, 8)
        if self.board is not None and not self.board.buffer(-self.edge).contains(g):
            return (0.0, "<board edge>", self.edge)
        best = None
        for og, n, kind, lab in self._near(layer, g, max(self.c_pad, self.c_trk, self.c_hole)):
            if n == net:
                continue
            need = self.c_pad if kind == "pad" else (self.c_zone if kind == "zone" else self.c_trk)
            d = og.distance(g)
            if d < need - EPS and (best is None or d < best[0]):
                best = (d, lab or f"<{kind} {n or 'no net'}>", need)
        for hx, hy, hr, hn in self.holes:
            if hn != net:
                d = g.distance(Point(hx, hy)) - hr
                if d < self.c_hole - EPS and (best is None or d < best[0]):
                    best = (d, f"<hole {hn or 'no net'}>", self.c_hole)
        return best

    def via_blocker(self, x: float, y: float, size: float, drill: float, net: str, layers=None):
        """(gap_mm, label, needed_mm) of the nearest foreign copper that refuses this via."""
        p = Point(x, y)
        ring = p.buffer(size / 2.0, 16)
        if self.board is not None and not self.board.buffer(-(self.edge + size / 2.0)).contains(p):
            return (0.0, "<board edge>", self.edge)
        best = None
        for l in (layers or self.copper):
            for g, n, kind, lab in self._near(l, ring, max(self.c_pad, self.c_trk, self.c_hole) + drill / 2.0):
                if n == net:
                    continue
                need = self.c_pad if kind == "pad" else (self.c_zone if kind == "zone" else self.c_trk)
                d = g.distance(ring)
                if d < need - EPS and (best is None or d < best[0]):
                    best = (d, lab or f"<{kind} {n or 'no net'}>", need)
                d2 = g.distance(p) - drill / 2.0
                if d2 < self.c_hole - EPS and (best is None or d2 < best[0]):
                    best = (d2, (lab or f"<{kind}>") + " (hole)", self.c_hole)
        for hx, hy, hr, hn in self.holes:
            dd = math.hypot(hx - x, hy - y) - hr - drill / 2.0
            if dd < self.c_hole - EPS and (best is None or dd < best[0]):
                best = (dd, f"<hole {hn or 'no net'}>", self.c_hole)
        return best


def _main() -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="ask the copper index whether a via fits")
    ap.add_argument("--board", required=True)
    ap.add_argument("--at", required=True, help="x,y mm")
    ap.add_argument("--via", default="0.6/0.3")
    ap.add_argument("--net", default="GND")
    a = ap.parse_args()
    p = kb.paths(a.board)
    idx = CopperIndex(kd.Pcb(p["pcb"]), json.loads(p["netclasses"].read_text(encoding="utf-8")))
    x, y = (float(v) for v in a.at.split(","))
    s, d = (float(v) for v in a.via.split("/"))
    print("ok" if idx.via_ok(x, y, s, d, a.net) else "blocked")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
